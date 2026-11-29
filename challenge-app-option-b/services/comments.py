"""Comment orchestration, including the notification hook."""

from __future__ import annotations

from http.middleware.validate import http_error

from db.queries import comments as comments_queries
from db.queries import notes as notes_queries
from domain import comments as comments_domain

from services import notifications


def create_comment(db, raw):
    """Validate the body, confirm the note exists, insert and notify."""
    data = raw or {}
    clean_body = comments_domain.validate_comment_body(data.get("body"))
    note = notes_queries.get_note(db, data.get("note_id"))
    if not note:
        raise http_error(404, "note_not_found", "That note does not exist.")
    comment = comments_queries.create_comment(db, data.get("note_id"), data.get("author_id"), clean_body)
    notifications.enqueue_comment_notification(
        db,
        {"note": note, "comment": comment, "recipient_id": note["author_id"]},
    )
    return comment


def list_comments(db, note_id):
    """List comments chronologically, with no note-existence check."""
    return comments_queries.list_by_note(db, note_id)


def edit_comment(db, raw):
    """Update a comment only when it belongs to the signed-in user."""
    data = raw or {}
    clean_body = comments_domain.validate_comment_body(data.get("body"))
    updated = comments_queries.update_comment(db, data.get("comment_id"), data.get("author_id"), clean_body)
    if not updated:
        raise http_error(404, "comment_not_found", "No comment of yours with that id.")
    return updated


def remove_comment(db, raw):
    """Delete a comment only when it belongs to the signed-in user."""
    data = raw or {}
    removed = comments_queries.delete_comment(db, data.get("comment_id"), data.get("author_id"))
    if not removed:
        raise http_error(404, "comment_not_found", "No comment of yours with that id.")
    return True
