"""Public note shapes (Option A: http/serializers/note.js)."""

from __future__ import annotations

from datetime import UTC, datetime
from http.middleware.validate import _js_string_falsy
from http.serializers.user import _field, serialize_author
from typing import Any

from domain.notes import subject_label


def _iso_string(value: Any) -> str | None:
    """Mirror ``new Date(value).toISOString()`` for a stored timestamp."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def serialize_note(row: Any, tags: Any = None) -> dict[str, Any]:
    """Project a wide note row, omitting falsy and unselected fields."""
    note: dict[str, Any] = {
        "id": _field(row, "id"),
        "title": _field(row, "title"),
        "body": _field(row, "body"),
        "subject": _field(row, "subject"),
        "subject_label": subject_label(_field(row, "subject")),
        **serialize_author(row),
        "created_at": _field(row, "created_at"),
    }
    updated_at = _iso_string(_field(row, "updated_at"))
    if updated_at:
        note["updated_at"] = updated_at
    comment_count = _field(row, "comment_count")
    if comment_count is not None:
        note["comment_count"] = comment_count
    if tags is not None:
        note["tags"] = tags
    return note


def _js_slice(value: str, limit: int) -> str:
    """Mirror JavaScript ``String.prototype.slice(0, limit)`` in UTF-16 units.

    ``surrogatepass`` keeps lone surrogates (possible after JSON decoding) as
    one code unit each, the same as a JavaScript string. Slicing the encoded
    byte string at ``limit * 2`` therefore matches the native ``slice`` even
    when a surrogate pair straddles the boundary.
    """
    raw = value.encode("utf-16-le", errors="surrogatepass")
    return raw[: limit * 2].decode("utf-16-le", errors="surrogatepass")


def serialize_note_summary(row: Any) -> dict[str, Any]:
    """Return a note without ``body`` plus a 140 character ``excerpt``."""
    note = serialize_note(row)
    body = note.pop("body")
    note["excerpt"] = _js_slice(_js_string_falsy(body), 140)
    return note
