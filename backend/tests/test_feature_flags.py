"""REM-036 runtime feature flags: view, ceiling, audited flip, enforcement.

Covers the code-side slice of the finding:
- staff-only view of the flag catalog (participants forbidden),
- a flip is admin + step-up + reason and is audited,
- a runtime flip can only disable: locked flags (env ceiling denies) cannot
  be enabled at runtime,
- the submission kill switch actually gates the intake endpoint.
"""

from __future__ import annotations

import uuid

from conftest import STAFF_PW, login
from fastapi.testclient import TestClient


def _staff(client, email: str) -> TestClient:
    signed_in = login(client, email, STAFF_PW)
    staff = TestClient(client.app)
    staff.headers.update({"Authorization": f"Bearer {signed_in['access_token']}"})
    return staff


def test_flags_view_is_staff_only(client):
    participant = _staff(client, "p1.team1@example.com")
    r = participant.get("/v1/ops/flags")
    # PR #71 review F2: a participant token cannot authenticate on the staff
    # portal at all (per-portal key chains + audiences) — 401 at the auth
    # layer, strictly stronger than the old role-check 403.
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "AUTH_SESSION_REVOKED"

    reviewer = _staff(client, "reviewer1@example.com")
    r = reviewer.get("/v1/ops/flags")
    assert r.status_code == 200, r.text
    names = {flag["name"] for flag in r.json()["flags"]}
    assert "flag_submissions_enabled" in names
    assert "flag_runner_enabled" in names


def test_flag_flip_requires_admin_step_up_and_reason(client, staff_identity_app_session):
    # staff_identity_app_session (PR #71 review finding 2): the admin flag
    # route writes app.feature_flags — an admin-plane table the narrowed
    # app_api role can no longer write — so the in-process staff surface
    # runs on the production staff credential (admin_api).
    organizer = _staff(client, "organizer@example.com")
    # without step-up: rejected
    no_step = organizer.post(
        "/v1/admin/ops/flags/flag_disputes_enabled",
        json={"enabled": False, "reason": "incident drill without step-up"},
    )
    assert no_step.status_code == 403
    assert no_step.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"

    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    # reason is mandatory (audited operator action)
    no_reason = admin.post("/v1/admin/ops/flags/flag_disputes_enabled", json={"enabled": False})
    assert no_reason.status_code == 422, no_reason.text
    assert "reason" in no_reason.text

    # unknown flag names are rejected by the allow-list
    unknown = admin.post("/v1/admin/ops/flags/flag_nonsense", json={"enabled": False, "reason": "not a real flag"})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "FEATURE_FLAG_INVALID"

    # a valid flip is applied and reported back. The flip is restored in a
    # finally block: an assertion failure between flip and restore would
    # otherwise leave disputes disabled for the rest of the session and turn
    # one real failure into cascading unrelated failures.
    flip = admin.post(
        "/v1/admin/ops/flags/flag_disputes_enabled",
        json={"enabled": False, "reason": "test: pause dispute intake during the drill"},
    )
    try:
        assert flip.status_code == 200, flip.text
        assert flip.json() == {"name": "flag_disputes_enabled", "enabled": False, "previous": True}

        # the change is audited
        from app.db import app_session
        from sqlalchemy import text

        with app_session() as s:
            row = s.execute(
                text(
                    "SELECT action, entity_id FROM audit.entries WHERE entity_id = 'flag_disputes_enabled' ORDER BY ts DESC LIMIT 1"
                )
            ).first()
        assert row is not None and row[0] == "ops.flag_changed"

        # ...and visible in the staff view as an overlay with the reason
        view = admin.get("/v1/ops/flags").json()["flags"]
        disputes = next(flag for flag in view if flag["name"] == "flag_disputes_enabled")
        assert disputes["overlay_enabled"] is False
        assert disputes["effective_enabled"] is False
        assert "drill" in disputes["reason"]
    finally:
        # restore for other tests
        restore = admin.post(
            "/v1/admin/ops/flags/flag_disputes_enabled",
            json={"enabled": True, "reason": "test: restore dispute intake after the drill"},
        )
    assert restore.status_code == 200, restore.text


def test_locked_flag_cannot_be_enabled_at_runtime(client):
    """runner_enabled is False in the boot config; the overlay must not grant it."""
    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    locked = admin.post(
        "/v1/admin/ops/flags/flag_runner_enabled",
        json={"enabled": True, "reason": "test: attempt to grant the runner at runtime"},
    )
    assert locked.status_code == 422, locked.text
    assert locked.json()["error"]["code"] == "FEATURE_FLAG_INVALID"

    view = admin.get("/v1/ops/flags").json()["flags"]
    runner = next(flag for flag in view if flag["name"] == "flag_runner_enabled")
    # effective stays disabled even though the overlay row may exist
    assert runner["ceiling_enabled"] is False
    assert runner["effective_enabled"] is False


def test_submission_kill_switch_gates_intake(client, staff_identity_app_session):
    """Flipping flag_submissions_enabled off returns SUBMISSIONS_DISABLED."""
    # staff_identity_app_session: the flag flip is an admin-plane write
    # (app.feature_flags) — see test_flag_flip_requires_admin_step_up_and_reason.
    from flow_helpers import enter_workspace, flow_client, go_live, lock_repo

    go_live(client)
    pc = flow_client(client, "p1.team1@example.com")
    lock_repo(pc).raise_for_status()
    enter_workspace(pc, 1).raise_for_status()

    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    flip = admin.post(
        "/v1/admin/ops/flags/flag_submissions_enabled",
        json={"enabled": False, "reason": "test: emergency pause of the submission intake"},
    )
    assert flip.status_code == 200, flip.text

    try:
        r = pc.post(
            "/v1/levels/1/submit",
            json={"flags": [], "confirm_empty": True},
            headers={"Idempotency-Key": f"kill-switch-{uuid.uuid4()}"},
        )
        assert r.status_code == 503, r.text
        assert r.json()["error"]["code"] == "SUBMISSIONS_DISABLED"
    finally:
        admin.post(
            "/v1/admin/ops/flags/flag_submissions_enabled",
            json={"enabled": True, "reason": "test: restore the submission intake"},
        ).raise_for_status()

    restored = pc.post(
        "/v1/levels/1/submit",
        json={"flags": [], "confirm_empty": True},
        headers={"Idempotency-Key": f"kill-switch-restore-{uuid.uuid4()}"},
    )
    assert restored.status_code == 202, restored.text
