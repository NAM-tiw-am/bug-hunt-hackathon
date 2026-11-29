"""Outbox prepared statements (Option A: db/queries/outbox.js)."""

from datetime import UTC, datetime
from http.middleware.validate import http_error


def now_iso() -> str:
    """Return the current UTC time in the ISO-8601 millisecond ``Z`` format."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def insert_outbox(db, note_id, comment_id, recipient_id):
    """Insert one pending notification row and return its id.

    ``recipient_id`` is NOT NULL in the schema and every digest is grouped by
    recipient, so a falsy recipient is a programming error, not a no-op.
    """
    if not recipient_id:
        raise http_error(500, "outbox_invalid", "Outbox rows always carry a recipient.")
    cursor = db.execute(
        "INSERT INTO outbox (note_id, comment_id, recipient_id, created_at) VALUES (?, ?, ?, ?)",
        (note_id, comment_id, recipient_id, now_iso()),
    )
    return cursor.lastrowid


def pending_rows(db):
    """Return every unprocessed outbox row in id order."""
    return db.execute("SELECT * FROM outbox WHERE processed_at IS NULL ORDER BY id ASC").fetchall()


def mark_processed(db, ids):
    """Stamp each listed outbox row processed with a fresh timestamp per row."""
    statement = "UPDATE outbox SET processed_at = ? WHERE id = ?"
    for id in ids:
        db.execute(statement, (now_iso(), id))
