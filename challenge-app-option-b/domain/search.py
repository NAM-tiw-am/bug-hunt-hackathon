"""Keyword search term rules and LIKE pattern construction."""

from __future__ import annotations

import re
from http.middleware.validate import _js_length, _js_nullish_string, _js_string_falsy, _js_trim, http_error

_LIKE_META_RE = re.compile(r"[\\%_]")


def build_like_pattern(term: object) -> str:
    escaped = _LIKE_META_RE.sub(lambda match: "\\" + match.group(0), _js_string_falsy(term))
    return f"%{escaped}%"


def require_search_term(raw: object) -> str:
    term = _js_trim(_js_nullish_string(raw))
    if _js_length(term) < 2:
        raise http_error(400, "q_too_short", "Search needs at least 2 characters.")
    return term
