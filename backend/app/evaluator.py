"""Evaluation job handlers (spec 10.5, 13.x).

The evaluator is the only component that reads ground truth (gt schema, via
gt_session). Handlers are idempotent: award claims are guarded by the database
unique constraint, and component entries are checked before insert. Every
decision path records its feature values for replayability (DAT-05).

Score components per award unit (weights frozen in event config):
  functional_test  - organizer-recorded hidden-test results (ADR-019)
  code_review      - reviewer rubric score
  evidence_report  - deterministic alias-evidence quality from the match
  ctf_bonus        - verified flags, capped per stage config
"""

from __future__ import annotations

import json

from sqlalchemy import text

from . import jobs
from .audit import audit_write

# REM-002 Wave 1: gt_session lives in app.db_gt (the gt import allowlist in
# tests/test_process_isolation.py pins the files that may touch it).
from .db import app_session
from .db_gt import gt_session
from .errors import ApiError
from .matching import GtBugView, GtLocation, decide
from .review_decisions import REVIEW_DECISION_OUTCOMES, REVIEW_ITEM_DECIDED_STATUS, requeues_second_review
from .scoring import (
    DEFAULT_COMPONENT_WEIGHTS,
    add_ledger_entry,
    build_leaderboard,
    claim_award_unit,
    compute_award_points,
    save_snapshot,
)


def _rubric_review_quality(rubric: dict) -> float:
    """Raw rubric review quality (decision packet Q2, provisional): code_quality
    x 0.4 + root_cause x 0.6. Callers apply their own floors/penalties on top;
    hoisted so a ratification change to the two axes is one edit."""
    return float(rubric.get("code_quality", 0)) * 0.4 + float(rubric.get("root_cause", 0)) * 0.6


def _submission(session, submission_id: str):
    return (
        session.execute(
            text(
                "SELECT s.id, s.kind, s.payload, s.status, s.stage_id, s.event_id, s.team_id, s.author_id, "
                "s.challenge_version_id, s.flag_code, s.received_at, e.tenant_id, st.config AS stage_config, "
                "st.rule_set_hash, st.kind AS stage_kind, st.ordinal AS stage_ordinal, "
                "e.config AS event_config "
                "FROM app.submissions s JOIN app.stages st ON st.id = s.stage_id "
                "JOIN app.events e ON e.id = s.event_id WHERE s.id = CAST(:sid AS uuid)"
            ),
            {"sid": submission_id},
        )
        .mappings()
        .first()
    )


def _candidates_for_version(gt_session_, challenge_version_id: str) -> list[GtBugView]:
    rows = (
        gt_session_.execute(
            text(
                "SELECT b.id, b.code, b.points, b.category, b.severity, b.root_cause_group, "
                "coalesce(al.keywords, '{}') AS aliases, coalesce(loc.locations, '{}') AS locations "
                "FROM gt.gt_bugs b "
                "LEFT JOIN (SELECT bug_id, json_agg(json_build_object('keyword', keyword, 'weight', weight)) AS keywords "
                "           FROM gt.gt_aliases GROUP BY bug_id) al ON al.bug_id = b.id "
                "LEFT JOIN (SELECT bug_id, json_agg(json_build_object('file_path', file_path, 'line_start', line_start, "
                "           'line_end', line_end, 'is_primary', is_primary)) AS locations "
                "           FROM gt.gt_locations GROUP BY bug_id) loc ON loc.bug_id = b.id "
                "WHERE b.challenge_version_id = CAST(:c AS uuid)"
            ),
            {"c": challenge_version_id},
        )
        .mappings()
        .all()
    )
    out = []
    for r in rows:
        bug = GtBugView(
            bug_id=str(r["id"]),
            code=r["code"],
            points=float(r["points"]),
            category=r["category"],
            severity=r["severity"],
            root_cause_group=r["root_cause_group"],
            aliases=[(a["keyword"], float(a["weight"])) for a in (r["aliases"] or [])],
            locations=[
                GtLocation(
                    file_path=loc["file_path"],
                    line_start=int(loc["line_start"]),
                    line_end=int(loc["line_end"]),
                    is_primary=bool(loc["is_primary"]),
                )
                for loc in (r["locations"] or [])
            ],
        )
        out.append(bug)
    return out


def _already_awarded(session, stage_id: str, team_id: str) -> set[str]:
    rows = session.execute(
        text(
            "SELECT award_unit_id FROM app.award_claims WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid)"
        ),
        {"s": stage_id, "t": team_id},
    ).all()
    return {r[0] for r in rows}


def _has_component(
    session,
    submission_id: str,
    component: str,
    award_unit_id: str | None = None,
    kind: str = "award",
) -> bool:
    query = (
        "SELECT 1 FROM app.score_ledger_entries WHERE submission_id = CAST(:sid AS uuid) "
        "AND component = :c AND kind = :kind"
    )
    params = {"sid": submission_id, "c": component, "kind": kind}
    if award_unit_id is not None:
        query += " AND award_unit_id = :unit"
        params["unit"] = award_unit_id
    return session.execute(text(query), params).first() is not None


@jobs.handler("evaluate_submission")
def evaluate_submission(payload: dict) -> None:
    submission_id = payload["submission_id"]
    with app_session() as session:
        sub = _submission(session, submission_id)
        if sub is None:
            raise ValueError(f"submission {submission_id} not found")
        if sub["kind"] == "ctf_flag":
            jobs.enqueue(session, "verify_flag", {"submission_id": submission_id})
            return
        weights = (sub["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
        stage_cfg = sub["stage_config"] or {}
        rule_set = {
            "max_span": stage_cfg.get("max_span", 25),
            "location_tolerance_lines": stage_cfg.get("location_tolerance_lines", 2),
            "min_description_chars": 20,
        }
        team_id = str(sub["team_id"])
        awarded = _already_awarded(session, str(sub["stage_id"]), team_id)
    with gt_session() as gts:
        candidates = _candidates_for_version(gts, str(sub["challenge_version_id"]))
    report = sub["payload"] or {}
    decision = decide(report, candidates, rule_set, awarded)
    with app_session() as session:
        sub = _submission(session, submission_id)
        stage_gate = session.execute(
            text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
            {"s": str(sub["stage_id"])},
        ).first()
        if stage_gate is None or stage_gate[0] is not None:
            # Publication-marker gate (ADR-021): every score-affecting handler
            # serializes on the stage row. A legacy released stage with a NULL
            # marker stays workable so its release blockers can clear.
            return
        if decision.outcome == "accept_full":
            bug = decision.bug
            claimed = claim_award_unit(
                session,
                event_id=str(sub["event_id"]),
                stage_id=str(sub["stage_id"]),
                team_id=str(sub["team_id"]),
                award_unit_id=bug.code,
                submission_id=submission_id,
            )
            if claimed:
                points = compute_award_points(
                    float(bug.points),
                    weights,
                    test_fraction=0.0,
                    review_quality=0.0,
                    evidence_quality=max(decision.features.alias_evidence, 0.6),
                )
                # evidence component is deterministic and immediate
                add_ledger_entry(
                    session,
                    tenant_id=str(sub["tenant_id"]),
                    event_id=str(sub["event_id"]),
                    stage_id=str(sub["stage_id"]),
                    team_id=str(sub["team_id"]),
                    submission_id=submission_id,
                    award_unit_id=bug.code,
                    component="evidence_report",
                    kind="award",
                    points=points["evidence_report"],
                    reason_code="MATCH_FULL",
                    note=f"bug={bug.code} L={decision.features.location_score:.2f} C={decision.features.category_score:.2f} A={decision.features.alias_evidence:.2f}",
                    dedupe_award=True,
                )
                session.execute(
                    text(
                        "UPDATE app.submissions SET status='matched_auto', matched_bug_code=:c WHERE id = CAST(:sid AS uuid)"
                    ),
                    {"c": bug.code, "sid": submission_id},
                )
                # accepted reports still need a code-review score: enqueue reviewer confirmation
                jobs.enqueue(
                    session,
                    "create_review_item",
                    {"submission_id": submission_id, "reason": "auto_accept_confirm", "priority": 7},
                )
            else:
                # L-6 reviewer follow-up: claim lost to a CONCURRENT delivery of
                # the same job (overlapping leases) — only a still-evaluable
                # submission may be relabeled; the winner may have just marked
                # this one matched_auto.
                session.execute(
                    text(
                        "UPDATE app.submissions SET status='duplicate' "
                        "WHERE id = CAST(:sid AS uuid) AND status = ANY(CAST(:evaluable AS varchar[]))"
                    ),
                    {"sid": submission_id, "evaluable": list(ARTIFACT_EVALUABLE_STATUSES)},
                )
        elif decision.outcome == "accept_partial":
            session.execute(
                text("UPDATE app.submissions SET status='needs_review' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
            jobs.enqueue(
                session,
                "create_review_item",
                {"submission_id": submission_id, "reason": "partial_match", "priority": 5},
            )
        elif decision.outcome == "reject_invalid":
            session.execute(
                text("UPDATE app.submissions SET status='rejected_auto' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
        elif decision.outcome == "duplicate":
            # REM-007 (rescore idempotency): the team already holds this award
            # unit (e.g. a rescore re-ran the deterministic match); terminal
            # duplicate, no review item, no re-enqueue.
            # REM-002 review L-6: only a STILL-EVALUABLE submission may be
            # labeled duplicate — at-least-once redelivery of a job whose
            # earlier delivery already matched used to flip the label
            # matched_auto -> duplicate (points/claims/ledger stay exactly-once
            # either way; the guard mirrors verify_flag's committed-effect
            # early-exit). A submission already decided/ledgered keeps its
            # stronger terminal label.
            session.execute(
                text(
                    "UPDATE app.submissions SET status='duplicate' "
                    "WHERE id = CAST(:sid AS uuid) AND status = ANY(CAST(:evaluable AS varchar[]))"
                ),
                {"sid": submission_id, "evaluable": list(ARTIFACT_EVALUABLE_STATUSES)},
            )
        else:  # needs_review
            session.execute(
                text("UPDATE app.submissions SET status='needs_review' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
            jobs.enqueue(
                session, "create_review_item", {"submission_id": submission_id, "reason": "borderline", "priority": 5}
            )


@jobs.handler("create_review_item")
def create_review_item(payload: dict) -> None:
    submission_id = payload["submission_id"]
    with app_session() as session:
        stage = session.execute(
            text(
                "SELECT st.status, st.results_published_at FROM app.submissions sub "
                "JOIN app.stages st ON st.id = sub.stage_id "
                "WHERE sub.id = CAST(:sid AS uuid) FOR SHARE OF st"
            ),
            {"sid": submission_id},
        ).first()
        if stage is None or stage[1] is not None:
            # The publication marker, not the bare stage status, closes work:
            # a legacy released stage with a NULL marker stays workable so its
            # release blockers can clear.
            return
        existing = session.execute(
            text("SELECT 1 FROM app.review_items WHERE submission_id = CAST(:sid AS uuid) AND status <> 'decided'"),
            {"sid": submission_id},
        ).first()
        if existing:
            return
        session.execute(
            text(
                "INSERT INTO app.review_items (id, submission_id, priority, reason) "
                "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), :p, :r)"
            ),
            {
                "id": str(__import__("uuid").uuid4()),
                "sid": submission_id,
                "p": payload.get("priority", 5),
                "r": payload.get("reason"),
            },
        )


@jobs.handler("verify_flag")
def verify_flag(payload: dict) -> None:
    submission_id = payload["submission_id"]
    from .security import flag_code_hash_candidates

    with app_session() as s:
        sub = _submission(s, submission_id)
        if sub is None:
            raise ValueError("submission missing")
    with gt_session() as gts:
        flag = None
        if sub["flag_code"]:
            flag = (
                gts.execute(
                    text(
                        "SELECT id, flag_key, points, max_awards FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) AND code_hash = ANY(:hs)"
                    ),
                    {"c": str(sub["challenge_version_id"]), "hs": flag_code_hash_candidates(sub["flag_code"])},
                )
                .mappings()
                .first()
            )
    with app_session() as session:
        sub = _submission(session, submission_id)
        if sub is None:
            raise ValueError("submission missing")
        stage = session.execute(
            text("SELECT status, results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
            {"s": str(sub["stage_id"])},
        ).first()
        if stage is None or stage[1] is not None:
            # Publication marker gate (legacy released stages stay workable).
            return
        # Serialize retry detection with the team's other flag awards. A committed
        # bonus for this submission means this job delivery has already succeeded.
        session.execute(
            text("SELECT id FROM app.teams WHERE id = CAST(:team AS uuid) FOR UPDATE"),
            {"team": str(sub["team_id"])},
        ).scalar_one()
        if _has_component(session, submission_id, "ctf_bonus", kind="bonus"):
            return
        cap = float((sub["stage_config"] or {}).get("ctf_bonus_cap_points", 100))
        if flag is None:
            session.execute(
                text("UPDATE app.submissions SET status='rejected_auto' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
            return
        # Award units are the ground-truth flag rows, not public keys. This
        # keeps pools distinct when challenge versions reuse the same flag_key.
        award_unit_id = str(flag["id"])
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('ctf_flag:' || :unit, 0))"),
            {"unit": award_unit_id},
        ).scalar_one()
        claimed = session.execute(
            text("SELECT count(*) FROM app.award_claims WHERE award_unit_id = :u"),
            {"u": award_unit_id},
        ).scalar_one()
        if int(claimed) >= int(flag["max_awards"]):
            session.execute(
                text("UPDATE app.submissions SET status='duplicate' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
            return
        ok = claim_award_unit(
            session,
            event_id=str(sub["event_id"]),
            stage_id=str(sub["stage_id"]),
            team_id=str(sub["team_id"]),
            award_unit_id=award_unit_id,
            submission_id=submission_id,
        )
        if not ok:
            # L-6 reviewer follow-up: same evaluable-only guard (concurrent
            # redelivery of the same flag job must not downgrade the winner).
            session.execute(
                text(
                    "UPDATE app.submissions SET status='duplicate' "
                    "WHERE id = CAST(:sid AS uuid) AND status = ANY(CAST(:evaluable AS varchar[]))"
                ),
                {"sid": submission_id, "evaluable": list(ARTIFACT_EVALUABLE_STATUSES)},
            )
            return
        # ctf bonus capped per team: current bonus total + this flag <= cap
        current = session.execute(
            text(
                "SELECT COALESCE(SUM(points), 0) FROM app.score_ledger_entries WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid) AND component = 'ctf_bonus'"
            ),
            {"s": str(sub["stage_id"]), "t": str(sub["team_id"])},
        ).scalar_one()
        award_points = min(float(flag["points"]), max(0.0, cap - float(current)))
        add_ledger_entry(
            session,
            tenant_id=str(sub["tenant_id"]),
            event_id=str(sub["event_id"]),
            stage_id=str(sub["stage_id"]),
            team_id=str(sub["team_id"]),
            submission_id=submission_id,
            award_unit_id=award_unit_id,
            component="ctf_bonus",
            kind="bonus",
            points=award_points,
            reason_code="FLAG_VERIFIED",
            note=f"flag={flag['flag_key']}" + ("" if award_points == float(flag["points"]) else " (capped)"),
        )
        session.execute(
            text("UPDATE app.submissions SET status='matched_auto', matched_bug_code=:k WHERE id = CAST(:sid AS uuid)"),
            {"k": flag["flag_key"], "sid": submission_id},
        )


# Still-evaluable submission statuses (the status model's non-terminal set;
# anything else — matched_auto / duplicate / rejected_auto / decided /
# ledgered / disputed — is decided or otherwise terminal and must not be
# re-evaluated). evaluate_level_submission itself is a no-op past the
# publication-marker gate, so a published stage cannot be disturbed either.
ARTIFACT_EVALUABLE_STATUSES = ("received", "needs_review", "in_review")


def _requeue_artifact_claim_attempts(session, rejected_sub) -> int:
    """AUD-002 stranding recovery: re-park sibling artifacts for review (R4-M6).

    The first-evaluated artifact of a team parks for review holding no
    claims; when a reviewer ACCEPTS it, it claims the stage's entire
    repair-ticket set. If that submission is later rejected (or the accept is
    superseded), its claims are released - but sibling artifacts of the same
    team were evaluated against the full claim set and hold nothing, so the
    freed units would stay stranded: after the merge that removed eval-time
    claiming, an evaluate_level_submission job for a sibling CANNOT re-claim
    anything by itself (its handler only parks the artifact for review).

    What this requeue actually does: it re-PARKS every other still-evaluable
    artifact submission of the same stage and team (a fresh review item via
    evaluate_level_submission, which is idempotent: existing claims are
    pre-read, the review-item insert is deduped). Recovery of the freed
    units therefore relies on a sibling's later review ACCEPT - an accepted
    sibling claims the now-free units through _apply_level_artifact_accept.

    Returns the number of submissions a job was enqueued for.
    """
    stage_id = str(rejected_sub["stage_id"])
    team_id = str(rejected_sub["team_id"])
    submission_id = str(rejected_sub["id"])
    others = (
        session.execute(
            text(
                "SELECT id FROM app.submissions WHERE stage_id = CAST(:s AS uuid) "
                "AND team_id = CAST(:t AS uuid) AND kind = 'level_artifact' "
                "AND id <> CAST(:sid AS uuid) AND status = ANY(CAST(:statuses AS varchar[]))"
            ),
            {"s": stage_id, "t": team_id, "sid": submission_id, "statuses": list(ARTIFACT_EVALUABLE_STATUSES)},
        )
        .scalars()
        .all()
    )
    requeued: list[str] = []
    for other_row in others:
        other_id = str(other_row)
        # Dedupe like the artifact_lifecycle/snapshot enqueue guards:
        # at-least-once delivery must not stack duplicate evaluation jobs
        # for one submission.
        pending = session.execute(
            text(
                "SELECT 1 FROM app.jobs WHERE kind = 'evaluate_level_submission' "
                "AND payload ->> 'submission_id' = :sid AND status IN ('queued', 'running') LIMIT 1"
            ),
            {"sid": other_id},
        ).first()
        if pending:
            continue
        jobs.enqueue(session, "evaluate_level_submission", {"submission_id": other_id})
        requeued.append(other_id)
    if requeued:
        audit_write(
            session,
            actor_id=None,
            actor_role="system",
            action="scoring.artifact_claims_requeued",
            entity_type="submission",
            entity_id=submission_id,
            request_id="evaluator",
            details={
                "stage_id": stage_id,
                "team_id": team_id,
                "requeued_submissions": requeued,
                "reason": (
                    "rejected artifact released award-unit claims; sibling artifacts "
                    "re-parked for review (a sibling's later review accept claims the "
                    "freed units; eval-time claiming no longer exists)"
                ),
            },
            event_scope=f"event:{rejected_sub['event_id']}",
        )
    return len(requeued)


# ANSWER-PACK (REM-007): rescore re-runs this deterministic evaluator via the admin-triggered rescore endpoint; the full answer-pack/candidate-bug escalation pipeline is deferred (owner decision).


def _apply_level_artifact_accept(session, sub, decision: str, rubric: dict) -> None:
    """Claim and pay every ticket unit for an accepted L3/L4 artifact (AUD-002).

    Called from apply_review_outcome only for accept_full/accept_partial
    decisions (a reject keeps the existing no-claims/no-payment path). The
    flow per decision-packet Q1/Q2/Q4 (provisional, owner-ratification
    pending, documented in docs/SCORING_MODEL.md):

    - resolve the stage's frozen ticket units (app.award_units; fail closed
      when the stage carries no ticket mapping) and claim each with the
      idempotent claim_award_unit primitive;
    - code_review: base x w_cr x review_quality with the SAME formula and
      floors as bug-report accepts (accept_full floor 0.5,
      accept_partial x0.5; root_cause 0.6 + code_quality 0.4);
    - evidence_report: base x w_er x max(rubric evidence axis, 0.6) — the
      same treatment the unplanned_valid branch gives the evidence axis;
      artifacts have no alias evidence, and the evidence axis is FLOORED at
      0.6 (a missing axis is scored as the 0.6 default, a higher axis wins
      as-is), so the component is never silently dropped;
    - functional_test: paid here only for tickets whose per-ticket results
      already exist (results-before-review ordering); passed=0 pays nothing.
      The results-after-review ordering is converged by the
      apply_level_test_results handler; both write through the same
      dedupe_award ledger primitive, so either ordering converges to the
      same totals and a re-run of either job cannot double-pay.

    Weights come from the event config exactly like every other component
    path (no hardcoded values). The publication-marker gate was already
    checked by the caller.
    """
    from .award_units import resolve_stage_tickets
    from .scoring import finalize_submission_score

    # Race hardening (review round 3, M1): serialize per-team artifact
    # accepts END-TO-END, not just the finalize step. Without this lock,
    # two concurrent apply_review_outcome workers for the same team relied
    # on ON CONFLICT row-lock arbitration: the loser's INSERT stalls on the
    # winner's uncommitted claim until the winner commits (convergent no-op
    # for the loser), and divergent unit iteration order produced
    # DeadlockDetected aborts - the job then retries and converges, so
    # ledger integrity held, but the outcome was nondeterministic (which
    # submission holds the pool depended on the deadlock victim) and the
    # retry churn is operator noise. Taking the team row here, BEFORE the
    # claim loop, makes the outcome deterministic first-come: worker A's
    # claim+pay+finalize commits first; worker B then claims nothing, pays
    # nothing, and finalizes a 0-point submission without reversing - no
    # deadlock, no retry. The lock is re-taken inside
    # finalize_submission_score by the SAME transaction - a no-op.
    session.execute(
        text("SELECT id FROM app.teams WHERE id = CAST(:tid AS uuid) FOR UPDATE"),
        {"tid": str(sub["team_id"])},
    )
    submission_id = str(sub["id"])
    # R4-H3: re-read the submission status UNDER the lock. A concurrent
    # reject of this same submission (or of a sibling whose claims were
    # released and re-judged) may have committed a terminal rejection
    # between the caller's read and this lock; claiming and paying tickets
    # for an already-rejected submission would leave award claims and ledger
    # rows the reject path can no longer reverse (it already ran). Skip the
    # claim/payment entirely in that case - the job still completes, so
    # at-least-once delivery stays safe - but still finalize so the
    # submission's score row reflects the (zero) ledger truth.
    current_status = session.execute(
        text("SELECT status FROM app.submissions WHERE id = CAST(:sid AS uuid)"),
        {"sid": submission_id},
    ).scalar_one_or_none()
    if current_status in ("rejected_auto", "rejected"):
        # Terminal reject statuses: REVIEW_DECISION_OUTCOMES maps
        # reject_invalid to 'rejected_auto'; 'rejected' is kept in the guard
        # for any future manual-reject status so this skip stays correct.
        # Still enqueue the convergence job (deduped like the accept path) so
        # any per-ticket results recorded before the reject are converged by
        # the holder-aware payment loop under its own locks - it sees no
        # claims (the reject released them) and pays nothing.
        pending_convergence = session.execute(
            text(
                "SELECT 1 FROM app.jobs WHERE kind = 'apply_level_test_results' "
                "AND payload ->> 'submission_id' = :sid AND status IN ('queued', 'running') LIMIT 1"
            ),
            {"sid": submission_id},
        ).first()
        if not pending_convergence:
            jobs.enqueue(session, "apply_level_test_results", {"submission_id": submission_id})
        finalize_submission_score(
            session,
            submission_id=submission_id,
            stage_id=str(sub["stage_id"]),
            team_id=str(sub["team_id"]),
            event_id=str(sub["event_id"]),
            author_id=str(sub["author_id"]),
            tenant_id=str(sub["tenant_id"]),
            received_at=sub["received_at"],
            kind=sub["kind"],
        )
        return
    stage_id = str(sub["stage_id"])
    units = resolve_stage_tickets(session, stage_id)
    weights = (sub["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
    review_quality = _rubric_review_quality(rubric)
    if decision == "accept_full":
        review_quality = max(review_quality, 0.5)
    if decision == "accept_partial":
        review_quality *= 0.5
    # Q2 disposition: artifacts have no alias evidence, so the evidence axis
    # (0..1) floors at the 0.6 default the unplanned-valid branch already
    # uses; `testing`/`functionality` stay recorded-but-not-scored in v1.
    evidence_quality = max(float(rubric.get("evidence", 0) or 0), 0.6)
    submission_id = str(sub["id"])
    # per-ticket results recorded before the review accept (either ordering
    # must converge): fraction applies to that ticket's unit ONLY.
    recorded: dict[str, tuple[int, int]] = {
        row["ticket_id"]: (int(row["tests_passed"]), int(row["tests_total"]))
        for row in session.execute(
            text(
                "SELECT ticket_id, tests_passed, tests_total FROM app.level_ticket_results "
                "WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid) AND level_no = :lvl"
            ),
            {"s": stage_id, "t": str(sub["team_id"]), "lvl": int(sub["stage_ordinal"])},
        )
        .mappings()
        .all()
    }
    for unit in units:
        claimed = claim_award_unit(
            session,
            event_id=str(sub["event_id"]),
            stage_id=stage_id,
            team_id=str(sub["team_id"]),
            award_unit_id=unit.award_unit_id,
            submission_id=submission_id,
        )
        if not claimed:
            # Another submission of this team already holds the unit (e.g. a
            # re-run after a second member's artifact was accepted first);
            # ledger dedupe would no-op anyway - skip before computing points.
            continue
        pts = compute_award_points(
            unit.base_points,
            weights,
            test_fraction=0.0,
            review_quality=review_quality,
            evidence_quality=evidence_quality,
        )
        add_ledger_entry(
            session,
            tenant_id=str(sub["tenant_id"]),
            event_id=str(sub["event_id"]),
            stage_id=stage_id,
            team_id=str(sub["team_id"]),
            submission_id=submission_id,
            award_unit_id=unit.award_unit_id,
            component="code_review",
            kind="award",
            points=pts["code_review"],
            reason_code=decision.upper(),
            note=f"ticket={unit.ticket_id} rubric={json.dumps(rubric, default=str)[:300]}",
            dedupe_award=True,
        )
        add_ledger_entry(
            session,
            tenant_id=str(sub["tenant_id"]),
            event_id=str(sub["event_id"]),
            stage_id=stage_id,
            team_id=str(sub["team_id"]),
            submission_id=submission_id,
            award_unit_id=unit.award_unit_id,
            component="evidence_report",
            kind="award",
            points=pts["evidence_report"],
            reason_code=decision.upper(),
            note=f"ticket={unit.ticket_id} evidence_quality={evidence_quality:.2f} (max(axis, 0.6), Q2 provisional)",
            dedupe_award=True,
        )
        passed_total = recorded.get(unit.ticket_id)
        if passed_total is not None and passed_total[0] >= 1:
            passed, total = passed_total
            func_pts = compute_award_points(
                unit.base_points,
                weights,
                test_fraction=passed / total,
                review_quality=0.0,
                evidence_quality=0.0,
            )
            add_ledger_entry(
                session,
                tenant_id=str(sub["tenant_id"]),
                event_id=str(sub["event_id"]),
                stage_id=stage_id,
                team_id=str(sub["team_id"]),
                submission_id=submission_id,
                award_unit_id=unit.award_unit_id,
                component="functional_test",
                kind="award",
                points=func_pts["functional_test"],
                reason_code="TEST_RESULTS",
                note=f"ticket={unit.ticket_id} passed {passed}/{total}",
                dedupe_award=True,
            )
    # Review fix (wave 1, cycle 2): self-enqueue the convergence job from the
    # accept transaction. If apply_level_test_results already ran while this
    # transaction was in flight (results recorded before the review decision),
    # it saw no claims and paid nothing; this job runs strictly after THIS
    # commit, sees the claims, and pays any missing functional_test component.
    # Re-runs are exactly-once (dedupe_award + _has_component), so double
    # enqueue with the router's job cannot double-pay. R4: the enqueue is
    # deduped against a queued/running job for the same submission (the same
    # NOT-EXISTS guard _requeue_artifact_claim_attempts uses), so repeated
    # at-least-once redelivery of the accept cannot stack unbounded no-op
    # convergence jobs behind the release barrier.
    pending_convergence = session.execute(
        text(
            "SELECT 1 FROM app.jobs WHERE kind = 'apply_level_test_results' "
            "AND payload ->> 'submission_id' = :sid AND status IN ('queued', 'running') LIMIT 1"
        ),
        {"sid": submission_id},
    ).first()
    if not pending_convergence:
        jobs.enqueue(session, "apply_level_test_results", {"submission_id": submission_id})
    finalize_submission_score(
        session,
        submission_id=submission_id,
        stage_id=stage_id,
        team_id=str(sub["team_id"]),
        event_id=str(sub["event_id"]),
        author_id=str(sub["author_id"]),
        tenant_id=str(sub["tenant_id"]),
        received_at=sub["received_at"],
        kind=sub["kind"],
    )


@jobs.handler("apply_review_outcome")
def apply_review_outcome(payload: dict) -> None:
    """Apply the persisted reviewer decision to every claimed award unit."""
    submission_id = payload["submission_id"]
    review_id = payload["review_id"]
    with app_session() as session:
        sub = _submission(session, submission_id)
        if sub is None:
            return
        stage = session.execute(
            text("SELECT status, results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
            {"s": str(sub["stage_id"])},
        ).first()
        if stage is None or stage[1] is not None:
            # Publication marker gate (legacy released stages stay workable).
            return
        review = (
            session.execute(
                text("SELECT submission_id, decision, rubric, quality FROM app.reviews WHERE id = CAST(:r AS uuid)"),
                {"r": review_id},
            )
            .mappings()
            .first()
        )
        if review is None or str(review["submission_id"]) != submission_id:
            return
        decision = review["decision"]
        rubric = review["rubric"] or {}
        # R4-H3: serialize every review-outcome branch on the team row. The
        # reject branch reverses ledger rows and releases claims while the
        # accept branches claim and pay, and apply_level_test_results /
        # _apply_level_artifact_accept pay the same components: without this
        # lock a reject can interleave with a late per-ticket payment and the
        # rejected submission's ledger stops netting to zero. Lock order
        # matches every other team locker: stage FOR SHARE above, then teams
        # FOR UPDATE here, before any decision branch runs.
        session.execute(
            text("SELECT id FROM app.teams WHERE id = CAST(:tid AS uuid) FOR UPDATE"),
            {"tid": str(sub["team_id"])},
        )
        if decision in ("accept_full", "accept_partial"):
            if sub["kind"] == "level_artifact":
                # AUD-002: an accepted L3/L4 artifact claims and pays its own
                # award units (previously the accept branch paid only units
                # already claimed, so a level_artifact - which claims nothing
                # at evaluation time - scored zero while looking decided).
                # A review reject keeps the no-claims/no-payment path below.
                # The early return skips the shared post-accept review-items
                # update on purpose: record_decision already terminalized the
                # review item in the same router transaction, so there is
                # nothing left to converge here (the non-artifact accept
                # branch below behaves identically for decided items).
                _apply_level_artifact_accept(session, sub, decision, rubric)
                # Review fix (round 3, nit 2): an accepted artifact's
                # evaluation is terminal (claims paid, submission score
                # finalized), so evaluation_state must leave NEEDS_REVIEW -
                # the artifact evaluator parked it there while the review
                # was pending. No consumer today, but admin filters keyed on
                # evaluation_state would otherwise show accepted artifacts as
                # unfinished forever. R4-H3: the status write is guarded so a
                # redelivered accept cannot resurrect a submission that a
                # later, terminal reject already moved to rejected_auto
                # (_apply_level_artifact_accept skipped payment for exactly
                # that reason; flipping the status back to 'decided' would
                # hide the rejection from release-time accounting).
                session.execute(
                    text(
                        "UPDATE app.submissions SET status=:st, evaluation_state='SCORED' "
                        "WHERE id = CAST(:sid AS uuid) AND status <> 'rejected_auto'"
                    ),
                    {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
                )
                return
            claims = (
                session.execute(
                    text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:sid AS uuid)"),
                    {"sid": submission_id},
                )
                .scalars()
                .all()
            )
            weights = (sub["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
            review_quality = _rubric_review_quality(rubric)
            if decision == "accept_full":
                review_quality = max(review_quality, 0.5)
            if decision == "accept_partial":
                review_quality *= 0.5
            for unit_id in claims:
                if _has_component(session, submission_id, "code_review", unit_id):
                    continue
                with gt_session() as gts:
                    bug = gts.execute(
                        text(
                            "SELECT points FROM gt.gt_bugs WHERE code = :c AND challenge_version_id = CAST(:v AS uuid)"
                        ),
                        {"c": unit_id, "v": str(sub["challenge_version_id"])},
                    ).first()
                bug_points = float(bug[0]) if bug else 0.0
                pts = compute_award_points(
                    bug_points, weights, test_fraction=0.0, review_quality=review_quality, evidence_quality=0.0
                )
                add_ledger_entry(
                    session,
                    tenant_id=str(sub["tenant_id"]),
                    event_id=str(sub["event_id"]),
                    stage_id=str(sub["stage_id"]),
                    team_id=str(sub["team_id"]),
                    submission_id=submission_id,
                    award_unit_id=unit_id,
                    component="code_review",
                    kind="award",
                    points=pts["code_review"],
                    reason_code=decision.upper(),
                    note=f"rubric={json.dumps(rubric, default=str)[:300]}",
                    dedupe_award=True,
                )
            session.execute(
                text("UPDATE app.submissions SET status=:st WHERE id = CAST(:sid AS uuid)"),
                {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
            )
        elif decision == "reject_invalid":
            # REM-011: a rejected report that was auto-awarded (evidence_report ledger
            # entry + award claim) must net to zero: append one reversal entry per
            # awarded component (append-only; reverses_entry_id points at the original)
            # and release the submission's award claim so a later valid report can
            # claim the unit.
            entries = (
                session.execute(
                    text(
                        "SELECT id, points, component, award_unit_id FROM app.score_ledger_entries "
                        "WHERE submission_id = CAST(:sid AS uuid) AND kind = 'award' AND points > 0"
                    ),
                    {"sid": submission_id},
                )
                .mappings()
                .all()
            )
            for entry in entries:
                # idempotent guard: a retry of this job must not double-reverse
                reversed_already = session.execute(
                    text("SELECT 1 FROM app.score_ledger_entries WHERE reverses_entry_id = CAST(:id AS uuid)"),
                    {"id": str(entry["id"])},
                ).first()
                if reversed_already:
                    continue
                add_ledger_entry(
                    session,
                    tenant_id=str(sub["tenant_id"]),
                    event_id=str(sub["event_id"]),
                    stage_id=str(sub["stage_id"]),
                    team_id=str(sub["team_id"]),
                    submission_id=submission_id,
                    award_unit_id=entry["award_unit_id"],
                    component=str(entry["component"]),
                    kind="reversal",
                    points=-float(entry["points"]),
                    reason_code="REVIEW_REJECT_REVERSAL",
                    reverses_entry_id=str(entry["id"]),
                    note="REVIEW_REJECT_REVERSAL",
                )
            # REM-011 correction (audit review): release EVERY claim held by
            # this submission, not only the first, so a multi-claim submission
            # cannot strand remaining units after rejection.
            claim_rows = session.execute(
                text(
                    "SELECT stage_id, team_id, award_unit_id FROM app.award_claims "
                    "WHERE submission_id = CAST(:sid AS uuid)"
                ),
                {"sid": submission_id},
            ).all()
            for claim_row in claim_rows:
                session.execute(
                    text(
                        "DELETE FROM app.award_claims WHERE stage_id = CAST(:s AS uuid) "
                        "AND team_id = CAST(:t AS uuid) AND award_unit_id = :u "
                        "AND submission_id = CAST(:sid AS uuid)"
                    ),
                    {
                        "s": str(claim_row[0]),
                        "t": str(claim_row[1]),
                        "u": claim_row[2],
                        "sid": submission_id,
                    },
                )
            # R4-M6: terminal reject must also mark the evaluation finished:
            # without evaluation_state='SCORED' a rejected submission stays in
            # its pre-review state (EVALUATING/NEEDS_REVIEW) forever and admin
            # filters keyed on evaluation_state show decided work as pending.
            session.execute(
                text("UPDATE app.submissions SET status=:st, evaluation_state='SCORED' WHERE id = CAST(:sid AS uuid)"),
                {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
            )
            # AUD-002 stranding recovery: the released claims freed award
            # units that sibling artifacts cannot pick up on their own
            # (eval-time claiming is gone); re-park them for review so a
            # sibling's later accept claims the now-free units.
            if sub["kind"] == "level_artifact" and claim_rows:
                _requeue_artifact_claim_attempts(session, sub)
        elif decision == "duplicate":
            # R4-M6: terminal duplicate must also mark the evaluation
            # finished. The router already wrote the mapped status when the
            # decision was recorded, but without this branch a redelivered
            # worker delivery left evaluation_state stuck in its pre-review
            # value (EVALUATING/NEEDS_REVIEW) forever, so admin filters keyed
            # on evaluation_state showed decided work as pending.
            session.execute(
                text("UPDATE app.submissions SET status=:st, evaluation_state='SCORED' WHERE id = CAST(:sid AS uuid)"),
                {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
            )
        elif decision == "unplanned_valid":
            # REM-012: a valid-but-unkeyed defect is treated as an accept and scored on
            # the spot (code_review + evidence_report from the reviewer rubric); the
            # submission and its review item land in terminal 'decided' states. The old
            # path re-enqueued create_review_item for the same submission forever.
            weights = (sub["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
            severity_points = {"low": 10, "medium": 20, "high": 30, "critical": 50}
            report = sub["payload"] or {}
            bug_points = float(severity_points.get(str(report.get("claimed_severity") or "medium"), 20))
            review_quality = max(_rubric_review_quality(rubric), 0.5)
            evidence_quality = max(float(rubric.get("evidence", 0)), 0.6)
            pts = compute_award_points(
                bug_points, weights, test_fraction=0.0, review_quality=review_quality, evidence_quality=evidence_quality
            )
            # unplanned defects have no gt code: a per-submission synthetic unit id keeps
            # the (stage, team, award_unit) claim unique without colliding with gt codes
            unit_id = str(payload.get("award_unit_id") or f"unplanned:{submission_id[:8]}")
            already_claimed = session.execute(
                text("SELECT 1 FROM app.award_claims WHERE submission_id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            ).first()
            claimed = already_claimed is not None or claim_award_unit(
                session,
                event_id=str(sub["event_id"]),
                stage_id=str(sub["stage_id"]),
                team_id=str(sub["team_id"]),
                award_unit_id=unit_id,
                submission_id=submission_id,
            )
            if claimed:
                if not _has_component(session, submission_id, "code_review"):
                    add_ledger_entry(
                        session,
                        tenant_id=str(sub["tenant_id"]),
                        event_id=str(sub["event_id"]),
                        stage_id=str(sub["stage_id"]),
                        team_id=str(sub["team_id"]),
                        submission_id=submission_id,
                        award_unit_id=unit_id,
                        component="code_review",
                        kind="award",
                        points=pts["code_review"],
                        reason_code="UNPLANNED_VALID",
                        note=f"rubric={json.dumps(rubric, default=str)[:300]}",
                    )
                if not _has_component(session, submission_id, "evidence_report"):
                    add_ledger_entry(
                        session,
                        tenant_id=str(sub["tenant_id"]),
                        event_id=str(sub["event_id"]),
                        stage_id=str(sub["stage_id"]),
                        team_id=str(sub["team_id"]),
                        submission_id=submission_id,
                        award_unit_id=unit_id,
                        component="evidence_report",
                        kind="award",
                        points=pts["evidence_report"],
                        reason_code="UNPLANNED_VALID",
                        note=f"rubric={json.dumps(rubric, default=str)[:300]}",
                    )
                session.execute(
                    text("UPDATE app.submissions SET status=:st WHERE id = CAST(:sid AS uuid)"),
                    {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
                )
            else:
                # another team already holds the unit: terminal duplicate, no
                # requeue. L-6 reviewer follow-up: evaluable-only guard — a
                # concurrent delivery may already have marked this submission
                # matched_auto.
                session.execute(
                    text(
                        "UPDATE app.submissions SET status='duplicate' "
                        "WHERE id = CAST(:sid AS uuid) AND status = ANY(CAST(:evaluable AS varchar[]))"
                    ),
                    {"sid": submission_id, "evaluable": list(ARTIFACT_EVALUABLE_STATUSES)},
                )
            # REM-012: every decision ends with the review item decided
            session.execute(
                text(
                    "UPDATE app.review_items SET status=:decided "
                    "WHERE submission_id = CAST(:sid AS uuid) AND status <> :decided"
                ),
                {"sid": submission_id, "decided": REVIEW_ITEM_DECIDED_STATUS},
            )
        elif requeues_second_review(decision):
            # REM-012: requeue for the second review instead of dead-ending. The router
            # marked this item 'decided' and the queue only selects open/claimed rows,
            # so the submission sat in 'in_review' with no visible work left. Reopen the
            # item with no owner so a second reviewer can claim it; the next decision
            # on it terminalizes the submission.
            session.execute(
                text(
                    "UPDATE app.review_items SET status='open', claimed_by=NULL, claimed_at=NULL "
                    "WHERE submission_id = CAST(:sid AS uuid) AND status = 'decided'"
                ),
                {"sid": submission_id},
            )


@jobs.handler("apply_test_results")
def apply_test_results(payload: dict) -> None:
    """Organizer-recorded functional test results for every claimed award unit."""
    submission_id = payload["submission_id"]
    passed, total = int(payload["tests_passed"]), int(payload["tests_total"])
    # PDF-Q1 (defense in depth): the router validates tests_total with
    # Field(gt=0), but at-least-once delivery can replay a payload that
    # bypassed or predated that validation; a zero total would divide by
    # zero below. Fail closed with a readable error instead.
    if total <= 0:
        raise ApiError(
            "VALIDATION_ERROR",
            message="tests_total must be a positive integer for aggregate test results.",
            details={"tests_total": total},
        )
    with app_session() as session:
        sub = _submission(session, submission_id)
        if sub is None:
            return
        # R4 (defense in depth): the admin router dispatches level_artifact
        # submissions to the per-ticket path (apply_level_test_results) and
        # refuses the aggregate payload; a mis-routed or hand-crafted job must
        # not fall through to the aggregate loop, whose single fraction would
        # apply to every claimed ticket unit at once.
        if sub["kind"] == "level_artifact":
            raise ApiError(
                "VALIDATION_ERROR",
                message=(
                    "Aggregate test results do not apply to level_artifact submissions; "
                    "record per-ticket outcomes (apply_level_test_results) instead."
                ),
                details={"submission_id": submission_id, "kind": sub["kind"]},
            )
        stage = session.execute(
            text("SELECT status, results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
            {"s": str(sub["stage_id"])},
        ).first()
        if stage is None or stage[1] is not None:
            # Publication marker gate (legacy released stages stay workable).
            return
        claims = (
            session.execute(
                text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
            .scalars()
            .all()
        )
        weights = (sub["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
        for unit_id in claims:
            if _has_component(session, submission_id, "functional_test", unit_id):
                continue
            with gt_session() as gts:
                bug = gts.execute(
                    text("SELECT points FROM gt.gt_bugs WHERE code = :c AND challenge_version_id = CAST(:v AS uuid)"),
                    {"c": unit_id, "v": str(sub["challenge_version_id"])},
                ).first()
            bug_points = float(bug[0]) if bug else 0.0
            pts = compute_award_points(
                bug_points, weights, test_fraction=passed / total, review_quality=0.0, evidence_quality=0.0
            )
            add_ledger_entry(
                session,
                tenant_id=str(sub["tenant_id"]),
                event_id=str(sub["event_id"]),
                stage_id=str(sub["stage_id"]),
                team_id=str(sub["team_id"]),
                submission_id=submission_id,
                award_unit_id=unit_id,
                component="functional_test",
                kind="award",
                points=pts["functional_test"],
                reason_code="TEST_RESULTS",
                note=f"passed {passed}/{total}",
                dedupe_award=True,
            )
        from .scoring import finalize_submission_score

        finalize_submission_score(
            session,
            submission_id=submission_id,
            stage_id=str(sub["stage_id"]),
            team_id=str(sub["team_id"]),
            event_id=str(sub["event_id"]),
            author_id=str(sub["author_id"]),
            tenant_id=str(sub["tenant_id"]),
            received_at=sub["received_at"],
            kind=sub["kind"],
        )


@jobs.handler("apply_level_test_results")
def apply_level_test_results(payload: dict) -> None:
    """Converge L3/L4 functional_test payments after per-ticket results land.

    Enqueued by the admin router after upserting app.level_ticket_results
    rows (results-before-review ordering): for every ticket whose unit the
    team already claimed (review accepted earlier) and whose recorded outcome
    passed at least one test, pay the missing functional_test component for
    the CLAIMING submission (dedupe_award keeps it exactly-once, and
    re-delivery after the review job already paid is a no-op - both
    orderings converge to identical totals).

    Idempotent by construction: no row is created when the component exists
    (ON CONFLICT DO NOTHING) and finalize_submission_score recomputes the
    submission total from the ledger, so a re-run changes nothing.
    """
    from .award_units import resolve_stage_tickets
    from .scoring import finalize_submission_score

    submission_id = payload["submission_id"]
    with app_session() as session:
        sub = _submission(session, submission_id)
        if sub is None:
            return
        stage = session.execute(
            text("SELECT status, results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
            {"s": str(sub["stage_id"])},
        ).first()
        if stage is None or stage[1] is not None:
            # Publication marker gate (legacy released stages stay workable).
            return
        if sub["kind"] != "level_artifact":
            return
        # R4-H3: serialize the payment loop on the team row, before any
        # payment is made. This handler pays the same functional_test
        # components the accept path (_apply_level_artifact_accept) and the
        # reject path (apply_review_outcome's reversal branch) write; without
        # the lock a late payment could interleave with a reject and leave a
        # rejected submission's ledger not netting to zero. Lock order matches
        # every other team locker: stage FOR SHARE above, then teams FOR
        # UPDATE here.
        session.execute(
            text("SELECT id FROM app.teams WHERE id = CAST(:tid AS uuid) FOR UPDATE"),
            {"tid": str(sub["team_id"])},
        )
        units = resolve_stage_tickets(session, str(sub["stage_id"]))
        unit_by_ticket = {u.ticket_id: u for u in units}
        # ORDER BY ticket_id keeps the payment loop (and its ledger writes)
        # deterministic under redelivery, mirroring the sorted iteration of
        # every other claim/pay loop.
        all_results = (
            session.execute(
                text(
                    "SELECT ticket_id, tests_passed, tests_total FROM app.level_ticket_results "
                    "WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid) AND level_no = :lvl "
                    "ORDER BY ticket_id"
                ),
                {"s": str(sub["stage_id"]), "t": str(sub["team_id"]), "lvl": int(sub["stage_ordinal"])},
            )
            .mappings()
            .all()
        )
        # Review fix (round 3, m4): the fail-closed resolvability check must
        # cover EVERY recorded ticket id, not only the tests_passed >= 1
        # rows the payment loop walks: a zero-pass ticket whose id left the
        # frozen stage config used to be silently skipped (the exact
        # silent-skip behaviour the adjacent comment forbids). Score impact
        # is zero (0 passes pays nothing), but the operator diagnostic -
        # stage config changed after recording - must fire for those too.
        unknown_ids = sorted({str(r["ticket_id"]) for r in all_results if str(r["ticket_id"]) not in unit_by_ticket})
        if unknown_ids:
            raise ApiError(
                "VALIDATION_ERROR",
                message=f"Unresolvable ticket ids: {', '.join(unknown_ids)}",
                details={
                    "tickets": {
                        "unresolvable": unknown_ids,
                        "message": (
                            "Recorded ticket ids are no longer in the stage's frozen "
                            "repair-ticket set; the stage config changed after recording."
                        ),
                    }
                },
            )
        results = [r for r in all_results if int(r["tests_passed"]) >= 1]
        weights = (sub["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
        paid_submissions: set[str] = set()
        for row in results:
            # The pre-validation above already failed closed on every
            # unresolvable ticket id (including zero-pass rows), so every
            # row here resolves; the historical in-loop duplicate of that
            # raise was unreachable and is removed (PDF-NIT-3).
            unit = unit_by_ticket[row["ticket_id"]]
            # Review fix (wave 1, cycle 2): award payments attach to the
            # submission that HOLDS the claim, regardless of which team
            # submission the results were recorded against (result rows are
            # team-keyed). The previous holder==payload check silently
            # dropped the payment when an organizer recorded results against
            # a non-holder submission (e.g. the best-member loser), and
            # first-outcome-final made the loss permanent. No holder yet
            # means no accepted artifact exists: nothing is payable here and
            # the accept path pays functional when it runs.
            holder = session.execute(
                text(
                    "SELECT submission_id FROM app.award_claims "
                    "WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid) AND award_unit_id = :u"
                ),
                {"s": str(sub["stage_id"]), "t": str(sub["team_id"]), "u": unit.award_unit_id},
            ).first()
            if holder is None:
                continue
            holder_id = str(holder[0])
            if _has_component(session, holder_id, "functional_test", unit.award_unit_id):
                continue
            passed, total = int(row["tests_passed"]), int(row["tests_total"])
            pts = compute_award_points(
                unit.base_points, weights, test_fraction=passed / total, review_quality=0.0, evidence_quality=0.0
            )
            add_ledger_entry(
                session,
                tenant_id=str(sub["tenant_id"]),
                event_id=str(sub["event_id"]),
                stage_id=str(sub["stage_id"]),
                team_id=str(sub["team_id"]),
                submission_id=holder_id,
                award_unit_id=unit.award_unit_id,
                component="functional_test",
                kind="award",
                points=pts["functional_test"],
                reason_code="TEST_RESULTS",
                note=f"ticket={unit.ticket_id} passed {passed}/{total}",
                dedupe_award=True,
            )
            paid_submissions.add(holder_id)
        # Review fix (wave 1, cycle 2): finalize every submission that gained
        # a payment (the holder may differ from the payload submission), plus
        # the payload submission itself so its total stays fresh even when
        # it gained nothing.
        for sid in sorted(paid_submissions | {submission_id}):
            fsub = _submission(session, sid)
            if fsub is None:
                continue
            finalize_submission_score(
                session,
                submission_id=sid,
                stage_id=str(fsub["stage_id"]),
                team_id=str(fsub["team_id"]),
                event_id=str(fsub["event_id"]),
                author_id=str(fsub["author_id"]),
                tenant_id=str(fsub["tenant_id"]),
                received_at=fsub["received_at"],
                kind=fsub["kind"],
            )


@jobs.handler("release_feedback")
def release_feedback(payload: dict) -> None:
    # MANUAL-REVALIDATION (REM-062): terminal-state (RELEASED→FINAL, DISPUTED→RESOLVED) and DB-time cutoff semantics need contract tests.
    """Publish a completed stage only after every scoring/review worker has drained.

    Evaluation is performed by the per-submission workers. This handler is the
    explicit organizer-triggered publication transaction: it applies any
    release defaults and penalties, sets the publication marker, exposes
    submission feedback, and queues the public leaderboard snapshot atomically.
    """
    stage_id = payload["stage_id"]
    with app_session() as session:
        stage = (
            session.execute(
                text(
                    "SELECT st.id, st.status, st.config, st.results_published_at, "
                    "e.id AS event_id, e.tenant_id, e.config AS event_config "
                    "FROM app.stages st JOIN app.events e ON e.id = st.event_id "
                    "WHERE st.id = CAST(:s AS uuid) FOR UPDATE OF st"
                ),
                {"s": stage_id},
            )
            .mappings()
            .first()
        )
        if stage is None or payload.get("publish") is not True:
            return
        if stage["status"] not in ("released", "final") or stage["results_published_at"] is not None:
            return
        blockers = jobs.stage_release_blockers(session, stage_id)
        if any(blockers.values()):
            raise RuntimeError(f"stage release blocked by unfinished work: {blockers}")

        cfg = stage["config"] or {}
        weights = (stage["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
        default_review_quality = float(
            (stage["event_config"] or {}).get("scoring", {}).get("default_review_quality", 0.8)
        )
        penalty_cfg = cfg.get("penalty", {"fp_factor": 0.25, "cap_fraction": 0.2})
        severity_points = {"low": 10, "medium": 20, "high": 30, "critical": 50}

        # 1. code_review defaults for every accepted award unit without a review entry
        # (REM-071): batched - collect every accept and its claimed award units,
        # fetch which (submission, unit) pairs already have code_review in ONE
        # query and ALL GT bug points in ONE gt_session query keyed by
        # (code, challenge_version_id), and compute the stage max ONCE per stage,
        # instead of one GT session + stage-max query per submission (N+1).
        # Same shape for the rejects below.
        accepts = (
            session.execute(
                text(
                    "SELECT s.id, s.team_id, s.challenge_version_id, e.tenant_id "
                    "FROM app.submissions s JOIN app.events e ON e.id = s.event_id "
                    "WHERE s.stage_id = CAST(:s AS uuid) AND s.status IN ('decided','matched_auto','ledgered') "
                    "AND s.kind IN ('bug_report', 'level_report') AND s.matched_bug_code IS NOT NULL"
                ),
                {"s": stage_id},
            )
            .mappings()
            .all()
        )
        accept_ids = [str(a["id"]) for a in accepts]
        # award units are claimed per submission; one submission can hold several
        claims_by_sub: dict[str, list[str]] = {}
        # (REM-071) one batch query for which (submission, unit) pairs already
        # have code_review, instead of one _has_component round trip per unit
        done_pairs: set[tuple[str, str]] = set()
        if accept_ids:
            for sid, unit in session.execute(
                text(
                    "SELECT submission_id::text AS sid, award_unit_id FROM app.award_claims "
                    "WHERE submission_id IN (SELECT unnest(CAST(:sids AS uuid[])))"
                ),
                {"sids": accept_ids},
            ):
                claims_by_sub.setdefault(sid, []).append(unit)
            done_pairs = {
                (str(r[0]), str(r[1]))
                for r in session.execute(
                    text(
                        "SELECT submission_id::text AS sid, award_unit_id FROM app.score_ledger_entries "
                        "WHERE component = 'code_review' AND kind = 'award' "
                        "AND submission_id IN (SELECT unnest(CAST(:sids AS uuid[])))"
                    ),
                    {"sids": accept_ids},
                )
            }
        pending_units: list[tuple[object, str]] = []
        for a in accepts:
            sid = str(a["id"])
            for unit_id in claims_by_sub.get(sid, []):
                if (sid, unit_id) not in done_pairs:
                    pending_units.append((a, unit_id))
        gt_bug_points: dict[tuple[str, str], float] = {}
        if pending_units:
            with gt_session() as gts:
                bug_rows = (
                    gts.execute(
                        text(
                            "SELECT b.code, b.challenge_version_id::text AS cid, b.points FROM gt.gt_bugs b "
                            "WHERE (b.code, b.challenge_version_id) IN "
                            "(SELECT unnest(CAST(:codes AS varchar[])) AS code, unnest(CAST(:cids AS uuid[])) AS cid)"
                        ),
                        {
                            "codes": [unit for _, unit in pending_units],
                            "cids": [str(a["challenge_version_id"]) for a, _ in pending_units],
                        },
                    )
                    .mappings()
                    .all()
                )
            for br in bug_rows:
                gt_bug_points[(br["code"], br["cid"])] = float(br["points"])
        version_ids = [
            str(v)
            for v in session.execute(
                text("SELECT DISTINCT challenge_version_id FROM app.assignments WHERE stage_id = CAST(:s AS uuid)"),
                {"s": stage_id},
            ).scalars()
        ]
        with gt_session() as gts_max:
            stage_max = _stage_max_points(gts_max, version_ids)
        for a, unit_id in pending_units:
            bug_points = gt_bug_points.get((unit_id, str(a["challenge_version_id"])), 0.0)
            pts = compute_award_points(
                bug_points, weights, test_fraction=0.0, review_quality=default_review_quality, evidence_quality=0.0
            )
            add_ledger_entry(
                session,
                tenant_id=str(a["tenant_id"]),
                event_id=str(stage["event_id"]),
                stage_id=stage_id,
                team_id=str(a["team_id"]),
                submission_id=str(a["id"]),
                award_unit_id=unit_id,
                component="code_review",
                kind="award",
                points=pts["code_review"],
                reason_code="RELEASE_DEFAULT",
                note=f"default review quality {default_review_quality} applied at release (disputable)",
                dedupe_award=True,
            )
        for a in accepts:
            # any accept holding claims moves to ledgered/SCORED, including ones
            # whose code_review entry predates the release
            if claims_by_sub.get(str(a["id"])):
                session.execute(
                    text(
                        "UPDATE app.submissions SET status='ledgered', evaluation_state='SCORED' WHERE id = CAST(:sid AS uuid)"
                    ),
                    {"sid": str(a["id"])},
                )

        # 2. Apply false-positive penalties once per team. The component check
        # makes the idempotency condition explicit in addition to the reason code.
        if float(penalty_cfg.get("fp_factor", 0)) > 0:
            rejects = (
                session.execute(
                    text(
                        "SELECT s.team_id, e.tenant_id, count(*) AS n FROM app.submissions s JOIN app.events e ON e.id = s.event_id "
                        "WHERE s.stage_id = CAST(:s AS uuid) AND s.status = 'rejected_auto' AND s.kind IN ('bug_report', 'level_report') GROUP BY s.team_id, e.tenant_id"
                    ),
                    {"s": stage_id},
                )
                .mappings()
                .all()
            )
            for row in rejects:
                existing = session.execute(
                    text(
                        "SELECT 1 FROM app.score_ledger_entries WHERE stage_id = CAST(:s AS uuid) "
                        "AND team_id = CAST(:t AS uuid) AND component = 'penalty' "
                        "AND reason_code = 'INVALID_REPORT_PENALTY' LIMIT 1"
                    ),
                    {"s": stage_id, "t": str(row["team_id"])},
                ).first()
                if existing:
                    continue
                penalty_each = severity_points["low"] * float(penalty_cfg.get("fp_factor", 0.25))
                # (REM-071) stage_max is computed once per stage above, not per team
                cap = stage_max * float(penalty_cfg.get("cap_fraction", 0.2))
                penalty_total = min(penalty_each * int(row["n"]), cap)
                if penalty_total > 0:
                    add_ledger_entry(
                        session,
                        tenant_id=str(row["tenant_id"]),
                        event_id=str(stage["event_id"]),
                        stage_id=stage_id,
                        team_id=str(row["team_id"]),
                        component="penalty",
                        kind="penalty",
                        points=-penalty_total,
                        reason_code="INVALID_REPORT_PENALTY",
                        note=f"{int(row['n'])} invalid report(s), capped at {cap:.1f}",
                    )

        # 3. Publish all per-submission results and the stage marker in one
        # transaction. The public snapshot is queued in this same transaction.
        session.execute(
            text(
                "UPDATE app.submissions SET feedback_released = true, points_visible = COALESCE(("
                "SELECT SUM(l.points) FROM app.score_ledger_entries l "
                "WHERE l.submission_id = app.submissions.id), 0) "
                "WHERE stage_id = CAST(:s AS uuid)"
            ),
            {"s": stage_id},
        )
        session.execute(
            text(
                "UPDATE app.stages SET results_published_at = COALESCE(results_published_at, now()) "
                "WHERE id = CAST(:s AS uuid)"
            ),
            {"s": stage_id},
        )
        # Optional auto-accept confirmations are moot once the release default
        # has been applied; close them so the reviewer queue never lists work
        # that can no longer be decided.
        session.execute(
            text(
                "UPDATE app.review_items ri SET status='decided' FROM app.submissions s "
                "WHERE s.id = ri.submission_id AND s.stage_id = CAST(:s AS uuid) "
                "AND ri.status <> 'decided' AND COALESCE(ri.reason, '') = 'auto_accept_confirm'"
            ),
            {"s": stage_id},
        )
        jobs.enqueue(session, "refresh_leaderboard", {"stage_id": stage_id, "visibility": "public"})


def _stage_max_points(gts, version_ids: list[str]) -> float:
    """Sum of GT bug points for a stage's challenge versions, via the GT session.

    GT schema reads MUST go through the gt_admin session (AGENTS.md trust
    boundary; the app_api role cannot read gt at all). The caller resolves
    the stage's challenge version ids from the app schema first.
    """
    if not version_ids:
        return 0.0
    rows = gts.execute(
        text(
            "SELECT COALESCE(SUM(points), 0) FROM gt.gt_bugs "
            "WHERE challenge_version_id IN (SELECT unnest(CAST(:v AS uuid[])))"
        ),
        {"v": version_ids},
    ).scalar_one()
    return float(rows or 0)


@jobs.handler("refresh_leaderboard")
def refresh_leaderboard(payload: dict) -> None:
    # MANUAL-REVALIDATION (REM-062): terminal-state (RELEASED→FINAL, DISPUTED→RESOLVED) and DB-time cutoff semantics need contract tests.
    stage_id = payload["stage_id"]
    visibility = payload.get("visibility")
    with app_session() as session:
        stage = (
            session.execute(
                text(
                    "SELECT id, status, config, event_id, results_published_at FROM app.stages WHERE id = CAST(:s AS uuid)"
                ),
                {"s": stage_id},
            )
            .mappings()
            .first()
        )
        if stage is None:
            return
        # A released status alone is not proof that publication completed.
        # Never let a leaderboard refresh invoke release scoring or expose an
        # unpublished stage.
        if stage["status"] in ("released", "final") and stage["results_published_at"] is None:
            return
        cfg = stage["config"] or {}
        if visibility is None:
            mode = cfg.get("leaderboard_mode", "hidden")
            visibility = "public" if mode == "live" else "restricted"
        if stage["status"] not in ("released", "final"):
            visibility = "restricted"
        teams = session.execute(
            text("SELECT id, name FROM app.teams WHERE event_id = CAST(:e AS uuid)"),
            {"e": str(stage["event_id"])},
        ).all()
        team_names = {str(t[0]): t[1] for t in teams}
        invalid = dict(
            session.execute(
                text(
                    "SELECT team_id, count(*) FROM app.submissions WHERE stage_id = CAST(:s AS uuid) AND status = 'rejected_auto' AND kind = 'bug_report' GROUP BY team_id"
                ),
                {"s": stage_id},
            ).all()
        )
        invalid = {str(k): int(v) for k, v in invalid.items()}
        last_accepted_rows = session.execute(
            text(
                "SELECT l.team_id, MAX(s.received_at) FROM app.score_ledger_entries l "
                "JOIN app.submissions s ON s.id = l.submission_id "
                "WHERE l.stage_id = CAST(:s AS uuid) AND l.component <> 'penalty' GROUP BY l.team_id"
            ),
            {"s": stage_id},
        ).all()
        last_accepted = {str(r[0]): r[1] for r in last_accepted_rows if r[1] is not None}
        board = build_leaderboard(
            session,
            event_id=str(stage["event_id"]),
            stage_id=stage_id,
            team_names=team_names,
            invalid_counts=invalid,
            last_accepted_at=last_accepted,
        )
        save_snapshot(session, event_id=str(stage["event_id"]), stage_id=stage_id, payload=board, visibility=visibility)


@jobs.handler("dispatch_outbox")
def dispatch_outbox(payload: dict) -> None:
    # DEFERRED v2 (REM-016): real delivery sink (SSE) not yet implemented; delivered_at only set on acknowledged delivery.
    with app_session() as session:
        rows = session.execute(
            text("SELECT id FROM app.outbox_events WHERE delivered_at IS NULL LIMIT 100 FOR UPDATE SKIP LOCKED")
        ).all()
        for r in rows:
            # attempts counts tried dispatches only; delivered_at stays NULL until a
            # real consumer (SSE /v1/stream) acknowledges delivery: see the note above.
            session.execute(
                text("UPDATE app.outbox_events SET attempts = attempts + 1 WHERE id = CAST(:id AS uuid)"),
                {"id": str(r[0])},
            )
