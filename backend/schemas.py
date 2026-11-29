from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

from backend.models import TaskStatus


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: StrictStr
    required_gpus: StrictInt = Field(ge=1, le=4)

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("name must be a string")
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 80):
            raise ValueError("name must be 1 to 80 characters after trimming whitespace")
        return cleaned

    @field_validator("required_gpus", mode="before")
    @classmethod
    def validate_required_gpus(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("required_gpus must be an integer between 1 and 4")
        return value


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    required_gpus: int
    status: TaskStatus
    node_id: int | None
    node_name: str | None
    created_at: datetime
    updated_at: datetime


class NodeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    total_gpus: int
    used_gpus: int
    available_gpus: int
