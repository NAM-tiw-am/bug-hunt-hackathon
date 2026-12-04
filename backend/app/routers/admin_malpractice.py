"""Participant malpractice telemetry and organizer incident workflow."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..audit import audit_write
from ..db import app_session, db_now, uuid7
from ..deps import Principal, get_principal, rate_limit, require_admin, require_organizer, step_up_verified
from ..errors import ApiError
from ..scoring import add_ledger_entry
from ..snapshot import refresh_public_snapshot_if_published
from ..tenancy import require_event_in_tenant

router = APIRouter(tags=["malpractice"])
TYPES = (
    "clipboard_copy",
    "clipboard_paste",
    "ctrl_c",
    "ctrl_v",
    "ctrl_shift_i",
    "repeated_suspicious_activity",
    "admin_warning",
    "other",
)
STATUSES = ("new", "under_review", "confirmed", "dismissed", "action_taken")
SEVERITIES = ("low", "medium", "high", "critical")
STATUS_TRANSITIONS = {
    "new": {"new", "under_review", "dismissed"},
    "under_review": {"under_review", "confirmed", "dismissed"},
    "confirmed": {"confirmed", "under_review", "dismissed"},
    "dismissed": {"dismissed", "under_review"},
    "action_taken": {"action_taken"},
}


class TelemetryIn(BaseModel):
    type: str = Field(
        pattern="^(clipboard_copy|clipboard_paste|ctrl_c|ctrl_v|ctrl_shift_i|repeated_suspicious_activity|admin_warning|other)$"
    )
    detail: str = Field(default="", max_length=1000)
    occurred_at: datetime | None = None
    metadata: dict = Field(default_factory=dict)


class StatusIn(BaseModel):
    status: str = Field(pattern="^(new|under_review|confirmed|dismissed|action_taken)$")
    severity: str | None = Field(default=None, pattern="^(low|medium|high|critical)$")


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)


class PenaltyIn(BaseModel):
    amount: Decimal = Field(gt=0, le=Decimal("99999999.99"))
    reason: str = Field(min_length=1, max_length=2000)
    confirm: bool


def _require_uuid(value: str, field: str) -> str:
    """Validate a raw path parameter before it reaches a SQL CAST (F-SEC-09).

    A malformed UUID would otherwise fail inside ``CAST(:id AS uuid)`` and
    surface as INTERNAL_ERROR (500) for what is a client-input problem; this
    keeps the boundary at a 422 VALIDATION_ERROR. The same guard applies to
    ``event_id`` path parameters (list_incidents) and every incident route.
    """
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise ApiError("VALIDATION_ERROR", details={field: "Must be a valid UUID."}) from None


def _incident_row(s, incident_id: str, tenant_id: str):
    row = (
        s.execute(
            text("""SELECT i.*, t.name AS team_name, u.name AS participant_name, st.name AS round_name
        FROM app.incidents i
        JOIN app.events e ON e.id = i.event_id
        JOIN app.teams t ON t.id = i.team_id
        LEFT JOIN app.users u ON u.id = i.participant_id
        LEFT JOIN app.stages st ON st.id = i.stage_id
        WHERE i.id = CAST(:id AS uuid) AND e.tenant_id = CAST(:tid AS uuid)"""),
            {"id": incident_id, "tid": tenant_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("NOT_FOUND")
    return row


def _summary(row):
    return {
        "id": str(row["id"]),
        "eventId": str(row["event_id"]),
        "teamId": str(row["team_id"]),
        "teamName": row["team_name"],
        "participantId": str(row["participant_id"]) if row["participant_id"] else None,
        "participantName": row["participant_name"],
        "type": row["type"],
        "timestamp": row["occurred_at"].isoformat(),
        "roundId": str(row["stage_id"]) if row["stage_id"] else None,
        "roundName": row["round_name"],
        "severity": row["severity"],
        "status": row["status"],
        "warningIssued": row["warning_issued"],
        "penaltyApplied": row["penalty_applied"],
        "details": row["details"],
    }


@router.post("/malpractice/events")
def ingest(body: TelemetryIn, request: Request, p: Principal = Depends(get_principal)):
    if p.role != "participant":
        raise ApiError("AUTH_FORBIDDEN")
    rate_limit(f"malp:{p.id}", limit=30, window_s=60)
    with app_session() as s:
        membership = (
            s.execute(
                text("""SELECT t.id AS team_id,t.event_id,u.tenant_id,st.id AS stage_id
            FROM app.team_members tm JOIN app.teams t ON t.id=tm.team_id
            JOIN app.events e ON e.id=t.event_id
            JOIN app.users u ON u.id=tm.user_id
            LEFT JOIN LATERAL (SELECT id FROM app.stages WHERE event_id=t.event_id AND status='active' ORDER BY ordinal DESC LIMIT 1) st ON true
            WHERE tm.user_id=CAST(:uid AS uuid) AND e.tenant_id=CAST(:tid AS uuid)
            ORDER BY tm.joined_at DESC LIMIT 1 FOR UPDATE OF t"""),
                {"uid": p.id, "tid": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if membership is None:
            raise ApiError("AUTH_FORBIDDEN")
        now = db_now(s)
        existing = (
            s.execute(
                text("""SELECT id,severity FROM app.incidents WHERE participant_id=CAST(:uid AS uuid)
            AND team_id=CAST(:team AS uuid) AND event_id=CAST(:event AS uuid) AND type=:type
            AND status IN ('new','under_review','confirmed') AND detected_at >= :since
            ORDER BY detected_at DESC LIMIT 1 FOR UPDATE"""),
                {
                    "uid": p.id,
                    "team": str(membership["team_id"]),
                    "event": str(membership["event_id"]),
                    "type": body.type,
                    "since": now - timedelta(minutes=10),
                },
            )
            .mappings()
            .first()
        )
        metadata = {k: v for k, v in body.metadata.items() if isinstance(k, str)}
        details = {"detail": body.detail, "metadata": metadata}
        # jsonb rejects bare NaN/Infinity tokens at the database boundary; a
        # non-finite float accepted by the JSON parser would otherwise surface
        # as INTERNAL_ERROR. Serialize once with allow_nan=False (the same
        # pattern as admin.py) and reject it as a 422 at this boundary.
        try:
            details_json = json.dumps(details, allow_nan=False)
        except ValueError:
            raise ApiError("VALIDATION_ERROR", details={"metadata": "Metadata must be finite JSON values."}) from None
        try:
            paste_length = max(0, int(metadata.get("length", 0) or 0))
        except (TypeError, ValueError, OverflowError):
            paste_length = 0
        severity = (
            "medium"
            if body.type == "ctrl_shift_i" or (body.type == "clipboard_paste" and paste_length >= 200)
            else "low"
        )
        # Participant clocks are untrusted. Store the server-observed time.
        occurred = now
        if existing:
            incident_id = existing["id"]
            prior_events = s.execute(
                text(
                    "SELECT count(*) FROM app.incident_events WHERE incident_id=CAST(:id AS uuid) AND kind IN ('telemetry_received','telemetry_appended')"
                ),
                {"id": str(incident_id)},
            ).scalar_one()
            if prior_events >= 2:
                severity = "high"
            elif existing["severity"] == "medium":
                severity = "medium"
            if severity != existing["severity"]:
                s.execute(
                    text("UPDATE app.incidents SET severity=:severity WHERE id=CAST(:id AS uuid)"),
                    {"severity": severity, "id": str(incident_id)},
                )
            s.execute(
                text(
                    "UPDATE app.incidents SET details=details || CAST(:d AS jsonb), detected_at=:now WHERE id=CAST(:id AS uuid)"
                ),
                {"d": details_json, "now": now, "id": str(incident_id)},
            )
            kind = "telemetry_appended"
        else:
            incident_id = uuid7()
            s.execute(
                text("""INSERT INTO app.incidents(id,event_id,stage_id,team_id,participant_id,type,severity,occurred_at,detected_at,details)
                VALUES(CAST(:id AS uuid),CAST(:event AS uuid),CAST(:stage AS uuid),CAST(:team AS uuid),CAST(:uid AS uuid),:type,:severity,:occurred,:now,CAST(:details AS jsonb))"""),
                {
                    "id": str(incident_id),
                    "event": str(membership["event_id"]),
                    "stage": str(membership["stage_id"]) if membership["stage_id"] else None,
                    "team": str(membership["team_id"]),
                    "uid": p.id,
                    "type": body.type,
                    "severity": severity,
                    "occurred": occurred,
                    "now": now,
                    "details": details_json,
                },
            )
            kind = "telemetry_received"
        s.execute(
            text(
                "INSERT INTO app.incident_events(id,incident_id,timestamp,kind,detail) VALUES(CAST(:id AS uuid),CAST(:incident AS uuid),:ts,:kind,:detail)"
            ),
            {
                "id": str(uuid7()),
                "incident": str(incident_id),
                "ts": now,
                "kind": kind,
                "detail": body.detail or body.type,
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="malpractice.event_received",
            entity_type="incident",
            entity_id=str(incident_id),
            request_id=request.state.request_id,
            details={"type": body.type},
            event_scope=f"event:{membership['event_id']}",
        )
    return {"ok": True}


@router.get("/admin/malpractice/event-types")
def event_types(p: Principal = Depends(require_organizer)):
    labels = (
        "Clipboard copy",
        "Clipboard paste",
        "Ctrl+C",
        "Ctrl+V",
        "Ctrl+Shift+I",
        "Repeated suspicious activity",
        "Admin-issued warning",
        "Other configured interaction",
    )
    return {"types": [{"value": value, "label": label} for value, label in zip(TYPES, labels, strict=True)]}


@router.get("/admin/events/{event_id}/incidents")
def list_incidents(
    event_id: str,
    p: Principal = Depends(require_organizer),
    type: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    team_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
):
    event_id = _require_uuid(event_id, "event_id")
    if (
        not 1 <= limit <= 100
        or offset < 0
        or (type and type not in TYPES)
        or (status and status not in STATUSES)
        or (severity and severity not in SEVERITIES)
    ):
        raise ApiError("VALIDATION_ERROR")
    if team_id is not None:
        try:
            team_id = str(uuid.UUID(team_id))
        except ValueError:
            raise ApiError("VALIDATION_ERROR", details={"team_id": "Must be a valid UUID."}) from None
    params = {
        "event": event_id,
        "type": type,
        "status": status,
        "severity": severity,
        "team": team_id,
        "limit": limit,
        "offset": offset,
    }
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)
        total = s.execute(
            text(
                "SELECT count(*) FROM app.incidents i "
                "WHERE i.event_id = CAST(:event AS uuid) "
                "AND (CAST(:type AS text) IS NULL OR i.type = CAST(:type AS text)) "
                "AND (CAST(:status AS text) IS NULL OR i.status = CAST(:status AS text)) "
                "AND (CAST(:severity AS text) IS NULL OR i.severity = CAST(:severity AS text)) "
                "AND (CAST(:team AS uuid) IS NULL OR i.team_id = CAST(:team AS uuid))"
            ),
            params,
        ).scalar_one()
        rows = (
            s.execute(
                text(
                    "SELECT i.*, t.name AS team_name, u.name AS participant_name, st.name AS round_name "
                    "FROM app.incidents i "
                    "JOIN app.teams t ON t.id = i.team_id "
                    "LEFT JOIN app.users u ON u.id = i.participant_id "
                    "LEFT JOIN app.stages st ON st.id = i.stage_id "
                    "WHERE i.event_id = CAST(:event AS uuid) "
                    "AND (CAST(:type AS text) IS NULL OR i.type = CAST(:type AS text)) "
                    "AND (CAST(:status AS text) IS NULL OR i.status = CAST(:status AS text)) "
                    "AND (CAST(:severity AS text) IS NULL OR i.severity = CAST(:severity AS text)) "
                    "AND (CAST(:team AS uuid) IS NULL OR i.team_id = CAST(:team AS uuid)) "
                    "ORDER BY i.occurred_at DESC LIMIT :limit OFFSET :offset"
                ),
                params,
            )
            .mappings()
            .all()
        )
    return {"incidents": [_summary(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/admin/incidents/{incident_id}")
def get_incident(incident_id: str, p: Principal = Depends(require_organizer)):
    incident_id = _require_uuid(incident_id, "incident_id")
    with app_session() as s:
        row = _incident_row(s, incident_id, p.tenant_id)
        events = (
            s.execute(
                text(
                    "SELECT e.id,e.timestamp,e.kind,e.detail,e.actor_id FROM app.incident_events e WHERE incident_id=CAST(:id AS uuid) ORDER BY timestamp"
                ),
                {"id": incident_id},
            )
            .mappings()
            .all()
        )
        notes = (
            s.execute(
                text(
                    "SELECT n.id,n.timestamp,u.name AS admin,n.body FROM app.incident_notes n JOIN app.users u ON u.id=n.admin_id WHERE n.incident_id=CAST(:id AS uuid) ORDER BY n.timestamp"
                ),
                {"id": incident_id},
            )
            .mappings()
            .all()
        )
    out = _summary(row)
    out.update(
        {
            "events": [
                {
                    "id": str(e["id"]),
                    "timestamp": e["timestamp"].isoformat(),
                    "kind": e["kind"],
                    "detail": e["detail"],
                    "actorId": str(e["actor_id"]) if e["actor_id"] else None,
                }
                for e in events
            ],
            "notes": [
                {"id": str(n["id"]), "timestamp": n["timestamp"].isoformat(), "admin": n["admin"], "body": n["body"]}
                for n in notes
            ],
        }
    )
    return out


@router.patch("/admin/incidents/{incident_id}/status")
def set_status(incident_id: str, body: StatusIn, request: Request, p: Principal = Depends(require_organizer)):
    incident_id = _require_uuid(incident_id, "incident_id")
    with app_session() as s:
        row = _incident_row(s, incident_id, p.tenant_id)
        if body.status not in STATUS_TRANSITIONS[row["status"]]:
            raise ApiError("VALIDATION_ERROR", details={"status": f"Cannot change {row['status']} to {body.status}."})
        s.execute(
            text(
                "UPDATE app.incidents SET status=:status,severity=COALESCE(:severity,severity) WHERE id=CAST(:id AS uuid)"
            ),
            {"status": body.status, "severity": body.severity, "id": incident_id},
        )
        s.execute(
            text(
                "INSERT INTO app.incident_events(id,incident_id,kind,detail,actor_id) VALUES(CAST(:id AS uuid),CAST(:incident AS uuid),'status_change',:detail,CAST(:actor AS uuid))"
            ),
            {
                "id": str(uuid7()),
                "incident": incident_id,
                "detail": f"Status set to {body.status} by {p.name}.",
                "actor": p.id,
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="incident.status_changed",
            entity_type="incident",
            entity_id=incident_id,
            request_id=request.state.request_id,
            details={"status": body.status, "severity": body.severity},
            event_scope=f"event:{row['event_id']}",
        )
    return {"ok": True, "status": body.status}


@router.post("/admin/incidents/{incident_id}/notes")
def add_note(incident_id: str, body: NoteIn, request: Request, p: Principal = Depends(require_organizer)):
    incident_id = _require_uuid(incident_id, "incident_id")
    text_body = body.body.strip()
    if not text_body:
        raise ApiError("VALIDATION_ERROR")
    with app_session() as s:
        row = _incident_row(s, incident_id, p.tenant_id)
        s.execute(
            text(
                "INSERT INTO app.incident_notes(id,incident_id,admin_id,body) VALUES(CAST(:id AS uuid),CAST(:incident AS uuid),CAST(:admin AS uuid),:body)"
            ),
            {"id": str(uuid7()), "incident": incident_id, "admin": p.id, "body": text_body},
        )
        s.execute(
            text(
                "INSERT INTO app.incident_events(id,incident_id,kind,detail,actor_id) VALUES(CAST(:id AS uuid),CAST(:incident AS uuid),'note_added','Investigation note added.',CAST(:actor AS uuid))"
            ),
            {"id": str(uuid7()), "incident": incident_id, "actor": p.id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="incident.note_added",
            entity_type="incident",
            entity_id=incident_id,
            request_id=request.state.request_id,
            event_scope=f"event:{row['event_id']}",
        )
    return {"ok": True}


@router.post("/admin/incidents/{incident_id}/warning")
def issue_warning(incident_id: str, body: NoteIn, request: Request, p: Principal = Depends(require_organizer)):
    incident_id = _require_uuid(incident_id, "incident_id")
    text_body = body.body.strip()
    if not text_body:
        raise ApiError("VALIDATION_ERROR")
    with app_session() as s:
        row = _incident_row(s, incident_id, p.tenant_id)
        s.execute(
            text(
                "INSERT INTO app.warnings(id,incident_id,event_id,team_id,participant_id,admin_id,body) VALUES(CAST(:id AS uuid),CAST(:incident AS uuid),CAST(:event AS uuid),CAST(:team AS uuid),CAST(:participant AS uuid),CAST(:admin AS uuid),:body)"
            ),
            {
                "id": str(uuid7()),
                "incident": incident_id,
                "event": str(row["event_id"]),
                "team": str(row["team_id"]),
                "participant": str(row["participant_id"]) if row["participant_id"] else None,
                "admin": p.id,
                "body": text_body,
            },
        )
        s.execute(text("UPDATE app.incidents SET warning_issued=true WHERE id=CAST(:id AS uuid)"), {"id": incident_id})
        s.execute(
            text(
                "INSERT INTO app.incident_events(id,incident_id,kind,detail,actor_id) VALUES(CAST(:id AS uuid),CAST(:incident AS uuid),'warning_issued',:detail,CAST(:actor AS uuid))"
            ),
            {"id": str(uuid7()), "incident": incident_id, "detail": f"Warning issued by {p.name}.", "actor": p.id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="incident.warning_issued",
            entity_type="incident",
            entity_id=incident_id,
            request_id=request.state.request_id,
            event_scope=f"event:{row['event_id']}",
        )
    return {"ok": True}


@router.post("/admin/incidents/{incident_id}/penalty")
def apply_penalty(incident_id: str, body: PenaltyIn, request: Request, p: Principal = Depends(require_admin)):
    incident_id = _require_uuid(incident_id, "incident_id")
    step_up_verified(request, p)
    reason = body.reason.strip()
    if (
        not body.confirm
        or not reason
        or not body.amount.is_finite()
        or body.amount != body.amount.quantize(Decimal("0.01"))
    ):
        raise ApiError("VALIDATION_ERROR")
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT i.*,e.tenant_id FROM app.incidents i JOIN app.events e ON e.id=i.event_id "
                    "WHERE i.id=CAST(:id AS uuid) AND e.tenant_id=CAST(:tid AS uuid) FOR UPDATE OF i"
                ),
                {"id": incident_id, "tid": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("NOT_FOUND")
        if row["penalty_applied"]:
            raise ApiError("IDEMPOTENCY_CONFLICT")
        if row["status"] != "confirmed":
            raise ApiError(
                "VALIDATION_ERROR", details={"status": "Incident must be confirmed before applying a penalty."}
            )
        if row["stage_id"] is None:
            raise ApiError("VALIDATION_ERROR", details={"stage_id": "Incident has no associated stage."})
        points = -abs(body.amount).quantize(Decimal("0.01"))
        add_ledger_entry(
            s,
            tenant_id=str(row["tenant_id"]),
            event_id=str(row["event_id"]),
            stage_id=str(row["stage_id"]),
            team_id=str(row["team_id"]),
            component="adjustment",
            kind="penalty",
            points=float(points),
            reason_code="MALPRACTICE",
            actor_id=p.id,
            note=reason,
            category="malpractice",
            incident_id=incident_id,
        )
        s.execute(
            text("UPDATE app.incidents SET penalty_applied=true,status='action_taken' WHERE id=CAST(:id AS uuid)"),
            {"id": incident_id},
        )
        s.execute(
            text(
                "INSERT INTO app.incident_events(id,incident_id,kind,detail,actor_id) VALUES(CAST(:id AS uuid),CAST(:incident AS uuid),'penalty_applied',:detail,CAST(:actor AS uuid))"
            ),
            {
                "id": str(uuid7()),
                "incident": incident_id,
                "detail": f"Penalty {abs(points)} applied by {p.name}. Reason: {reason}",
                "actor": p.id,
            },
        )
        # AUD-021: a penalty appended after publication must refresh the public
        # snapshot, exactly like manual_adjustment and resolve_dispute. The job
        # row is enqueued in the SAME transaction as the ledger append above, so
        # the worker can only run the refresh after the penalty commits; the
        # helper dedupes against a queued/running public refresh and never
        # touches snapshots for unpublished stages (returns False).
        refresh_queued = refresh_public_snapshot_if_published(s, str(row["stage_id"]))
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="malpractice.penalty_applied",
            entity_type="incident",
            entity_id=incident_id,
            request_id=request.state.request_id,
            details={
                "points": float(points),
                "reason": reason,
                "snapshot_refresh_queued": bool(refresh_queued),
            },
            event_scope=f"event:{row['event_id']}",
        )
    # PDF-Q9: always carry the boolean so operators can tell "no refresh
    # needed" (False) from "a public refresh is already queued/running"
    # (False) and "freshly queued" (True); absence was ambiguous.
    return {
        "ok": True,
        "penalty_points": float(points),
        "status": "action_taken",
        "snapshot_refresh_queued": bool(refresh_queued),
    }
