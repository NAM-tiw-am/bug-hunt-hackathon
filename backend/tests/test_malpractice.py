"""Malpractice telemetry and incident workflow.

Positive paths (silent ingestion, investigation, warnings, step-up confirmed
penalties), the audit trail those endpoints claim to write, and the
authorization / validation negatives that guard the workflow: per-route
anonymous (401) and participant (403) cases, organizer-to-penalty (403),
cross-tenant isolation (404), malformed UUID path parameters (422, not 500),
non-finite telemetry metadata (422), penalty validation and status-transition
rules, and coalescing/severity-escalation assertions against a single incident
row.
"""

from __future__ import annotations

import uuid as uuidlib

from app.db import app_session
from conftest import STAFF_PW, login, participant_client
from fastapi.testclient import TestClient
from sqlalchemy import text


def _staff(client: TestClient, email: str = "organizer@example.com", password: str = STAFF_PW) -> TestClient:
    token = login(client, email, password)["access_token"]
    sc = TestClient(client.app)
    sc.headers.update({"Authorization": f"Bearer {token}"})
    return sc


def _seeded_event_id(staff: TestClient) -> str:
    events = staff.get("/v1/admin/events").json()["events"]
    assert events, "seed must create at least one event"
    return events[0]["id"]


def _our_incident(staff: TestClient, event_id: str, *, type: str, participant_name: str) -> dict:
    """Find the incident created by this test's telemetry.

    Filtering by type and participant keeps the lookup stable even when other
    incidents exist; relying on incidents[0] alone would silently target an
    unrelated row.
    """
    listed = staff.get(f"/v1/admin/events/{event_id}/incidents", params={"type": type})
    assert listed.status_code == 200, listed.text
    matches = [i for i in listed.json()["incidents"] if i["participantName"] == participant_name]
    assert len(matches) == 1, f"expected exactly one {type} incident for {participant_name}"
    return matches[0]


def _audit_actions(incident_id: str) -> set[str]:
    with app_session() as s:
        rows = s.execute(
            text("SELECT action FROM audit.entries WHERE entity_type = 'incident' AND entity_id = :id"),
            {"id": incident_id},
        ).all()
    return {str(r.action) for r in rows}


def test_malpractice_audit_rows_use_the_event_scope_convention(client: TestClient):
    """Every incident audit row must be chained under ``event:{event_id}``.

    A bare-UUID scope (the pre-fix behaviour) forks a second per-event hash
    chain, so ``audit_verify`` reports the event scope as broken and every
    release/finalize gate fails closed with RELEASE_BLOCKED.
    """
    participant = participant_client(client, "p1.team1@example.com")
    assert participant.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    staff = _staff(client)
    event_id = _seeded_event_id(staff)
    participant_name = participant.get("/v1/me").json()["name"]
    incident_id = _our_incident(staff, event_id, type="ctrl_c", participant_name=participant_name)["id"]
    assert staff.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "under_review"}).status_code == 200

    with app_session() as s:
        scopes = [
            str(r.event_scope)
            for r in s.execute(
                text("SELECT event_scope FROM audit.entries WHERE entity_type = 'incident' AND entity_id = :id"),
                {"id": incident_id},
            ).all()
        ]
    assert scopes, "the incident workflow must write audit rows"
    assert set(scopes) == {f"event:{event_id}"}


def test_telemetry_is_silent_and_staff_can_investigate(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    participant_name = participant.get("/v1/me").json()["name"]
    response = participant.post(
        "/v1/malpractice/events",
        json={"type": "clipboard_paste", "detail": "Large paste", "metadata": {"length": 320}},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    staff = _staff(client)
    event_id = _seeded_event_id(staff)
    incident = _our_incident(staff, event_id, type="clipboard_paste", participant_name=participant_name)
    incident_id = incident["id"]
    assert incident["severity"] == "medium"
    assert incident["status"] == "new"
    assert incident["participantName"] == participant_name

    assert staff.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "under_review"}).status_code == 200
    assert (
        staff.post(f"/v1/admin/incidents/{incident_id}/notes", json={"body": "Reviewed event context."}).status_code
        == 200
    )
    detail = staff.get(f"/v1/admin/incidents/{incident_id}").json()
    assert {event["kind"] for event in detail["events"]} == {"telemetry_received", "status_change", "note_added"}
    assert detail["notes"][0]["body"] == "Reviewed event context."
    # The investigation workflow is audited end to end.
    assert "malpractice.event_received" in _audit_actions(incident_id)
    assert "incident.status_changed" in _audit_actions(incident_id)
    assert "incident.note_added" in _audit_actions(incident_id)


def test_telemetry_requires_participant_auth(client: TestClient):
    response = client.post("/v1/malpractice/events", json={"type": "ctrl_c"})
    assert response.status_code == 401


def test_repeated_telemetry_coalesces_into_one_incident_and_escalates_severity(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    for _ in range(3):
        assert participant.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT i.id, i.severity, i.status, count(e.id) AS event_count "
                    "FROM app.incidents i LEFT JOIN app.incident_events e ON e.incident_id = i.id "
                    "WHERE i.type = 'ctrl_c' GROUP BY i.id, i.severity, i.status"
                )
            )
            .mappings()
            .all()
        )
    # Coalescing: three telemetry events in the 10-minute window are ONE incident.
    assert len(rows) == 1
    assert rows[0]["severity"] == "high"  # escalation at the third event (>= 2 prior events)
    assert rows[0]["status"] == "new"
    assert int(rows[0]["event_count"]) == 3  # one telemetry_received + two telemetry_appended


def test_medium_severity_pastes_escalate_to_high_only_at_the_third_event(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    staff = _staff(client)
    event_id = _seeded_event_id(staff)
    participant_name = participant.get("/v1/me").json()["name"]

    def severity() -> str:
        return _our_incident(staff, event_id, type="clipboard_paste", participant_name=participant_name)["severity"]

    for _ in range(2):
        assert (
            participant.post(
                "/v1/malpractice/events", json={"type": "clipboard_paste", "metadata": {"length": 320}}
            ).status_code
            == 200
        )
    assert severity() == "medium"  # large paste is medium on creation and stays medium on the second event
    participant.post("/v1/malpractice/events", json={"type": "clipboard_paste", "metadata": {"length": 320}})
    assert severity() == "high"  # third event in the window escalates


def test_telemetry_rate_limit_is_enforced(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    for _ in range(30):
        assert participant.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    limited = participant.post("/v1/malpractice/events", json={"type": "ctrl_c"})
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "AUTH_RATE_LIMITED"


def test_telemetry_rejects_non_finite_metadata_values(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    for raw in ('{"type":"ctrl_c","metadata":{"length":NaN}}', '{"type":"ctrl_c","metadata":{"v":Infinity}}'):
        response = participant.post(
            "/v1/malpractice/events",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422, response.text
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    with app_session() as s:
        count = s.execute(text("SELECT count(*) FROM app.incidents")).scalar_one()
    assert int(count) == 0  # rejected telemetry must not leave a partial incident behind


def test_malpractice_admin_routes_reject_anonymous_and_participant_callers(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    assert participant.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    staff = _staff(client)
    event_id = _seeded_event_id(staff)
    incidents = staff.get(f"/v1/admin/events/{event_id}/incidents").json()["incidents"]
    assert incidents
    incident_id = incidents[0]["id"]

    routes = [
        ("GET", "/v1/admin/malpractice/event-types", None),
        ("GET", f"/v1/admin/events/{event_id}/incidents", None),
        ("GET", f"/v1/admin/incidents/{incident_id}", None),
        ("PATCH", f"/v1/admin/incidents/{incident_id}/status", {"status": "under_review"}),
        ("POST", f"/v1/admin/incidents/{incident_id}/notes", {"body": "note"}),
        ("POST", f"/v1/admin/incidents/{incident_id}/warning", {"body": "warning"}),
        ("POST", f"/v1/admin/incidents/{incident_id}/penalty", {"amount": 5, "reason": "r", "confirm": True}),
    ]
    for method, url, body in routes:
        # Anonymous callers are unauthenticated (401) on every admin route.
        anonymous = client.request(method, url, json=body)
        assert anonymous.status_code == 401, (method, url, anonymous.status_code)
        # Participants are forbidden (403) even with a fully valid token.
        as_participant = participant.request(method, url, json=body)
        assert as_participant.status_code == 403, (method, url, as_participant.status_code)


def test_penalty_route_rejects_organizers_and_requires_step_up(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    assert participant.post("/v1/malpractice/events", json={"type": "ctrl_shift_i"}).status_code == 200
    staff = _staff(client)
    event_id = _seeded_event_id(staff)
    participant_name = participant.get("/v1/me").json()["name"]
    incident_id = _our_incident(staff, event_id, type="ctrl_shift_i", participant_name=participant_name)["id"]

    organizer = _staff(client)  # organizer role, no step-up: both gates must fail closed
    organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    forbidden = organizer.post(
        f"/v1/admin/incidents/{incident_id}/penalty",
        json={"amount": 10, "reason": "Confirmed misconduct", "confirm": True},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "AUTH_FORBIDDEN"

    admin = _staff(client, "admin@example.com")
    no_step_up = admin.post(
        f"/v1/admin/incidents/{incident_id}/penalty",
        json={"amount": 10, "reason": "Confirmed misconduct", "confirm": True},
    )
    assert no_step_up.status_code == 403
    assert no_step_up.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"


def test_warning_and_confirmed_penalty_write_audited_ledger_entry(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    assert participant.post("/v1/malpractice/events", json={"type": "ctrl_shift_i"}).status_code == 200
    organizer = _staff(client)
    event_id = _seeded_event_id(organizer)
    participant_name = participant.get("/v1/me").json()["name"]
    incident = _our_incident(organizer, event_id, type="ctrl_shift_i", participant_name=participant_name)
    incident_id = incident["id"]
    assert incident["severity"] == "medium"  # Ctrl+Shift+I telemetry is medium at creation

    assert (
        organizer.post(
            f"/v1/admin/incidents/{incident_id}/warning", json={"body": "Please stop this activity."}
        ).status_code
        == 200
    )
    organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "under_review"}).raise_for_status()
    organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "confirmed"}).raise_for_status()

    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    applied = admin.post(
        f"/v1/admin/incidents/{incident_id}/penalty",
        json={"amount": 10, "reason": "Confirmed misconduct", "confirm": True},
    )
    assert applied.status_code == 200, applied.text
    assert applied.json() == {"ok": True, "penalty_points": -10.0, "status": "action_taken"}
    duplicate = admin.post(
        f"/v1/admin/incidents/{incident_id}/penalty",
        json={"amount": 10, "reason": "Confirmed misconduct", "confirm": True},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    with app_session() as session:
        ledger = (
            session.execute(
                text(
                    "SELECT points,category,incident_id FROM app.score_ledger_entries WHERE incident_id=CAST(:id AS uuid)"
                ),
                {"id": incident_id},
            )
            .mappings()
            .one()
        )
        warning = (
            session.execute(
                text("SELECT body, admin_id FROM app.warnings WHERE incident_id=CAST(:id AS uuid)"),
                {"id": incident_id},
            )
            .mappings()
            .one()
        )
    assert float(ledger["points"]) == -10.0
    assert ledger["category"] == "malpractice"
    assert str(ledger["incident_id"]) == incident_id
    assert warning["body"] == "Please stop this activity."
    # The warning, the investigation and the penalty are all in the audit trail.
    assert "incident.warning_issued" in _audit_actions(incident_id)
    assert "malpractice.penalty_applied" in _audit_actions(incident_id)


def test_penalty_validation_negatives(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    assert participant.post("/v1/malpractice/events", json={"type": "ctrl_shift_i"}).status_code == 200
    organizer = _staff(client)
    event_id = _seeded_event_id(organizer)
    participant_name = participant.get("/v1/me").json()["name"]
    incident = _our_incident(organizer, event_id, type="ctrl_shift_i", participant_name=participant_name)
    incident_id = incident["id"]
    organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "under_review"}).raise_for_status()
    organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "confirmed"}).raise_for_status()

    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    url = f"/v1/admin/incidents/{incident_id}/penalty"
    base = {"amount": 10, "reason": "Confirmed misconduct", "confirm": True}

    # Human confirmation is explicit: confirm=false never writes a penalty.
    for payload in (
        {**base, "confirm": False},
        {**base, "reason": "   "},  # whitespace-only reason is blank
        {**base, "amount": 10.123},  # more than two decimals
        {**base, "amount": 0},  # pydantic gt=0
        {**base, "amount": -5},  # pydantic gt=0
    ):
        response = admin.post(url, json=payload)
        assert response.status_code == 422, (payload, response.text)
    # A rejected penalty must not mark the incident or the ledger.
    with app_session() as s:
        row = s.execute(
            text("SELECT penalty_applied, status FROM app.incidents WHERE id=CAST(:id AS uuid)"), {"id": incident_id}
        ).one()
        ledger_count = s.execute(
            text("SELECT count(*) FROM app.score_ledger_entries WHERE incident_id=CAST(:id AS uuid)"),
            {"id": incident_id},
        ).scalar_one()
    assert row.penalty_applied is False
    assert row.status == "confirmed"
    assert int(ledger_count) == 0


def test_penalty_rejects_unconfirmed_incident_and_missing_stage(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    for _ in range(2):
        assert participant.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    organizer = _staff(client)
    event_id = _seeded_event_id(organizer)
    participant_name = participant.get("/v1/me").json()["name"]
    incidents = [
        i
        for i in organizer.get(f"/v1/admin/events/{event_id}/incidents", params={"type": "ctrl_c"}).json()["incidents"]
        if i["participantName"] == participant_name
    ]
    assert len(incidents) == 1  # coalesced into one incident
    incident_id = incidents[0]["id"]

    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    payload = {"amount": 10, "reason": "Confirmed misconduct", "confirm": True}

    # An incident still in "new" status cannot take a penalty.
    unconfirmed = admin.post(f"/v1/admin/incidents/{incident_id}/penalty", json=payload)
    assert unconfirmed.status_code == 422
    assert "status" in unconfirmed.json()["error"]["details"]

    # An incident without a stage has no ledger stage to append to.
    with app_session() as s:
        s.execute(
            text("UPDATE app.incidents SET status='confirmed', stage_id=NULL WHERE id=CAST(:id AS uuid)"),
            {"id": incident_id},
        )
    no_stage = admin.post(f"/v1/admin/incidents/{incident_id}/penalty", json=payload)
    assert no_stage.status_code == 422
    assert "stage_id" in no_stage.json()["error"]["details"]
    with app_session() as s:
        ledger_count = s.execute(
            text("SELECT count(*) FROM app.score_ledger_entries WHERE incident_id=CAST(:id AS uuid)"),
            {"id": incident_id},
        ).scalar_one()
    assert int(ledger_count) == 0


def test_status_transitions_and_filters_are_validated(client: TestClient):
    participant = participant_client(client, "p1.team1@example.com")
    assert participant.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    organizer = _staff(client)
    event_id = _seeded_event_id(organizer)
    participant_name = participant.get("/v1/me").json()["name"]
    incident = _our_incident(organizer, event_id, type="ctrl_c", participant_name=participant_name)
    incident_id = incident["id"]

    # "new" may only move to under_review/dismissed; the pydantic pattern
    # rejects unknown statuses and severities outright.
    for payload in (
        {"status": "confirmed"},  # illegal transition from new
        {"status": "nonsense"},  # unknown status
        {"status": "under_review", "severity": "bogus"},  # unknown severity
    ):
        response = organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json=payload)
        assert response.status_code == 422, (payload, response.text)

    # dismissed is terminal except for reopening under_review.
    organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "dismissed"}).raise_for_status()
    assert organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "confirmed"}).status_code == 422

    # Blank notes are rejected before anything is written.
    assert organizer.post(f"/v1/admin/incidents/{incident_id}/notes", json={"body": "   "}).status_code == 422
    with app_session() as s:
        notes = s.execute(
            text("SELECT count(*) FROM app.incident_notes WHERE incident_id=CAST(:id AS uuid)"), {"id": incident_id}
        ).scalar_one()
    assert int(notes) == 0


def test_incident_listing_filter_validation(client: TestClient):
    organizer = _staff(client)
    event_id = _seeded_event_id(organizer)
    url = f"/v1/admin/events/{event_id}/incidents"
    for params in (
        {"type": "bogus"},
        {"status": "bogus"},
        {"severity": "bogus"},
        {"team_id": "not-a-uuid"},
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ):
        response = organizer.get(url, params=params)
        assert response.status_code == 422, (params, response.text)
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    ok = organizer.get(url, params={"limit": 1, "offset": 0, "type": "clipboard_paste"})
    assert ok.status_code == 200
    assert ok.json()["limit"] == 1 and ok.json()["offset"] == 0


def test_malformed_uuid_path_params_are_rejected_not_500(client: TestClient):
    organizer = _staff(client)
    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    for method, url, body in (
        ("GET", "/v1/admin/events/not-a-uuid/incidents", None),
        ("GET", "/v1/admin/incidents/not-a-uuid", None),
        ("PATCH", "/v1/admin/incidents/not-a-uuid/status", {"status": "under_review"}),
        ("POST", "/v1/admin/incidents/not-a-uuid/notes", {"body": "x"}),
        ("POST", "/v1/admin/incidents/not-a-uuid/warning", {"body": "x"}),
        ("POST", "/v1/admin/incidents/not-a-uuid/penalty", {"amount": 5, "reason": "x", "confirm": True}),
    ):
        caller = admin if url.endswith("/penalty") else organizer
        response = caller.request(method, url, json=body)
        assert response.status_code == 422, (url, response.status_code, response.text)
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_incident_routes_are_tenant_scoped(client: TestClient):
    # Create a real incident in the seeded tenant.
    participant = participant_client(client, "p1.team1@example.com")
    assert participant.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    organizer = _staff(client)
    event_id = _seeded_event_id(organizer)
    listed = organizer.get(f"/v1/admin/events/{event_id}/incidents")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1  # sanity: the seeded tenant sees its incident
    incident_id = listed.json()["incidents"][0]["id"]

    # Seed a second tenant with its own organizer and admin (data model is
    # multi-tenant; v1 runs one club, so this is the deployment-ready guard).
    from app import security

    other_password = "Other-Tenant!Passw0rd!"
    other_hash = security.hash_password(other_password)
    with app_session() as s:
        other_tenant = str(uuidlib.uuid4())
        s.execute(
            text("INSERT INTO app.tenants (id, name, slug) VALUES (CAST(:i AS uuid), :n, :sl)"),
            {"i": other_tenant, "n": "Other Club", "sl": "other-club"},
        )
        for email, name, role in (
            ("organizer.other@example.com", "Other Organizer", "organizer"),
            ("admin.other@example.com", "Other Admin", "admin"),
        ):
            s.execute(
                text(
                    "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) "
                    "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :e, :n, :r, :p)"
                ),
                {"i": str(uuidlib.uuid4()), "t": other_tenant, "e": email, "n": name, "r": role, "p": other_hash},
            )

    other_organizer = _staff(client, "organizer.other@example.com", other_password)
    # The foreign organizer must not read the seeded tenant's event or incident.
    assert other_organizer.get(f"/v1/admin/events/{event_id}/incidents").status_code == 404
    assert other_organizer.get(f"/v1/admin/incidents/{incident_id}").status_code == 404
    assert (
        other_organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "under_review"}).status_code
        == 404
    )
    assert other_organizer.post(f"/v1/admin/incidents/{incident_id}/notes", json={"body": "x"}).status_code == 404
    assert other_organizer.post(f"/v1/admin/incidents/{incident_id}/warning", json={"body": "x"}).status_code == 404

    other_admin = _staff(client, "admin.other@example.com", other_password)
    other_admin.post("/v1/auth/step-up", json={"password": other_password}).raise_for_status()
    penalty = other_admin.post(
        f"/v1/admin/incidents/{incident_id}/penalty",
        json={"amount": 10, "reason": "Cross-tenant attempt", "confirm": True},
    )
    assert penalty.status_code == 404

    # And the foreign tenant wrote nothing into the seeded tenant's incident.
    with app_session() as s:
        notes = s.execute(
            text("SELECT count(*) FROM app.incident_notes WHERE incident_id=CAST(:id AS uuid)"), {"id": incident_id}
        ).scalar_one()
        warnings = s.execute(
            text("SELECT count(*) FROM app.warnings WHERE incident_id=CAST(:id AS uuid)"), {"id": incident_id}
        ).scalar_one()
        ledger = s.execute(
            text("SELECT count(*) FROM app.score_ledger_entries WHERE incident_id=CAST(:id AS uuid)"),
            {"id": incident_id},
        ).scalar_one()
    assert (int(notes), int(warnings), int(ledger)) == (0, 0, 0)
