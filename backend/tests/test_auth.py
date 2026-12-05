"""Authentication flow tests (ATH-01..05)."""

from __future__ import annotations

from conftest import STAFF_PW, login
from fastapi.testclient import TestClient


def test_login_rejects_wrong_password_generically(client):
    # Existing user, wrong password → 401 (no enumeration)
    r = client.post("/v1/auth/login", json={"email": "p1.team1@example.com", "password": "wrong-password"})
    assert r.status_code == 401
    body = r.json()["error"]
    assert body["code"] == "AUTH_INVALID_CREDENTIALS"
    # Unregistered email → same generic 401 (no account enumeration)
    r2 = client.post("/v1/auth/login", json={"email": "nobody@example.com", "password": "New-User-Pass-123!"})
    assert r2.status_code == 401
    assert r2.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    assert r2.json()["error"]["message"] == body["message"]


def test_admin_registration_sets_staff_password_and_requires_step_up(client, staff_identity_app_session):
    # staff_identity_app_session: the register route writes app.users, which
    # is admin_api's surface in production (PR #71 review finding 2) — the
    # shared pytest engine runs as the narrowed app_api role.
    from app.db import app_engine
    from sqlalchemy import text

    # PR-71 review F4: admin is a STAFF account; login() signs it in against
    # the staff app (the participant origin now refuses staff credentials
    # with AUTH_WRONG_PORTAL — see tests/test_auth_portal_gate.py).
    admin_login = login(client, "admin@example.com")
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {admin_login['access_token']}"})

    email = f"staff-{__import__('uuid').uuid4().hex[:8]}@example.com"
    assigned_password = "Admin-Assigned-Staff-Password-123"
    registration_body = {"email": email, "name": "First Claim User", "role": "reviewer", "password": assigned_password}

    required = admin.post("/v1/auth/register", json=registration_body)
    assert required.status_code == 403
    assert required.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"

    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    registration = admin.post("/v1/auth/register", json=registration_body)
    assert registration.status_code == 201, registration.text
    assert registration.json()["password_setup_required"] is False
    assert registration.json()["role"] == "reviewer"

    with app_engine.connect() as conn:
        saved_hash = conn.execute(
            text("SELECT password_hash FROM app.users WHERE lower(email) = :e"),
            {"e": email},
        ).scalar_one()
    assert saved_hash is not None

    # The freshly registered reviewer signs in on the staff portal (its role
    # is staff-only since the portal gate).
    login(client, email, password=assigned_password)
    attempted_claim = client.post(
        "/v1/auth/login",
        json={"email": email, "password": "Attacker-Chosen-Password-123"},
    )
    assert attempted_claim.status_code == 401
    assert attempted_claim.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"

    duplicate = admin.post("/v1/auth/register", json=registration_body)
    assert duplicate.status_code == 422
    assert duplicate.json()["error"]["code"] == "VALIDATION_ERROR"

    unknown = client.post(
        "/v1/auth/login",
        json={"email": "not-registered-anywhere@example.com", "password": assigned_password},
    )
    assert unknown.status_code == 401
    assert unknown.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    assert unknown.json()["error"]["message"] == attempted_claim.json()["error"]["message"]

    # Legacy activation and public reset routes remain absent.
    assert client.post("/v1/auth/activate", json={"password": assigned_password}).status_code == 404
    assert client.post("/v1/auth/password/reset-request", json={"email": email}).status_code == 404
    assert client.post("/v1/auth/password/reset", json={"password": "Another-Password-123"}).status_code == 404

    organizer_login = login(client, "organizer@example.com")
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {organizer_login['access_token']}"})
    forbidden = organizer.post(
        "/v1/auth/register",
        json={
            "email": f"unauthorized-{__import__('uuid').uuid4().hex[:8]}@example.com",
            "name": "Unauthorized",
            "role": "reviewer",
            "password": assigned_password,
        },
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "AUTH_FORBIDDEN"


def test_passwordless_staff_account_cannot_claim_initial_password(client, staff_identity_app_session):
    from app.db import app_engine, app_session
    from sqlalchemy import text

    email = f"passwordless-staff-{__import__('uuid').uuid4().hex[:8]}@example.com"
    # PR #71 review finding 2 (P1): provisioning a user row is a privileged
    # write now (app_api cannot INSERT INTO app.users), so the fixture
    # account is created on the staff identity exactly like an operator
    # would provision it; the claim attempt below stays on the participant
    # path and the stored-hash read stays on the app_api engine.
    with app_session() as s:
        tenant_id = s.execute(text("SELECT tenant_id FROM app.events ORDER BY created_at DESC LIMIT 1")).scalar_one()
        s.execute(
            text(
                "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) "
                "VALUES (gen_random_uuid(), :tenant, :email, 'Passwordless Staff', 'reviewer', NULL)"
            ),
            {"tenant": tenant_id, "email": email},
        )

    attempted = client.post(
        "/v1/auth/login",
        json={"email": email, "password": "Attacker-Claimed-Password-123"},
    )
    assert attempted.status_code == 401
    assert attempted.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    with app_engine.connect() as conn:
        saved_hash = conn.execute(
            text("SELECT password_hash FROM app.users WHERE lower(email) = :e"),
            {"e": email},
        ).scalar_one()
    assert saved_hash is None


def test_step_up_required_for_sensitive_admin_routes_and_safe_flag_crud(client):
    org = login(client, "organizer@example.com")
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    seeded_challenge_id = _any_challenge_id(oc)

    denied = oc.post(
        f"/v1/admin/challenges/{seeded_challenge_id}/ground-truth/flags",
        json={"flag_key": "FLAG-TEST", "code": "FLAG{step_up}", "points": 5},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"
    assert oc.get(f"/v1/admin/challenges/{seeded_challenge_id}/ground-truth/flags").status_code == 403

    oc.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    event_id = oc.get("/v1/admin/events").json()["events"][0]["id"]
    challenge_response = oc.post(
        f"/v1/admin/events/{event_id}/challenges",
        json={"slug": f"gt-flag-crud-{__import__('uuid').uuid4().hex[:8]}", "title": "Ground truth flag CRUD test"},
    )
    assert challenge_response.status_code == 201, challenge_response.text
    challenge_id = challenge_response.json()["challenge_id"]

    created = oc.post(
        f"/v1/admin/challenges/{challenge_id}/ground-truth/flags",
        json={"flag_key": "FLAG-TEST", "code": "FLAG{step_up}", "points": 5, "max_awards": 3},
    )
    assert created.status_code == 201, created.text
    flag_id = created.json()["flag_id"]

    listed = oc.get(f"/v1/admin/challenges/{challenge_id}/ground-truth/flags")
    assert listed.status_code == 200, listed.text
    flag = next(row for row in listed.json()["flags"] if row["id"] == flag_id)
    assert flag["flag_key"] == "FLAG-TEST"
    assert float(flag["points"]) == 5
    assert flag["max_awards"] == 3
    assert "code" not in flag
    assert "code_hash" not in flag

    updated = oc.patch(
        f"/v1/admin/challenges/{challenge_id}/ground-truth/flags/{flag_id}",
        json={"flag_key": "FLAG-TEST-EDITED", "points": 7.5, "max_awards": 9},
    )
    assert updated.status_code == 200, updated.text
    listed = oc.get(f"/v1/admin/challenges/{challenge_id}/ground-truth/flags").json()["flags"]
    flag = next(row for row in listed if row["id"] == flag_id)
    assert flag["flag_key"] == "FLAG-TEST-EDITED"
    assert float(flag["points"]) == 7.5
    assert flag["max_awards"] == 9

    replaced_code = oc.patch(
        f"/v1/admin/challenges/{challenge_id}/ground-truth/flags/{flag_id}",
        json={"code": "FLAG{replacement_secret}", "points": 8},
    )
    assert replaced_code.status_code == 200, replaced_code.text
    listed = oc.get(f"/v1/admin/challenges/{challenge_id}/ground-truth/flags").json()["flags"]
    flag = next(row for row in listed if row["id"] == flag_id)
    assert float(flag["points"]) == 8
    assert "code" not in flag and "code_hash" not in flag

    duplicate_key = oc.post(
        f"/v1/admin/challenges/{challenge_id}/ground-truth/flags",
        json={"flag_key": "FLAG-TEST-EDITED", "code": "FLAG{different_secret}", "points": 2},
    )
    assert duplicate_key.status_code == 422

    # and a published challenge must refuse ground-truth mutation (F-C-07)
    published_id = _any_published_challenge_id()
    locked = oc.post(
        f"/v1/admin/challenges/{published_id}/ground-truth/flags",
        json={"flag_key": "FLAG-TEST", "code": "FLAG{step_up}", "points": 5},
    )
    assert locked.status_code == 409
    assert locked.json()["error"]["code"] == "GROUND_TRUTH_LOCKED"


def _any_challenge_id(oc):
    from app.db import app_engine
    from sqlalchemy import text

    with app_engine.connect() as conn:
        return str(conn.execute(text("SELECT id FROM app.challenge_versions LIMIT 1")).scalar_one())


def _any_published_challenge_id() -> str:
    from app.db import app_engine
    from sqlalchemy import text

    with app_engine.connect() as conn:
        return str(
            conn.execute(
                text("SELECT id FROM app.challenge_versions WHERE status = 'published' ORDER BY created_at LIMIT 1")
            ).scalar_one()
        )


def test_refresh_rotation_and_reuse_detection(client):
    """AUTH-04: grace-period retries reuse the successor; late reuse revokes the family."""
    from app import security
    from app.db import app_session
    from sqlalchemy import text

    login = client.post("/v1/auth/login", json={"email": "p3.team2@example.com", "password": STAFF_PW})
    access_token = login.json()["access_token"]
    session_id = security.decode_access_token(access_token, expected_audience=security.AUD_PARTICIPANT)["sid"]
    old_cookie = login.cookies.get("bhctf_refresh")
    assert old_cookie

    headers = {"Origin": "http://localhost:5173", "X-BHCTF-Client": "web"}
    r1 = client.post("/v1/auth/refresh", headers=headers)
    assert r1.status_code == 200
    successor_cookie = r1.cookies.get("bhctf_refresh")
    assert successor_cookie

    # A retry with the rotated token inside the grace window gets the same successor.
    client.cookies.clear()
    client.cookies.set("bhctf_refresh", old_cookie)
    r2 = client.post("/v1/auth/refresh", headers=headers)
    assert r2.status_code == 200
    assert r2.cookies.get("bhctf_refresh") == successor_cookie

    # Move the original token outside the grace window without sleeping in the test.
    old_hash = security.token_hash(old_cookie)
    with app_session() as s:
        s.execute(
            text("UPDATE app.refresh_tokens SET rotated_at = now() - interval '1 hour' WHERE token_hash = :h"),
            {"h": old_hash},
        )

    client.cookies.clear()
    client.cookies.set("bhctf_refresh", old_cookie)
    r3 = client.post("/v1/auth/refresh", headers=headers)
    assert r3.status_code == 401
    assert r3.json()["error"]["code"] == "AUTH_SESSION_REVOKED"

    # Both the old and successor refresh tokens are revoked, and the access
    # token issued for this session is no longer accepted.
    with app_session() as s:
        statuses = (
            s.execute(
                text("SELECT status FROM app.refresh_tokens WHERE session_id = CAST(:sid AS uuid)"),
                {"sid": session_id},
            )
            .scalars()
            .all()
        )
        revoked_at = s.execute(
            text("SELECT revoked_at FROM app.sessions WHERE id = CAST(:sid AS uuid)"),
            {"sid": session_id},
        ).scalar_one()
    assert statuses
    assert set(statuses) == {"revoked"}
    assert revoked_at is not None
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {access_token}"}).status_code == 401


def _login(client, email):
    r = client.post("/v1/auth/login", json={"email": email, "password": STAFF_PW})
    r.raise_for_status()
    return r.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_login_evicts_oldest_session_instead_of_lockout(client):
    """AUTH-10 (hardened): the cap bounds live sessions but must never lock a
    legitimate user out. A third sign-in evicts the oldest live session."""
    email = "p3.team1@example.com"
    t1 = _login(client, email)
    t2 = _login(client, email)
    t3 = _login(client, email)  # must succeed: eviction, not 403 lockout

    sessions = client.get("/v1/me/sessions", headers=_auth(t3)).json()
    assert len(sessions) == 2  # cap invariant: at most max live sessions

    # the evicted (oldest) session's access token is rejected server-side
    r = client.get("/v1/me", headers=_auth(t1))
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "AUTH_SESSION_REVOKED"
    # the two live sessions still work
    assert client.get("/v1/me", headers=_auth(t2)).status_code == 200
    assert client.get("/v1/me", headers=_auth(t3)).status_code == 200

    # eviction is audited
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        n = s.execute(text("SELECT count(*) FROM audit.entries WHERE action = 'auth.session_evicted'")).scalar_one()
    assert n >= 1


def test_zombie_sessions_do_not_hold_slots(client):
    """A session whose refresh tokens are all expired can never refresh again;
    it must be reclaimed at next login instead of holding a slot forever."""
    email = "p4.team1@example.com"
    t1 = _login(client, email)
    sid1 = client.get("/v1/me/sessions", headers=_auth(t1)).json()[0]["id"]

    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.refresh_tokens SET expires_at = now() - interval '1 hour' WHERE session_id = CAST(:sid AS uuid)"
            ),
            {"sid": sid1},
        )

    # two further logins must both succeed: the zombie is reclaimed, no eviction needed
    t2 = _login(client, email)
    t3 = _login(client, email)
    live_ids = {s["id"] for s in client.get("/v1/me/sessions", headers=_auth(t3)).json()}
    assert sid1 not in live_ids
    assert client.get("/v1/me", headers=_auth(t2)).status_code == 200


def test_team_member_cap_is_enforced_for_registration_and_reassignment(client, staff_identity_app_session, monkeypatch):
    # staff_identity_app_session: the admin participant-registration route
    # INSERTs app.users, which is admin_api's surface in production (PR #71
    # review finding 2) — the shared pytest engine runs as the narrowed
    # app_api role.
    from app.config import settings
    from app.db import app_engine
    from sqlalchemy import text

    admin_login = login(client, "admin@example.com")
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {admin_login['access_token']}"})
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    with app_engine.connect() as conn:
        target = (
            conn.execute(
                text(
                    "SELECT t.id, t.event_id, count(tm.user_id) AS member_count "
                    "FROM app.teams t LEFT JOIN app.team_members tm ON tm.team_id = t.id "
                    "GROUP BY t.id, t.event_id ORDER BY count(tm.user_id) DESC, t.id LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
        source_user = conn.execute(
            text(
                "SELECT tm.user_id FROM app.team_members tm "
                "JOIN app.users u ON u.id = tm.user_id "
                "JOIN app.teams t ON t.id = tm.team_id "
                "WHERE tm.team_id <> CAST(:team AS uuid) AND t.event_id = CAST(:event AS uuid) "
                "AND u.role = 'participant' ORDER BY tm.user_id LIMIT 1"
            ),
            {"team": str(target["id"]), "event": str(target["event_id"])},
        ).scalar_one()

    target_team_id = str(target["id"])
    event_id = str(target["event_id"])
    # Set the test cap just one above the current largest team, then fill it.
    cap = int(target["member_count"]) + 1
    monkeypatch.setattr(settings, "max_team_members", cap)

    added = admin.post(
        f"/v1/admin/events/{event_id}/participants",
        json={
            "email": f"team-cap-{__import__('uuid').uuid4().hex[:8]}@example.com",
            "name": "Team Capacity Participant",
            "team_id": target_team_id,
        },
    )
    assert added.status_code == 201, added.text

    overflow = admin.post(
        f"/v1/admin/events/{event_id}/participants",
        json={
            "email": f"team-overflow-{__import__('uuid').uuid4().hex[:8]}@example.com",
            "name": "Team Overflow Participant",
            "team_id": target_team_id,
        },
    )
    assert overflow.status_code == 409
    assert overflow.json()["error"]["code"] == "TEAM_FULL"

    reassignment = admin.patch(
        f"/v1/admin/events/{event_id}/participants/{source_user}/team",
        json={"team_id": target_team_id},
    )
    assert reassignment.status_code == 409
    assert reassignment.json()["error"]["code"] == "TEAM_FULL"

    with app_engine.connect() as conn:
        current_team = conn.execute(
            text(
                "SELECT tm.team_id FROM app.team_members tm "
                "JOIN app.teams t ON t.id = tm.team_id "
                "WHERE tm.user_id = CAST(:user AS uuid) AND t.event_id = CAST(:event AS uuid)"
            ),
            {"user": str(source_user), "event": event_id},
        ).scalar_one()
        member_count = conn.execute(
            text("SELECT count(*) FROM app.team_members WHERE team_id = CAST(:team AS uuid)"),
            {"team": target_team_id},
        ).scalar_one()
    assert str(current_team) != target_team_id
    assert int(member_count) == cap
