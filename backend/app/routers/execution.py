"""Execution control plane routes (v3.6 spec §10/§13) — participant app only
(REM-002 Wave 1 split).

Participant surface: bounded pre-defined command runner only (§10.0)  -  session
admission, short-lived session leases, allowlist view, ONE practice dispatch,
capped status/output, cancellation. The organizer surface (§15.5 health view,
toolchain profile registry, per-challenge allowlist registry, fallback
heartbeat, job cancel/requeue, judging receipt verification), the §13.3
step-up official-run signature (PR final R3, reviewer 2 F-1: organizer/admin
step-up operations belong on the staff app — it moved verbatim to
execution_admin.py) and the harness diagnostics live in
routers/execution_admin.py (staff app only; no privileged route may live in
this participant module).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..db import app_session
from ..deps import Principal, get_principal
from ..errors import ApiError
from ..execution import practice
from ..feature_flags import is_enabled as flag_enabled
from ..workspace_submissions import _member_context

router = APIRouter(tags=["execution"])


class SessionAdmitIn(BaseModel):
    workspace_id: str
    level_no: int = Field(ge=1, le=4)


class SessionLeaseIn(BaseModel):
    session_id: str


class PracticeRunIn(BaseModel):
    session_id: str
    challenge_version_id: str
    command_key: str = Field(min_length=1, max_length=64)
    lease_token: str = Field(min_length=20, max_length=4096)


def _uuid(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise ApiError("VALIDATION_ERROR", details={field: "Must be a valid UUID."}) from None


def _member(p: Principal) -> dict:
    with app_session() as s:
        return _member_context(s, p.id, p.tenant_id)


# --- participant: command contexts (§10.2) -----------------------------------------


@router.post("/execution/sessions", status_code=200)
def admit_session(body: SessionAdmitIn, p: Principal = Depends(get_principal)):
    if not flag_enabled("flag_execution_enabled"):
        raise ApiError("EXECUTION_DISABLED")
    with app_session() as s:
        member = _member_context(s, p.id, p.tenant_id)
        workspace_id = _uuid(body.workspace_id, "workspace_id")
        # REM-002 review L-5: the workspace row is locked FOR UPDATE so the
        # admission serializes against the submission fence (which locks
        # stage -> workspace row). The unlocked read used to let a session be
        # admitted for a workspace the fence froze a moment later — harmless
        # residue (downstream consumers re-check and fail closed), but a dead
        # row all the same. practice.admit_session re-reads the row inside
        # this same transaction, so the lock covers it. No lock-order cycle:
        # this path takes no other row lock.
        ws = (
            s.execute(
                text(
                    "SELECT team_id, event_id, level_no, auth_version, write_epoch, revision, status FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid) FOR UPDATE"
                ),
                {"w": workspace_id},
            )
            .mappings()
            .first()
        )
        if ws is None or str(ws["team_id"]) != str(member["team_id"]):
            raise ApiError("NOT_FOUND")
        if str(ws["status"]) != "open":
            raise ApiError("LEVEL_ALREADY_SUBMITTED", message="The workspace is frozen; command contexts are closed.")
        result = practice.admit_session(
            s,
            event_id=str(member["event_id"]),
            team_id=str(member["team_id"]),
            workspace_id=workspace_id,
            level_no=int(body.level_no),
            created_by=p.id,
            auth_version=int(ws["auth_version"]),
            write_epoch=int(ws["write_epoch"]),
            workspace_watermark=int(ws["revision"]),
        )
        row = s.execute(
            text(
                "SELECT session_id FROM app.execution_sessions WHERE team_id = CAST(:t AS uuid) "
                "AND state IN ('queued','active') ORDER BY created_at DESC LIMIT 1"
            ),
            {"t": str(member["team_id"])},
        ).first()
        session_id = str(row[0]) if row else None
    return {"session_id": session_id, **result}


@router.post("/execution/sessions/lease", status_code=200)
def session_lease(body: SessionLeaseIn, p: Principal = Depends(get_principal)):
    if not flag_enabled("flag_execution_enabled"):
        raise ApiError("EXECUTION_DISABLED")
    with app_session() as s:
        member = _member_context(s, p.id, p.tenant_id)
        token = practice.issue_session_lease(
            s,
            _uuid(body.session_id, "session_id"),
            user_id=p.id,
            team_id=str(member["team_id"]),
        )
    return {"lease_token": token, "ttl_s": practice.SESSION_LEASE_TTL_S}


@router.get("/execution/challenges/{challenge_version_id}/commands")
def challenge_commands(challenge_version_id: str, p: Principal = Depends(get_principal)):
    _member(p)
    with app_session() as s:
        commands = practice.list_challenge_commands(
            s, _uuid(challenge_version_id, "challenge_version_id"), enabled_only=True
        )
    return {"commands": commands}


@router.post("/execution/practice", status_code=202)
def run_practice_command(body: PracticeRunIn, p: Principal = Depends(get_principal)):
    """§10.0: validate session, team, level, lease, watermark, allowlist; ONE
    bounded command dispatched to the isolated fallback."""
    if not flag_enabled("flag_execution_enabled"):
        raise ApiError("EXECUTION_DISABLED")
    member = _member(p)
    with app_session() as s:
        claims = practice.decode_session_lease(body.lease_token)
        result = practice.queue_practice_command(
            s,
            actor_id=p.id,
            event_id=str(member["event_id"]),
            session_id=_uuid(body.session_id, "session_id"),
            challenge_version_id=_uuid(body.challenge_version_id, "challenge_version_id"),
            command_key=body.command_key,
            lease_claims=claims,
        )
    return result


@router.get("/execution/practice/{job_id}")
def practice_status(job_id: str, p: Principal = Depends(get_principal)):
    member = _member(p)
    with app_session() as s:
        return practice.practice_status(s, _uuid(job_id, "job_id"), team_id=str(member["team_id"]))


@router.post("/execution/practice/{job_id}/cancel", status_code=200)
def cancel_practice(job_id: str, p: Principal = Depends(get_principal)):
    if not flag_enabled("flag_execution_enabled"):
        raise ApiError("EXECUTION_DISABLED")
    member = _member(p)
    with app_session() as s:
        return practice.cancel_practice(s, _uuid(job_id, "job_id"), team_id=str(member["team_id"]), actor_id=p.id)
