"""Comment and subject-spread tests (Option A: test/unit/domain/misc.test.js)."""

from __future__ import annotations

from http.middleware.validate import ApiError

import pytest
from domain import comments, stats


def test_comment_bodies_are_trimmed_and_length_capped() -> None:
    """Bodies are trimmed; empty and overlong bodies raise 400."""
    assert comments.validate_comment_body("  hello  ") == "hello"
    with pytest.raises(ApiError) as blank:
        comments.validate_comment_body("   ")
    assert blank.value.status == 400
    with pytest.raises(ApiError) as too_long:
        comments.validate_comment_body("x" * 2001)
    assert too_long.value.status == 400


def test_subject_spread_sums_note_counts() -> None:
    """The spread preserves order and adds up to the total."""
    result = stats.subject_spread(
        [
            {"subject": "networks", "note_count": 3},
            {"subject": "systems", "note_count": 1},
        ]
    )
    assert result["spread"] == {"networks": 3, "systems": 1}
    assert result["total"] == 4
