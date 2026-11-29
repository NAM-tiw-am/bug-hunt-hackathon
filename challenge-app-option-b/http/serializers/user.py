"""Public user and author shapes (Option A: http/serializers/user.js)."""

from __future__ import annotations

from typing import Any


def _field(row: Any, name: str) -> Any:
    """Read a column from a mapping-like row, returning None when absent."""
    try:
        return row[name]
    except (KeyError, IndexError, TypeError):
        return None


def serialize_user(row: Any) -> dict[str, Any]:
    """Project a user row to the public shape.

    ``is_admin`` and ``password_hash`` never leave the server.
    """
    return {
        "id": _field(row, "id"),
        "email": _field(row, "email"),
        "name": _field(row, "name"),
        "created_at": _field(row, "created_at"),
    }


def serialize_author(row: Any) -> dict[str, Any]:
    """Project the author block joined onto note and comment rows."""
    return {
        "author_id": _field(row, "author_id"),
        "author_name": _field(row, "author_name"),
    }
