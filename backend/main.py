from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

from backend.config import resolve_db_path


def create_app(db_path: str | Path | None = None) -> FastAPI:
    resolved_db = resolve_db_path(db_path)

    app = FastAPI(
        title="Mini AI Computing Platform",
        version="0.1.0",
    )
    app.state.db_path = str(resolved_db)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": "mini-ai-computing-platform",
        }

    return app


app = create_app()
