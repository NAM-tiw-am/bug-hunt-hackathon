"""Submission idempotency and durability tests (AT-03/AT-04, architecture 8.1)."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app.db import app_session
from conftest import STAFF_PW, participant_client, worker_drain
from fastapi.testclient import TestClient
from sqlalchemy import text


def _report(challenge_id: str, **over):
    body = {
        "kind": "bug_report",
        "challenge_id": challenge_id,
        "file_path": "http/routes/notes.js",
        "line_start": 44,
        "line_end": 46,
        "category": "data_handling",
        "title": "Delete uses author id as note id",
        "description": "The delete route passes note.author_id into a query that matches by note id, so the wrong note disappears.",
        "evidence": "DELETE /api/notes/2 removed note 1 for user id 1.",
    }
    body.update(over)
    return body


def _post_report(app, token: str, body: dict, key: str):
    c = TestClient(app)
    c.headers.update({"Authorization": token})
    return c.post("/v1/submissions", json=body, headers={"Idempotency-Key": key})


def _set_stage_config(stage_id: str, config: dict) -> None:
    with app_session() as s:
        s.execute(
            text("UPDATE app.stages SET config = CAST(:config AS jsonb) WHERE id = CAST(:stage AS uuid)"),
            {"config": json.dumps(config), "stage": stage_id},
        )


def _set_stage_status(stage_id: str, status: str) -> None:
    with app_session() as s:
        s.execute(
            text("UPDATE app.stages SET status = :status WHERE id = CAST(:stage AS uuid)"),
            {"status": status, "stage": stage_id},
        )


def test_same_key_five_times_returns_one_receipt(client):
    pc = participant_client(client, "p1.team1@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    key = str(uuid.uuid4())
    receipts = []
    for _ in range(5):
        r = pc.post("/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": key})
        assert r.status_code == 202, r.text
        receipts.append(r.json())
    assert len({r["submission_id"] for r in receipts}) == 1
    assert len({r["receipt_code"] for r in receipts}) == 1


def test_same_key_different_payload_conflicts(client):
    pc = participant_client(client, "p1.team1@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    key = str(uuid.uuid4())
    r1 = pc.post("/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": key})
    assert r1.status_code == 202
    r2 = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"], title="A different report entirely"),
        headers={"Idempotency-Key": key},
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_committed_key_replays_original_receipt_after_deadline(client):
    """A retry with the same key after the round ended returns the ORIGINAL
    receipt (never a ROUND_ENDED error) - architecture 8.1 step 2."""
    pc = participant_client(client, "p1.team1@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    key = str(uuid.uuid4())
    r1 = pc.post("/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": key})
    receipt = r1.json()
    worker_drain()

    stage_id = pc._stage_id
    # end the stage through the admin flow
    org = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
    from fastapi.testclient import TestClient

    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    oc.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    oc.post(
        f"/v1/admin/stages/{stage_id}/control", json={"action": "end", "reason": "deadline test"}
    ).raise_for_status()

    # a NEW submission must now be rejected
    r_new = pc.post(
        "/v1/submissions",
        json=_report(
            asg["challenge_id"], file_path="http/routes/notes.js", line_start=55, line_end=58, title="Late new report"
        ),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert r_new.status_code == 409
    assert r_new.json()["error"]["code"] == "ROUND_ENDED"

    # the committed key replay returns the original receipt
    r_replay = pc.post("/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": key})
    assert r_replay.status_code == 202
    assert r_replay.json()["submission_id"] == receipt["submission_id"]
    assert r_replay.json()["receipt_code"] == receipt["receipt_code"]


def test_per_file_cooldown_races_are_rejected(client):
    pc = participant_client(client, "p2.team2@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    r1 = pc.post("/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r1.status_code == 202
    r2 = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"], line_start=30, line_end=34, title="Second immediate report"),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert r2.status_code == 429
    assert r2.json()["error"]["code"] == "SUBMISSION_COOLDOWN"


def test_concurrent_same_key_same_payload_returns_one_receipt(client):
    pc = participant_client(client, "p1.team1@example.com")
    token = pc.headers["Authorization"]
    user_id = pc.get("/v1/me").json()["id"]
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    body = _report(asg["challenge_id"])
    key = str(uuid.uuid4())
    start = Barrier(2)
    results = []

    def worker():
        start.wait(timeout=10)
        results.append(_post_report(client.app, token, body, key))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker) for _ in range(2)]
        for future in futures:
            future.result(timeout=60)

    assert [response.status_code for response in results] == [202, 202]
    assert len({response.json()["submission_id"] for response in results}) == 1
    assert len({response.json()["receipt_code"] for response in results}) == 1
    submission_id = results[0].json()["submission_id"]
    with app_session() as s:
        submissions = s.execute(
            text(
                "SELECT count(*) FROM app.submissions "
                "WHERE author_id = CAST(:u AS uuid) AND idempotency_key = :k"
            ),
            {"u": user_id, "k": key},
        ).scalar_one()
        jobs = s.execute(
            text(
                "SELECT count(*) FROM app.jobs WHERE kind = 'evaluate_submission' "
                "AND payload ->> 'submission_id' = :sid"
            ),
            {"sid": submission_id},
        ).scalar_one()
    assert int(submissions) == 1
    assert int(jobs) == 1


def test_concurrent_same_key_different_payload_conflicts_cleanly(client):
    pc = participant_client(client, "p1.team1@example.com")
    token = pc.headers["Authorization"]
    user_id = pc.get("/v1/me").json()["id"]
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    key = str(uuid.uuid4())
    bodies = [
        _report(asg["challenge_id"]),
        _report(asg["challenge_id"], title="A different report entirely"),
    ]
    start = Barrier(2)
    results = []

    def worker(body):
        start.wait(timeout=10)
        results.append(_post_report(client.app, token, body, key))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, body) for body in bodies]
        for future in futures:
            future.result(timeout=60)

    assert sorted(response.status_code for response in results) == [202, 409]
    conflict = next(response for response in results if response.status_code == 409)
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    with app_session() as s:
        submissions = s.execute(
            text(
                "SELECT count(*) FROM app.submissions "
                "WHERE author_id = CAST(:u AS uuid) AND idempotency_key = :k"
            ),
            {"u": user_id, "k": key},
        ).scalar_one()
    assert int(submissions) == 1


def test_failed_submission_does_not_reserve_idempotency_key(client):
    pc = participant_client(client, "p2.team2@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    key = str(uuid.uuid4())

    invalid = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"], description="too short"),
        headers={"Idempotency-Key": key},
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "SUBMISSION_INVALID"

    accepted = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"]),
        headers={"Idempotency-Key": key},
    )
    assert accepted.status_code == 202, accepted.text

    replay = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"]),
        headers={"Idempotency-Key": key},
    )
    assert replay.status_code == 202
    assert replay.json()["submission_id"] == accepted.json()["submission_id"]


def test_state_validation_precedes_cap_and_schema(client):
    pc = participant_client(client, "p1.team1@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    first = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"]),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert first.status_code == 202, first.text
    _set_stage_config(pc._stage_id, {"max_reports_per_file": 1})
    _set_stage_status(pc._stage_id, "paused")

    invalid = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"], description="too short"),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert invalid.status_code == 409
    assert invalid.json()["error"]["code"] == "ROUND_PAUSED"


def test_cap_validation_precedes_schema(client):
    pc = participant_client(client, "p1.team1@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    _set_stage_config(pc._stage_id, {"max_reports_per_file": 1})
    first = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"]),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert first.status_code == 202, first.text

    invalid = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"], description="too short"),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert invalid.status_code == 429
    assert invalid.json()["error"]["code"] == "SUBMISSION_CAP_REACHED"


def test_cooldown_validation_precedes_schema(client):
    pc = participant_client(client, "p2.team2@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    first = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"]),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert first.status_code == 202, first.text

    invalid = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"], description="too short"),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert invalid.status_code == 429
    assert invalid.json()["error"]["code"] == "SUBMISSION_COOLDOWN"
