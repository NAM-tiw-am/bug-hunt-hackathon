"""Profile endpoint tests (Option A: test/integration/api/profile.test.js)."""

from __future__ import annotations

from test.helpers.http import register_user, start_app


def test_profile_stats_count_only_the_callers_work() -> None:
    """All profile counts and subjects are scoped to the signed-in caller."""
    app = start_app()
    try:
        first = register_user(app)
        second = register_user(app)
        fresh = app.call("GET", "/api/profile", cookie=first["cookie"])
        assert fresh.status == 200
        assert fresh.body["profile"]["stats"]["notes_total"] == 0, "a new account owns no notes"
        assert fresh.body["profile"]["user"]["id"] == first["user"]["id"], (
            "the profile is the caller's, not another account's"
        )

        app.call(
            "POST",
            "/api/notes",
            cookie=first["cookie"],
            body={"title": "Own one", "body": "b", "subject": "systems"},
        )
        after = app.call("GET", "/api/profile", cookie=first["cookie"])
        assert after.body["profile"]["stats"]["notes_total"] == 1, "own count, not the campus total of 12"
        assert after.body["profile"]["stats"]["subjects"] == {"systems": 1}
        other = app.call("GET", "/api/profile", cookie=second["cookie"])
        assert other.body["profile"]["stats"]["notes_total"] == 0, "the other caller sees none of A's notes"
    finally:
        app.close()


def test_profile_exposes_the_personal_digest() -> None:
    """A fresh account has no digest entries."""
    app = start_app()
    try:
        account = register_user(app)
        response = app.call("GET", "/api/profile", cookie=account["cookie"])
        assert response.body["digest"] == [], "fresh accounts have no digest entries"
    finally:
        app.close()
