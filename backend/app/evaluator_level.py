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
from .db import app_session
from .db_gt import gt_session
from .matching import decide, decide_multi
from .scoring import DEFAULT_COMPONENT_WEIGHTS, add_ledger_entry, claim_award_unit, compute_award_points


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


@jobs.handler("evaluate_level_submission")
def evaluate_level_submission(payload: dict) -> None:
    # NOTE: the job payload's `level_no` field is intentionally ignored (the
    # enqueue sites still populate it for older-worker compatibility). AUD-022:
    # the level is derived from the submission's persisted stage row
    # (kind + ordinal) below, never from the payload.
    submission_id = payload["submission_id"]
    with app_session() as session:
        # --- tx1: read-only phase. NO locks are taken here (R4-H4): this
        # transaction commits before the claim transaction (tx2) opens, so a
        # team FOR UPDATE taken here would be released before any claim
        # happens and serialize nothing. All score-affecting writes and locks
        # live in tx2 below.
        sub = _submission(session, submission_id)
        if sub is None:
            raise ValueError(f"submission {submission_id} not found")
        if sub["kind"] not in ("level_artifact", "level_report"):
            # Unsupported kind: do not touch evaluation_state.
            return
        if sub["kind"] == "level_report":
            # Publication pre-gate (plain read, no lock): a published stage is
            # a no-op for this handler EVEN BEFORE the AUD-022 stage-kind
            # validation below, matching the pre-restructure ordering -
            # publication wins over dead-lettering, so a published stage can
            # never be disturbed by a stray evaluation job. The authoritative
            # FOR SHARE gate still runs in tx2 under the lock.
            published = session.execute(
                text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid)"),
                {"s": str(sub["stage_id"])},
            ).scalar_one_or_none()
            if published is not None:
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
            # AUD-022: the level ordinal is server-owned. It comes from the
            # persisted stage row (stage kind + ordinal), never from the
            # mutable submission payload or the job payload: a forged payload
            # must not choose which ground-truth level is searched. A
            # submission not attached to a valid level stage fails closed
            # (ValueError -> dead-letter) instead of falling back to Level 1.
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

    if sub["kind"] == "level_report":
        # The gt read stays OUTSIDE every app transaction: gt_session is a
        # separate engine/session, and ground-truth reads must never hold app
        # locks (REM-002 trust boundary; a gt read inside the claim
        # transaction would also hold the team lock across a second database
        # round trip for no benefit).
        with gt_session() as gts:
            candidates = _candidates_for_version(gts, challenge_version_id, level_no)

    outcomes: list[str] = []
    first_matched_code: str | None = None
    with app_session() as session:
        # --- tx2: the ONLY write transaction (R4-H4). The publication gate
        # (stage FOR SHARE) and the per-team FOR UPDATE both live HERE, in
        # the same transaction as the claim loop, so the team lock is held
        # while claims run. The previous shape took the team lock in tx1,
        # which committed before this transaction opened - the lock
        # serialized nothing while its comment claimed it did. Lock order
        # matches every other team locker: stage FOR SHARE first, then teams
        # FOR UPDATE.
        stage_gate = session.execute(
            text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
            {"s": str(sub["stage_id"])},
        ).first()
        if stage_gate is None or stage_gate[0] is not None:
            # Publication-marker gate (ADR-021): every score-affecting handler
            # serializes on the stage row. A legacy released stage with a NULL
            # marker stays workable so its release blockers can clear.
            return
        if sub["kind"] == "level_artifact":
            # Artifacts park for human review (ADR-019); their claiming and
            # payment happen in apply_review_outcome / apply_level_test_results,
            # which take their own locks. The team row is locked here so the
            # review-item exists-check + insert stays serialized against a
            # concurrent duplicate delivery of this same job (same order as
            # every other locker: stage already FOR SHARE above).
            session.execute(
                text("SELECT id FROM app.teams WHERE id = CAST(:tid AS uuid) FOR UPDATE"),
                {"tid": str(sub["team_id"])},
            )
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
            # R4-M6: only park when not already SCORED. A redelivered
            # evaluation job for an artifact whose review accept already
            # scored and finalized it must not flip evaluation_state back to
            # NEEDS_REVIEW (accepted artifacts would look unfinished forever).
            session.execute(
                text(
                    "UPDATE app.submissions SET evaluation_state = 'NEEDS_REVIEW' "
                    "WHERE id = CAST(:sid AS uuid) AND evaluation_state <> 'SCORED'"
                ),
                {"sid": submission_id},
            )
            return
        # R4-H4 (M1 lock parity): serialize the per-team claim loop like
        # _apply_level_artifact_accept does. Two same-team report submissions
        # whose flag lists name overlapping GT bug codes in different orders
        # can otherwise interleave their per-unit claims and deadlock
        # (REM-053's savepoint catches IntegrityError, not DeadlockDetected;
        # the job retries to convergence, so ledger integrity holds - this
        # lock removes the churn and makes first-come deterministic).
        session.execute(
            text("SELECT id FROM app.teams WHERE id = CAST(:tid AS uuid) FOR UPDATE"),
            {"tid": team_id},
        )
        session.execute(
            text("UPDATE app.submissions SET evaluation_state = 'EVALUATING' WHERE id = CAST(:sid AS uuid)"),
            {"sid": submission_id},
        )
        # Re-read the mutable inputs INSIDE the lock: the pre-claimed award
        # set and any previously recorded flag results may have changed since
        # the read phase (a concurrent same-team evaluation could have
        # committed claims between the two transactions).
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
                    weights = (sub["event_config"] or {}).get("scoring", {}).get("weights", DEFAULT_COMPONENT_WEIGHTS)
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
        # L-6 reviewer follow-up: when the aggregate label is 'duplicate'
        # (claim lost to a CONCURRENT delivery of the same level job), only a
        # still-evaluable submission may be relabeled — the concurrent winner
        # may have just marked this one matched_auto. Every other label keeps
        # the unconditional write (they are terminal upgrades, never
        # downgrades).
        session.execute(
            text(
                "UPDATE app.submissions SET status = :st, "
                "matched_bug_code = COALESCE(matched_bug_code, :mbc), "
                "evaluation_state = :es "
                "WHERE id = CAST(:sid AS uuid) "
                "AND (:st <> 'duplicate' OR status = ANY(CAST(:evaluable AS varchar[])))"
            ),
            {
                "st": new_status,
                "mbc": first_matched_code,
                "es": eval_state,
                "sid": submission_id,
                "evaluable": ["received", "needs_review", "in_review"],
            },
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
