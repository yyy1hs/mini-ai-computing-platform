from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from backend.models import Base, Node

DEFAULT_NODES: tuple[tuple[str, int], ...] = (
    ("node-a", 4),
    ("node-b", 2),
)


def create_db_engine(db_path: Path) -> Engine:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def init_db(engine: Engine, session_factory: sessionmaker[Session]) -> None:
    """Create tables and idempotently seed nodes without touching existing tasks."""
    Base.metadata.create_all(bind=engine)
    with session_factory() as session:
        existing_names = set(session.scalars(select(Node.name)).all())
        added = False
        for name, total_gpus in DEFAULT_NODES:
            if name not in existing_names:
                session.add(Node(name=name, total_gpus=total_gpus))
                added = True
        if added:
            session.commit()
