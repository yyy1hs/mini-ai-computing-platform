from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from backend.database import create_db_engine, create_session_factory, init_db
from backend.exceptions import InvalidTaskStateError
from backend.main import create_app
from backend.models import Node, Task, TaskStatus
from backend.service import SchedulerService


def _reconcile_via_fresh_session(session_factory) -> tuple[list[Task], dict[str, int], dict[str, int]]:
    """Open a brand-new SQLAlchemy session to independently inspect DB rows and reconcile node usage."""
    with session_factory() as session:
        nodes = session.scalars(select(Node).order_by(Node.name.asc())).all()
        tasks = session.scalars(select(Task).order_by(Task.id.asc())).all()
        node_names = {n.id: n.name for n in nodes}
        used = {n.name: 0 for n in nodes}

        for t in tasks:
            if t.status == TaskStatus.RUNNING.value:
                assert t.node_id is not None
                used[node_names[t.node_id]] += t.required_gpus
            elif t.status == TaskStatus.QUEUED.value:
                assert t.node_id is None

        avail = {n.name: n.total_gpus - used[n.name] for n in nodes}
        return tasks, used, avail


def test_eight_threads_concurrent_submit_exact_capacity(tmp_path: Path):
    """Experiment 1: 8 threads concurrently submit 1-GPU tasks -> 6 RUNNING (4 on a, 2 on b), 2 QUEUED."""
    db_path = tmp_path / "concurrent_8.db"
    engine = create_db_engine(db_path)
    session_factory = create_session_factory(engine)
    init_db(engine, session_factory)
    service = SchedulerService(session_factory)

    barrier = threading.Barrier(8, timeout=5.0)

    def worker(idx: int):
        # Barrier BEFORE calling service method / acquiring service lock
        barrier.wait(timeout=5.0)
        return service.submit_task(f"concurrent-job-{idx}", 1)

    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(worker, i) for i in range(8)]
            results = [f.result(timeout=15.0) for f in futures]

        assert len({r.id for r in results}) == 8

        # Fresh read session independent of write sessions
        tasks, used, avail = _reconcile_via_fresh_session(session_factory)
        assert len(tasks) == 8

        running = [t for t in tasks if t.status == TaskStatus.RUNNING.value]
        queued = [t for t in tasks if t.status == TaskStatus.QUEUED.value]
        assert len(running) == 6
        assert len(queued) == 2
        assert all(t.node_id is None for t in queued)
        assert used == {"node-a": 4, "node-b": 2}
        assert avail == {"node-a": 0, "node-b": 0}

        # Also cross-check against service.list_nodes()
        api_nodes = {n.name: n for n in service.list_nodes()}
        assert (api_nodes["node-a"].used_gpus, api_nodes["node-b"].used_gpus) == (4, 2)
        assert (api_nodes["node-a"].available_gpus, api_nodes["node-b"].available_gpus) == (0, 0)
    finally:
        engine.dispose()


def test_complete_vs_cancel_race_single_winner_and_single_backfill(tmp_path: Path):
    """Experiment 2: A4/B2/C1 -> concurrent complete(A) and cancel(A) -> 1 winner, 1 conflict, C runs once on node-a."""
    db_path = tmp_path / "race_terminal.db"
    engine = create_db_engine(db_path)
    session_factory = create_session_factory(engine)
    init_db(engine, session_factory)
    service = SchedulerService(session_factory)

    try:
        a = service.submit_task("A4", 4)
        b = service.submit_task("B2", 2)
        c = service.submit_task("C1", 1)
        assert (a.node_name, b.node_name, c.status) == ("node-a", "node-b", TaskStatus.QUEUED)

        barrier = threading.Barrier(2, timeout=5.0)

        def run_complete():
            barrier.wait(timeout=5.0)
            try:
                return ("ok", service.complete_task(a.id))
            except InvalidTaskStateError as exc:
                return ("conflict", exc)

        def run_cancel():
            barrier.wait(timeout=5.0)
            try:
                return ("ok", service.cancel_task(a.id))
            except InvalidTaskStateError as exc:
                return ("conflict", exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_complete = pool.submit(run_complete)
            f_cancel = pool.submit(run_cancel)
            outcomes = [f_complete.result(timeout=15.0), f_cancel.result(timeout=15.0)]

        winners = [payload for kind, payload in outcomes if kind == "ok"]
        conflicts = [payload for kind, payload in outcomes if kind == "conflict"]
        assert len(winners) == 1
        assert len(conflicts) == 1
        assert winners[0].status in (TaskStatus.COMPLETED, TaskStatus.CANCELLED)

        tasks, used, avail = _reconcile_via_fresh_session(session_factory)
        assert len(tasks) == 3
        by_id = {t.id: t for t in tasks}
        assert by_id[a.id].status == winners[0].status
        assert by_id[b.id].status == TaskStatus.RUNNING.value
        assert by_id[c.id].status == TaskStatus.RUNNING.value

        c_record = service.get_task(c.id)
        assert (c_record.status, c_record.node_name) == (TaskStatus.RUNNING, "node-a")
        assert used == {"node-a": 1, "node-b": 2}
        assert avail == {"node-a": 3, "node-b": 0}
    finally:
        engine.dispose()


def test_mid_transaction_reschedule_failure_rolls_back_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Experiment 3: Failure after A flushed to COMPLETED and before commit rolls back cleanly."""
    db_path = tmp_path / "rollback.db"
    engine = create_db_engine(db_path)
    session_factory = create_session_factory(engine)
    init_db(engine, session_factory)
    service = SchedulerService(session_factory)

    try:
        a = service.submit_task("A4", 4)
        b = service.submit_task("B2", 2)
        c = service.submit_task("C1", 1)
        assert (a.node_name, b.node_name, c.status) == ("node-a", "node-b", TaskStatus.QUEUED)

        observed_flushed_status = []

        def failing_reschedule(session):
            # Confirm A was already updated and flushed inside this uncommitted transaction
            flushed_a = session.get(Task, a.id)
            observed_flushed_status.append(flushed_a.status)
            raise RuntimeError("simulated mid-transaction reschedule failure")

        monkeypatch.setattr(service, "_reschedule_queued_tasks", failing_reschedule)

        with pytest.raises(RuntimeError, match="simulated mid-transaction reschedule failure"):
            service.complete_task(a.id)

        assert observed_flushed_status == [TaskStatus.COMPLETED.value]

        # Fresh session must observe full rollback: A still RUNNING, C still QUEUED, avail 0/0
        tasks, used, avail = _reconcile_via_fresh_session(session_factory)
        by_id = {t.id: t for t in tasks}
        assert by_id[a.id].status == TaskStatus.RUNNING.value
        assert by_id[c.id].status == TaskStatus.QUEUED.value
        assert by_id[c.id].node_id is None
        assert used == {"node-a": 4, "node-b": 2}
        assert avail == {"node-a": 0, "node-b": 0}

        # Remove fault double -> normal complete succeeds and backfills C to node-a (avail 3/0)
        monkeypatch.undo()
        done_a = service.complete_task(a.id)
        assert done_a.status == TaskStatus.COMPLETED
        c_after = service.get_task(c.id)
        assert (c_after.status, c_after.node_name) == (TaskStatus.RUNNING, "node-a")
        _, used_after, avail_after = _reconcile_via_fresh_session(session_factory)
        assert used_after == {"node-a": 1, "node-b": 2}
        assert avail_after == {"node-a": 3, "node-b": 0}
    finally:
        engine.dispose()


def test_restart_recovery_with_same_db_path(tmp_path: Path):
    """Experiment 4: Close app & engine, recreate app on same DB_PATH -> state preserved & backfill works."""
    db_path = tmp_path / "restart_recovery.db"

    app1 = create_app(db_path=db_path)
    with TestClient(app1) as client1:
        a = client1.post("/api/tasks", json={"name": "A4", "required_gpus": 4}).json()
        b = client1.post("/api/tasks", json={"name": "B2", "required_gpus": 2}).json()
        c = client1.post("/api/tasks", json={"name": "C1", "required_gpus": 1}).json()
        assert (a["status"], a["node_name"]) == ("RUNNING", "node-a")
        assert (b["status"], b["node_name"]) == ("RUNNING", "node-b")
        assert (c["status"], c["node_id"]) == ("QUEUED", None)
    app1.state.engine.dispose()

    # Re-open with brand-new app instance on identical DB file
    app2 = create_app(db_path=db_path)
    with TestClient(app2) as client2:
        tasks_before = {t["id"]: t for t in client2.get("/api/tasks").json()}
        assert set(tasks_before.keys()) == {a["id"], b["id"], c["id"]}
        assert (tasks_before[a["id"]]["status"], tasks_before[a["id"]]["node_name"]) == ("RUNNING", "node-a")
        assert (tasks_before[b["id"]]["status"], tasks_before[b["id"]]["node_name"]) == ("RUNNING", "node-b")
        assert (tasks_before[c["id"]]["status"], tasks_before[c["id"]]["node_id"]) == ("QUEUED", None)

        nodes_before = {n["name"]: n for n in client2.get("/api/nodes").json()}
        assert (nodes_before["node-a"]["available_gpus"], nodes_before["node-b"]["available_gpus"]) == (0, 0)

        # Complete old A -> old C auto-backfills onto node-a
        comp = client2.post(f"/api/tasks/{a['id']}/complete")
        assert comp.status_code == 200
        assert comp.json()["status"] == "COMPLETED"

        c_after = client2.get(f"/api/tasks/{c['id']}").json()
        assert (c_after["status"], c_after["node_name"]) == ("RUNNING", "node-a")

        nodes_after = {n["name"]: n for n in client2.get("/api/nodes").json()}
        assert (nodes_after["node-a"]["used_gpus"], nodes_after["node-b"]["used_gpus"]) == (1, 2)
        assert (nodes_after["node-a"]["available_gpus"], nodes_after["node-b"]["available_gpus"]) == (3, 0)
    app2.state.engine.dispose()
