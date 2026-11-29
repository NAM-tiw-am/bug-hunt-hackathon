"""Bookmark prepared statements (Option A: db/queries/bookmarks.js)."""

from datetime import UTC, datetime


def now_iso() -> str:
    """Return the current UTC time in the ISO-8601 millisecond ``Z`` format."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def add_bookmark(db, user_id, note_id):
    """Add a bookmark idempotently and return ``{"bookmarked": True}``.

    The ``bookmarks_user_note_uq`` unique index coalesces duplicate adds.
    """
    db.execute(
        "INSERT INTO bookmarks (user_id, note_id, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
        (user_id, note_id, now_iso()),
    )
    return {"bookmarked": True}


def remove_bookmark(db, user_id, note_id):
    """Remove a bookmark and return ``{"bookmarked": False}``."""
    db.execute("DELETE FROM bookmarks WHERE user_id = ? AND note_id = ?", (user_id, note_id))
    return {"bookmarked": False}


def list_bookmarks(db, user_id):
    """Return the caller's bookmarks with note title and subject, newest first."""
    return db.execute(
        "SELECT b.note_id, b.created_at AS bookmarked_at, n.title, n.subject "
        "FROM bookmarks b JOIN notes n ON n.id = b.note_id WHERE b.user_id = ? ORDER BY b.created_at DESC",
        (user_id,),
    ).fetchall()


def count_bookmarks(db, user_id):
    """Return the caller's bookmark count."""
    return db.execute("SELECT count(*) AS n FROM bookmarks WHERE user_id = ?", (user_id,)).fetchone()["n"]
