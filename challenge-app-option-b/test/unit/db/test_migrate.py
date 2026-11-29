"""Migration parity tests (Option A: test/unit/db/migrate.test.js)."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from db.migrate import MIGRATIONS, init_schema

SCHEMA_SQL = (Path(__file__).resolve().parents[3] / "db" / "schema.sql").read_text(encoding="utf-8")

# The pre-v4 shape has no cascading foreign keys and no notes.updated_at.
LEGACY_SQL = """
  CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
  );
  CREATE TABLE sessions (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL, expires_at TEXT NOT NULL
  );
  CREATE TABLE notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL,
    subject TEXT NOT NULL, author_id INTEGER REFERENCES users(id), created_at TEXT NOT NULL
  );
  CREATE TABLE comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id),
    author_id INTEGER REFERENCES users(id), body TEXT NOT NULL, created_at TEXT NOT NULL
  );
  CREATE TABLE tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
  );
  CREATE TABLE note_tags (
    note_id INTEGER NOT NULL REFERENCES notes(id), tag_id INTEGER NOT NULL REFERENCES tags(id),
    PRIMARY KEY (note_id, tag_id)
  );
  CREATE TABLE bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
    note_id INTEGER NOT NULL REFERENCES notes(id), created_at TEXT NOT NULL
  );
  CREATE TABLE outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id),
    comment_id INTEGER REFERENCES comments(id), recipient_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL, processed_at TEXT
  );
  CREATE TABLE digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, recipient_id INTEGER NOT NULL REFERENCES users(id),
    note_title TEXT NOT NULL, comment_count INTEGER NOT NULL, period_start TEXT NOT NULL,
    period_end TEXT NOT NULL, created_at TEXT NOT NULL
  );
  CREATE TABLE schema_migrations (id TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
"""

FK_TABLES = ["notes", "comments", "bookmarks", "outbox", "note_tags", "digests"]


def _foreign_keys(db: sqlite3.Connection, table: str) -> tuple[tuple[Any, ...], ...]:
    return tuple(tuple(row) for row in db.execute(f"PRAGMA foreign_key_list({table})").fetchall())


def test_init_schema_brings_a_legacy_v3_database_to_parity_with_a_fresh_one() -> None:
    """All four migrations run and rebuilt tables match a fresh schema."""
    directory = tempfile.mkdtemp(prefix="marina-migrate-")
    legacy: sqlite3.Connection | None = None
    fresh: sqlite3.Connection | None = None
    try:
        legacy = sqlite3.connect(str(Path(directory) / "legacy.sqlite"), isolation_level=None)
        legacy.execute("PRAGMA foreign_keys = ON")
        legacy.executescript(LEGACY_SQL)
        init_schema(legacy)

        fresh = sqlite3.connect(":memory:", isolation_level=None)
        fresh.executescript(SCHEMA_SQL)

        recorded = [row[0] for row in legacy.execute("SELECT id FROM schema_migrations ORDER BY id").fetchall()]
        assert recorded == [migration.id for migration in MIGRATIONS], "all four migrations are recorded"

        columns = [row[1] for row in legacy.execute("PRAGMA table_info(notes)").fetchall()]
        assert "updated_at" in columns, "notes.updated_at exists after the upgrade"

        for table in FK_TABLES:
            assert _foreign_keys(legacy, table) == _foreign_keys(fresh, table), (
                f"{table} foreign keys match a fresh schema"
            )

        staged = legacy.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE '%__marina_v4'"
        ).fetchall()
        assert staged == [], "no staged rebuild table remains"
    finally:
        if legacy is not None:
            legacy.close()
        if fresh is not None:
            fresh.close()
        shutil.rmtree(directory, ignore_errors=True)
