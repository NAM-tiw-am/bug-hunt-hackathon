"""Level 3/4 artifact scoring (register P0 AUD-002, docs/V3_6_REMAINING_WORK.md).

Accepted ``kind='level_artifact'`` submissions must produce award claims for
the stage's repair-ticket award units and non-zero score-ledger entries across
the functional_test / code_review / evidence_report components, with exactly
once payment under duplicate queue delivery, per-ticket functional-test
fractions, rejection reversals and publication/leaderboard reconciliation.

The core regression test (``test_accepted_artifact_scores_nonzero_components``)
was written FIRST and failed against the defect state: the artifact branch
opened a review item but created no award claims, so an accepted artifact was
marked decided with zero ledger rows.

Synthetic repair tickets (TK-A/TK-B) are planted as gt bugs and wired into the
seeded Level 3 stage config by the fixture, so base points are fully
controlled and no manifest content is printed or hardcoded beyond the
fixture's own synthetic identifiers.
"""

from __future__ import annotations

import json
import uuid

import pytest
from app import evaluator, evaluator_level
from app.db import app_session, gt_session
from app.security import canonical_payload_hash
from conftest import login, worker_drain
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, organizer_client
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

# Synthetic repair set under test: ticket -> gt base points. The fixture
# rewires the seeded Level 3 stage config to these units and plants matching
# gt.gt_bugs rows, so every expected ledger value below is exact.
TICKET_POINTS = {"TK-A": 100.0, "TK-B": 40.0}
DEFAULT_WEIGHTS = {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2}


def _insert_ticket_bug(case: dict, ticket: str, points: float) -> None:
    with gt_session() as session:
        session.execute(
            text(
                "INSERT INTO gt.gt_bugs (id, challenge_version_id, code, title, severity, category, points, "
                "root_cause_group, explanation, level, ticket) "
                "VALUES (CAST(:id AS uuid), CAST(:v AS uuid), :code, 'Synthetic ticket bug', 'high', 'logic', "
                ":pts, 'root-cause-synthetic', 'Synthetic evaluator ticket fixture.', 3, :ticket)"
            ),
            {
                "id": str(uuid.uuid4()),
                "v": case["challenge_version_id"],
                "code": f"TEST-TICKET-{ticket}",
                "pts": points,
                "ticket": ticket,
            },
        )


@pytest.fixture()
def artifact_case(seeded_db):
    """Team Lambda on the seeded Level 3 stage, rewired to the synthetic
    repair set and planted with matching gt ticket bugs (migration 0026)."""
    with app_session() as session:
        row = (
            session.execute(
                text(
                    "SELECT t.id AS team_id, t.event_id AS event_id, e.tenant_id AS tenant_id, "
                    "tm.user_id AS author_id, st.id AS stage_id, st.config AS stage_config, "
                    "(SELECT cv.id FROM app.challenge_versions cv "
                    " WHERE cv.event_id = t.event_id AND cv.slug = 'papyrus' LIMIT 1) AS challenge_version_id "
                    "FROM app.teams t JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.team_members tm ON tm.team_id = t.id "
                    "JOIN app.users u ON u.id = tm.user_id AND u.email = 'p1.team1@example.com' "
                    "JOIN app.stages st ON st.event_id = t.event_id AND st.kind = 'level' AND st.ordinal = 3 "
                    "WHERE t.name = 'Team Lambda' LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
        reviewer_id = session.execute(text("SELECT id FROM app.users WHERE role = 'reviewer' LIMIT 1")).scalar_one()
        cfg = dict(row["stage_config"] or {})
        cfg["repair_tickets"] = list(TICKET_POINTS)
        session.execute(
            text(
                "UPDATE app.stages SET config = CAST(:c AS jsonb), status = 'active', "
                "results_published_at = NULL WHERE id = CAST(:s AS uuid)"
            ),
            {"c": json.dumps(cfg), "s": str(row["stage_id"])},
        )
    case = {
        "team_id": str(row["team_id"]),
        "event_id": str(row["event_id"]),
        "tenant_id": str(row["tenant_id"]),
        "author_id": str(row["author_id"]),
        "stage_id": str(row["stage_id"]),
        "challenge_version_id": str(row["challenge_version_id"]),
        "reviewer_id": str(reviewer_id),
    }
    for ticket, points in TICKET_POINTS.items():
        _insert_ticket_bug(case, ticket, points)
    return case


def _insert_artifact_submission(case: dict) -> str:
    submission_id = str(uuid.uuid4())
    payload = {"level_no": 3}
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, "
                "author_id, kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:version AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), 'level_artifact', :idem, "
                "CAST(:payload AS jsonb), :ph, 'received', :receipt, 'Level 3 artifact submission', now())"
            ),
            {
                "id": submission_id,
                "tenant": case["tenant_id"],
                "event": case["event_id"],
                "stage": case["stage_id"],
                "version": case["challenge_version_id"],
                "team": case["team_id"],
                "author": case["author_id"],
                "idem": f"artifact-{submission_id}",
                "payload": json.dumps(payload),
                "ph": canonical_payload_hash(payload),
                "receipt": f"RC-{submission_id.replace('-', '')[:12].upper()}",
            },
        )
    return submission_id


def _insert_review(case: dict, submission_id: str, decision: str, rubric: dict) -> str:
    review_id = str(uuid.uuid4())
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), CAST(:reviewer AS uuid), "
                ":decision, CAST(:rubric AS jsonb), 1.0)"
            ),
            {
                "id": review_id,
                "submission": submission_id,
                "reviewer": case["reviewer_id"],
                "decision": decision,
                "rubric": json.dumps(rubric),
            },
        )
    return review_id


def _ledger(submission_id: str) -> list[dict]:
    with app_session() as session:
        rows = (
            session.execute(
                text(
                    "SELECT component, kind, points, reason_code, award_unit_id, note "
                    "FROM app.score_ledger_entries WHERE submission_id = CAST(:id AS uuid) "
                    "ORDER BY component, award_unit_id"
                ),
                {"id": submission_id},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def _claims(submission_id: str) -> set[str]:
    with app_session() as session:
        return set(
            session.execute(
                text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalars()
        )


def _team_claim_count(case: dict, unit: str) -> int:
    with app_session() as session:
        return int(
            session.execute(
                text(
                    "SELECT count(*) FROM app.award_claims WHERE stage_id = CAST(:s AS uuid) "
                    "AND team_id = CAST(:t AS uuid) AND award_unit_id = :u"
                ),
                {"s": case["stage_id"], "t": case["team_id"], "u": unit},
            ).scalar_one()
        )


def _submission_row(submission_id: str) -> dict:
    with app_session() as session:
        return dict(
            session.execute(
                text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:id AS uuid)"),
                {"id": submission_id},
            )
            .mappings()
            .one()
        )


def _audit_count(action: str, submission_id: str) -> int:
    with app_session() as session:
        return int(
            session.execute(
                text("SELECT count(*) FROM audit.entries WHERE action = :a AND entity_id = :sid"),
                {"a": action, "sid": submission_id},
            ).scalar_one()
        )


def _set_stage_config(session, stage_id: str, cfg: dict, status: str = "active") -> None:
    session.execute(
        text("UPDATE app.stages SET config = CAST(:c AS jsonb), status = :st WHERE id = CAST(:s AS uuid)"),
        {"c": json.dumps(cfg), "st": status, "s": stage_id},
    )


# full-acceptance rubric: review_quality = mean(1.0, 1.0, 0.5, 0.5) = 0.75,
# evidence_quality = 0.5 (provisional artifact mapping, evaluator.py).
ACCEPT_RUBRIC = {"functionality": 1.0, "root_cause": 1.0, "code_quality": 0.5, "testing": 0.5, "evidence": 0.5}


def _score_artifact(case: dict, submission_id: str) -> None:
    """Drive one artifact through claims, per-ticket test results and review."""
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    assert _claims(submission_id) == set(TICKET_POINTS), _submission_row(submission_id)
    evaluator.apply_test_results(
        {
            "submission_id": submission_id,
            "tickets": [
                {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
                {"ticket": "TK-B", "tests_passed": 1, "tests_total": 2},
            ],
        }
    )
    review_id = _insert_review(case, submission_id, "accept_full", ACCEPT_RUBRIC)
    evaluator.apply_review_outcome({"submission_id": submission_id, "review_id": review_id, "decision": "accept_full"})


def test_accepted_artifact_scores_nonzero_components(artifact_case):
    """CORE AUD-002 regression: accepted artifact + per-ticket test results +
    accepted review produce claims and NON-ZERO ledger rows for all three
    components; submission decided. Failed before the fix (no claims, no rows)."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)

    _score_artifact(case, submission_id)

    assert _claims(submission_id) == set(TICKET_POINTS), _submission_row(submission_id)
    assert _submission_row(submission_id)["status"] == "decided"
    entries = _ledger(submission_id)
    by_unit_component = {(e["award_unit_id"], e["component"]): e for e in entries}
    # TK-A base 100, fraction 2/2: functional 100*0.5*1.0
    assert float(by_unit_component[("TK-A", "functional_test")]["points"]) == 50.0
    # TK-B base 40, fraction 1/2: functional 40*0.5*0.5
    assert float(by_unit_component[("TK-B", "functional_test")]["points"]) == 10.0
    # review_quality 0.75 (mean of 1.0/1.0/0.5/0.5), evidence_quality 0.5
    assert float(by_unit_component[("TK-A", "code_review")]["points"]) == 22.5
    assert float(by_unit_component[("TK-B", "code_review")]["points"]) == 9.0
    assert float(by_unit_component[("TK-A", "evidence_report")]["points"]) == 10.0
    assert float(by_unit_component[("TK-B", "evidence_report")]["points"]) == 4.0
    for entry in entries:
        assert entry["kind"] == "award"
        assert float(entry["points"]) > 0, f"zero-point award row: {entry}"
    assert round(sum(float(e["points"]) for e in entries), 2) == 105.5


def test_per_ticket_fractions_discriminate(artifact_case):
    """A 0/N ticket pays NO functional_test row (never a zero-point award);
    a 2/2 ticket pays the full functional component."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    evaluator.apply_test_results(
        {
            "submission_id": submission_id,
            "tickets": [
                {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
                {"ticket": "TK-B", "tests_passed": 0, "tests_total": 2},
            ],
        }
    )
    entries = _ledger(submission_id)
    functional = {e["award_unit_id"]: e for e in entries if e["component"] == "functional_test"}
    assert set(functional) == {"TK-A"}, f"0/N ticket must not pay a functional row: {functional}"
    assert float(functional["TK-A"]["points"]) == 50.0


def test_missing_unit_plan_fails_closed(artifact_case):
    """No repair_tickets in the stage config: no claims, review item still
    opens, evaluation_state stays NEEDS_REVIEW, and the operator gets an
    audit entry naming the missing unit plan."""
    case = artifact_case
    with app_session() as session:
        cfg = {"explain_title": "no plan"}
        _set_stage_config(session, case["stage_id"], cfg)
    submission_id = _insert_artifact_submission(case)

    evaluator_level.evaluate_level_submission({"submission_id": submission_id})

    assert _claims(submission_id) == set()
    assert _submission_row(submission_id)["evaluation_state"] == "NEEDS_REVIEW"
    assert _audit_count("scoring.artifact_unit_plan_missing", submission_id) == 1
    with app_session() as session:
        items = (
            session.execute(
                text("SELECT status FROM app.review_items WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalars()
        ).all()
    assert items == ["open"]


def test_unknown_ticket_unit_fails_closed_for_that_unit(artifact_case):
    """A repair-plan ticket with no gt rows for this challenge version is
    unknown: no claim for it (never a zero-point award), an audit note, while
    resolvable units still claim."""
    case = artifact_case
    with app_session() as session:
        row = session.execute(
            text("SELECT config FROM app.stages WHERE id = CAST(:s AS uuid)"), {"s": case["stage_id"]}
        ).scalar_one()
        cfg = dict(row)
        cfg["repair_tickets"] = [*list(TICKET_POINTS), "TK-ZZ"]
        _set_stage_config(session, case["stage_id"], cfg)
    submission_id = _insert_artifact_submission(case)

    evaluator_level.evaluate_level_submission({"submission_id": submission_id})

    assert _claims(submission_id) == set(TICKET_POINTS)
    assert _audit_count("scoring.artifact_unit_unresolvable", submission_id) == 1
    assert _submission_row(submission_id)["evaluation_state"] == "NEEDS_REVIEW"


def test_duplicate_delivery_cannot_double_award(artifact_case):
    """Every handler run twice (evaluate / test results / review) leaves the
    claim set and ledger exactly once per (unit, component)."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)

    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    test_payload = {
        "submission_id": submission_id,
        "tickets": [{"ticket": "TK-A", "tests_passed": 2, "tests_total": 2}],
    }
    evaluator.apply_test_results(test_payload)
    evaluator.apply_test_results(test_payload)
    review_id = _insert_review(case, submission_id, "accept_full", ACCEPT_RUBRIC)
    review_payload = {"submission_id": submission_id, "review_id": review_id, "decision": "accept_full"}
    evaluator.apply_review_outcome(review_payload)
    evaluator.apply_review_outcome(review_payload)

    assert _claims(submission_id) == {"TK-A", "TK-B"}
    assert _team_claim_count(case, "TK-A") == 1
    assert _team_claim_count(case, "TK-B") == 1
    entries = _ledger(submission_id)
    pairs = [(e["award_unit_id"], e["component"]) for e in entries]
    assert len(pairs) == len(set(pairs)), f"duplicate award rows: {pairs}"
    # only TK-A has a recorded ticket result: only TK-A pays functional_test,
    # while the review components pay every claimed unit (they do not depend
    # on ticket fractions); TK-B must have no functional_test row at all
    functional_units = {e["award_unit_id"] for e in entries if e["component"] == "functional_test"}
    assert functional_units == {"TK-A"}, f"unrecorded unit paid functional_test: {pairs}"
    by_pair = {(e["award_unit_id"], e["component"]): e for e in entries}
    assert float(by_pair[("TK-A", "functional_test")]["points"]) == 50.0
    assert float(by_pair[("TK-A", "code_review")]["points"]) == 22.5
    assert float(by_pair[("TK-A", "evidence_report")]["points"]) == 10.0


def test_rejected_artifact_reverses_paid_components_and_releases_claims(artifact_case):
    """reject_invalid on an artifact with paid functional components appends
    reversal rows, releases every claim, and nets the ledger to zero."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    evaluator.apply_test_results(
        {
            "submission_id": submission_id,
            "tickets": [
                {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
                {"ticket": "TK-B", "tests_passed": 1, "tests_total": 2},
            ],
        }
    )
    assert round(sum(float(e["points"]) for e in _ledger(submission_id)), 2) == 60.0

    review_id = _insert_review(case, submission_id, "reject_invalid", {})
    evaluator.apply_review_outcome(
        {"submission_id": submission_id, "review_id": review_id, "decision": "reject_invalid"}
    )

    assert _submission_row(submission_id)["status"] == "rejected_auto"
    assert _claims(submission_id) == set()
    assert _team_claim_count(case, "TK-A") == 0
    entries = _ledger(submission_id)
    reversals = [e for e in entries if e["kind"] == "reversal"]
    assert {e["award_unit_id"] for e in reversals} == {"TK-A", "TK-B"}
    for original in [e for e in entries if e["kind"] == "award"]:
        mirrored = [e for e in reversals if float(e["points"]) == -float(original["points"])]
        assert mirrored, f"unreversed award row: {original}"
    assert round(sum(float(e["points"]) for e in entries), 2) == 0.0


def test_record_test_results_rejects_unknown_and_duplicate_tickets(client, artifact_case):
    """The recording endpoint validates per-ticket results with the stable
    VALIDATION_ERROR envelope and queues nothing on rejection."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    org = organizer_client(client)
    url = f"/v1/admin/challenges/{case['challenge_version_id']}/ground-truth/test-results"

    unknown = org.post(
        url,
        json={"submission_id": submission_id, "tickets": [{"ticket": "TK-NOPE", "tests_passed": 1, "tests_total": 2}]},
    )
    assert unknown.status_code == 422, unknown.text
    assert unknown.json()["error"]["code"] == "VALIDATION_ERROR"

    duplicate = org.post(
        url,
        json={
            "submission_id": submission_id,
            "tickets": [
                {"ticket": "TK-A", "tests_passed": 1, "tests_total": 2},
                {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
            ],
        },
    )
    assert duplicate.status_code == 422, duplicate.text
    assert duplicate.json()["error"]["code"] == "VALIDATION_ERROR"

    crossed = org.post(
        url,
        json={"submission_id": submission_id, "tickets": [{"ticket": "TK-A", "tests_passed": 3, "tests_total": 2}]},
    )
    assert crossed.status_code == 422, crossed.text
    assert crossed.json()["error"]["code"] == "VALIDATION_ERROR"

    aggregate_only = org.post(
        url,
        json={"submission_id": submission_id, "tests_passed": 2, "tests_total": 2},
    )
    assert aggregate_only.status_code == 422, aggregate_only.text
    assert aggregate_only.json()["error"]["code"] == "VALIDATION_ERROR"

    with app_session() as session:
        assert int(session.execute(text("SELECT count(*) FROM app.jobs")).scalar_one()) == 0
        assert (
            int(
                session.execute(
                    text("SELECT count(*) FROM app.submission_ticket_results WHERE submission_id = CAST(:s AS uuid)"),
                    {"s": submission_id},
                ).scalar_one()
            )
            == 0
        )


def test_record_test_results_queues_per_ticket_payload_for_artifacts(client, artifact_case):
    """Valid artifact tickets pass validation, land in the ticket-results
    table on drain, and the enqueued payload carries the tickets through."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    org = organizer_client(client)
    url = f"/v1/admin/challenges/{case['challenge_version_id']}/ground-truth/test-results"

    response = org.post(
        url,
        json={
            "submission_id": submission_id,
            "tickets": [
                {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
                {"ticket": "TK-B", "tests_passed": 1, "tests_total": 2},
            ],
        },
    )
    assert response.status_code == 200, response.text
    with app_session() as session:
        job = (
            session.execute(
                text("SELECT payload FROM app.jobs WHERE kind = 'apply_test_results' ORDER BY id DESC LIMIT 1")
            )
            .mappings()
            .one()
        )
        payload = dict(job["payload"])
    actor_id = org.get("/v1/me").json()["id"]
    assert payload["submission_id"] == submission_id
    assert payload["tickets"] == [
        {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
        {"ticket": "TK-B", "tests_passed": 1, "tests_total": 2},
    ]
    assert payload["actor_id"] == actor_id

    worker_drain()
    with app_session() as session:
        rows = (
            session.execute(
                text(
                    "SELECT ticket, tests_passed, tests_total, recorded_by, source FROM app.submission_ticket_results "
                    "WHERE submission_id = CAST(:s AS uuid) ORDER BY ticket"
                ),
                {"s": submission_id},
            )
            .mappings()
            .all()
        )
    assert [dict(r) for r in rows] == [
        {
            "ticket": "TK-A",
            "tests_passed": 2,
            "tests_total": 2,
            "recorded_by": uuid.UUID(actor_id),
            "source": "manual_recording",
        },
        {
            "ticket": "TK-B",
            "tests_passed": 1,
            "tests_total": 2,
            "recorded_by": uuid.UUID(actor_id),
            "source": "manual_recording",
        },
    ]


def test_publication_reconciles_participant_results_and_leaderboard(client, artifact_case):
    """After release_feedback + snapshot, /v1/results and the public
    leaderboard snapshot agree with the ledger net total."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    _score_artifact(case, submission_id)
    expected_total = round(sum(float(e["points"]) for e in _ledger(submission_id)), 2)
    assert expected_total > 0

    # mirror the review router's terminal state for the item, then publish
    with app_session() as session:
        session.execute(
            text("UPDATE app.review_items SET status = 'decided' WHERE submission_id = CAST(:s AS uuid)"),
            {"s": submission_id},
        )
        session.execute(
            text("UPDATE app.stages SET status = 'released' WHERE id = CAST(:s AS uuid)"),
            {"s": case["stage_id"]},
        )
    evaluator.release_feedback({"stage_id": case["stage_id"], "publish": True})
    worker_drain()

    # plain authenticated participant client (results/leaderboard reads need
    # membership, not rules acceptance)
    token = login(client, TEAM1[0])["access_token"]
    pc = TestClient(client.app)
    pc.headers.update({"Authorization": f"Bearer {token}"})
    results = pc.get(f"/v1/results/{case['stage_id']}").json()
    assert results["released"] is True, results
    assert results["total"] == expected_total, results

    board = pc.get(f"/v1/leaderboard/{case['stage_id']}").json()
    assert board["visible"] is True, board
    rows = [r for r in board["snapshot"]["rows"] if r["team_id"] == case["team_id"]]
    assert rows and rows[0]["score"] == expected_total, board["snapshot"]


def test_accept_partial_halves_artifact_review_quality(artifact_case):
    """accept_partial halves the artifact review quality (no legacy 0.5 floor
    applied on accept_full; the evidence axis is untouched by the decision)."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    review_id = _insert_review(case, submission_id, "accept_partial", ACCEPT_RUBRIC)
    evaluator.apply_review_outcome(
        {"submission_id": submission_id, "review_id": review_id, "decision": "accept_partial"}
    )

    entries = _ledger(submission_id)
    by_pair = {(e["award_unit_id"], e["component"]): e for e in entries}
    # review_quality 0.75 halved to 0.375: TK-A 100*0.3*0.375 = 11.25
    assert float(by_pair[("TK-A", "code_review")]["points"]) == 11.25
    # evidence axis NOT halved: TK-A 100*0.2*0.5 = 10.0
    assert float(by_pair[("TK-A", "evidence_report")]["points"]) == 10.0
    assert _submission_row(submission_id)["status"] == "decided"


def _claimed_item_id(client, submission_id: str) -> str:
    """Claim the artifact submission's open review item as the organizer."""
    org = organizer_client(client)
    queue = org.get("/v1/review/queue").json()["items"]
    item = next(q for q in queue if q["submission_id"] == submission_id)
    claimed = org.post(f"/v1/review/items/{item['review_item_id']}/claim")
    assert claimed.status_code == 200, claimed.text
    return item["review_item_id"]


def test_artifact_unplanned_valid_decision_is_rejected_without_ledger(client, artifact_case):
    """unplanned_valid on a kind='level_artifact' submission pays a synthetic
    severity-based unit on top of the per-ticket plan (double-pay), so the
    router refuses it with the stable 422 envelope before anything is
    recorded; legacy bug_report keeps the decision (see
    test_evaluator_handlers.py for the legacy path)."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    item_id = _claimed_item_id(client, submission_id)
    org = organizer_client(client)

    response = org.post(
        f"/v1/review/items/{item_id}/decision",
        json={
            "decision": "unplanned_valid",
            "rubric": {"functionality": 1.0, "root_cause": 1.0, "code_quality": 1.0, "testing": 1.0, "evidence": 1.0},
        },
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "repair-ticket plan" in response.json()["error"]["details"]["decision"]
    with app_session() as session:
        sub = session.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:s AS uuid)"), {"s": submission_id}
        ).scalar_one()
        reviews = session.execute(
            text("SELECT count(*) FROM app.reviews WHERE submission_id = CAST(:s AS uuid)"), {"s": submission_id}
        ).scalar_one()
        ledger = session.execute(
            text("SELECT count(*) FROM app.score_ledger_entries WHERE submission_id = CAST(:s AS uuid)"),
            {"s": submission_id},
        ).scalar_one()
        claims = session.execute(
            text("SELECT count(*) FROM app.award_claims WHERE submission_id = CAST(:s AS uuid)"),
            {"s": submission_id},
        ).scalar_one()
        jobs = session.execute(
            text("SELECT count(*) FROM app.jobs WHERE payload ->> 'submission_id' = :s"), {"s": submission_id}
        ).scalar_one()
        item_status = session.execute(
            text("SELECT status FROM app.review_items WHERE id = CAST(:i AS uuid)"), {"i": item_id}
        ).scalar_one()
    # nothing recorded, nothing queued, the claim surface stays live
    assert sub == "in_review"
    assert int(reviews) == 0
    assert int(ledger) == 0
    assert int(claims) == len(TICKET_POINTS)  # plan claims untouched
    assert int(jobs) == 0
    assert item_status == "claimed"


def test_rejected_artifact_requeues_teammate_claim_attempts(artifact_case):
    """Rejecting the claim-holding artifact frees the repair set; the
    teammate's artifact (evaluated against the full claim set and holding
    nothing) gets a fresh evaluation job, re-claims the freed units, and can
    pay on accept."""
    case = artifact_case
    holder = _insert_artifact_submission(case)
    teammate = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": holder})
    evaluator_level.evaluate_level_submission({"submission_id": teammate})
    assert _claims(holder) == set(TICKET_POINTS)
    # the stranded state: teammate evaluated with every unit already claimed
    assert _claims(teammate) == set()

    review_id = _insert_review(case, holder, "reject_invalid", {})
    evaluator.apply_review_outcome({"submission_id": holder, "review_id": review_id, "decision": "reject_invalid"})

    assert _claims(holder) == set()
    with app_session() as session:
        jobs = session.execute(
            text(
                "SELECT payload ->> 'submission_id' AS sid, status FROM app.jobs "
                "WHERE kind = 'evaluate_level_submission'"
            )
        ).all()
    assert jobs == [(teammate, "queued")], jobs
    assert _audit_count("scoring.artifact_claims_requeued", holder) == 1

    worker_drain()
    assert _claims(teammate) == set(TICKET_POINTS)
    assert _team_claim_count(case, "TK-A") == 1
    assert _team_claim_count(case, "TK-B") == 1

    evaluator.apply_test_results(
        {
            "submission_id": teammate,
            "tickets": [
                {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
                {"ticket": "TK-B", "tests_passed": 1, "tests_total": 2},
            ],
        }
    )
    review_id = _insert_review(case, teammate, "accept_full", ACCEPT_RUBRIC)
    evaluator.apply_review_outcome({"submission_id": teammate, "review_id": review_id, "decision": "accept_full"})

    assert _submission_row(teammate)["status"] == "decided"
    assert round(sum(float(e["points"]) for e in _ledger(teammate)), 2) == 105.5
    # the rejected holder never paid, so its ledger stays empty
    assert _ledger(holder) == []


def test_reject_with_no_other_non_terminal_artifacts_leaves_no_jobs(artifact_case):
    """A rejected artifact with no sibling artifact submissions still
    evaluable requeues nothing (no orphan jobs, no recovery audit noise)."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    assert _claims(submission_id) == set(TICKET_POINTS)

    review_id = _insert_review(case, submission_id, "reject_invalid", {})
    evaluator.apply_review_outcome(
        {"submission_id": submission_id, "review_id": review_id, "decision": "reject_invalid"}
    )

    assert _submission_row(submission_id)["status"] == "rejected_auto"
    assert _claims(submission_id) == set()
    with app_session() as session:
        assert int(session.execute(text("SELECT count(*) FROM app.jobs")).scalar_one()) == 0
    assert _audit_count("scoring.artifact_claims_requeued", submission_id) == 0


def test_duplicate_reject_delivery_does_not_double_requeue_or_award(artifact_case):
    """Duplicate apply_review_outcome delivery (at-least-once queue) releases
    claims once, reverses each award exactly once, and leaves exactly one
    requeue job for the sibling artifact; the re-run evaluation is a no-op
    once the sibling holds the claims."""
    case = artifact_case
    holder = _insert_artifact_submission(case)
    teammate = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": holder})
    evaluator_level.evaluate_level_submission({"submission_id": teammate})
    evaluator.apply_test_results(
        {
            "submission_id": holder,
            "tickets": [
                {"ticket": "TK-A", "tests_passed": 2, "tests_total": 2},
                {"ticket": "TK-B", "tests_passed": 1, "tests_total": 2},
            ],
        }
    )
    review_id = _insert_review(case, holder, "reject_invalid", {})
    payload = {"submission_id": holder, "review_id": review_id, "decision": "reject_invalid"}

    evaluator.apply_review_outcome(payload)
    evaluator.apply_review_outcome(payload)  # duplicate delivery

    entries = _ledger(holder)
    award_rows = [e for e in entries if e["kind"] == "award"]
    reversals = [e for e in entries if e["kind"] == "reversal"]
    assert len(award_rows) == 2
    assert len(reversals) == 2, f"duplicate reversal rows: {reversals}"
    assert round(sum(float(e["points"]) for e in entries), 2) == 0.0
    assert _claims(holder) == set()
    with app_session() as session:
        jobs = (
            session.execute(
                text("SELECT payload ->> 'submission_id' FROM app.jobs WHERE kind = 'evaluate_level_submission'")
            )
            .scalars()
            .all()
        )
    assert [str(j) for j in jobs] == [teammate], jobs
    assert _audit_count("scoring.artifact_claims_requeued", holder) == 1

    worker_drain()
    assert _claims(teammate) == set(TICKET_POINTS)
    assert _team_claim_count(case, "TK-A") == 1
    assert _team_claim_count(case, "TK-B") == 1


def test_storage_rejects_ticket_results_outside_bounds(artifact_case):
    """Migration 0027 CHECKs are the last line of defense: the storage layer
    rejects tests_total = 0 and tests_passed > tests_total outright (the
    IntegrityError path), for any writer that skips API validation."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    with pytest.raises(IntegrityError):
        with app_session() as session:
            session.execute(
                text(
                    "INSERT INTO app.submission_ticket_results (id, submission_id, ticket, tests_passed, tests_total) "
                    "VALUES (CAST(:id AS uuid), CAST(:s AS uuid), 'TK-A', 1, 0)"
                ),
                {"id": str(uuid.uuid4()), "s": submission_id},
            )
    with pytest.raises(IntegrityError):
        with app_session() as session:
            session.execute(
                text(
                    "INSERT INTO app.submission_ticket_results (id, submission_id, ticket, tests_passed, tests_total) "
                    "VALUES (CAST(:id AS uuid), CAST(:s AS uuid), 'TK-A', 3, 2)"
                ),
                {"id": str(uuid.uuid4()), "s": submission_id},
            )
    with app_session() as session:
        assert (
            int(
                session.execute(
                    text("SELECT count(*) FROM app.submission_ticket_results WHERE submission_id = CAST(:s AS uuid)"),
                    {"s": submission_id},
                ).scalar_one()
            )
            == 0
        )


def test_record_test_results_rejects_zero_total_oversized_magnitude_and_list(client, artifact_case):
    """The recording endpoint 422s (stable envelope) on tests_total = 0, a
    tests_total above the magnitude cap, and a per-ticket list longer than the
    model bound — before anything is queued or recorded."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    org = organizer_client(client)
    url = f"/v1/admin/challenges/{case['challenge_version_id']}/ground-truth/test-results"

    zero_total = org.post(
        url, json={"submission_id": submission_id, "tickets": [{"ticket": "TK-A", "tests_passed": 0, "tests_total": 0}]}
    )
    assert zero_total.status_code == 422, zero_total.text
    assert zero_total.json()["error"]["code"] == "VALIDATION_ERROR"

    oversized_total = org.post(
        url,
        json={
            "submission_id": submission_id,
            "tickets": [{"ticket": "TK-A", "tests_passed": 1, "tests_total": 10_001}],
        },
    )
    assert oversized_total.status_code == 422, oversized_total.text
    assert oversized_total.json()["error"]["code"] == "VALIDATION_ERROR"

    oversized_list = org.post(
        url,
        json={
            "submission_id": submission_id,
            "tickets": [{"ticket": "TK-A", "tests_passed": 1, "tests_total": 2} for _ in range(33)],
        },
    )
    assert oversized_list.status_code == 422, oversized_list.text
    assert oversized_list.json()["error"]["code"] == "VALIDATION_ERROR"

    with app_session() as session:
        assert int(session.execute(text("SELECT count(*) FROM app.jobs")).scalar_one()) == 0
        assert (
            int(
                session.execute(
                    text("SELECT count(*) FROM app.submission_ticket_results WHERE submission_id = CAST(:s AS uuid)"),
                    {"s": submission_id},
                ).scalar_one()
            )
            == 0
        )


def test_malformed_queue_payloads_dead_letter_without_ledger(artifact_case):
    """Hand-forged queue payloads reaching _pay_artifact_test_results fail
    loudly (ValueError -> dead-letter): a ticket outside the stage's
    repair-ticket plan, and a crossed fraction. No ledger rows and no
    ticket-result rows are written."""
    case = artifact_case
    submission_id = _insert_artifact_submission(case)
    evaluator_level.evaluate_level_submission({"submission_id": submission_id})
    assert _claims(submission_id) == set(TICKET_POINTS)

    off_plan = {"submission_id": submission_id, "tickets": [{"ticket": "TK-NOPE", "tests_passed": 1, "tests_total": 2}]}
    with pytest.raises(ValueError, match="repair-ticket plan"):
        evaluator.apply_test_results(off_plan)

    crossed = {"submission_id": submission_id, "tickets": [{"ticket": "TK-A", "tests_passed": 3, "tests_total": 2}]}
    with pytest.raises(ValueError, match="invalid per-ticket test result"):
        evaluator.apply_test_results(crossed)

    assert _ledger(submission_id) == []
    with app_session() as session:
        assert (
            int(
                session.execute(
                    text("SELECT count(*) FROM app.submission_ticket_results WHERE submission_id = CAST(:s AS uuid)"),
                    {"s": submission_id},
                ).scalar_one()
            )
            == 0
        )
