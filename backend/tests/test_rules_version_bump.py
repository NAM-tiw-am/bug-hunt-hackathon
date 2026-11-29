"""Rules-version invalidation when frozen participant obligations change."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from app import deps
from app.db import app_session
from app.errors import ApiError
from conftest import STAFF_PW, login
from fastapi.testclient import TestClient
from sqlalchemy import text

CHANGED_CONFIG = {
    "scoring": {"weights": {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2}},
    "public_summary": {"mode": "offline"},
}


def _staff(client: TestClient) -> TestClient:
    token = login(client, "organizer@example.com")["access_token"]
    staff = TestClient(client.app)
    staff.headers.update({"Authorization": f"Bearer {token}"})
    staff.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    return staff


def _create_event(organizer: TestClient) -> str:
    response = organizer.post(
        "/v1/admin/events",
        json={
            "name": "Rules Version Coverage Event",
            "slug": f"rules-version-{uuid.uuid4().hex[:12]}",
            "duration_minutes": 90,
            "max_participants": 8,
            "max_teams": 2,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["event_id"]


def _state(event_id: str) -> dict:
    with app_session() as session:
        row = (
            session.execute(
                text("SELECT config, config_version, rules_version FROM app.events WHERE id = CAST(:e AS uuid)"),
                {"e": event_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def test_no_op_freeze_does_not_bump_rules_version(client):
    organizer = _staff(client)
    event_id = _create_event(organizer)
    before = _state(event_id)

    response = organizer.post(
        f"/v1/admin/events/{event_id}/config",
        json={"config": before["config"], "reason": "No participant-facing change", "freeze": True},
    )

    assert response.status_code == 200, response.text
    after = _state(event_id)
    assert after["rules_version"] == before["rules_version"]
    assert after["config_version"] == before["config_version"] + 1


def test_changed_freeze_bumps_rules_version(client):
    organizer = _staff(client)
    event_id = _create_event(organizer)
    before = _state(event_id)

    response = organizer.post(
        f"/v1/admin/events/{event_id}/config",
        json={"config": CHANGED_CONFIG, "reason": "Participant obligations changed", "freeze": True},
    )

    assert response.status_code == 200, response.text
    after = _state(event_id)
    assert after["rules_version"] == before["rules_version"] + 1
    assert after["config_version"] == before["config_version"] + 1
    assert after["config"] == CHANGED_CONFIG


def test_draft_revision_does_not_bump_rules_version(client):
    organizer = _staff(client)
    event_id = _create_event(organizer)
    before = _state(event_id)

    response = organizer.post(
        f"/v1/admin/events/{event_id}/config",
        json={"config": CHANGED_CONFIG, "reason": "Draft only", "freeze": False},
    )

    assert response.status_code == 200, response.text
    after = _state(event_id)
    assert after["rules_version"] == before["rules_version"]
    assert after["config_version"] == before["config_version"]


def test_rules_bump_invalidates_stale_acceptance(client):
    organizer = _staff(client)
    event_id = _create_event(organizer)
    with app_session() as session:
        session.execute(text("UPDATE app.events SET status = 'live' WHERE id = CAST(:e AS uuid)"), {"e": event_id})
    token = login(client, "p1.team1@example.com")["access_token"]
    participant = TestClient(client.app)
    participant.headers.update({"Authorization": f"Bearer {token}"})
    with app_session() as session:
        row = (
            session.execute(
                text("SELECT id, tenant_id FROM app.users WHERE email = :email"), {"email": "p1.team1@example.com"}
            )
            .mappings()
            .one()
        )
    principal = SimpleNamespace(id=str(row["id"]), tenant_id=str(row["tenant_id"]), role="participant")
    assert participant.post("/v1/me/acceptances", json={}).status_code == 200
    deps.require_rules_accepted(principal)

    freeze = organizer.post(
        f"/v1/admin/events/{event_id}/config",
        json={"config": CHANGED_CONFIG, "reason": "New obligations", "freeze": True},
    )
    assert freeze.status_code == 200, freeze.text

    with pytest.raises(ApiError) as caught:
        deps.require_rules_accepted(principal)
    assert caught.value.code == "RULES_NOT_ACCEPTED"

    assert participant.post("/v1/me/acceptances", json={}).status_code == 200
    deps.require_rules_accepted(principal)
