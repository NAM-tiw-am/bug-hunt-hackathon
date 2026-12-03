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
import uuid

from sqlalchemy import text

from . import jobs
from .audit import audit_write
from .db import app_session, gt_session
from .matching import GtBugView, GtLocation, decide
from .review_decisions import REVIEW_DECISION_OUTCOMES
from .scoring import add_ledger_entry, build_leaderboard, claim_award_unit, compute_award_points, save_snapshot


def _submission(session, submission_id: str):
    return (
        session.execute(
            text(
                "SELECT s.id, s.kind, s.payload, s.status, s.stage_id, s.event_id, s.team_id, s.author_id, "
                "s.challenge_version_id, s.flag_code, s.received_at, e.tenant_id, st.config AS stage_config, "
                "st.rule_set_hash, e.config AS event_config "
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


def _ticket_base_points(gts, challenge_version_id: str, ticket: str) -> float | None:
    """Base points of one repair-ticket award unit (Levels 3/4, AUD-002): the
    SUM of the gt.gt_bugs rows carrying that ticket for the submission's frozen
    challenge version. GT reads go through the gt_admin session (AGENTS.md
    trust boundary; app_api cannot read gt at all).

    Returns None when the ticket has no rows for the version (unknown unit):
    callers fail closed for that unit instead of paying a zero-point award.
    """
    row = (
        gts.execute(
            text(
                "SELECT count(*) AS n, COALESCE(SUM(points), 0) AS pts FROM gt.gt_bugs "
                "WHERE challenge_version_id = CAST(:v AS uuid) AND ticket = :t"
            ),
            {"v": challenge_version_id, "t": ticket},
        )
        .mappings()
        .first()
    )
    if int(row["n"]) == 0:
        return None
    return float(row["pts"])


def _artifact_review_qualities(rubric: dict) -> tuple[float, float]:
    """Map the five-axis review rubric onto artifact review/evidence qualities.

    provisional artifact rubric mapping; owner ratification pending (DEVANSH
    spec Q2). The recorded rubric (routers/review.py RubricScores) carries
    functionality, root_cause, code_quality, testing and evidence, each already
    normalized to 0..1 at the API boundary; direct rubric rows are clamped here
    so the ledger can never hold an out-of-range factor.

      review_quality   = mean of the available axes among (functionality,
                         root_cause, code_quality, testing)
      evidence_quality = the evidence axis, floored at 0.0 (the unplanned_valid
                         max(..., 0.6) floor deliberately does NOT apply)

    accept_full applies no extra floor and accept_partial halves only the
    review quality (mirroring the legacy behavior); the caller owns both
    decision rules. The kind='bug_report'/'level_report' formula
    (code_quality*0.4 + root_cause*0.6 with its 0.5 floor) is untouched, and no
    scoring weight is changed by this mapping.
    """

    def _norm(value) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    review_axes = ("functionality", "root_cause", "code_quality", "testing")
    available = [_norm(rubric[axis]) for axis in review_axes if rubric.get(axis) is not None]
    review_quality = sum(available) / len(available) if available else 0.0
    return review_quality, _norm(rubric.get("evidence"))


# MANUAL-REVALIDATION (REM-013): auto-accept thresholds need a measured blind-validation precision gate before production trust; decide/decide_multi are deterministic but uncalibrated.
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
        weights = (
            (sub["event_config"] or {})
            .get("scoring", {})
            .get("weights", {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2})
        )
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
                session.execute(
                    text("UPDATE app.submissions SET status='duplicate' WHERE id = CAST(:sid AS uuid)"),
                    {"sid": submission_id},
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
            session.execute(
                text("UPDATE app.submissions SET status='duplicate' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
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
            session.execute(
                text("UPDATE app.submissions SET status='duplicate' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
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
    """AUD-002 stranding recovery: re-run award-unit claiming for teammates.

    The first-evaluated artifact of a team claims the stage's entire
    repair-ticket set; when that submission is later rejected, its claims are
    released, but artifacts teammates submitted in the meantime were evaluated
    against the full claim set and hold nothing — the freed units would stay
    stranded (rescore refuses non-bug_report kinds). After a rejected artifact
    releases its claims, every OTHER still-evaluable artifact submission of the
    same stage and team re-runs evaluate_level_submission, which is idempotent
    (existing claims are pre-read, the review-item insert is deduped) and
    re-claims the freed units.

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
                "reason": "rejected artifact released award-unit claims; sibling artifacts re-run their claim attempt",
            },
            event_scope=f"event:{rejected_sub['event_id']}",
        )
    return len(requeued)


# ANSWER-PACK (REM-007): rescore re-runs this deterministic evaluator via the admin-triggered rescore endpoint; the full answer-pack/candidate-bug escalation pipeline is deferred (owner decision).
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
        if decision in ("accept_full", "accept_partial"):
            claims = (
                session.execute(
                    text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:sid AS uuid)"),
                    {"sid": submission_id},
                )
                .scalars()
                .all()
            )
            weights = (
                (sub["event_config"] or {})
                .get("scoring", {})
                .get("weights", {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2})
            )
            if sub["kind"] == "level_artifact":
                # AUD-002: artifact claims are repair-ticket units; pay the
                # review and evidence components per claimed unit from the
                # provisional rubric mapping (see _artifact_review_qualities).
                # accept_full keeps review_quality as computed (no legacy 0.5
                # floor); accept_partial halves it below. functional_test is
                # NOT paid here: it comes from per-ticket test results.
                review_quality, evidence_quality = _artifact_review_qualities(rubric)
                if decision == "accept_partial":
                    review_quality *= 0.5
                for unit_id in sorted(str(u) for u in claims):
                    with gt_session() as gts:
                        bug_points = _ticket_base_points(gts, str(sub["challenge_version_id"]), unit_id)
                    if bug_points is None or bug_points <= 0:
                        # unknown/zero-base unit: nothing to pay, never a
                        # zero-point award row (fail closed, spec 6.3)
                        continue
                    pts = compute_award_points(
                        bug_points,
                        weights,
                        test_fraction=0.0,
                        review_quality=review_quality,
                        evidence_quality=evidence_quality,
                    )
                    if not _has_component(session, submission_id, "code_review", unit_id):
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
                            note=f"artifact review_quality={review_quality:.2f} rubric={json.dumps(rubric, default=str)[:300]}",
                            dedupe_award=True,
                        )
                    if not _has_component(session, submission_id, "evidence_report", unit_id):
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
                            reason_code=decision.upper(),
                            note=f"artifact evidence_quality={evidence_quality:.2f} rubric={json.dumps(rubric, default=str)[:300]}",
                            dedupe_award=True,
                        )
                session.execute(
                    text("UPDATE app.submissions SET status=:st WHERE id = CAST(:sid AS uuid)"),
                    # AUD-017/REM-050: the accept decision's submission status
                    # comes from the shared review_decisions mapping (same
                    # source as the review router).
                    {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
                )
            else:
                # legacy bug_report/level_report formula (unchanged): the review
                # quality is code_quality*0.4 + root_cause*0.6 with the floors
                # below; only the code_review component is paid here.
                review_quality = float(rubric.get("code_quality", 0)) * 0.4 + float(rubric.get("root_cause", 0)) * 0.6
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
                    # AUD-017/REM-050: shared decision mapping (decided).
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
            session.execute(
                text("UPDATE app.submissions SET status=:st WHERE id = CAST(:sid AS uuid)"),
                # AUD-017/REM-050: shared decision mapping (rejected_auto).
                {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
            )
            # AUD-002 stranding recovery: the released claims freed award
            # units that sibling artifacts evaluated against the full claim
            # set can never pick up on their own; give them a fresh
            # evaluation so they re-claim against the now-free units.
            if sub["kind"] == "level_artifact" and claim_rows:
                _requeue_artifact_claim_attempts(session, sub)
        elif decision == "unplanned_valid":
            # REM-012: a valid-but-unkeyed defect is treated as an accept and scored on
            # the spot (code_review + evidence_report from the reviewer rubric); the
            # submission and its review item land in terminal 'decided' states. The old
            # path re-enqueued create_review_item for the same submission forever.
            weights = (
                (sub["event_config"] or {})
                .get("scoring", {})
                .get("weights", {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2})
            )
            severity_points = {"low": 10, "medium": 20, "high": 30, "critical": 50}
            report = sub["payload"] or {}
            bug_points = float(severity_points.get(str(report.get("claimed_severity") or "medium"), 20))
            review_quality = max(
                float(rubric.get("code_quality", 0)) * 0.4 + float(rubric.get("root_cause", 0)) * 0.6, 0.5
            )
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
                    # AUD-017/REM-050: shared decision mapping (decided).
                    {"st": REVIEW_DECISION_OUTCOMES[decision].submission_status, "sid": submission_id},
                )
            else:
                # another team already holds the unit: terminal duplicate, no requeue
                session.execute(
                    text("UPDATE app.submissions SET status='duplicate' WHERE id = CAST(:sid AS uuid)"),
                    {"sid": submission_id},
                )
            # REM-012: every decision ends with the review item decided
            session.execute(
                text(
                    "UPDATE app.review_items SET status='decided' "
                    "WHERE submission_id = CAST(:sid AS uuid) AND status <> 'decided'"
                ),
                {"sid": submission_id},
            )
        elif decision == "needs_second_review":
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
    """Organizer-recorded functional test results for every claimed award unit.

    bug_report / level_report keep the legacy aggregate contract: one
    (tests_passed, tests_total) fraction pays every claimed unit. level_artifact
    submissions (AUD-002) carry per-ticket results instead
    (payload["tickets"] = [{ticket, tests_passed, tests_total}, ...]): each
    claimed repair-ticket unit is paid from its own recorded fraction, the
    aggregate fields are ignored, and unknown tickets are skipped with an audit
    note (recording never claims new units here).

    Append-only payment: the functional_test component for one (submission,
    award unit) is paid at most once via the 0005 dedupe partial unique index
    (dedupe_award=True), computed from the ticket fraction at FIRST payment.
    Re-recording refreshes app.submission_ticket_results (ON CONFLICT DO
    UPDATE) but never retro-changes or repeats an already-paid component.
    Units with no recorded ticket, a zero fraction, or unknown/zero base points
    pay no functional component at all (never a zero-point award row).
    """
    submission_id = payload["submission_id"]
    ticket_results = payload.get("tickets")
    passed = total = None
    if ticket_results is None:
        # legacy aggregate contract (bug_report / level_report): parsed exactly
        # as before so existing payloads behave byte-identically.
        passed, total = int(payload["tests_passed"]), int(payload["tests_total"])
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
        claims = (
            session.execute(
                text("SELECT award_unit_id FROM app.award_claims WHERE submission_id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
            .scalars()
            .all()
        )
        weights = (
            (sub["event_config"] or {})
            .get("scoring", {})
            .get("weights", {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2})
        )
        if sub["kind"] == "level_artifact":
            _pay_artifact_test_results(
                session, sub, claims, weights, ticket_results, recorded_by=payload.get("actor_id")
            )
        else:
            for unit_id in claims:
                if _has_component(session, submission_id, "functional_test", unit_id):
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


def _pay_artifact_test_results(session, sub, claims, weights, ticket_results, *, recorded_by: str | None) -> None:
    """Per-ticket functional_test payment for level_artifact submissions (AUD-002).

    Each claimed repair-ticket unit is paid once from its own recorded
    fraction (see apply_test_results for the append-only payment contract).
    """
    submission_id = str(sub["id"])
    if not ticket_results:
        # fail closed: the recording endpoint validates and passes per-ticket
        # results, so a queue payload without them is a contract violation —
        # dead-letter it instead of silently scoring the artifact zero.
        raise ValueError(
            f"apply_test_results for level_artifact submission {submission_id} requires per-ticket results"
        )
    # The recording endpoint validates every ticket against the stage's
    # repair-ticket plan (DEVANSH spec 6.4 req. 2), so a queue payload naming
    # a ticket outside that plan is a contract violation: dead-letter it
    # loudly instead of silently dropping part of the recorded set. A ticket
    # that IS in the plan but claimed by nobody keeps the audit-and-skip path
    # below (a planned-but-unresolvable unit never claims, by design).
    unit_plan = {str(t) for t in ((sub["stage_config"] or {}).get("repair_tickets") or [])}
    claimed = {str(u) for u in claims}
    fractions: dict[str, float] = {}
    recorded: dict[str, tuple[int, int]] = {}
    for result in ticket_results:
        ticket = str(result.get("ticket") or "")
        tests_passed, tests_total = int(result["tests_passed"]), int(result["tests_total"])
        if tests_total < 1 or tests_passed < 0 or tests_passed > tests_total:
            # the endpoint validates this; a malformed queue payload cannot be
            # paid and must fail loudly rather than fabricate a fraction
            raise ValueError(
                f"invalid per-ticket test result for {ticket!r}: {tests_passed}/{tests_total} "
                f"(submission {submission_id})"
            )
        if ticket not in unit_plan:
            raise ValueError(
                f"per-ticket test result names {ticket!r} which is not in the stage's "
                f"repair-ticket plan (submission {submission_id})"
            )
        if ticket not in claimed:
            # never claim new units here; an unknown ticket (not a claimed
            # award unit of this submission) is skipped with an audit note so
            # the operator can reconcile the plan (DEVANSH spec 6.4 req. 2)
            audit_write(
                session,
                actor_id=None,
                actor_role="system",
                action="scoring.artifact_ticket_unknown",
                entity_type="submission",
                entity_id=submission_id,
                request_id="evaluator",
                details={"ticket": ticket, "reason": "ticket is not a claimed award unit of this submission"},
                event_scope=f"event:{sub['event_id']}",
            )
            continue
        fractions[ticket] = tests_passed / tests_total
        recorded[ticket] = (tests_passed, tests_total)
        # persist/refresh the deterministic per-ticket result record; the row
        # is refreshable, the ledger payment above/below is not
        session.execute(
            text(
                "INSERT INTO app.submission_ticket_results "
                "(id, submission_id, ticket, tests_passed, tests_total, recorded_by) "
                "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), :ticket, :p, :t, CAST(:rb AS uuid)) "
                "ON CONFLICT (submission_id, ticket) DO UPDATE SET "
                "tests_passed = EXCLUDED.tests_passed, tests_total = EXCLUDED.tests_total, "
                "recorded_by = EXCLUDED.recorded_by, recorded_at = now()"
            ),
            {
                "id": str(uuid.uuid4()),
                "sid": submission_id,
                "ticket": ticket,
                "p": tests_passed,
                "t": tests_total,
                "rb": recorded_by,
            },
        )
    for unit_id in sorted(claimed):
        if _has_component(session, submission_id, "functional_test", unit_id):
            continue
        fraction = fractions.get(unit_id)
        if fraction is None or fraction <= 0:
            # no recorded ticket (or a 0/N fraction) pays no functional
            # component: a zero-point award row would misrepresent the unit
            continue
        with gt_session() as gts:
            bug_points = _ticket_base_points(gts, str(sub["challenge_version_id"]), unit_id)
        if bug_points is None or bug_points <= 0:
            # unknown/zero-base unit: nothing to pay (claim-time fail-closed
            # guard; never a zero-point award)
            continue
        tests_passed, tests_total = recorded[unit_id]
        pts = compute_award_points(
            bug_points, weights, test_fraction=fraction, review_quality=0.0, evidence_quality=0.0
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
            note=f"ticket={unit_id} passed {tests_passed}/{tests_total}",
            dedupe_award=True,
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
        weights = (
            (stage["event_config"] or {})
            .get("scoring", {})
            .get("weights", {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2})
        )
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
