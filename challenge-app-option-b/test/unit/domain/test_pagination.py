"""Sort and paging tests (Option A: test/unit/domain/pagination.test.js)."""

from __future__ import annotations

from http.middleware.validate import MAX_SAFE_INTEGER

from domain import pagination


def test_resolve_sort_maps_public_keys_to_whitelisted_columns() -> None:
    """Known sort keys map to fixed column expressions and directions."""
    assert pagination.resolve_sort("title", "asc")["column"] == "n.title COLLATE NOCASE"
    assert pagination.resolve_sort("subject", "asc")["column"] == "n.subject"
    assert pagination.resolve_sort("created_at", None)["column"] == "n.created_at"
    assert pagination.resolve_sort("title", "asc")["direction"] == "asc"


def test_unknown_sort_keys_fall_back_to_newest_first() -> None:
    """An unknown key cannot inject SQL; it falls back to created_at desc."""
    resolved = pagination.resolve_sort("hacker", None)
    assert resolved["column"] == "n.created_at"
    assert resolved["direction"] == "desc"


def test_inherited_object_keys_fall_back_to_newest_first() -> None:
    """Inherited-looking keys are not sort columns either."""
    for key in ["__proto__", "constructor", "hasOwnProperty", "toString"]:
        resolved = pagination.resolve_sort(key, None)
        assert resolved["column"] == "n.created_at", f"{key} is not a sort column"
        assert resolved["direction"] == "desc"


def test_clamp_limit_bounds_page_sizes_to_one_to_one_hundred() -> None:
    """Limits are parsed, defaulted and capped at 100."""
    assert pagination.clamp_limit(None, 25) == 25
    assert pagination.clamp_limit("50", 25) == 50
    assert pagination.clamp_limit("500", 25) == 100
    assert pagination.clamp_limit("-3", 25) == 25


def test_clamp_offset_never_returns_a_negative_offset() -> None:
    """Offsets are derived from a positive page number and clamped safely."""
    assert pagination.clamp_offset("2", 25) == 25
    assert pagination.clamp_offset("0", 25) == 0
    assert pagination.clamp_offset(None, 25) == 0
    assert pagination.clamp_offset("100000000000000000000", 25) == MAX_SAFE_INTEGER
