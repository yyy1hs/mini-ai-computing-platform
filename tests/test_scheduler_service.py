from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from backend.database import create_db_engine, create_session_factory, init_db
from backend.exceptions import InvalidTaskStateError, TaskNotFoundError
from backend.models import Task, TaskStatus
from backend.service import SchedulerService


@pytest.fixture()
def service_env(tmp_path: Path):
    db_path = tmp_path / "scheduler_test.db"
    engine = create_db_engine(db_path)
    session_factory = create_session_factory(engine)
    init_db(engine, session_factory)
    service = SchedulerService(session_factory)
    try:
        yield service, engine, session_factory
    finally:
        engine.dispose()


def assert_resource_conservation(
    service: SchedulerService,
    expected_available: dict[str, int],
) -> None:
    """Independently compute node usage from RUNNING tasks and verify against list_nodes()."""
    tasks = service.list_tasks()
    nodes = service.list_nodes()

    assert [n.name for n in nodes] == ["node-a", "node-b"]

    used_by_name = {n.name: 0 for n in nodes}
    for task in tasks:
        if task.status == TaskStatus.QUEUED:
            assert task.node_id is None
            assert task.node_name is None
        elif task.status == TaskStatus.RUNNING:
            assert task.node_id is not None
            assert task.node_name in used_by_name
            used_by_name[task.node_name] += task.required_gpus

    for node in nodes:
        expected_used = used_by_name[node.name]
        assert node.used_gpus == expected_used
        assert node.available_gpus == node.total_gpus - expected_used
        assert node.available_gpus == expected_available[node.name]
        assert 0 <= node.used_gpus <= node.total_gpus


def test_golden_4_2_1_and_repeat_complete(service_env):
    """Scenario 1: 4 -> 2 -> 1, complete first, repeat complete raises conflict."""
    service, _, _ = service_env

    t1 = service.submit_task("job-4", 4)
    assert (t1.id, t1.status, t1.node_name) == (1, TaskStatus.RUNNING, "node-a")
    assert_resource_conservation(service, {"node-a": 0, "node-b": 2})

    t2 = service.submit_task("job-2", 2)
    assert (t2.id, t2.status, t2.node_name) == (2, TaskStatus.RUNNING, "node-b")
    assert_resource_conservation(service, {"node-a": 0, "node-b": 0})

    t3 = service.submit_task("job-1", 1)
    assert (t3.id, t3.status, t3.node_id, t3.node_name) == (3, TaskStatus.QUEUED, None, None)
    assert_resource_conservation(service, {"node-a": 0, "node-b": 0})

    completed_t1 = service.complete_task(t1.id)
    assert (completed_t1.id, completed_t1.status, completed_t1.node_name) == (
        1,
        TaskStatus.COMPLETED,
        "node-a",
    )
    t3_after = service.get_task(t3.id)
    assert (t3_after.id, t3_after.status, t3_after.node_name) == (
        3,
        TaskStatus.RUNNING,
        "node-a",
    )
    assert_resource_conservation(service, {"node-a": 3, "node-b": 0})

    with pytest.raises(InvalidTaskStateError):
        service.complete_task(t1.id)
    assert_resource_conservation(service, {"node-a": 3, "node-b": 0})


def test_empty_cluster_2_gpus_prefers_node_b_best_fit(service_env):
    """Scenario 2: Empty cluster with 2 GPUs must pick node-b (remaining 0 < 2)."""
    service, _, _ = service_env

    t1 = service.submit_task("fit-2", 2)
    assert (t1.id, t1.status, t1.node_name) == (1, TaskStatus.RUNNING, "node-b")
    assert_resource_conservation(service, {"node-a": 4, "node-b": 0})


def test_no_split_across_nodes_and_backfill_tie_break_node_a(service_env):
    """Scenario 3: Both nodes have 2 free -> 3 GPUs must queue, then 1 GPU backfills to node-a."""
    service, _, _ = service_env

    t1 = service.submit_task("fill-b-2", 2)
    assert (t1.id, t1.status, t1.node_name) == (1, TaskStatus.RUNNING, "node-b")

    t2 = service.submit_task("fill-a-2", 2)
    assert (t2.id, t2.status, t2.node_name) == (2, TaskStatus.RUNNING, "node-a")
    assert_resource_conservation(service, {"node-a": 2, "node-b": 0})

    service.complete_task(t1.id)
    assert_resource_conservation(service, {"node-a": 2, "node-b": 2})

    t3 = service.submit_task("need-3", 3)
    assert (t3.id, t3.status, t3.node_id, t3.node_name) == (3, TaskStatus.QUEUED, None, None)
    assert_resource_conservation(service, {"node-a": 2, "node-b": 2})

    t4 = service.submit_task("backfill-1", 1)
    assert (t4.id, t4.status, t4.node_name) == (4, TaskStatus.RUNNING, "node-a")
    assert_resource_conservation(service, {"node-a": 1, "node-b": 2})
    assert service.get_task(t3.id).status == TaskStatus.QUEUED


def test_backfill_multiple_queued_tasks_1_1_3_after_releasing_4(service_env):
    """Scenario 4: Full cluster + queued 1, 1, 3 -> release 4-GPU task -> only two 1-GPU tasks run."""
    service, _, _ = service_env

    t1 = service.submit_task("base-4", 4)
    t2 = service.submit_task("base-2", 2)
    assert (t1.node_name, t2.node_name) == ("node-a", "node-b")

    q1 = service.submit_task("q-1a", 1)
    q2 = service.submit_task("q-1b", 1)
    q3 = service.submit_task("q-3", 3)
    assert [q1.status, q2.status, q3.status] == [
        TaskStatus.QUEUED,
        TaskStatus.QUEUED,
        TaskStatus.QUEUED,
    ]
    assert_resource_conservation(service, {"node-a": 0, "node-b": 0})

    service.complete_task(t1.id)
    q1_after = service.get_task(q1.id)
    q2_after = service.get_task(q2.id)
    q3_after = service.get_task(q3.id)

    assert (q1_after.status, q1_after.node_name) == (TaskStatus.RUNNING, "node-a")
    assert (q2_after.status, q2_after.node_name) == (TaskStatus.RUNNING, "node-a")
    assert (q3_after.status, q3_after.node_id, q3_after.node_name) == (
        TaskStatus.QUEUED,
        None,
        None,
    )
    assert_resource_conservation(service, {"node-a": 2, "node-b": 0})


def test_queue_and_running_cancel_and_terminal_immutability(service_env):
    """Scenario 5: Queued cannot complete, queued cancel frees 0, running cancel backfills, terminals immutable."""
    service, _, _ = service_env

    t1 = service.submit_task("run-4", 4)
    t2 = service.submit_task("run-2", 2)
    q1 = service.submit_task("queued-1", 1)
    q2 = service.submit_task("queued-2", 2)
    assert_resource_conservation(service, {"node-a": 0, "node-b": 0})

    # Queued task cannot complete
    with pytest.raises(InvalidTaskStateError):
        service.complete_task(q1.id)
    assert service.get_task(q1.id).status == TaskStatus.QUEUED
    assert_resource_conservation(service, {"node-a": 0, "node-b": 0})

    # Queued task can cancel without freeing GPUs
    cancelled_q1 = service.cancel_task(q1.id)
    assert (cancelled_q1.id, cancelled_q1.status, cancelled_q1.node_id) == (
        q1.id,
        TaskStatus.CANCELLED,
        None,
    )
    assert_resource_conservation(service, {"node-a": 0, "node-b": 0})

    # Running task cancel triggers backfill of q2 onto node-b
    cancelled_t2 = service.cancel_task(t2.id)
    assert (cancelled_t2.id, cancelled_t2.status, cancelled_t2.node_name) == (
        t2.id,
        TaskStatus.CANCELLED,
        "node-b",
    )
    q2_after = service.get_task(q2.id)
    assert (q2_after.id, q2_after.status, q2_after.node_name) == (
        q2.id,
        TaskStatus.RUNNING,
        "node-b",
    )
    assert_resource_conservation(service, {"node-a": 0, "node-b": 0})

    # Complete t1 -> terminal
    completed_t1 = service.complete_task(t1.id)
    assert completed_t1.status == TaskStatus.COMPLETED
    assert_resource_conservation(service, {"node-a": 4, "node-b": 0})

    # Terminal repeat & cross transitions all raise InvalidTaskStateError and leave resources intact
    for task_id in (completed_t1.id, cancelled_q1.id, cancelled_t2.id):
        with pytest.raises(InvalidTaskStateError):
            service.complete_task(task_id)
        with pytest.raises(InvalidTaskStateError):
            service.cancel_task(task_id)

    assert_resource_conservation(service, {"node-a": 4, "node-b": 0})


def test_duplicate_names_allowed_and_missing_task_raises_not_found(service_env):
    service, _, _ = service_env

    a = service.submit_task("same-name", 1)
    b = service.submit_task("same-name", 1)
    assert a.id != b.id
    assert a.name == b.name == "same-name"

    with pytest.raises(TaskNotFoundError):
        service.get_task(9999)
    with pytest.raises(TaskNotFoundError):
        service.complete_task(9999)
    with pytest.raises(TaskNotFoundError):
        service.cancel_task(9999)


def test_idempotent_seed_and_sqlite_constraints(service_env):
    service, engine, session_factory = service_env

    t1 = service.submit_task("persist-me", 2)
    # Re-running init_db must not duplicate nodes or touch existing tasks
    init_db(engine, session_factory)
    assert [n.name for n in service.list_nodes()] == ["node-a", "node-b"]
    assert service.get_task(t1.id).name == "persist-me"

    # Foreign key enforcement
    with session_factory() as session:
        session.add(
            Task(
                name="bad-fk",
                required_gpus=1,
                status=TaskStatus.RUNNING.value,
                node_id=9999,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    # CHECK constraint: QUEUED cannot have node_id
    with session_factory() as session:
        session.add(
            Task(
                name="bad-queued-node",
                required_gpus=1,
                status=TaskStatus.QUEUED.value,
                node_id=1,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
