"""Admin-only participant lifecycle integration tests."""

from __future__ import annotations

import uuid
from contextlib import contextmanager as _admin_contextmanager

from conftest import ADMIN_URL, STAFF_PW, login
from fastapi.testclient import TestClient
from sqlalchemy import create_engine as _admin_create_engine
from sqlalchemy.orm import sessionmaker as _admin_sessionmaker

# Fixture identity: main's PR #74 review fix revoked INSERT on app.users from
# the app_api runtime role, so account-provisioning fixtures below run on the
# privileged admin engine (the same identity seed.py uses for provisioning).
# admin_session mirrors app.db.app_session's commit-on-exit semantics.
_admin_engine_obj = _admin_create_engine(ADMIN_URL)
_AdminSessionMaker = _admin_sessionmaker(bind=_admin_engine_obj, expire_on_commit=False)


@_admin_contextmanager
def admin_session():
    s = _AdminSessionMaker()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def _staff(client, email: str) -> TestClient:
    signed_in = login(client, email, STAFF_PW)
    staff = TestClient(client.app)
    staff.headers.update({"Authorization": f"Bearer {signed_in['access_token']}"})
    return staff


def test_admin_only_participant_registration_move_remove_and_password_reset(client, staff_identity_app_session):
    # staff_identity_app_session: the participant registration, removal and
    # password-reset routes write app.users (INSERT, token_version), which is
    # admin_api's surface in production (PR #71 review finding 2) — the shared
    # pytest engine runs as the narrowed app_api role.
    admin = _staff(client, "admin@example.com")
    admin_without_step_up = _staff(client, "admin@example.com")
    event = admin.get("/v1/admin/events").json()["events"][0]
    event_id = event["id"]

    seed_team_id = admin.get(f"/v1/admin/events/{event_id}/teams").json()["teams"][0]["id"]
    no_step_up_team = admin_without_step_up.post(
        f"/v1/admin/events/{event_id}/teams",
        json={"name": f"Denied team {uuid.uuid4().hex[:8]}"},
    )
    assert no_step_up_team.status_code == 403
    assert no_step_up_team.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"
    no_step_up_registration = admin_without_step_up.post(
        f"/v1/admin/events/{event_id}/participants",
        json={
            "email": f"no-step-{uuid.uuid4().hex[:8]}@example.com",
            "name": "Must Step Up",
            "team_id": seed_team_id,
        },
    )
    assert no_step_up_registration.status_code == 403
    assert no_step_up_registration.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"

    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    first_team = admin.post(
        f"/v1/admin/events/{event_id}/teams",
        json={"name": f"Admin managed A {uuid.uuid4().hex[:8]}"},
    )
    assert first_team.status_code == 201, first_team.text
    team_a = first_team.json()["team_id"]

    second_team = admin.post(
        f"/v1/admin/events/{event_id}/teams",
        json={"name": f"Admin managed B {uuid.uuid4().hex[:8]}"},
    )
    assert second_team.status_code == 201, second_team.text
    team_b = second_team.json()["team_id"]

    email = f"participant-{uuid.uuid4().hex[:10]}@example.com"
    registered = admin.post(
        f"/v1/admin/events/{event_id}/participants",
        json={"email": email, "name": "Admin Registered Participant", "team_id": team_a},
    )
    assert registered.status_code == 201, registered.text
    result = registered.json()
    participant_id = result["participant_id"]
    assert result["password_setup_required"] is True
    assert "invite_token" not in result
    assert "activation_url" not in result

    duplicate_registration = admin.post(
        f"/v1/admin/events/{event_id}/participants",
        json={"email": email, "name": "Duplicate Participant", "team_id": team_a},
    )
    assert duplicate_registration.status_code == 422

    no_step_up_move = admin_without_step_up.patch(
        f"/v1/admin/events/{event_id}/participants/{participant_id}/team",
        json={"team_id": team_b},
    )
    assert no_step_up_move.status_code == 403
    assert no_step_up_move.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"
    no_step_up_remove = admin_without_step_up.delete(
        f"/v1/admin/events/{event_id}/participants/{participant_id}",
    )
    assert no_step_up_remove.status_code == 403
    assert no_step_up_remove.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"
    no_step_up_reset = admin_without_step_up.post(
        f"/v1/admin/users/{participant_id}/password-reset",
        json={"password": "No-Step-Up-Reset-Password-123"},
    )
    assert no_step_up_reset.status_code == 403
    assert no_step_up_reset.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"

    teams = admin.get(f"/v1/admin/events/{event_id}/teams")
    assert teams.status_code == 200, teams.text
    row = next(team for team in teams.json()["teams"] if team["id"] == team_a)
    assert row["member_count"] == 1
    assert "join_code" not in row

    roster = admin.get(f"/v1/admin/events/{event_id}/participants")
    assert roster.status_code == 200, roster.text
    participant = next(item for item in roster.json()["participants"] if item["id"] == participant_id)
    assert participant["email"] == email
    assert participant["team_id"] == team_a
    assert participant["password_set"] is False
    assert "invite_token" not in participant
    assert "expires_at" not in participant

    # First-password policy (owner decision, PR 59/60 lineage kept from main):
    # a registered participant who is already attached to a team claims their
    # initial password at first sign-in; staff credentials are always
    # admin-assigned. The REM-004 proposal (no self-service claim at all) was
    # superseded by this owner-chosen policy.
    initial_password = "Participant-First-Password-123"
    first_login = client.post("/v1/auth/login", json={"email": email, "password": initial_password})
    assert first_login.status_code == 200, first_login.text
    participant_client = TestClient(client.app)
    participant_client.headers.update({"Authorization": f"Bearer {first_login.json()['access_token']}"})

    # A participant cannot mutate even their own membership after a step-up
    # attempt. PR-71 review F2: the admin participants route lives on the
    # staff app, where a participant token cannot authenticate at all
    # (participant-chain signature vs the staff audience): 401
    # AUTH_SESSION_REVOKED, the role gate never runs.
    participant_step_up = participant_client.post("/v1/auth/step-up", json={"password": initial_password})
    assert participant_step_up.status_code == 200
    denied_move = participant_client.patch(
        f"/v1/admin/events/{event_id}/participants/{participant_id}/team",
        json={"team_id": team_b},
    )
    assert denied_move.status_code == 401
    assert denied_move.json()["error"]["code"] == "AUTH_SESSION_REVOKED"

    # Organizers can inspect the roster but cannot create, move, remove or reset participants.
    organizer = _staff(client, "organizer@example.com")
    organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    assert organizer.get(f"/v1/admin/events/{event_id}/participants").status_code == 200
    denied_team = organizer.post(
        f"/v1/admin/events/{event_id}/teams",
        json={"name": f"Organizer denied {uuid.uuid4().hex[:8]}"},
    )
    assert denied_team.status_code == 403
    denied_register = organizer.post(
        f"/v1/admin/events/{event_id}/participants",
        json={
            "email": f"not-admin-{uuid.uuid4().hex[:8]}@example.com",
            "name": "Not an Admin",
            "team_id": team_a,
        },
    )
    assert denied_register.status_code == 403
    assert denied_register.json()["error"]["code"] == "AUTH_FORBIDDEN"
    denied_move = organizer.patch(
        f"/v1/admin/events/{event_id}/participants/{participant_id}/team",
        json={"team_id": team_b},
    )
    assert denied_move.status_code == 403
    denied_reset = organizer.post(
        f"/v1/admin/users/{participant_id}/password-reset",
        json={"password": "Organizer-Reset-Password-123"},
    )
    assert denied_reset.status_code == 403

    moved = admin.patch(
        f"/v1/admin/events/{event_id}/participants/{participant_id}/team",
        json={"team_id": team_b},
    )
    assert moved.status_code == 200, moved.text
    roster = admin.get(f"/v1/admin/events/{event_id}/participants").json()["participants"]
    participant = next(item for item in roster if item["id"] == participant_id)
    assert participant["team_id"] == team_b

    from app.db import app_engine
    from sqlalchemy import text

    with app_engine.connect() as conn:
        token_version_before = conn.execute(
            text("SELECT token_version FROM app.users WHERE id = CAST(:u AS uuid)"),
            {"u": participant_id},
        ).scalar_one()

    admin_id = admin.get("/v1/me").json()["id"]
    own_reset = admin.post(
        f"/v1/admin/users/{admin_id}/password-reset",
        json={"password": "Admin-Self-Reset-Password-123"},
    )
    assert own_reset.status_code == 422
    assert own_reset.json()["error"]["code"] == "VALIDATION_ERROR"

    replacement_password = "Admin-Reset-Password-123"
    reset = admin.post(
        f"/v1/admin/users/{participant_id}/password-reset",
        json={"password": replacement_password},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["email"] == email
    with app_engine.connect() as conn:
        token_version_after = conn.execute(
            text("SELECT token_version FROM app.users WHERE id = CAST(:u AS uuid)"),
            {"u": participant_id},
        ).scalar_one()
    assert token_version_after == token_version_before + 1
    assert client.get("/v1/me", headers=participant_client.headers).status_code == 401
    assert (
        client.post(
            "/v1/auth/login",
            json={"email": email, "password": initial_password},
        ).status_code
        == 401
    )
    new_login = client.post(
        "/v1/auth/login",
        json={"email": email, "password": replacement_password},
    )
    assert new_login.status_code == 200, new_login.text

    removed = admin.delete(f"/v1/admin/events/{event_id}/participants/{participant_id}")
    assert removed.status_code == 200, removed.text
    removed_membership_login = client.post(
        "/v1/auth/login",
        json={"email": email, "password": replacement_password},
    )
    assert removed_membership_login.status_code == 401
    assert removed_membership_login.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"


def test_participant_email_registered_in_other_tenant_creates_fresh_local_account(client, staff_identity_app_session):
    # staff_identity_app_session: the participant-create route writes
    # app.users (INSERT), which is admin_api's surface in production (PR #71
    # review finding 2) — the shared pytest engine runs as the narrowed
    # app_api role (see the sibling test above).
    """DB-4 Wave 3 (0031): email uniqueness is per tenant, not global.

    An email that already exists in ANOTHER tenant must not block participant
    creation here: the existing-account lookup is scoped to the event's tenant
    (AUTH_EMAIL_BRIEF §5.3), so the foreign account is never matched, never
    attached, and a fresh passwordless participant account is created in the
    admin's tenant and added to the team. On a pre-0031 chain the second
    account hits the old global unique index and this test fails loudly
    (fail-on-pre-fix, same discipline as test_db4_tenant_email.py)."""
    from app.db import app_engine
    from sqlalchemy import text

    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    event_id = admin.get("/v1/admin/events").json()["events"][0]["id"]
    team = admin.post(
        f"/v1/admin/events/{event_id}/teams",
        json={"name": f"Cross tenant team {uuid.uuid4().hex[:8]}"},
    )
    assert team.status_code == 201, team.text
    team_id = team.json()["team_id"]

    foreign_email = f"cross-tenant-{uuid.uuid4().hex[:10]}@example.com"
    with admin_session() as s:
        local_tenant_id = s.execute(
            text("SELECT tenant_id FROM app.users WHERE email = 'admin@example.com'")
        ).scalar_one()
        foreign_tenant_id = str(uuid.uuid4())
        s.execute(
            text("INSERT INTO app.tenants (id, name, slug) VALUES (CAST(:i AS uuid), :n, :slug)"),
            {"i": foreign_tenant_id, "n": "Foreign tenant world", "slug": f"foreign-{uuid.uuid4().hex[:10]}"},
        )
        foreign_user_id = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :e, :n, 'participant', NULL)"
            ),
            {"i": foreign_user_id, "t": foreign_tenant_id, "e": foreign_email, "n": "Foreign Tenant Participant"},
        )

    # Mixed-case request spelling: the lookup must still normalize on
    # lower(email) while resolving only inside the admin's tenant.
    registered = admin.post(
        f"/v1/admin/events/{event_id}/participants",
        json={"email": foreign_email.upper(), "name": "Local Tenant Participant", "team_id": team_id},
    )
    assert registered.status_code == 201, registered.text
    result = registered.json()
    assert result["password_setup_required"] is True
    assert result["participant_id"] != foreign_user_id

    with app_engine.connect() as conn:
        rows = (
            conn.execute(
                text("SELECT id, tenant_id, role, password_hash FROM app.users WHERE lower(email) = :e"),
                {"e": foreign_email},
            )
            .mappings()
            .all()
        )
        assert len(rows) == 2, "the email now exists once per tenant (0031 tenant-scoped semantics)"
        assert {str(row["tenant_id"]) for row in rows} == {str(local_tenant_id), foreign_tenant_id}
        local_row = next(row for row in rows if str(row["tenant_id"]) == str(local_tenant_id))
        assert str(local_row["id"]) == result["participant_id"]
        assert local_row["role"] == "participant"
        assert local_row["password_hash"] is None
        local_membership = conn.execute(
            text("SELECT count(*) FROM app.team_members WHERE user_id = CAST(:u AS uuid)"),
            {"u": result["participant_id"]},
        ).scalar_one()
        foreign_membership = conn.execute(
            text("SELECT count(*) FROM app.team_members WHERE user_id = CAST(:u AS uuid)"),
            {"u": foreign_user_id},
        ).scalar_one()
    assert local_membership == 1, "the fresh local account is attached to the requested team"
    assert foreign_membership == 0, "the other tenant's account is never attached cross-tenant"


def test_unregistered_participant_cannot_be_created_without_admin(client):
    from conftest import participant_client

    participant = participant_client(client, "p1.team1@example.com")
    event_id = participant.get("/v1/me").json()["team"]["event_id"]
    response = participant.post(
        f"/v1/admin/events/{event_id}/participants",
        json={
            "email": f"self-register-{uuid.uuid4().hex[:8]}@example.com",
            "name": "Self Register",
            "team_id": participant.get("/v1/me").json()["team"]["id"],
        },
    )
    # PR-71 review F2: the staff-app route refuses the participant token at
    # the signature layer (401 AUTH_SESSION_REVOKED), before any role gate.
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_SESSION_REVOKED"


def test_staff_directory_ledger_read_and_admin_session_revocation(client, staff_identity_app_session):
    # staff_identity_app_session: /v1/auth/register INSERTs app.users, which is
    # admin_api's surface in production (PR #71 review finding 2) — the shared
    # pytest engine runs as the narrowed app_api role.
    from conftest import participant_client

    admin = _staff(client, "admin@example.com")
    org = _staff(client, "organizer@example.com")

    # --- staff directory: organizer+admin read (organizers read-only) ---
    org_listing = org.get("/v1/admin/users?role=staff")
    assert org_listing.status_code == 200, org_listing.text
    org_body = org_listing.json()
    assert org_body["users"]
    assert all(u["role"] in ("reviewer", "organizer", "admin") for u in org_body["users"])

    bad_role = admin.get("/v1/admin/users?role=root")
    assert bad_role.status_code == 422

    listing = admin.get("/v1/admin/users?role=staff")
    assert listing.status_code == 200, listing.text
    body = listing.json()
    emails = {u["email"] for u in body["users"]}
    assert "admin@example.com" in emails
    assert "organizer@example.com" in emails
    assert all(u["role"] in ("reviewer", "organizer", "admin") for u in body["users"])
    me = next(u for u in body["users"] if u["email"] == "admin@example.com")
    assert me["active_sessions"] >= 1
    assert me["sessions"]

    participant_listing = admin.get("/v1/admin/users?role=participant")
    assert participant_listing.status_code == 200, participant_listing.text
    assert participant_listing.json()["users"]
    assert all(u["role"] == "participant" for u in participant_listing.json()["users"])

    # --- register a fresh staff account and see it listed with its session ---
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    email = f"staff-dir-{uuid.uuid4().hex[:8]}@example.com"
    created = admin.post(
        "/v1/auth/register",
        json={"email": email, "name": "Staff Directory", "role": "reviewer", "password": STAFF_PW},
    )
    assert created.status_code == 201, created.text

    reviewer_token = login(client, email)["access_token"]
    listed = admin.get("/v1/admin/users?role=staff")
    reviewer_row = next(u for u in listed.json()["users"] if u["email"] == email)
    assert reviewer_row["active_sessions"] == 1
    assert reviewer_row["sessions"][0]["id"]
    assert reviewer_row["last_login_at"] is not None

    # --- admin session revocation ---
    victim = TestClient(client.app)
    victim.headers.update({"Authorization": f"Bearer {reviewer_token}"})
    assert victim.get("/v1/me").status_code == 200
    session_id = victim.get("/v1/me/sessions").json()[0]["id"]

    no_step_up = _staff(client, "admin@example.com")
    refused = no_step_up.post(f"/v1/admin/sessions/{session_id}/revoke")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"

    # An organizer is denied even with a fresh step-up: this revocation path is
    # admin-only, not step-up-only. Mutation guard — if admin_step_up_verified
    # ever started accepting organizers, any staff role could kill arbitrary
    # tenant sessions (including participants').
    org.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    refused_organizer = org.post(f"/v1/admin/sessions/{session_id}/revoke")
    assert refused_organizer.status_code == 403
    assert refused_organizer.json()["error"]["code"] == "AUTH_FORBIDDEN"

    revoked = admin.post(f"/v1/admin/sessions/{session_id}/revoke")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["ok"] is True
    # The revoked session's access token dies on the next request.
    assert victim.get("/v1/me").status_code == 401
    # Repeat / missing / malformed ids: uniform NOT_FOUND or 422.
    again = admin.post(f"/v1/admin/sessions/{session_id}/revoke")
    assert again.status_code == 404
    garbage = admin.post("/v1/admin/sessions/not-a-uuid/revoke")
    assert garbage.status_code == 422

    # --- event score-ledger read ---
    event_id = admin.get("/v1/admin/events").json()["events"][0]["id"]
    stages = admin.get(f"/v1/admin/events/{event_id}/live").json()["stages"]
    assert stages
    stage_id = stages[0]["id"]
    teams = admin.get(f"/v1/admin/events/{event_id}/teams").json()["teams"]
    assert teams
    team_id = teams[0]["id"]

    participant = participant_client(client, "p1.team1@example.com")
    # PR-71 review F2: both admin reads live on the staff app; a participant
    # token cannot authenticate there (401 AUTH_SESSION_REVOKED, role gate
    # unreached) — the surfaces stay closed to participants, one layer earlier
    # than the old 403.
    forbidden_ledger = participant.get(f"/v1/admin/events/{event_id}/ledger")
    assert forbidden_ledger.status_code == 401
    assert forbidden_ledger.json()["error"]["code"] == "AUTH_SESSION_REVOKED"

    # the directory stays closed to participants: organizer-only opening
    forbidden_directory = participant.get("/v1/admin/users?role=staff")
    assert forbidden_directory.status_code == 401
    assert forbidden_directory.json()["error"]["code"] == "AUTH_SESSION_REVOKED"

    adjustment = admin.post(
        "/v1/admin/adjustments",
        json={"stage_id": stage_id, "team_id": team_id, "points": 2.5, "reason": "ledger read test"},
    )
    assert adjustment.status_code == 200, adjustment.text

    ledger = admin.get(f"/v1/admin/events/{event_id}/ledger?team_id={team_id}&kind=adjustment")
    assert ledger.status_code == 200, ledger.text
    payload = ledger.json()
    assert payload["total"] >= 1
    assert payload["limit"] == 50 and payload["offset"] == 0
    entry = payload["entries"][0]
    assert entry["team_id"] == team_id
    assert entry["team_name"] == teams[0]["name"]
    assert entry["kind"] == "adjustment"
    assert entry["points"] == 2.5
    assert entry["reason_code"] == "MANUAL"
    assert entry["stage_id"] == stage_id

    bad_team = admin.get(f"/v1/admin/events/{event_id}/ledger?team_id=zzz")
    assert bad_team.status_code == 422
    bad_kind = admin.get(f"/v1/admin/events/{event_id}/ledger?kind=awardx")
    assert bad_kind.status_code == 422
