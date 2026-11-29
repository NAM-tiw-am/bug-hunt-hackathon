"""Note sanitizer tests (Option A: test/unit/domain/notes.test.js)."""

from __future__ import annotations

from http.middleware.validate import ApiError

import pytest
from domain import notes


def test_sanitize_note_input_keeps_the_trusted_session_author() -> None:
    """Title, body and subject are normalized; an integer author id survives."""
    result = notes.sanitize_note_input(
        {
            "title": "  Hello world  ",
            "body": "  body text ",
            "subject": "Networks",
            "author_id": 7,
        }
    )
    assert result["title"] == "Hello world"
    assert result["body"] == "body text"
    assert result["subject"] == "networks"
    assert result["author_id"] == 7


def test_sanitize_note_input_rejects_bogus_author_ids() -> None:
    """Non-integer and negative author ids are dropped to None."""
    assert (
        notes.sanitize_note_input({"title": "t", "body": "b", "subject": "networks", "author_id": "9x"})["author_id"]
        is None
    )
    assert (
        notes.sanitize_note_input({"title": "t", "body": "b", "subject": "networks", "author_id": -3})["author_id"]
        is None
    )


def test_normalize_subject_returns_the_lowercase_slug() -> None:
    """Subjects are trimmed and lowercased."""
    assert notes.normalize_subject("networks") == "networks"
    assert notes.normalize_subject("Networks") == "networks"
    assert notes.normalize_subject(" systems ") == "systems"


def test_normalize_subject_rejects_unknown_subjects_with_400() -> None:
    """An unknown slug raises a 400 ApiError."""
    with pytest.raises(ApiError) as error:
        notes.normalize_subject("philosophy")
    assert error.value.status == 400


def test_title_case_derives_display_labels() -> None:
    """Only the first character is capitalized; empty input stays empty."""
    assert notes.title_case("networks") == "Networks"
    assert notes.title_case("") == ""
