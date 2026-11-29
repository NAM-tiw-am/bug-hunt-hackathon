"""Account and session tests (Option A: test/integration/api/auth.test.js)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from test.helpers.db import open_db
from test.helpers.http import cookie_max_age, register_user, start_app


def test_register_sets_a_week_long_session_cookie() -> None:
    """Registration issues an HttpOnly cookie with a week-long Max-Age."""
    app = start_app()
    try:
        response = app.call(
            "POST",
            "/api/auth/register",
            body={"email": "cookie@test.edu", "name": "Cookie", "password": "correct-horse-1"},
        )
        assert response.status == 201
        max_age = cookie_max_age(response.setCookie)
        assert max_age is not None, "session cookie must carry Max-Age"
        assert max_age >= 604800, f"expected Max-Age >= 604800, got {max_age}"
        assert "HttpOnly" in response.setCookie
    finally:
        app.close()


def test_register_rejects_duplicate_emails_with_409() -> None:
    """A second registration with the same email answers 409 email_taken."""
    app = start_app()
    try:
        first = app.call(
            "POST",
            "/api/auth/register",
            body={"email": "dup@test.edu", "name": "Dup", "password": "correct-horse-1"},
        )
        assert first.status == 201
        second = app.call(
            "POST",
            "/api/auth/register",
            body={"email": "dup@test.edu", "name": "Dup again", "password": "correct-horse-1"},
        )
        assert second.status == 409
        assert second.body["error"] == "email_taken"
    finally:
        app.close()


def test_register_validates_weak_input() -> None:
    """Short passwords and malformed emails both answer 400."""
    app = start_app()
    try:
        weak = app.call(
            "POST",
            "/api/auth/register",
            body={"email": "weak@test.edu", "name": "Weak", "password": "short"},
        )
        assert weak.status == 400
        bad_email = app.call(
            "POST",
            "/api/auth/register",
            body={"email": "not-an-email", "name": "Bad", "password": "correct-horse-1"},
        )
        assert bad_email.status == 400
    finally:
        app.close()


def test_login_me_and_logout_round_trip() -> None:
    """A session survives /me until logout removes it."""
    app = start_app()
    try:
        app.call(
            "POST",
            "/api/auth/register",
            body={"email": "round@test.edu", "name": "Round", "password": "correct-horse-1"},
        )
        bad = app.call(
            "POST",
            "/api/auth/login",
            body={"email": "round@test.edu", "password": "wrong-password"},
        )
        assert bad.status == 401
        login = app.call(
            "POST",
            "/api/auth/login",
            body={"email": "round@test.edu", "password": "correct-horse-1"},
        )
        assert login.status == 200
        cookie = login.setCookie.split(";")[0]
        me = app.call("GET", "/api/auth/me", cookie=cookie)
        assert me.status == 200
        assert me.body["user"]["email"] == "round@test.edu"
        anon = app.call("GET", "/api/auth/me")
        assert anon.status == 401
        out = app.call("POST", "/api/auth/logout", cookie=cookie)
        assert out.status == 204
        after = app.call("GET", "/api/auth/me", cookie=cookie)
        assert after.status == 401
    finally:
        app.close()


def test_an_expired_session_is_rejected_and_its_row_is_purged() -> None:
    """Register and login purge stale session rows before issuing new ones."""
    app = start_app()
    try:
        account = register_user(app)
        cookie, user, email = account["cookie"], account["user"], account["email"]
        db = open_db()

        def live_sessions() -> int:
            return db.execute("SELECT count(*) AS n FROM sessions WHERE user_id = ?", (user["id"],)).fetchone()["n"]

        live = app.call("GET", "/api/auth/me", cookie=cookie)
        assert live.status == 200
        assert live_sessions() == 1

        past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        db.execute("UPDATE sessions SET expires_at = ? WHERE user_id = ?", (past, user["id"]))
        # Do not probe with the expired cookie first: findSession purges expired
        # rows itself, which would hide a missing purge call on register/login.
        registered = app.call(
            "POST",
            "/api/auth/register",
            body={"email": "purge-register@test.edu", "name": "Purge", "password": "correct-horse-1"},
        )
        assert registered.status == 201
        assert live_sessions() == 0, "register removes the expired session row"

        expired = app.call("GET", "/api/auth/me", cookie=cookie)
        assert expired.status == 401
        assert expired.body["error"] == "unauthorized"

        first_login = app.call("POST", "/api/auth/login", body={"email": email, "password": "correct-horse-1"})
        assert first_login.status == 200
        assert live_sessions() == 1, "login issues one fresh session"
        db.execute("UPDATE sessions SET expires_at = ? WHERE user_id = ?", (past, user["id"]))
        second_login = app.call("POST", "/api/auth/login", body={"email": email, "password": "correct-horse-1"})
        assert second_login.status == 200
        assert live_sessions() == 1, "login removes the expired session row before issuing a new one"
    finally:
        app.close()
