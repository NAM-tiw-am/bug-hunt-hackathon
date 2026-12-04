"""Organizer/admin endpoints.

Sections implemented (spec ADM-*): events + lifecycle, config freeze,
stages (arm/start/pause/resume/extend/end), teams and participants,
challenges (upload files, freeze, seal, publish), ground truth (gt_admin
session, step-up required), announcements, kill switches, exports, audit
viewer, readiness, system health, scoring test results, rescoring/adjustments,
dispute resolution, result release.

Every mutation writes an audit entry. Sensitive ground-truth operations require
step-up (deps.step_up_verified) and use the gt_engine session.
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .. import security
from ..audit import audit_verify, audit_write
from ..config import settings
from ..db import app_engine, app_session, gt_session, health_probe, uuid7
from ..deps import Principal, require_organizer, step_up_verified
from ..errors import ApiError, require_reason
from ..jobs import enqueue, stage_release_blockers
from ..paths import normalize_virtual_path
from ..scoring import DEFAULT_COMPONENT_WEIGHTS, add_ledger_entry
from ..snapshot import refresh_public_snapshot_if_published
from ..tenancy import (
    require_challenge_in_tenant,
    require_dispute_in_tenant,
    require_event_in_tenant,
    require_stage_in_tenant,
    require_submission_in_tenant,
    require_team_in_tenant,
    require_tenant,
)

router = APIRouter(tags=["admin"])


# Owner sign-off notes that are NOT closed by code alone. They are surfaced
# here so the readiness/health endpoints and reviewers see the open item.
# OWNER-DECISION (REM-046): the published team-size cap (4-5) and per-event
# override need owner sign-off before a live event. Default to 4 until that
# decision lands; teams larger than the cap are rejected at create/register time.


def _require_reason(reason: str | None) -> str:
    """Non-empty reason helper for lifecycle mutations (REM-005).

    Thin wrapper over the single shared guard in app.errors.require_reason
    (PDF-NIT-7): a blank reason is rejected with ``REASON_REQUIRED``; length
    is bounded so a reason is meaningful but not a free-form essay.
    """
    return require_reason(reason)


def _finalize_preflight(session, event_id: str) -> tuple[bool, list[str]]:
    """Compute blocking conditions for event finalization (REM-006).

    Returns ``(ok, blockers)``. Blockers are human-readable reason strings used
    in the ``FINALIZE_BLOCKED`` / ``RELEASE_BLOCKED`` error details. The caller
    must rerun this inside the finalization transaction; a preview is not a
    substitute because a blocker can appear between preview and commit.
    """
    blockers: list[str] = []
    # Review items are open -> claimed -> decided; 'in_review' is a submission
    # status, not a review-item status, so counting IN ('open','in_review')
    # let a claimed (assigned but undecided) item through. Anything not yet
    # decided blocks finalization, matching jobs.stage_release_blockers --
    # including its auto_accept_confirm exclusion: that item is auto-decided
    # in the publication transaction, so blocking on it here would wedge the
    # release the auto-decision is waiting for (PR #114 review F3b).
    open_reviews = session.execute(
        text(
            "SELECT count(*) FROM app.review_items ri "
            "JOIN app.submissions s ON s.id = ri.submission_id "
            "WHERE s.event_id = CAST(:e AS uuid) AND ri.status <> 'decided' "
            "AND COALESCE(ri.reason, '') <> 'auto_accept_confirm'"
        ),
        {"e": event_id},
    ).scalar_one()
    if int(open_reviews) > 0:
        blockers.append(f"{int(open_reviews)} open review items")
    open_disputes = session.execute(
        text(
            "SELECT count(*) FROM app.disputes d "
            "JOIN app.submissions s ON s.id = d.submission_id "
            "WHERE s.event_id = CAST(:e AS uuid) AND d.status = 'open'"
        ),
        {"e": event_id},
    ).scalar_one()
    if int(open_disputes) > 0:
        blockers.append(f"{int(open_disputes)} open disputes")
    verify = audit_verify(session)
    if not verify.get("intact", True):
        blockers.append("audit chain verification failed")
    return (len(blockers) == 0, blockers)


def _level_content_readiness_blockers(session, event_id: str) -> list[str]:
    """Fail-closed L3/L4 content gate for the event -> live transition.

    Backlog §3 (Level 3 side-quest content item + ADM-GAP-06 content
    readiness): an event whose level stages exist but carry no frozen
    content package must NOT go live. For every Level 3/4 stage of the event
    this checks, inside one query, the three materials the scoring flow
    depends on:

    - the L3 workspace brief (workspace_brief_md in stage config), delivered
      only by the gate-checked workspace entry;
    - the frozen repair-ticket mapping (repair_tickets), the AUD-002 award
      unit source app.award_units resolves (missing mapping = artifacts
      cannot score);
    - the side-quest award material in the event config (sidequest.award_units
      + cap), which SCORING_MODEL.md §4 documents and verify_flag enforces;
    - the structured side-quest revision (register line 47 P1 (P1 side-quest content) / ADM-GAP-06D):
      when a published revision exists in app.sidequest_revisions, the Level 3
      stage config must carry exactly that revision's participant content with
      a correct content fingerprint, and vice versa a frozen stage-config
      block must be complete and tamper-free. Authoring happens in the
      versioned side-quest editor; a draft revision is never a blocker, but a
      published revision that never reached the frozen stage config (or a
      stale/tampered one) is.

    Events WITHOUT level stages (a classic single-stage event) are not
    gated: the check applies only when the four-level flow was provisioned.
    Returns human-readable blockers for the error details so the operator
    sees exactly which stage and which material is missing (never a silent
    pass).
    """
    from ..award_units import REPAIR_TICKETS_CONFIG_KEY
    from ..sidequest import drift_between_revision_and_stage_config, validate_stage_config_sidequest

    rows = (
        session.execute(
            text(
                "SELECT id, ordinal, name, config, "
                "(SELECT config FROM app.events WHERE id = CAST(:e AS uuid)) AS event_config "
                "FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal IN (3, 4)"
            ),
            {"e": event_id},
        )
        .mappings()
        .all()
    )
    blockers: list[str] = []
    l3_row = None
    for row in rows:
        cfg = row["config"] or {}
        label = f"Level {int(row['ordinal'])} stage ({row['name']})"
        if int(row["ordinal"]) == 3:
            l3_row = row
        if int(row["ordinal"]) == 3 and not (cfg.get("workspace_brief_md") or "").strip():
            blockers.append(f"{label}: missing the Level 3 workspace brief (workspace_brief_md)")
        if not (isinstance(cfg.get(REPAIR_TICKETS_CONFIG_KEY), dict) and cfg[REPAIR_TICKETS_CONFIG_KEY]):
            blockers.append(f"{label}: missing the frozen repair-ticket mapping (repair_tickets)")
        # Structured side-quest completeness (when the authoring workflow has
        # been used): a frozen block must be complete, tamper-free and carry a
        # correct content fingerprint. Absence of both block and revisions is
        # the pre-authoring state and stays governed by the checks above.
        if int(row["ordinal"]) == 3 and cfg.get("sidequest") is not None:
            for problem in validate_stage_config_sidequest(cfg["sidequest"]):
                blockers.append(f"{label}: {problem}")
    if l3_row is not None:
        # A published revision must have reached the frozen stage config and
        # must be the one the frozen package carries (no stale copy, no silent
        # in-place mutation of a reviewed rubric: corrections are new
        # revisions published through the editor).
        latest = (
            session.execute(
                text(
                    "SELECT version_no, content FROM app.sidequest_revisions "
                    "WHERE stage_id = CAST(:s AS uuid) AND status = 'published' "
                    "ORDER BY version_no DESC LIMIT 1"
                ),
                {"s": str(l3_row["id"])},
            )
            .mappings()
            .first()
        )
        stage_block = (l3_row["config"] or {}).get("sidequest")
        label = f"Level 3 stage ({l3_row['name']})"
        if stage_block is not None and not isinstance(stage_block, dict):
            # A hand-edited non-object block is already named by the
            # completeness pass above; without this guard the version
            # comparison below would turn it into an AttributeError 500.
            blockers.append(f"{label}: the stage config sidequest block must be an object")
        elif latest is None:
            if stage_block is not None:
                blockers.append(
                    f"{label}: the stage config carries a side-quest block but no published "
                    "revision exists in app.sidequest_revisions (publish a revision through the editor)"
                )
        elif stage_block is None:
            blockers.append(
                f"{label}: side-quest revision {int(latest['version_no'])} is published but the "
                "frozen stage config does not carry it (publish the revision into the stage config)"
            )
        else:
            if stage_block.get("version") != int(latest["version_no"]):
                blockers.append(
                    f"{label}: the frozen stage config carries side-quest revision "
                    f"{stage_block.get('version')} but the latest published revision is "
                    f"{int(latest['version_no'])}; publish the newer revision"
                )
            else:
                for problem in drift_between_revision_and_stage_config(latest["content"], stage_block):
                    blockers.append(f"{label}: {problem}")
    if rows:
        ev_cfg = rows[0]["event_config"] or {}
        sidequest = ev_cfg.get("sidequest")
        # R4-M1: a present-but-non-object sidequest config previously fell
        # through `or {}`-style truthiness and AttributeError'd below; fail
        # with a named blocker instead of a 500 (mirrors the repair_tickets
        # isinstance guard).
        if sidequest is not None and not isinstance(sidequest, dict):
            blockers.append("event config: sidequest config must be an object")
        if not isinstance(sidequest, dict):
            sidequest = {}
        if not (isinstance(sidequest.get("award_units"), dict) and sidequest["award_units"]):
            blockers.append("event config: missing the side-quest award mapping (sidequest.award_units)")
        if not sidequest.get("cap_points_per_team_per_stage"):
            blockers.append("event config: missing the side-quest bonus cap (sidequest.cap_points_per_team_per_stage)")
        if not sidequest.get("material_fingerprint"):
            blockers.append("event config: missing the side-quest material fingerprint (versioned rubric pack)")
    return blockers


# --- shared input validation (F-C-06 / F-C-18) ----------------------------------

# The score ledger stores NUMERIC(10,2); this is the technical column limit,
# not a scoring policy. The repository defines no authoritative per-event
# maximum adjustment; that cap is an open organizer decision (see the
# Section 5.1 remediation report).
_MAX_LEDGER_POINTS = Decimal("99999999.99")

# Stage control 'extend' accepts 1..3600 s per call (admin.py extend action,
# documented in docs/API_REFERENCE.md). Time adjustments reuse that documented
# per-action ceiling so a single request cannot shift a deadline by hours.
_MAX_TIME_ADJUSTMENT_SECONDS = 3600


def _validated_points(value: object, *, field: str) -> Decimal:
    """Finite-number validation for ledger adjustments (F-C-06).

    Rejects NaN, infinities, booleans, non-numeric strings and values beyond
    the NUMERIC(10,2) ledger column BEFORE any ledger or audit row is written,
    so invalid input can never poison SUM(points).
    """
    if value is None or isinstance(value, bool):
        raise ApiError("VALIDATION_ERROR", details={field: "A finite numeric value is required."})
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ApiError("VALIDATION_ERROR", details={field: "A finite numeric value is required."}) from None
    if not number.is_finite():
        raise ApiError(
            "VALIDATION_ERROR", details={field: "Points must be a finite number (NaN and infinity are rejected)."}
        )
    if abs(number) > _MAX_LEDGER_POINTS:
        raise ApiError("VALIDATION_ERROR", details={field: f"Absolute value must not exceed {_MAX_LEDGER_POINTS}."})
    return number


def _validated_delta_seconds(value: object) -> int:
    """Range/type validation for time-adjustment deltas (F-C-18).

    Rejects NaN, infinity, booleans, non-integral and non-numeric input, and
    deltas whose absolute value exceeds the documented per-call extend cap.
    """
    if value is None or isinstance(value, bool):
        raise ApiError("VALIDATION_ERROR", details={"delta_seconds": "An integer number of seconds is required."})
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ApiError("VALIDATION_ERROR", details={"delta_seconds": "An integer number of seconds is required."})
    try:
        delta = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ApiError(
            "VALIDATION_ERROR", details={"delta_seconds": "An integer number of seconds is required."}
        ) from None
    if abs(delta) > _MAX_TIME_ADJUSTMENT_SECONDS:
        raise ApiError(
            "VALIDATION_ERROR",
            details={"delta_seconds": f"Absolute value must not exceed {_MAX_TIME_ADJUSTMENT_SECONDS} seconds."},
        )
    return delta


def _is_uuid(value: object) -> bool:
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


# --- events -------------------------------------------------------------------


class EventIn(BaseModel):
    name: str = Field(min_length=3, max_length=160)
    slug: str = Field(min_length=3, max_length=80, pattern="^[a-z0-9-]+$")
    starts_at: str | None = None
    # F-C-18: negative durations would put ends_at in the past at event start
    # (make_interval(mins => duration_minutes)); positive is required. An upper
    # bound is an organizer policy decision the repository does not define.
    duration_minutes: int = Field(default=180, gt=0)
    max_participants: int = 50
    max_teams: int = 12
    timezone: str = "Asia/Kolkata"


@router.post("/admin/events", status_code=201)
def create_event(body: EventIn, request: Request, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        # Tenant identity is server-derived from the principal (REM-001); never
        # accept it from the request body and never fall back to "first tenant".
        tenant_id = require_tenant(s, p.tenant_id)
        ev_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.events "
                "(id, tenant_id, slug, name, starts_at, timezone, duration_minutes, max_participants, max_teams, config) "
                "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), :slug, :name, CAST(:starts AS timestamptz), "
                ":timezone, :dur, :mp, :mt, CAST(:cfg AS jsonb))"
            ),
            {
                "id": ev_id,
                "t": tenant_id,
                "slug": body.slug,
                "name": body.name,
                "starts": body.starts_at,
                "timezone": body.timezone,
                "dur": body.duration_minutes,
                "mp": body.max_participants,
                "mt": body.max_teams,
                "cfg": json.dumps(
                    {
                        "features": {
                            "runner_enabled": settings.runner_enabled,
                            "ai_assessment_enabled": settings.ai_assessment_enabled,
                            # Owner-chosen per-team member cap (PR 60 lineage);
                            # enforced as TEAM_FULL on add + reassign.
                            "max_team_members": settings.max_team_members,
                        },
                        "scoring": {
                            # dict() copy: MappingProxyType is not JSON
                            # serializable, and the stored config must be a
                            # plain object anyway.
                            "weights": dict(DEFAULT_COMPONENT_WEIGHTS),
                            "ctf_bonus_cap_points": 100,
                        },
                        "public_summary": {},
                        "capacity_note": "Provisional caps: 50 participants / 12 teams. Must be load-tested before the event (ADR-011).",
                    }
                ),
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="event.created",
            entity_type="event",
            entity_id=ev_id,
            request_id=request.state.request_id,
            event_scope=f"event:{ev_id}",
        )
    return {"event_id": ev_id}


EVENT_TRANSITIONS = {
    "draft": {"configured"},
    "configured": {"ready", "draft"},
    "ready": {"live"},
    "live": {"closed"},
    "closed": {"finalized"},
    "finalized": {"archived"},
}


class EventStatusIn(BaseModel):
    status: str
    reason: str = Field(min_length=3, max_length=500)


@router.post("/admin/events/{event_id}/status")
def set_event_status(
    event_id: str,
    body: EventStatusIn,
    request: Request,
    p: Principal = Depends(step_up_verified),
):
    # TWO-PERSON (REM-005): a second independent approver for irreversible
    # transitions (close/finalize/archive) is deferred to v1; step-up + a
    # mandatory audited reason is enforced here.
    reason = _require_reason(body.reason)
    target = body.status
    with app_session() as s:
        ev = require_event_in_tenant(s, event_id, p.tenant_id)
        cur = ev["status"]
        # Re-lock the event row inside this transaction for the transition.
        cur_locked = s.execute(
            text("SELECT status FROM app.events WHERE id = CAST(:e AS uuid) FOR UPDATE"), {"e": event_id}
        ).first()
        if cur_locked is not None:
            cur = cur_locked[0]
        if target not in EVENT_TRANSITIONS.get(cur, set()):
            raise ApiError("VALIDATION_ERROR", details={"transition": f"Cannot move from {cur} to {target}."})
        if target == "live":
            # readiness gate: required items must be checked (ADM-EV-05)
            pending = s.execute(
                text(
                    "SELECT count(*) FROM app.readiness_items WHERE event_id = CAST(:e AS uuid) AND state = 'unchecked'"
                ),
                {"e": event_id},
            ).scalar_one()
            if int(pending) > 0:
                raise ApiError("VALIDATION_ERROR", details={"readiness": f"{pending} readiness items are unchecked."})
            # Content readiness gate (Backlog §3 side-quest item / ADM-GAP-06):
            # level stages without their frozen content package (brief, ticket
            # mapping, side-quest material) must fail closed with operator
            # diagnostics, never go live silently unscorable.
            content_blockers = _level_content_readiness_blockers(s, event_id)
            if content_blockers:
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"readiness": "Level content package incomplete.", "level_content": content_blockers},
                )
            s.execute(
                text(
                    "UPDATE app.events SET starts_at = COALESCE(starts_at, now()), ends_at = now() + make_interval(mins => duration_minutes) WHERE id = CAST(:e AS uuid)"
                ),
                {"e": event_id},
            )
        # REM-006: finalization readiness gate. Block the transition while any
        # review item is open, a dispute is open, or the audit chain is broken.
        if target == "finalized":
            ok, blockers = _finalize_preflight(s, event_id)
            if not ok:
                raise ApiError("FINALIZE_BLOCKED", details={"reason": "; ".join(blockers), "blockers": blockers})
        s.execute(text("UPDATE app.events SET status=:st WHERE id = CAST(:e AS uuid)"), {"st": target, "e": event_id})
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="event.status_changed",
            entity_type="event",
            entity_id=event_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"from": cur, "to": target, "reason": reason},
        )
    return {"ok": True, "status": target}


# Scoring weights are validated at configuration freeze; the three components
# and their 1.0 sum are the documented scoring model (docs/SCORING_MODEL.md 2).
REQUIRED_WEIGHT_COMPONENTS = ("functional_test", "code_review", "evidence_report")


def _validated_weights(config: dict, *, require_complete: bool) -> None:
    """F-C-13: validate scoring weights with clean errors before the freeze transaction.

    Rejects non-numeric values (previously an unhandled ValueError -> 500),
    NaN/infinite values (previously passed the sum comparison because every
    comparison against NaN is false) and negative weights. When freezing, the
    three documented weight components must all be present.
    """
    scoring = config.get("scoring")
    weights = scoring.get("weights") if isinstance(scoring, dict) else None
    if weights is None:
        if require_complete:
            raise ApiError(
                "VALIDATION_ERROR", details={"weights": "Configuration must include scoring.weights before freezing."}
            )
        return
    if not isinstance(weights, dict):
        raise ApiError("VALIDATION_ERROR", details={"weights": "scoring.weights must be an object."})
    if require_complete:
        missing = [c for c in REQUIRED_WEIGHT_COMPONENTS if c not in weights]
        if missing:
            raise ApiError("VALIDATION_ERROR", details={"weights": f"Missing weight components: {', '.join(missing)}."})
    parsed: dict[str, float] = {}
    for key, raw in weights.items():
        if key not in REQUIRED_WEIGHT_COMPONENTS:
            raise ApiError("VALIDATION_ERROR", details={"weights": f"Unknown weight component: '{key}'."})
        if isinstance(raw, bool):
            raise ApiError("VALIDATION_ERROR", details={"weights": f"Weight '{key}' must be numeric."})
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ApiError("VALIDATION_ERROR", details={"weights": f"Weight '{key}' is not a number."}) from None
        if not math.isfinite(value):
            raise ApiError(
                "VALIDATION_ERROR",
                details={"weights": f"Weight '{key}' must be finite (NaN and infinity are rejected)."},
            )
        if value < 0:
            raise ApiError("VALIDATION_ERROR", details={"weights": f"Weight '{key}' must not be negative."})
        parsed[str(key)] = value
    if parsed and abs(sum(parsed.values()) - 1.0) > 0.001:
        raise ApiError("VALIDATION_ERROR", details={"weights": "Scoring weights must sum to 1.0."})


class ConfigIn(BaseModel):
    config: dict
    reason: str = Field(min_length=5, max_length=500)
    freeze: bool = False


@router.post("/admin/events/{event_id}/config")
def revise_config(event_id: str, body: ConfigIn, request: Request, p: Principal = Depends(step_up_verified)):
    """New config revision with reason; publication freezes the snapshot (DAT-04)."""
    # F-C-13: all validation runs BEFORE the freeze transaction starts, so a
    # rejected freeze can never leave a partially applied configuration.
    _validated_weights(body.config, require_complete=body.freeze)
    scoring = body.config.get("scoring")
    if isinstance(scoring, dict) and scoring.get("ctf_bonus_cap_points") is not None:
        cap = scoring["ctf_bonus_cap_points"]
        if isinstance(cap, bool):
            raise ApiError("VALIDATION_ERROR", details={"ctf_bonus_cap_points": "Must be numeric."})
        try:
            cap_value = float(cap)
        except (TypeError, ValueError):
            raise ApiError("VALIDATION_ERROR", details={"ctf_bonus_cap_points": "Must be numeric."}) from None
        if not math.isfinite(cap_value) or cap_value <= 0:
            raise ApiError("VALIDATION_ERROR", details={"ctf_bonus_cap_points": "Must be a positive finite number."})
    try:
        canonical = json.dumps(body.config, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except ValueError:
        # a NaN/Infinity anywhere else in the document is not valid JSONB
        raise ApiError("VALIDATION_ERROR", details={"config": "Values must be valid JSON (NaN rejected)."}) from None
    rule_set_hash = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    with app_session() as s:
        # Lock the event row for the read-modify-write below (same pattern as
        # accept_rules): without FOR UPDATE, two concurrent freezes can both
        # compare against the same pre-change config snapshot and both compute
        # rules_bump = 1, bumping rules_version twice and forcing every
        # participant to re-accept the same rules twice.
        ev = require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        ev = (
            s.execute(
                text(
                    "SELECT config FROM app.events WHERE id = CAST(:e AS uuid) AND tenant_id = CAST(:t AS uuid) "
                    "FOR UPDATE"
                ),
                {"e": event_id, "t": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if ev is None:
            raise ApiError("NOT_FOUND")
        current_config = json.dumps(ev["config"] or {}, sort_keys=True, separators=(",", ":"), allow_nan=False)
        rules_bump = int(body.freeze and current_config != canonical)
        ver = s.execute(
            text("SELECT COALESCE(MAX(version), 0) FROM app.event_config_revisions WHERE event_id = CAST(:e AS uuid)"),
            {"e": event_id},
        ).scalar_one()
        s.execute(
            text(
                "INSERT INTO app.event_config_revisions (id, event_id, version, config, rule_set_hash, reason, created_by, frozen_at) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :v, CAST(:cfg AS jsonb), :h, :reason, CAST(:u AS uuid), "
                "CASE WHEN :freeze THEN now() ELSE NULL END)"
            ),
            {
                "id": str(uuid7()),
                "e": event_id,
                "v": int(ver) + 1,
                "cfg": canonical,
                "h": rule_set_hash,
                "reason": body.reason,
                "u": p.id,
                "freeze": body.freeze,
            },
        )
        if body.freeze:
            s.execute(
                text(
                    "UPDATE app.events SET config = CAST(:cfg AS jsonb), config_version = config_version + 1, rules_version = rules_version + :bump WHERE id = CAST(:e AS uuid)"
                ),
                {"cfg": canonical, "e": event_id, "bump": rules_bump},
            )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="event.config_revised",
            entity_type="event",
            entity_id=event_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"version": int(ver) + 1, "frozen": body.freeze, "reason": body.reason},
        )
    return {"ok": True, "rule_set_hash": rule_set_hash}


@router.get("/admin/events/{event_id}/config/revisions")
def list_config_revisions(event_id: str, p: Principal = Depends(require_organizer)):
    """Return current event config and the bounded immutable revision history."""
    with app_session() as s:
        event = require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        rows = (
            s.execute(
                text(
                    "SELECT version, config, rule_set_hash, reason, created_at, frozen_at "
                    "FROM app.event_config_revisions WHERE event_id = CAST(:e AS uuid) "
                    "ORDER BY version DESC LIMIT 100"
                ),
                {"e": event_id},
            )
            .mappings()
            .all()
        )
    return {
        "config_version": int(event["config_version"]),
        "current_config": event["config"] or {},
        "revisions": [dict(row) for row in rows],
    }


@router.get("/admin/events")
def list_events(
    p: Principal = Depends(require_organizer),
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=200),
    cursor: str | None = None,
):
    """List events scoped to the caller's tenant (REM-001) with cursor pagination (REM-028)."""
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        clauses = ["e.tenant_id = CAST(:tid AS uuid)"]
        binds: dict = {"tid": tid, "n": limit}
        if status:
            clauses.append("e.status = :status")
            binds["status"] = status
        if cursor:
            # cursor is "<created_at_iso> <uuid>"; older rows only.  Fragments
            # are validated before the SQL CAST (REM-028): a tampered cursor
            # must fail as 422 VALIDATION_ERROR, not surface as a 500.
            try:
                cur_ts, cur_id = cursor.split(" ", 1)
                uuid.UUID(cur_id)
                datetime.fromisoformat(cur_ts)
            except ValueError as err:
                raise ApiError("VALIDATION_ERROR", details={"cursor": "Invalid cursor."}) from err
            clauses.append("(e.created_at, e.id) < (CAST(:cts AS timestamptz), CAST(:cid AS uuid))")
            binds["cts"] = cur_ts
            binds["cid"] = cur_id
        rows = (
            s.execute(
                text(
                    "SELECT e.id, e.slug, e.name, e.status, e.starts_at, e.ends_at, e.timezone, e.duration_minutes, "  # nosec B608  # clauses are static column predicates; user values bound via :tid/:status/:cts/:cid/:n
                    "e.max_participants, e.max_teams, e.rules_version, e.config_version, "
                    "e.created_at, e.id AS _cursor_id "
                    "FROM app.events e WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY e.created_at DESC, e.id DESC LIMIT :n"
                ),
                binds,
            )
            .mappings()
            .all()
        )
        total = s.execute(
            text("SELECT count(*) FROM app.events e WHERE e.tenant_id = CAST(:tid AS uuid)"), {"tid": tid}
        ).scalar_one()
    items = [dict(r) for r in rows]
    next_cursor = None
    if len(items) >= limit:
        last = items[-1]
        next_cursor = f"{last['created_at'].isoformat()} {last['_cursor_id']}"
    for it in items:
        it.pop("_cursor_id", None)
    return {"events": items, "next_cursor": next_cursor, "total": int(total)}


# --- stages -------------------------------------------------------------------


class StageIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    kind: str = "main"
    grace_seconds: int = 3
    config: dict = Field(default_factory=dict)


DEFAULT_STAGE_CONFIG = {
    "feedback_mode": "hidden",
    "leaderboard_mode": "hidden",
    "leaderboard_delay_s": 600,
    "max_span": 25,
    "max_reports_per_file": 12,
    "max_reports_per_round": 80,
    "file_cooldown_s": 20,
    "location_tolerance_lines": 2,
    "ctf_bonus_cap_points": 100,
    "penalty": {"fp_factor": 0.25, "cap_fraction": 0.2, "applies": "at_release_only"},
}


@router.post("/admin/events/{event_id}/stages", status_code=201)
def create_stage(event_id: str, body: StageIn, request: Request, p: Principal = Depends(require_organizer)):
    if body.kind != "main":
        raise ApiError(
            "VALIDATION_ERROR", details={"kind": "Only main stages can be created here; use level bootstrap."}
        )
    cfg = {**DEFAULT_STAGE_CONFIG, **body.config}
    canonical = json.dumps(cfg, sort_keys=True, separators=(",", ":"))
    rsh = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    # F-C-16: application-side MAX+1 alone is racy; the database now enforces
    # UNIQUE (event_id, kind, ordinal) (migration 0004). On a conflict with a
    # concurrent creation, recompute MAX+1 and retry; the whole attempt
    # (ordinal read, insert, audit row) is one transaction, so a failed
    # attempt rolls back cleanly before the next one.
    for attempt in range(5):
        try:
            with app_session() as s:
                require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
                ordinal = s.execute(
                    text("SELECT COALESCE(MAX(ordinal), 0) FROM app.stages WHERE event_id = CAST(:e AS uuid)"),
                    {"e": event_id},
                ).scalar_one()
                st_id = str(uuid7())
                s.execute(
                    text(
                        "INSERT INTO app.stages "
                        "(id, event_id, name, kind, ordinal, grace_seconds, config, rule_set_hash) "
                        "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :name, :kind, :ord, :grace, "
                        "CAST(:cfg AS jsonb), :rsh)"
                    ),
                    {
                        "id": st_id,
                        "e": event_id,
                        "name": body.name,
                        "kind": body.kind,
                        "ord": int(ordinal) + 1,
                        "grace": body.grace_seconds,
                        "cfg": json.dumps(cfg),
                        "rsh": rsh,
                    },
                )
                audit_write(
                    s,
                    actor_id=p.id,
                    actor_role=p.role,
                    action="stage.created",
                    entity_type="stage",
                    entity_id=st_id,
                    request_id=request.state.request_id,
                    event_scope=f"event:{event_id}",
                    details={"rule_set_hash": rsh, "ordinal": int(ordinal) + 1},
                )
            return {"stage_id": st_id, "rule_set_hash": rsh}
        except IntegrityError as exc:
            if not _is_stage_ordinal_conflict(exc):
                raise  # unrelated integrity errors keep their existing behavior
            if attempt == 4:
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"ordinal": "Concurrent stage creation conflicted. Retry the request."},
                ) from exc
    raise ApiError("VALIDATION_ERROR", details={"ordinal": "Concurrent stage creation conflicted. Retry the request."})


def _is_stage_ordinal_conflict(exc: IntegrityError) -> bool:
    """True only for a unique violation of ux_stages_event_kind_ordinal.

    psycopg3 exposes the SQLSTATE as `sqlstate` (pgcode is the psycopg2 name);
    both are accepted here.
    """
    orig = getattr(exc, "orig", None)
    if orig is None:
        return False
    state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return bool(
        state == "23505"
        and getattr(getattr(orig, "diag", None), "constraint_name", None) == "ux_stages_event_kind_ordinal"
    )


STAGE_TRANSITIONS = {
    "draft": {"sealed"},
    "sealed": {"armed", "draft"},
    "armed": {"active"},
    "active": {"paused", "ended"},
    "paused": {"active", "ended"},
    "ended": {"evaluating"},
    "evaluating": {"released"},
    "released": {"final"},
}


class StageControlIn(BaseModel):
    action: str
    reason: str = Field(min_length=3, max_length=500)
    seconds: int | None = None


@router.post("/admin/stages/{stage_id}/control")
def control_stage(
    stage_id: str,
    body: StageControlIn,
    request: Request,
    p: Principal = Depends(step_up_verified),
):
    """arm / start / pause / resume / extend / end - reason code required (ADM-LV-02)."""
    # TWO-PERSON (REM-005): a second independent approver for stage end / extend
    # is deferred to v1; step-up + a mandatory audited reason is enforced here.
    reason = _require_reason(body.reason)
    action = body.action
    mapping = {
        "seal": ("draft", "sealed"),
        "arm": ("sealed", "armed"),
        "start": ("armed", "active"),
        "resume": ("paused", "active"),
        "pause": ("active", "paused"),
        "end": ("active", "ended"),
    }
    with app_session() as s:
        # REM-001 tenant scope: load the stage through its event's tenant.
        st_row = require_stage_in_tenant(s, stage_id, p.tenant_id)
        st = (
            s.execute(
                text("SELECT id, status, ends_at, starts_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR UPDATE"),
                {"s": stage_id},
            )
            .mappings()
            .first()
        )
        if st is None:
            raise ApiError("NOT_FOUND")
        now = s.execute(text("SELECT clock_timestamp()")).scalar_one()
        if action in ("arm", "seal"):
            _from, _to = mapping[action]
            if st["status"] != _from:
                raise ApiError("VALIDATION_ERROR", details={"transition": f"Cannot {action} from {st['status']}."})
            s.execute(text("UPDATE app.stages SET status=:to WHERE id = CAST(:s AS uuid)"), {"to": _to, "s": stage_id})
        elif action == "start":
            if st["status"] != "armed":
                raise ApiError(
                    "VALIDATION_ERROR", details={"transition": f"Arm the stage first (status is {st['status']})."}
                )
            s.execute(
                text(
                    "UPDATE app.stages SET status='active', starts_at=:now, started_at=:now, "
                    "ends_at=:now + make_interval(mins => COALESCE(app.stages.duration_minutes, e.duration_minutes)) "
                    "FROM app.events e WHERE app.stages.id = CAST(:s AS uuid) AND e.id = app.stages.event_id"
                ),
                {"now": now, "s": stage_id},
            )
        elif action == "pause":
            if st["status"] != "active":
                raise ApiError("VALIDATION_ERROR", details={"transition": "Only an active stage can pause."})
            s.execute(text("UPDATE app.stages SET status='paused' WHERE id = CAST(:s AS uuid)"), {"s": stage_id})
        elif action == "resume":
            if st["status"] != "paused":
                raise ApiError("VALIDATION_ERROR", details={"transition": "Only a paused stage can resume."})
            # TIM-05: shift ends_at by the pause duration measured from the real
            # active -> paused transition, not stage start or an extend action's
            # paused -> paused audit row. Legacy builds recorded 'pause' as the
            # resulting status, so accept that spelling as well.
            paused_at = s.execute(
                text(
                    "SELECT created_at FROM app.stage_transitions WHERE stage_id = CAST(:s AS uuid) "
                    "AND from_status = 'active' AND to_status IN ('paused', 'pause') "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"s": stage_id},
            ).scalar_one_or_none()
            if paused_at is not None:
                s.execute(
                    text(
                        "UPDATE app.stages SET status='active', ends_at = ends_at + make_interval(secs => LEAST(7200, GREATEST(0, EXTRACT(epoch FROM (CAST(:now AS timestamptz) - CAST(:p AS timestamptz)))::int))) WHERE id = CAST(:s AS uuid)"
                    ),
                    {"s": stage_id, "p": paused_at, "now": now},
                )
            else:
                s.execute(text("UPDATE app.stages SET status='active' WHERE id = CAST(:s AS uuid)"), {"s": stage_id})
        elif action == "extend":
            seconds = int(body.seconds or 0)
            if seconds <= 0 or seconds > 3600:
                raise ApiError("VALIDATION_ERROR", details={"seconds": "1..3600"})
            # F-C-10 follow-up: extend must be gated on the stage status and
            # must not silently no-op when there is no deadline to move.
            if st["status"] not in ("active", "paused"):
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"transition": "Only an active or paused stage can be extended."},
                )
            if st["ends_at"] is None:
                raise ApiError("VALIDATION_ERROR", details={"ends_at": "This stage has no deadline to extend."})
            s.execute(
                text(
                    "UPDATE app.stages SET ends_at = ends_at + make_interval(secs => :sec) WHERE id = CAST(:s AS uuid)"
                ),
                {"sec": seconds, "s": stage_id},
            )
        elif action == "end":
            if st["status"] not in ("active", "paused"):
                raise ApiError("VALIDATION_ERROR", details={"transition": "Only an active or paused stage can end."})
            s.execute(
                text("UPDATE app.stages SET status='ended', ended_at=:now WHERE id = CAST(:s AS uuid)"),
                {"now": now, "s": stage_id},
            )
        else:
            raise ApiError("VALIDATION_ERROR", details={"action": "Unknown action."})
        # F-C-01: record the resulting status, never the action verb. The pause
        # path used to write to_status='pause' while resume looked up 'paused',
        # so resume raised NoResultFound (500) and the stage stayed paused
        # forever. 'extend' does not change the status, so the current status is
        # the accurate resulting value for that row.
        to_status = mapping[action][1] if action in mapping else st["status"]
        s.execute(
            text(
                "INSERT INTO app.stage_transitions (id, stage_id, from_status, to_status, actor_id, reason_code) "
                "VALUES (CAST(:id AS uuid), CAST(:s AS uuid), :f, :t, CAST(:u AS uuid), :r)"
            ),
            {"id": str(uuid7()), "s": stage_id, "f": st["status"], "t": to_status, "u": p.id, "r": reason},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action=f"stage.{action}",
            entity_type="stage",
            entity_id=stage_id,
            request_id=request.state.request_id,
            event_scope=f"event:{st_row['event_id']}",
            details={"reason": reason},
        )
    return {"ok": True, "action": action}


class StageReleaseIn(BaseModel):
    # F-C-15: the action is required; an unknown or missing action must fail
    # before any state is touched.
    action: str
    reason: str = Field(min_length=3, max_length=500)


@router.post("/admin/stages/{stage_id}/release")
def release_results(
    stage_id: str,
    body: StageReleaseIn,
    request: Request,
    p: Principal = Depends(step_up_verified),
):
    """ENDED -> EVALUATING -> RELEASED: publishes verdicts and leaderboard (ADM-RS-04)."""
    # F-C-15: validate the action BEFORE any operation; an unknown or misspelled
    # action must fail cleanly and never write a bogus entry into the audit
    # chain (previously unknown actions returned 200 ok).
    action = body.action
    if action not in ("evaluate", "release"):
        raise ApiError("VALIDATION_ERROR", details={"action": "action must be 'evaluate' or 'release'."})
    # TWO-PERSON (REM-005): a second approver for result release is deferred to
    # v1; step-up + a mandatory audited reason is enforced here.
    reason = _require_reason(body.reason)

    result = {"ok": True}
    with app_session() as s:
        st_row = require_stage_in_tenant(s, stage_id, p.tenant_id)  # REM-001 tenant scope
        st = (
            s.execute(
                text("SELECT status, results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR UPDATE"),
                {"s": stage_id},
            )
            .mappings()
            .first()
        )
        if st is None:
            raise ApiError("NOT_FOUND")
        if action == "evaluate" and st["status"] != "ended":
            raise ApiError("VALIDATION_ERROR", details={"transition": "Stage must be ended first."})
        if action == "release":
            if st["status"] not in ("ended", "evaluating", "released", "final"):
                raise ApiError("VALIDATION_ERROR", details={"transition": f"Cannot release from {st['status']}."})
            # REM-006: release readiness gate. Block while any review item is
            # open, a dispute is open, or the audit chain is broken.
            ok, blockers = _finalize_preflight(s, str(st_row["event_id"]))
            if not ok:
                raise ApiError("RELEASE_BLOCKED", details={"reason": "; ".join(blockers), "blockers": blockers})
        if action == "evaluate":
            if st["status"] == "ended":
                s.execute(
                    text("UPDATE app.stages SET status='evaluating' WHERE id = CAST(:s AS uuid)"),
                    {"s": stage_id},
                )
            elif st["status"] != "evaluating":
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"transition": f"Cannot evaluate from {st['status']}."},
                )
            # Per-submission jobs were enqueued on acceptance. Evaluation
            # must not run the release defaults, penalties, or visibility changes.
            result["evaluating"] = True

        elif action == "release":
            if st["results_published_at"] is not None:
                result["already_published"] = True
                # Event-day recovery: if the publication transaction committed
                # but its public snapshot job died, participants would see
                # "No results published yet" forever. Re-arm the refresh.
                fresh_snapshot = s.execute(
                    text(
                        "SELECT 1 FROM app.leaderboard_snapshots WHERE stage_id = CAST(:s AS uuid) "
                        "AND visibility = 'public' AND created_at >= CAST(:p AS timestamptz) LIMIT 1"
                    ),
                    {"s": stage_id, "p": st["results_published_at"]},
                ).first()
                refresh_pending = s.execute(
                    text(
                        "SELECT 1 FROM app.jobs WHERE kind = 'refresh_leaderboard' "
                        "AND payload ->> 'stage_id' = :s AND status IN ('queued', 'running') LIMIT 1"
                    ),
                    {"s": stage_id},
                ).first()
                if fresh_snapshot is None and refresh_pending is None:
                    enqueue(s, "refresh_leaderboard", {"stage_id": stage_id, "visibility": "public"})
                    result["snapshot_refresh_queued"] = True
            else:
                if st["status"] not in ("ended", "evaluating", "released", "final"):
                    raise ApiError(
                        "VALIDATION_ERROR",
                        details={"transition": f"Cannot release from {st['status']}."},
                    )
                blockers = stage_release_blockers(s, stage_id)
                if any(blockers.values()):
                    raise ApiError(
                        "VALIDATION_ERROR",
                        message="Results cannot be released while scoring or required review work remains.",
                        details={"release_blocked": blockers},
                    )

                pending_publish = s.execute(
                    text(
                        "SELECT 1 FROM app.jobs WHERE kind = 'release_feedback' "
                        "AND payload ->> 'stage_id' = :s AND payload ->> 'publish' = 'true' "
                        "AND status IN ('queued', 'running') LIMIT 1"
                    ),
                    {"s": stage_id},
                ).first()
                if st["status"] not in ("released", "final"):
                    s.execute(
                        text("UPDATE app.stages SET status='released' WHERE id = CAST(:s AS uuid)"),
                        {"s": stage_id},
                    )
                if pending_publish is not None:
                    result["release_pending"] = True
                else:
                    enqueue(s, "release_feedback", {"stage_id": stage_id, "publish": True})
                    result["release_pending"] = True

        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action=f"stage.{action}",
            entity_type="stage",
            entity_id=stage_id,
            request_id=request.state.request_id,
            event_scope=f"event:{st_row['event_id']}",
            details={"reason": reason, **{k: v for k, v in result.items() if k != "ok"}},
        )
    return result


@router.post("/admin/jobs/{job_id}/requeue")
def requeue_dead_job(job_id: str, request: Request, p: Principal = Depends(step_up_verified)):
    """Requeue one dead-lettered job (runbook: result-publication recovery).

    The release barrier counts dead jobs as unfinished work by design. This
    is the supported recovery action so an operator never edits app.jobs by
    hand during an event. Handlers stay idempotent under redelivery.
    """
    if not _is_uuid(job_id):
        raise ApiError("VALIDATION_ERROR", details={"job_id": "Provide a job id."})
    with app_session() as s:
        row = (
            s.execute(
                text("SELECT id, kind, status, attempts FROM app.jobs WHERE id = CAST(:j AS uuid) FOR UPDATE"),
                {"j": job_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("NOT_FOUND", details={"job_id": "No such job."})
        if row["status"] != "dead":
            raise ApiError("VALIDATION_ERROR", details={"job_id": f"Job is {row['status']}, not dead."})
        s.execute(
            text(
                # lease_owner is cleared with lease_until like every other
                # requeue path (jobs.py fail/retry/requeue_expired_leases): a
                # stale owner on a queued row is junk that would show up in
                # operator job views.
                "UPDATE app.jobs SET status='queued', attempts=0, run_after=now(), lease_until=NULL, "
                "lease_owner=NULL, last_error=NULL, updated_at=now() WHERE id = CAST(:j AS uuid)"
            ),
            {"j": job_id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="job.requeued",
            entity_type="job",
            entity_id=job_id,
            request_id=request.state.request_id,
            details={"kind": row["kind"], "previous_attempts": int(row["attempts"])},
        )
    return {"ok": True, "kind": row["kind"]}


# --- teams and admin-managed participants -------------------------------------


def admin_step_up_verified(p: Principal = Depends(step_up_verified)) -> Principal:
    """Restrict sensitive participant operations to admins with a recent password check."""
    if p.role != "admin":
        raise ApiError("AUTH_FORBIDDEN")
    return p


class TeamIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)


@router.post("/admin/events/{event_id}/teams", status_code=201)
def create_team(event_id: str, body: TeamIn, request: Request, p: Principal = Depends(admin_step_up_verified)):
    import secrets

    with app_session() as s:
        ev = require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        # Re-read the row under FOR UPDATE for the capacity check.
        ev_locked = s.execute(
            text("SELECT max_teams, config FROM app.events WHERE id = CAST(:e AS uuid) FOR UPDATE"),
            {"e": event_id},
        ).first()
        if ev_locked is None:
            raise ApiError("NOT_FOUND")
        max_teams = int(ev_locked[0] or ev["max_teams"])
        count = s.execute(
            text("SELECT count(*) FROM app.teams WHERE event_id = CAST(:e AS uuid)"),
            {"e": event_id},
        ).scalar_one()
        if int(count) >= max_teams:
            raise ApiError("VALIDATION_ERROR", details={"capacity": f"Team cap ({max_teams}) reached."})
        team_id = str(uuid7())
        join_code = secrets.token_hex(4).upper()
        s.execute(
            text(
                "INSERT INTO app.teams (id, event_id, name, join_code) VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :name, :jc)"
            ),
            {"id": team_id, "e": event_id, "name": body.name, "jc": join_code},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="team.created",
            entity_type="team",
            entity_id=team_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
        )
    return {"team_id": team_id, "join_code": join_code}


@router.get("/admin/events/{event_id}/teams")
def list_teams(event_id: str, p: Principal = Depends(require_organizer)):

    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        rows = (
            s.execute(
                text(
                    "SELECT t.id, t.name, count(DISTINCT tm.user_id) AS member_count "
                    "FROM app.teams t LEFT JOIN app.team_members tm ON tm.team_id = t.id "
                    "WHERE t.event_id = CAST(:e AS uuid) "
                    "GROUP BY t.id, t.name ORDER BY t.name"
                ),
                {"e": event_id},
            )
            .mappings()
            .all()
        )
    return {"teams": [dict(row) for row in rows]}


class ParticipantCreateIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=2, max_length=160)
    team_id: str


class ParticipantTeamIn(BaseModel):
    team_id: str


class AdminPasswordResetIn(BaseModel):
    password: str = Field(min_length=12, max_length=200)


@router.post("/admin/events/{event_id}/participants", status_code=201)
def register_event_participant(
    event_id: str,
    body: ParticipantCreateIn,
    request: Request,
    p: Principal = Depends(admin_step_up_verified),
):
    """Create a passwordless participant and attach them directly to an event team."""
    user_id = None
    password_setup_required = True
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        event = (
            s.execute(
                text("SELECT tenant_id, max_participants FROM app.events WHERE id = CAST(:e AS uuid) FOR UPDATE"),
                {"e": event_id},
            )
            .mappings()
            .first()
        )
        if event is None:
            raise ApiError("NOT_FOUND")

        team = require_team_in_tenant(s, body.team_id, p.tenant_id)  # REM-001 tenant scope
        if str(team["event_id"]) != event_id:
            raise ApiError("VALIDATION_ERROR", details={"team_id": "Choose a team from this event."})
        # Lock the team row FOR UPDATE so the per-member-cap count below
        # serializes concurrent adds to this team (TEAM_FULL semantics).
        s.execute(text("SELECT 1 FROM app.teams WHERE id = CAST(:t AS uuid) FOR UPDATE"), {"t": body.team_id})

        member_count = s.execute(
            text(
                "SELECT count(DISTINCT tm.user_id) FROM app.team_members tm "
                "JOIN app.teams t ON t.id = tm.team_id WHERE t.event_id = CAST(:e AS uuid)"
            ),
            {"e": event_id},
        ).scalar_one()
        if int(member_count) >= int(event["max_participants"]):
            raise ApiError(
                "VALIDATION_ERROR",
                details={"capacity": f"Participant cap ({event['max_participants']}) reached."},
            )
        # per-team member cap: the target team row is locked FOR UPDATE above,
        # so concurrent adds to one team serialize before this count.
        team_member_count = s.execute(
            text("SELECT count(*) FROM app.team_members WHERE team_id = CAST(:t AS uuid)"),
            {"t": body.team_id},
        ).scalar_one()
        if int(team_member_count) >= settings.max_team_members:
            raise ApiError("TEAM_FULL", details={"team_id": f"Team member cap ({settings.max_team_members}) reached."})

        try:
            existing = (
                s.execute(
                    text(
                        "SELECT id, tenant_id, role, password_hash FROM app.users "
                        "WHERE lower(email) = :email FOR UPDATE"
                    ),
                    {"email": body.email.lower()},
                )
                .mappings()
                .first()
            )
            if existing is None:
                user_id = str(uuid7())
                s.execute(
                    text(
                        "INSERT INTO app.users "
                        "(id, tenant_id, email, name, role, password_hash, registration_id) "
                        "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), :email, :name, "
                        "'participant', NULL, :registration_id)"
                    ),
                    {
                        "id": user_id,
                        "tenant": str(event["tenant_id"]),
                        "email": body.email.lower(),
                        "name": body.name,
                        "registration_id": str(uuid7())[:8],
                    },
                )
            else:
                user_id = str(existing["id"])
                if str(existing["tenant_id"]) != str(event["tenant_id"]) or existing["role"] != "participant":
                    raise ApiError(
                        "VALIDATION_ERROR",
                        details={"email": "This email is already registered for a different account role or tenant."},
                    )
                membership = s.execute(
                    text(
                        "SELECT t.id FROM app.team_members tm "
                        "JOIN app.teams t ON t.id = tm.team_id "
                        "WHERE tm.user_id = CAST(:u AS uuid) AND t.event_id = CAST(:e AS uuid)"
                    ),
                    {"u": user_id, "e": event_id},
                ).first()
                if membership is not None:
                    raise ApiError(
                        "VALIDATION_ERROR",
                        details={
                            "email": "This participant already belongs to a team in this event. Use team reassignment."
                        },
                    )
                password_setup_required = existing["password_hash"] is None

            s.execute(
                text(
                    "INSERT INTO app.team_members (id, team_id, user_id) "
                    "VALUES (CAST(:id AS uuid), CAST(:team AS uuid), CAST(:user AS uuid))"
                ),
                {"id": str(uuid7()), "team": body.team_id, "user": user_id},
            )
            audit_write(
                s,
                actor_id=p.id,
                actor_role=p.role,
                action="participant.registered",
                entity_type="user",
                entity_id=user_id,
                request_id=request.state.request_id,
                event_scope=f"event:{event_id}",
                details={
                    "email": body.email.lower(),
                    "team_id": body.team_id,
                    "password_setup_required": password_setup_required,
                },
            )
        except IntegrityError:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"email": "This email or team membership already exists. Refresh the roster and retry."},
            ) from None

    return {
        "participant_id": user_id,
        "email": body.email.lower(),
        "team_id": body.team_id,
        "password_setup_required": password_setup_required,
    }


@router.patch("/admin/events/{event_id}/participants/{user_id}/team")
def reassign_event_participant(
    event_id: str,
    user_id: str,
    body: ParticipantTeamIn,
    request: Request,
    p: Principal = Depends(admin_step_up_verified),
):
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        team = require_team_in_tenant(s, body.team_id, p.tenant_id)  # REM-001 tenant scope
        if str(team["event_id"]) != event_id:
            raise ApiError("VALIDATION_ERROR", details={"team_id": "Choose a team from this event."})
        # Re-lock the target team row for the membership insert.
        s.execute(text("SELECT 1 FROM app.teams WHERE id = CAST(:t AS uuid) FOR UPDATE"), {"t": body.team_id})
        current = s.execute(
            text(
                "SELECT tm.team_id FROM app.team_members tm "
                "JOIN app.teams t ON t.id = tm.team_id "
                "JOIN app.users u ON u.id = tm.user_id "
                "WHERE tm.user_id = CAST(:u AS uuid) AND t.event_id = CAST(:e AS uuid) "
                "AND u.role = 'participant' FOR UPDATE"
            ),
            {"u": user_id, "e": event_id},
        ).first()
        if current is None:
            raise ApiError("NOT_FOUND")
        if str(current[0]) != body.team_id:
            target_count = s.execute(
                text("SELECT count(*) FROM app.team_members WHERE team_id = CAST(:team AS uuid)"),
                {"team": body.team_id},
            ).scalar_one()
            if int(target_count) >= settings.max_team_members:
                raise ApiError(
                    "TEAM_FULL",
                    details={"team_id": f"Team member cap ({settings.max_team_members}) reached."},
                )
            s.execute(
                text("DELETE FROM app.team_members WHERE user_id = CAST(:u AS uuid) AND team_id = CAST(:t AS uuid)"),
                {"u": user_id, "t": str(current[0])},
            )
            s.execute(
                text(
                    "INSERT INTO app.team_members (id, team_id, user_id) "
                    "VALUES (CAST(:id AS uuid), CAST(:team AS uuid), CAST(:user AS uuid))"
                ),
                {"id": str(uuid7()), "team": body.team_id, "user": user_id},
            )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="participant.team_reassigned",
            entity_type="user",
            entity_id=user_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"from_team_id": str(current[0]), "to_team_id": body.team_id},
        )
    return {"ok": True, "team_id": body.team_id}


@router.delete("/admin/events/{event_id}/participants/{user_id}")
def remove_event_participant(
    event_id: str,
    user_id: str,
    request: Request,
    p: Principal = Depends(admin_step_up_verified),
):
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        row = s.execute(
            text(
                "SELECT tm.team_id FROM app.team_members tm "
                "JOIN app.teams t ON t.id = tm.team_id "
                "JOIN app.users u ON u.id = tm.user_id "
                "WHERE tm.user_id = CAST(:u AS uuid) AND t.event_id = CAST(:e AS uuid) "
                "AND u.role = 'participant' FOR UPDATE"
            ),
            {"u": user_id, "e": event_id},
        ).first()
        if row is None:
            raise ApiError("NOT_FOUND")
        s.execute(
            text("DELETE FROM app.team_members WHERE user_id = CAST(:u AS uuid) AND team_id = CAST(:t AS uuid)"),
            {"u": user_id, "t": str(row[0])},
        )
        remaining_memberships = s.execute(
            text("SELECT count(*) FROM app.team_members WHERE user_id = CAST(:u AS uuid)"),
            {"u": user_id},
        ).scalar_one()
        if int(remaining_memberships) == 0:
            s.execute(
                text("UPDATE app.users SET token_version = token_version + 1 WHERE id = CAST(:u AS uuid)"),
                {"u": user_id},
            )
            s.execute(
                text(
                    "UPDATE app.sessions SET revoked_at = now() WHERE user_id = CAST(:u AS uuid) AND revoked_at IS NULL"
                ),
                {"u": user_id},
            )
            s.execute(
                text("UPDATE app.refresh_tokens SET status = 'revoked' WHERE user_id = CAST(:u AS uuid)"),
                {"u": user_id},
            )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="participant.removed_from_event",
            entity_type="user",
            entity_id=user_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"remaining_team_memberships": int(remaining_memberships)},
        )
    return {"ok": True}


@router.post("/admin/users/{user_id}/password-reset")
def admin_reset_user_password(
    user_id: str,
    body: AdminPasswordResetIn,
    request: Request,
    p: Principal = Depends(admin_step_up_verified),
):
    if user_id == p.id:
        raise ApiError("VALIDATION_ERROR", details={"user_id": "Use another admin account to reset your own password."})
    with app_session() as s:
        # REM-001 tenant scope: only reset users in the caller's tenant.
        tid = require_tenant(s, p.tenant_id)
        user = (
            s.execute(
                text(
                    "SELECT email FROM app.users WHERE id = CAST(:u AS uuid) AND tenant_id = CAST(:t AS uuid) FOR UPDATE"
                ),
                {"u": user_id, "t": tid},
            )
            .mappings()
            .first()
        )
        if user is None:
            raise ApiError("NOT_FOUND")
        s.execute(
            text(
                "UPDATE app.users SET password_hash = :pw, token_version = token_version + 1 "
                "WHERE id = CAST(:u AS uuid)"
            ),
            {"pw": security.hash_password(body.password), "u": user_id},
        )
        s.execute(
            text("UPDATE app.sessions SET revoked_at = now() WHERE user_id = CAST(:u AS uuid) AND revoked_at IS NULL"),
            {"u": user_id},
        )
        s.execute(
            text("UPDATE app.refresh_tokens SET status = 'revoked' WHERE user_id = CAST(:u AS uuid)"),
            {"u": user_id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="auth.password_reset_by_admin",
            entity_type="user",
            entity_id=user_id,
            request_id=request.state.request_id,
            details={"target_email": user["email"]},
        )
    return {"ok": True, "email": user["email"]}


@router.get("/admin/events/{event_id}/participants")
def list_participants(
    event_id: str,
    search: str | None = Query(default=None, max_length=160),
    team_id: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = None,
    email: str | None = None,
    p: Principal = Depends(require_organizer),
):
    """Tenant-scoped participant roster (REM-001) with roster filters and pagination.

    ``search`` matches name or email case-insensitively with LIKE wildcards
    escaped; ``email`` is the narrower email-substring filter used by the
    admin console. When a ``cursor`` is supplied it takes precedence and the
    page is keyset-paginated; otherwise the page is computed from ``offset``.
    The response carries both shapes' metadata.
    """
    search_term = search.strip() if search is not None else None
    if search is not None and not search_term:
        raise ApiError("VALIDATION_ERROR", details={"search": "Search must not be blank."})
    if search_term is not None and any(ord(char) < 32 for char in search_term):
        raise ApiError("VALIDATION_ERROR", details={"search": "Search contains an invalid control character."})
    if team_id is not None:
        try:
            team_id = str(uuid.UUID(team_id))
        except ValueError:
            raise ApiError("VALIDATION_ERROR", details={"team_id": "Must be a valid UUID."}) from None
    escaped_search = search_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") if search_term else None
    use_cursor = bool(cursor)
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        clauses = ["t.event_id = CAST(:e AS uuid)", "u.role = 'participant'"]
        binds: dict = {"e": event_id, "n": limit}
        if escaped_search:
            clauses.append("(u.name ILIKE :search ESCAPE '\\' OR u.email ILIKE :search ESCAPE '\\')")
            binds["search"] = f"%{escaped_search}%"
        if email:
            escaped_email = email.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("lower(u.email) LIKE :email ESCAPE '\\'")
            binds["email"] = f"%{escaped_email}%"
        if team_id:
            clauses.append("t.id = CAST(:team_id AS uuid)")
            binds["team_id"] = team_id
        if cursor:
            try:
                cur_email, cur_id = cursor.split("\t", 1)
                uuid.UUID(cur_id)  # a tampered cursor must fail as 422, not a DB cast error
            except ValueError as err:
                raise ApiError("VALIDATION_ERROR", details={"cursor": "Invalid cursor."}) from err
            clauses.append("(lower(u.email), u.id) > (lower(:cemail), CAST(:cid AS uuid))")
            binds["cemail"] = cur_email
            binds["cid"] = cur_id
        else:
            binds["o"] = offset
        rows = (
            s.execute(
                text(
                    "SELECT u.id, u.email, u.name, u.role, t.id AS team_id, t.name AS team_name, "  # nosec B608  # clauses are static column predicates; user values bound via :e/:search/:email/:team_id/:cemail/:cid/:n/:o
                    "(u.password_hash IS NOT NULL) AS password_set, u.created_at "
                    "FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.users u ON u.id = tm.user_id "
                    "WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY lower(u.email), u.id LIMIT :n"
                    + ("" if use_cursor else " OFFSET :o")
                ),
                binds,
            )
            .mappings()
            .all()
        )
        # Total is the count of all rows matching the non-cursor filters only.
        total_clauses = [c for c in clauses if not c.startswith("(lower(u.email), u.id)")]
        total_binds = {k: v for k, v in binds.items() if k in {"e", "search", "email", "team_id"}}
        total = s.execute(
            text(
                "SELECT count(DISTINCT u.id) FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "  # nosec B608  # total_clauses are the same static column predicates minus the cursor clause; user values bound via total_binds
                "JOIN app.users u ON u.id = tm.user_id WHERE " + " AND ".join(total_clauses)
            ),
            total_binds,
        ).scalar_one()
    items = [dict(r) for r in rows]
    next_cursor = None
    # Emitted whenever the page is full, page 1 included: page 1 arrives without
    # a cursor, so gating on use_cursor here would never surface "Load more"
    # and silently truncate rosters larger than one page.
    if len(items) >= limit:
        last = items[-1]
        next_cursor = f"{last['email']}\t{last['id']}"
    return {
        "participants": items,
        "next_cursor": next_cursor,
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }


# --- challenges ----------------------------------------------------------------


class ChallengeIn(BaseModel):
    slug: str = Field(pattern="^[a-z0-9-]+$")
    # F-C-18: app.challenge_versions.title is VARCHAR(200); longer values used
    # to fail inside the INSERT with a database 500 instead of a clean 422.
    title: str = Field(min_length=3, max_length=200)
    instructions_markdown: str | None = None


@router.get("/admin/events/{event_id}/challenges")
def list_challenge_versions(event_id: str, p: Principal = Depends(require_organizer)):
    """List safe challenge metadata without participant content or ground-truth secrets."""
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        rows = (
            s.execute(
                text(
                    "SELECT id, slug, title, version, status, content_hash, frozen_at, published_at, created_at "
                    "FROM app.challenge_versions WHERE event_id = CAST(:e AS uuid) "
                    "ORDER BY created_at DESC LIMIT 200"
                ),
                {"e": event_id},
            )
            .mappings()
            .all()
        )
    return {"challenges": [dict(row) for row in rows]}


@router.post("/admin/events/{event_id}/challenges", status_code=201)
def create_challenge(event_id: str, body: ChallengeIn, request: Request, p: Principal = Depends(step_up_verified)):
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        cid = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.challenge_versions (id, event_id, slug, title, version, instructions_md) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :slug, :title, 1, :inst)"
            ),
            {"id": cid, "e": event_id, "slug": body.slug, "title": body.title, "inst": body.instructions_markdown},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="challenge.created",
            entity_type="challenge",
            entity_id=cid,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
        )
    return {"challenge_id": cid}


@router.post("/admin/challenges/{challenge_id}/files")
async def upload_files(
    challenge_id: str, request: Request, file: UploadFile = File(...), p: Principal = Depends(step_up_verified)
):
    """Multipart upload of one source file (path passed as filename). Content is
    stored inertly as text; never executed (SEC-03). Size and count limits apply."""
    # Read in bounded chunks and abort as soon as the 512 KiB cap is exceeded,
    # instead of buffering the whole upload before checking its size.
    limit = 512 * 1024
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ApiError("VALIDATION_ERROR", details={"file": "Max 512 KiB per file."})
        chunks.append(chunk)
    content = b"".join(chunks)
    path = file.filename or ""
    norm = normalize_virtual_path(path)
    if norm is None:
        raise ApiError("PATH_INVALID")
    text_content = content.decode("utf-8", errors="replace")
    line_count = text_content.count("\n") + 1
    with app_session() as s:
        cv = require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
        # Lock the challenge version row so concurrent ground-truth writes
        # serialize against the status check.
        cv_lock = s.execute(
            text("SELECT status FROM app.challenge_versions WHERE id = CAST(:c AS uuid) FOR UPDATE"),
            {"c": challenge_id},
        ).first()
        if cv_lock is None:
            raise ApiError("NOT_FOUND")
        if cv_lock[0] not in ("draft", "reviewed"):
            raise ApiError("GROUND_TRUTH_LOCKED")
        s.execute(
            text(
                "INSERT INTO app.challenge_files (id, challenge_version_id, path, lang, content, sha256, size_bytes, line_count) "
                "VALUES (CAST(:id AS uuid), CAST(:c AS uuid), :p, :lang, :content, :sha, :size, :lines) "
                "ON CONFLICT (challenge_version_id, path) DO UPDATE SET content = EXCLUDED.content, sha256 = EXCLUDED.sha256, "
                "size_bytes = EXCLUDED.size_bytes, line_count = EXCLUDED.line_count"
            ),
            {
                "id": str(uuid7()),
                "c": challenge_id,
                "p": norm,
                "lang": _lang_for(norm),
                "content": text_content,
                "sha": hashlib.sha256(content).hexdigest(),
                "size": len(content),
                "lines": line_count,
            },
        )
        # rebuild the search line index for this file (sealed index, FE-04)
        s.execute(
            text("DELETE FROM app.challenge_file_lines WHERE challenge_version_id = CAST(:c AS uuid) AND path = :p"),
            {"c": challenge_id, "p": norm},
        )
        for i, line in enumerate(text_content.splitlines()[:5000], start=1):
            s.execute(
                text(
                    "INSERT INTO app.challenge_file_lines (id, challenge_version_id, path, line_number, line_text) "
                    "VALUES (CAST(:id AS uuid), CAST(:c AS uuid), :p, :ln, :lt)"
                ),
                {"id": str(uuid7()), "c": challenge_id, "p": norm, "ln": i, "lt": line[:500]},
            )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="challenge.file_uploaded",
            entity_type="challenge",
            entity_id=challenge_id,
            request_id=request.state.request_id,
            details={"path": norm},
            event_scope=f"event:{cv['event_id']}",
        )
    return {"ok": True, "path": norm, "line_count": line_count}


def _lang_for(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else "text"
    return {
        "py": "python",
        "js": "javascript",
        "ts": "typescript",
        "html": "html",
        "css": "css",
        "json": "json",
        "md": "markdown",
        "sql": "sql",
    }.get(ext, "text")


@router.post("/admin/challenges/{challenge_id}/freeze")
def freeze_challenge(challenge_id: str, request: Request, p: Principal = Depends(step_up_verified)):
    with app_session() as s:
        cv = require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
        cv_locked = s.execute(
            text("SELECT status FROM app.challenge_versions WHERE id = CAST(:c AS uuid) FOR UPDATE"),
            {"c": challenge_id},
        ).first()
        if cv_locked is None:
            raise ApiError("NOT_FOUND")
        if cv_locked[0] not in ("draft", "reviewed"):
            raise ApiError("GROUND_TRUTH_LOCKED")
        files = s.execute(
            text("SELECT sha256 FROM app.challenge_files WHERE challenge_version_id = CAST(:c AS uuid) ORDER BY path"),
            {"c": challenge_id},
        ).all()
        if not files:
            raise ApiError("VALIDATION_ERROR", details={"files": "Upload at least one file before freezing."})
        content_hash = "sha256:" + hashlib.sha256("".join(f[0] for f in files).encode()).hexdigest()
        s.execute(
            text(
                "UPDATE app.challenge_versions SET status='sealed', content_hash=:h, frozen_at=now() WHERE id = CAST(:c AS uuid)"
            ),
            {"h": content_hash, "c": challenge_id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="challenge.frozen",
            entity_type="challenge",
            entity_id=challenge_id,
            request_id=request.state.request_id,
            details={"content_hash": content_hash},
            event_scope=f"event:{cv['event_id']}",
        )
    return {"ok": True, "content_hash": content_hash}


class ChallengePublishIn(BaseModel):
    stage_id: str


@router.post("/admin/challenges/{challenge_id}/publish")
def publish_challenge(
    challenge_id: str, body: ChallengePublishIn, request: Request, p: Principal = Depends(step_up_verified)
):
    stage_id = body.stage_id
    if not stage_id:
        raise ApiError("VALIDATION_ERROR", details={"stage_id": "Required."})
    with app_session() as s:
        cv = require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
        cv_locked = (
            s.execute(
                text("SELECT status FROM app.challenge_versions WHERE id = CAST(:c AS uuid) FOR UPDATE"),
                {"c": challenge_id},
            )
            .mappings()
            .first()
        )
        if cv_locked is None:
            raise ApiError("NOT_FOUND")
        if cv_locked["status"] not in ("sealed",):
            raise ApiError("GROUND_TRUTH_LOCKED")
        # REM-001: the stage must belong to the same event (and tenant).
        stage = require_stage_in_tenant(s, stage_id, p.tenant_id)
        if str(stage["event_id"]) != str(cv["event_id"]):
            raise ApiError("VALIDATION_ERROR", details={"stage_id": "Stage must belong to the challenge's event."})
        s.execute(
            text(
                "UPDATE app.challenge_versions SET status='published', published_at=now() WHERE id = CAST(:c AS uuid)"
            ),
            {"c": challenge_id},
        )
        s.execute(
            text(
                "INSERT INTO app.assignments (id, event_id, stage_id, challenge_version_id) VALUES (CAST(:id AS uuid), CAST(:e AS uuid), CAST(:s AS uuid), CAST(:c AS uuid))"
            ),
            {"id": str(uuid7()), "e": str(cv["event_id"]), "s": stage_id, "c": challenge_id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="challenge.published",
            entity_type="challenge",
            entity_id=challenge_id,
            request_id=request.state.request_id,
            details={"stage_id": stage_id},
            event_scope=f"event:{cv['event_id']}",
        )
    return {"ok": True}


# --- ground truth (gt_admin session; step-up required) -------------------------


class BugLocationIn(BaseModel):
    """F-C-18: bug locations were untyped dicts; malformed or missing keys
    raised KeyError/DB errors inside the gt session (500). The fields mirror
    gt.gt_locations: file_path VARCHAR(500), positive line integers."""

    file_path: str = Field(min_length=1, max_length=500)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    is_primary: bool = True


class BugAliasIn(BaseModel):
    """F-C-18: aliases were untyped dicts; weights must fit NUMERIC(3,2)."""

    keyword: str = Field(min_length=1, max_length=120)
    weight: float = Field(default=1.0, ge=0, le=9.99)


class BugIn(BaseModel):
    code: str = Field(max_length=40)
    title: str
    severity: str = Field(pattern="^(low|medium|high|critical)$")
    category: str
    points: float = Field(gt=0, le=1000)
    root_cause_group: str
    explanation: str
    fix_guidance: str | None = None
    locations: list[BugLocationIn] = Field(default_factory=list, max_length=8)
    aliases: list[BugAliasIn] = Field(default_factory=list, max_length=12)


def _compute_anchor_hash(file_path: str, line_start: int, line_end: int) -> str:
    """Stable canonical anchor for a GT location (REM-008).

    The anchor is sha256 of ``file_path|line_start|line_end`` so a frozen bug
    can be re-validated against the same canonical coordinates after a
    challenge revision. The full source-context hash (surrounding lines) is a
    future refinement tracked in REM-008 step 3.
    """
    material = f"{file_path}|{int(line_start)}|{int(line_end)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@router.post("/admin/challenges/{challenge_id}/ground-truth/bugs", status_code=201)
def add_bug(challenge_id: str, body: BugIn, request: Request, p: Principal = Depends(step_up_verified)):
    """Writes ground truth via the gt_admin role only (DAT-03)."""
    # REM-008: validate every location against the challenge's uploaded files.
    # The file must exist in app.challenge_files and the line range must fit
    # inside its line_count. We compute a canonical anchor_hash for each
    # location so a revision can re-verify the bug is still anchored.
    with app_session() as s:
        require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
        file_rows = (
            s.execute(
                text("SELECT path, line_count FROM app.challenge_files WHERE challenge_version_id = CAST(:c AS uuid)"),
                {"c": challenge_id},
            )
            .mappings()
            .all()
        )
    file_index: dict[str, int] = {str(r["path"]): int(r["line_count"]) for r in file_rows}
    for loc in body.locations:
        if loc.line_end < loc.line_start:
            raise ApiError("VALIDATION_ERROR", details={"locations": "line_end must be >= line_start."})
        line_count = file_index.get(loc.file_path)
        if line_count is None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"locations": f"file_path '{loc.file_path}' is not part of this challenge."},
            )
        if loc.line_start < 1 or loc.line_end > line_count:
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "locations": (
                        f"line range {loc.line_start}-{loc.line_end} is out of bounds for "
                        f"'{loc.file_path}' (file has {line_count} lines)."
                    )
                },
            )
    with _editable_challenge_lock(challenge_id, p.tenant_id), gt_session() as gts:
        bug_id = str(uuid7())
        gts.execute(
            text(
                "INSERT INTO gt.gt_bugs (id, challenge_version_id, code, title, severity, category, points, root_cause_group, explanation, fix_guidance) "
                "VALUES (CAST(:id AS uuid), CAST(:c AS uuid), :code, :title, :sev, :cat, :pts, :rcg, :expl, :fix)"
            ),
            {
                "id": bug_id,
                "c": challenge_id,
                "code": body.code,
                "title": body.title,
                "sev": body.severity,
                "cat": body.category,
                "pts": body.points,
                "rcg": body.root_cause_group,
                "expl": body.explanation,
                "fix": body.fix_guidance,
            },
        )
        for loc in body.locations:
            if loc.line_end < loc.line_start:
                raise ApiError(
                    "VALIDATION_ERROR", details={"locations": f"line_end < line_start for '{loc.file_path}'."}
                )
            anchor = _compute_anchor_hash(loc.file_path, loc.line_start, loc.line_end)
            gts.execute(
                text(
                    "INSERT INTO gt.gt_locations (id, bug_id, file_path, line_start, line_end, is_primary, anchor_hash) "
                    "VALUES (CAST(:id AS uuid), CAST(:b AS uuid), :fp, :ls, :le, :prim, :ah)"
                ),
                {
                    "id": str(uuid7()),
                    "b": bug_id,
                    "fp": loc.file_path,
                    "ls": loc.line_start,
                    "le": loc.line_end,
                    "prim": loc.is_primary,
                    "ah": anchor,
                },
            )
        for al in body.aliases:
            gts.execute(
                text(
                    "INSERT INTO gt.gt_aliases (id, bug_id, keyword, weight) VALUES (CAST(:id AS uuid), CAST(:b AS uuid), :kw, :w)"
                ),
                {"id": str(uuid7()), "b": bug_id, "kw": al.keyword, "w": al.weight},
            )
        audit_write(
            gts,
            actor_id=p.id,
            actor_role=p.role,
            action="gt.bug_added",
            entity_type="gt_bug",
            entity_id=bug_id,
            request_id=request.state.request_id,
            details={"code": body.code},
            event_scope=f"challenge:{challenge_id}",
        )

    return {"bug_id": bug_id}


class FlagIn(BaseModel):
    flag_key: str = Field(min_length=1, max_length=40)
    code: str = Field(min_length=4, max_length=200)
    points: float = Field(gt=0, le=500)
    max_awards: int = Field(default=99, ge=1)


class FlagPatchIn(BaseModel):
    flag_key: str | None = Field(default=None, min_length=1, max_length=40)
    code: str | None = Field(default=None, min_length=4, max_length=200)
    points: float | None = Field(default=None, gt=0, le=500)
    max_awards: int | None = Field(default=None, ge=1)


@router.get("/admin/challenges/{challenge_id}/ground-truth/flags")
def list_ground_truth_flags(challenge_id: str, p: Principal = Depends(step_up_verified)):
    """Return editable flag metadata only; neither plaintext codes nor hashes are exposed."""
    with app_session() as s:
        require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
    with gt_session() as gts:
        rows = (
            gts.execute(
                text(
                    "SELECT id, flag_key, points, max_awards, position_label, created_at "
                    "FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                    "ORDER BY created_at, flag_key"
                ),
                {"c": challenge_id},
            )
            .mappings()
            .all()
        )
    return {"flags": [dict(row) for row in rows]}


@contextmanager
def _editable_challenge_lock(challenge_id: str, tenant_id: str | None):
    """Hold the challenge row lock until the isolated ground-truth write completes.

    Tenant-scoped (REM-001): the challenge must belong to the caller's tenant
    or this raises a non-enumerating 404 before any GT write.
    """
    with app_session() as s:
        require_challenge_in_tenant(s, challenge_id, tenant_id)  # REM-001 tenant scope
        challenge = s.execute(
            text("SELECT status FROM app.challenge_versions WHERE id = CAST(:c AS uuid) FOR UPDATE"),
            {"c": challenge_id},
        ).first()
        if challenge is None:
            raise ApiError("NOT_FOUND")
        if challenge[0] not in ("draft", "reviewed"):
            raise ApiError("GROUND_TRUTH_LOCKED")
        yield


@router.post("/admin/challenges/{challenge_id}/ground-truth/flags", status_code=201)
def add_flag(challenge_id: str, body: FlagIn, request: Request, p: Principal = Depends(step_up_verified)):
    """F-C-07: flags are ground truth and must obey the same challenge-status
    lock as add_bug. The status check and the insert run in ONE gt transaction:
    the challenge row is locked FOR UPDATE, so a concurrent freeze/publish is
    serialized against the flag write and can no longer interleave (TOCTOU).
    """
    from ..security import flag_code_hash

    with _editable_challenge_lock(challenge_id, p.tenant_id):
        try:
            with gt_session() as gts:
                code_hash = flag_code_hash(body.code)
                # Exact re-post (same flag key AND same code) is idempotent (F-C-07).
                exact_duplicate = gts.execute(
                    text(
                        "SELECT id FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND flag_key = :k AND code_hash = :h"
                    ),
                    {"c": challenge_id, "k": body.flag_key, "h": code_hash},
                ).first()
                if exact_duplicate is not None:
                    return {"flag_id": str(exact_duplicate[0]), "ok": True}
                # Same flag key with a DIFFERENT code is rejected.
                duplicate_key = gts.execute(
                    text(
                        "SELECT 1 FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND flag_key = :k AND code_hash <> :h"
                    ),
                    {"c": challenge_id, "k": body.flag_key, "h": code_hash},
                ).first()
                if duplicate_key:
                    raise ApiError("VALIDATION_ERROR", details={"flag_key": "This flag key already exists."})
                flag_id = gts.execute(
                    text(
                        "INSERT INTO gt.gt_flags (id, challenge_version_id, flag_key, code_hash, points, max_awards) "
                        "VALUES (CAST(:id AS uuid), CAST(:c AS uuid), :k, :h, :pts, :ma) "
                        "ON CONFLICT DO NOTHING RETURNING id"
                    ),
                    {
                        "id": str(uuid7()),
                        "c": challenge_id,
                        "k": body.flag_key,
                        "h": code_hash,
                        "pts": body.points,
                        "ma": body.max_awards,
                    },
                ).scalar_one_or_none()
                if flag_id is None:
                    raise ApiError(
                        "VALIDATION_ERROR", details={"code": "This flag code already exists for this challenge."}
                    )
                audit_write(
                    gts,
                    actor_id=p.id,
                    actor_role=p.role,
                    action="gt.flag_added",
                    entity_type="gt_flag",
                    entity_id=str(flag_id),
                    request_id=request.state.request_id,
                    details={"flag_key": body.flag_key},
                    event_scope=f"challenge:{challenge_id}",
                )
        except IntegrityError:
            raise ApiError("VALIDATION_ERROR", details={"flag": "This flag key or code already exists."}) from None
        return {"flag_id": str(flag_id), "ok": True}


@router.patch("/admin/challenges/{challenge_id}/ground-truth/flags/{flag_id}")
def update_ground_truth_flag(
    challenge_id: str,
    flag_id: str,
    body: FlagPatchIn,
    request: Request,
    p: Principal = Depends(step_up_verified),
):
    from ..security import flag_code_hash

    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise ApiError("VALIDATION_ERROR", details={"body": "Provide at least one field to update."})
    if any(value is None for value in changes.values()):
        raise ApiError("VALIDATION_ERROR", details={"body": "Fields may be omitted, but cannot be null."})
    with _editable_challenge_lock(challenge_id, p.tenant_id):
        try:
            with gt_session() as gts:
                current = (
                    gts.execute(
                        text(
                            "SELECT id, flag_key, code_hash, points, max_awards "
                            "FROM gt.gt_flags WHERE id = CAST(:id AS uuid) "
                            "AND challenge_version_id = CAST(:c AS uuid) FOR UPDATE"
                        ),
                        {"id": flag_id, "c": challenge_id},
                    )
                    .mappings()
                    .first()
                )
                if current is None:
                    raise ApiError("NOT_FOUND")

                flag_key = changes.get("flag_key", current["flag_key"])
                code_hash = flag_code_hash(changes["code"]) if "code" in changes else current["code_hash"]
                points = changes.get("points", current["points"])
                max_awards = changes.get("max_awards", current["max_awards"])

                duplicate_key = gts.execute(
                    text(
                        "SELECT 1 FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND flag_key = :k AND id <> CAST(:id AS uuid)"
                    ),
                    {"c": challenge_id, "k": flag_key, "id": flag_id},
                ).first()
                if duplicate_key:
                    raise ApiError("VALIDATION_ERROR", details={"flag_key": "This flag key already exists."})
                duplicate_code = gts.execute(
                    text(
                        "SELECT 1 FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND code_hash = :h AND id <> CAST(:id AS uuid)"
                    ),
                    {"c": challenge_id, "h": code_hash, "id": flag_id},
                ).first()
                if duplicate_code:
                    raise ApiError("VALIDATION_ERROR", details={"code": "This flag code already exists."})

                gts.execute(
                    text(
                        "UPDATE gt.gt_flags SET flag_key = :k, code_hash = :h, points = :pts, max_awards = :ma "
                        "WHERE id = CAST(:id AS uuid) AND challenge_version_id = CAST(:c AS uuid)"
                    ),
                    {"k": flag_key, "h": code_hash, "pts": points, "ma": max_awards, "id": flag_id, "c": challenge_id},
                )
                audit_write(
                    gts,
                    actor_id=p.id,
                    actor_role=p.role,
                    action="gt.flag_updated",
                    entity_type="gt_flag",
                    entity_id=flag_id,
                    request_id=request.state.request_id,
                    event_scope=f"challenge:{challenge_id}",
                    details={"flag_key": flag_key, "code_changed": "code" in changes},
                )
        except IntegrityError:
            raise ApiError("VALIDATION_ERROR", details={"flag": "This flag key or code already exists."}) from None
        return {"ok": True, "flag_id": flag_id}


class TicketResultIn(BaseModel):
    """One ticket's functional-test outcome for an L3/L4 artifact (AUD-002).

    The tests_total upper bound mirrors the storage-scale bound upstream
    introduced with migration 0027; the endpoint still validates
    passed <= total against the stage's frozen repair-ticket plan.
    """

    ticket_id: str = Field(min_length=1, max_length=64)
    tests_passed: int = Field(ge=0)
    tests_total: int = Field(gt=0, le=10_000)


class TestResultsIn(BaseModel):
    submission_id: str
    # AUD-002: the aggregate counts stay required-by-default for the v1
    # bug-report/level-report contract; the Level 3/4 artifact contract
    # carries the per-ticket payload instead, so the aggregate fields relax
    # to optional defaults ONLY when `tickets` is provided (validated below:
    # an aggregate request without counts is still a 422).
    tests_passed: int | None = Field(default=None, ge=0)
    tests_total: int | None = Field(default=None, gt=0, le=10_000)
    # Review fix (round 3, nit 6): TicketResultIn is defined above, so this
    # resolves at class-creation time instead of relying on pydantic's
    # deferred model-rebuild (fragile under refactors that import only one
    # of the two models).
    tickets: list[TicketResultIn] | None = None


@router.post("/admin/challenges/{challenge_id}/ground-truth/test-results")
def record_test_results(
    challenge_id: str, body: TestResultsIn, request: Request, p: Principal = Depends(step_up_verified)
):
    """Organizer records offline functional-test results per submission (ADR-019):
    {submission_id, tests_passed, tests_total} -> enqueues ledger application.

    Level 3/4 artifact submissions (kind='level_artifact') take a per-ticket
    payload instead: {submission_id, tickets: [{ticket_id, tests_passed,
    tests_total}]}. One contract per request: the per-ticket payload and the
    aggregate counts cannot be combined (422), and the per-ticket shape
    applies ONLY to level_artifact submissions (a tickets payload for an
    aggregate kind is a 422; aggregate counts on an artifact request are a
    422). Every ticket is validated against the stage's frozen
    repair-ticket mapping (unknown/duplicate ticket -> 422 with the expected
    vocabulary, never a silent zero) and inserted into
    app.level_ticket_results with FIRST-OUTCOME-FINAL semantics: if a
    (stage, team, ticket, level) row already exists the request is REJECTED
    and the operator is directed to the manual ledger adjustment path for
    corrections (an upsert would re-open already-paid components; v1 keeps
    the first recorded outcome final per ticket). After the insert the
    apply_level_test_results job pays the functional_test component for
    tickets whose units were already claimed by an accepted review (to the
    claim-holder submission), so both orderings (results before or after the
    review decision) converge to the same totals.

    F-C-12: the submission reference is validated BEFORE anything is recorded
    or enqueued: submissions belonging to a different challenge or event,
    unsupported kinds (no award claims to pay) and submissions without a team
    are rejected here instead of dead-lettering in the worker.
    """
    ticket_payload = [t.model_dump() for t in (body.tickets or [])]
    if not ticket_payload:
        # v1 aggregate contract: both counts are required together
        if body.tests_passed is None or body.tests_total is None:
            raise ApiError("VALIDATION_ERROR", details={"tests": "tests_passed and tests_total are required."})
        if body.tests_passed > body.tests_total:
            raise ApiError("VALIDATION_ERROR", details={"tests": "tests_passed cannot exceed tests_total."})
    elif body.tests_passed is not None or body.tests_total is not None:
        # Review fix (wave 1, cycle 2): one contract per request. Carrying BOTH
        # the per-ticket list and aggregate counts is ambiguous - one of the
        # two would be silently ignored (aggregate counts on a level_artifact
        # request were exactly that). Reject instead; each shape is validated
        # fully on its own path below.
        raise ApiError(
            "VALIDATION_ERROR",
            details={"tests": "Send either the per-ticket payload or the aggregate counts, not both."},
        )
    if not _is_uuid(body.submission_id):
        # F-C-12: malformed ids must fail as validation, not as a DB cast error
        raise ApiError("VALIDATION_ERROR", details={"submission_id": "A valid submission id is required."})
    with app_session() as s:
        cv = require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
        # REM-001: the submission must belong to this challenge and tenant.
        sub = require_submission_in_tenant(s, body.submission_id, p.tenant_id)
        if str(sub["challenge_version_id"]) != challenge_id:
            raise ApiError(
                "VALIDATION_ERROR", details={"submission_id": "Submission does not belong to this challenge."}
            )
        # F-C-12: a hand-forged cross-event reference cannot reach the worker;
        # only kinds that carry award claims can be scored, and a submission
        # without a team has nothing to pay.
        if str(cv["event_id"]) != str(sub["event_id"]):
            raise ApiError(
                "VALIDATION_ERROR", details={"submission_id": "Submission does not belong to this challenge."}
            )
        stage_event = s.execute(
            text("SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid)"), {"s": str(sub["stage_id"])}
        ).scalar_one()
        if str(stage_event) != str(sub["event_id"]):
            raise ApiError(
                "VALIDATION_ERROR", details={"submission_id": "Submission stage does not belong to this event."}
            )
        if sub["team_id"] is not None:
            team_event = s.execute(
                text("SELECT event_id FROM app.teams WHERE id = CAST(:t AS uuid)"), {"t": str(sub["team_id"])}
            ).scalar_one()
            if str(team_event) != str(sub["event_id"]):
                raise ApiError(
                    "VALIDATION_ERROR", details={"submission_id": "Submission team does not belong to this event."}
                )
        if sub["kind"] == "level_artifact":
            return _record_level_ticket_results(s, sub, ticket_payload, request, p)
        if ticket_payload:
            # Review fix (wave 1, cycle 1): the per-ticket contract applies
            # ONLY to level_artifact submissions. A tickets payload for an
            # aggregate-kind submission must fail closed here; falling through
            # to the aggregate enqueue would record a bogus 0/1 aggregate
            # (tests_passed/tests_total are None in that shape) while the
            # operator believes their per-ticket data was stored.
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "tickets": (
                        "Per-ticket functional-test results apply only to level_artifact "
                        "submissions; send tests_passed/tests_total for this submission kind."
                    )
                },
            )
        if sub["kind"] not in ("bug_report", "level_report"):
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "submission_id": (
                        f"Test results apply to bug_report, level_report or level_artifact submissions, not {sub['kind']}"
                    )
                },
            )
        if sub["team_id"] is None:
            raise ApiError("VALIDATION_ERROR", details={"submission_id": "Submission has no team to score."})

        stage_state = (
            s.execute(
                text(
                    "SELECT status, results_published_at, config FROM app.stages WHERE id = CAST(:s AS uuid) FOR UPDATE"
                ),
                {"s": str(sub["stage_id"])},
            )
            .mappings()
            .first()
        )
        if stage_state is None:
            raise ApiError("NOT_FOUND")
        # Publication marker gate: an unpublished legacy released stage can
        # still receive test results so its release blockers can clear.
        if stage_state["results_published_at"] is not None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"tests": "Functional-test results cannot be added after publication."},
            )
        if stage_state["status"] not in ("active", "paused", "ended", "evaluating", "released", "final"):
            raise ApiError(
                "VALIDATION_ERROR",
                details={"tests": "Functional-test results can be recorded only during or after an active stage."},
            )
        if body.tests_passed is None or body.tests_total is None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"tests": "tests_passed and tests_total are required for this submission kind."},
            )
        if body.tests_passed > body.tests_total:
            raise ApiError("VALIDATION_ERROR", details={"tests": "tests_passed cannot exceed tests_total."})
        job_payload = {
            "submission_id": body.submission_id,
            # the aggregate contract requires both counts; per-ticket requests
            # for aggregate kinds were rejected above, and level_artifact
            # submissions were dispatched to _record_level_ticket_results
            "tests_passed": int(body.tests_passed),
            "tests_total": int(body.tests_total),
            "actor_id": p.id,
        }
        audit_details = {"passed": body.tests_passed, "total": body.tests_total}

        enqueue(s, "apply_test_results", job_payload)
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="scoring.test_results_recorded",
            entity_type="submission",
            entity_id=body.submission_id,
            request_id=request.state.request_id,
            details=audit_details,
            event_scope=f"event:{cv['event_id']}",
        )
    return {"ok": True}


def _record_level_ticket_results(s, sub, ticket_payload: list[dict], request: Request, p: Principal) -> dict:
    """Per-ticket L3/L4 branch of record_test_results (AUD-002).

    Validates every ticket id against the stage's frozen repair set, applies
    first-outcome-final upserts into app.level_ticket_results and enqueues
    the convergence job. The publication gate and the lock order match the
    aggregate branch (stage row FOR UPDATE inside this same transaction).
    """
    from ..award_units import resolve_stage_tickets, validate_ticket_ids

    if not ticket_payload:
        raise ApiError(
            "VALIDATION_ERROR",
            details={
                "tickets": (
                    "Level artifact submissions require a per-ticket payload: "
                    "tickets: [{ticket_id, tests_passed, tests_total}]."
                )
            },
        )
    for t in ticket_payload:
        if t["tests_passed"] > t["tests_total"]:
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "tickets": {"ticket_id": t["ticket_id"], "message": "tests_passed cannot exceed tests_total."}
                },
            )
    if sub["team_id"] is None:
        raise ApiError("VALIDATION_ERROR", details={"submission_id": "Submission has no team to score."})

    stage_state = (
        s.execute(
            text(
                "SELECT status, results_published_at, kind, ordinal FROM app.stages WHERE id = CAST(:s AS uuid) FOR UPDATE"
            ),
            {"s": str(sub["stage_id"])},
        )
        .mappings()
        .first()
    )
    if stage_state is None:
        raise ApiError("NOT_FOUND")
    if stage_state["results_published_at"] is not None:
        raise ApiError(
            "VALIDATION_ERROR",
            details={"tests": "Functional-test results cannot be added after publication."},
        )
    if stage_state["status"] not in ("active", "paused", "ended", "evaluating", "released", "final"):
        raise ApiError(
            "VALIDATION_ERROR",
            details={"tests": "Functional-test results can be recorded only during or after an active stage."},
        )

    # Fail closed on unknown/duplicate tickets BEFORE any row is written
    # (spec 6.4.2); the resolver also rejects non-L3/L4 stages.
    units = resolve_stage_tickets(s, str(sub["stage_id"]))
    validate_ticket_ids(units, [t["ticket_id"] for t in ticket_payload])
    level_no = int(stage_state["ordinal"])

    # First-outcome-final: an existing (stage, team, ticket, level) row is a
    # recorded outcome, not a draft; corrections must go through the audited
    # manual adjustment path so paid components never silently change.
    existing = {
        row[0]
        for row in s.execute(
            text(
                "SELECT ticket_id FROM app.level_ticket_results "
                "WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid) AND level_no = :lvl "
                "AND ticket_id = ANY(:tix)",
            ),
            {
                "s": str(sub["stage_id"]),
                "t": str(sub["team_id"]),
                "lvl": level_no,
                "tix": [t["ticket_id"] for t in ticket_payload],
            },
        ).all()
    }
    if existing:
        raise ApiError(
            "VALIDATION_ERROR",
            details={
                "tickets": {
                    "already_recorded": sorted(existing),
                    "message": (
                        "Per-ticket outcomes are first-record-final. Use the manual ledger "
                        "adjustment path (POST /v1/admin/adjustments) for corrections."
                    ),
                }
            },
        )

    # Belt and braces (MAJ-2 audit): the pre-check above already 422s on
    # existing rows AFTER the stage row is locked FOR UPDATE, so concurrent
    # duplicate requests serialize and the ON CONFLICT branch is unreachable
    # in practice (pinned by the barrier test in test_admin_event_operations).
    # Compare the RETURNING ids to the payload anyway: if a row ever fails to
    # insert (out-of-band writer, legacy queue delivery), fail with the SAME
    # already_recorded 422 instead of a success response that wrote zero rows.
    inserted_ids: set[str] = set()
    for t in ticket_payload:
        inserted = s.execute(
            text(
                "INSERT INTO app.level_ticket_results "
                "(id, tenant_id, event_id, stage_id, team_id, submission_id, level_no, ticket_id, "
                "tests_passed, tests_total, recorded_by) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:team AS uuid), CAST(:sub AS uuid), :lvl, :ticket, :passed, :total, CAST(:actor AS uuid)) "
                "ON CONFLICT (stage_id, team_id, ticket_id, level_no) DO NOTHING RETURNING ticket_id"
            ),
            {
                "id": str(uuid7()),
                "tenant": str(sub["tenant_id"]),
                "event": str(sub["event_id"]),
                "stage": str(sub["stage_id"]),
                "team": str(sub["team_id"]),
                "sub": str(sub["id"]),
                "lvl": level_no,
                "ticket": t["ticket_id"],
                "passed": t["tests_passed"],
                "total": t["tests_total"],
                "actor": p.id,
            },
        ).first()
        if inserted is not None:
            inserted_ids.add(str(inserted[0]))
    not_inserted = sorted({t["ticket_id"] for t in ticket_payload} - inserted_ids)
    if not_inserted:
        # The transaction rolls back with this raise, so no partial row set.
        raise ApiError(
            "VALIDATION_ERROR",
            details={
                "tickets": {
                    "already_recorded": not_inserted,
                    "message": (
                        "Per-ticket outcomes are first-record-final. Use the manual ledger "
                        "adjustment path (POST /v1/admin/adjustments) for corrections."
                    ),
                }
            },
        )
    enqueue(
        s,
        "apply_level_test_results",
        {"submission_id": str(sub["id"]), "actor_id": p.id},
    )
    audit_write(
        s,
        actor_id=p.id,
        actor_role=p.role,
        action="scoring.level_ticket_results_recorded",
        entity_type="submission",
        entity_id=str(sub["id"]),
        request_id=request.state.request_id,
        details={
            "level_no": level_no,
            "tickets": {
                t["ticket_id"]: {"passed": t["tests_passed"], "total": t["tests_total"]} for t in ticket_payload
            },
        },
        event_scope=f"event:{sub['event_id']}",
    )
    return {"ok": True, "level_no": level_no, "tickets_recorded": len(ticket_payload)}


# Submissions that are past the live evaluation pipeline and may be re-run by
# an admin rescore operation (REM-007). Anything still pending review or in a
# non-terminal auto state must be finished first.
SUBMISSION_TERMINAL_STATES = frozenset(
    {"matched_auto", "duplicate", "rejected_auto", "decided", "ledgered", "disputed"}
)


class RescoreIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


# ANSWER-PACK (REM-007): a full immutable answer-pack data model
# (gt.answer_packs / gt.answer_pack_entries / one-active-pack index /
# two-approver activation / correction_id rescore job) is deferred. The rescore
# path below re-runs the existing evaluator against the current gt_revisions of
# the challenge, which is the deterministic replay the answer-pack pipeline
# would invoke; the per-pack versioning/audit surface is the remaining gap.
@router.post("/admin/submissions/{submission_id}/rescore", status_code=202)
def rescore_submission(submission_id: str, body: RescoreIn, request: Request, p: Principal = Depends(step_up_verified)):
    """Re-run evaluation for a terminal submission and record an audit entry (REM-007).

    The submission must be in a terminal state (matched_auto / duplicate /
    rejected_auto / decided / ledgered / disputed). Non-terminal submissions
    are still being processed by the live pipeline and are rejected with
    ``RESCORE_NOT_AVAILABLE`` so an admin cannot race the evaluator. Only
    ``bug_report`` submissions on an unpublished stage qualify: the V1
    evaluator re-runs classic bug reports only (level kinds go through
    ``evaluate_level_submission``), and it refuses to touch a stage whose
    results are already published, so resetting such a submission would
    strand it in ``received`` with its verdict wiped.
    """
    reason = _require_reason(body.reason)
    with app_session() as s:
        sub = require_submission_in_tenant(s, submission_id, p.tenant_id)  # REM-001 tenant scope
        if sub["status"] not in SUBMISSION_TERMINAL_STATES:
            raise ApiError(
                "RESCORE_NOT_AVAILABLE",
                details={"status": sub["status"]},
            )
        if sub["kind"] != "bug_report":
            raise ApiError(
                "RESCORE_NOT_AVAILABLE",
                details={
                    "kind": sub["kind"],
                    "reason": "Only bug_report submissions can be re-run by the V1 evaluator.",
                },
            )
        if sub["results_published_at"] is not None:
            raise ApiError(
                "RESCORE_NOT_AVAILABLE",
                details={
                    "published": True,
                    "reason": "Stage results are already published; use a reversal entry instead.",
                },
            )
        # Reset the submission to a re-evaluatable state and re-enqueue the
        # deterministic evaluator. The evaluator is idempotent for already-awarded
        # units (claim_award_unit deduplicates on award_unit_id), so a re-run is
        # safe; ledger history stays append-only.
        s.execute(
            text("UPDATE app.submissions SET status='received', matched_bug_code=NULL WHERE id = CAST(:s AS uuid)"),
            {"s": submission_id},
        )
        enqueue(s, "evaluate_submission", {"submission_id": submission_id})
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="scoring.rescore_requested",
            entity_type="submission",
            entity_id=submission_id,
            request_id=request.state.request_id,
            event_scope=f"event:{sub['event_id']}",
            details={"reason": reason, "prior_status": sub["status"]},
        )
    return {"ok": True, "submission_id": submission_id}


# --- live ops -------------------------------------------------------------------


class AnnouncementIn(BaseModel):
    severity: str = Field(default="info", pattern="^(info|warning|critical)$")
    # AUD-008: the vocabulary must match the read-side SQL filter in
    # routers/announcements.py exactly ('all' | 'participants' | 'staff');
    # the app.announcements.audience column (migrations/0001_init.sql) is
    # NOT NULL DEFAULT 'all', so callers that omit the field keep today's
    # visible-to-every-role behavior. An unknown value fails FastAPI
    # validation as 422 VALIDATION_ERROR before any row is written.
    audience: Literal["all", "participants", "staff"] = "all"
    body: str = Field(min_length=3, max_length=1000)


@router.post("/admin/events/{event_id}/announcements", status_code=201)
def create_announcement(
    event_id: str, body: AnnouncementIn, request: Request, p: Principal = Depends(require_organizer)
):
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        s.execute(
            text(
                "INSERT INTO app.announcements (id, event_id, severity, audience, body, created_by) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :sev, :aud, :b, CAST(:u AS uuid))"
            ),
            {
                "id": str(uuid7()),
                "e": event_id,
                "sev": body.severity,
                "aud": body.audience,
                "b": body.body,
                "u": p.id,
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="announcement.created",
            entity_type="event",
            entity_id=event_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"severity": body.severity, "audience": body.audience},
        )
    return {"ok": True}


class TimeAdjustmentIn(BaseModel):
    stage_id: str
    delta_seconds: int
    reason_code: str = Field(default="OTHER", pattern="^(ACCOMMODATION|OUTAGE|DEVICE_FAILURE|OTHER)$")
    reason: str = Field(min_length=3, max_length=500)
    user_id: str | None = None


@router.post("/admin/events/{event_id}/time-adjustment")
def time_adjustment(
    event_id: str,
    body: TimeAdjustmentIn,
    request: Request,
    p: Principal = Depends(step_up_verified),
):
    # TWO-PERSON (REM-005): a second approver for large time extensions is
    # deferred to v1; step-up + a mandatory audited reason is enforced here.
    reason = _require_reason(body.reason)
    # F-C-18: reject NaN/infinity, non-integral and absurd deltas BEFORE any
    # row is written. The ceiling reuses the documented stage-control extend
    # cap so a single request cannot shift a deadline by hours.
    delta = _validated_delta_seconds(body.delta_seconds)
    if delta == 0:
        raise ApiError("VALIDATION_ERROR", details={"adjustment": "nonzero delta_seconds required."})
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        stage = require_stage_in_tenant(s, body.stage_id, p.tenant_id)  # REM-001 tenant scope
        if str(stage["event_id"]) != event_id:
            # Non-enumerating 404 for a stage that exists but belongs to a
            # different event (same tenant): matches the tenant-scoped lookups.
            raise ApiError("NOT_FOUND")
        if body.user_id:
            member = s.execute(
                text(
                    "SELECT 1 FROM app.team_members tm "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.users u ON u.id = tm.user_id "
                    "WHERE tm.user_id = CAST(:u AS uuid) AND t.event_id = CAST(:e AS uuid) "
                    "AND u.role = 'participant'"
                ),
                {"u": body.user_id, "e": event_id},
            ).first()
            if member is None:
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={"user_id": "Participant must have an active team membership in the selected event."},
                )
        s.execute(
            text(
                "INSERT INTO app.time_adjustments (id, stage_id, user_id, delta_seconds, reason_code, created_by) VALUES (CAST(:id AS uuid), CAST(:s AS uuid), CAST(:u AS uuid), :d, :r, CAST(:by AS uuid))"
            ),
            {
                "id": str(uuid7()),
                "s": body.stage_id,
                "u": body.user_id,
                "d": body.delta_seconds,
                "r": body.reason_code,
                "by": p.id,
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="stage.time_adjustment",
            entity_type="stage",
            entity_id=body.stage_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={
                "delta_seconds": body.delta_seconds,
                "reason_code": body.reason_code,
                "reason": reason,
                "user_id": body.user_id,
            },
        )
    return {"ok": True}


@router.get("/admin/events/{event_id}/live")
def live_ops(event_id: str, p: Principal = Depends(require_organizer)):
    """Control-room view with REAL state (ADM-LV-01); no fabricated indicators."""
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        counts = s.execute(
            text("SELECT status, count(*) FROM app.submissions WHERE event_id = CAST(:e AS uuid) GROUP BY status"),
            {"e": event_id},
        ).all()
        teams = s.execute(
            text("SELECT count(*) FROM app.teams WHERE event_id = CAST(:e AS uuid)"), {"e": event_id}
        ).scalar_one()
        participants = s.execute(
            text(
                "SELECT count(DISTINCT tm.user_id) FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id WHERE t.event_id = CAST(:e AS uuid)"
            ),
            {"e": event_id},
        ).scalar_one()
        queue_age = s.execute(
            text(
                "SELECT COALESCE(MIN(EXTRACT(epoch FROM (now() - created_at))), 0) FROM app.jobs WHERE status='queued'"
            ),
        ).scalar_one()
        dead = s.execute(text("SELECT count(*) FROM app.jobs WHERE status='dead'")).scalar_one()
        dead_jobs = (
            s.execute(
                text(
                    "SELECT id, kind, last_error, updated_at FROM app.jobs WHERE status='dead' "
                    "ORDER BY updated_at DESC LIMIT 10"
                )
            )
            .mappings()
            .all()
        )
        stages = (
            s.execute(
                text(
                    "SELECT id, name, kind, ordinal, status, starts_at, ends_at, config, results_published_at "
                    "FROM app.stages WHERE event_id = CAST(:e AS uuid) "
                    "ORDER BY (kind = 'level') ASC, ordinal ASC"
                ),
                {"e": event_id},
            )
            .mappings()
            .all()
        )
        rev_backlog = s.execute(text("SELECT count(*) FROM app.review_items WHERE status='open'")).scalar_one()
        probes = health_probe()
    return {
        "teams": int(teams),
        "participants_online_estimate": int(
            participants
        ),  # participants with accounts; live presence needs polling stats
        "submission_counts": {r[0]: int(r[1]) for r in counts},
        "job_queue": {
            "oldest_queued_age_s": int(queue_age),
            "dead_letters": int(dead),
            # The requeue endpoint needs a job id; surface the most recent
            # dead jobs so an operator never needs a DB shell during an event.
            "dead_letter_jobs": [dict(r) for r in dead_jobs],
        },
        "review_backlog": int(rev_backlog),
        "stages": [dict(r) for r in stages],
        "health": probes,
        "kill_switches": {
            "runner_enabled": settings.runner_enabled,
            "ai_assessment_enabled": settings.ai_assessment_enabled,
            "telemetry_enabled": settings.telemetry_enabled,
        },
    }


# --- readiness, audit, exports -------------------------------------------------


@router.get("/admin/events/{event_id}/readiness")
def readiness(event_id: str, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        rows = (
            s.execute(
                text(
                    "SELECT key, label, state, owner, checked_at FROM app.readiness_items WHERE event_id = CAST(:e AS uuid) ORDER BY key"
                ),
                {"e": event_id},
            )
            .mappings()
            .all()
        )
    return {"items": [dict(r) for r in rows]}


class ReadinessIn(BaseModel):
    state: str = Field(default="checked", pattern="^(checked|unchecked|na)$")
    reason: str = Field(min_length=3, max_length=500)


@router.post("/admin/events/{event_id}/readiness/{key}")
def set_readiness(
    event_id: str, key: str, body: ReadinessIn, request: Request, p: Principal = Depends(step_up_verified)
):
    # REM-005 residue (audit finding): readiness toggles are privileged setup
    # mutations, so they take the same step-up + mandatory audited reason as
    # the other lifecycle transitions.
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        # F-C-16: an UPDATE that matched zero rows used to still return ok;
        # the caller must learn the readiness item does not exist.
        result = s.execute(
            text(
                "UPDATE app.readiness_items SET state=CAST(:st AS varchar), checked_at=CASE WHEN CAST(:st AS varchar)='checked' THEN now() ELSE NULL END WHERE event_id = CAST(:e AS uuid) AND key = :k"
            ),
            {"st": body.state, "e": event_id, "k": key},
        )
        if result.rowcount == 0:
            raise ApiError("NOT_FOUND", details={"key": "No such readiness item for this event."})
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="readiness.updated",
            entity_type="event",
            entity_id=event_id,
            request_id=request.state.request_id,
            details={"key": key, "state": body.state, "reason": body.reason},
            event_scope=f"event:{event_id}",
        )
    return {"ok": True}


@router.get("/admin/audit/verify")
def audit_chain_verify(p: Principal = Depends(require_organizer)):
    # REM-017: audit_verify now walks ALL scopes by default (the audit.py core
    # is fixed); the admin endpoint just surfaces the combined result.
    with app_session() as s:
        result = audit_verify(s)
    return result


# F-C-23 pattern: listings document their page bound as a named constant.
# The admin audit viewer pages in +100 steps up to 500 (Dashboard.tsx
# "Load more"); 1..500 keeps the API and the UI clamp aligned (review
# round 3, M2 - the previous le=200 made the second Load-more click 422).
MAX_AUDIT_PAGE_SIZE = 500


@router.get("/admin/audit")
def audit_log(
    p: Principal = Depends(require_organizer),
    limit: int = Query(default=100, ge=1, le=MAX_AUDIT_PAGE_SIZE),
    cursor: str | None = None,
    action: str | None = None,
    action_prefix: str | None = Query(default=None, max_length=60),
    actor_id: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
):
    """Cursor-paginated audit log (REM-028) with filters (REM-028).

    The audit chain is global; the LISTING is tenant-scoped like every other
    admin read (REM-001 residual fix from the merge review): an entry is
    visible when its actor belongs to the caller's tenant or it was written
    for one of the caller's tenant's event scopes.

    ``action`` matches exactly; ``action_prefix`` matches the leading segment
    ("incident." picks up every incident admin action). The compare is an
    escaped ``LIKE :ap ESCAPE '\'`` on a bound parameter: the prefix's LIKE
    metacharacters ("%", "_", backslash) are escaped in Python, so a prefix
    still matches literally, and the pattern can use the text_pattern_ops
    index on audit.entries.action (migration 0028) -- the earlier
    ``left(action, char_length(:ap)) = :ap`` form could not use any index on a
    table that grows by one telemetry receipt per accepted POST. This keeps
    high-frequency receipts ("malpractice.event_received") out of a console
    feed that asks for "incident." without the client downloading them.
    """
    clauses: list[str] = []
    binds: dict = {"n": limit}
    total_clauses: list[str] = []
    total_binds: dict = {}
    tenant_clause = (
        "(actor_id IN (SELECT id FROM app.users WHERE tenant_id = CAST(:_tid AS uuid)) "
        "OR event_scope IN (SELECT 'event:' || id::text FROM app.events WHERE tenant_id = CAST(:_tid AS uuid)))"
    )
    clauses.append(tenant_clause)
    binds["_tid"] = p.tenant_id
    total_clauses.append(tenant_clause)
    total_binds["_tid"] = p.tenant_id
    if action:
        clauses.append("action = :action")
        binds["action"] = action
        total_clauses.append("action = :action")
        total_binds["action"] = action
    if action_prefix is not None and not action_prefix.strip():
        raise ApiError("VALIDATION_ERROR", details={"action_prefix": "Must not be blank."})
    if action_prefix:
        escaped_prefix = action_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        prefix_clause = "action LIKE :ap ESCAPE '\\'"
        clauses.append(prefix_clause)
        binds["ap"] = escaped_prefix + "%"
        total_clauses.append(prefix_clause)
        total_binds["ap"] = escaped_prefix + "%"
    if actor_id:
        # a tampered non-UUID filter must fail as 422, not a 500 from the DB cast
        if not _is_uuid(actor_id):
            raise ApiError("VALIDATION_ERROR", details={"actor_id": "Must be a valid UUID."})
        clauses.append("actor_id = CAST(:actor_id AS uuid)")
        binds["actor_id"] = actor_id
        total_clauses.append("actor_id = CAST(:actor_id AS uuid)")
        total_binds["actor_id"] = actor_id
    if entity_type:
        clauses.append("entity_type = :entity_type")
        binds["entity_type"] = entity_type
        total_clauses.append("entity_type = :entity_type")
        total_binds["entity_type"] = entity_type
    if entity_id:
        # a tampered non-UUID filter must fail as 422, not a 500 from the DB cast
        if not _is_uuid(entity_id):
            raise ApiError("VALIDATION_ERROR", details={"entity_id": "Must be a valid UUID."})
        clauses.append("entity_id = CAST(:entity_id AS uuid)")
        binds["entity_id"] = entity_id
        total_clauses.append("entity_id = CAST(:entity_id AS uuid)")
        total_binds["entity_id"] = entity_id
    if cursor:
        try:
            cur_seq = int(cursor)
        except ValueError as err:
            raise ApiError("VALIDATION_ERROR", details={"cursor": "Invalid cursor."}) from err
        clauses.append("seq < :cur_seq")
        binds["cur_seq"] = cur_seq
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    total_where_sql = ("WHERE " + " AND ".join(total_clauses)) if total_clauses else ""
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT seq, ts, actor_role, action, entity_type, entity_id, request_id, details "  # nosec B608  # where_sql is "WHERE " + AND-join of static column predicates; user values bound via binds dict
                    f"FROM audit.entries {where_sql} ORDER BY seq DESC LIMIT :n"
                ),
                binds,
            )
            .mappings()
            .all()
        )
        total = s.execute(text(f"SELECT count(*) FROM audit.entries {total_where_sql}"), total_binds).scalar_one()  # nosec B608  # total_where_sql is "WHERE " + AND-join of static column predicates; user values bound via total_binds
    items = [dict(r) for r in rows]
    next_cursor = str(items[-1]["seq"]) if items and len(items) >= limit else None
    return {"entries": items, "next_cursor": next_cursor, "total": int(total)}


@router.get("/admin/events/{event_id}/export/{kind}")
def export_csv(event_id: str, kind: str, request: Request, p: Principal = Depends(require_organizer)):
    if kind not in ("results", "submissions", "ledger"):
        raise ApiError("VALIDATION_ERROR", details={"kind": "results|submissions|ledger"})
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf)
    created_by = p.id
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        if kind == "results":
            writer.writerow(["team_id", "team_name", "score"])
            rows = s.execute(
                text(
                    "SELECT t.id, t.name, COALESCE(SUM(l.points), 0) AS total FROM app.teams t "
                    "LEFT JOIN app.score_ledger_entries l ON l.team_id = t.id "
                    "WHERE t.event_id = CAST(:e AS uuid) GROUP BY t.id, t.name ORDER BY total DESC"
                ),
                {"e": event_id},
            ).all()
            for r in rows:
                writer.writerow([str(r[0]), r[1], float(r[2] or 0)])
        elif kind == "submissions":
            writer.writerow(
                [
                    "submission_id",
                    "kind",
                    "title",
                    "status",
                    "receipt_code",
                    "received_at",
                    "file_path",
                    "line_start",
                    "line_end",
                ]
            )
            rows = s.execute(
                text(
                    "SELECT id, kind, title, status, receipt_code, received_at, file_path, line_start, line_end FROM app.submissions WHERE event_id = CAST(:e AS uuid) ORDER BY received_at"
                ),
                {"e": event_id},
            ).all()
            for r in rows:
                writer.writerow([str(r[0]), r[1], r[2], r[3], r[4], r[5].isoformat(), r[6], r[7], r[8]])
        else:  # ledger
            writer.writerow(
                [
                    "entry_id",
                    "stage_id",
                    "team_id",
                    "component",
                    "kind",
                    "points",
                    "reason_code",
                    "submission_id",
                    "created_at",
                ]
            )
            rows = s.execute(
                text(
                    "SELECT id, stage_id, team_id, component, kind, points, reason_code, submission_id, created_at FROM app.score_ledger_entries WHERE event_id = CAST(:e AS uuid) ORDER BY created_at"
                ),
                {"e": event_id},
            ).all()
            for r in rows:
                writer.writerow(
                    [
                        str(r[0]),
                        str(r[1]),
                        str(r[2]),
                        r[3],
                        r[4],
                        float(r[5]),
                        r[6],
                        str(r[7]) if r[7] else "",
                        r[8].isoformat(),
                    ]
                )
    content = buf.getvalue()
    content_hash = hashlib.sha256(content.encode()).hexdigest()
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.exports (id, event_id, kind, content, content_hash, created_by) VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :k, :c, :h, CAST(:u AS uuid))"
            ),
            {
                "id": str(uuid7()),
                "e": event_id,
                "k": f"{kind}_csv",
                "c": content,
                "h": content_hash,
                "u": created_by,
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="event.exported",
            entity_type="event",
            entity_id=event_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"kind": kind, "content_hash": content_hash},
        )
    return {"filename": f"{kind}_{event_id[:8]}.csv", "content": content}


# --- disputes -------------------------------------------------------------------


# F-C-23: the organizer disputes list is bounded like every other listing
# (announcements use 1..100; the audit viewer 1..MAX_AUDIT_PAGE_SIZE).
MAX_DISPUTES_PAGE_SIZE = 100


@router.get("/admin/disputes")
def list_disputes(
    p: Principal = Depends(require_organizer),
    limit: int = Query(default=50, ge=1, le=MAX_DISPUTES_PAGE_SIZE),
    cursor: str | None = None,
    offset: int = Query(default=0, ge=0),
    status: str | None = None,
    event_id: str | None = None,
    team_id: str | None = None,
):
    """Tenant-scoped dispute list (REM-001) with cursor pagination (REM-028).

    Offset paging stays available for the admin dashboard (F-C-23): when a
    cursor is supplied it takes precedence, otherwise the page is computed
    from ``offset``. The response carries both shapes' metadata.
    """
    if event_id is not None and not _is_uuid(event_id):
        raise ApiError("VALIDATION_ERROR", details={"event_id": "Must be a valid event id."})
    if team_id is not None and not _is_uuid(team_id):
        raise ApiError("VALIDATION_ERROR", details={"team_id": "Must be a valid team id."})
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        clauses = ["s.tenant_id = CAST(:tid AS uuid)"]
        binds: dict = {"tid": tid, "n": limit}
        if status:
            clauses.append("d.status = :status")
            binds["status"] = status
        if event_id:
            clauses.append("s.event_id = CAST(:event_id AS uuid)")
            binds["event_id"] = event_id
        if team_id:
            clauses.append("d.team_id = CAST(:team_id AS uuid)")
            binds["team_id"] = team_id
        use_cursor = bool(cursor)
        if cursor:
            try:
                cur_ts, cur_id = cursor.split(" ", 1)
                # a tampered cursor must fail as validation, not as a DB cast error
                uuid.UUID(cur_id)
                datetime.fromisoformat(cur_ts)
            except ValueError as err:
                raise ApiError("VALIDATION_ERROR", details={"cursor": "Invalid cursor."}) from err
            clauses.append("(d.created_at, d.id) < (CAST(:cts AS timestamptz), CAST(:cid AS uuid))")
            binds["cts"] = cur_ts
            binds["cid"] = cur_id
        else:
            binds["o"] = offset
        rows = (
            s.execute(
                text(
                    "SELECT d.id, d.status, d.statement, d.created_at, s.title, s.receipt_code, d.submission_id "  # nosec B608  # clauses are static column predicates; OFFSET clause is a fixed literal; user values bound via binds
                    "FROM app.disputes d JOIN app.submissions s ON s.id = d.submission_id "
                    "WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY d.created_at DESC, d.id DESC LIMIT :n"
                    + ("" if use_cursor else " OFFSET :o")
                ),
                binds,
            )
            .mappings()
            .all()
        )
        total_clauses = [c for c in clauses if not c.startswith("(d.created_at, d.id)")]
        total_binds = {k: v for k, v in binds.items() if k in {"tid", "status", "event_id", "team_id"}}
        total = s.execute(
            text(
                "SELECT count(*) FROM app.disputes d JOIN app.submissions s ON s.id = d.submission_id WHERE "  # nosec B608  # total_clauses are the same static column predicates minus the cursor clause; user values bound via total_binds
                + " AND ".join(total_clauses)
            ),
            total_binds,
        ).scalar_one()
    items = [dict(r) for r in rows]
    next_cursor = None
    # Same page-1 rule as the roster: a full page must always advertise its
    # next cursor, including the first (cursor-less) page.
    if len(items) >= limit:
        last = items[-1]
        next_cursor = f"{last['created_at'].isoformat()} {last['id']}"
    return {
        "disputes": items,
        "next_cursor": next_cursor,
        "total": int(total),
        "limit": limit,
        "offset": offset,
    }


class DisputeResolveIn(BaseModel):
    outcome: str = Field(pattern="^(upheld|rejected)$")
    resolution: str = Field(min_length=3, max_length=2000)
    adjust_points: float | None = None

    @field_validator("adjust_points", mode="before")
    @classmethod
    def _adjust_points_not_bool(cls, value: object) -> object:
        # F-C-06: JSON true/false would coerce to 1.0/0.0; reject the boolean
        # before Pydantic turns it into a valid-looking number.
        if isinstance(value, bool):
            raise ValueError("adjust_points must be a finite number, not a boolean")
        return value


@router.post("/admin/disputes/{dispute_id}/resolve")
def resolve_dispute(
    dispute_id: str,
    body: DisputeResolveIn,
    request: Request,
    p: Principal = Depends(step_up_verified),
):
    # TWO-PERSON (REM-048): a second independent approver for material point
    # changes is deferred to v1; step-up + a mandatory audited reason is
    # enforced here. Re-resolution is rejected as idempotent.
    with app_session() as s:
        d = require_dispute_in_tenant(s, dispute_id, p.tenant_id)  # REM-001 tenant scope
        # Re-lock the dispute row inside this transaction.
        d_locked = (
            s.execute(
                text(
                    "SELECT di.id, di.submission_id, di.team_id, di.status, di.resolved_by, di.resolved_at, "
                    "s.stage_id, s.event_id "
                    "FROM app.disputes di JOIN app.submissions s ON s.id = di.submission_id "
                    "WHERE di.id = CAST(:id AS uuid) FOR UPDATE"
                ),
                {"id": dispute_id},
            )
            .mappings()
            .first()
        )
        if d_locked is None:
            raise ApiError("NOT_FOUND")
        if d_locked["status"] in ("upheld", "rejected"):
            # REM-048 idempotency: a second resolve on the same dispute is a
            # conflict, not a silent no-op, so the operator sees the prior
            # resolution instead of believing a new one was applied.
            raise ApiError(
                "IDEMPOTENCY_CONFLICT",
                details={
                    "dispute_id": dispute_id,
                    "status": d_locked["status"],
                    "resolved_by": str(d_locked["resolved_by"]) if d_locked["resolved_by"] else None,
                    "resolved_at": d_locked["resolved_at"].isoformat() if d_locked["resolved_at"] else None,
                },
            )
        s.execute(
            text(
                "UPDATE app.disputes SET status=:o, resolution=:r, resolved_by=CAST(:u AS uuid), resolved_at=now() "
                "WHERE id = CAST(:id AS uuid)"
            ),
            {"o": body.outcome, "r": body.resolution, "u": p.id, "id": dispute_id},
        )
        refresh_queued = False
        if body.outcome == "upheld" and body.adjust_points:
            # rescoring via ledger adjustment (DAT-05): reversal + new entry.
            # F-C-06: same finite-number guard as manual_adjustment; JSON NaN
            # would poison the append-only ledger total.
            adjust_points = float(_validated_points(body.adjust_points, field="adjust_points"))
            stage_id = str(d_locked["stage_id"])
            team_id = str(d_locked["team_id"])
            event_id = str(d_locked["event_id"])
            tenant_id = d["tenant_id"]
            add_ledger_entry(
                s,
                tenant_id=str(tenant_id),
                event_id=event_id,
                stage_id=stage_id,
                team_id=team_id,
                component="adjustment",
                kind="adjustment",
                points=float(adjust_points),
                reason_code="DISPUTE_UPHELD",
                submission_id=str(d_locked["submission_id"]),
                actor_id=p.id,
                note=f"Dispute {dispute_id[:8]} upheld: {body.resolution[:200]}",
            )
            refresh_queued = refresh_public_snapshot_if_published(s, stage_id)
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="dispute.resolved",
            entity_type="dispute",
            entity_id=dispute_id,
            request_id=request.state.request_id,
            event_scope=f"event:{d_locked['event_id']}",
            details={
                "outcome": body.outcome,
                "resolution": body.resolution,
                "adjust_points": body.adjust_points,
                **({"snapshot_refresh_queued": True} if refresh_queued else {}),
            },
        )
    return {"ok": True, **({"snapshot_refresh_queued": True} if refresh_queued else {})}


class ManualAdjustmentIn(BaseModel):
    stage_id: str
    team_id: str
    # F-C-06: validated as Decimal through _validated_points in the handler;
    # a float-typed field would coerce JSON true/1 to 1.0 before the boolean
    # rejection could fire, so the value passes through untyped here.
    points: object
    reason: str = Field(min_length=3, max_length=1000)


@router.post("/admin/adjustments")
def manual_adjustment(body: ManualAdjustmentIn, request: Request, p: Principal = Depends(admin_step_up_verified)):
    """Admin-only manual score adjustment; requires recent password step-up."""
    # JSON literal NaN/Infinity passes both the ==0 and the magnitude bound and
    # would poison the append-only ledger total (Postgres SUM propagates NaN).
    # F-C-06: validate as a finite Decimal BEFORE any ledger or audit row is
    # written; oversized values overflow the ledger's NUMERIC(10,2).
    points = _validated_points(body.points, field="points")
    if points == 0:
        raise ApiError(
            "VALIDATION_ERROR", details={"adjustment": "stage_id, team_id, nonzero points, reason required."}
        )
    if abs(points) > 10000:
        raise ApiError("VALIDATION_ERROR", details={"adjustment": "Points must be within +/-10000."})
    with app_session() as s:
        stage = require_stage_in_tenant(s, body.stage_id, p.tenant_id)  # REM-001 tenant scope
        team = require_team_in_tenant(s, body.team_id, p.tenant_id)  # REM-001 tenant scope
        if str(team["event_id"]) != str(stage["event_id"]):
            raise ApiError("VALIDATION_ERROR", details={"team_id": "Team must belong to the stage event."})
        event_id = str(stage["event_id"])
        tenant_id = s.execute(
            text("SELECT tenant_id FROM app.events WHERE id = CAST(:e AS uuid)"), {"e": event_id}
        ).scalar_one()
        add_ledger_entry(
            s,
            tenant_id=str(tenant_id),
            event_id=event_id,
            stage_id=body.stage_id,
            team_id=body.team_id,
            component="adjustment",
            kind="adjustment",
            points=float(points),
            reason_code="MANUAL",
            actor_id=p.id,
            note=body.reason,
        )
        refresh_queued = refresh_public_snapshot_if_published(s, body.stage_id)
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="scoring.manual_adjustment",
            entity_type="team",
            entity_id=body.team_id,
            request_id=request.state.request_id,
            details={
                "points": float(points),
                "reason": body.reason,
                **({"snapshot_refresh_queued": True} if refresh_queued else {}),
            },
            event_scope=f"event:{event_id}",
        )
    return {"ok": True, **({"snapshot_refresh_queued": True} if refresh_queued else {})}


@router.get("/admin/system/health")
def system_health(p: Principal = Depends(require_organizer)):
    """Operational health signals for incident diagnosis (REM-056).

    Surfaces job queue depth by status, oldest queued job age, outbox backlog,
    dead-letter count, and DB pool pressure alongside the basic DB reachability
    probe so an operator can tell an API-alive / worker-degraded split apart.
    """
    probes = health_probe()
    with app_session() as s:
        jobs = s.execute(text("SELECT status, count(*) FROM app.jobs GROUP BY status")).all()
        oldest = s.execute(
            text(
                "SELECT COALESCE(MIN(EXTRACT(epoch FROM (now() - created_at))), 0) FROM app.jobs WHERE status='queued'"
            )
        ).scalar_one()
        outbox_depth = s.execute(text("SELECT count(*) FROM app.outbox_events WHERE delivered_at IS NULL")).scalar_one()
        outbox_oldest = s.execute(
            text(
                "SELECT COALESCE(MIN(EXTRACT(epoch FROM (now() - created_at))), 0) "
                "FROM app.outbox_events WHERE delivered_at IS NULL"
            )
        ).scalar_one()
        review_backlog = s.execute(
            text("SELECT count(*) FROM app.review_items WHERE status IN ('open','in_review')")
        ).scalar_one()
        open_disputes = s.execute(text("SELECT count(*) FROM app.disputes WHERE status='open'")).scalar_one()
    # DB pool stats are cheap to read from the SQLAlchemy engine status; surface
    # them so an operator can spot pool exhaustion without a separate metrics endpoint.
    pool = app_engine.pool
    pool_status = {
        "size": getattr(pool, "size", lambda: None)(),
        "checked_in": getattr(pool, "checkedin", lambda: None)(),
        "checked_out": getattr(pool, "checkedout", lambda: None)(),
        "overflow": getattr(pool, "overflow", lambda: None)(),
    }
    # REM-036: report EFFECTIVE values (runtime overlay AND env ceiling),
    # plus the per-flag overlay detail, so the operator console cannot
    # claim a capability is on when a kill switch or the boot ceiling
    # has disabled it.
    from .. import feature_flags

    return {
        "databases": {"app": probes["database_app"], "gt": probes["database_gt"]},
        "jobs": {r[0]: int(r[1]) for r in jobs},
        "job_queue_depth": int((jobs and sum(int(r[1]) for r in jobs if r[0] == "queued")) or 0),
        "oldest_queued_job_age_s": int(oldest),
        "outbox": {
            "depth": int(outbox_depth),
            "oldest_undelivered_age_s": int(outbox_oldest),
        },
        "review_backlog": int(review_backlog),
        "open_disputes": int(open_disputes),
        "db_pool": pool_status,
        "clock": probes.get("clock"),
        "profile": settings.profile,
        "environment": settings.environment,
        "runner_enabled": feature_flags.is_enabled("flag_runner_enabled"),
        "ai_assessment_enabled": feature_flags.is_enabled("flag_ai_assessment_enabled"),
        "feature_flags": {f["name"]: f["effective_enabled"] for f in feature_flags.status()},
    }


# --- REM-036: runtime feature flags (DB overlay + audited flip) -----------------
#
# The fail-closed ceilings live in Settings (env); the audited runtime overlay
# lives in the app.feature_flags table (backend/app/feature_flags.py owns the
# catalog, cache and effective-value logic). Flipping is admin + step-up only,
# writes an audit entry, and can only ever DISABLE a capability: enabling a
# flag whose environment ceiling denies it is rejected (FEATURE_FLAG_INVALID),
# so no flag can grant a permission that the boot configuration denies.


class OpsFlagIn(BaseModel):
    enabled: bool
    reason: str = Field(min_length=1, max_length=500)


@router.post("/admin/ops/flags/{name}")
def set_feature_flag(name: str, body: OpsFlagIn, request: Request, p: Principal = Depends(admin_step_up_verified)):
    """REM-036: flip one runtime feature flag (admin + step-up, audited)."""
    from .. import feature_flags

    if name not in feature_flags.FLAG_CATALOG:
        raise ApiError("FEATURE_FLAG_INVALID", details={"name": "Unknown feature flag."})
    previous = feature_flags.is_enabled(name)
    try:
        feature_flags.set_flag(name, body.enabled, body.reason, p.id)
    except PermissionError:
        # Locked flag: the boot configuration denies this capability, so the
        # runtime overlay may not grant it (fail-closed ceiling).
        raise ApiError(
            "FEATURE_FLAG_INVALID",
            details={"name": f"Flag {name} is locked by the boot configuration and cannot be enabled at runtime."},
        ) from None
    with app_session() as s:
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="ops.flag_changed",
            entity_type="feature_flag",
            entity_id=name,
            request_id=request.state.request_id,
            details={"enabled": body.enabled, "previous": previous, "reason": body.reason},
            event_scope="global",
        )
    return {"name": name, "enabled": body.enabled, "previous": previous}


# --- REM-044: anti-collusion integrity scan (admin, step-up) --------------------


@router.post("/admin/integrity/scan")
def integrity_scan(request: Request, p: Principal = Depends(admin_step_up_verified)):
    """REM-044: canned anti-collusion SQL checks over app tables.

    Returns a report of three signals; each check is privacy-preserving (hashed
    IPs, no report contents) and disclosed in docs/PRIVACY_NOTICE.md:
      (a) same-IP logins across different teams (app.sessions.ip_hash),
      (b) duplicate submission payload_hash across different teams,
      (c) submissions from teams with more than one concurrent login session.
    Where event data is unavailable (no ip_hash recorded), the check reports
    "no data" rather than fabricating a result.
    """
    from datetime import UTC, datetime, timedelta

    with app_session() as s:
        # (a) same hashed IP used by users of different teams in the last 7 days
        cutoff = datetime.now(UTC) - timedelta(days=7)
        same_ip = (
            s.execute(
                text(
                    "SELECT se.ip_hash, count(DISTINCT tm.team_id) AS teams "
                    "FROM app.sessions se JOIN app.team_members tm ON tm.user_id = se.user_id "
                    "WHERE se.ip_hash IS NOT NULL AND se.created_at >= :cutoff "
                    "GROUP BY se.ip_hash HAVING count(DISTINCT tm.team_id) > 1"
                ),
                {"cutoff": cutoff},
            )
            .mappings()
            .all()
        )
        # (b) duplicate payload_hash across different teams (real check)
        dup_hash = (
            s.execute(
                text(
                    "SELECT payload_hash, count(DISTINCT team_id) AS teams, count(*) AS submissions "
                    "FROM app.submissions WHERE team_id IS NOT NULL "
                    "GROUP BY payload_hash HAVING count(DISTINCT team_id) > 1"
                ),
            )
            .mappings()
            .all()
        )
        # (c) submissions from teams with >1 concurrent (unrevoked) login session
        multi_session = (
            s.execute(
                text(
                    "SELECT s.team_id, count(*) AS submissions, "
                    "(SELECT count(DISTINCT se.user_id) FROM app.sessions se "
                    " JOIN app.team_members tm ON tm.user_id = se.user_id "
                    " WHERE tm.team_id = s.team_id AND se.revoked_at IS NULL) AS concurrent_members "
                    "FROM app.submissions s WHERE s.team_id IS NOT NULL GROUP BY s.team_id "
                    "HAVING (SELECT count(DISTINCT se.user_id) FROM app.sessions se "
                    " JOIN app.team_members tm ON tm.user_id = se.user_id "
                    " WHERE tm.team_id = s.team_id AND se.revoked_at IS NULL) > 1"
                ),
            )
            .mappings()
            .all()
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="integrity.scan",
            entity_type="report",
            entity_id=None,
            request_id=request.state.request_id,
            details={
                "same_ip_teams": len(same_ip),
                "duplicate_payload_hashes": len(dup_hash),
                "multi_session_teams": len(multi_session),
            },
            event_scope="global",
        )
    ip_rows = [{"ip_hash": r["ip_hash"], "teams": int(r["teams"])} for r in same_ip if r["ip_hash"] is not None]
    return {
        "checks": {
            "same_ip_different_team": {
                # The login-IP signal only exists where sessions recorded an
                # ip_hash; with no rows at all the check reports "no data"
                # instead of implying a clean result.
                "status": "ok" if same_ip else "no data",
                "matches": ip_rows,
            },
            "duplicate_payload_hash_across_teams": {
                "status": "ok",
                "matches": [
                    {"payload_hash": r["payload_hash"], "teams": int(r["teams"]), "submissions": int(r["submissions"])}
                    for r in dup_hash
                ],
            },
            "submissions_with_concurrent_sessions": {
                "status": "ok",
                "matches": [
                    {
                        "team_id": str(r["team_id"]),
                        "submissions": int(r["submissions"]),
                        "concurrent_members": int(r["concurrent_members"]),
                    }
                    for r in multi_session
                ],
            },
        },
        "note": "Same-IP check relies on app.sessions.ip_hash where recorded; see docs/PRIVACY_NOTICE.md.",
    }


# --- staff directory, score-ledger read and staff session revocation -----------


@router.get("/admin/users")
def list_admin_users(
    role: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require_organizer),
):
    """Staff directory read for the admin console (organizer + admin).

    Readable by organizers and admins; read-only for organizers, matching the
    admin-console page copy that promises them a read-only directory.
    Mutations against these accounts (staff registration, password reset,
    session revocation) remain admin-only and step-up gated.

    Returns tenant-scoped accounts with role, creation time, the newest session
    creation time as the last-login proxy (``app.users`` records no login
    timestamp) and the currently active sessions per account (the 10 newest,
    with ``active_sessions`` carrying the true total), so an admin can revoke a
    lost or compromised staff session. ``role=staff`` is the shorthand
    for reviewer+organizer+admin; any exact role value is also accepted. A read
    endpoint: it writes no audit entry, matching every other admin list read.
    """
    allowed = ("participant", "reviewer", "organizer", "admin", "staff")
    if role is not None and role not in allowed:
        raise ApiError("VALIDATION_ERROR", details={"role": "Must be one of: " + ", ".join(allowed) + "."})
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        if role == "staff":
            role_clause = "AND u.role IN ('reviewer', 'organizer', 'admin')"
            role_binds: dict = {}
        elif role:
            role_clause = "AND u.role = :role"
            role_binds = {"role": role}
        else:
            role_clause = ""
            role_binds = {}
        where_sql = f"u.tenant_id = CAST(:t AS uuid) {role_clause}"  # nosec B608  # static column predicates; values bound below
        total = s.execute(
            text(f"SELECT count(*) FROM app.users u WHERE {where_sql}"),  # nosec B608  # where_sql is a static predicate join; values bound via role_binds
            {"t": tid, **role_binds},
        ).scalar_one()
        rows = (
            s.execute(
                text(
                    # B608 is flagged on this statement: the interpolated
                    # where_sql is a fixed role filter and every value is a
                    # bound parameter (:t/:n/:o + role binds below).
                    "SELECT u.id, u.email, u.name, u.role, u.created_at, "  # nosec B608
                    "(SELECT max(se.created_at) FROM app.sessions se WHERE se.user_id = u.id) AS last_login_at, "
                    "(SELECT count(*) FROM app.sessions se WHERE se.user_id = u.id AND se.revoked_at IS NULL) AS active_sessions "
                    f"FROM app.users u WHERE {where_sql} ORDER BY u.created_at, u.email LIMIT :n OFFSET :o"
                ),
                {"t": tid, "n": limit, "o": offset, **role_binds},
            )
            .mappings()
            .all()
        )
        sessions_by_user: dict[str, list[dict]] = {}
        if rows:
            ids = [str(r["id"]) for r in rows]
            sess_binds = {f"u{i}": uid for i, uid in enumerate(ids)}
            placeholders = ", ".join(f"CAST(:u{i} AS uuid)" for i in range(len(ids)))
            # One LATERAL per user instead of a shared LIMIT 500 across the
            # whole page (merge review F6): a shared cap truncated the newest
            # rows for accounts later in the list, so their active_sessions
            # count could exceed the sessions actually returned. Each account
            # now always gets its own 10 newest sessions, matching the [:10]
            # slice below.
            sess_rows = (
                s.execute(
                    text(
                        # B608 is flagged on this statement: the IN-list
                        # placeholders are built from enumerate() and every
                        # value is bound in sess_binds below.
                        "SELECT se.id, se.user_id, se.created_at, se.last_seen_at, se.user_agent "  # nosec B608
                        f"FROM app.users u2 JOIN LATERAL ( "
                        "SELECT s.id, s.user_id, s.created_at, s.last_seen_at, s.user_agent FROM app.sessions s "
                        "WHERE s.revoked_at IS NULL AND s.user_id = u2.id "
                        "ORDER BY s.last_seen_at DESC LIMIT 10 "
                        f") se ON true WHERE u2.id IN ({placeholders})"
                    ),
                    sess_binds,
                )
                .mappings()
                .all()
            )
            for r in sess_rows:
                sessions_by_user.setdefault(str(r["user_id"]), []).append(
                    {
                        "id": str(r["id"]),
                        "created_at": r["created_at"],
                        "last_seen_at": r["last_seen_at"],
                        "device": (r["user_agent"] or "")[:80],
                    }
                )
        users = [
            {
                "id": str(r["id"]),
                "email": r["email"],
                "name": r["name"],
                "role": r["role"],
                "created_at": r["created_at"],
                "last_login_at": r["last_login_at"],
                "active_sessions": int(r["active_sessions"]),
                "sessions": sessions_by_user.get(str(r["id"]), [])[:10],
            }
            for r in rows
        ]
    return {"users": users, "total": int(total), "limit": limit, "offset": offset}


@router.get("/admin/events/{event_id}/ledger")
def event_score_ledger(
    event_id: str,
    team_id: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require_organizer),
):
    """Append-only score-ledger read for one event (admin Scoreboard history).

    A read-only view over ``app.score_ledger_entries`` joined to team names so
    the console can show the adjustment and penalty history without client-side
    score math. Corrections travel as their own reversal/adjustment rows
    (REM-051); this endpoint never aggregates them away.
    """
    if not _is_uuid(event_id):
        raise ApiError("VALIDATION_ERROR", details={"event_id": "Must be a valid UUID."})
    if team_id is not None and not _is_uuid(team_id):
        raise ApiError("VALIDATION_ERROR", details={"team_id": "Must be a valid UUID."})
    if kind is not None and kind not in ("award", "bonus", "penalty", "adjustment", "reversal"):
        raise ApiError("VALIDATION_ERROR", details={"kind": "Must be award|bonus|penalty|adjustment|reversal."})
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        event = require_event_in_tenant(s, event_id, tid)
        clauses = ["l.event_id = CAST(:e AS uuid)"]
        binds: dict = {"e": str(event["id"]), "n": limit, "o": offset}
        if team_id is not None:
            clauses.append("l.team_id = CAST(:team AS uuid)")
            binds["team"] = team_id
        if kind is not None:
            clauses.append("l.kind = :kind")
            binds["kind"] = kind
        where_sql = " AND ".join(clauses)
        total = s.execute(
            text(f"SELECT count(*) FROM app.score_ledger_entries l WHERE {where_sql}"),  # nosec B608  # static column predicates; values bound below
            binds,
        ).scalar_one()
        rows = (
            s.execute(
                text(
                    # B608 is flagged on this statement: the interpolated
                    # where_sql is a fixed filter set and every value is a
                    # bound parameter (binds below).
                    "SELECT l.id, l.stage_id, l.team_id, t.name AS team_name, l.submission_id, "  # nosec B608
                    "l.component, l.kind, l.points, l.reason_code, l.category, l.note, "
                    "l.incident_id, l.actor_id, l.created_at "
                    f"FROM app.score_ledger_entries l JOIN app.teams t ON t.id = l.team_id WHERE {where_sql} "
                    "ORDER BY l.created_at DESC, l.id DESC LIMIT :n OFFSET :o"
                ),
                binds,
            )
            .mappings()
            .all()
        )
        entries = [
            {
                "id": str(r["id"]),
                "stage_id": str(r["stage_id"]),
                "team_id": str(r["team_id"]),
                "team_name": r["team_name"],
                "submission_id": str(r["submission_id"]) if r["submission_id"] else None,
                "component": r["component"],
                "kind": r["kind"],
                # NUMERIC(10,2) reaches Python as an exact 2dp Decimal, so this
                # float() is the nearest double to that exact value -- no
                # accumulation noise is introduced at serialization (merge
                # review F8). The wire type stays a number; the console renders
                # it through toFixed(2) and never sums raw floats.
                "points": float(r["points"]),
                "reason_code": r["reason_code"],
                "category": r["category"],
                "note": r["note"],
                "incident_id": str(r["incident_id"]) if r["incident_id"] else None,
                "actor_id": str(r["actor_id"]) if r["actor_id"] else None,
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    return {"entries": entries, "total": int(total), "limit": limit, "offset": offset}


@router.post("/admin/sessions/{session_id}/revoke")
def revoke_staff_session(
    session_id: str,
    request: Request,
    p: Principal = Depends(admin_step_up_verified),
):
    """Admin-initiated session revocation for any tenant user.

    Until now a session could only be revoked by its owner
    (``DELETE /v1/me/sessions/{id}``); this endpoint lets an admin with a fresh
    password confirmation kill a lost or compromised session, revoking
    the session row and its refresh-token family. The target can be any user
    of the tenant: staff (the Admin console only surfaces staff sessions) and,
    deliberately, participants -- revoking a participant's session is part of
    the live malpractice response playbook, which the console does not expose.
    Foreign, missing and already-revoked ids all return the same
    non-enumerating NOT_FOUND (the ownership-verification behavior of
    REM-078, generalized to admins).
    """
    if not _is_uuid(session_id):
        raise ApiError("VALIDATION_ERROR", details={"session_id": "Must be a valid UUID."})
    with app_session() as s:
        tid = require_tenant(s, p.tenant_id)
        row = (
            s.execute(
                text(
                    "SELECT se.id, u.email FROM app.sessions se JOIN app.users u ON u.id = se.user_id "
                    "WHERE se.id = CAST(:sid AS uuid) AND se.revoked_at IS NULL "
                    "AND u.tenant_id = CAST(:t AS uuid)"
                ),
                {"sid": session_id, "t": tid},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("NOT_FOUND")
        s.execute(
            text("UPDATE app.sessions SET revoked_at = now() WHERE id = CAST(:sid AS uuid) AND revoked_at IS NULL"),
            {"sid": session_id},
        )
        s.execute(
            text("UPDATE app.refresh_tokens SET status = 'revoked' WHERE session_id = CAST(:sid AS uuid)"),
            {"sid": session_id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="admin.session_revoked",
            entity_type="session",
            entity_id=session_id,
            request_id=request.state.request_id,
            details={"target_email": row["email"]},
        )
    return {"ok": True}
