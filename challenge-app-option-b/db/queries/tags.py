"""Tag prepared statements (Option A: db/queries/tags.js)."""

import math
from datetime import UTC, datetime


def now_iso() -> str:
    """Return the current UTC time in the ISO-8601 millisecond ``Z`` format."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _js_number(value):
    """Approximate JavaScript ``Number(value)`` for the ``get_tag`` id guard.

    JavaScript coerces ``null``/``""`` to 0 and non-numeric strings to NaN;
    both must be rejected by the integer-and-positive check below.
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            return int(text, 10)
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return float("nan")
    return float("nan")


def get_tag(db, id):
    """Return one tag by id, or None when the id is not a positive integer."""
    n = _js_number(id)
    if not math.isfinite(n) or int(n) != n or n <= 0:
        return None
    return db.execute("SELECT * FROM tags WHERE id = ?", (int(n),)).fetchone()


def find_tag_by_name(db, name):
    """Return one tag by its unique name, or None."""
    return db.execute("SELECT * FROM tags WHERE name = ?", (name,)).fetchone()


def create_tag(db, name):
    """Insert a tag and return it through ``get_tag``."""
    cursor = db.execute("INSERT INTO tags (name, created_at) VALUES (?, ?)", (name, now_iso()))
    return get_tag(db, cursor.lastrowid)


def list_tags(db):
    """Return all tags with their note counts, ordered by name."""
    return db.execute(
        "SELECT t.*, (SELECT count(*) FROM note_tags nt WHERE nt.tag_id = t.id) AS note_count "
        "FROM tags t ORDER BY t.name ASC"
    ).fetchall()


def attach_tag(db, note_id, tag_id):
    """Attach a note to a tag; return whether a new row was inserted.

    The composite primary key plus ``ON CONFLICT DO NOTHING`` makes a
    re-attach a no-op.
    """
    cursor = db.execute(
        "INSERT INTO note_tags (note_id, tag_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
        (note_id, tag_id),
    )
    return cursor.rowcount > 0


def tags_for_note(db, note_id):
    """Return the note's tags as ``{id, name}`` rows ordered by name."""
    return db.execute(
        "SELECT t.id, t.name FROM note_tags nt JOIN tags t ON t.id = nt.tag_id WHERE nt.note_id = ? ORDER BY t.name ASC",
        (note_id,),
    ).fetchall()


def list_notes_by_tag(db, tag_id, limit):
    """Return notes carrying a tag, newest first, with author names."""
    return db.execute(
        "SELECT n.*, u.name AS author_name FROM note_tags nt "
        "JOIN notes n ON n.id = nt.note_id LEFT JOIN users u ON u.id = n.author_id "
        "WHERE nt.tag_id = ? ORDER BY n.created_at DESC LIMIT ?",
        (tag_id, limit),
    ).fetchall()
