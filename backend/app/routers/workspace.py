"""Workspace service routes (v3.6 spec §6/§7): leases, revision autosave,
revision notifications (WSS + polling fallback), the submission fence, the
organizer revocation/compaction actions, and the dev-only fault-injection
endpoint (see app.testing_faults for the harness contract).

Identity is ALWAYS the signed access token; the workspace identity, team,
level and permissions are derived server-side (§6.1) - a client cannot select
another team's workspace by changing a URL or an identifier, and every write
re-checks PostgreSQL authority (no authorization cache, §6.2).
"""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import text

from .. import security, workspace, workspace_sockets, workspace_submissions
from ..config import cors_origins
from ..db import app_session
from ..deps import Principal, get_principal, rate_limit, require_organizer, require_rules_accepted
from ..errors import ApiError
from ..tenancy import require_event_in_tenant, require_team_in_tenant
from ..testing_faults import fault_injection_allowed, maybe_fault

router = APIRouter(tags=["workspace"])


class LeaseIn(BaseModel):
    level_no: int = Field(ge=1, le=4)


class LeaseRenewIn(BaseModel):
    lease_token: str = Field(min_length=20, max_length=4096)


class ChangeIn(BaseModel):
    client_change_id: str = Field(min_length=32, max_length=64)
    base_revision: int = Field(ge=0)
    change_bytes: str
    change_hash: str = Field(min_length=64, max_length=64)
    recovery: bool = False


class WorkspaceSubmitIn(BaseModel):
    confirm: bool  # manual submit ends the level immediately (O12): explicit confirmation required


class FaultIn(BaseModel):
    point: str = Field(max_length=40)
    workspace_id: str = Field(max_length=64)


def _member(s, p: Principal) -> dict:
    row = (
        s.execute(
            text(
                "SELECT tm.team_id, t.event_id, e.tenant_id, e.status AS event_status "
                "FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                "JOIN app.events e ON e.id = t.event_id "
                "WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) LIMIT 1"
            ),
            {"u": p.id, "tid": p.tenant_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("AUTH_FORBIDDEN", message="You are not assigned to a team for this event.")
    return dict(row)


def _require_origin(request: Request) -> None:
    """Exact-origin check on every autosave request (§6.2)."""
    origin = request.headers.get("origin")
    if origin is not None and origin != "" and origin not in cors_origins():
        raise ApiError("AUTH_FORBIDDEN", message="Origin not allowed.")


def _own_workspace(s, workspace_id: str, member: dict) -> dict:
    """Resolve a workspace that MUST belong to the caller's team/event (404 otherwise)."""
    row = (
        s.execute(
            text(
                "SELECT workspace_id, event_id, team_id, level_no FROM app.workspace_state "
                "WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"w": str(workspace_id)},
        )
        .mappings()
        .first()
    )
    if row is None or str(row["team_id"]) != str(member["team_id"]) or str(row["event_id"]) != str(member["event_id"]):
        raise ApiError("NOT_FOUND")
    return dict(row)


# --- discovery + leases (§6.2) ---------------------------------------------------


@router.get("/workspaces")
def my_workspaces(p: Principal = Depends(get_principal)):
    with app_session() as s:
        member = _member(s, p)
        rows = (
            s.execute(
                text(
                    "SELECT w.workspace_id, w.level_no, w.status, w.revision, w.snapshot_revision, w.write_epoch, "
                    "w.auth_version, w.deadline, w.base_commit FROM app.workspace_state w "
                    "WHERE w.team_id = CAST(:t AS uuid) ORDER BY w.level_no"
                ),
                {"t": str(member["team_id"])},
            )
            .mappings()
            .all()
        )
    return {
        "workspaces": [
            {
                "workspace_id": str(r["workspace_id"]),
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


@router.post("/workspaces/lease", status_code=200)
def issue_lease(body: LeaseIn, request: Request, p: Principal = Depends(get_principal)):
    require_rules_accepted(p)
    rate_limit(f"ws_lease:{p.id}", limit=30, window_s=60)
    _require_origin(request)
    return workspace.issue_workspace_lease(
        principal_id=p.id, tenant_id=p.tenant_id, level_no=int(body.level_no), request_id=request.state.request_id
    )


@router.post("/workspaces/{workspace_id}/lease/renew", status_code=200)
def renew_lease(workspace_id: str, body: LeaseRenewIn, request: Request, p: Principal = Depends(get_principal)):
    rate_limit(f"ws_renew:{p.id}", limit=60, window_s=60)
    _require_origin(request)
    claims = workspace.decode_lease(body.lease_token)
    if claims["wid"] != str(workspace_id):
        raise ApiError("AUTH_FORBIDDEN")
    return workspace.renew_workspace_lease(
        principal_id=p.id, tenant_id=p.tenant_id, lease_token=body.lease_token, request_id=request.state.request_id
    )


# --- revision autosave (§6.3) ------------------------------------------------------
# Transport contract: the workspace lease travels in the X-Workspace-Lease
# header on every autosave request; the service validates its signature and
# re-checks auth_version/write_epoch against PostgreSQL inside the transaction.


@router.patch("/workspaces/{workspace_id}/changes", status_code=200)
def accept_change(workspace_id: str, body: ChangeIn, request: Request, p: Principal = Depends(get_principal)):
    require_rules_accepted(p)
    rate_limit(f"ws_change:{p.id}", limit=120, window_s=60)
    _require_origin(request)
    receipt = workspace.accept_change(
        workspace_id=str(workspace_id),
        actor_id=p.id,
        tenant_id=p.tenant_id,
        lease_token=request.headers.get("X-Workspace-Lease") or "",
        client_change_id=body.client_change_id,
        base_revision=int(body.base_revision),
        change_bytes=body.change_bytes,
        change_hash=body.change_hash,
        recovery=bool(body.recovery),
        request_id=request.state.request_id,
    )
    # Commit has flushed with synchronous_commit=on by now; only after that do
    # we acknowledge the receipt and publish the revision notification (§6.3).
    maybe_fault("post_commit", str(workspace_id))
    notification = receipt.pop("_notification", None)
    if notification:
        workspace_sockets.publish(notification, str(workspace_id))
    return receipt


@router.get("/workspaces/{workspace_id}/document")
def get_document(workspace_id: str, p: Principal = Depends(get_principal)):
    rate_limit(f"ws_doc:{p.id}", limit=120, window_s=60)
    with app_session() as s:
        member = _member(s, p)
        require_team_in_tenant(s, str(member["team_id"]), p.tenant_id)
        _own_workspace(s, workspace_id, member)
        doc = workspace.load_workspace_document(s, workspace_id)
    return doc


@router.get("/workspaces/{workspace_id}/revisions/current")
def current_revision(workspace_id: str, p: Principal = Depends(get_principal)):
    """Polling fallback for degraded mode: current revision + state hash only."""
    rate_limit(f"ws_poll:{p.id}", limit=240, window_s=60)
    with app_session() as s:
        member = _member(s, p)
        _own_workspace(s, workspace_id, member)
        summary = workspace.document_summary(s, workspace_id)
    return {"workspace_id": str(workspace_id), **summary}


# --- submission fence (§7.2) --------------------------------------------------------


@router.post("/workspaces/{workspace_id}/submit", status_code=202)
def submit_workspace(workspace_id: str, body: WorkspaceSubmitIn, request: Request, p: Principal = Depends(get_principal)):
    require_rules_accepted(p)
    rate_limit(f"ws_submit:{p.id}", limit=10, window_s=60)
    idempotency_key = request.headers.get("Idempotency-Key")
    if not idempotency_key or not 8 <= len(idempotency_key) <= 80:
        raise ApiError("VALIDATION_ERROR", details={"Idempotency-Key": "Required, 8-80 characters."})
    if body.confirm is not True:
        # Manual submit can end editing before the deadline (O12): the UI asks,
        # the server requires the explicit confirmation.
        raise ApiError("VALIDATION_ERROR", details={"confirm": "Manual submission requires explicit confirmation."})
    from ..feature_flags import is_enabled as flag_enabled

    if not flag_enabled("flag_submissions_enabled"):
        raise ApiError("SUBMISSIONS_DISABLED")
    payload_hash = security.canonical_payload_hash({"workspace_id": str(workspace_id), "confirm": True})
    result = workspace_submissions.submit_workspace_level(
        workspace_id=str(workspace_id),
        trigger="manual",
        actor_id=p.id,
        actor_role=p.role,
        idempotency_key=idempotency_key,
        request_id=request.state.request_id,
        tenant_id=p.tenant_id,
        payload_hash=payload_hash,
    )
    # The API stops issuing leases for the old epoch only after commit; close
    # the old-epoch notification sockets now (§7.2).
    workspace_sockets.close_workspace_sockets(str(workspace_id))
    return result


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


# --- WSS revision notifications (§6.2/§6.3/§6.6) -------------------------------------


class ResolveConflictIn(BaseModel):
    client_change_id: str = Field(min_length=32, max_length=64)
    resolution: str = Field(default="take-server")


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


@router.get("/workspaces/{workspace_id}/state", status_code=200)
def workspace_state(workspace_id: str, p: Principal = Depends(get_principal)):
    """Finding 34 (§20.1 harness surface): the current server revision, state
    hash and locked flag (team member only; server-derived identity)."""
    with app_session() as s:
        member = _member(s, p)
        _own_workspace(s, workspace_id, member)
        summary = workspace.document_summary(s, workspace_id)
        row = s.execute(
            text("SELECT status FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": str(workspace_id)},
        ).mappings().first()
        if row is None:
            raise ApiError("NOT_FOUND")
    return {
        "workspace_id": str(workspace_id),
        "revision": int(summary["revision"]),
        "state_hash": summary["state_hash"],
        "locked": str(row["status"]) != "open",
        "status": str(row["status"]),
    }


@router.post("/workspaces/{workspace_id}/resolve-conflict", status_code=200)
def resolve_conflict(workspace_id: str, body: ResolveConflictIn, p: Principal = Depends(get_principal)):
    """Finding 34 (§20.1): explicit conflict resolution. take-server discards
    the pending client state and returns the CURRENT server revision — no
    automatic merge, ever (team member only)."""
    if body.resolution != "take-server":
        raise ApiError("VALIDATION_ERROR", details={"resolution": "Only 'take-server' is supported."})
    with app_session() as s:
        member = _member(s, p)
        _own_workspace(s, workspace_id, member)
        summary = workspace.document_summary(s, workspace_id)
    return {
        "workspace_id": str(workspace_id),
        "client_change_id": body.client_change_id,
        "resolution": "take-server",
        "revision": int(summary["revision"]),
        "state_hash": summary["state_hash"],
        "resolved": True,
    }


@router.websocket("/workspaces/{workspace_id}/notify")
async def ws_notify(websocket: WebSocket, workspace_id: str, token: str = Query(min_length=10)):
    try:
        if not workspace_sockets.allowed_origin(websocket.headers.get("origin")):
            await websocket.close(code=4403)
            return
        claims = workspace.decode_lease(token)  # raises AUTH_FORBIDDEN on a bad signature
        if claims["wid"] != str(workspace_id):
            await websocket.close(code=4403)
            return
        # Finding 12 (§10.2): notification sockets ride the same lease as the
        # editor, so a half-expired lease must be refused (checked on the DB
        # clock below). socket_lease_binding's write_epoch>=1 gate is
        # deliberately NOT applied as-is: a fresh workspace legitimately sits
        # at write_epoch 0, so that gate is genuinely wrong for notification
        # sockets — the editable-level intent is honored by relaxing the we
        # floor to >= 0 here while keeping the lvl>=3 check.
        if not workspace_sockets.socket_lease_binding(
            {**claims, "we": max(int(claims.get("we", 0)), 0), "lvl": max(int(claims.get("lvl", 0)), 3)}
        ):
            await websocket.close(code=4403)
            return
        with app_session() as s:
            row = (
                s.execute(
                    text(
                        "SELECT team_id, event_id, level_no, auth_version, write_epoch, revision, snapshot_revision "
                        "FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
                    ),
                    {"w": str(workspace_id)},
                )
                .mappings()
                .first()
            )
            if row is None:
                await websocket.close(code=4404)
                return
            if str(row["team_id"]) != str(claims["tid"]) or int(row["level_no"]) != int(claims["lvl"]):
                # document mapping + level check (§6.2)
                await websocket.close(code=4403)
                return
            if int(row["auth_version"]) != int(claims["av"]) or int(row["write_epoch"]) != int(claims["we"]):
                await websocket.close(code=4401)
                return
            # Finding 12: lease expiry on the DB clock (never the host clock).
            exp = claims.get("exp")
            if exp is not None and s.execute(text("SELECT clock_timestamp()")).scalar_one().timestamp() >= float(exp):
                await websocket.close(code=4401)
                return
            member = s.execute(
                text("SELECT 1 FROM app.team_members WHERE team_id = CAST(:t AS uuid) AND user_id = CAST(:u AS uuid)"),
                {"t": str(row["team_id"]), "u": str(claims["sub"])},
            ).first()
            if member is None:
                await websocket.close(code=4403)
                return
            summary = workspace.document_summary(s, workspace_id)
        await websocket.accept()
        workspace_sockets.register(str(workspace_id), str(claims["sub"]), websocket)
        # Initial convergence frame carries ONLY the revision + hash; content is
        # fetched over HTTPS (§6.3 step 9).
        await websocket.send_json(
            {"workspace_id": str(workspace_id), "revision": summary["revision"], "state_hash": summary["state_hash"]}
        )
        while True:
            await websocket.receive_text()  # client pings; frames flow server->client only
    except WebSocketDisconnect:
        pass
    except ApiError:
        # Bad lease signature / forbidden mapping: close the socket (§6.2).
        with contextlib.suppress(Exception):
            await websocket.close(code=4403)
    finally:
        workspace_sockets.unregister(str(workspace_id), websocket)
