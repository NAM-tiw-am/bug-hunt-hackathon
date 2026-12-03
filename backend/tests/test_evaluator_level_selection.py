"""AUD-022: the evaluator's level selection is server-owned.

The persisted level stage (kind + ordinal) is the ONLY source for which
ground-truth level the matcher searches. The old code fell back to
``payload_data['level_no']`` / job payload ``level_no`` when the stage was
not a level stage, so a forged or mutated payload could redirect candidate
selection (e.g. submit against the Level 3 stage while claiming Level 1
ground truth). The fallback is removed: a submission not attached to a valid
level stage fails closed with ValueError so the job dead-letters with a
clear message, and valid level stages keep using their own ordinal.

Manifest handling: reports are derived at runtime from
organizer/gt-manifest.json exactly like ``flow_helpers.gt_bug_report()``;
only ids, codes and totals are asserted - no manifest/GT content is printed.
"""

from __future__ import annotations

import json
import uuid

import pytest
from app.db import app_session
from app.security import canonical_payload_hash
from flow_helpers import TEAM1, gt_bug_report, gt_manifest
from sqlalchemy import text


def _level1_bug_code() -> str:
    """A level-1 award unit from the manifest (identifier only; never printed
    beyond the code, which is a participant-visible award unit id)."""
    for bug in gt_manifest()["bugs"]:
        if bug.get("level") == 1:
            return str(bug["code"])
    raise AssertionError("manifest carries no level-1 bug")


def _event_context() -> dict:
    with app_session() as session:
        row = (
            session.execute(
                text(
                    "SELECT t.id AS team_id, t.event_id AS event_id, e.tenant_id AS tenant_id, "
                    "tm.user_id AS author_id, st.id AS stage_id, st.ordinal AS stage_ordinal, "
                    "st.kind AS stage_kind, "
                    "(SELECT cv.id FROM app.challenge_versions cv "
                    " WHERE cv.event_id = t.event_id AND cv.slug = 'papyrus' LIMIT 1) AS challenge_version_id "
                    "FROM app.teams t JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.team_members tm ON tm.team_id = t.id "
                    "JOIN app.users u ON u.id = tm.user_id AND u.email = 'p1.team1@example.com' "
                    "JOIN app.stages st ON st.event_id = t.event_id AND st.kind = :kind AND st.ordinal = :n "
                    "WHERE t.name = 'Team Lambda' LIMIT 1"
                ),
                {"kind": "level", "n": 3},
            )
            .mappings()
            .one()
        )
    return {k: (str(v) if k.endswith("_id") or k == "challenge_version_id" else v) for k, v in dict(row).items()}


def _stage_id(event_id: str, kind: str, ordinal: int) -> str:
    with app_session() as session:
        return str(
            session.execute(
                text("SELECT id FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind = :k AND ordinal = :n"),
                {"e": event_id, "k": kind, "n": ordinal},
            ).scalar_one()
        )


def _insert_level_report(context: dict, payload: dict) -> str:
    """Insert a level_report submission attached to the context's stage, with
    an arbitrary (possibly forged) payload dict."""
    submission_id = str(uuid.uuid4())
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, "
                "author_id, kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:version AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), 'level_report', :idem, "
                "CAST(:payload AS jsonb), :ph, 'received', :receipt, 'Level selection fixture', now())"
            ),
            {
                "id": submission_id,
                "tenant": context["tenant_id"],
                "event": context["event_id"],
                "stage": context["stage_id"],
                "version": context["challenge_version_id"],
                "team": context["team_id"],
                "author": context["author_id"],
                "idem": f"selection-{submission_id}",
                "payload": json.dumps(payload),
                "ph": canonical_payload_hash(payload),
                "receipt": f"RC-{submission_id.replace('-', '')[:12].upper()}",
            },
        )
    return submission_id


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


def _claimed_units(submission_id: str) -> set[str]:
    with app_session() as session:
        return set(
            session.execute(
                text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalars()
        )


def _flag_outcomes(submission_id: str) -> list[str]:
    with app_session() as session:
        return list(
            session.execute(
                text("SELECT outcome FROM app.submission_flag_results WHERE submission_id = CAST(:id AS uuid)"),
                {"id": submission_id},
            ).scalars()
        )


def test_forged_payload_level_cannot_redirect_level_selection(seeded_db):
    """The report targets a Level 1 award unit but is attached to the Level 3
    stage, and BOTH the submission payload and the job payload claim
    ``level_no: 1``. Candidate selection must follow the stored stage ordinal
    (3): the Level 1 unit is not in the Level 3 candidate set, so nothing
    matches, nothing is claimed. The inverse control on the Level 1 stage
    proves the same report auto-accepts when the stored stage owns the
    choice."""
    code = _level1_bug_code()
    report = gt_bug_report(code)
    context = _event_context()

    # forged payload on the LEVEL 3 stage: payload + job both say level 1
    forged_payload = {"level_no": 1, "kind": "level_report", "flags": [report]}
    submission_id = _insert_level_report(context, forged_payload)
    from app import evaluator_level

    evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    row = _submission_row(submission_id)
    assert row["evaluation_state"] == "SCORED", row
    assert _claimed_units(submission_id) == set(), row
    assert "accept_full" not in _flag_outcomes(submission_id), row
    assert row["status"] != "matched_auto", row

    # control: the SAME report on the LEVEL 1 stage (payload forged to say
    # level 3) auto-accepts, because the stored stage ordinal (1) drives the
    # candidate search and the forged number is ignored.
    l1_context = dict(context)
    l1_context["stage_id"] = _stage_id(context["event_id"], "level", 1)
    control_payload = {"level_no": 3, "kind": "level_report", "flags": [report]}
    control_id = _insert_level_report(l1_context, control_payload)
    evaluator_level.evaluate_level_submission({"submission_id": control_id, "level_no": 3})

    control_row = _submission_row(control_id)
    assert control_row["status"] == "matched_auto", control_row
    assert control_row["evaluation_state"] == "SCORED", control_row
    assert _claimed_units(control_id) == {code}, control_row


def test_non_level_stage_fails_closed(seeded_db):
    """A level_report attached to the non-level main stage must fail closed:
    ValueError (dead-letter) with a clear message, no derived Level 1
    fallback, no evaluation state change."""
    context = _event_context()
    context["stage_id"] = _stage_id(context["event_id"], "main", 1)
    submission_id = _insert_level_report(
        context,
        {"level_no": 1, "kind": "level_report", "flags": [], "confirm_empty": True},
    )
    from app import evaluator_level

    with pytest.raises(ValueError, match="not attached to a level stage"):
        evaluator_level.evaluate_level_submission({"submission_id": submission_id, "level_no": 1})

    row = _submission_row(submission_id)
    assert row["evaluation_state"] == "RECEIVED", row
    assert _claimed_units(submission_id) == set()
    assert row["status"] == "received", row


def test_team_member_identity_is_untouched(seeded_db):
    """Guard for the fixture: the Team Lambda context used above exists with
    the seeded member set (keeps the AUD-022 tests honest if seed shapes
    drift)."""
    with app_session() as session:
        members = (
            session.execute(
                text(
                    "SELECT count(*) FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.users u ON u.id = tm.user_id WHERE t.name = 'Team Lambda' "
                    "AND u.email = ANY(:emails)"
                ),
                {"emails": list(TEAM1)},
            ).scalar_one()
        )
    assert members == len(TEAM1)
