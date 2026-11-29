#!/usr/bin/env python3
"""Black-box HTTP acceptance smoke test using Python stdlib only.

Verifies on a clean empty backend:
  4 -> 2 -> 1 -> complete first -> repeat complete (409) -> cancel third -> repeat cancel (409)
Independently reconciles GET /api/nodes against RUNNING tasks from GET /api/tasks at every step.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any


def request_json(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body) if body else None
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8")
        try:
            parsed = json.loads(body) if body else None
        except json.JSONDecodeError:
            parsed = body
        return err.code, parsed


def expect(condition: bool, label: str, expected: Any, actual: Any) -> None:
    if not condition:
        print(f"[FAIL] {label}\n  expected: {expected}\n  actual:   {actual}", file=sys.stderr)
        sys.exit(1)


def reconcile_nodes(base_url: str, step: str, expected_available: dict[str, int]) -> None:
    status_t, tasks = request_json(base_url, "GET", "/api/tasks")
    expect(status_t == 200, f"{step}: GET /api/tasks status", 200, status_t)

    status_n, nodes = request_json(base_url, "GET", "/api/nodes")
    expect(status_n == 200, f"{step}: GET /api/nodes status", 200, status_n)

    node_names = [n["name"] for n in nodes]
    expect(node_names == ["node-a", "node-b"], f"{step}: node names", ["node-a", "node-b"], node_names)

    recomputed_used = {"node-a": 0, "node-b": 0}
    for task in tasks:
        if task["status"] == "RUNNING":
            expect(task["node_name"] in recomputed_used, f"{step}: running task node", "node-a/node-b", task)
            recomputed_used[task["node_name"]] += task["required_gpus"]
        elif task["status"] == "QUEUED":
            expect(task["node_id"] is None and task["node_name"] is None, f"{step}: queued task node null", None, task)

    actual_avail = {}
    for node in nodes:
        name = node["name"]
        expect(
            node["used_gpus"] == recomputed_used[name],
            f"{step}: {name} used_gpus reconciled from /api/tasks",
            recomputed_used[name],
            node["used_gpus"],
        )
        expect(
            node["available_gpus"] == node["total_gpus"] - node["used_gpus"],
            f"{step}: {name} available_gpus arithmetic",
            node["total_gpus"] - node["used_gpus"],
            node["available_gpus"],
        )
        actual_avail[name] = node["available_gpus"]

    expect(
        actual_avail == expected_available,
        f"{step}: expected available GPUs",
        expected_available,
        actual_avail,
    )
    print(f"[OK] {step}: available={actual_avail}, used={recomputed_used}")


def run_smoke(base_url: str) -> None:
    # 0. Health & empty DB guard
    code, health = request_json(base_url, "GET", "/api/health")
    expect(code == 200 and health.get("status") == "ok", "health check", (200, "ok"), (code, health))

    code, existing_tasks = request_json(base_url, "GET", "/api/tasks")
    expect(code == 200, "initial GET /api/tasks", 200, code)
    expect(
        existing_tasks == [],
        "precondition: target backend must use an empty demo database (never deletes existing tasks)",
        [],
        f"{len(existing_tasks)} existing task(s)",
    )
    reconcile_nodes(base_url, "initial-empty", {"node-a": 4, "node-b": 2})

    # 1. Submit 4 GPUs -> RUNNING @ node-a
    code, t1 = request_json(base_url, "POST", "/api/tasks", {"name": "smoke-job-4", "required_gpus": 4})
    expect(code == 201, "submit T1 (4 GPUs) status", 201, code)
    expect(
        (t1["status"], t1["node_name"]) == ("RUNNING", "node-a"),
        "T1 placement",
        ("RUNNING", "node-a"),
        (t1["status"], t1["node_name"]),
    )
    reconcile_nodes(base_url, f"after-submit-T1(id={t1['id']})", {"node-a": 0, "node-b": 2})

    # 2. Submit 2 GPUs -> RUNNING @ node-b
    code, t2 = request_json(base_url, "POST", "/api/tasks", {"name": "smoke-job-2", "required_gpus": 2})
    expect(code == 201, "submit T2 (2 GPUs) status", 201, code)
    expect(
        (t2["status"], t2["node_name"]) == ("RUNNING", "node-b"),
        "T2 placement",
        ("RUNNING", "node-b"),
        (t2["status"], t2["node_name"]),
    )
    reconcile_nodes(base_url, f"after-submit-T2(id={t2['id']})", {"node-a": 0, "node-b": 0})

    # 3. Submit 1 GPU -> QUEUED
    code, t3 = request_json(base_url, "POST", "/api/tasks", {"name": "smoke-job-1", "required_gpus": 1})
    expect(code == 201, "submit T3 (1 GPU) status", 201, code)
    expect(
        (t3["status"], t3["node_id"], t3["node_name"]) == ("QUEUED", None, None),
        "T3 queued state",
        ("QUEUED", None, None),
        (t3["status"], t3["node_id"], t3["node_name"]),
    )
    reconcile_nodes(base_url, f"after-submit-T3(id={t3['id']})", {"node-a": 0, "node-b": 0})

    # 4. Complete T1 -> T3 auto-scheduled on node-a, available 3/0
    code, t1_done = request_json(base_url, "POST", f"/api/tasks/{t1['id']}/complete")
    expect(code == 200 and t1_done["status"] == "COMPLETED", "complete T1", (200, "COMPLETED"), (code, t1_done))

    code, t3_now = request_json(base_url, "GET", f"/api/tasks/{t3['id']}")
    expect(
        code == 200 and (t3_now["status"], t3_now["node_name"]) == ("RUNNING", "node-a"),
        "T3 backfilled onto node-a",
        (200, "RUNNING", "node-a"),
        (code, t3_now.get("status"), t3_now.get("node_name")),
    )
    reconcile_nodes(base_url, f"after-complete-T1(id={t1['id']})", {"node-a": 3, "node-b": 0})

    # 5. Repeat complete T1 -> 409, available still 3/0
    code, dup_complete = request_json(base_url, "POST", f"/api/tasks/{t1['id']}/complete")
    expect(code == 409, "repeat complete T1 conflict", 409, (code, dup_complete))
    reconcile_nodes(base_url, f"after-repeat-complete-T1(id={t1['id']})", {"node-a": 3, "node-b": 0})

    # 6. Cancel T3 -> 200, available 4/0
    code, t3_cancelled = request_json(base_url, "POST", f"/api/tasks/{t3['id']}/cancel")
    expect(
        code == 200 and t3_cancelled["status"] == "CANCELLED",
        "cancel T3",
        (200, "CANCELLED"),
        (code, t3_cancelled),
    )
    reconcile_nodes(base_url, f"after-cancel-T3(id={t3['id']})", {"node-a": 4, "node-b": 0})

    # 7. Repeat cancel T3 -> 409, available still 4/0
    code, dup_cancel = request_json(base_url, "POST", f"/api/tasks/{t3['id']}/cancel")
    expect(code == 409, "repeat cancel T3 conflict", 409, (code, dup_cancel))
    reconcile_nodes(base_url, f"after-repeat-cancel-T3(id={t3['id']})", {"node-a": 4, "node-b": 0})

    print(
        f"SMOKE PASSED: ids=({t1['id']}, {t2['id']}, {t3['id']}), "
        "all transitions and node reconciliations matched."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Black-box HTTP smoke test for Mini AI Computing Platform")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="Target server base URL (default: http://127.0.0.1:8000)",
    )
    args = parser.parse_args()
    run_smoke(args.base_url)


if __name__ == "__main__":
    main()
