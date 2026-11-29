"""Bookmark orchestration for the single toggle endpoint."""

from __future__ import annotations

from http.middleware.validate import http_error

from db.queries import bookmarks as bookmarks_queries
from db.queries import notes as notes_queries


def set_bookmark(db, raw):
    """Add or remove a bookmark after confirming the note exists.

    Only the literal string ``"remove"`` removes; every other action adds.
    """
    data = raw or {}
    note = notes_queries.get_note(db, data.get("note_id"))
    if not note:
        raise http_error(404, "note_not_found", "That note does not exist.")
    if data.get("action") == "remove":
        result = bookmarks_queries.remove_bookmark(db, data.get("user_id"), data.get("note_id"))
    else:
        result = bookmarks_queries.add_bookmark(db, data.get("user_id"), data.get("note_id"))
    return {**result, "note_title": note["title"]}


def list_bookmarks(db, user_id):
    """Return the signed-in user's bookmarks, newest first."""
    return bookmarks_queries.list_bookmarks(db, user_id)


def count_bookmarks(db, user_id):
    """Return the signed-in user's bookmark count."""
    return bookmarks_queries.count_bookmarks(db, user_id)
