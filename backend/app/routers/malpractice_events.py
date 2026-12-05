"""Participant malpractice telemetry ingest (participant app only) — REM-002
Wave 1 split (plan-review B2 / DECISIONS D-002).

``POST /v1/malpractice/events`` moved verbatim from
``routers/admin_malpractice.py`` (same path, dependency, handler body). The
organizer incident workflow (the 7 ``/admin/*`` routes) stays in
``routers/admin_malpractice.py`` for the staff app; this router must only be
mounted in the participant app.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..audit import audit_write
from ..db import app_session, db_now, uuid7
from ..deps import Principal, get_principal, rate_limit
from ..errors import ApiError

router = APIRouter(tags=["malpractice"])


class TelemetryIn(BaseModel):
    type: str = Field(
        pattern="^(clipboard_copy|clipboard_paste|ctrl_c|ctrl_v|ctrl_shift_i|repeated_suspicious_activity|admin_warning|other)$"
    )
    detail: str = Field(default="", max_length=1000)
    occurred_at: datetime | None = None
    metadata: dict = Field(default_factory=dict)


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
