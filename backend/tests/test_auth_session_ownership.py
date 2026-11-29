"""REM-078: refresh-token / session revocation must stay ownership-scoped.

Two-user regression: user A attempts to revoke user B's session by id. B's
session and refresh tokens must survive; A's own revocation still works.
"""

from __future__ import annotations

from conftest import STAFF_PW
from fastapi.testclient import TestClient

CSRF_HEADERS = {"Origin": "http://localhost:5173", "X-BHCTF-Client": "web"}


def _signed_in(app, email: str) -> TestClient:
    """A client with its own cookie jar (refresh token) + bearer header."""
    c = TestClient(app)
    r = c.post("/v1/auth/login", json={"email": email, "password": STAFF_PW})
    assert r.status_code == 200, r.text
    c.headers.update({"Authorization": f"Bearer {r.json()['access_token']}"})
    return c


def test_user_cannot_revoke_foreign_session(client):
    a = _signed_in(client.app, "p1.team1@example.com")
    b = _signed_in(client.app, "p2.team1@example.com")

    # B lists their sessions and picks their own active one
    own = b.get("/v1/me/sessions").json()[0]
    b_session_id = own["id"]

    # A tries to revoke B's session id: non-enumerating 404, nothing changes
    r = a.delete(f"/v1/me/sessions/{b_session_id}")
    assert r.status_code == 404, r.text
    assert r.json()["error"]["code"] == "NOT_FOUND"

    # B's session is still listed (revoked sessions disappear from the list)
    assert any(s["id"] == b_session_id for s in b.get("/v1/me/sessions").json())

    # B's refresh-token family is untouched (a refresh still works)
    refreshed = b.post("/v1/auth/refresh", headers=CSRF_HEADERS)
    assert refreshed.status_code == 200, refreshed.text


def test_user_can_revoke_own_session_and_its_tokens(client):
    b = _signed_in(client.app, "p3.team1@example.com")
    own = b.get("/v1/me/sessions").json()[0]
    r = b.delete(f"/v1/me/sessions/{own['id']}")
    assert r.status_code == 200, r.text

    # and its refresh tokens are revoked: the cookie can no longer rotate
    # (the caller's own access token also dies with its revoked session).
    dead = b.get("/v1/me")
    assert dead.status_code == 401, dead.text
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        active = s.execute(
            text("SELECT count(*) FROM app.refresh_tokens WHERE session_id = CAST(:sid AS uuid) AND status = 'active'"),
            {"sid": own["id"]},
        ).scalar_one()
        revoked = s.execute(
            text("SELECT revoked_at FROM app.sessions WHERE id = CAST(:sid AS uuid)"),
            {"sid": own["id"]},
        ).scalar_one()
    assert int(active) == 0
    assert revoked is not None


def test_logout_scopes_revocation_to_the_caller(client):
    # A and B sign in; A logs out; B's refresh still works.
    a = _signed_in(client.app, "p4.team1@example.com")
    b = _signed_in(client.app, "p5.team2@example.com")
    out = a.post("/v1/auth/logout")
    assert out.status_code == 200, out.text
    refreshed = b.post("/v1/auth/refresh", headers=CSRF_HEADERS)
    assert refreshed.status_code == 200, refreshed.text
