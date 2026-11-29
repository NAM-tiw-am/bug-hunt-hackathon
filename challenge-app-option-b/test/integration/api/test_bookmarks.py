"""Bookmark endpoint tests (Option A: test/integration/api/bookmarks.test.js)."""

from __future__ import annotations

from test.helpers.db import open_db
from test.helpers.http import register_user, start_app


def test_bookmark_add_duplicate_add_and_remove_stay_consistent() -> None:
    """Toggling a bookmark keeps the count consistent with its state."""
    app = start_app()
    try:
        account = register_user(app)
        cookie = account["cookie"]
        add = app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 2, "action": "add"})
        assert add.status == 200
        assert add.body["bookmarked"] is True
        assert add.body["bookmark_count"] == 1
        duplicate = app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 2, "action": "add"})
        assert duplicate.body["bookmark_count"] == 1, "duplicate adds coalesce into one row"
        remove = app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 2, "action": "remove"})
        assert remove.body["bookmarked"] is False
        assert remove.body["bookmark_count"] == 0
    finally:
        app.close()


def test_double_fired_adds_leave_exactly_one_row() -> None:
    """The unique index makes two concurrent-style adds harmless."""
    app = start_app()
    try:
        account = register_user(app)
        cookie, user = account["cookie"], account["user"]
        # The UI can fire the toggle twice for one interaction; the unique index
        # must make that harmless.
        app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 5, "action": "add"})
        app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 5, "action": "add"})
        db = open_db()
        rows = db.execute(
            "SELECT count(*) AS n FROM bookmarks WHERE user_id = ? AND note_id = ?", (user["id"], 5)
        ).fetchone()
        assert rows["n"] == 1, "two adds of the same note must be one bookmark row"
        listing = app.call("GET", "/api/bookmarks", cookie=cookie)
        assert len(listing.body["bookmarks"]) == 1
    finally:
        app.close()


def test_bookmarks_need_a_session_and_an_existing_note() -> None:
    """Anonymous reads are 401 and unknown notes are 404."""
    app = start_app()
    try:
        anon = app.call("GET", "/api/bookmarks")
        assert anon.status == 401
        account = register_user(app)
        missing = app.call(
            "POST",
            "/api/bookmarks",
            cookie=account["cookie"],
            body={"note_id": 4242, "action": "add"},
        )
        assert missing.status == 404
    finally:
        app.close()
