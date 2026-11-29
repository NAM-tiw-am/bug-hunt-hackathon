"""Sort whitelist and paging clamps.

Caller input never reaches the ORDER BY clause verbatim: unknown sort keys
fall back to ``n.created_at``.
"""

from __future__ import annotations

import re
from http.middleware.validate import MAX_SAFE_INTEGER, _js_string, _js_string_falsy

SORT_COLUMNS = {
    "title": "n.title COLLATE NOCASE",
    "subject": "n.subject",
    "created_at": "n.created_at",
}

# ECMAScript WhiteSpace + <USP> (Zs category), including U+FEFF, plus the
# LineTerminators U+2028/U+2029 that parseInt trims. Python's ``\s`` also
# covers characters JS does not trim, such as U+0085 and U+001C.
_JS_WHITESPACE = r"[ \t\v\f\r\n\u00a0\ufeff\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]"
_PARSE_INT_RE = re.compile(rf"{_JS_WHITESPACE}*([+-]?[0-9]+)")


def parse_int(value: object) -> int | None:
    """Mirror ``Number.parseInt(value, 10)``; None stands in for NaN."""
    match = _PARSE_INT_RE.match(_js_string(value))
    if match is None:
        return None
    return int(match.group(1))


def resolve_sort(sort_key: object, order: object) -> dict:
    """Resolve a public sort key and order into a safe column and direction."""
    if isinstance(sort_key, str) and sort_key in SORT_COLUMNS:
        column = SORT_COLUMNS[sort_key]
    else:
        column = SORT_COLUMNS["created_at"]
    direction = "asc" if _js_string_falsy(order).lower() == "asc" else "desc"
    return {"column": column, "direction": direction}


def clamp_limit(limit: object, default_limit: int) -> int:
    n = parse_int(limit)
    if n is None or n <= 0:
        return default_limit
    return min(n, 100)


def clamp_offset(page: object, limit: int) -> int:
    n = parse_int(page)
    safe_page = n if (n is not None and n > 0) else 1
    offset = (safe_page - 1) * limit
    return min(max(offset, 0), MAX_SAFE_INTEGER)
