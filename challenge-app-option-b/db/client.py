"""SQLite connections: one shared for requests, one dedicated to the worker."""

import os
import sqlite3

from config import env

from db.migrate import init_schema

_singleton: sqlite3.Connection | None = None

# Bound how long the worker waits for a write lock held by a request. Without
# a limit a busy worker could block forever; with it, the worker's exception
# handler logs a "database is locked" error instead of hanging the app.
WORKER_BUSY_TIMEOUT_SECONDS = 5.0


def resolve_db_file() -> str:
    """Return the configured SQLite path, creating its parent directory."""
    file = env.database_file
    if file == ":memory:" or file.startswith("file:"):
        return file
    absolute = os.path.abspath(os.path.join(os.getcwd(), file))
    os.makedirs(os.path.dirname(absolute), exist_ok=True)
    return absolute


def open_db() -> sqlite3.Connection:
    """Open or reuse the process-wide SQLite connection."""
    global _singleton
    if _singleton is not None:
        return _singleton
    db = sqlite3.connect(resolve_db_file(), check_same_thread=False, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    init_schema(db)
    _singleton = db
    return db


def open_worker_db() -> sqlite3.Connection:
    """Open a dedicated SQLite connection for the digest worker.

    The worker holds BEGIN IMMEDIATE on this connection while FastAPI sync
    handlers run on the shared connection from open_db(). Keeping the two
    connections separate stops a worker ROLLBACK from erasing request writes
    that were committed on the shared connection.
    """
    db = sqlite3.connect(
        resolve_db_file(),
        check_same_thread=False,
        isolation_level=None,
        timeout=WORKER_BUSY_TIMEOUT_SECONDS,
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    init_schema(db)
    return db


def close_worker_db(db: sqlite3.Connection) -> None:
    """Close a connection returned by open_worker_db()."""
    db.close()


def close_db() -> None:
    """Close the cached connection. The next open_db() starts fresh."""
    global _singleton
    if _singleton is not None:
        _singleton.close()
        _singleton = None


def reset_db_for_test() -> None:
    """Test helper: forget the cached connection so the next open starts fresh."""
    close_db()
