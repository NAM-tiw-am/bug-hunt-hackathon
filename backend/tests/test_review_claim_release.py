"""Reviewer claim release (register item 'Reviewer claim release', DEVANSH spec 6.7).

POST /v1/review/items/{id}/release returns the reviewer's OWN claimed item
to the open queue: only the current claimer may release (no supervisor
override), claim ownership clears atomically, the submission status mirrors
claim_item ('in_review' -> 'needs_review'), and the release is audited.
Foreign reviewers, admins who are not the claimer, decided items and
published stages are all rejected without state changes; repeated release is
a deterministic validation error; release then re-claim works.
"""

from __future__ import annotations

import uuid

from conftest import STAFF_PW, login, participant_client, worker_drain
from fastapi.testclient import TestClient
from sqlalchemy import text


def _reviewer_client(client: TestClient, email: str) -> TestClient:
    token = login(client, email)["access_token"]
    rc = TestClient(client.app)
    rc.headers.update({"Authorization": f"Bearer {token}"})
    return rc


def _submit_report(client: TestClient, email: str) -> str:
    """A real participant bug report whose evaluation opens a review item."""
    pc = participant_client(client, email)
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    report = {
        "kind": "bug_report",
        "challenge_id": asg["challenge_id"],
        "file_path": "http/routes/notes.js",
        "line_start": 44,
        "line_end": 46,
        "category": "data_handling",
        "title": "Delete uses author id as note id",
        "description": "The delete route passes note.author_id into a query that matches by note id, so the wrong note is deleted.",
        "evidence": "DELETE /api/notes/2 removed note 1 for user id 1.",
    }
    r = pc.post("/v1/submissions", json=report, headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    submission_id = r.json()["submission_id"]
    worker_drain()
    return submission_id


def _claim_item(rc: TestClient, submission_id: str) -> str:
    """Claim the open review item for `submission_id` from the queue."""
    queue = rc.get("/v1/review/queue").json()["items"]
    item = next(q for q in queue if q["submission_id"] == submission_id)
    r = rc.post(f"/v1/review/items/{item['review_item_id']}/claim")
    assert r.status_code == 200, r.text
    return item["review_item_id"]


def _item_row(item_id: str) -> dict:
    from app.db import app_session

    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT ri.status, ri.claimed_by, sub.status AS submission_status, u.email AS claimed_by_email "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    "LEFT JOIN app.users u ON u.id = ri.claimed_by WHERE ri.id = CAST(:i AS uuid)"
                ),
                {"i": item_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _audit_count(action: str, item_id: str) -> int:
    from app.db import app_session

    with app_session() as s:
        return int(
            s.execute(
                text("SELECT count(*) FROM audit.entries WHERE action = :a AND details->>'review_item_id' = :i"),
                {"a": action, "i": item_id},
            ).scalar_one()
        )


def test_successful_release_reopens_item_and_reverts_submission(client):
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc = _reviewer_client(client, "reviewer1@example.com")
    item_id = _claim_item(rc, submission_id)
    assert _item_row(item_id)["status"] == "claimed"
    assert _item_row(item_id)["submission_status"] == "in_review"

    r = rc.post(f"/v1/review/items/{item_id}/release")

    assert r.status_code == 200, r.text
    row = _item_row(item_id)
    assert row["status"] == "open"
    assert row["claimed_by"] is None
    assert row["submission_status"] == "needs_review"
    assert _audit_count("review.claim_released", item_id) == 1


def test_foreign_reviewer_cannot_release_someone_elses_claim(client):
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc1 = _reviewer_client(client, "reviewer1@example.com")
    rc2 = _reviewer_client(client, "reviewer2@example.com")
    item_id = _claim_item(rc1, submission_id)

    r = rc2.post(f"/v1/review/items/{item_id}/release")

    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    row = _item_row(item_id)
    # no state change, and the error never leaks who holds the claim
    assert row["status"] == "claimed"
    assert row["claimed_by_email"] == "reviewer1@example.com"
    assert row["submission_status"] == "in_review"
    assert _audit_count("review.claim_released", item_id) == 0


def test_admin_who_is_not_the_claimer_cannot_release(client):
    """require_staff() lets admins reach the route, but only the current
    claimer may release: no supervisor override exists (spec 6.7)."""
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc1 = _reviewer_client(client, "reviewer1@example.com")
    admin = _reviewer_client(client, "admin@example.com")
    item_id = _claim_item(rc1, submission_id)

    r = admin.post(f"/v1/review/items/{item_id}/release")

    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert _item_row(item_id)["status"] == "claimed"
    assert _audit_count("review.claim_released", item_id) == 0


def test_decided_item_cannot_be_released(client):
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc = _reviewer_client(client, "reviewer1@example.com")
    item_id = _claim_item(rc, submission_id)
    decision = rc.post(
        f"/v1/review/items/{item_id}/decision",
        json={"decision": "accept_full", "rubric": {"functionality": 1.0, "root_cause": 1.0, "code_quality": 0.8}},
    )
    assert decision.status_code == 200, decision.text

    r = rc.post(f"/v1/review/items/{item_id}/release")

    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _item_row(item_id)["status"] == "decided"


def test_published_stage_blocks_release(client):
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc = _reviewer_client(client, "reviewer1@example.com")
    item_id = _claim_item(rc, submission_id)
    from app.db import app_session

    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.stages SET results_published_at = now() WHERE id = "
                "(SELECT stage_id FROM app.submissions WHERE id = CAST(:sid AS uuid))"
            ),
            {"sid": submission_id},
        )

    r = rc.post(f"/v1/review/items/{item_id}/release")

    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _item_row(item_id)["status"] == "claimed"
    assert _item_row(item_id)["submission_status"] == "in_review"


def test_repeated_release_is_deterministic(client):
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc = _reviewer_client(client, "reviewer1@example.com")
    item_id = _claim_item(rc, submission_id)
    first = rc.post(f"/v1/review/items/{item_id}/release")
    assert first.status_code == 200, first.text

    second = rc.post(f"/v1/review/items/{item_id}/release")
    third = rc.post(f"/v1/review/items/{item_id}/release")

    assert second.status_code == third.status_code == 422, (second.text, third.text)
    assert second.json()["error"]["code"] == "VALIDATION_ERROR"
    assert second.json()["error"]["details"] == {"release": "Item is not claimed."}
    assert _item_row(item_id)["status"] == "open"
    assert _item_row(item_id)["claimed_by"] is None
    assert _audit_count("review.claim_released", item_id) == 1


def test_release_then_reclaim_works(client):
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc = _reviewer_client(client, "reviewer1@example.com")
    item_id = _claim_item(rc, submission_id)
    assert rc.post(f"/v1/review/items/{item_id}/release").status_code == 200

    r = rc.post(f"/v1/review/items/{item_id}/claim")

    assert r.status_code == 200, r.text
    row = _item_row(item_id)
    assert row["status"] == "claimed"
    assert row["claimed_by_email"] == "reviewer1@example.com"
    assert row["submission_status"] == "in_review"


def test_release_requires_staff_auth(client):
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc = _reviewer_client(client, "reviewer1@example.com")
    item_id = _claim_item(rc, submission_id)
    pc = participant_client(client, "p1.team2@example.com")

    r = pc.post(f"/v1/review/items/{item_id}/release")

    assert r.status_code in (401, 403), r.text
    assert _item_row(item_id)["status"] == "claimed"


def test_release_unknown_item_is_not_found(client):
    rc = _reviewer_client(client, "reviewer1@example.com")
    r = rc.post(f"/v1/review/items/{uuid.uuid4()}/release")
    assert r.status_code == 404, r.text
    assert r.json()["error"]["code"] == "NOT_FOUND"


def test_release_audit_row_carries_scope(client):
    """The audit row is scoped like the sibling review actions: actor, item,
    submission entity and the 'review' event scope."""
    from app.db import app_session

    submission_id = _submit_report(client, "p1.team1@example.com")
    rc = _reviewer_client(client, "reviewer1@example.com")
    item_id = _claim_item(rc, submission_id)
    assert rc.post(f"/v1/review/items/{item_id}/release").status_code == 200

    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT actor_role, entity_type, entity_id, event_scope FROM audit.entries "
                    "WHERE action = 'review.claim_released' AND details->>'review_item_id' = :i "
                    "ORDER BY seq DESC LIMIT 1"
                ),
                {"i": item_id},
            )
            .mappings()
            .one()
        )
    assert row["actor_role"] == "reviewer"
    assert row["entity_type"] == "submission"
    assert row["entity_id"] == submission_id
    assert row["event_scope"] == "review"
    assert STAFF_PW  # imported contract: dev-only credentials stay in conftest


def _add_sibling_claim(submission_id: str, reviewer_email: str) -> str:
    """A second live claim on the same submission (two-item review surface).

    Two open items are reachable through needs_second_review; both claimed at
    once is the state this test needs, so the sibling item is inserted with
    exactly the columns claim_item would have written."""
    from app.db import app_session

    item_id = str(uuid.uuid4())
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.review_items (id, submission_id, status, claimed_by, claimed_at, priority, reason) "
                "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), 'claimed', "
                "(SELECT id FROM app.users WHERE email = :email), now(), 5, 'PLAUSIBLE_UNMATCHED')"
            ),
            {"id": item_id, "sid": submission_id, "email": reviewer_email},
        )
    return item_id


def test_release_with_sibling_claim_keeps_submission_in_review(client):
    """With two review items, releasing one claimed item must not stomp the
    in_review state another reviewer's live claim relies on; only releasing
    the LAST claimed item reverts the submission to needs_review."""
    submission_id = _submit_report(client, "p1.team1@example.com")
    rc1 = _reviewer_client(client, "reviewer1@example.com")
    rc2 = _reviewer_client(client, "reviewer2@example.com")
    first = _claim_item(rc1, submission_id)
    second = _add_sibling_claim(submission_id, "reviewer2@example.com")

    released = rc2.post(f"/v1/review/items/{second}/release")
    assert released.status_code == 200, released.text
    row = _item_row(second)
    assert row["status"] == "open"
    assert row["claimed_by"] is None
    # reviewer1 still holds a live claim on the same submission
    assert row["submission_status"] == "in_review"
    assert _item_row(first)["status"] == "claimed"
    assert _item_row(first)["submission_status"] == "in_review"
    assert _audit_count("review.claim_released", second) == 1

    # releasing the last claimed item reverts the submission
    released = rc1.post(f"/v1/review/items/{first}/release")
    assert released.status_code == 200, released.text
    assert _item_row(first)["status"] == "open"
    assert _item_row(first)["submission_status"] == "needs_review"
