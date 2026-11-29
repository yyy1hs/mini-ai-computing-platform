from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.exceptions import InvalidTaskStateError, TaskNotFoundError
from backend.models import Node, Task, TaskStatus, utcnow


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class TaskRecord:
    id: int
    name: str
    required_gpus: int
    status: str
    node_id: int | None
    node_name: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class NodeRecord:
    id: int
    name: str
    total_gpus: int
    used_gpus: int
    available_gpus: int


class SchedulerService:
    """Single-process transactional GPU task scheduler using Best Fit with backfill."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._lock = threading.Lock()

    def submit_task(self, name: str, required_gpus: int) -> TaskRecord:
        cleaned_name = name.strip()
        with self._lock:
            with self._session_factory() as session:
                try:
                    now = utcnow()
                    task = Task(
                        name=cleaned_name,
                        required_gpus=required_gpus,
                        status=TaskStatus.QUEUED.value,
                        node_id=None,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(task)
                    session.flush()
                    self._reschedule_queued_tasks(session)
                    session.commit()
                    node_names = self._load_node_name_map(session)
                    return self._to_task_record(task, node_names)
                except Exception:
                    session.rollback()
                    raise

    def complete_task(self, task_id: int) -> TaskRecord:
        with self._lock:
            with self._session_factory() as session:
                try:
                    task = session.get(Task, task_id)
                    if task is None:
                        raise TaskNotFoundError(task_id)
                    if task.status != TaskStatus.RUNNING.value:
                        raise InvalidTaskStateError(task_id, task.status, "complete")

                    task.status = TaskStatus.COMPLETED.value
                    task.updated_at = utcnow()
                    session.flush()
                    self._reschedule_queued_tasks(session)
                    session.commit()
                    node_names = self._load_node_name_map(session)
                    return self._to_task_record(task, node_names)
                except Exception:
                    session.rollback()
                    raise

    def cancel_task(self, task_id: int) -> TaskRecord:
        with self._lock:
            with self._session_factory() as session:
                try:
                    task = session.get(Task, task_id)
                    if task is None:
                        raise TaskNotFoundError(task_id)
                    if task.status not in (
                        TaskStatus.QUEUED.value,
                        TaskStatus.RUNNING.value,
                    ):
                        raise InvalidTaskStateError(task_id, task.status, "cancel")

                    was_running = task.status == TaskStatus.RUNNING.value
                    task.status = TaskStatus.CANCELLED.value
                    task.updated_at = utcnow()
                    session.flush()
                    if was_running:
                        self._reschedule_queued_tasks(session)
                    session.commit()
                    node_names = self._load_node_name_map(session)
                    return self._to_task_record(task, node_names)
                except Exception:
                    session.rollback()
                    raise

    def list_tasks(self, status: TaskStatus | None = None) -> list[TaskRecord]:
        with self._session_factory() as session:
            stmt = select(Task).order_by(Task.id.desc())
            if status is not None:
                stmt = stmt.where(Task.status == status.value)
            tasks = session.scalars(stmt).all()
            node_names = self._load_node_name_map(session)
            return [self._to_task_record(t, node_names) for t in tasks]

    def get_task(self, task_id: int) -> TaskRecord:
        with self._session_factory() as session:
            task = session.get(Task, task_id)
            if task is None:
                raise TaskNotFoundError(task_id)
            node_names = self._load_node_name_map(session)
            return self._to_task_record(task, node_names)

    def list_nodes(self) -> list[NodeRecord]:
        with self._session_factory() as session:
            nodes = session.scalars(select(Node).order_by(Node.name.asc())).all()
            used_by_node = self._compute_used_gpus_by_node(session, nodes)
            return [
                NodeRecord(
                    id=node.id,
                    name=node.name,
                    total_gpus=node.total_gpus,
                    used_gpus=used_by_node[node.id],
                    available_gpus=node.total_gpus - used_by_node[node.id],
                )
                for node in nodes
            ]

    def _reschedule_queued_tasks(self, session: Session) -> None:
        """Scan QUEUED tasks in ascending id order with backfill and Best Fit placement.

        Caller MUST already hold self._lock and manage the surrounding transaction.
        """
        nodes = session.scalars(select(Node).order_by(Node.name.asc())).all()
        used_by_node = self._compute_used_gpus_by_node(session, nodes)
        available_by_node = {
            node.id: node.total_gpus - used_by_node[node.id] for node in nodes
        }

        queued_tasks = session.scalars(
            select(Task)
            .where(Task.status == TaskStatus.QUEUED.value)
            .order_by(Task.id.asc())
        ).all()

        for task in queued_tasks:
            candidates = [
                node
                for node in nodes
                if available_by_node[node.id] >= task.required_gpus
            ]
            if not candidates:
                continue

            chosen = min(
                candidates,
                key=lambda node: (
                    available_by_node[node.id] - task.required_gpus,
                    node.name,
                ),
            )
            task.status = TaskStatus.RUNNING.value
            task.node_id = chosen.id
            task.updated_at = utcnow()
            available_by_node[chosen.id] -= task.required_gpus

        session.flush()

    @staticmethod
    def _compute_used_gpus_by_node(
        session: Session, nodes: list[Node]
    ) -> dict[int, int]:
        used: dict[int, int] = {node.id: 0 for node in nodes}
        running_tasks = session.scalars(
            select(Task).where(Task.status == TaskStatus.RUNNING.value)
        ).all()
        for task in running_tasks:
            if task.node_id is not None and task.node_id in used:
                used[task.node_id] += task.required_gpus
        return used

    @staticmethod
    def _load_node_name_map(session: Session) -> dict[int, str]:
        nodes = session.scalars(select(Node)).all()
        return {node.id: node.name for node in nodes}

    @staticmethod
    def _to_task_record(task: Task, node_names: dict[int, str]) -> TaskRecord:
        return TaskRecord(
            id=task.id,
            name=task.name,
            required_gpus=task.required_gpus,
            status=task.status,
            node_id=task.node_id,
            node_name=node_names.get(task.node_id) if task.node_id is not None else None,
            created_at=_ensure_utc(task.created_at),
            updated_at=_ensure_utc(task.updated_at),
        )
