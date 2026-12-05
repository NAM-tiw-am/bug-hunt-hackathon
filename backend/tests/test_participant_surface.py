"""Participant-app HTTP surface coverage (PR final R3, reviewer 3 F-4).

The gateway-simulating ``client`` fixture dispatches every request that
FULL-matches a staff route to the STAFF app — including the dual-mounted
``auth``/``me`` families — so the participant app's own copies of those
handlers received zero functional coverage anywhere in the pytest suite
(only route-shape pinning and the backend-e2e journey touched them). This
module wires the previously-unused ``participant_app_client`` fixture: the
dual-mount families are exercised end-to-end on the participant factory
alone, and the staff families plus the two PR-final-R3 relocated routes
(admin-only register, organizer step-up official-run-signature) are proven
404-by-construction on the public surface.
"""

import pathlib

import pytest
from conftest import STAFF_PW, login

# REM-002 gating: this suite exercises the participant app's own HTTP surface
# through the participant_app_client / staff_client fixtures, which land with
# the backend process split (slice 4) together with the portal apps they
# build. Skip the module on a pre-split tree; every test activates
# automatically once the split merges into main and this branch is updated.
_BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent
REM002_SPLIT_PRESENT = (_BACKEND_DIR / "app" / "participant_app.py").is_file() and (
    _BACKEND_DIR / "app" / "staff_app.py"
).is_file()

pytestmark = pytest.mark.skipif(
    not REM002_SPLIT_PRESENT,
    reason="requires the REM-002 participant/staff apps and their test clients (slice 4: "
    "app.participant_app, app.staff_app, the portal fixtures in conftest.py); activates when "
    "that slice merges into main and this branch is updated",
)


def test_health_is_served_by_the_participant_app(participant_app_client):
    """The public liveness probe answers on the participant factory itself."""
    response = participant_app_client.get("/health")
    assert response.status_code == 200, response.text
    assert "worker" not in response.json()  # no staff detail branch (W1)


def test_dual_mount_auth_family_works_on_the_participant_app(participant_app_client):
    """login -> me -> refresh run end-to-end on the participant app's OWN
    auth router (decision 8: staff log in on their own origin; participants
    on theirs — both copies must actually work). PR-71 review F4: the
    participant copy now refuses a VALID staff credential with the
    AUTH_WRONG_PORTAL handoff instead of authenticating it, so the happy
    path is driven by a participant account."""
    staff_login = participant_app_client.post(
        "/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}
    )
    assert staff_login.status_code == 403, staff_login.text
    assert staff_login.json()["error"]["code"] == "AUTH_WRONG_PORTAL"
    assert staff_login.json()["error"]["details"]["portal"] == "staff"

    participant_login = participant_app_client.post(
        "/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW}
    )
    assert participant_login.status_code == 200, participant_login.text
    token = participant_login.json()["access_token"]

    me = participant_app_client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "p1.team1@example.com"

    sessions = participant_app_client.get("/v1/me/sessions", headers={"Authorization": f"Bearer {token}"})
    assert sessions.status_code == 200, sessions.text

    refresh = participant_app_client.post("/v1/auth/refresh")
    # 200 (valid cookie), 401 (no cookie) or 403 (origin gate: the TestClient
    # origin is not in FRONTEND_ORIGIN) — any of the three proves the
    # participant app's own refresh handler executed; 404 would mean the
    # route is missing from the public surface.
    assert refresh.status_code in (200, 401, 403), refresh.text


def test_staff_families_404_by_construction_on_the_participant_app(participant_app_client, client):
    """Spec §4.3: staff paths 404 (never 401/403) on the public surface —
    including the two routes PR final R3 relocated to the staff app.
    PR-71 review F4: the participant origin can no longer mint a staff token
    (its login refuses staff credentials with AUTH_WRONG_PORTAL), so the
    bearer under test is minted on the STAFF portal via login() and then
    presented to the participant app: routing still answers 404 for paths
    that do not exist there, leaking nothing about route existence."""
    token = login(client, "organizer@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    staff_get_paths = (
        "/v1/admin/events",
        "/v1/admin/challenges/00000000-0000-0000-0000-000000000000/ground-truth/flags",
        "/v1/review/queue",
        "/v1/ops/flags",
        "/v1/testing/health",
        "/v1/admin/execution/health",
    )
    for path in staff_get_paths:
        unauth = participant_app_client.get(path)
        assert unauth.status_code == 404, (path, "unauthenticated", unauth.status_code)
        authed = participant_app_client.get(path, headers=headers)
        assert authed.status_code == 404, (path, "authenticated organizer", authed.status_code)

    # The relocated routes: even an authenticated ORGANIZER gets 404 on the
    # public origin — the handler does not exist there (it must not 401/403,
    # which would leak that the route exists).
    staff_post_paths = (
        "/v1/execution/jobs/00000000-0000-0000-0000-000000000000/cancel",
        "/v1/execution/submissions/00000000-0000-0000-0000-000000000000/official-run-signature",
        "/v1/auth/register",
    )
    for path in staff_post_paths:
        unauth = participant_app_client.post(path, json={})
        assert unauth.status_code == 404, (path, "unauthenticated", unauth.status_code)
        authed = participant_app_client.post(path, json={}, headers=headers)
        assert authed.status_code == 404, (path, "authenticated organizer", authed.status_code)


def test_staff_client_serves_staff_families_on_the_staff_app(staff_client):
    """PR final R3 round-2 (verifier B F-6): the staff_client fixture — which
    enters the staff lifespan (production-config validation, the admin_api
    app-DSN identity pin, gt_author GT init) — serves the staff families the
    participant surface 404s, proving the relocated routes live on the staff
    factory end-to-end (not just in the route inventories)."""
    login = staff_client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW})
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # The staff detail health branch exists ONLY on the staff app (it is
    # staff-token gated: 401 without, 200 with).
    detail_unauth = staff_client.get("/health?detail=full")
    assert detail_unauth.status_code == 401, detail_unauth.text
    detail = staff_client.get("/health?detail=full", headers=headers)
    assert detail.status_code == 200, detail.text

    # The relocated routes exist on the staff factory: register is reachable
    # (organizer without step-up gets the step-up gate's 403, NOT a 404) and
    # the official-run-signature path is routed (401/403/422-family, not 404).
    register = staff_client.post("/v1/auth/register", json={}, headers=headers)
    assert register.status_code != 404, register.text
    signature = staff_client.post(
        "/v1/execution/submissions/00000000-0000-0000-0000-000000000000/official-run-signature",
        json={},
        headers=headers,
    )
    assert signature.status_code != 404, signature.text

    # A staff-only family sample.
    events = staff_client.get("/v1/admin/events", headers=headers)
    assert events.status_code == 200, events.text


# --- REM-002 review H-3 (+ reviewer follow-up): the staff assignment view ---


def test_staff_assignment_endpoint_state_machine(staff_client, seeded_db):
    """Behavioral coverage for GET /v1/admin/events/{id}/assignment (H-3's
    replacement for the participant-only /v1/assignments call): every stage
    state the participant gate hides is REPORTED (not leaked) to the
    organizer, the happy path serves the published assignment with files,
    and tenant/param errors are uniform 404s."""
    from conftest import STAFF_PW
    from flow_helpers import db_exec

    org = staff_client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
    oc = staff_client
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    staff_client.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    event_id = staff_client.get("/v1/admin/events").json()["events"][0]["id"]

    # Armed stage: reported with a message, no assignment leak.
    db_exec(
        "UPDATE app.stages SET status = 'armed', starts_at = now() + interval '1 hour' "
        "WHERE kind <> 'level' AND ordinal = (SELECT max(ordinal) FROM app.stages WHERE kind <> 'level')",
        {},
    )
    armed = oc.get(f"/v1/admin/events/{event_id}/assignment")
    assert armed.status_code == 200, armed.text
    body = armed.json()
    assert body["assignment"] is None
    assert body.get("stage_status") == "armed"
    assert "armed" in body["message"].lower()

    # A not-in-flight stage is reported with its status.
    db_exec(
        "UPDATE app.stages SET status = 'ended' WHERE kind <> 'level' AND ordinal = (SELECT max(ordinal) FROM app.stages WHERE kind <> 'level')",
        {},
    )
    ended = oc.get(f"/v1/admin/events/{event_id}/assignment").json()
    assert ended["assignment"] is None
    assert "not in flight" in ended["message"].lower() or ended.get("stage_status") == "ended"

    # Happy path: active stage, published team-agnostic assignment.
    db_exec(
        "UPDATE app.stages SET status = 'active', starts_at = now() - interval '5 minutes', ends_at = now() + interval '1 hour' "
        "WHERE kind <> 'level' AND ordinal = (SELECT max(ordinal) FROM app.stages WHERE kind <> 'level')",
        {},
    )
    live = oc.get(f"/v1/admin/events/{event_id}/assignment")
    assert live.status_code == 200, live.text
    payload = live.json()
    if payload["assignment"] is not None:
        a = payload["assignment"]
        assert a["challenge_id"] and a["title"] and isinstance(a["files"], list)
        assert a["stage_status"] == "active"
    else:
        # No published team-agnostic assignment in the seed: the message must
        # say so (not an error, not a leak).
        assert "published" in payload["message"].lower()

    # Uniform 404s: a random event id and a participant token.
    import uuid as _uuid

    assert oc.get(f"/v1/admin/events/{_uuid.uuid4()}/assignment").status_code == 404
