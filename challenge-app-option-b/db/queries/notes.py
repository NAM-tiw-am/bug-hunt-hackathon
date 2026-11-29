"""Note prepared statements (Option A: db/queries/notes.js)."""

from datetime import UTC, datetime

from domain.pagination import resolve_sort


def now_iso() -> str:
    """Return the current UTC time in the ISO-8601 millisecond ``Z`` format."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def list_notes(db, subject, sort, order, limit, offset=0):
    """List notes for the feed with author name and comment count.

    The ORDER BY fragment is assembled only from ``resolve_sort``'s whitelist
    output (a fixed column expression plus ``asc``/``desc``), never from raw
    caller input.
    """
    resolved = resolve_sort(sort, order)
    column = resolved["column"]
    direction = resolved["direction"]
    sql = (
        "SELECT n.*, u.name AS author_name, "
        "(SELECT count(*) FROM comments c WHERE c.note_id = n.id) AS comment_count "
        "FROM notes n LEFT JOIN users u ON u.id = n.author_id "
        "WHERE (? IS NULL OR n.subject = ?) "
        f"ORDER BY {column} {direction}, n.id ASC LIMIT ? OFFSET ?"
    )
    return db.execute(sql, (subject, subject, limit, offset)).fetchall()


def list_mine(db, author_id, limit):
    """List the caller's notes, newest first, with no id tie-break."""
    sql = (
        "SELECT n.*, u.name AS author_name, "
        "(SELECT count(*) FROM comments c WHERE c.note_id = n.id) AS comment_count "
        "FROM notes n LEFT JOIN users u ON u.id = n.author_id "
        "WHERE n.author_id = ? ORDER BY n.created_at DESC LIMIT ?"
    )
    return db.execute(sql, (author_id, limit)).fetchall()


def get_note(db, id):
    """Return one note with its author name, or None."""
    return db.execute(
        "SELECT n.*, u.name AS author_name FROM notes n LEFT JOIN users u ON u.id = n.author_id WHERE n.id = ?",
        (id,),
    ).fetchone()


def create_note(db, title, body, subject, author_id):
    """Insert a note and return it through ``get_note`` (no comment count)."""
    cursor = db.execute(
        "INSERT INTO notes (title, body, subject, author_id, created_at) VALUES (?, ?, ?, ?, ?)",
        (title, body, subject, author_id, now_iso()),
    )
    return get_note(db, cursor.lastrowid)


def update_note(db, id, author_id, title, body, subject):
    """Update a note only when it belongs to ``author_id``; return None otherwise.

    ``updated_at`` is deliberately not written here; the schema trigger owns it.
    """
    cursor = db.execute(
        "UPDATE notes SET title = ?, body = ?, subject = ? WHERE id = ? AND author_id = ?",
        (title, body, subject, id, author_id),
    )
    if cursor.rowcount == 0:
        return None
    return get_note(db, id)


def delete_note(db, id, author_id):
    """Delete a note only when it belongs to ``author_id``; return a bool."""
    cursor = db.execute("DELETE FROM notes WHERE id = ? AND author_id = ?", (id, author_id))
    return cursor.rowcount > 0


def count_notes(db):
    """Return the total number of notes."""
    return db.execute("SELECT count(*) AS n FROM notes").fetchone()["n"]
