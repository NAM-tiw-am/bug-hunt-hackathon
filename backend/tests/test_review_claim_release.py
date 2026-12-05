"""Reviewer claim release (spec 6.7): the claimer returns an item to the open pool.

Covers the release matrix: success with the audit row and the submission revert,
foreign-claim 403 (live and stale), idempotent no-op without an audit row,
repeat-release safety, decided/publication barriers, REM-005 reason validation,
and staff-only access.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.db import app_session
from app.routers.review import CLAIM_TIMEOUT_MIN
from conftest import login
from fastapi.testclient import TestClient
from sqlalchemy import text


def _authenticated_client(client: TestClient, email: str) -> TestClient:
    token = login(client, email)["access_token"]
    authenticated = TestClient(client.app)
    authenticated.headers.update({"Authorization": f"Bearer {token}"})
    return authenticated


def _review_context() -> dict:
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT e.id AS event_id, e.tenant_id, st.id AS stage_id, cv.id AS challenge_id, "
                    "t.id AS team_id, u.id AS author_id, reviewer.id AS reviewer_id "
                    "FROM app.events e JOIN app.stages st ON st.event_id = e.id AND st.kind = 'main' "
                    "JOIN app.assignments a ON a.stage_id = st.id "
                    "JOIN app.challenge_versions cv ON cv.id = a.challenge_version_id "
                    "JOIN app.teams t ON t.event_id = e.id JOIN app.team_members tm ON tm.team_id = t.id "
                    "JOIN app.users u ON u.id = tm.user_id "
                    "JOIN app.users reviewer ON reviewer.email = 'reviewer1@example.com' "
                    "WHERE u.email = 'p1.team1@example.com' LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
    return {key: str(value) for key, value in row.items()}


def _insert_review_item(
    context: dict,
    *,
    priority: int = 5,
    status: str = "open",
    claimed_by: str | None = None,
    claimed_at: datetime | None = None,
) -> dict:
    submission_id = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    received_at = datetime(2026, 1, 1, tzinfo=UTC)
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                "idempotency_key, payload, payload_hash, status, receipt_code, title, file_path, line_start, "
                "line_end, category, flag_code, received_at) VALUES "
                "(CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:challenge AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), 'bug_report', :key, "
                "CAST(:payload AS jsonb), :hash, :status, :receipt, :title, 'config/env.js', 10, 12, 'logic', "
                "NULL, :received)"
            ),
            {
                "id": submission_id,
                "tenant": str(context["tenant_id"]),
                "event": str(context["event_id"]),
                "stage": str(context["stage_id"]),
                "challenge": str(context["challenge_id"]),
                "team": str(context["team_id"]),
                "author": str(context["author_id"]),
                "key": f"release-{submission_id}",
                "payload": json.dumps(
                    {
                        "description": "Release fixture participant text.",
                        "challenge_id": str(context["challenge_id"]),
                    }
                ),
                "hash": uuid.uuid4().hex,
                "status": "in_review" if status == "claimed" else "needs_review",
                "receipt": f"V-{submission_id[:12]}",
                "title": f"Release fixture {submission_id[:8]}",
                "received": received_at,
            },
        )
        s.execute(
            text(
                "INSERT INTO app.review_items "
                "(id, submission_id, status, claimed_by, claimed_at, priority, reason, created_at) VALUES "
                "(CAST(:id AS uuid), CAST(:submission AS uuid), :status, CAST(:claimed_by AS uuid), :claimed_at, "
                ":priority, 'PLAUSIBLE_UNMATCHED', :created)"
            ),
            {
                "id": item_id,
                "submission": submission_id,
                "status": status,
                "claimed_by": claimed_by,
                "claimed_at": claimed_at,
                "priority": priority,
                "created": received_at,
            },
        )
    return {"item_id": item_id, "submission_id": submission_id}


def _publish_stage(stage_id: str) -> None:
    """Simulate the publication racing past a claim: set the marker via SQL."""
    with app_session() as s:
        s.execute(
            text("UPDATE app.stages SET results_published_at = now() WHERE id = CAST(:s AS uuid)"),
            {"s": stage_id},
        )


def _stale_claim_ts() -> datetime:
    """Fresher than a hardcoded date can ever be: now minus the claim timeout
    minus a minute, so the staleness premise holds on any test clock (the old
    datetime(2026, 1, 1) fixtures only passed by accident of the calendar)."""
    return datetime.now(UTC) - timedelta(minutes=CLAIM_TIMEOUT_MIN + 1)


def _release_audit_count(item_id: str) -> int:
    with app_session() as s:
        return int(
            s.execute(
                text("SELECT count(*) FROM audit.entries WHERE action = 'review.claim_released' AND entity_id = :i"),
                {"i": item_id},
            ).scalar_one()
        )


def _item_state(item_id: str) -> dict:
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT ri.status, ri.claimed_by, ri.claimed_at, sub.status AS submission_status "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    "WHERE ri.id = CAST(:i AS uuid)"
                ),
                {"i": item_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _claim(client: TestClient, item_id: str):
    return client.post(f"/v1/review/items/{item_id}/claim")


def test_release_by_current_claimer_returns_item_to_open(client):
    context = _review_context()
    fixture = _insert_review_item(context)
    reviewer = _authenticated_client(client, "reviewer1@example.com")
    claim = _claim(reviewer, fixture["item_id"])
    assert claim.status_code == 200, claim.text
    # The detail view exposes claim ownership for the release control (spec 6.7).
    detail = reviewer.get(f"/v1/review/items/{fixture['item_id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["claimed_by_me"] is True

    request_id = f"release-{uuid.uuid4().hex[:8]}"
    reason = "Conflict of interest: I reviewed an earlier report on this file."
    response = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": reason},
        headers={"X-Request-Id": request_id},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "released": True}

    with app_session() as s:
        item = (
            s.execute(
                text("SELECT status, claimed_by, claimed_at FROM app.review_items WHERE id = CAST(:i AS uuid)"),
                {"i": fixture["item_id"]},
            )
            .mappings()
            .one()
        )
        submission_status = s.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:i AS uuid)"),
            {"i": fixture["submission_id"]},
        ).scalar_one()
        audit = (
            s.execute(
                text(
                    "SELECT actor_id, actor_role, action, entity_type, entity_id, request_id, details, event_scope "
                    "FROM audit.entries WHERE request_id = :request_id AND action = 'review.claim_released'"
                ),
                {"request_id": request_id},
            )
            .mappings()
            .one()
        )
    assert item["status"] == "open"
    assert item["claimed_by"] is None
    assert item["claimed_at"] is None
    assert submission_status == "needs_review"
    assert str(audit["actor_id"]) == str(context["reviewer_id"])
    assert audit["actor_role"] == "reviewer"
    assert audit["action"] == "review.claim_released"
    assert audit["entity_type"] == "review_item"
    assert str(audit["entity_id"]) == fixture["item_id"]
    assert audit["event_scope"] == "review"
    assert audit["details"] == {"submission_id": fixture["submission_id"], "reason": reason}

    queue = reviewer.get("/v1/review/queue")
    assert queue.status_code == 200, queue.text
    queued = [i for i in queue.json()["items"] if i["review_item_id"] == fixture["item_id"]]
    assert len(queued) == 1
    assert queued[0]["status"] == "open"
    assert queued[0]["claimed_by_me"] is False
    detail_after = reviewer.get(f"/v1/review/items/{fixture['item_id']}")
    assert detail_after.json()["claimed_by_me"] is False


def test_release_by_foreign_reviewer_is_forbidden(client):
    context = _review_context()
    claimed_at = datetime.now(UTC)
    fixture = _insert_review_item(
        context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=claimed_at
    )
    reviewer_two = _authenticated_client(client, "reviewer2@example.com")

    response = reviewer_two.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Reviewer two attempts to release a foreign claim."},
        headers={"X-Request-Id": "release-foreign-claim"},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert response.json()["error"]["message"] == "Only the current claimer can release this claim."

    state = _item_state(fixture["item_id"])
    assert state["status"] == "claimed"
    assert str(state["claimed_by"]) == str(context["reviewer_id"])
    assert state["claimed_at"] == claimed_at
    assert _release_audit_count(fixture["item_id"]) == 0
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM audit.entries WHERE request_id = 'release-foreign-claim'")
            ).scalar_one()
            == 0
        )


def test_release_without_active_claim_is_idempotent(client):
    context = _review_context()
    fixture = _insert_review_item(context)
    reviewer = _authenticated_client(client, "reviewer1@example.com")

    response = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Retry of a release that already converged."},
        headers={"X-Request-Id": "release-idempotent-noop"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "released": False}

    state = _item_state(fixture["item_id"])
    assert state["status"] == "open"
    assert state["claimed_by"] is None
    assert state["claimed_at"] is None
    assert state["submission_status"] == "needs_review"
    # REM-012: the no-op must not write an audit row.
    assert _release_audit_count(fixture["item_id"]) == 0
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM audit.entries WHERE request_id = 'release-idempotent-noop'")
            ).scalar_one()
            == 0
        )


def test_repeat_release_after_success_is_safe(client):
    context = _review_context()
    fixture = _insert_review_item(context)
    reviewer = _authenticated_client(client, "reviewer1@example.com")
    claim = _claim(reviewer, fixture["item_id"])
    assert claim.status_code == 200, claim.text

    first = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "First release reason."},
    )
    assert first.status_code == 200, first.text
    second = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Second release reason."},
    )
    assert second.status_code == 200, second.text
    assert second.json() == {"ok": True, "released": False}

    state = _item_state(fixture["item_id"])
    assert state["status"] == "open"
    assert state["claimed_by"] is None
    assert state["claimed_at"] is None
    assert state["submission_status"] == "needs_review"
    assert _release_audit_count(fixture["item_id"]) == 1


def test_release_of_decided_item_is_refused(client):
    context = _review_context()
    fixture = _insert_review_item(context, status="decided", claimed_by=str(context["reviewer_id"]))
    reviewer = _authenticated_client(client, "reviewer1@example.com")

    response = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Trying to reopen a decided item."},
        headers={"X-Request-Id": "release-decided"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert response.json()["error"]["details"] == {"release": "Item already decided."}

    state = _item_state(fixture["item_id"])
    assert state["status"] == "decided"
    assert _release_audit_count(fixture["item_id"]) == 0


def test_release_blocked_after_publication_race(client):
    context = _review_context()
    fixture = _insert_review_item(context)
    reviewer = _authenticated_client(client, "reviewer1@example.com")
    claim = _claim(reviewer, fixture["item_id"])
    assert claim.status_code == 200, claim.text
    _publish_stage(context["stage_id"])

    response = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Release attempt after publication raced past the claim."},
        headers={"X-Request-Id": "release-publication-race"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert response.json()["error"]["details"] == {"release": "Results have already been published for this stage."}

    state = _item_state(fixture["item_id"])
    assert state["status"] == "claimed"
    assert str(state["claimed_by"]) == str(context["reviewer_id"])
    assert _release_audit_count(fixture["item_id"]) == 0


@pytest.mark.parametrize(
    ("body", "code"),
    [
        # Below min_length: rejected by Field validation before the transaction.
        ({"reason": "ab"}, "VALIDATION_ERROR"),
        # Whitespace-only passes Field length, fails the REM-005 strip guard.
        ({"reason": "   "}, "REASON_REQUIRED"),
        # Above max_length.
        ({"reason": "x" * 501}, "VALIDATION_ERROR"),
        # Missing required field.
        ({}, "VALIDATION_ERROR"),
    ],
)
def test_release_requires_reason(client, body, code):
    context = _review_context()
    fixture = _insert_review_item(context)
    reviewer = _authenticated_client(client, "reviewer1@example.com")
    claim = _claim(reviewer, fixture["item_id"])
    assert claim.status_code == 200, claim.text

    response = reviewer.post(f"/v1/review/items/{fixture['item_id']}/release", json=body)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == code

    state = _item_state(fixture["item_id"])
    assert state["status"] == "claimed"
    assert str(state["claimed_by"]) == str(context["reviewer_id"])
    assert _release_audit_count(fixture["item_id"]) == 0


def test_release_reason_accepted_boundaries(client):
    """R4 gap: the 3 and 500 character boundaries are ACCEPTED, not just their
    2 and 501 neighbours pinned by test_release_requires_reason."""
    context = _review_context()
    for reason in ("abc", "x" * 500, "  padded but valid  "):
        fixture = _insert_review_item(context)
        reviewer = _authenticated_client(client, "reviewer1@example.com")
        assert _claim(reviewer, fixture["item_id"]).status_code == 200

        response = reviewer.post(f"/v1/review/items/{fixture['item_id']}/release", json={"reason": reason})

        assert response.status_code == 200, response.text
        assert response.json() == {"ok": True, "released": True}
        state = _item_state(fixture["item_id"])
        assert state["status"] == "open" and state["claimed_by"] is None
        assert _release_audit_count(fixture["item_id"]) == 1


def test_expired_own_claim_can_still_be_released(client):
    context = _review_context()
    stale = _stale_claim_ts()
    fixture = _insert_review_item(context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=stale)
    reviewer = _authenticated_client(client, "reviewer1@example.com")

    response = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Releasing my own stale claim."},
    )
    assert response.status_code == 200, response.text
    state = _item_state(fixture["item_id"])
    assert state["status"] == "open"
    assert state["claimed_by"] is None
    assert state["claimed_at"] is None
    assert state["submission_status"] == "needs_review"
    assert _release_audit_count(fixture["item_id"]) == 1


def test_expired_foreign_claim_cannot_be_released_by_another_reviewer(client):
    context = _review_context()
    stale = _stale_claim_ts()
    fixture = _insert_review_item(context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=stale)
    reviewer_two = _authenticated_client(client, "reviewer2@example.com")

    # The documented remedy for a stuck foreign claim is claim takeover, not release.
    response = reviewer_two.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Second reviewer tries release instead of takeover."},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"
    state = _item_state(fixture["item_id"])
    assert state["status"] == "claimed"
    assert str(state["claimed_by"]) == str(context["reviewer_id"])
    assert _release_audit_count(fixture["item_id"]) == 0


def test_release_route_requires_staff(client):
    context = _review_context()
    fixture = _insert_review_item(context)
    participant = _authenticated_client(client, "p1.team1@example.com")

    response = participant.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Participants cannot release review claims."},
    )
    # PR #71 review F2: participant tokens cannot authenticate on the staff
    # portal (per-portal key chains + audiences) — 401 at the auth layer,
    # strictly stronger than the old role-check 403.
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "AUTH_SESSION_REVOKED"

    anonymous = client.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Unauthenticated release attempt."},
    )
    assert anonymous.status_code == 401, anonymous.text
    assert _release_audit_count(fixture["item_id"]) == 0


def test_release_of_unknown_item_is_not_found(client):
    reviewer = _authenticated_client(client, "reviewer1@example.com")

    response = reviewer.post(f"/v1/review/items/{uuid.uuid4()}/release", json={"reason": "Unknown item release."})
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_release_after_takeover_is_forbidden_for_original_claimer(client):
    """Review cycle 2: after a stale claim is taken over by a second reviewer,
    the ORIGINAL claimer must not be able to release the item (ownership moved
    with the takeover; only the new claimer may release)."""
    context = _review_context()
    stale = _stale_claim_ts()
    fixture = _insert_review_item(context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=stale)
    reviewer_one = _authenticated_client(client, "reviewer1@example.com")
    reviewer_two = _authenticated_client(client, "reviewer2@example.com")

    # the second reviewer takes over the stale claim (documented remedy)
    takeover = reviewer_two.post(f"/v1/review/items/{fixture['item_id']}/claim")
    assert takeover.status_code == 200, takeover.text

    # the original claimer is now a foreign claimer
    response = reviewer_one.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Original claimer tries to release after takeover."},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"
    state = _item_state(fixture["item_id"])
    assert state["status"] == "claimed"
    assert state["claimed_by"] is not None and str(state["claimed_by"]) != str(context["reviewer_id"])
    assert _release_audit_count(fixture["item_id"]) == 0

    # the new claimer CAN release it
    response = reviewer_two.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "New claimer releases after taking over."},
    )
    assert response.status_code == 200, response.text
    state = _item_state(fixture["item_id"])
    assert state["status"] == "open" and state["claimed_by"] is None
    assert _release_audit_count(fixture["item_id"]) == 1


def test_terminal_decision_clears_preempted_sibling_claim(client):
    """PDF-MIN-5: deciding one item of a two-item submission closes the sibling
    item; the close-all UPDATE must also clear the sibling claimed_by /
    claimed_at so a preempted claimer does not linger as a phantom owner."""
    context = _review_context()
    fixture = _insert_review_item(context)
    with app_session() as s:
        reviewer_two_id = str(
            s.execute(text("SELECT id FROM app.users WHERE email = 'reviewer2@example.com'")).scalar_one()
        )
        sibling_id = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.review_items "
                "(id, submission_id, status, claimed_by, claimed_at, priority, reason, created_at) VALUES "
                "(CAST(:id AS uuid), CAST(:sub AS uuid), 'claimed', CAST(:cb AS uuid), now(), 5, "
                "'PLAUSIBLE_UNMATCHED', now())"
            ),
            {"id": sibling_id, "sub": fixture["submission_id"], "cb": reviewer_two_id},
        )
    reviewer = _authenticated_client(client, "reviewer1@example.com")
    assert _claim(reviewer, fixture["item_id"]).status_code == 200

    decision = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/decision",
        json={"decision": "accept_full", "rubric": {}},
    )
    assert decision.status_code == 200, decision.text

    with app_session() as s:
        row = s.execute(
            text("SELECT status, claimed_by, claimed_at FROM app.review_items WHERE id = CAST(:i AS uuid)"),
            {"i": sibling_id},
        ).one()
    assert row.status == "decided"
    assert row.claimed_by is None
    assert row.claimed_at is None


def test_claim_and_release_preserve_matched_auto_submission_status(client):
    """Review round 3 (m1): claim must flip ONLY needs_review -> in_review.

    A matched_auto submission (CTF flag matched, auto_accept_confirm item
    pending) used to be relabeled in_review by ANY claim and then landed in
    needs_review after the release - the release revert cannot restore a
    state the claim overwrote. The claim is now conditional, so the whole
    claim -> release cycle leaves the submission exactly where it was."""
    context = _review_context()
    fixture = _insert_review_item(context)
    submission_id = fixture["submission_id"]
    with app_session() as s:
        s.execute(
            text("UPDATE app.submissions SET status='matched_auto' WHERE id = CAST(:s AS uuid)"),
            {"s": submission_id},
        )
    reviewer = _authenticated_client(client, "reviewer1@example.com")
    assert _claim(reviewer, fixture["item_id"]).status_code == 200
    state = _item_state(fixture["item_id"])
    assert state["status"] == "claimed"
    assert state["submission_status"] == "matched_auto", "claim must not relabel a matched_auto submission"
    release = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release",
        json={"reason": "Done inspecting, returning to the pool."},
    )
    assert release.status_code == 200, release.text
    assert release.json() == {"ok": True, "released": True}
    state = _item_state(fixture["item_id"])
    assert state["status"] == "open"
    assert state["claimed_by"] is None
    assert state["submission_status"] == "matched_auto", "release must restore the pre-claim status"


def test_claim_writes_audit_row_with_stale_takeover_flag(client):
    """Review round 3 (m2): claim (fresh and stale takeover) is audited like
    release and decide, so the claim -> release -> reclaim lifecycle has a
    complete audit trail. The silent >10-minute takeover is flagged."""
    context = _review_context()
    reviewer = _authenticated_client(client, "reviewer1@example.com")

    fresh = _insert_review_item(context)
    assert _claim(reviewer, fresh["item_id"]).status_code == 200
    with app_session() as s:
        row = (
            s.execute(
                text("SELECT action, details FROM audit.entries WHERE action = 'review.claimed' AND entity_id = :i"),
                {"i": fresh["item_id"]},
            )
            .mappings()
            .one()
        )
    assert row["details"]["took_over_stale"] is False
    assert row["details"]["submission_id"] == fresh["submission_id"]

    # a claim older than CLAIM_TIMEOUT_MIN may be taken over silently; the
    # takeover must leave the same audit row with the flag set. The stale
    # claimer must be a DIFFERENT reviewer, or the claim takes the
    # idempotent re-claim path and writes no audit row.
    from datetime import timedelta

    with app_session() as s:
        stale_claimer = str(
            s.execute(text("SELECT id FROM app.users WHERE email = 'reviewer2@example.com'")).scalar_one()
        )
    stale = _insert_review_item(
        context,
        status="claimed",
        claimed_by=stale_claimer,
        claimed_at=datetime.now(UTC) - timedelta(minutes=30),
    )
    assert _claim(reviewer, stale["item_id"]).status_code == 200
    with app_session() as s:
        row = (
            s.execute(
                text("SELECT details FROM audit.entries WHERE action = 'review.claimed' AND entity_id = :i"),
                {"i": stale["item_id"]},
            )
            .mappings()
            .one()
        )
    assert row["details"]["took_over_stale"] is True


def test_queue_status_filter_rejects_unknown_values(client):
    """Review round 3 (nit 7): a typo in the queue status filter must 422,
    not return a silent empty page."""
    reviewer = _authenticated_client(client, "reviewer1@example.com")
    bad = reviewer.get("/v1/review/queue", params={"status": "claimed_by_me"})
    assert bad.status_code == 422, bad.text
    assert "status" in bad.json()["error"]["details"]
    ok = reviewer.get("/v1/review/queue", params={"status": "decided"})
    assert ok.status_code == 200, ok.text
    assert "items" in ok.json()


def _insert_sibling_review_item(context: dict, submission_id: str, *, priority: int = 5) -> str:
    """Add a second review item on an existing submission (two-item fixture)."""
    item_id = str(uuid.uuid4())
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.review_items "
                "(id, submission_id, status, claimed_by, claimed_at, priority, reason, created_at) VALUES "
                "(CAST(:id AS uuid), CAST(:submission AS uuid), 'open', NULL, NULL, :priority, "
                "'PLAUSIBLE_UNMATCHED', now())"
            ),
            {"id": item_id, "submission": submission_id, "priority": priority},
        )
    return item_id


def test_release_with_sibling_claim_keeps_submission_in_review(client):
    """Merge-hardening regression (upstream sibling guard): with two review
    items on one submission, releasing one claimed item must not stomp the
    in_review state another reviewer's live claim relies on; releasing the
    LAST claimed item reverts the submission to needs_review."""
    context = _review_context()
    reviewer1 = _authenticated_client(client, "reviewer1@example.com")
    reviewer2 = _authenticated_client(client, "reviewer2@example.com")

    first = _insert_review_item(context)  # creates the submission + item A (open)
    submission_id = first["submission_id"]
    second_id = _insert_sibling_review_item(context, submission_id)  # item B

    claimed_a = _claim(reviewer1, first["item_id"])
    assert claimed_a.status_code == 200, claimed_a.text
    claimed_b = _claim(reviewer2, second_id)
    assert claimed_b.status_code == 200, claimed_b.text
    # both claims live: the submission sits in in_review (needs_review flipped once)
    assert _item_state(first["item_id"])["submission_status"] == "in_review"

    # release the sibling (B) while A is still claimed: submission stays in_review
    released = reviewer2.post(f"/v1/review/items/{second_id}/release", json={"reason": "Handing item back."})
    assert released.status_code == 200, released.text
    assert released.json() == {"ok": True, "released": True}
    sibling_state = _item_state(second_id)
    assert sibling_state["status"] == "open"
    assert sibling_state["claimed_by"] is None
    assert sibling_state["submission_status"] == "in_review"
    assert _item_state(first["item_id"])["status"] == "claimed"

    # releasing the last claimed item reverts the submission
    released = reviewer1.post(f"/v1/review/items/{first['item_id']}/release", json={"reason": "Handing item back."})
    assert released.status_code == 200, released.text
    final_state = _item_state(first["item_id"])
    assert final_state["status"] == "open"
    assert final_state["submission_status"] == "needs_review"
