"""Subject slugs, note input sanitization and author trust rules.

Subjects are stored as lowercase slugs. Display labels are derived with
``title_case`` at serialization time and are never stored.
"""

from __future__ import annotations

import math
import re
from http.middleware.validate import _js_string_falsy, _js_trim, http_error

SUBJECT_SLUGS = ["networks", "databases", "algorithms", "systems"]

_HEX_NUMBER_RE = re.compile(r"[+-]?0[xX][0-9a-fA-F]+")
_BINARY_NUMBER_RE = re.compile(r"[+-]?0[bB][01]+")
_OCTAL_NUMBER_RE = re.compile(r"[+-]?0[oO][0-7]+")


def title_case(raw: object) -> str:
    value = _js_trim(_js_string_falsy(raw))
    if not value:
        return ""
    return value[0].upper() + value[1:]


def subject_label(slug: object) -> str:
    return title_case(slug)


def normalize_subject(raw: object) -> str:
    """The single gate between request input and a stored subject slug."""
    slug = _js_trim(_js_string_falsy(raw)).lower()
    if slug not in SUBJECT_SLUGS:
        raise http_error(400, "subject_invalid", f"Unknown subject: {slug or '(empty)'}")
    return slug


def _js_number(value: object) -> float:
    """Mirror JavaScript ``Number(value)`` for the values this gate sees."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        if _HEX_NUMBER_RE.fullmatch(text):
            return float(int(text, 16))
        if _BINARY_NUMBER_RE.fullmatch(text):
            return float(int(text, 2))
        if _OCTAL_NUMBER_RE.fullmatch(text):
            return float(int(text, 8))
        try:
            return float(text)
        except ValueError:
            return float("nan")
    return float("nan")


def trusted_author_id(value: object) -> int | None:
    """Return a positive integer author id, or None for anything else."""
    number = _js_number(value)
    if math.isfinite(number) and number.is_integer() and number > 0:
        return int(number)
    return None


def sanitize_note_input(raw: dict) -> dict:
    return {
        "title": _js_trim(_js_string_falsy(raw.get("title"))),
        "body": _js_trim(_js_string_falsy(raw.get("body"))),
        "subject": normalize_subject(raw.get("subject")),
        "author_id": trusted_author_id(raw.get("author_id")),
    }
