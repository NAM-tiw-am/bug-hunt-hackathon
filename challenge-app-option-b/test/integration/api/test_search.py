"""Search endpoint tests (Option A: test/integration/api/search.test.js)."""

from __future__ import annotations

import re
from urllib.parse import quote

from test.helpers.db import open_db
from test.helpers.http import register_user, start_app


def test_keyword_search_matches_titles_and_bodies() -> None:
    """Search reaches both titles and note bodies."""
    app = start_app()
    try:
        response = app.call("GET", "/api/search?q=journaling")
        assert response.status == 200
        assert len(response.body["results"]) == 1
        assert re.search("Journaling", response.body["results"][0]["title"])
        broad = app.call("GET", "/api/search?q=net")
        assert sorted(row["id"] for row in broad.body["results"]) == [2, 10], (
            "'net' reaches Subnetting (2) and Container networking (10)"
        )
    finally:
        app.close()


def test_search_by_prefix_returns_seeded_rows() -> None:
    """A title prefix and a body fragment both find their seeded note."""
    app = start_app()
    try:
        response = app.call("GET", "/api/search?q=subnet")
        assert response.status == 200
        assert any(re.search("subnet", row["title"], re.IGNORECASE) for row in response.body["results"]), (
            "a prefix of a seeded title must find that note"
        )
        partial = app.call("GET", "/api/search?q=normal")
        assert len(partial.body["results"]) == 1
        assert re.search("Normal forms", partial.body["results"][0]["title"])
    finally:
        app.close()


def test_tied_search_results_break_ties_by_ascending_id() -> None:
    """A descending index cannot override the explicit ascending id tie-break."""
    app = start_app()
    db = open_db()
    try:
        account = register_user(app)
        ids = []
        for title in ["Tiebreak probe", "Tiebreak probe"]:
            created = app.call(
                "POST",
                "/api/notes",
                cookie=account["cookie"],
                body={"title": title, "body": "body", "subject": "systems"},
            )
            assert created.status == 201
            ids.append(created.body["note"]["id"])
        # This access path returns tied rows in descending id order unless the
        # search query adds its own ascending id tie-break.
        db.execute("CREATE INDEX search_tiebreak_probe ON notes (created_at DESC, id DESC)")
        tied_at = "2026-11-28T09:00:00.000Z"
        db.execute("UPDATE notes SET created_at = ? WHERE id IN (?, ?)", (tied_at, ids[0], ids[1]))
        response = app.call("GET", "/api/search?q=Tiebreak")
        assert response.status == 200
        assert [note["id"] for note in response.body["results"]] == sorted(ids), (
            "rows with the same sort key come back in ascending id order"
        )
    finally:
        db.execute("DROP INDEX IF EXISTS search_tiebreak_probe")
        app.close()


def test_search_requires_at_least_two_characters() -> None:
    """One-character and missing terms answer 400 q_too_short."""
    app = start_app()
    try:
        response = app.call("GET", "/api/search?q=n")
        assert response.status == 400
        assert response.body["error"] == "q_too_short"
        missing = app.call("GET", "/api/search")
        assert missing.status == 400
    finally:
        app.close()


def test_search_respects_the_subject_filter() -> None:
    """A subject query narrows search results to that slug."""
    app = start_app()
    try:
        response = app.call("GET", "/api/search?q=normal&subject=databases")
        assert response.status == 200
        assert len(response.body["results"]) == 1
        assert response.body["results"][0]["subject"] == "databases"
        assert re.search("Normal forms", response.body["results"][0]["title"])
    finally:
        app.close()


def test_search_matches_like_metacharacters_literally_through_the_api() -> None:
    """Underscore and percent in a term are literals, not LIKE wildcards."""
    app = start_app()
    try:
        account = register_user(app)
        literal = app.call(
            "POST",
            "/api/notes",
            cookie=account["cookie"],
            body={"title": "Alpha_100% lab", "body": "body", "subject": "systems"},
        )
        wildcard = app.call(
            "POST",
            "/api/notes",
            cookie=account["cookie"],
            body={"title": "AlphaX100Y lab", "body": "body", "subject": "systems"},
        )
        assert literal.status == 201
        assert wildcard.status == 201
        response = app.call("GET", f"/api/search?q={quote('Alpha_100%', safe='')}")
        assert response.status == 200
        assert [note["id"] for note in response.body["results"]] == [literal.body["note"]["id"]], (
            "underscore and percent are matched literally, not as wildcards"
        )
    finally:
        app.close()
