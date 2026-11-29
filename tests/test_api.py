from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend.main import create_app


@pytest.fixture()
def client(tmp_path: Path):
    app = create_app(db_path=tmp_path / "api_test.db")
    with TestClient(app) as test_client:
        yield test_client


def _reconcile_nodes_from_api(client: TestClient) -> dict[str, dict]:
    tasks_resp = client.get("/api/tasks")
    nodes_resp = client.get("/api/nodes")
    assert tasks_resp.status_code == 200
    assert nodes_resp.status_code == 200

    tasks = tasks_resp.json()
    nodes = nodes_resp.json()
    assert [n["name"] for n in nodes] == ["node-a", "node-b"]

    used_calc = {n["name"]: 0 for n in nodes}
    for task in tasks:
        if task["status"] == "RUNNING":
            assert task["node_id"] is not None
            used_calc[task["node_name"]] += task["required_gpus"]
        elif task["status"] == "QUEUED":
            assert task["node_id"] is None
            assert task["node_name"] is None

    by_name = {}
    for node in nodes:
        assert node["used_gpus"] == used_calc[node["name"]]
        assert node["available_gpus"] == node["total_gpus"] - node["used_gpus"]
        by_name[node["name"]] = node
    return by_name


def test_health_and_initial_idle_nodes(client: TestClient):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "service": "mini-ai-computing-platform",
    }

    nodes = _reconcile_nodes_from_api(client)
    assert nodes["node-a"]["total_gpus"] == 4
    assert nodes["node-a"]["used_gpus"] == 0
    assert nodes["node-a"]["available_gpus"] == 4
    assert nodes["node-b"]["total_gpus"] == 2
    assert nodes["node-b"]["used_gpus"] == 0
    assert nodes["node-b"]["available_gpus"] == 2


def test_golden_4_2_1_http_flow_and_status_filtering(client: TestClient):
    r1 = client.post("/api/tasks", json={"name": "  train-a  ", "required_gpus": 4})
    assert r1.status_code == 201
    t1 = r1.json()
    assert t1["name"] == "train-a"
    assert t1["status"] == "RUNNING"
    assert t1["node_name"] == "node-a"
    for field in ("id", "name", "required_gpus", "status", "node_id", "node_name", "created_at", "updated_at"):
        assert field in t1

    r2 = client.post("/api/tasks", json={"name": "train-b", "required_gpus": 2})
    assert r2.status_code == 201
    t2 = r2.json()
    assert t2["status"] == "RUNNING"
    assert t2["node_name"] == "node-b"

    r3 = client.post("/api/tasks", json={"name": "infer-c", "required_gpus": 1})
    assert r3.status_code == 201
    t3 = r3.json()
    assert t3["status"] == "QUEUED"
    assert t3["node_id"] is None
    assert t3["node_name"] is None

    # List tasks must be descending by id
    all_tasks = client.get("/api/tasks").json()
    assert [t["id"] for t in all_tasks] == [t3["id"], t2["id"], t1["id"]]

    # Filter by status
    queued = client.get("/api/tasks", params={"status": "QUEUED"}).json()
    assert [t["id"] for t in queued] == [t3["id"]]
    running = client.get("/api/tasks", params={"status": "RUNNING"}).json()
    assert [t["id"] for t in running] == [t2["id"], t1["id"]]

    # Complete t1 -> t3 auto-scheduled on node-a, remaining 3/0
    c1 = client.post(f"/api/tasks/{t1['id']}/complete")
    assert c1.status_code == 200
    assert c1.json()["status"] == "COMPLETED"

    t3_detail = client.get(f"/api/tasks/{t3['id']}")
    assert t3_detail.status_code == 200
    assert t3_detail.json()["status"] == "RUNNING"
    assert t3_detail.json()["node_name"] == "node-a"

    nodes = _reconcile_nodes_from_api(client)
    assert (nodes["node-a"]["available_gpus"], nodes["node-b"]["available_gpus"]) == (3, 0)

    # Repeat complete -> 409 and unchanged resources
    c1_dup = client.post(f"/api/tasks/{t1['id']}/complete")
    assert c1_dup.status_code == 409
    nodes = _reconcile_nodes_from_api(client)
    assert (nodes["node-a"]["available_gpus"], nodes["node-b"]["available_gpus"]) == (3, 0)

    # Cancel t3 -> 200 and node-a becomes 4 available
    x3 = client.post(f"/api/tasks/{t3['id']}/cancel")
    assert x3.status_code == 200
    assert x3.json()["status"] == "CANCELLED"
    nodes = _reconcile_nodes_from_api(client)
    assert (nodes["node-a"]["available_gpus"], nodes["node-b"]["available_gpus"]) == (4, 0)

    # Repeat cancel -> 409
    x3_dup = client.post(f"/api/tasks/{t3['id']}/cancel")
    assert x3_dup.status_code == 409


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "required_gpus": 1},
        {"name": "   \t\n  ", "required_gpus": 1},
        {"name": "x" * 81, "required_gpus": 1},
        {"required_gpus": 1},
        {"name": "missing-gpu"},
        {"name": "zero", "required_gpus": 0},
        {"name": "neg", "required_gpus": -1},
        {"name": "five", "required_gpus": 5},
        {"name": "bool-true", "required_gpus": True},
        {"name": "bool-false", "required_gpus": False},
        {"name": "str-gpu", "required_gpus": "2"},
        {"name": "float-int", "required_gpus": 2.0},
        {"name": "float-half", "required_gpus": 1.5},
        {"name": "null-gpu", "required_gpus": None},
        {"name": 123, "required_gpus": 1},
    ],
)
def test_invalid_inputs_rejected_with_422_and_no_db_writes(client: TestClient, payload):
    resp = client.post("/api/tasks", json=payload)
    assert resp.status_code == 422
    assert client.get("/api/tasks").json() == []


def test_malformed_json_rejected_with_422_and_no_db_writes(client: TestClient):
    resp = client.post(
        "/api/tasks",
        content="{bad json",
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422
    assert client.get("/api/tasks").json() == []


def test_missing_task_id_returns_404(client: TestClient):
    assert client.get("/api/tasks/99999").status_code == 404
    assert client.post("/api/tasks/99999/complete").status_code == 404
    assert client.post("/api/tasks/99999/cancel").status_code == 404


def test_queued_complete_returns_409_and_queued_cancel_returns_200(client: TestClient):
    assert client.post("/api/tasks", json={"name": "a", "required_gpus": 4}).status_code == 201
    assert client.post("/api/tasks", json={"name": "b", "required_gpus": 2}).status_code == 201
    q = client.post("/api/tasks", json={"name": "q", "required_gpus": 1}).json()
    assert q["status"] == "QUEUED"

    assert client.post(f"/api/tasks/{q['id']}/complete").status_code == 409
    assert client.post(f"/api/tasks/{q['id']}/cancel").status_code == 200
    assert client.post(f"/api/tasks/{q['id']}/cancel").status_code == 409
    nodes = _reconcile_nodes_from_api(client)
    assert (nodes["node-a"]["available_gpus"], nodes["node-b"]["available_gpus"]) == (0, 0)
