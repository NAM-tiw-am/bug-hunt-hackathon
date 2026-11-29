"""Public comment shape (Option A: http/serializers/comment.js)."""

from __future__ import annotations

from http.serializers.user import _field, serialize_author
from typing import Any


def serialize_comment(row: Any) -> dict[str, Any]:
    """Project a comment row joined with its author name."""
    return {
        "id": _field(row, "id"),
        "note_id": _field(row, "note_id"),
        "body": _field(row, "body"),
        **serialize_author(row),
        "created_at": _field(row, "created_at"),
    }
