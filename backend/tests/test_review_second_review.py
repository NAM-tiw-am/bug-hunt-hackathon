"""Regression tests for independent second-review workflow."""

from __future__ import annotations

import uuid

from conftest import STAFF_PW, login, participant_client, worker_drain
from sqlalchemy import text


def test_needs_second_review_creates_independent_review_task(client):
    """A second-review request creates real work and forbids the first reviewer from self-review."""
    from app.db import app_session
    from fastapi.testclient import TestClient

    participant = participant_client(client, "p1.team1@example.com")
    stage_id = participant._stage_id
    submission_id = str(uuid.uuid4())
    first_item_id = str(uuid.uuid4())

    with app_session() as s:
        context = (
            s.execute(
                text(
                    "SELECT u.id AS author_id, tm.team_id, t.event_id, e.tenant_id, cv.id AS challenge_version_id "
                    "FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.challenge_versions cv ON cv.event_id = e.id "
                    # Pin the option-A (papyrus) challenge: it still has GT bugs;
                    # the clean option-B marina challenge would leave the GT
                    # lookup below empty. The seeded event carries both.
                    "WHERE u.email = 'p1.team1@example.com' AND cv.slug = 'papyrus' LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
        # Give the submission a claimed award unit so the second reviewer's
        # decision has a real scoring effect to apply.
        from app.db import gt_session

        with gt_session() as g:
            # challenge_version_id comes from the papyrus-pinned JOIN above.
            bug = (
                g.execute(
                    text(
                        "SELECT code, points FROM gt.gt_bugs "
                        "WHERE challenge_version_id = CAST(:c AS uuid) ORDER BY code LIMIT 1"
                    ),
                    {"c": str(context["challenge_version_id"])},
                )
                .mappings()
                .one()
            )
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, "
                "kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), "
                "CAST(:stage AS uuid), CAST(:challenge AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), "
                "'bug_report', :key, '{}'::jsonb, :hash, 'needs_review', :receipt, 'Second review fixture', now())"
            ),
            {
                "id": submission_id,
                "tenant": str(context["tenant_id"]),
                "event": str(context["event_id"]),
                "stage": stage_id,
                "challenge": str(context["challenge_version_id"]),
                "team": str(context["team_id"]),
                "author": str(context["author_id"]),
                "key": f"second-review-{uuid.uuid4().hex[:12]}",
                "hash": "a" * 64,
                "receipt": uuid.uuid4().hex[:16].upper(),
            },
        )
        s.execute(
            text(
                "INSERT INTO app.award_claims (id, event_id, stage_id, team_id, award_unit_id, submission_id) "
                "VALUES (CAST(:id AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:team AS uuid), :code, CAST(:submission AS uuid))"
            ),
            {
                "id": str(uuid.uuid4()),
                "event": str(context["event_id"]),
                "stage": stage_id,
                "team": str(context["team_id"]),
                "code": bug["code"],
                "submission": submission_id,
            },
        )
        s.execute(
            text(
                "INSERT INTO app.review_items (id, submission_id, status, priority, reason) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), 'open', 5, 'manual_review')"
            ),
            {"id": first_item_id, "submission": submission_id},
        )

    first_token = login(client, "reviewer1@example.com", STAFF_PW)["access_token"]
    first_reviewer = TestClient(client.app)
    first_reviewer.headers.update({"Authorization": f"Bearer {first_token}"})

    claimed = first_reviewer.post(f"/v1/review/items/{first_item_id}/claim")
    assert claimed.status_code == 200, claimed.text
    decision = first_reviewer.post(
        f"/v1/review/items/{first_item_id}/decision",
        json={"decision": "needs_second_review", "rubric": {}, "notes": "Independent confirmation required."},
    )
    assert decision.status_code == 200, decision.text

    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT id, status, reason FROM app.review_items "
                    "WHERE submission_id = CAST(:submission AS uuid) ORDER BY created_at, id"
                ),
                {"submission": submission_id},
            )
            .mappings()
            .all()
        )
        submission_status = s.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:id AS uuid)"),
            {"id": submission_id},
        ).scalar_one()

    assert len(rows) == 2
    # REM-012: the first item is reopened for the second reviewer (status='open',
    # claim cleared); only the new second-review item below carries 'decided'
    # once an independent reviewer closes it.
    assert rows[0]["status"] == "open"
    assert rows[1]["status"] == "open"
    assert rows[1]["reason"] == "needs_second_review"
    assert submission_status == "in_review"
    second_item_id = str(rows[1]["id"])

    self_claim = first_reviewer.post(f"/v1/review/items/{second_item_id}/claim")
    assert self_claim.status_code == 403
    assert self_claim.json()["error"]["code"] == "AUTH_FORBIDDEN"

    self_decision = first_reviewer.post(
        f"/v1/review/items/{second_item_id}/decision",
        json={"decision": "accept_full", "rubric": {}},
    )
    assert self_decision.status_code == 403
    assert self_decision.json()["error"]["code"] == "AUTH_FORBIDDEN"

    second_token = login(client, "reviewer2@example.com", STAFF_PW)["access_token"]
    second_reviewer = TestClient(client.app)
    second_reviewer.headers.update({"Authorization": f"Bearer {second_token}"})
    second_claim = second_reviewer.post(f"/v1/review/items/{second_item_id}/claim")
    assert second_claim.status_code == 200, second_claim.text

    # Chain termination: the second item must end in a terminal decision.
    chained = second_reviewer.post(
        f"/v1/review/items/{second_item_id}/decision",
        json={"decision": "needs_second_review", "rubric": {}, "notes": "Try to chain a third review."},
    )
    assert chained.status_code == 422, chained.text
    assert chained.json()["error"]["details"]["decision"] == "A second review cannot request another second review."

    second_decision = second_reviewer.post(
        f"/v1/review/items/{second_item_id}/decision",
        json={
            "decision": "accept_full",
            "rubric": {"functionality": 1.0, "root_cause": 1.0, "code_quality": 1.0, "testing": 1.0, "evidence": 1.0},
            "notes": "Independent second review complete.",
        },
    )
    assert second_decision.status_code == 200, second_decision.text

    # REM-012: the first item was reopened by the needs_second_review decision;
    # the apply_review_outcome worker (enqueued by the second reviewer's
    # accept_full) closes all open items for this submission. Drain so the
    # first item is terminalized before the final-state assertions.
    worker_drain()

    with app_session() as s:
        final_status = s.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:id AS uuid)"),
            {"id": submission_id},
        ).scalar_one()
        open_items = s.execute(
            text(
                "SELECT count(*) FROM app.review_items WHERE submission_id = CAST(:id AS uuid) AND status <> 'decided'"
            ),
            {"id": submission_id},
        ).scalar_one()

    assert final_status == "decided"
    assert open_items == 0

    # Scoring effect: only the second reviewer's decision applies, producing
    # exactly one code_review award entry derived from their rubric (all 1.0
    # gives review_quality 1.0, so points = bug_points * code_review weight).
    worker_drain()
    with app_session() as s:
        entries = (
            s.execute(
                text(
                    "SELECT component, kind, points, reason_code FROM app.score_ledger_entries "
                    "WHERE submission_id = CAST(:id AS uuid)"
                ),
                {"id": submission_id},
            )
            .mappings()
            .all()
        )
        event_config = (
            s.execute(
                text("SELECT config FROM app.events WHERE id = CAST(:e AS uuid)"), {"e": str(context["event_id"])}
            ).scalar_one()
            or {}
        )
        weights = event_config.get("scoring", {}).get(
            "weights", {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2}
        )
    assert len(entries) == 1
    assert entries[0]["component"] == "code_review"
    assert entries[0]["kind"] == "award"
    assert entries[0]["reason_code"] == "ACCEPT_FULL"
    expected = round(float(bug["points"]) * float(weights["code_review"]), 2)
    assert abs(float(entries[0]["points"]) - expected) < 0.005, (entries[0]["points"], expected)


def test_first_reviewer_cannot_reclaim_the_reopened_original_item(client):
    """Final-review fix: after a needs_second_review decision reopens the
    ORIGINAL item and opens the second task, the first reviewer must not be
    able to re-claim the reopened original item and terminalize the submission
    alone - the two-person control must hold across the whole submission."""
    from app.db import app_session
    from fastapi.testclient import TestClient

    participant = participant_client(client, "p1.team1@example.com")
    stage_id = participant._stage_id
    submission_id = str(uuid.uuid4())
    first_item_id = str(uuid.uuid4())

    with app_session() as s:
        context = (
            s.execute(
                text(
                    "SELECT u.id AS author_id, tm.team_id, t.event_id, e.tenant_id, cv.id AS challenge_version_id "
                    "FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.challenge_versions cv ON cv.event_id = e.id "
                    "WHERE u.email = 'p1.team1@example.com' AND cv.slug = 'papyrus' LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, "
                "kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), "
                "CAST(:stage AS uuid), CAST(:challenge AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), "
                "'bug_report', :key, '{}'::jsonb, :hash, 'needs_review', :receipt, 'Reclaim guard fixture', now())"
            ),
            {
                "id": submission_id,
                "tenant": str(context["tenant_id"]),
                "event": str(context["event_id"]),
                "stage": stage_id,
                "challenge": str(context["challenge_version_id"]),
                "team": str(context["team_id"]),
                "author": str(context["author_id"]),
                "key": f"reclaim-guard-{uuid.uuid4().hex[:12]}",
                "hash": "b" * 64,
                "receipt": uuid.uuid4().hex[:16].upper(),
            },
        )
        s.execute(
            text(
                "INSERT INTO app.review_items (id, submission_id, status, priority, reason) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), 'open', 5, 'manual_review')"
            ),
            {"id": first_item_id, "submission": submission_id},
        )

    first_token = login(client, "reviewer1@example.com", STAFF_PW)["access_token"]
    first_reviewer = TestClient(client.app)
    first_reviewer.headers.update({"Authorization": f"Bearer {first_token}"})

    # The first reviewer claims and requests a second review.
    claimed = first_reviewer.post(f"/v1/review/items/{first_item_id}/claim")
    assert claimed.status_code == 200, claimed.text
    decision = first_reviewer.post(
        f"/v1/review/items/{first_item_id}/decision",
        json={"decision": "needs_second_review", "rubric": {}, "notes": "Second opinion required."},
    )
    assert decision.status_code == 200, decision.text

    # The hole this test pins: the first reviewer re-claiming the REOPENED
    # ORIGINAL item (its reason is NOT 'needs_second_review') must be refused.
    reclaim = first_reviewer.post(f"/v1/review/items/{first_item_id}/claim")
    assert reclaim.status_code == 403, reclaim.text
    assert reclaim.json()["error"]["code"] == "AUTH_FORBIDDEN"

    # A different reviewer with no prior review on the submission may claim the
    # reopened original item (REM-012 work surface) and terminalize.
    second_token = login(client, "reviewer2@example.com", STAFF_PW)["access_token"]
    second_reviewer = TestClient(client.app)
    second_reviewer.headers.update({"Authorization": f"Bearer {second_token}"})
    second_claim = second_reviewer.post(f"/v1/review/items/{first_item_id}/claim")
    assert second_claim.status_code == 200, second_claim.text
    final = second_reviewer.post(
        f"/v1/review/items/{first_item_id}/decision",
        json={
            "decision": "reject_invalid",
            "rubric": {"functionality": 0.2, "root_cause": 0.2, "code_quality": 0.2, "testing": 0.2, "evidence": 0.2},
            "notes": "Independent terminal decision.",
        },
    )
    assert final.status_code == 200, final.text

    with app_session() as s:
        status = s.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:id AS uuid)"),
            {"id": submission_id},
        ).scalar_one()
        open_items = s.execute(
            text(
                "SELECT count(*) FROM app.review_items WHERE submission_id = CAST(:id AS uuid) AND status <> 'decided'"
            ),
            {"id": submission_id},
        ).scalar_one()
    assert open_items == 0
    assert status == "rejected_auto", status  # reject_invalid maps per review_decisions
