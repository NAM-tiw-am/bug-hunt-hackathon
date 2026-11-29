"""Admin endpoint tests (Option A: test/integration/api/admin.test.js)."""

from __future__ import annotations

from test.helpers.db import open_db
from test.helpers.http import register_user, start_app


def promote_to_admin(email: str) -> None:
    """Flip a seeded or registered account to admin in the database."""
    db = open_db()
    db.execute("UPDATE users SET is_admin = 1 WHERE email = ?", (email,))


def test_admin_overview_answers_only_to_admin_sessions() -> None:
    """Query flags and spoofed cookies cannot open the admin corner."""
    app = start_app()
    try:
        anon = app.call("GET", "/api/admin/overview")
        assert anon.status == 403
        flagged = app.call("GET", "/api/admin/overview?view=admin")
        assert flagged.status == 403, "a query flag is not an admin session"
        spoofed = app.call("GET", "/api/admin/overview", cookie="is_admin=true")
        assert spoofed.status == 403, "a client cookie is not an admin session"

        account = register_user(app)
        cookie, email = account["cookie"], account["email"]
        civilian = app.call("GET", "/api/admin/overview", cookie=cookie)
        assert civilian.status == 403

        promote_to_admin(email)
        boss = app.call("GET", "/api/admin/overview", cookie=cookie)
        assert boss.status == 200
        assert boss.body["overview"]["counts"]["notes"] == 12
        assert isinstance(boss.body["overview"]["notices"], list)
        assert isinstance(boss.body["overview"]["digest"], list)
    finally:
        app.close()


def test_moderation_queue_is_admin_only_too() -> None:
    """The queue is admin-only and contains the seeded report."""
    app = start_app()
    try:
        account = register_user(app)
        cookie, email = account["cookie"], account["email"]
        assert app.call("GET", "/api/admin/queue", cookie=cookie).status == 403
        promote_to_admin(email)
        queue = app.call("GET", "/api/admin/queue", cookie=cookie)
        assert queue.status == 200
        assert len(queue.body["queue"]) == 1
        assert queue.body["queue"][0]["reason"] == "reported by two readers"
    finally:
        app.close()
