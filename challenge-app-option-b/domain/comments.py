"""Comment body validation."""

from __future__ import annotations

from http.middleware.validate import _js_length, _js_nullish_string, _js_trim, http_error


def validate_comment_body(body: object) -> str:
    trimmed = _js_trim(_js_nullish_string(body))
    length = _js_length(trimmed)
    if length < 1:
        raise http_error(400, "body_required", "Comments need a body.")
    if length > 2000:
        raise http_error(400, "body_too_long", "Comments are capped at 2000 characters.")
    return trimmed
