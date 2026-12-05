"""UUID boundary validation and catalogued error responses."""

from __future__ import annotations

import asyncio
import uuid

from app.http_stack import data_error_handler
from conftest import STAFF_PW, login, participant_client
from fastapi import Request
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, flow_client, go_live, lock_repo
from sqlalchemy.exc import DataError

VALID_CONFIG = {
    "scoring": {"weights": {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2}},
    "public_summary": {},
}


def _staff(client: TestClient, email: str = "organizer@example.com") -> TestClient:
    token = login(client, email)["access_token"]
    staff = TestClient(client.app)
    staff.headers.update({"Authorization": f"Bearer {token}"})
    staff.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    return staff


def _assert_validation(response, field: str):
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert body["error"]["details"] == {field: "Must be a UUID."}
    assert response.headers["X-Request-Id"] == body["error"]["request_id"]


def test_malformed_participant_uuids_use_validation_envelope(client):
    pc = participant_client(client, "p1.team1@example.com")

    _assert_validation(pc.get("/v1/leaderboard/not-a-uuid"), "stage_id")
    _assert_validation(pc.get("/v1/submissions/not-a-uuid"), "submission_id")
    _assert_validation(pc.delete("/v1/me/sessions/not-a-uuid"), "session_id")
    # workspace routes: a malformed workspace_id previously surfaced as a DB
    # CAST DataError instead of the stable envelope.
    _assert_validation(pc.get("/v1/workspaces/not-a-uuid/document"), "workspace_id")
    _assert_validation(pc.get("/v1/workspaces/not-a-uuid/revisions/current"), "workspace_id")


def test_malformed_staff_uuid_uses_validation_envelope(client):
    organizer = _staff(client)

    response = organizer.get("/v1/admin/events/not-a-uuid/config/revisions")

    _assert_validation(response, "event_id")


def test_nonexistent_participant_uuids_return_not_found(client):
    pc = participant_client(client, "p1.team1@example.com")
    missing = str(uuid.uuid4())

    leaderboard = pc.get(f"/v1/leaderboard/{missing}")
    assert leaderboard.status_code == 404
    assert leaderboard.json()["error"]["code"] == "NOT_FOUND"

    submission = pc.get(f"/v1/submissions/{missing}")
    assert submission.status_code == 404
    assert submission.json()["error"]["code"] == "NOT_FOUND"

    session = pc.delete(f"/v1/me/sessions/{missing}")
    assert session.status_code == 404
    assert session.json()["error"]["code"] == "NOT_FOUND"


def test_nonexistent_staff_uuid_returns_not_found(client):
    organizer = _staff(client)

    response = organizer.post(
        f"/v1/admin/events/{uuid.uuid4()}/config",
        json={"config": VALID_CONFIG, "reason": "Unknown event must not be changed", "freeze": True},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_existing_uuid_still_reaches_handler(client):
    pc = participant_client(client, "p1.team1@example.com")

    response = pc.get(f"/v1/leaderboard/{pc._stage_id}")

    assert response.status_code == 200, response.text


def test_data_error_fallback_uses_validation_envelope():
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    request.state.request_id = "uuid-fallback"
    error = DataError("SELECT CAST(:value AS uuid)", {"value": "junk"}, Exception("invalid input"))

    response = asyncio.run(data_error_handler(request, error))

    assert response.status_code == 422
    body = response.body.decode()
    assert '"code":"VALIDATION_ERROR"' in body
    assert '"request_id":"uuid-fallback"' in body


def test_non_uuid_run_id_keeps_runner_disabled_response(client):
    go_live(client)
    pc = flow_client(client, TEAM1[0])
    lock_repo(pc).raise_for_status()

    response = pc.get("/v1/runs/whatever")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "RUNNER_UNAVAILABLE"
