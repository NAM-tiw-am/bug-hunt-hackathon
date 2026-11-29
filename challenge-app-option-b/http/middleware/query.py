"""Query-string coercion that mirrors Express ``req.query``.

Express exposes a repeated query key as an array, and the route code reads it
through ``String(value)``. :func:`query_value` collects every occurrence with
``getlist()`` and applies that JavaScript string coercion before the existing
route/domain helpers run. An absent key stays absent (``None``), matching the
``undefined`` Express returns when the key is not present.
"""

from __future__ import annotations

from http.middleware.validate import _js_string
from typing import Any

from fastapi import Request


def query_value(request: Request, key: str) -> Any:
    """Read one query key with JavaScript ``String(array)`` semantics.

    A single occurrence becomes its string value; repeated occurrences are
    comma-joined; no occurrence yields ``None``. The result is passed to the
    same coercion helpers used for a single query value.
    """
    values = request.query_params.getlist(key)
    if not values:
        return None
    return _js_string(values)
