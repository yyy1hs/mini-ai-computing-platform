from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TaskStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class Base(DeclarativeBase):
    pass


class Node(Base):
    __tablename__ = "nodes"
    __table_args__ = (
        CheckConstraint("total_gpus > 0", name="ck_nodes_total_gpus_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    total_gpus: Mapped[int] = mapped_column(Integer, nullable=False)

    tasks: Mapped[list["Task"]] = relationship("Task", back_populates="node")


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "length(trim(name)) >= 1 AND length(name) <= 80",
            name="ck_tasks_name_length",
        ),
        CheckConstraint(
            "required_gpus >= 1 AND required_gpus <= 4",
            name="ck_tasks_required_gpus_range",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'CANCELLED')",
            name="ck_tasks_status_valid",
        ),
        CheckConstraint(
            "(status != 'QUEUED' OR node_id IS NULL) AND "
            "(status != 'RUNNING' OR node_id IS NOT NULL)",
            name="ck_tasks_status_node_consistency",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    required_gpus: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TaskStatus.QUEUED.value
    )
    node_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("nodes.id", ondelete="RESTRICT"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    node: Mapped[Node | None] = relationship("Node", back_populates="tasks")
