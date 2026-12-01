"""Execution control plane routes (v3.6 spec §10/§12/§13/§15.5).

Participant surface: bounded pre-defined command runner only (§10.0)  -  session
admission, short-lived session leases, allowlist view, ONE practice dispatch,
capped status/output, cancellation. Organizer surface: §15.5 health view,
toolchain profile registry, per-challenge allowlist registry, fallback
heartbeat for drills. Testing surface (harness contract, same double gate as
app.testing_faults): GET /v1/testing/official-jobs + GET /v1/testing/queue-state.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..audit import audit_write
from ..config import settings
from ..db import app_session, db_now
from ..deps import Principal, get_principal, require_organizer, step_up_verified
from ..errors import ApiError
from ..execution import control, judging, practice
from ..execution import health as exec_health
from ..feature_flags import is_enabled as flag_enabled
from ..testing_faults import fault_injection_allowed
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


class CommandRegistryIn(BaseModel):
    command_key: str = Field(min_length=1, max_length=64)
    command_template: str = Field(min_length=1, max_length=500)
    display_name: str = Field(default="", max_length=120)
    toolchain_profile_id: str | None = None
    cwd: str = Field(default="/", max_length=200)
    enabled: bool = True


class ToolchainProfileIn(BaseModel):
    toolchain_id: str = Field(min_length=1, max_length=80)
    base_image_digest: str | None = Field(default=None, max_length=200)
    digest_verified: bool | None = None
    command_template: str | None = Field(default=None, max_length=500)
    env_allowlist: list[str] = Field(default_factory=list, max_length=32)
    wall_limit_official_s: int | None = Field(default=None, ge=1, le=3600)
    wall_limit_practice_s: int | None = Field(default=None, ge=1, le=3600)


class ProfileStatusIn(BaseModel):
    status: str = Field(pattern="^(ready|draft|quarantined)$")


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
        ws = (
            s.execute(
                text(
                    "SELECT team_id, event_id, level_no, auth_version, write_epoch, revision, status FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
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


class JobCancelIn(BaseModel):
    reason: str = Field(default="organizer_cancel", max_length=120)


# --- organizer surfaces (§12.3 / §15.5) ---------------------------------------------


@router.post("/execution/submissions/{submission_id}/official-run-signature", status_code=200)
def official_run_signature(submission_id: str, request: Request, p: Principal = Depends(step_up_verified)):
    """§13.3 (finding: official-run signature route): the organizer/admin
    signature that releases feedback. ``judging.sign_official_run`` enforces
    BOTH accepted passes and the finalized runtime verdict; the signature is
    audited like every organizer transition.

    Security invariants: the reviewer identity is ALWAYS the authenticated
    principal (never a client-supplied field), the route sits behind the same
    step-up gate as the release-results transition, the submission is scoped
    to the principal's tenant (foreign-tenant submissions read as 404), and
    the audit row carries the real middleware request id."""
    sid = _uuid(submission_id, "submission_id")
    with app_session() as s:
        # REM-001 tenant scope: join the submission to its event and keep only
        # rows whose event belongs to the organizer's tenant; anything else is
        # a non-enumerating 404.
        row = s.execute(
            text(
                "SELECT s.event_id FROM app.submissions s JOIN app.events e ON e.id = s.event_id "
                "WHERE s.id = CAST(:s AS uuid) AND e.tenant_id = CAST(:t AS uuid)"
            ),
            {"s": sid, "t": p.tenant_id},
        ).first()
        if row is None:
            raise ApiError("NOT_FOUND")
        event_id = row[0]
        result = judging.sign_official_run(s, sid, reviewer_id=p.id)
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="judging.official_run_signed",
            entity_type="submission",
            entity_id=sid,
            request_id=request.state.request_id,
            details={"reviewer_id": p.id, "feedback_released": True},
            event_scope=f"event:{event_id}" if event_id else None,
        )
    return result


@router.post("/execution/jobs/{job_id}/cancel", status_code=200)
def cancel_execution_job(job_id: str, body: JobCancelIn | None = None, p: Principal = Depends(require_organizer)):
    """Organizer cancellation (finding: cancellation route). A queued/held job
    is marked ``cancelled`` immediately. An in-flight attempt is NOT killed
    in-process: its lease is revoked, so cancellation for running attempts is
    logically enforced via stale-result rejection - any late result records
    ``stale`` and can never overwrite an accepted one (§12.5/§12.6)."""
    with app_session() as s:
        return control.cancel_job(
            s, _uuid(job_id, "job_id"), actor_id=p.id, reason=body.reason if body else "organizer_cancel"
        )


@router.post("/admin/execution/jobs/{job_id}/requeue", status_code=200)
def requeue_execution_job(job_id: str, p: Principal = Depends(require_organizer)):
    """Finding 27 (backend half): organizer requeue of a stalled job
    (failed/stale/cancelled/needs_review -> queued, audited)."""
    with app_session() as s:
        return control.requeue_job(s, _uuid(job_id, "job_id"), actor_id=p.id, reason="organizer_requeue")


@router.get("/admin/execution/health")
def execution_health_view(p: Principal = Depends(require_organizer)):
    with app_session() as s:
        return exec_health.execution_health(s)


@router.get("/admin/execution/toolchains")
def list_toolchains(p: Principal = Depends(require_organizer)):
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT toolchain_profile_id, toolchain_id, architecture, base_image_digest, "
                    "base_image_digest_verified, command_template, wall_limit_official_s, wall_limit_practice_s, "
                    "status, config_digest FROM app.toolchain_profiles ORDER BY toolchain_profile_id"
                )
            )
            .mappings()
            .all()
        )
    return {
        "toolchains": [
            {
                "toolchain_profile_id": r["toolchain_profile_id"],
                "toolchain_id": r["toolchain_id"],
                "architecture": r["architecture"],
                "base_image_digest": r["base_image_digest"],
                "base_image_digest_verified": bool(r["base_image_digest_verified"]),
                "command_template": r["command_template"],
                "wall_limit_official_s": int(r["wall_limit_official_s"]),
                "wall_limit_practice_s": int(r["wall_limit_practice_s"]),
                "status": r["status"],
                "config_digest": r["config_digest"],
                "pre_staging_input": r["base_image_digest"] is None,
            }
            for r in rows
        ]
    }


@router.post("/admin/execution/toolchains/{toolchain_profile_id}")
def upsert_toolchain(toolchain_profile_id: str, body: ToolchainProfileIn, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        result = control.record_toolchain_profile(
            s,
            toolchain_profile_id=toolchain_profile_id,
            toolchain_id=body.toolchain_id,
            base_image_digest=body.base_image_digest,
            digest_verified=body.digest_verified,
            command_template=body.command_template,
            env_allowlist=body.env_allowlist,
            wall_limit_official_s=body.wall_limit_official_s,
            wall_limit_practice_s=body.wall_limit_practice_s,
        )
    return result


@router.post("/admin/execution/toolchains/{toolchain_profile_id}/status")
def profile_status(toolchain_profile_id: str, body: ProfileStatusIn, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        return control.set_profile_status(s, toolchain_profile_id, body.status)


@router.post("/admin/execution/challenges/{challenge_version_id}/commands")
def register_command(challenge_version_id: str, body: CommandRegistryIn, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        result = practice.register_challenge_command(
            s,
            challenge_version_id=_uuid(challenge_version_id, "challenge_version_id"),
            command_key=body.command_key,
            command_template=body.command_template,
            display_name=body.display_name,
            toolchain_profile_id=body.toolchain_profile_id,
            cwd=body.cwd,
            created_by=p.id,
            enabled=body.enabled,
        )
    return result


@router.get("/admin/execution/challenges/{challenge_version_id}/commands")
def list_registered_commands(challenge_version_id: str, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        return {"commands": practice.list_challenge_commands(s, _uuid(challenge_version_id, "challenge_version_id"))}


@router.post("/admin/execution/fallback/heartbeat", status_code=200)
def fallback_heartbeat(p: Principal = Depends(require_organizer)):
    """The isolated fallback VM runner's heartbeat (§13.2). Exposed for drills
    and the runner agent; two missed 10 s heartbeats mark capacity unavailable."""
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
    return {"heartbeat": "recorded", "interval_s": settings.execution_heartbeat_interval_s}


# --- harness testing endpoints (same double gate as app.testing_faults) -------------
#
# Contract shared with the evidence harnesses (§17):
#   GET /v1/testing/official-jobs ->
#     {"jobs": [{"id": <job_id>, "submission_id": ..., "pass_label": ...,
#                "status": ..., "attempts": [{"attempt_number", "dispatched_at",
#                "accepted_at", "result_status", "exit_code"}],
#                "verdict": {...}|null}]}
#   GET /v1/testing/queue-state ->
#     {"capacity": {...}, "queue": {...}, "fallback_slot": ..., "drain": {...}}
#
# Both 403 unless settings.allow_fault_injection is True AND
# environment != production (default OFF, dev-only diagnostic surface).


def _testing_gate() -> None:
    if not fault_injection_allowed():
        raise ApiError("AUTH_FORBIDDEN", message="Testing endpoints are disabled.")


@router.get("/testing/official-jobs")
def testing_official_jobs(p: Principal = Depends(require_organizer)):
    _testing_gate()
    with app_session() as s:
        jobs = (
            s.execute(
                text(
                    "SELECT j.job_id, j.submission_id, j.pass_label, j.status, j.attempt_count, j.created_at, "
                    "j.artifact_digest, v.verdict, v.agreement, v.points, v.feedback_released "
                    "FROM app.execution_jobs j "
                    "LEFT JOIN app.judging_verdicts v ON v.submission_id = j.submission_id "
                    "WHERE j.task_type = 'official_deterministic' ORDER BY j.created_at"
                )
            )
            .mappings()
            .all()
        )
        out = []
        for job in jobs:
            attempts = (
                s.execute(
                    text(
                        "SELECT l.attempt_number, l.created_at AS dispatched_at, r.accepted_at, r.status AS result_status, r.exit_code "
                        "FROM app.execution_leases l LEFT JOIN app.execution_results r "
                        "ON r.job_id = l.job_id AND r.attempt_number = l.attempt_number "
                        "WHERE l.job_id = CAST(:j AS uuid) ORDER BY l.attempt_number"
                    ),
                    {"j": str(job["job_id"])},
                )
                .mappings()
                .all()
            )
            out.append(
                {
                    "id": str(job["job_id"]),
                    "submission_id": str(job["submission_id"]) if job["submission_id"] else None,
                    "pass_label": job["pass_label"],
                    "status": job["status"],
                    "artifact_digest": job["artifact_digest"],
                    "attempts": [
                        {
                            "attempt_number": int(a["attempt_number"]),
                            "dispatched_at": a["dispatched_at"].isoformat() if a["dispatched_at"] else None,
                            "accepted_at": a["accepted_at"].isoformat() if a["accepted_at"] else None,
                            "result_status": a["result_status"],
                            "exit_code": a["exit_code"],
                        }
                        for a in attempts
                    ],
                    "verdict": {
                        "verdict": job["verdict"],
                        "agreement": bool(job["agreement"]),
                        "points": int(job["points"] or 0),
                        "feedback_released": bool(job["feedback_released"]),
                    }
                    if job["verdict"] is not None
                    else None,
                }
            )
    return {"jobs": out}


@router.get("/testing/queue-state")
def testing_queue_state(p: Principal = Depends(require_organizer)):
    _testing_gate()
    with app_session() as s:
        view = exec_health.execution_health(s)
        now = db_now(s)
    view["now"] = now.isoformat()
    return view


# --- organizer judging receipt verification helper (read-only) ----------------------


@router.get("/admin/execution/submissions/{submission_id}/passes")
def submission_passes(submission_id: str, p: Principal = Depends(require_organizer)):
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT pass_label, exit_code, output_hash, image_digest, test_bundle_digest, "
                    "container_config_hash, receipt_signature, accepted_at FROM app.judging_passes "
                    "WHERE submission_id = CAST(:s AS uuid) ORDER BY pass_label"
                ),
                {"s": _uuid(submission_id, "submission_id")},
            )
            .mappings()
            .all()
        )
        verdict = (
            s.execute(
                text(
                    "SELECT verdict, agreement, points, review_signature, feedback_released FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": _uuid(submission_id, "submission_id")},
            )
            .mappings()
            .first()
        )
    return {
        "passes": [
            {
                "pass_label": r["pass_label"],
                "exit_code": r["exit_code"],
                "output_hash": r["output_hash"],
                "image_digest": r["image_digest"],
                "test_bundle_digest": r["test_bundle_digest"],
                "container_config_hash": r["container_config_hash"],
                "receipt_signature": r["receipt_signature"],
                "accepted_at": r["accepted_at"].isoformat() if r["accepted_at"] else None,
                "receipt_signature_valid": judging.verify_pass_receipt(
                    s, _uuid(submission_id, "submission_id"), str(r["pass_label"])
                ),
            }
            for r in rows
        ],
        "verdict": dict(verdict) if verdict else None,
    }
