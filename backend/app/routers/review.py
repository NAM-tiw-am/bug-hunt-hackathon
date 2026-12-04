"""Reviewer endpoints: claim from the queue, inspect the report, record a decision.

Decisions are auditable and route into the scoring ledger (ADM-RV-01..03,
ADM-RV-08). Participant content is served as plain text only (EVA-05); the UI
must never render it as HTML/Markdown.

DEC-6: every role check on this router is data-driven through
app/role_matrix.json (see deps.require_matrix_action). Reviewers may claim,
decide and release; organizers and admins are monitor-only (they keep the
queue and detail views) and there is no admin override on decisions.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..audit import audit_write
from ..db import app_session, db_now, uuid7
from ..deps import Principal, require_matrix_action
from ..errors import ApiError, require_reason
from ..jobs import enqueue
from ..review_decisions import (
    LEGAL_REVIEW_DECISIONS,
    REVIEW_DECISION_OUTCOMES,
    REVIEW_ITEM_DECIDED_STATUS,
    requeues_second_review,
)
from ..tenancy import require_tenant, tenant_filter_clause

router = APIRouter(tags=["review"])

CLAIM_TIMEOUT_MIN = 10

# DEC-6 role-matrix guards. Each factory call runs ONCE here, at module import
# (process boot): if role_matrix.json lacks one of these actions the router
# fails to import and the process refuses to boot (fail closed). Module-level
# Depends singletons also keep the default-argument expressions B008-clean.
_claim_guard = Depends(require_matrix_action("review.claim"))
_release_guard = Depends(require_matrix_action("review.release"))
_decide_guard = Depends(require_matrix_action("review.decide"))
_view_guard = Depends(require_matrix_action("review.view"))


def _encode_cursor(priority: int, created_at: datetime, item_id: str) -> str:
    """Opaque queue cursor: base64("priority|created_at|id") over the (priority, created_at, id) ASC order (REM-028)."""
    return base64.b64encode(f"{int(priority)}|{created_at.isoformat()}|{item_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[str, str, str]:
    """Decode a queue cursor; tampered tokens fail as VALIDATION_ERROR (REM-028)."""
    try:
        raw = base64.b64decode(cursor.encode(), validate=True).decode()
        cur_pri, cur_ts, cur_id = raw.split("|", 2)
        int(cur_pri)  # cursors are ints; anything else is tampered
        uuid.UUID(cur_id)
        datetime.fromisoformat(cur_ts)  # server cursors are isoformat(); anything else is tampered
    except ValueError as err:
        raise ApiError("VALIDATION_ERROR", details={"cursor": "Invalid cursor."}) from err
    return cur_pri, cur_ts, cur_id


@router.get("/review/queue")
def review_queue(
    p: Principal = _view_guard,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
    status: str | None = None,
    claimed_by: str | None = None,
):
    """Reviewer queue: tenant-scoped (REM-001), cursor-paginated with filters and a total (REM-028)."""
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        tenant_clause, tenant_bind = tenant_filter_clause("sub", tid)
        filter_clauses: list[str] = [tenant_clause]
        binds: dict = {"_tfilter": tenant_bind}
        if status:
            # Review fix (round 3, nit 7): a typo in the status filter used to
            # yield a silent empty page; validate the vocabulary and 422.
            if status not in ("open", "claimed", "decided"):
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"status": "Queue status filter must be one of: open, claimed, decided."},
                )
            filter_clauses.append("ri.status = :status")
            binds["status"] = status
        else:
            # Actionable queue rows only unless a status filter narrows it deliberately.
            filter_clauses.append("ri.status IN ('open','claimed')")
        if claimed_by:
            try:
                uuid.UUID(claimed_by)
            except ValueError as err:
                raise ApiError("VALIDATION_ERROR", details={"claimed_by": "Invalid reviewer id."}) from err
            filter_clauses.append("ri.claimed_by = CAST(:cb AS uuid)")
            binds["cb"] = claimed_by
        where = " AND ".join(filter_clauses)
        row_binds = {**binds, "n": limit}
        cursor_sql = ""
        if cursor:
            cur_pri, cur_ts, cur_id = _decode_cursor(cursor)
            # priority-first keyset cursor: strictly greater (priority, created_at, id)
            # tuples come after the cursor row.
            cursor_sql = (
                " AND (ri.priority, ri.created_at, ri.id) > "
                "(CAST(:cpri AS integer), CAST(:cts AS timestamptz), CAST(:cid AS uuid))"
            )
            row_binds["cpri"] = int(cur_pri)
            row_binds["cts"] = cur_ts
            row_binds["cid"] = cur_id
        rows = (
            s.execute(
                text(
                    "SELECT ri.id, ri.status, ri.priority, ri.created_at, ri.claimed_by, ri.claimed_at, "  # nosec B608  # where and cursor_sql are AND-joins of static column predicates (tenant_filter_clause uses a literal alias; cursor values bound via :cpri/:cts/:cid); user values bound via row_binds
                    "sub.id AS submission_id, sub.kind, sub.title, sub.file_path, sub.line_start, sub.line_end, "
                    "sub.category, sub.received_at, sub.status AS submission_status, "
                    "sub.flag_code IS NOT NULL AS has_flag "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    f"WHERE {where}{cursor_sql} ORDER BY ri.priority, ri.created_at, ri.id LIMIT :n"
                ),
                row_binds,
            )
            .mappings()
            .all()
        )
        # The total matches the filters only, never the cursor position (REM-028).
        total = s.execute(
            text(
                "SELECT count(*) FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "  # nosec B608  # where is the same AND-join of static column predicates used by the row query (no cursor_sql); user values bound via binds
                f"WHERE {where}"
            ),
            binds,
        ).scalar_one()
    items = []
    for r in rows:
        claimed_by_me = r["claimed_by"] is not None and str(r["claimed_by"]) == p.id
        items.append(
            {
                "review_item_id": str(r["id"]),
                "submission_id": str(r["submission_id"]),
                "kind": r["kind"],
                "title": r["title"],
                "file_path": r["file_path"],
                "line_range": [r["line_start"], r["line_end"]],
                "category": r["category"],
                "received_at": r["received_at"].isoformat(),
                "priority": r["priority"],
                "status": r["status"],
                "claimed_by_me": claimed_by_me,
            }
        )
    next_cursor = None
    if len(rows) >= limit:
        last = rows[-1]
        next_cursor = _encode_cursor(last["priority"], last["created_at"], str(last["id"]))
    return {"items": items, "next_cursor": next_cursor, "total": int(total)}


def _submission_has_open_second_review(s, submission_id: str) -> bool:
    """Final-review fix: once a needs_second_review decision opened the second
    task, a reviewer who already recorded a review on this submission must not
    touch ANY of its open items - including the reopened original item - or the
    two-person control would be self-confirmable."""
    return (
        s.execute(
            text(
                "SELECT 1 FROM app.review_items WHERE submission_id = CAST(:sid AS uuid) "
                "AND status <> :decided AND reason = 'needs_second_review' LIMIT 1"
            ),
            {"sid": submission_id, "decided": REVIEW_ITEM_DECIDED_STATUS},
        ).first()
        is not None
    )


@router.post("/review/items/{item_id}/claim")
def claim_item(item_id: str, request: Request, p: Principal = _claim_guard):
    """Claim a queue item for review (REM-001 tenant scope, REM-012 idempotency).

    DEC-6: reviewer-only; organizers/admins are monitor-only on the queue.
    """
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        row = (
            s.execute(
                text(
                    "SELECT ri.id, ri.status, ri.claimed_by, ri.claimed_at, ri.submission_id, ri.reason, "
                    "st.results_published_at "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    "JOIN app.stages st ON st.id = sub.stage_id "
                    "WHERE ri.id = CAST(:i AS uuid) AND sub.tenant_id = CAST(:tid AS uuid) FOR UPDATE OF ri, st"
                ),
                {"i": item_id, "tid": tid},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("NOT_FOUND")
        # The publication marker, not the bare stage status, closes review
        # work: a legacy released stage whose marker is still NULL must let
        # reviewers resolve the backlog that blocks its re-release (migration
        # 0011 deliberately does not backfill old rows).
        if row["results_published_at"] is not None:
            raise ApiError("VALIDATION_ERROR", details={"claim": "Results have already been published for this stage."})
        if row["status"] == "decided":
            raise ApiError("VALIDATION_ERROR", details={"claim": "Item already decided."})
        if row["reason"] == "needs_second_review" or _submission_has_open_second_review(s, str(row["submission_id"])):
            prior_review = s.execute(
                text(
                    "SELECT 1 FROM app.reviews WHERE submission_id = CAST(:sid AS uuid) "
                    "AND reviewer_id = CAST(:u AS uuid) LIMIT 1"
                ),
                {"sid": str(row["submission_id"]), "u": p.id},
            ).first()
            if prior_review is not None:
                raise ApiError("AUTH_FORBIDDEN", message="A second review must be completed by a different reviewer.")
        if row["status"] == "claimed" and row["claimed_by"] is not None:
            if str(row["claimed_by"]) == p.id:
                # REM-012: re-claiming your own live claim is an idempotent no-op.
                return {"ok": True}
            # Different reviewer's active claim: conflict if fresh, takeover if stale.
            claimed_at = row["claimed_at"]
            # PDF-Q5: claimed_at is written by PostgreSQL now(); compare it
            # against the same DB clock (TIM-01/02) so app/DB skew cannot
            # widen or shrink the 10-minute takeover boundary.
            claim_fresh = claimed_at is not None and db_now(s) - claimed_at < timedelta(minutes=CLAIM_TIMEOUT_MIN)
            if claim_fresh:
                # REM-012: another reviewer's active claim is a conflict, not a soft validation error.
                raise ApiError("IDEMPOTENCY_CONFLICT")
            # A claim older than CLAIM_TIMEOUT_MIN is stale and may be taken over.
            # PDF-Q14 policy: a reviewer releasing their OWN stale claim stays
            # allowed with no age ceiling (claimer-only release, DEC-6); the
            # age ceiling governs only cross-reviewer takeover, not self-release.
        s.execute(
            text(
                "UPDATE app.review_items SET status='claimed', claimed_by = CAST(:u AS uuid), claimed_at = now() "
                "WHERE id = CAST(:i AS uuid)"
            ),
            {"u": p.id, "i": item_id},
        )
        s.execute(
            text(
                # Review fix (round 3, m1): flip ONLY needs_review -> in_review.
                # The unconditional write destroyed the pre-claim status of
                # submissions in any other state - e.g. a matched_auto CTF
                # submission whose auto_accept_confirm item was claimed, or a
                # fresh artifact still in 'received' - so claim+release always
                # landed them in needs_review: release's guarded revert
                # (in_review -> needs_review) cannot restore a state the claim
                # overwrote. matched_auto submissions stay matched_auto, which
                # also keeps them out of the stage_release_blockers unresolved
                # count, matching the barrier's deliberate exclusion of
                # auto_accept_confirm work.
                "UPDATE app.submissions SET status='in_review' "
                "WHERE id = CAST(:sid AS uuid) AND status = 'needs_review'"
            ),
            {"sid": str(row["submission_id"])},
        )
        # Review fix (round 3, m2): the claim->release->reclaim lifecycle is
        # auditable end to end - release and decide already write audit rows;
        # a FRESH claim and the silent >10-minute stale-claim takeover now
        # write one too (the reviewer's own re-claim no-op above stays
        # un-audited, mirroring the release idempotent no-op).
        took_over_stale = bool(
            row["status"] == "claimed" and row["claimed_by"] is not None and str(row["claimed_by"]) != p.id
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="review.claimed",
            entity_type="review_item",
            entity_id=item_id,
            request_id=request.state.request_id,
            details={
                "submission_id": str(row["submission_id"]),
                "took_over_stale": took_over_stale,
            },
            event_scope="review",
        )
    return {"ok": True}


class ReleaseIn(BaseModel):
    # REM-005: lifecycle mutations take a mandatory 3..500 reason.
    reason: str = Field(min_length=3, max_length=500)


@router.post("/review/items/{item_id}/release")
def release_claim(item_id: str, body: ReleaseIn, request: Request, p: Principal = _release_guard):
    """Release the caller's own active claim; the item returns to the open pool (spec 6.7).

    DEC-6: reviewer-only; organizers/admins are monitor-only on the queue.
    """
    # REM-005: blank/short reasons are rejected for lifecycle mutations
    # (single shared helper with admin._require_reason; PDF-NIT-7).
    reason = require_reason(body.reason, field="reason")
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        row = (
            s.execute(
                text(
                    "SELECT ri.id, ri.status, ri.claimed_by, ri.claimed_at, ri.submission_id, "
                    "st.results_published_at "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    "JOIN app.stages st ON st.id = sub.stage_id "
                    "WHERE ri.id = CAST(:i AS uuid) AND sub.tenant_id = CAST(:tid AS uuid) FOR UPDATE OF ri, st"
                ),
                {"i": item_id, "tid": tid},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("NOT_FOUND")
        # Publication marker gate, mirroring claim_item/record_decision: the
        # barrier must hold for every new write path (AGENTS invariant 6).
        if row["results_published_at"] is not None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"release": "Results have already been published for this stage."},
            )
        if row["status"] == "decided":
            raise ApiError("VALIDATION_ERROR", details={"release": "Item already decided."})
        if row["status"] == "claimed" and row["claimed_by"] is not None and str(row["claimed_by"]) != p.id:
            # Spec 6.7: only the current claimer. No supervisor bypass: no
            # existing policy grants one, and the documented remedy for a
            # stuck foreign claim is the 10-minute stale takeover in claim_item.
            raise ApiError("AUTH_FORBIDDEN", message="Only the current claimer can release this claim.")
        if row["status"] == "claimed" and row["claimed_by"] is None:
            # Cycle-2 review airtight: a claimed row without a claimer is
            # impossible via normal writes (claim_item sets status and
            # claimed_by in one transaction), but the idempotent-ok path
            # below would otherwise leave such a row stuck forever - nobody
            # passes the claimer check and claim_item refuses a claimed row.
            # Fail closed with an operator-visible error instead.
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "release": "Review item is claimed without a claimer (corrupted row); inspect out-of-band writes."
                },
            )
        if row["status"] != "claimed" or row["claimed_by"] is None:
            # Idempotent convergence (REM-012 claim-replay precedent): an open
            # item is already in the target state; retry-safe, no audit row.
            # Review fix (round 3, nit 5): released=false makes the no-op
            # observable instead of indistinguishable from a real release.
            return {"ok": True, "released": False}
        updated = s.execute(
            text(
                "UPDATE app.review_items SET status='open', claimed_by=NULL, claimed_at=NULL "
                "WHERE id = CAST(:i AS uuid) AND claimed_by = CAST(:u AS uuid) AND status='claimed'"
            ),
            {"i": item_id, "u": p.id},
        )
        if updated.rowcount != 1:
            # Serialized by FOR UPDATE, but keep the guard as defense in depth.
            return {"ok": True, "released": False}
        # Review fix (wave 2, cycle 1): revert ONLY the in_review state the
        # claim created. An unconditional SET needs_review would relabel a
        # submission whose claim sat on a different current state (e.g. an
        # auto_accept_confirm item on a matched_auto submission, or an
        # artifact still in received) instead of restoring it.
        # Merge hardening (upstream): skip the revert when ANOTHER claimed
        # review item of the same submission still holds a live claim
        # (two-item submissions, e.g. after a needs_second_review requeue) -
        # releasing one item must not stomp the in_review state the sibling
        # claim relies on. The stage row lock this transaction already holds
        # serializes against sibling claim/decision endpoints.
        other_claimed = s.execute(
            text(
                "SELECT 1 FROM app.review_items WHERE submission_id = CAST(:sid AS uuid) "
                "AND id <> CAST(:i AS uuid) AND status = 'claimed' LIMIT 1"
            ),
            {"sid": str(row["submission_id"]), "i": item_id},
        ).first()
        if other_claimed is None:
            s.execute(
                text(
                    "UPDATE app.submissions SET status='needs_review' "
                    "WHERE id = CAST(:sid AS uuid) AND status = 'in_review'"
                ),
                {"sid": str(row["submission_id"])},
            )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="review.claim_released",
            entity_type="review_item",
            entity_id=item_id,
            request_id=request.state.request_id,
            details={"submission_id": str(row["submission_id"]), "reason": reason},
            event_scope="review",
        )
    return {"ok": True, "released": True}


@router.get("/review/items/{item_id}")
def review_detail(item_id: str, p: Principal = _view_guard):
    """Full review context: report text (plain), code candidates, evidence, history."""
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        row = (
            s.execute(
                text(
                    "SELECT ri.id, ri.status, ri.claimed_by, sub.id AS submission_id, sub.kind, sub.title, sub.payload, "
                    "sub.file_path, sub.line_start, sub.line_end, sub.category, sub.received_at, "
                    "sub.receipt_code, sub.flag_code, sub.challenge_version_id, sub.team_id, "
                    "sub.status AS submission_status "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    "WHERE ri.id = CAST(:i AS uuid) AND sub.tenant_id = CAST(:tid AS uuid)"
                ),
                {"i": item_id, "tid": tid},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("NOT_FOUND")
        file_content = None
        if row["file_path"]:
            f = (
                s.execute(
                    text(
                        "SELECT content, lang, line_count FROM app.challenge_files "
                        "WHERE challenge_version_id = CAST(:c AS uuid) AND path = :p"
                    ),
                    {"c": str(row["challenge_version_id"]), "p": row["file_path"]},
                )
                .mappings()
                .first()
            )
            if f is not None:
                file_content = {"content": f["content"], "lang": f["lang"], "line_count": f["line_count"]}
        history = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE team_id = CAST(:t AS uuid) AND kind = 'bug_report'"),
            {"t": str(row["team_id"])},
        ).scalar_one()
    return {
        "review_item_id": str(row["id"]),
        "status": row["status"],
        # Claim visibility for the release control (spec 6.7): the queue row
        # already carries claimed_by_me; the detail view needs the same signal.
        "claimed_by_me": row["claimed_by"] is not None and str(row["claimed_by"]) == p.id,
        "submission": {
            "id": str(row["submission_id"]),
            "kind": row["kind"],
            "title": row["title"],
            "payload": row["payload"],
            "file_path": row["file_path"],
            "line_start": row["line_start"],
            "line_end": row["line_end"],
            "category": row["category"],
            "received_at": row["received_at"].isoformat(),
            "receipt_code": row["receipt_code"],
            "flag_code": row["flag_code"],
            "status": row["submission_status"],
        },
        "file": file_content,
        "team_total_reports": int(history),
    }


class RubricScores(BaseModel):
    functionality: float = Field(ge=0, le=1, default=0)
    root_cause: float = Field(ge=0, le=1, default=0)
    code_quality: float = Field(ge=0, le=1, default=0)
    testing: float = Field(ge=0, le=1, default=0)
    evidence: float = Field(ge=0, le=1, default=0)


# MANUAL-REVALIDATION (REM-061): decision payload contract needs boundary tests against docs/API_REFERENCE.md.
# AUD-017/REM-050: the legal decision set is single-sourced in review_decisions.
class DecisionIn(BaseModel):
    # The vocabulary is single-sourced in app.review_decisions (AUD-017/REM-050).
    decision: str = Field(pattern="^(" + "|".join(LEGAL_REVIEW_DECISIONS) + ")$")
    rubric: RubricScores
    notes: str | None = Field(default=None, max_length=2000)


# REM-050: decision handling single-sourced with evaluator.apply_review_outcome
# through review_decisions.REVIEW_DECISION_OUTCOMES (was a duplicated dict).
@router.post("/review/items/{item_id}/decision")
def record_decision(item_id: str, body: DecisionIn, request: Request, p: Principal = _decide_guard):
    """Record a reviewer decision and queue ledger application atomically.

    DEC-6: reviewer-only; the former admin override was removed so
    organizers/admins are monitor-only on the review queue.
    """
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        row = (
            s.execute(
                text(
                    "SELECT ri.id, ri.status, ri.submission_id, ri.claimed_by, ri.reason, "
                    "sub.team_id, sub.kind, sub.challenge_version_id, "
                    "st.results_published_at "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    "JOIN app.stages st ON st.id = sub.stage_id "
                    "WHERE ri.id = CAST(:i AS uuid) AND sub.tenant_id = CAST(:tid AS uuid) FOR UPDATE OF ri, st"
                ),
                {"i": item_id, "tid": tid},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("NOT_FOUND")
        # Publication marker gate, mirroring claim_item: unpublished legacy
        # released stages stay workable so their release blockers can clear.
        if row["results_published_at"] is not None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"decision": "Results have already been published for this stage."},
            )
        if row["status"] == "decided":
            raise ApiError("VALIDATION_ERROR", details={"decision": "Already decided."})
        # Artifact submissions are scored exclusively by their repair-ticket
        # plan (AUD-002): evaluation claims the planned units up front, so an
        # unplanned_valid here would pay a synthetic severity-based award unit
        # on top of the per-ticket plan (double-pay). The decision is refused
        # before anything is recorded; legacy bug_report keeps unplanned_valid.
        if body.decision == "unplanned_valid" and row["kind"] == "level_artifact":
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "decision": (
                        "unplanned_valid is not available for level artifact submissions; "
                        "the stage's repair-ticket plan scores them."
                    )
                },
            )
        owns_claim = row["status"] == "claimed" and row["claimed_by"] is not None and str(row["claimed_by"]) == p.id
        # REM-012: deciding requires the reviewer's own live claim. DEC-6 removed
        # the former admin override: organizers/admins are monitor-only on the
        # review queue, so no role can decide without holding the claim.
        if not owns_claim:
            raise ApiError("AUTH_FORBIDDEN", message="Claim this item before deciding.")
        if row["reason"] == "needs_second_review" or _submission_has_open_second_review(s, str(row["submission_id"])):
            prior_review = s.execute(
                text(
                    "SELECT 1 FROM app.reviews WHERE submission_id = CAST(:sid AS uuid) "
                    "AND reviewer_id = CAST(:u AS uuid) LIMIT 1"
                ),
                {"sid": str(row["submission_id"]), "u": p.id},
            ).first()
            if prior_review is not None:
                raise ApiError("AUTH_FORBIDDEN", message="A second review must be completed by a different reviewer.")
            if body.decision == "needs_second_review":
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"decision": "A second review cannot request another second review."},
                )

        # REM-012: terminal-state mapping single-sourced in app.review_decisions and
        # shared with evaluator.apply_review_outcome (AUD-017/REM-050, formerly duplicated).
        # unplanned_valid is terminal here (the evaluator scores it); needs_second_review requeues
        # the item as 'open' so a second reviewer can claim it.
        sub_status = REVIEW_DECISION_OUTCOMES[body.decision].submission_status
        review_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality, notes) "
                "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), CAST(:u AS uuid), :d, CAST(:rub AS jsonb), :q, :n)"
            ),
            {
                "id": review_id,
                "sid": str(row["submission_id"]),
                "u": p.id,
                "d": body.decision,
                "rub": json.dumps(body.rubric.model_dump()),
                "q": 1.0 if body.decision == "accept_full" else (0.5 if body.decision == "accept_partial" else 0.0),
                "n": body.notes,
            },
        )
        if requeues_second_review(body.decision):
            # REM-012: reopen for the second reviewer (evaluator.apply_review_outcome expects
            # review_item 'open' with claimed_by NULL for this decision).
            s.execute(
                text(
                    "UPDATE app.review_items SET status='open', claimed_by=NULL, claimed_at=NULL "
                    "WHERE id = CAST(:i AS uuid)"
                ),
                {"i": item_id},
            )
        else:
            # REM-012: every other decision terminalizes the item atomically in this FOR UPDATE txn.
            # Also close any other open items for this submission (e.g., the first item that was
            # reopened by a prior needs_second_review decision); once any reviewer terminalizes
            # the submission, the whole review surface must close so open_items == 0 holds
            # without waiting for the async apply_review_outcome worker.
            s.execute(
                text(
                    "UPDATE app.review_items SET status=:decided, claimed_by=NULL, claimed_at=NULL "
                    "WHERE submission_id = CAST(:sid AS uuid) AND status <> :decided"
                ),
                {"sid": str(row["submission_id"]), "decided": REVIEW_ITEM_DECIDED_STATUS},
            )
        s.execute(
            text("UPDATE app.submissions SET status=:st WHERE id = CAST(:sid AS uuid)"),
            {"st": sub_status, "sid": str(row["submission_id"])},
        )
        if requeues_second_review(body.decision):
            # Keep the submission in review and create the second task in the
            # same transaction. The first reviewer cannot complete that task.
            s.execute(
                text(
                    "INSERT INTO app.review_items (id, submission_id, status, priority, reason) "
                    "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), 'open', 1, 'needs_second_review')"
                ),
                {"id": str(uuid7()), "sid": str(row["submission_id"])},
            )
        else:
            enqueue(
                s,
                "apply_review_outcome",
                {"submission_id": str(row["submission_id"]), "review_id": review_id, "decision": body.decision},
            )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="review.decided",
            entity_type="submission",
            entity_id=str(row["submission_id"]),
            request_id=request.state.request_id,
            details={"decision": body.decision},
            event_scope="review",
        )
    return {"ok": True, "decision": body.decision}
