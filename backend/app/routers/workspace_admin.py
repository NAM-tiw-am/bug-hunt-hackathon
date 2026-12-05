"""Organizer/admin workspace routes (staff app only) — REM-002 Wave 1 split.

Moved verbatim from ``routers/workspace.py`` (same path strings, decorators,
dependencies, status codes and handler bodies): the organizer
revocation/compaction actions (§6.2/§6.5) and every ``/testing/*`` harness
route (§20.1 durability drills, incl. the dev-gated ones — plan-review B1 /
DECISIONS D-002: all ``/v1/testing/*`` paths are staff-owned). The participant
workspace surface (leases, autosave, submissions, notifications) stays in
``routers/workspace.py``; this router must only be mounted in the staff app.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from .. import workspace
from ..db import app_session
from ..deps import Principal, get_principal, require_organizer
from ..errors import ApiError
from ..tenancy import require_event_in_tenant
from ..testing_faults import fault_injection_allowed
from .workspace import _member

router = APIRouter(tags=["workspace"])


class FaultIn(BaseModel):
    point: str = Field(max_length=40)
    workspace_id: str = Field(max_length=64)


# --- organizer actions: revocation (§6.2) + compaction (§6.5) ------------------------


@router.post("/admin/workspaces/{workspace_id}/revoke", status_code=200)
def revoke_access(workspace_id: str, request: Request, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        ws = s.execute(
            text("SELECT event_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": str(workspace_id)},
        ).first()
        if ws is None:
            raise ApiError("NOT_FOUND")
        require_event_in_tenant(s, str(ws[0]), p.tenant_id)
    result = workspace.revoke_workspace_access(
        workspace_id=str(workspace_id),
        actor_id=p.id,
        actor_role=p.role,
        request_id=request.state.request_id,
    )
    return result


@router.post("/admin/workspaces/{workspace_id}/compact", status_code=200)
def compact_workspace(workspace_id: str, request: Request, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        ws = s.execute(
            text("SELECT event_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": str(workspace_id)},
        ).first()
        if ws is None:
            raise ApiError("NOT_FOUND")
        require_event_in_tenant(s, str(ws[0]), p.tenant_id)
    return workspace.compact_workspace(
        workspace_id=str(workspace_id),
        actor_id=p.id,
        actor_role=p.role,
        request_id=request.state.request_id,
    )


@router.get("/admin/workspaces")
def admin_workspaces(p: Principal = Depends(require_organizer)):
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT w.workspace_id, w.event_id, w.team_id, w.level_no, w.status, w.revision, "
                    "w.snapshot_revision, w.write_epoch, w.auth_version, w.deadline, w.base_commit "
                    "FROM app.workspace_state w JOIN app.events e ON e.id = w.event_id "
                    "WHERE e.tenant_id = CAST(:t AS uuid) ORDER BY w.created_at LIMIT 200"
                ),
                {"t": p.tenant_id},
            )
            .mappings()
            .all()
        )
    return {
        "workspaces": [
            {
                "workspace_id": str(r["workspace_id"]),
                "event_id": str(r["event_id"]),
                "team_id": str(r["team_id"]),
                "level_no": int(r["level_no"]),
                "status": r["status"],
                "revision": int(r["revision"]),
                "snapshot_revision": int(r["snapshot_revision"]),
                "write_epoch": int(r["write_epoch"]),
                "auth_version": int(r["auth_version"]),
                "deadline": r["deadline"].isoformat() if r["deadline"] else None,
                "base_commit": r["base_commit"],
            }
            for r in rows
        ]
    }


# --- development-only fault injection (durability harness, §20) ----------------------
# See app/testing_faults.py: one-shot faults, os._exit(70) kills at commit
# boundaries. Impossible to enable unless settings.allow_fault_injection is
# True AND environment != production; 403 otherwise; default OFF.


@router.post("/testing/faults", status_code=200)
def arm_fault(body: FaultIn, p: Principal = Depends(require_organizer)):
    if not fault_injection_allowed():
        raise ApiError("AUTH_FORBIDDEN", message="Fault injection is disabled.")
    from ..testing_faults import arm_fault as arm

    arm(body.point, body.workspace_id)
    return {"armed": True, "point": body.point, "workspace_id": body.workspace_id}


@router.get("/testing/health", status_code=200)
def testing_health(p: Principal = Depends(get_principal)):
    """Finding 34 (§20.1 durability harness probe/reconnect). Double-gated
    like testing_faults: allow_fault_injection AND non-production."""
    if not fault_injection_allowed():
        raise ApiError("AUTH_FORBIDDEN")
    return {"status": "ok"}


@router.get("/testing/append-counts", status_code=200)
def testing_append_counts(workspace_id: str = Query(min_length=32), p: Principal = Depends(get_principal)):
    """Finding 34 (§20.1 harness audit): one append per accepted
    client_change_id -> {"counts": {client_change_id: revision_count}}."""
    if not fault_injection_allowed():
        raise ApiError("AUTH_FORBIDDEN")
    with app_session() as s:
        rows = s.execute(
            text(
                "SELECT client_change_id, count(*) FROM app.workspace_revisions "
                "WHERE workspace_id = CAST(:w AS uuid) GROUP BY client_change_id ORDER BY client_change_id"
            ),
            {"w": workspace_id},
        ).all()
    return {"counts": {str(r[0]): int(r[1]) for r in rows}}


# --- §20.1 harness endpoints (same double gate as /v1/testing/faults) -----------
# Contracts shared with scripts/architecture/durability_kill.py + wifi_rehearsal.py:
#   POST /v1/testing/lease            {"workspace_id", "ttl_s"} -> {"lease_token", ...}
#   POST /v1/testing/revoke-membership {"workspace_id", "principal"} -> 200
#   POST /v1/testing/compaction        {"workspace_id", "boundary_revision"} -> {"committed": bool}
#   GET  /v1/testing/compaction/status -> {"open_level": bool}
# All four 403 unless settings.allow_fault_injection is True AND environment
# != production (default OFF, dev-only drill surface), like every /testing/* route.


class TestingLeaseIn(BaseModel):
    workspace_id: str = Field(max_length=64)
    ttl_s: float = Field(default=120.0, gt=0, le=3600)
    # PR #71 review F2 (split-world drill contract): organizer/admin callers
    # mint the lease ON BEHALF OF the named workspace team member (a user
    # id) — the harness's autosave legs run as that participant, and a lease
    # bound to the organizer's own id would be rejected by the change routes'
    # lease-subject check. Participant callers (in-process harness runs) omit
    # it and the lease is minted for themselves, exactly as before.
    principal: str = Field(default="", max_length=64)


class TestingRevokeIn(BaseModel):
    workspace_id: str = Field(max_length=64)
    principal: str = Field(default="", max_length=64)


class TestingCompactionIn(BaseModel):
    workspace_id: str = Field(max_length=64)
    boundary_revision: int = Field(ge=0)


def _testing_gate() -> None:
    if not fault_injection_allowed():
        raise ApiError("AUTH_FORBIDDEN", message="Testing endpoints are disabled.")


def _uuid(value: str, field: str) -> str:
    """Stable 422 envelope for a non-UUID path/body id (same contract as the
    execution router): a malformed id must never reach CAST(... AS uuid)."""
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise ApiError("VALIDATION_ERROR", details={field: "Must be a valid UUID."}) from None


def _testing_own_workspace(s, workspace_id: str, p: Principal) -> dict:
    """Workspace row for the drill endpoints, resolved from the caller's
    signed session: participants reach only their own team's workspace;
    organizer/admin drills reach any workspace inside their tenant (the same
    tenancy rule as the admin revoke/compact routes)."""
    workspace_id = _uuid(workspace_id, "workspace_id")
    row = (
        s.execute(
            text(
                "SELECT workspace_id, event_id, team_id, level_no, status, auth_version, write_epoch, deadline "
                "FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"w": str(workspace_id)},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("NOT_FOUND")
    ws = dict(row)
    if p.role in ("organizer", "admin"):
        require_event_in_tenant(s, str(ws["event_id"]), p.tenant_id)
        return ws
    member = _member(s, p)
    if str(ws["team_id"]) != str(member["team_id"]) or str(ws["event_id"]) != str(member["event_id"]):
        raise ApiError("NOT_FOUND")
    return ws


@router.post("/testing/lease", status_code=200)
def testing_lease(body: TestingLeaseIn, request: Request, p: Principal = Depends(get_principal)):
    """§20.1/§17.2 drill lease: mints a REAL workspace lease for the caller's
    own team workspace with the drill-controlled TTL (the stale-lease scenario
    arms ttl_s=0.5 and expects the next change to be rejected).

    PR #71 review F2: /v1/testing/* lives on the STAFF app only, and a
    participant token can no longer authenticate there (per-portal key
    chains), so the documented ORGANIZER-driven contract (see the module
    contracts block above) becomes the real one: an organizer/admin caller
    names the workspace team member (``principal``, a user id) the lease is
    minted for — the durability harness drives the autosave legs as that
    participant, and the lease subject must match the change caller. A
    participant caller (in-process harness/tests) keeps minting for
    themselves when ``principal`` is empty."""
    _testing_gate()
    from datetime import timedelta

    with app_session() as s:
        ws = _testing_own_workspace(s, body.workspace_id, p)
        if ws["status"] != "open":
            raise ApiError("LEVEL_ALREADY_SUBMITTED", message="This level is closed; the workspace is fenced.")
        if p.role in ("organizer", "admin"):
            # On-behalf-of minting: the named principal must be a member of the
            # workspace's team (a lease for anyone else would be dead weight —
            # and one for a foreign team would be an escalation).
            principal_id = _uuid(body.principal, "principal") if body.principal else ""
            if not principal_id:
                raise ApiError(
                    "VALIDATION_ERROR",
                    details={
                        "principal": "Required for organizer/admin callers: the workspace team member the lease is minted for."
                    },
                )
            member = s.execute(
                text(
                    "SELECT tm.user_id FROM app.team_members tm "
                    "WHERE tm.team_id = CAST(:t AS uuid) AND tm.user_id = CAST(:u AS uuid) LIMIT 1"
                ),
                {"t": str(ws["team_id"]), "u": principal_id},
            ).first()
            if member is None:
                raise ApiError("VALIDATION_ERROR", details={"principal": "Not a member of the workspace's team."})
            lease_user_id = principal_id
        else:
            # Participant caller (in-process harness): mint for the caller.
            lease_user_id = p.id
        now = s.execute(text("SELECT clock_timestamp()")).scalar_one()
        expires = now + timedelta(seconds=float(body.ttl_s))
        token = workspace.sign_lease(
            user_id=lease_user_id,
            event_id=str(ws["event_id"]),
            team_id=str(ws["team_id"]),
            workspace_id=str(ws["workspace_id"]),
            level_no=int(ws["level_no"]),
            auth_version=int(ws["auth_version"]),
            write_epoch=int(ws["write_epoch"]),
            permissions=["read", "write"],
            issued_at=now,
            expires_at=expires,
            write_until=ws["deadline"],
        )
    return {
        "lease_token": token,
        "workspace_id": str(ws["workspace_id"]),
        "expires_at": expires.isoformat(),
        "write_epoch": int(ws["write_epoch"]),
        "auth_version": int(ws["auth_version"]),
        "ttl_s": float(body.ttl_s),
        "principal": str(lease_user_id),
    }


@router.post("/testing/revoke-membership", status_code=200)
def testing_revoke_membership(body: TestingRevokeIn, request: Request, p: Principal = Depends(require_organizer)):
    """§17.2 drill: revoke membership on the caller's tenant workspace (bumps
    auth_version under the per-workspace mutex and closes notification
    sockets); the next change must be rejected with a stale-lease error."""
    _testing_gate()
    with app_session() as s:
        _testing_own_workspace(s, body.workspace_id, p)
    result = workspace.revoke_workspace_access(
        workspace_id=str(body.workspace_id),
        actor_id=p.id,
        actor_role=p.role,
        request_id=request.state.request_id,
        target_user_id=body.principal or None,
    )
    return {**result, "revoked": True, "principal": body.principal}


@router.get("/testing/compaction/status", status_code=200)
def testing_compaction_status(p: Principal = Depends(require_organizer)):
    """§20.1 compaction drill precondition: an OPEN level exists -> the
    post-event compaction drill must be refused (post-event only)."""
    _testing_gate()
    with app_session() as s:
        row = s.execute(
            text(
                "SELECT count(*) FROM app.workspace_state w JOIN app.stages st "
                "ON st.event_id = w.event_id AND st.kind = 'level' AND st.ordinal = w.level_no "
                "WHERE w.status = 'open' AND st.status IN ('armed', 'active')"
            )
        ).scalar_one()
    return {"open_level": int(row) > 0}


@router.post("/testing/compaction", status_code=200)
def testing_compaction(body: TestingCompactionIn, request: Request, p: Principal = Depends(require_organizer)):
    """§20.1 post-event compaction drill driver: runs the §6.5 compaction
    service for the caller's tenant workspace at the requested boundary. The
    compaction flag chain (runtime flag + environment ceiling + released stage)
    is enforced by workspace.compact_workspace itself."""
    _testing_gate()
    with app_session() as s:
        ws = _testing_own_workspace(s, body.workspace_id, p)
        summary = workspace.document_summary(s, str(ws["workspace_id"]))
        if int(body.boundary_revision) != int(summary["revision"]):
            raise ApiError(
                "VALIDATION_ERROR",
                details={"boundary_revision": f"current revision is {summary['revision']}; re-read the state first."},
            )
    result = workspace.compact_workspace(
        workspace_id=str(body.workspace_id),
        actor_id=p.id,
        actor_role=p.role,
        request_id=request.state.request_id,
    )
    return {
        "workspace_id": str(body.workspace_id),
        "committed": True,
        "compacted": bool(result.get("compacted")),
        "snapshot_revision": result.get("snapshot_revision"),
        "state_hash": result.get("state_hash"),
    }
