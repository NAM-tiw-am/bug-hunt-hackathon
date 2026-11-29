"""Comment prepared statements (Option A: db/queries/comments.js)."""

from datetime import UTC, datetime


def now_iso() -> str:
    """Return the current UTC time in the ISO-8601 millisecond ``Z`` format."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def list_by_note(db, note_id):
    """Return every comment on a note in chronological order.

    There is deliberately no note-existence check; an unknown note yields an
    empty list.
    """
    return db.execute(
        "SELECT c.*, u.name AS author_name FROM comments c LEFT JOIN users u ON u.id = c.author_id "
        "WHERE c.note_id = ? ORDER BY c.created_at ASC, c.id ASC",
        (note_id,),
    ).fetchall()


def get_comment(db, id):
    """Return one comment with its author name, or None."""
    return db.execute(
        "SELECT c.*, u.name AS author_name FROM comments c LEFT JOIN users u ON u.id = c.author_id WHERE c.id = ?",
        (id,),
    ).fetchone()


def create_comment(db, note_id, author_id, body):
    """Insert a comment and return it through ``get_comment``."""
    cursor = db.execute(
        "INSERT INTO comments (note_id, author_id, body, created_at) VALUES (?, ?, ?, ?)",
        (note_id, author_id, body, now_iso()),
    )
    return get_comment(db, cursor.lastrowid)


def update_comment(db, id, author_id, body):
    """Update a comment only when it belongs to ``author_id``; return None otherwise."""
    cursor = db.execute("UPDATE comments SET body = ? WHERE id = ? AND author_id = ?", (body, id, author_id))
    if cursor.rowcount == 0:
        return None
    return get_comment(db, id)


def delete_comment(db, id, author_id):
    """Delete a comment only when it belongs to ``author_id``; return a bool."""
    cursor = db.execute("DELETE FROM comments WHERE id = ? AND author_id = ?", (id, author_id))
    return cursor.rowcount > 0


def count_comments(db):
    """Return the total number of comments."""
    return db.execute("SELECT count(*) AS n FROM comments").fetchone()["n"]
