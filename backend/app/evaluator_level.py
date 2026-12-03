"""Evaluation for four-level submissions (job handlers).

`evaluate_level_submission` processes one level submission:

- kind `level_report` (Levels 1-2): every flag inside the payload is matched
  deterministically against the frozen ground truth for the team's challenge
  version, scoped to the submission's level. Level 1 flags use the v1
  `decide()` engine; Level 2 always uses `decide_multi()`, whose
  location_coverage gate keeps a single-location (symptom-only) report from
  auto-accepting a chain award. Award claims keep the
  exactly-once guarantee: UNIQUE (stage, team, award_unit) means one award per
  team per bug, so a teammate's matching report cannot double-award.
- kind `level_artifact` (Levels 3-4): functional correctness is decided by
  organizer-run hidden tests and human review (ADR-019), so this handler opens
  a review item with the artifact reference and claims the stage's
  repair-ticket award units (stage config `repair_tickets`, expansion spec
  6.1); components are then paid by the existing review and test-results
  paths. A missing/empty unit plan or an unresolvable ticket claims nothing
  and appends an audit note (fail closed, never a zero-point award).

This module never trusts client verdicts and never touches participant-facing
responses: verdicts stay hidden until feedback release, exactly like the v1
flow (AGENTS.md invariant 6).
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from . import jobs
from .audit import audit_write
from .db import app_session, gt_session
from .matching import decide, decide_multi
from .scoring import add_ledger_entry, claim_award_unit, compute_award_points


def _submission(session, submission_id: str):
    return (
        session.execute(
            text(
                "SELECT s.id, s.kind, s.payload, s.status, s.stage_id, s.event_id, s.team_id, s.author_id, "
                "s.challenge_version_id, s.received_at, e.tenant_id, st.config AS stage_config, "
                "st.kind AS stage_kind, st.ordinal AS stage_ordinal, "
                "e.config AS event_config FROM app.submissions s "
                "JOIN app.stages st ON st.id = s.stage_id JOIN app.events e ON e.id = s.event_id "
                "WHERE s.id = CAST(:sid AS uuid)"
            ),
            {"sid": submission_id},
        )
        .mappings()
        .first()
    )


def _candidates_for_version(gt_session_, challenge_version_id: str, level: int):
    """Candidate bugs for one challenge version, scoped to the submission's
    level (expansion spec 1.4). Rows with level NULL are legacy fixtures and
    stay matchable on every level, which keeps older seeded catalogs working.
    Same candidate shape as the v1 evaluator (gt schema, restricted engine)."""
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
                "WHERE b.challenge_version_id = CAST(:c AS uuid) AND (b.level IS NULL OR b.level = :lvl)"
            ),
            {"c": challenge_version_id, "lvl": level},
        )
        .mappings()
        .all()
    )
    from .matching import GtBugView, GtLocation

    out = []
    for r in rows:
        out.append(
            GtBugView(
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
        )
    return out


def _claim_artifact_award_units(session, sub) -> None:
    """Claim the level stage's repair-ticket award units for an artifact
    submission (reopened AUD-002, expansion spec 6.1).

    The award-unit plan is the stage config's ``repair_tickets`` (Levels 3/4
    score the repair set); base points for one ticket are the SUM of the
    gt.gt_bugs rows carrying that ticket for the submission's frozen challenge
    version (resolved in the gt session: the app_api role cannot read gt).
    Fail-closed rules (DEVANSH spec 6.3): a missing/empty unit plan, or a
    ticket with no positive-base gt rows for this version, claims nothing for
    that unit and appends an audit note instead — never a zero-point award.
    Claims reuse the shared claim_award_unit uniqueness path, so duplicate job
    delivery is a no-op: existing claims for (stage, team, unit) are pre-read
    exactly like the level_report path, and a losing concurrent claimer simply
    sees False from the ON CONFLICT insert (REM-053).

    Points are NOT paid here: the functional_test component is paid by
    apply_test_results from per-ticket results, code_review/evidence_report by
    the accepted-review path. This handler only secures the claims.
    """
    submission_id = str(sub["id"])
    stage_id = str(sub["stage_id"])
    team_id = str(sub["team_id"])
    event_id = str(sub["event_id"])
    challenge_version_id = str(sub["challenge_version_id"])
    unit_plan = (sub["stage_config"] or {}).get("repair_tickets") or []
    if not unit_plan:
        # Fail closed: the review still decides acceptance, but no award unit
        # can be claimed from an unplanned stage, so nothing can score yet.
        audit_write(
            session,
            actor_id=None,
            actor_role="system",
            action="scoring.artifact_unit_plan_missing",
            entity_type="submission",
            entity_id=submission_id,
            request_id="evaluator",
            details={
                "stage_id": stage_id,
                "reason": "stage config carries no repair_tickets award-unit plan",
            },
            event_scope=f"event:{event_id}",
        )
        return
    resolvable: set[str] = set()
    unknown: list[str] = []
    from .evaluator import _ticket_base_points

    with gt_session() as gts:
        for ticket in unit_plan:
            pts = _ticket_base_points(gts, challenge_version_id, str(ticket))
            # unknown (zero rows) or zero-base unit: fail closed for this unit
            # only — claiming it would strand an award that can never produce
            # a non-zero ledger row.
            if pts is not None and pts > 0:
                resolvable.add(str(ticket))
            else:
                unknown.append(str(ticket))
    if unknown:
        audit_write(
            session,
            actor_id=None,
            actor_role="system",
            action="scoring.artifact_unit_unresolvable",
            entity_type="submission",
            entity_id=submission_id,
            request_id="evaluator",
            details={
                "stage_id": stage_id,
                "units": unknown,
                "reason": "no gt.gt_bugs rows with positive base points for this challenge version",
            },
            event_scope=f"event:{event_id}",
        )
    awarded = {
        r[0]
        for r in session.execute(
            text(
                "SELECT award_unit_id FROM app.award_claims WHERE stage_id = CAST(:s AS uuid) "
                "AND team_id = CAST(:t AS uuid)"
            ),
            {"s": stage_id, "t": team_id},
        ).all()
    }
    for ticket in sorted(resolvable):
        if ticket in awarded:
            # duplicate job delivery (or a teammate's artifact) already holds
            # the unit: UNIQUE (stage, team, award_unit) makes re-claiming a no-op
            continue
        try:
            with session.begin_nested():
                claim_award_unit(
                    session,
                    event_id=event_id,
                    stage_id=stage_id,
                    team_id=team_id,
                    award_unit_id=ticket,
                    submission_id=submission_id,
                )
        except IntegrityError:
            # Savepoint rolled back; a concurrent duplicate evaluation job won
            # the claim between the pre-read and the insert (REM-053). The
            # delivery stays a harmless retry, never a crashed job.
            continue


@jobs.handler("evaluate_level_submission")
def evaluate_level_submission(payload: dict) -> None:
    submission_id = payload["submission_id"]
    with app_session() as session:
        sub = _submission(session, submission_id)
        if sub is None:
            raise ValueError(f"submission {submission_id} not found")
        if sub["kind"] not in ("level_artifact", "level_report"):
            # Unsupported kind: do not touch evaluation_state.
            return
        stage_gate = session.execute(
            text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
            {"s": str(sub["stage_id"])},
        ).first()
        if stage_gate is None or stage_gate[0] is not None:
            # Publication-marker gate (ADR-021): every score-affecting handler
            # serializes on the stage row. A legacy released stage with a NULL
            # marker stays workable so its release blockers can clear.
            return
        session.execute(
            text("UPDATE app.submissions SET evaluation_state = 'EVALUATING' WHERE id = CAST(:sid AS uuid)"),
            {"sid": submission_id},
        )
        if sub["kind"] == "level_artifact":
            existing = session.execute(
                text("SELECT 1 FROM app.review_items WHERE submission_id = CAST(:sid AS uuid) AND status <> 'decided'"),
                {"sid": submission_id},
            ).first()
            if not existing:
                session.execute(
                    text(
                        "INSERT INTO app.review_items (id, submission_id, priority, reason) "
                        "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), 3, 'level_artifact')"
                    ),
                    {"id": str(uuid.uuid4()), "sid": submission_id},
                )
            # AUD-002: claim the stage's repair-ticket award units so the
            # accepted-review and test-results paths have something to pay.
            # Fail-closed plans keep NEEDS_REVIEW with zero claims (see
            # _claim_artifact_award_units); review still decides acceptance.
            _claim_artifact_award_units(session, sub)
            session.execute(
                text("UPDATE app.submissions SET evaluation_state = 'NEEDS_REVIEW' WHERE id = CAST(:sid AS uuid)"),
                {"sid": submission_id},
            )
            return
        team_id = str(sub["team_id"])
        stage_id = str(sub["stage_id"])
        event_id = str(sub["event_id"])
        challenge_version_id = str(sub["challenge_version_id"])
        stage_cfg = sub["stage_config"] or {}
        rule_set = {
            "max_span": stage_cfg.get("max_span", 25),
            "location_tolerance_lines": stage_cfg.get("location_tolerance_lines", 2),
            "min_description_chars": 20,
        }
        payload_data = sub["payload"] or {}
        flags = payload_data.get("flags") or []
        awarded = {
            r[0]
            for r in session.execute(
                text(
                    "SELECT award_unit_id FROM app.award_claims WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid)"
                ),
                {"s": stage_id, "t": team_id},
            ).all()
        }
        existing_flags = {
            int(r["flag_index"]): dict(r)
            for r in session.execute(
                text(
                    "SELECT flag_index, outcome, matched_bug_code FROM app.submission_flag_results "
                    "WHERE submission_id = CAST(:sid AS uuid)"
                ),
                {"sid": submission_id},
            )
            .mappings()
            .all()
        }
        # AUD-022: the level ordinal is server-owned. It comes from the
        # persisted stage row (stage kind + ordinal), never from the mutable
        # submission payload or the job payload: a forged payload must not
        # choose which ground-truth level is searched. A submission not
        # attached to a valid level stage fails closed (ValueError ->
        # dead-letter) instead of falling back to Level 1.
        if sub["stage_kind"] != "level" or sub["stage_ordinal"] is None:
            raise ValueError(
                f"submission {submission_id} is not attached to a level stage "
                f"(stage_kind={sub['stage_kind']!r}, stage_ordinal={sub['stage_ordinal']!r}); "
                "refusing to derive a level from payload data (AUD-022)"
            )
        try:
            level_no = int(sub["stage_ordinal"])
        except (TypeError, ValueError) as err:
            raise ValueError(
                f"submission {submission_id} is attached to a level stage with an invalid "
                f"ordinal {sub['stage_ordinal']!r} (AUD-022)"
            ) from err
        if level_no < 1:
            raise ValueError(
                f"submission {submission_id} is attached to a level stage with an out-of-range "
                f"ordinal {level_no} (AUD-022)"
            )

    with gt_session() as gts:
        candidates = _candidates_for_version(gts, challenge_version_id, level_no)

    outcomes: list[str] = []
    first_matched_code: str | None = None
    with app_session() as session:
        for idx, flag in enumerate(flags):
            if idx in existing_flags:
                prev = existing_flags[idx]
                outcomes.append(prev["outcome"])
                if first_matched_code is None and prev["matched_bug_code"]:
                    first_matched_code = prev["matched_bug_code"]
                continue
            locations = flag.get("locations") or []
            report_text = f"{flag.get('description') or ''} {flag.get('evidence') or ''}"
            if level_no >= 2:
                # Level 2 always routes through decide_multi, even for a single
                # location: location_coverage is the anti-symptom gate, and a
                # one-location report must never auto-accept a chain award
                # (expansion spec 5.1). decide_multi handles 1..N locations.
                # MANUAL-REVALIDATION (REM-013): multi-flag matching needs a blind-validation
                # precision gate before production trust.
                decision = decide_multi(
                    locations,
                    report_text,
                    flag.get("category") or "",
                    candidates,
                    rule_set,
                    awarded,
                )
            else:
                single = locations[0] if locations else {}
                report = {
                    "file_path": single.get("file_path") or flag.get("file_path") or "",
                    "line_start": single.get("line_start") or 0,
                    "line_end": single.get("line_end") or 0,
                    "description": flag.get("description") or "",
                    "evidence": flag.get("evidence") or "",
                    "category": flag.get("category") or "",
                }
                decision = decide(report, candidates, rule_set, awarded)
            outcome = decision.outcome
            matched_code = decision.bug.code if decision.bug is not None else None
            claimed_award = False
            if outcome == "accept_full" and decision.bug is not None:
                bug = decision.bug
                # REM-053: a concurrent duplicate evaluation job can hit the same unique
                # constraint between our pre-read and the insert; treat that as
                # already-claimed (idempotent retry), never a crashed job.
                try:
                    with session.begin_nested():
                        claimed = claim_award_unit(
                            session,
                            event_id=event_id,
                            stage_id=stage_id,
                            team_id=team_id,
                            award_unit_id=bug.code,
                            submission_id=submission_id,
                        )
                except IntegrityError:
                    # Savepoint rolled back; the outer transaction stays usable.
                    # REM-053 correction: record THIS flag's duplicate outcome
                    # (the previous flag's outcome must stay untouched) and its
                    # submission_flag_results row so the aggregate status is right.
                    outcomes.append("duplicate")
                    session.execute(
                        text(
                            "INSERT INTO app.submission_flag_results "
                            "(id, submission_id, flag_index, outcome, matched_bug_code, "
                            "location_score, category_score, alias_evidence, claimed_award) "
                            "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), :idx, 'duplicate', :mbc, :ls, :cs, :ae, false) "
                            "ON CONFLICT (submission_id, flag_index) DO NOTHING"
                        ),
                        {
                            "id": str(uuid.uuid4()),
                            "sid": submission_id,
                            "idx": idx,
                            "mbc": matched_code,
                            "ls": round(float(decision.features.location_score), 4),
                            "cs": round(float(decision.features.category_score), 4),
                            "ae": round(float(decision.features.alias_evidence), 4),
                        },
                    )
                    continue
                if claimed:
                    claimed_award = True
                    awarded.add(bug.code)
                    if first_matched_code is None:
                        first_matched_code = bug.code
                    weights = (
                        (sub["event_config"] or {})
                        .get("scoring", {})
                        .get("weights", {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2})
                    )
                    points = compute_award_points(
                        float(bug.points),
                        weights,
                        test_fraction=0.0,
                        review_quality=0.0,
                        evidence_quality=max(decision.features.alias_evidence, 0.6),
                    )
                    add_ledger_entry(
                        session,
                        tenant_id=str(sub["tenant_id"]),
                        event_id=event_id,
                        stage_id=stage_id,
                        team_id=team_id,
                        submission_id=submission_id,
                        award_unit_id=bug.code,
                        component="evidence_report",
                        kind="award",
                        points=points["evidence_report"],
                        reason_code="MATCH_FULL",
                        note=f"bug={bug.code} L={decision.features.location_score:.2f} C={decision.features.category_score:.2f} A={decision.features.alias_evidence:.2f}",
                        dedupe_award=True,
                    )
                    jobs.enqueue(
                        session,
                        "create_review_item",
                        {"submission_id": submission_id, "reason": "auto_accept_confirm", "priority": 7},
                    )
                else:
                    outcome = "duplicate"
            elif outcome in ("accept_partial", "needs_review") and decision.bug is not None:
                jobs.enqueue(
                    session,
                    "create_review_item",
                    {"submission_id": submission_id, "reason": f"level{level_no}_{outcome}", "priority": 5},
                )
            outcomes.append(outcome)
            session.execute(
                text(
                    "INSERT INTO app.submission_flag_results "
                    "(id, submission_id, flag_index, outcome, matched_bug_code, "
                    "location_score, category_score, alias_evidence, claimed_award) "
                    "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), :idx, :out, :mbc, :ls, :cs, :ae, :ca) "
                    "ON CONFLICT (submission_id, flag_index) DO NOTHING"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "sid": submission_id,
                    "idx": idx,
                    "out": outcome,
                    "mbc": matched_code,
                    "ls": round(float(decision.features.location_score), 4),
                    "cs": round(float(decision.features.category_score), 4),
                    "ae": round(float(decision.features.alias_evidence), 4),
                    "ca": claimed_award,
                },
            )
        # aggregate the LEVEL submission status (verdict detail stays hidden until release)
        if any(o == "accept_full" for o in outcomes):
            new_status = "matched_auto"
            eval_state = "SCORED"
        elif any(o in ("accept_partial", "needs_review") for o in outcomes):
            new_status = "needs_review"
            eval_state = "SCORED"
        elif outcomes and all(o == "duplicate" for o in outcomes):
            new_status = "duplicate"
            eval_state = "SCORED"
        elif outcomes and all(o in ("reject_invalid", "duplicate") for o in outcomes):
            new_status = "rejected_auto"
            eval_state = "SCORED"
        else:
            new_status = "received"  # explicit empty submission: nothing to match
            eval_state = "SCORED"
        session.execute(
            text(
                "UPDATE app.submissions SET status = :st, "
                "matched_bug_code = COALESCE(matched_bug_code, :mbc), "
                "evaluation_state = :es "
                "WHERE id = CAST(:sid AS uuid)"
            ),
            {"st": new_status, "mbc": first_matched_code, "es": eval_state, "sid": submission_id},
        )
        from .scoring import finalize_submission_score

        finalize_submission_score(
            session,
            submission_id=submission_id,
            stage_id=stage_id,
            team_id=team_id,
            event_id=event_id,
            author_id=str(sub["author_id"]),
            tenant_id=str(sub["tenant_id"]),
            received_at=sub["received_at"],
            kind=sub["kind"],
        )
