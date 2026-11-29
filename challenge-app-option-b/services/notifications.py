"""Outbox enqueueing and the per-recipient digest view."""

from __future__ import annotations

from db.queries import outbox as outbox_queries


def enqueue_comment_notification(db, raw):
    """Queue one row for the note author, except on self-comments.

    A deleted note author leaves a NULL recipient, so there is nobody to
    notify and no row is written.
    """
    data = raw or {}
    note = data.get("note")
    comment = data.get("comment")
    recipient_id = data.get("recipient_id")
    if recipient_id is None or recipient_id == comment["author_id"]:
        return None
    return outbox_queries.insert_outbox(db, note["id"], comment["id"], recipient_id)


def digest_for(db, user_id):
    """Return the recipient's twenty newest digests."""
    return db.execute(
        "SELECT * FROM digests WHERE recipient_id = ? ORDER BY id DESC LIMIT 20",
        (user_id,),
    ).fetchall()
