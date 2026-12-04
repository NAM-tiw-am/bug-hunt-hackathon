"""Authoritative state endpoints: server time, round state, participant config.

The server owns time and state (TIM-01/02). Clients poll /state every ~5 s
during an active stage (spec 12.1 D1 realtime profile). REM-055: /state and
/config are version-gated via ETag/If-None-Match so an unchanged payload
short-circuits to 304 instead of being re-downloaded on every poll.
AUD-009: a tenant whose publishable events only carry kind='level' stages
falls back to the current level stage for both endpoints (see
``_level_fallback_stage``), so a pure four-level event keeps a live poll
surface instead of ``round: null`` and a 404.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import text

from ..db import app_session, db_now
from ..deps import Principal, get_principal, require_role
from ..errors import ApiError
from ..feature_flags import is_enabled as _flag_enabled
from .announcements import audience_filter, caller_event

router = APIRouter(tags=["state"])


@router.get("/time")
def server_time():
    with app_session() as s:
        now = db_now(s)
    return {"server_time_ms": int(now.timestamp() * 1000), "server_time": now.isoformat()}


def _payload_etag(payload: dict) -> str:
    """Stable weak ETag from the canonical JSON of the response payload.

    ``sort_keys`` + ``default=str`` makes the hash independent of dict
    ordering and safe for datetimes, so the same logical payload always maps
    to the same ETag across processes.
    """
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:24]
    return f'W/"state-{digest}"'


def _not_modified(request: Request, response: Response, payload: dict) -> Response | None:
    """Return a 304 Response when If-None-Match matches the payload ETag."""
    etag = _payload_etag(payload)
    if request.headers.get("If-None-Match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return None


def _effective_end(session, stage_row, user_id: str | None):
    """ends_at + global adjustments + per-user adjustments (spec EVENTS module)."""
    base = stage_row["ends_at"]
    if base is None:
        return None
    delta = 0
    rows = session.execute(
        text(
            "SELECT COALESCE(SUM(delta_seconds), 0) FROM app.time_adjustments "
            "WHERE stage_id = CAST(:s AS uuid) AND (user_id IS NULL OR user_id = CAST(:u AS uuid))"
        ),
        {"s": str(stage_row["id"]), "u": user_id},
    ).scalar_one()
    delta = int(rows or 0)
    return base + timedelta(seconds=delta)


def _level_fallback_stage(session, tenant_id: str):
    """AUD-009: the current level stage for a tenant with no classic stage.

    Reached only when the classic selector (``st.kind <> 'level'``) found no
    row, so an event that ships a classic stage keeps its exact historical
    response; a pure four-level event previously got ``round: null`` from
    /state and a 404 from /config. The event-status window and the tenant
    clause are the same as the classic selector's. The selected row carries
    every column both endpoints read, so /state and /config always report
    the SAME level stage. Deterministic ordering, most significant first:

    1. status currency: active < paused < armed < draft/sealed < any
       terminal status (ended/evaluating/released/final/other). A level in
       progress wins; a held one is still the current level; a scheduled
       one is next; an unscheduled level beats finished ones while a
       publishable event is still running; finished levels rank last.
    2. ordinal: LOWEST first while the level is still to play
       (active/paused/armed/draft/sealed) — the linear four-level
       progression makes the earliest in-play ordinal the current level.
       HIGHEST first once every candidate is terminal (``-ordinal`` ASC,
       i.e. ordinal DESC), mirroring the classic selector's "latest
       stage" tie-break so a closed level-only event reports its most
       recent level instead of level 1.
    3. created_at, then id: absolute tie-breaks so two stages sharing
       status + ordinal (across the tenant's events) can never flip the
       winner between calls.
    """
    return (
        session.execute(
            text(
                "SELECT st.id, st.name, st.kind, st.status, st.starts_at, st.ends_at, st.grace_seconds, "
                "st.config, e.id AS event_id, e.status AS event_status, e.rules_version, e.config AS event_config "
                "FROM app.stages st JOIN app.events e ON e.id = st.event_id "
                "WHERE e.status IN ('ready','live','closed','finalized') AND st.kind = 'level' "
                "AND e.tenant_id = CAST(:tid AS uuid) "
                "ORDER BY CASE st.status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 WHEN 'armed' THEN 2 "
                "WHEN 'draft' THEN 3 WHEN 'sealed' THEN 3 ELSE 4 END, "
                "CASE WHEN st.status IN ('active','paused','armed','draft','sealed') "
                "THEN st.ordinal ELSE -st.ordinal END, st.created_at, st.id LIMIT 1"
            ),
            {"tid": tenant_id},
        )
        .mappings()
        .first()
    )


@router.get("/state")
def round_state(
    p: Principal = Depends(get_principal),
    request: Request = None,
    response: Response = None,
):
    require_role("participant", "reviewer", "organizer", "admin")(p)
    with app_session() as s:
        stage = (
            s.execute(
                text(
                    "SELECT st.id, st.name, st.kind, st.status, st.starts_at, st.ends_at, st.grace_seconds, "
                    "st.config, e.id AS event_id, e.status AS event_status, e.rules_version "
                    "FROM app.stages st JOIN app.events e ON e.id = st.event_id "
                    "WHERE e.status IN ('ready','live','closed','finalized') AND st.kind <> 'level' "
                    "AND e.tenant_id = CAST(:tid AS uuid) "
                    "ORDER BY st.ordinal DESC, st.created_at DESC LIMIT 1"
                ),
                {"tid": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if stage is None:
            # AUD-009: no classic stage in a publishable event — the tenant is
            # running a pure four-level event; fall back to its current level
            # stage instead of reporting round: null.
            stage = _level_fallback_stage(s, p.tenant_id)
        if stage is None:
            return {"server_time": db_now(s).isoformat(), "round": None}
        now = db_now(s)
        eff_end = _effective_end(s, stage, p.id)
        # Review fix (wave 3, cycle 1): the announcements version must count
        # only announcements the CALLER can see. Counting all rows would leak
        # the existence of staff-only notices to participants as a version
        # bump with no visible row (metadata side channel, meaningful since
        # AUD-008 made audience persistable). Review fix (cycle 2): import the
        # read side's own audience_filter so the vocabulary can never drift
        # between the visible rows and the version count.
        ann_audience = audience_filter(p)
        # PDF-MIN-6: resolve the event exactly like the announcements read
        # side does (shared helper), so the version counts the same rows
        # GET /v1/announcements returns. The stage selected above is the
        # tenant's most significant stage; when the tenant has multiple
        # publishable events the read side defaults to the LATEST one, and a
        # stage-scoped count would track a different event's rows.
        ann_event = caller_event(s, p, None)
        ann_v = s.execute(
            text(
                "SELECT count(*) FROM app.announcements WHERE event_id = CAST(:e AS uuid) "  # nosec B608  # the f-string interpolates audience_filter(p), the same role-derived constant list the announcements read side interpolates; event id bound via :e
                f"AND audience IN {ann_audience}"
            ),
            {"e": ann_event},
        ).scalar_one()
        lb = s.execute(
            text(
                "SELECT COALESCE(MAX(version), 0), COALESCE(MAX(visibility), 'hidden') FROM app.leaderboard_snapshots WHERE stage_id = CAST(:s AS uuid)"
            ),
            {"s": str(stage["id"])},
        ).first()
        paused = stage["status"] == "paused"
    payload = {
        "server_time": now.isoformat(),
        "round": {
            "id": str(stage["id"]),
            "name": stage["name"],
            "kind": stage["kind"],
            "status": stage["status"],
            "event_status": stage["event_status"],
            "starts_at": stage["starts_at"].isoformat() if stage["starts_at"] else None,
            "ends_at_effective": eff_end.isoformat() if eff_end else None,
            "grace_seconds": stage["grace_seconds"],
            "paused": paused,
        },
        "rules_version": stage["rules_version"],
        "announcements_version": int(ann_v),
        "leaderboard_version": int(lb[0] or 0),
        "leaderboard_visibility": lb[1] or "hidden",
    }
    # REM-055: server_time changes every call, so it is excluded from the
    # ETag payload (it would defeat caching); the pollable competition state
    # is the round + versions block below.
    etag_payload = {k: v for k, v in payload.items() if k != "server_time"}
    not_modified = _not_modified(request, response, etag_payload)
    if not_modified is not None:
        return not_modified
    return payload


@router.get("/config")
def participant_config(
    p: Principal = Depends(get_principal),
    request: Request = None,
    response: Response = None,
):
    """Stage configuration visible to the participant: caps, modes, scoring weights, flags (spec TABLE 15)."""
    require_role("participant", "reviewer", "organizer", "admin")(p)
    with app_session() as s:
        stage = (
            s.execute(
                text(
                    "SELECT st.id, st.config, st.grace_seconds, e.config AS event_config FROM app.stages st "
                    "JOIN app.events e ON e.id = st.event_id "
                    "WHERE e.status IN ('ready','live','closed','finalized') AND st.kind <> 'level' "
                    "AND e.tenant_id = CAST(:tid AS uuid) "
                    "ORDER BY st.ordinal DESC LIMIT 1"
                ),
                {"tid": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if stage is None:
            # AUD-009: mirror the /state fallback so both selectors report the
            # same stage on a level-only event (LevelWorkspace.tsx reads
            # runner_enabled from this endpoint) instead of 404ing.
            stage = _level_fallback_stage(s, p.tenant_id)
    if stage is None:
        raise ApiError("NOT_FOUND", message="No active stage configured yet.")
    cfg = stage["config"] or {}
    ev = stage["event_config"] or {}
    # Never leak hidden material here: only operational values and published policy.
    safe_keys = (
        "feedback_mode",
        "leaderboard_mode",
        "max_span",
        "max_reports_per_file",
        "max_reports_per_round",
        "file_cooldown_s",
        "location_tolerance_lines",
        "ctf_bonus_cap_points",
        "penalty",
        "schedule",
    )
    payload = {
        "stage_id": str(stage["id"]),
        "grace_seconds": stage["grace_seconds"],
        # REM-036: report the EFFECTIVE runner state (event config AND the
        # runtime kill switch), so a participant never sees runner_enabled
        # while the runner endpoints answer RUNNER_UNAVAILABLE.
        "runner_enabled": bool(ev.get("features", {}).get("runner_enabled", False))
        and _flag_enabled("flag_runner_enabled"),
        "ai_assessment_enabled": bool(ev.get("features", {}).get("ai_assessment_enabled", False)),
        "scoring_weights": ev.get("scoring", {}).get("weights", {}),
        "ctf_bonus_cap_points": ev.get("scoring", {}).get("ctf_bonus_cap_points"),
        "limits": {k: cfg.get(k) for k in safe_keys if cfg.get(k) is not None},
        "schedule": ev.get("schedule", []),
    }
    # REM-055: config is effectively immutable while a stage is live, so an
    # unchanged payload short-circuits to 304 with the ETag above.
    not_modified = _not_modified(request, response, payload)
    if not_modified is not None:
        return not_modified
    return payload
