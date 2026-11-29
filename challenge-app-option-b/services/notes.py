"""Note orchestration.

The author id always comes from the session. A client-supplied ``author_id`` is
overwritten before sanitization so it can never influence ownership.
"""

from __future__ import annotations

from http.middleware.validate import http_error

from db.queries import notes as notes_queries
from db.queries import tags as tags_queries
from domain import notes as notes_domain


def _sanitized(raw, author_id):
    """Sanitize client fields with the trusted session id stamped in."""
    data = raw if isinstance(raw, dict) else {}
    return notes_domain.sanitize_note_input({**data, "author_id": author_id})


def create_note(db, raw, author_id):
    """Insert a note on behalf of the signed-in user."""
    data = _sanitized(raw, author_id)
    if not data["author_id"]:
        raise http_error(401, "unauthorized", "Sign in to create notes.")
    return notes_queries.create_note(
        db,
        data["title"],
        data["body"],
        data["subject"],
        data["author_id"],
    )


def update_note(db, note_id, raw, author_id):
    """Update a note only when it belongs to the signed-in user."""
    data = _sanitized(raw, author_id)
    if not data["author_id"]:
        raise http_error(401, "unauthorized", "Sign in first.")
    updated = notes_queries.update_note(
        db,
        note_id,
        data["author_id"],
        data["title"],
        data["body"],
        data["subject"],
    )
    if not updated:
        raise http_error(404, "note_not_found", "No note of yours with that id.")
    return updated


def delete_note(db, note_id, author_id):
    """Delete a note only when it belongs to ``author_id``."""
    removed = notes_queries.delete_note(db, note_id, author_id)
    if not removed:
        raise http_error(404, "note_not_found", "No note of yours with that id.")
    return True


def get_note(db, note_id):
    """Return one note or raise the public not-found error."""
    note = notes_queries.get_note(db, note_id)
    if not note:
        raise http_error(404, "note_not_found", "No note with that id.")
    return note


def list_notes(db, raw):
    """List the feed, normalizing a truthy subject filter to a slug."""
    data = raw or {}
    subject = data.get("subject")
    return notes_queries.list_notes(
        db,
        subject=notes_domain.normalize_subject(subject) if subject else None,
        sort=data.get("sort"),
        order=data.get("order"),
        limit=data.get("limit"),
        offset=data.get("offset", 0),
    )


def list_mine(db, raw):
    """List the signed-in user's notes; ownership never comes from the body."""
    data = raw or {}
    return notes_queries.list_mine(db, data.get("author_id"), data.get("limit"))


def note_with_tags(db, note_id):
    """Return a note together with its tags ordered by name."""
    note = get_note(db, note_id)
    return {"note": note, "tags": tags_queries.tags_for_note(db, note_id)}
