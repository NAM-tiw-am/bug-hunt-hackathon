"""Schema migrations for the Marina database.

Table definitions mirror db/schema.sql. A legacy table is rebuilt from these
statements so an upgraded database has the same columns, foreign keys and
cascade behaviour as a fresh one. Keep both files in sync.
"""

import sqlite3
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

TABLE_SQL = {
    "users": (
        "CREATE TABLE IF NOT EXISTS users ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, "
        "password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)"
    ),
    "sessions": (
        "CREATE TABLE IF NOT EXISTS sessions ("
        "id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "created_at TEXT NOT NULL, expires_at TEXT NOT NULL)"
    ),
    "notices": (
        "CREATE TABLE IF NOT EXISTS notices ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL)"
    ),
    "notes": (
        "CREATE TABLE IF NOT EXISTS notes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, subject TEXT NOT NULL, "
        "author_id INTEGER REFERENCES users(id) ON DELETE SET NULL, updated_at TEXT, created_at TEXT NOT NULL)"
    ),
    "comments": (
        "CREATE TABLE IF NOT EXISTS comments ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, "
        "author_id INTEGER REFERENCES users(id) ON DELETE SET NULL, body TEXT NOT NULL, created_at TEXT NOT NULL)"
    ),
    "tags": (
        "CREATE TABLE IF NOT EXISTS tags ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)"
    ),
    "note_tags": (
        "CREATE TABLE IF NOT EXISTS note_tags ("
        "note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, "
        "tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE, PRIMARY KEY (note_id, tag_id))"
    ),
    "bookmarks": (
        "CREATE TABLE IF NOT EXISTS bookmarks ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, created_at TEXT NOT NULL)"
    ),
    "outbox": (
        "CREATE TABLE IF NOT EXISTS outbox ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, "
        "comment_id INTEGER REFERENCES comments(id) ON DELETE SET NULL, "
        "recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "created_at TEXT NOT NULL, processed_at TEXT)"
    ),
    "digests": (
        "CREATE TABLE IF NOT EXISTS digests ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "note_title TEXT NOT NULL, comment_count INTEGER NOT NULL, period_start TEXT NOT NULL, "
        "period_end TEXT NOT NULL, created_at TEXT NOT NULL)"
    ),
    "moderation_queue": (
        "CREATE TABLE IF NOT EXISTS moderation_queue ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, target_id INTEGER, reason TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL)"
    ),
}

BOOKMARKS_INDEX_SQL = "CREATE UNIQUE INDEX IF NOT EXISTS bookmarks_user_note_uq ON bookmarks (user_id, note_id)"
STAGED_SUFFIX = "__marina_v4"


@dataclass(frozen=True)
class Migration:
    """An ordered migration entry.

    Key access is supported so callers can use either ``migration.id`` or
    ``migration["id"]``, matching the object shape used in db/migrate.js.
    """

    id: str
    up: Callable[[sqlite3.Connection], None]

    def __getitem__(self, key: str) -> str | Callable[[sqlite3.Connection], None]:
        if key in ("id", "up"):
            return getattr(self, key)
        raise KeyError(key)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def table_exists(db: sqlite3.Connection, name: str) -> bool:
    row = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()
    return row is not None


def column_names(db: sqlite3.Connection, name: str) -> list[str]:
    return [row[1] for row in db.execute(f"PRAGMA table_info({name})").fetchall()]


def ensure_table(db: sqlite3.Connection, name: str, *, rebuild: bool = False) -> None:
    """Recreate a table from TABLE_SQL, keeping columns shared with the old shape."""
    sql = TABLE_SQL[name]
    staged = name + STAGED_SUFFIX
    if table_exists(db, staged):
        if table_exists(db, name):
            # An interrupted rebuild left a staged copy and the target is
            # intact: discard the copy and rebuild again from current rows.
            db.execute("DROP TABLE " + staged)
        else:
            # The target was already dropped. Restore the staged copy so no
            # rows are lost; a later pass can rebuild it.
            db.execute("ALTER TABLE " + staged + " RENAME TO " + name)
            return
    if not table_exists(db, name):
        db.execute(sql)
        return
    if not rebuild:
        return
    db.execute(sql.replace("IF NOT EXISTS " + name, staged))
    old_columns = column_names(db, name)
    new_columns = column_names(db, staged)
    shared = [column for column in old_columns if column in new_columns]
    if shared:
        columns = ", ".join(shared)
        db.execute("INSERT INTO " + staged + " (" + columns + ") SELECT " + columns + " FROM " + name)
    db.execute("DROP TABLE " + name)
    db.execute("ALTER TABLE " + staged + " RENAME TO " + name)


def _initial_tables(db: sqlite3.Connection) -> None:
    ensure_table(db, "users")
    ensure_table(db, "sessions")
    ensure_table(db, "notes", rebuild=True)
    ensure_table(db, "comments", rebuild=True)


def _tags_and_bookmarks(db: sqlite3.Connection) -> None:
    ensure_table(db, "tags")
    ensure_table(db, "note_tags", rebuild=True)
    ensure_table(db, "bookmarks", rebuild=True)
    db.execute(BOOKMARKS_INDEX_SQL)


def _outbox_and_digests(db: sqlite3.Connection) -> None:
    ensure_table(db, "notices")
    ensure_table(db, "outbox", rebuild=True)
    ensure_table(db, "digests", rebuild=True)
    ensure_table(db, "moderation_queue")


def _notes_updated_at(db: sqlite3.Connection) -> None:
    # Older notes tables lack the updated_at column. Fresh databases already
    # have it from db/schema.sql, so the pragma check keeps both paths safe.
    if "updated_at" not in column_names(db, "notes"):
        db.execute("ALTER TABLE notes ADD COLUMN updated_at TEXT")
    db.execute(BOOKMARKS_INDEX_SQL)


# Schema history. Fresh databases are created straight from db/schema.sql and
# every migration below is marked applied without running. Databases created
# before schema v4 run the pending migrations in order.
MIGRATIONS = [
    Migration("001_initial_tables", _initial_tables),
    Migration("002_tags_and_bookmarks", _tags_and_bookmarks),
    Migration("003_outbox_and_digests", _outbox_and_digests),
    Migration("004_notes_updated_at", _notes_updated_at),
]


def init_schema(db: sqlite3.Connection) -> None:
    schema_sql = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    # Freshness must be decided before schema.sql runs: otherwise an old users
    # table makes IF NOT EXISTS skip every existing table and hides pending
    # migrations.
    fresh = not table_exists(db, "users")

    db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (id TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    applied = {row[0] for row in db.execute("SELECT id FROM schema_migrations").fetchall()}

    if fresh:
        db.executescript(schema_sql)
        for migration in MIGRATIONS:
            if migration.id not in applied:
                db.execute(
                    "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
                    (migration.id, now_iso()),
                )
        return

    # Existing database, including one with an empty schema_migrations table:
    # bring old tables up to date first, then install anything schema.sql adds.
    foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        # All pending migrations commit together: a crash cannot leave a schema
        # where some tables were rebuilt but their markers were not.
        db.execute("BEGIN IMMEDIATE")
        committed = False
        try:
            for migration in MIGRATIONS:
                if migration.id not in applied:
                    migration.up(db)
                    db.execute(
                        "INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)",
                        (migration.id, now_iso()),
                    )
            db.execute("COMMIT")
            committed = True
        finally:
            if not committed:
                with suppress(sqlite3.OperationalError):
                    db.execute("ROLLBACK")
    finally:
        if foreign_keys:
            db.execute("PRAGMA foreign_keys = ON")
    db.executescript(schema_sql)
