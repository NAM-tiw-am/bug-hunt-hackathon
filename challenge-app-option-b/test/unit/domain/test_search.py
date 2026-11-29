"""Search term tests (Option A: test/unit/domain/search.test.js)."""

from __future__ import annotations

from http.middleware.validate import ApiError

import pytest
from domain import search


def test_build_like_pattern_wraps_the_term_in_wildcards() -> None:
    """Terms become LIKE patterns with leading and trailing percent signs."""
    assert search.build_like_pattern("net") == "%net%"
    assert search.build_like_pattern("Subnetting") == "%Subnetting%"


def test_build_like_pattern_escapes_like_metacharacters() -> None:
    """Backslashes, percent signs and underscores are escaped."""
    assert search.build_like_pattern("50%_off") == "%50\\%\\_off%"


def test_require_search_term_enforces_the_two_character_minimum() -> None:
    """Terms are trimmed and must be at least two characters long."""
    assert search.require_search_term(" net ") == "net"
    with pytest.raises(ApiError) as short:
        search.require_search_term("n")
    assert short.value.status == 400
    with pytest.raises(ApiError) as empty:
        search.require_search_term("")
    assert empty.value.status == 400
