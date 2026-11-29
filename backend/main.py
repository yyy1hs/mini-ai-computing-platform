from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, status

from backend.config import resolve_db_path
from backend.database import create_db_engine, create_session_factory, init_db
from backend.exceptions import InvalidTaskStateError, TaskNotFoundError
from backend.models import TaskStatus
from backend.schemas import NodeResponse, TaskCreate, TaskResponse
from backend.service import SchedulerService


def create_app(db_path: str | Path | None = None) -> FastAPI:
    resolved_db = resolve_db_path(db_path)
    engine = create_db_engine(resolved_db)
    session_factory = create_session_factory(engine)
    init_db(engine, session_factory)
    service = SchedulerService(session_factory)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="Mini AI Computing Platform",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.db_path = str(resolved_db)
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.service = service

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": "mini-ai-computing-platform",
        }

    @app.post(
        "/api/tasks",
        response_model=TaskResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def create_task(payload: TaskCreate) -> TaskResponse:
        record = service.submit_task(payload.name, payload.required_gpus)
        return TaskResponse.model_validate(record)

    @app.get("/api/tasks", response_model=list[TaskResponse])
    def list_tasks(
        task_status: TaskStatus | None = Query(default=None, alias="status"),
    ) -> list[TaskResponse]:
        records = service.list_tasks(status=task_status)
        return [TaskResponse.model_validate(r) for r in records]

    @app.get("/api/tasks/{task_id}", response_model=TaskResponse)
    def get_task(task_id: int) -> TaskResponse:
        try:
            record = service.get_task(task_id)
        except TaskNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        return TaskResponse.model_validate(record)

    @app.post("/api/tasks/{task_id}/complete", response_model=TaskResponse)
    def complete_task(task_id: int) -> TaskResponse:
        try:
            record = service.complete_task(task_id)
        except TaskNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except InvalidTaskStateError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        return TaskResponse.model_validate(record)

    @app.post("/api/tasks/{task_id}/cancel", response_model=TaskResponse)
    def cancel_task(task_id: int) -> TaskResponse:
        try:
            record = service.cancel_task(task_id)
        except TaskNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except InvalidTaskStateError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        return TaskResponse.model_validate(record)

    @app.get("/api/nodes", response_model=list[NodeResponse])
    def list_nodes() -> list[NodeResponse]:
        records = service.list_nodes()
        return [NodeResponse.model_validate(r) for r in records]

    return app


app = create_app()
