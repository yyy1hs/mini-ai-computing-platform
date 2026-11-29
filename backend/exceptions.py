from __future__ import annotations


class DomainError(Exception):
    """Base domain exception."""


class TaskNotFoundError(DomainError):
    """Raised when a task id does not exist."""

    def __init__(self, task_id: int) -> None:
        self.task_id = task_id
        super().__init__(f"Task {task_id} not found")


class InvalidTaskStateError(DomainError):
    """Raised when a requested task state transition is illegal."""

    def __init__(self, task_id: int, current_status: str, action: str) -> None:
        self.task_id = task_id
        self.current_status = current_status
        self.action = action
        super().__init__(
            f"Cannot {action} task {task_id} in status {current_status}"
        )
