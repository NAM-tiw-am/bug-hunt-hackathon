"""Evaluator handlers with synthetic ground truth and real persisted outcomes."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from app import evaluator, evaluator_level, security
from app.db import app_session
from app.db_gt import gt_session
from app.scoring import add_ledger_entry, claim_award_unit
from flow_helpers import gt_bug
from sqlalchemy import text


@pytest.fixture()
def evaluation_case(seeded_db):
    # AUD-022: level_report submissions must live on real level stages (the
    # evaluator no longer derives the level from the payload), so the case
    # stages are the seeded Level 1 / Level 2 stages; the challenge version
    # still comes from the main-stage assignment row (an event-wide record).
    with app_session() as session:
        case = (
            session.execute(
                text(
                    "SELECT t.id AS team_id, t.event_id, e.tenant_id, tm.user_id, "
                    "(SELECT st1.id FROM app.stages st1 WHERE st1.event_id = t.event_id "
                    " AND st1.kind = 'level' AND st1.ordinal = 1 LIMIT 1) AS stage_id, "
                    "(SELECT st2.id FROM app.stages st2 WHERE st2.event_id = t.event_id "
                    " AND st2.kind = 'level' AND st2.ordinal = 2 LIMIT 1) AS level2_stage_id, "
                    "(SELECT stm.id FROM app.stages stm WHERE stm.event_id = t.event_id "
                    " AND stm.kind = 'main' LIMIT 1) AS main_stage_id, "
                    "a.challenge_version_id FROM app.teams t JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.team_members tm ON tm.team_id = t.id JOIN app.users u ON u.id = tm.user_id "
                    "JOIN app.assignments a ON a.stage_id = (SELECT stm.id FROM app.stages stm "
                    " WHERE stm.event_id = t.event_id AND stm.kind = 'main' LIMIT 1) "
                    "WHERE u.email = 'p1.team1@example.com' LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
        reviewer_id = session.execute(text("SELECT id FROM app.users WHERE role = 'reviewer' LIMIT 1")).scalar_one()
        # release_feedback resolves the stage ceiling from the stage's
        # assignment rows; mirror the main-stage assignment onto the Level 1
        # stage so publish-time penalties/defaults behave exactly like the
        # four-level flow this suite models.
        session.execute(
            text(
                "INSERT INTO app.assignments (id, event_id, stage_id, challenge_version_id, team_id) "
                "VALUES (CAST(:id AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:version AS uuid), CAST(:team AS uuid))"
            ),
            {
                "id": str(uuid.uuid4()),
                "event": case["event_id"],
                "stage": case["stage_id"],
                "version": case["challenge_version_id"],
                "team": case["team_id"],
            },
        )
    return {**{key: str(value) for key, value in case.items()}, "reviewer_id": str(reviewer_id)}


def _level_case(ordinal: int) -> dict:
    """The evaluation case pinned to the event's level stage of the given
    ordinal (kind='level'), so the evaluator derives the level from the stage
    row (AUD-022). Assignments live on the main stage, so the challenge
    version join stays anchored there."""
    with app_session() as session:
        case = (
            session.execute(
                text(
                    "SELECT t.id AS team_id, t.event_id, e.tenant_id, tm.user_id, lst.id AS stage_id, "
                    "a.challenge_version_id FROM app.teams t JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.team_members tm ON tm.team_id = t.id JOIN app.users u ON u.id = tm.user_id "
                    "JOIN app.stages st ON st.event_id = t.event_id AND st.kind = 'main' "
                    "JOIN app.assignments a ON a.stage_id = st.id "
                    "JOIN app.stages lst ON lst.event_id = t.event_id AND lst.kind = 'level' AND lst.ordinal = :ordinal "
                    "WHERE u.email = 'p1.team1@example.com' LIMIT 1"
                ),
                {"ordinal": ordinal},
            )
            .mappings()
            .one()
        )
        reviewer_id = session.execute(text("SELECT id FROM app.users WHERE role = 'reviewer' LIMIT 1")).scalar_one()
    return {**{key: str(value) for key, value in case.items()}, "reviewer_id": str(reviewer_id)}


@pytest.fixture()
def level_case(seeded_db):
    return _level_case(1)


def _register_stage_version(case: dict) -> None:
    """Register the challenge version on the case's stage.

    The seed only assigns the challenge version to the main stage; stage-scoped
    release math (penalty cap, release defaults) resolves the version through
    app.assignments, so give a level stage the same registration the main
    stage has before exercising release handlers on it."""
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.assignments (id, event_id, stage_id, challenge_version_id) "
                "VALUES (CAST(:id AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), CAST(:version AS uuid))"
            ),
            {
                "id": str(uuid.uuid4()),
                "event": case["event_id"],
                "stage": case["stage_id"],
                "version": case["challenge_version_id"],
            },
        )


def _insert_bug(
    case: dict,
    *,
    points: float = 100,
    category: str = "logic",
    level: int | None = None,
    alias: str = "wrong row",
    file_path: str = "routes/notes.js",
) -> str:
    code = f"TEST-BUG-{uuid.uuid4().hex[:8]}"
    bug_id = uuid.uuid4()
    with gt_session() as session:
        session.execute(
            text(
                "INSERT INTO gt.gt_bugs "
                "(id, challenge_version_id, code, title, severity, category, points, root_cause_group, explanation, level) "
                "VALUES (CAST(:id AS uuid), CAST(:version AS uuid), :code, :title, 'high', :category, :points, "
                ":root_cause, 'Synthetic evaluator fixture.', :level)"
            ),
            {
                "id": str(bug_id),
                "version": case["challenge_version_id"],
                "code": code,
                "title": "Synthetic evaluator bug",
                "category": category,
                "points": points,
                "root_cause": f"root-{code}",
                "level": level,
            },
        )
        session.execute(
            text(
                "INSERT INTO gt.gt_aliases (id, bug_id, keyword, weight) "
                "VALUES (CAST(:id AS uuid), CAST(:bug AS uuid), :alias, 1.0)"
            ),
            {"id": str(uuid.uuid4()), "bug": str(bug_id), "alias": alias},
        )
        session.execute(
            text(
                "INSERT INTO gt.gt_locations (id, bug_id, file_path, line_start, line_end, is_primary) "
                "VALUES (CAST(:id AS uuid), CAST(:bug AS uuid), :fp, 10, 12, true)"
            ),
            {"id": str(uuid.uuid4()), "bug": str(bug_id), "fp": file_path},
        )
    return code


def _insert_flag(case: dict, *, max_awards: int = 99) -> tuple[str, str, str]:
    flag_key = f"TEST-FLAG-{uuid.uuid4().hex[:8]}"
    code = f"FLAG{{synthetic_{uuid.uuid4().hex}}}"
    flag_id = str(uuid.uuid4())
    with gt_session() as session:
        session.execute(
            text(
                "INSERT INTO gt.gt_flags "
                "(id, challenge_version_id, flag_key, code_hash, points, max_awards) "
                "VALUES (CAST(:id AS uuid), CAST(:version AS uuid), :key, :hash, 40, :max_awards)"
            ),
            {
                "id": flag_id,
                "version": case["challenge_version_id"],
                "key": flag_key,
                "hash": security.flag_code_hash(code),
                "max_awards": max_awards,
            },
        )
    return flag_key, code, flag_id


def _insert_submission(
    case: dict,
    kind: str,
    payload: dict,
    *,
    flag_code: str | None = None,
    team_id: str | None = None,
    user_id: str | None = None,
) -> str:
    submission_id = uuid.uuid4()
    team_id = team_id or case["team_id"]
    user_id = user_id or case["user_id"]
    # AUD-022: level_report submissions are attached to the level stage their
    # payload claims (level 2 fixtures go to the Level 2 stage), so the
    # evaluator's server-owned stage ordinal matches the test intent. The
    # ordinal-parameterized _level_case already pins case["stage_id"] to the
    # requested level stage, so it falls back to it when the case carries no
    # explicit level2_stage_id.
    stage_id = case["stage_id"]
    if kind == "level_report" and int(payload.get("level_no") or 1) == 2:
        stage_id = case.get("level2_stage_id") or case["stage_id"]
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                "idempotency_key, payload, payload_hash, status, receipt_code, title, flag_code, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:version AS uuid), CAST(:team AS uuid), CAST(:user AS uuid), :kind, :idem, "
                "CAST(:payload AS jsonb), :payload_hash, 'received', :receipt, 'Synthetic submission', :flag, now())"
            ),
            {
                "id": str(submission_id),
                "tenant": case["tenant_id"],
                "event": case["event_id"],
                "stage": stage_id,
                "version": case["challenge_version_id"],
                "team": team_id,
                "user": user_id,
                "kind": kind,
                "idem": f"synthetic-{submission_id}",
                "payload": json.dumps(payload),
                "payload_hash": security.canonical_payload_hash(payload),
                "receipt": f"T{submission_id.hex[:12]}",
                "flag": flag_code,
            },
        )
    return str(submission_id)


def _submission_row(submission_id: str) -> dict:
    with app_session() as session:
        return dict(
            session.execute(
                text(
                    "SELECT status, matched_bug_code, feedback_released FROM app.submissions WHERE id = CAST(:id AS uuid)"
                ),
                {"id": submission_id},
            )
            .mappings()
            .one()
        )


def _ledger(submission_id: str) -> list[dict]:
    with app_session() as session:
        rows = (
            session.execute(
                text(
                    "SELECT component, kind, points, reason_code, award_unit_id, note "
                    "FROM app.score_ledger_entries WHERE submission_id = CAST(:id AS uuid) ORDER BY component"
                ),
                {"id": submission_id},
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _jobs() -> list[dict]:
    with app_session() as session:
        rows = session.execute(text("SELECT kind, payload, status FROM app.jobs ORDER BY kind")).mappings().all()
    return [dict(row) for row in rows]


def test_invalid_flag_is_rejected_without_claim_ledger_or_job(evaluation_case):
    submission_id = _insert_submission(
        evaluation_case,
        "ctf_flag",
        {},
        flag_code=f"FLAG{{invalid_{uuid.uuid4().hex}}}",
    )

    evaluator.verify_flag({"submission_id": submission_id})

    assert _submission_row(submission_id) == {
        "status": "rejected_auto",
        "matched_bug_code": None,
        "feedback_released": False,
    }
    assert _ledger(submission_id) == []
    assert _jobs() == []
    with app_session() as session:
        assert (
            session.execute(
                text("SELECT count(*) FROM app.award_claims WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalar_one()
            == 0
        )


def test_flag_max_awards_allows_one_sequential_team_and_marks_the_other_duplicate(evaluation_case):
    flag_key, code, flag_id = _insert_flag(evaluation_case, max_awards=1)
    with app_session() as session:
        other = (
            session.execute(
                text(
                    "SELECT t.id AS team_id, tm.user_id FROM app.teams t "
                    "JOIN app.team_members tm ON tm.team_id = t.id JOIN app.users u ON u.id = tm.user_id "
                    "WHERE u.email = 'p1.team2@example.com'"
                )
            )
            .mappings()
            .one()
        )
    first = _insert_submission(evaluation_case, "ctf_flag", {}, flag_code=code)
    second = _insert_submission(
        evaluation_case,
        "ctf_flag",
        {},
        flag_code=code,
        team_id=str(other["team_id"]),
        user_id=str(other["user_id"]),
    )

    evaluator.verify_flag({"submission_id": first})
    evaluator.verify_flag({"submission_id": second})

    assert _submission_row(first)["status"] == "matched_auto"
    assert _submission_row(first)["matched_bug_code"] == flag_key
    assert _submission_row(second)["status"] == "duplicate"
    assert _submission_row(second)["matched_bug_code"] is None
    assert _ledger(second) == []
    assert _ledger(first)[0]["component"] == "ctf_bonus"
    assert float(_ledger(first)[0]["points"]) == 40.0
    with app_session() as session:
        claims = session.execute(
            text("SELECT submission_id FROM app.award_claims WHERE award_unit_id = :key"), {"key": flag_id}
        ).all()
    assert len(claims) == 1
    assert str(claims[0][0]) == first


def test_second_team_submission_for_same_flag_does_not_duplicate_team_award(evaluation_case):
    _flag_key, code, flag_id = _insert_flag(evaluation_case, max_awards=99)
    first = _insert_submission(evaluation_case, "ctf_flag", {}, flag_code=code)
    second = _insert_submission(evaluation_case, "ctf_flag", {}, flag_code=code)

    evaluator.verify_flag({"submission_id": first})
    evaluator.verify_flag({"submission_id": second})

    assert _submission_row(first)["status"] == "matched_auto"
    assert _submission_row(second)["status"] == "duplicate"
    assert len(_ledger(first)) == 1
    assert _ledger(second) == []
    with app_session() as session:
        assert (
            session.execute(
                text(
                    "SELECT count(*) FROM app.award_claims WHERE team_id = CAST(:team AS uuid) AND award_unit_id = :key"
                ),
                {"team": evaluation_case["team_id"], "key": flag_id},
            ).scalar_one()
            == 1
        )


def test_ctf_evaluation_only_enqueues_verification(evaluation_case):
    submission_id = _insert_submission(evaluation_case, "ctf_flag", {}, flag_code="FLAG{not_checked_here}")

    evaluator.evaluate_submission({"submission_id": submission_id})

    assert _submission_row(submission_id)["status"] == "received"
    assert _ledger(submission_id) == []
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "verify_flag"
    assert jobs[0]["payload"] == {"submission_id": submission_id}
    assert jobs[0]["status"] == "queued"


@pytest.mark.parametrize(("decision", "expected_points"), [("accept_full", 21.0), ("accept_partial", 10.5)])
def test_review_outcome_scores_once_across_sequential_delivery(evaluation_case, decision, expected_points):
    bug_code = _insert_bug(evaluation_case)
    submission_id = _insert_submission(evaluation_case, "bug_report", {"file_path": "routes/notes.js"})
    review_id = uuid.uuid4()
    with app_session() as session:
        assert claim_award_unit(
            session,
            event_id=evaluation_case["event_id"],
            stage_id=evaluation_case["stage_id"],
            team_id=evaluation_case["team_id"],
            award_unit_id=bug_code,
            submission_id=submission_id,
        )
        session.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), CAST(:reviewer AS uuid), "
                ":decision, CAST(:rubric AS jsonb), 0.70)"
            ),
            {
                "id": str(review_id),
                "submission": submission_id,
                "reviewer": evaluation_case["reviewer_id"],
                "decision": decision,
                "rubric": json.dumps({"code_quality": 1.0, "root_cause": 0.5}),
            },
        )

    payload = {"submission_id": submission_id, "review_id": str(review_id), "decision": decision}
    evaluator.apply_review_outcome(payload)
    evaluator.apply_review_outcome(payload)

    assert _submission_row(submission_id)["status"] == "decided"
    entries = _ledger(submission_id)
    assert len(entries) == 1
    assert entries[0]["component"] == "code_review"
    assert entries[0]["kind"] == "award"
    assert float(entries[0]["points"]) == expected_points
    assert entries[0]["reason_code"] == decision.upper()
    assert entries[0]["award_unit_id"] == bug_code


def test_bug_report_unplanned_valid_still_scores_synthetic_unit(evaluation_case):
    """Legacy bug_report behavior (REM-012) is untouched: unplanned_valid
    pays code_review + evidence_report once on the synthetic severity-based
    unit, terminalizes the submission and its review item, and duplicate
    delivery adds no rows."""
    submission_id = _insert_submission(evaluation_case, "bug_report", {"claimed_severity": "high"})
    evaluator.create_review_item({"submission_id": submission_id, "priority": 5, "reason": "borderline"})
    review_id = uuid.uuid4()
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), CAST(:reviewer AS uuid), "
                "'unplanned_valid', CAST(:rubric AS jsonb), 0.0)"
            ),
            {
                "id": str(review_id),
                "submission": submission_id,
                "reviewer": evaluation_case["reviewer_id"],
                "rubric": json.dumps({"code_quality": 1.0, "root_cause": 0.5, "evidence": 0.8}),
            },
        )

    payload = {"submission_id": submission_id, "review_id": str(review_id), "decision": "unplanned_valid"}
    evaluator.apply_review_outcome(payload)
    evaluator.apply_review_outcome(payload)

    assert _submission_row(submission_id)["status"] == "decided"
    entries = _ledger(submission_id)
    by_component = {e["component"]: e for e in entries}
    assert set(by_component) == {"code_review", "evidence_report"}, entries
    assert by_component["code_review"]["reason_code"] == "UNPLANNED_VALID"
    assert by_component["code_review"]["kind"] == "award"
    # high severity = 30 base points: review_quality max(0.4 + 0.3, 0.5) = 0.7,
    # evidence_quality 0.8 -> code_review 30*0.3*0.7, evidence 30*0.2*0.8
    assert float(by_component["code_review"]["points"]) == 6.3
    assert float(by_component["evidence_report"]["points"]) == 4.8
    unit_id = by_component["code_review"]["award_unit_id"]
    assert unit_id.startswith("unplanned:")
    with app_session() as session:
        claims = (
            session.execute(
                text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            )
            .scalars()
            .all()
        )
        item_status = (
            session.execute(
                text("SELECT status FROM app.review_items WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            )
            .scalars()
            .all()
        )
    assert claims == [unit_id]
    assert item_status == ["decided"]


def test_persisted_rejection_overrides_queue_payload_and_remains_invalid(evaluation_case):
    submission_id = _insert_submission(evaluation_case, "bug_report", {})
    review_id = uuid.uuid4()
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), CAST(:reviewer AS uuid), "
                "'reject_invalid', '{}', 0)"
            ),
            {"id": str(review_id), "submission": submission_id, "reviewer": evaluation_case["reviewer_id"]},
        )

    evaluator.apply_review_outcome(
        {"submission_id": submission_id, "review_id": str(review_id), "decision": "accept_full"}
    )

    assert _submission_row(submission_id)["status"] == "rejected_auto"
    assert _ledger(submission_id) == []


def test_review_and_test_results_score_every_claimed_unit(level_case):
    logic_bug = _insert_bug(level_case, category="logic")
    data_bug = _insert_bug(level_case, category="data_handling")
    submission_id = _insert_submission(
        level_case,
        "level_report",
        {
            "level_no": 1,
            "flags": [_level_flag(category="logic"), _level_flag(category="data_handling")],
        },
    )
    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})
    review_id = uuid.uuid4()
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), CAST(:reviewer AS uuid), "
                "'accept_full', CAST(:rubric AS jsonb), 1.0)"
            ),
            {
                "id": str(review_id),
                "submission": submission_id,
                "reviewer": level_case["reviewer_id"],
                "rubric": json.dumps({"code_quality": 1.0, "root_cause": 1.0}),
            },
        )

    evaluator.apply_review_outcome(
        {"submission_id": submission_id, "review_id": str(review_id), "decision": "accept_full"}
    )
    evaluator.apply_test_results({"submission_id": submission_id, "tests_passed": 1, "tests_total": 1})

    entries = _ledger(submission_id)
    assert {row["award_unit_id"] for row in entries if row["component"] == "evidence_report"} == {
        logic_bug,
        data_bug,
    }
    assert len([row for row in entries if row["component"] == "code_review"]) == 2
    assert len([row for row in entries if row["component"] == "functional_test"]) == 2
    assert sum(float(row["points"]) for row in entries) == 200.0


def test_functional_test_results_score_once_and_preserve_submission_verdict(evaluation_case):
    bug_code = _insert_bug(evaluation_case)
    submission_id = _insert_submission(evaluation_case, "bug_report", {})
    with app_session() as session:
        assert claim_award_unit(
            session,
            event_id=evaluation_case["event_id"],
            stage_id=evaluation_case["stage_id"],
            team_id=evaluation_case["team_id"],
            award_unit_id=bug_code,
            submission_id=submission_id,
        )

    payload = {"submission_id": submission_id, "tests_passed": 3, "tests_total": 4}
    evaluator.apply_test_results(payload)
    evaluator.apply_test_results(payload)

    assert _submission_row(submission_id)["status"] == "received"
    entries = _ledger(submission_id)
    assert len(entries) == 1
    assert entries[0]["component"] == "functional_test"
    assert float(entries[0]["points"]) == 37.5
    assert entries[0]["reason_code"] == "TEST_RESULTS"
    assert entries[0]["note"] == "passed 3/4"


def test_functional_test_results_without_claim_leave_no_partial_state(evaluation_case):
    submission_id = _insert_submission(evaluation_case, "bug_report", {})

    evaluator.apply_test_results({"submission_id": submission_id, "tests_passed": 1, "tests_total": 1})

    assert _submission_row(submission_id)["status"] == "received"
    assert _ledger(submission_id) == []


def test_review_item_creation_is_idempotent_for_sequential_jobs(evaluation_case):
    submission_id = _insert_submission(evaluation_case, "bug_report", {})

    evaluator.create_review_item({"submission_id": submission_id, "priority": 7, "reason": "first"})
    evaluator.create_review_item({"submission_id": submission_id, "priority": 2, "reason": "second"})

    with app_session() as session:
        items = (
            session.execute(
                text("SELECT priority, reason, status FROM app.review_items WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            )
            .mappings()
            .all()
        )
    assert len(items) == 1
    assert items[0]["priority"] == 7
    assert items[0]["reason"] == "first"
    assert items[0]["status"] == "open"


def _level_flag(*, category: str = "logic", file_path: str = "routes/notes.js", alias_free: bool = False) -> dict:
    return {
        "title": "Synthetic level report",
        "category": category,
        # alias_free avoids the fixture alias ("wrong row") so alias evidence
        # stays at 0 and the decision is driven by location and category only.
        "description": (
            "The request writes through an identifier that belongs to a different record "
            "and the statement is assembled without any parameter binding."
            if alias_free
            else "The wrong row identifier is passed to the query."
        ),
        "evidence": "The request updated a different note.",
        "locations": [{"file_path": file_path, "line_start": 10, "line_end": 12}],
    }


def test_level_full_match_persists_one_claim_evidence_entry_and_review_job(level_case):
    bug_code = _insert_bug(level_case)
    submission_id = _insert_submission(
        level_case,
        "level_report",
        {"level_no": 1, "flags": [_level_flag()]},
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    assert _submission_row(submission_id)["status"] == "matched_auto"
    entries = _ledger(submission_id)
    assert len(entries) == 1
    assert entries[0]["component"] == "evidence_report"
    assert float(entries[0]["points"]) == 20.0
    assert entries[0]["award_unit_id"] == bug_code
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "create_review_item"
    assert jobs[0]["payload"]["reason"] == "auto_accept_confirm"


def test_level_duplicate_submission_stays_duplicate_without_another_award(level_case):
    bug_code = _insert_bug(level_case)
    payload = {"level_no": 1, "flags": [_level_flag()]}
    first = _insert_submission(level_case, "level_report", payload)
    second = _insert_submission(level_case, "level_report", payload)

    evaluator_level.evaluate_level_submission({"submission_id": first, "level_no": 1})
    evaluator_level.evaluate_level_submission({"submission_id": second, "level_no": 1})

    assert _submission_row(first)["status"] == "matched_auto"
    assert _submission_row(second)["status"] == "duplicate"
    assert _ledger(second) == []
    with app_session() as session:
        claims = session.execute(
            text("SELECT count(*) FROM app.award_claims WHERE award_unit_id = :bug"), {"bug": bug_code}
        ).scalar_one()
    assert claims == 1


def test_level_partial_match_routes_to_confirmation_without_scoring(level_case):
    """Location-aligned, category outside the family, no alias evidence:
    decide() routes it for confirmation (accept_partial branch) and nothing
    scores before a reviewer confirms."""
    _insert_bug(level_case, category="data_handling")
    submission_id = _insert_submission(
        level_case,
        "level_report",
        {"level_no": 1, "flags": [_level_flag(category="injection", alias_free=True)]},
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    assert _submission_row(submission_id)["status"] == "needs_review"
    assert _ledger(submission_id) == []
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "create_review_item"
    assert jobs[0]["payload"]["reason"] == "level1_accept_partial"


def test_level_same_family_match_routes_to_review_without_scoring(level_case):
    """Location-aligned, category in the same taxonomy family (error_handling
    family includes logic, so C=0.6), still no alias evidence: borderline
    match routed to human review, never scored."""
    _insert_bug(level_case)
    submission_id = _insert_submission(
        level_case,
        "level_report",
        {"level_no": 1, "flags": [_level_flag(category="error_handling", alias_free=True)]},
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    assert _submission_row(submission_id)["status"] == "needs_review"
    assert _ledger(submission_id) == []
    jobs = _jobs()
    assert len(jobs) == 1
    assert jobs[0]["payload"]["reason"] == "level1_needs_review"


def test_level2_decoy_site_report_cannot_auto_accept_the_chain(seeded_db):
    """The coverage gate is the anti-symptom mechanism: a one-location report
    at a Level 2 unit's breadcrumb site with alias-bearing text must never
    auto-accept the full chain award (expansion spec 5.1)."""
    case = _level_case(2)
    manifest_bug = gt_bug("BUG-16")
    decoy = next(loc for loc in manifest_bug["locations"] if not loc["primary"])
    submission_id = _insert_submission(
        case,
        "level_report",
        {
            "level_no": 2,
            "flags": [
                {
                    "title": "Digest worker skips rows",
                    "category": manifest_bug["category"],
                    "description": "The digest worker should skip outbox rows that have no recipient instead of choking on them.",
                    "evidence": "The worker log names the outbox row and the digest stays empty.",
                    "locations": [
                        {
                            "file_path": decoy["file_path"],
                            "line_start": decoy["line_start"],
                            "line_end": decoy["line_end"],
                        }
                    ],
                }
            ],
        },
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 2})

    assert _submission_row(submission_id)["status"] == "needs_review", _submission_row(submission_id)
    assert _ledger(submission_id) == []


def test_level_invalid_report_is_rejected_without_review_or_score(level_case):
    _insert_bug(level_case)
    submission_id = _insert_submission(
        level_case,
        "level_report",
        {"level_no": 1, "flags": [_level_flag(file_path="")]},
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    assert _submission_row(submission_id)["status"] == "rejected_auto"
    assert _ledger(submission_id) == []
    assert _jobs() == []


def test_forged_payload_level_no_cannot_override_stage_level(level_case):
    """AUD-022: the ground-truth level searched by the evaluator follows the
    server-owned stage row only. The submission payload forges level_no=2 and
    the job payload forges level_no=3, both distinct from the stage's level 1:
    the level-1 control flag still claims the level-1 bug, and the flag
    crafted for the level-2 bug matches nothing (the level-2 unit is not in
    the candidate set)."""
    l1_code = _insert_bug(level_case, level=1)
    l2_code = _insert_bug(
        level_case,
        level=2,
        alias="skips outbox rows",
        file_path="routes/digest.js",
    )
    forged_flag = {
        "title": "Forged level-2 report",
        "category": "logic",
        # Crafted for the level-2 unit (alias + location): it would auto-accept
        # if a payload level were believed; at level 1 it matches nothing.
        "description": "skips outbox rows",
        "evidence": "",
        "locations": [{"file_path": "routes/digest.js", "line_start": 10, "line_end": 12}],
    }
    submission_id = _insert_submission(
        level_case,
        "level_report",
        {"level_no": 2, "flags": [forged_flag, _level_flag()]},
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 3})

    assert _submission_row(submission_id)["status"] == "matched_auto"
    with app_session() as session:
        flag_rows = (
            session.execute(
                text(
                    "SELECT flag_index, outcome, matched_bug_code FROM app.submission_flag_results "
                    "WHERE submission_id = CAST(:id AS uuid) ORDER BY flag_index"
                ),
                {"id": submission_id},
            )
            .mappings()
            .all()
        )
        claimed = (
            session.execute(
                text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            )
            .scalars()
            .all()
        )
    assert [row["outcome"] for row in flag_rows] == ["reject_invalid", "accept_full"]
    assert [row["matched_bug_code"] for row in flag_rows] == [None, l1_code]
    assert set(claimed) == {l1_code}
    assert [row["award_unit_id"] for row in _ledger(submission_id) if row["component"] == "evidence_report"] == [
        l1_code
    ]
    with app_session() as session:
        assert (
            session.execute(
                text("SELECT count(*) FROM app.award_claims WHERE award_unit_id = :code"), {"code": l2_code}
            ).scalar_one()
            == 0
        )
        assert (
            session.execute(
                text("SELECT count(*) FROM app.score_ledger_entries WHERE award_unit_id = :code"), {"code": l2_code}
            ).scalar_one()
            == 0
        )


def test_level_submission_on_non_level_stage_fails_closed(evaluation_case):
    """AUD-022: a level_report attached to a non-level stage is a data
    integrity failure. The handler must fail closed (the job retries, then
    dead-letters) and leave no partial state: the EVALUATING transition rolls
    back with the transaction."""
    case = {**evaluation_case, "stage_id": evaluation_case["main_stage_id"]}
    submission_id = _insert_submission(
        case,
        "level_report",
        {"level_no": 1, "flags": [_level_flag()]},
    )

    with pytest.raises(ValueError, match="refusing to derive a level from payload data"):
        evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    with app_session() as session:
        state = (
            session.execute(
                text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:id AS uuid)"),
                {"id": submission_id},
            )
            .mappings()
            .one()
        )
        assert state["status"] == "received"
        assert state["evaluation_state"] == "RECEIVED"
        assert (
            session.execute(
                text("SELECT count(*) FROM app.submission_flag_results WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalar_one()
            == 0
        )
        assert (
            session.execute(
                text("SELECT count(*) FROM app.score_ledger_entries WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalar_one()
            == 0
        )
        assert (
            session.execute(
                text("SELECT count(*) FROM app.review_items WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalar_one()
            == 0
        )
        assert (
            session.execute(
                text("SELECT count(*) FROM app.award_claims WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalar_one()
            == 0
        )
    assert _jobs() == []


def test_level_artifact_opens_only_one_review_item_across_sequential_delivery(evaluation_case):
    submission_id = _insert_submission(
        evaluation_case,
        "level_artifact",
        {"level_no": 3, "empty": True, "auto": False},
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 3})
    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 3})

    assert _submission_row(submission_id)["status"] == "received"
    assert _ledger(submission_id) == []
    assert _jobs() == []
    with app_session() as session:
        items = (
            session.execute(
                text("SELECT priority, reason, status FROM app.review_items WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            )
            .mappings()
            .all()
        )
    assert len(items) == 1
    assert items[0]["priority"] == 3
    assert items[0]["reason"] == "level_artifact"
    assert items[0]["status"] == "open"


@pytest.mark.parametrize("released_status", ["released", "final"])
def test_release_scores_once_keeps_feedback_hidden_until_release_and_populates_points(level_case, released_status):
    _insert_bug(level_case, points=100)
    accepted = _insert_submission(
        level_case,
        "level_report",
        {"level_no": 1, "flags": [_level_flag()]},
    )
    evaluator_level.evaluate_level_submission({"submission_id": accepted, "level_no": 1})
    rejected = _insert_submission(level_case, "bug_report", {})
    with app_session() as session:
        session.execute(
            text("UPDATE app.submissions SET status = 'rejected_auto' WHERE id = CAST(:id AS uuid)"),
            {"id": rejected},
        )
        session.execute(
            text("UPDATE app.stages SET status = 'evaluating' WHERE id = CAST(:id AS uuid)"),
            {"id": level_case["stage_id"]},
        )
    _register_stage_version(level_case)

    evaluator.release_feedback({"stage_id": level_case["stage_id"], "publish": False})

    assert _submission_row(accepted)["feedback_released"] is False
    assert _submission_row(rejected)["feedback_released"] is False
    assert len([row for row in _ledger(accepted) if row["component"] == "code_review"]) == 0
    with app_session() as session:
        penalties = session.execute(
            text(
                "SELECT count(*) FROM app.score_ledger_entries WHERE stage_id = CAST(:stage AS uuid) "
                "AND reason_code = 'INVALID_REPORT_PENALTY'"
            ),
            {"stage": level_case["stage_id"]},
        ).scalar_one()
        session.execute(
            text("UPDATE app.stages SET status = :status WHERE id = CAST(:id AS uuid)"),
            {"status": released_status, "id": level_case["stage_id"]},
        )
    assert penalties == 0

    evaluator.release_feedback({"stage_id": level_case["stage_id"], "publish": True})

    assert _submission_row(accepted)["feedback_released"] is True
    assert _submission_row(rejected)["feedback_released"] is True
    assert len([row for row in _ledger(accepted) if row["component"] == "code_review"]) == 1
    with app_session() as session:
        penalties = session.execute(
            text(
                "SELECT count(*) FROM app.score_ledger_entries WHERE stage_id = CAST(:stage AS uuid) "
                "AND reason_code = 'INVALID_REPORT_PENALTY'"
            ),
            {"stage": level_case["stage_id"]},
        ).scalar_one()
        points = (
            session.execute(
                text(
                    "SELECT id, points_visible FROM app.submissions WHERE id IN (CAST(:accepted AS uuid), CAST(:rejected AS uuid))"
                ),
                {"accepted": accepted, "rejected": rejected},
            )
            .mappings()
            .all()
        )
    assert penalties == 1
    assert {str(row["id"]): float(row["points_visible"]) for row in points} == {accepted: 44.0, rejected: 0.0}


def test_leaderboard_refresh_finalizes_release_before_taking_snapshot(level_case):
    _insert_bug(level_case, points=100)
    accepted = _insert_submission(
        level_case,
        "level_report",
        {"level_no": 1, "flags": [_level_flag()]},
    )
    evaluator_level.evaluate_level_submission({"submission_id": accepted, "level_no": 1})
    rejected = _insert_submission(level_case, "bug_report", {})
    with app_session() as session:
        session.execute(
            text("UPDATE app.submissions SET status = 'rejected_auto' WHERE id = CAST(:id AS uuid)"),
            {"id": rejected},
        )
        session.execute(
            text("UPDATE app.stages SET status = 'released', results_published_at = NULL WHERE id = CAST(:id AS uuid)"),
            {"id": level_case["stage_id"]},
        )
    _register_stage_version(level_case)

    # Snapshot refresh is not allowed to finalize scores or publish an unpublished stage.
    evaluator.refresh_leaderboard({"stage_id": level_case["stage_id"], "visibility": "public"})
    assert _submission_row(accepted)["feedback_released"] is False
    with app_session() as session:
        assert (
            session.execute(
                text("SELECT count(*) FROM app.leaderboard_snapshots WHERE stage_id = CAST(:stage AS uuid)"),
                {"stage": level_case["stage_id"]},
            ).scalar_one()
            == 0
        )

    evaluator.release_feedback({"stage_id": level_case["stage_id"], "publish": True})
    evaluator.refresh_leaderboard({"stage_id": level_case["stage_id"], "visibility": "public"})

    assert _submission_row(accepted)["feedback_released"] is True
    assert len([row for row in _ledger(accepted) if row["component"] == "code_review"]) == 1
    with app_session() as session:
        snapshot = session.execute(
            text(
                "SELECT payload FROM app.leaderboard_snapshots WHERE stage_id = CAST(:stage AS uuid) "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"stage": level_case["stage_id"]},
        ).scalar_one()
        penalty_count = session.execute(
            text(
                "SELECT count(*) FROM app.score_ledger_entries WHERE stage_id = CAST(:stage AS uuid) "
                "AND reason_code = 'INVALID_REPORT_PENALTY'"
            ),
            {"stage": level_case["stage_id"]},
        ).scalar_one()
    row = next(row for row in snapshot["rows"] if row["team_id"] == level_case["team_id"])
    assert row["score"] == 41.5
    assert penalty_count == 1


def test_award_ledger_deduplicates_a_repeated_unit(evaluation_case):
    bug_code = _insert_bug(evaluation_case)
    submission_id = _insert_submission(evaluation_case, "bug_report", {})
    with app_session() as session:
        assert claim_award_unit(
            session,
            event_id=evaluation_case["event_id"],
            stage_id=evaluation_case["stage_id"],
            team_id=evaluation_case["team_id"],
            award_unit_id=bug_code,
            submission_id=submission_id,
        )
        first = add_ledger_entry(
            session,
            tenant_id=evaluation_case["tenant_id"],
            event_id=evaluation_case["event_id"],
            stage_id=evaluation_case["stage_id"],
            team_id=evaluation_case["team_id"],
            submission_id=submission_id,
            award_unit_id=bug_code,
            component="functional_test",
            kind="award",
            points=50.0,
            reason_code="TEST_RESULTS",
            dedupe_award=True,
        )
        duplicate = add_ledger_entry(
            session,
            tenant_id=evaluation_case["tenant_id"],
            event_id=evaluation_case["event_id"],
            stage_id=evaluation_case["stage_id"],
            team_id=evaluation_case["team_id"],
            submission_id=submission_id,
            award_unit_id=bug_code,
            component="functional_test",
            kind="award",
            points=50.0,
            reason_code="TEST_RESULTS",
            dedupe_award=True,
        )

    assert first is not None
    assert duplicate is None
    assert len([row for row in _ledger(submission_id) if row["component"] == "functional_test"]) == 1


def test_concurrent_test_result_delivery_scores_one_award(evaluation_case, monkeypatch):
    bug_code = _insert_bug(evaluation_case)
    submission_id = _insert_submission(evaluation_case, "bug_report", {})
    with app_session() as session:
        assert claim_award_unit(
            session,
            event_id=evaluation_case["event_id"],
            stage_id=evaluation_case["stage_id"],
            team_id=evaluation_case["team_id"],
            award_unit_id=bug_code,
            submission_id=submission_id,
        )

    original_add = evaluator.add_ledger_entry
    barrier = Barrier(2)

    def synchronized_add(*args, **kwargs):
        barrier.wait(timeout=10)
        return original_add(*args, **kwargs)

    monkeypatch.setattr(evaluator, "add_ledger_entry", synchronized_add)
    payload = {"submission_id": submission_id, "tests_passed": 1, "tests_total": 1}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(evaluator.apply_test_results, payload) for _ in range(2)]
        for future in futures:
            future.result(timeout=10)

    entries = [row for row in _ledger(submission_id) if row["component"] == "functional_test"]
    assert len(entries) == 1
    assert float(entries[0]["points"]) == 50.0


def test_evaluate_level_submission_unsupported_kind_leaves_state_untouched(seeded_db, evaluation_case):
    """For kinds other than level_artifact/level_report, evaluation_state must
    not be changed to EVALUATING (it must keep its previous value).
    """
    submission_id = _insert_submission(
        evaluation_case,
        "ctf_flag",
        {"level_no": 1, "flags": []},
    )

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    with app_session() as session:
        state = session.execute(
            text("SELECT evaluation_state FROM app.submissions WHERE id = CAST(:sid AS uuid)"),
            {"sid": submission_id},
        ).scalar_one()
    assert state == "RECEIVED"
