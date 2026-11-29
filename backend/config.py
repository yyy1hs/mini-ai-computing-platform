from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "var" / "platform.db"


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve SQLite database path with precedence:
    1. Explicit db_path argument
    2. DB_PATH environment variable
    3. Default <repo_root>/var/platform.db
    Ensures parent directory exists.
    """
    if db_path is not None and str(db_path).strip() != "":
        resolved = Path(db_path).expanduser().resolve()
    else:
        env_path = os.environ.get("DB_PATH", "").strip()
        if env_path:
            resolved = Path(env_path).expanduser().resolve()
        else:
            resolved = DEFAULT_DB_PATH.resolve()

    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved
