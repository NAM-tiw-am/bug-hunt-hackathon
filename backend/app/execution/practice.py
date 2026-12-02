"""Bounded pre-defined practice command runner + command contexts (§10.0).

On the required 6 December path the UI offers a bounded pre-defined command
runner (NOT the interactive terminal, which is deferred behind O9):

- For each challenge the server publishes a small allowlist of approved
  practice commands (organizer-managed registry, §10.0).
- A participant selects a command; the API validates session, team, level,
  lease, workspace watermark and allowlist membership, then dispatches ONE
  job to the isolated fallback (P2_PRACTICE, 10 s wall limit, §10.5/§10.6).
- Output is delivered through the capped test panel semantics with statuses
  queued / running / completed / cancelled / failed (§10.1)  -  never an
  xterm.js stream.
- Practice receives only public bundles + the team's acknowledged workspace
  view; the official bundle is never reachable from a practice job (§10.6).

Sessions are the §10.2 command contexts: at most one admitted context per
team, capacity-gated (a record may be queued but holds no slot while idle),
destroyed at freeze/expiry/cancellation/worker loss.
"""

from __future__ import annotations

from datetime import datetime

import jwt as pyjwt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..db import db_now, uuid7
from ..errors import ApiError
from ..security import key_candidates, key_material, sha256_hex
from .control import _job_event, check_practice_bounds, enqueue_execution_job

SESSION_LEASE_ISSUER = "bughunt-execution"
SESSION_LEASE_AUDIENCE = "bughunt-execution-session"
SESSION_LEASE_TTL_S = 300  # short-lived; every request reauthorized (§10.2)
PARTICIPANT_STATUSES = {
    "queued": "queued",
    "dispatched": "running",
    "running": "running",
    "result_received": "running",
    "accepted": "completed",
    "stale": "failed",
    "failed": "failed",
    "cancelled": "cancelled",
    "needs_review": "failed",
}


# --- organizer-managed allowlist registry (§10.0) -------------------------------


def register_challenge_command(
    session: Session,
    *,
    challenge_version_id: str,
    command_key: str,
    command_template: str,
    display_name: str = "",
    toolchain_profile_id: str | None = None,
    cwd: str = "/",
    created_by: str | None = None,
    enabled: bool = True,
) -> dict:
    """Upsert one allowlisted pre-defined command for a challenge."""
    if not command_key or not command_template:
        raise ApiError("VALIDATION_ERROR", details={"command_key": "key and template required"})
    if len(command_template) > 500:
        raise ApiError("VALIDATION_ERROR", details={"command_template": "too long"})
    row = session.execute(
        text(
            "SELECT id FROM app.challenge_commands WHERE challenge_version_id = CAST(:c AS uuid) AND command_key = :k"
        ),
        {"c": challenge_version_id, "k": command_key},
    ).first()
    if row is None:
        command_id = str(uuid7())
        session.execute(
            text(
                "INSERT INTO app.challenge_commands (id, challenge_version_id, command_key, display_name, "
                "command_template, toolchain_profile_id, cwd, enabled, created_by) "
                "VALUES (CAST(:i AS uuid), CAST(:c AS uuid), :k, :d, :t, :p, :cwd, :e, CAST(:b AS uuid))"
            ),
            {
                "i": command_id,
                "c": challenge_version_id,
                "k": command_key,
                "d": display_name,
                "t": command_template,
                "p": toolchain_profile_id,
                "cwd": cwd,
                "e": enabled,
                "b": created_by,
            },
        )
    else:
        command_id = str(row[0])
        session.execute(
            text(
                "UPDATE app.challenge_commands SET command_template = :t, display_name = :d, "
                "toolchain_profile_id = :p, cwd = :cwd, enabled = :e WHERE id = CAST(:i AS uuid)"
            ),
            {
                "t": command_template,
                "d": display_name,
                "p": toolchain_profile_id,
                "cwd": cwd,
                "e": enabled,
                "i": command_id,
            },
        )
    return {"command_id": command_id, "command_key": command_key, "challenge_version_id": challenge_version_id}


def list_challenge_commands(session: Session, challenge_version_id: str, *, enabled_only: bool = False) -> list[dict]:
    extra = "AND enabled" if enabled_only else ""
    rows = (
        session.execute(
            text(
                "SELECT id, command_key, display_name, command_template, toolchain_profile_id, cwd, enabled "  # nosec B608 - extra is "" or the fixed "AND enabled" literal
                f"FROM app.challenge_commands WHERE challenge_version_id = CAST(:c AS uuid){extra} ORDER BY command_key"
            ),
            {"c": challenge_version_id},
        )
        .mappings()
        .all()
    )
    return [
        {
            "command_id": str(r["id"]),
            "command_key": r["command_key"],
            "display_name": r["display_name"],
            "command_template": r["command_template"],
            "toolchain_profile_id": r["toolchain_profile_id"],
            "cwd": r["cwd"],
            "enabled": bool(r["enabled"]),
        }
        for r in rows
    ]


# --- sessions (§10.2 command contexts) -------------------------------------------


def admit_session(
    session: Session,
    *,
    event_id: str,
    team_id: str,
    workspace_id: str,
    level_no: int,
    created_by: str,
    auth_version: int,
    write_epoch: int,
    toolchain_profile_id: str | None = None,
    workspace_watermark: int = 0,
    workspace_digest: str = "",
) -> dict:
    """Admit ONE bounded command context per team (§3/§10.2). The context is
    server-owned; it holds no execution capacity while idle."""
    ws = (
        session.execute(
            text(
                "SELECT team_id, event_id, level_no, auth_version, write_epoch, revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"w": workspace_id},
        )
        .mappings()
        .first()
    )
    if (
        ws is None
        or str(ws["team_id"]) != team_id
        or str(ws["event_id"]) != event_id
        or int(ws["level_no"]) != level_no
    ):
        raise ApiError("NOT_FOUND")  # non-enumerating
    if int(ws["auth_version"]) != int(auth_version):
        raise ApiError("WORKSPACE_LEASE_EXPIRED", message="The workspace authorization changed; reopen the level.")
    state = "active"
    # Finding (session lifecycle): a re-admit REPLACES the team's existing
    # session (upsert semantics within the 0019 one-per-team unique index)
    # instead of 429 forever after any autosave bumps the workspace revision;
    # the replaced context is destroyed first so the partial unique index
    # accepts the new row.
    replaced = destroy_sessions_for_workspace(session, workspace_id, reason="session_replaced")
    try:
        session.execute(
            text(
                "INSERT INTO app.execution_sessions (session_id, event_id, team_id, workspace_id, level_no, created_by, "
                "auth_version, write_epoch, state, toolchain_profile_id, workspace_watermark, workspace_digest) "
                "VALUES (CAST(:i AS uuid), CAST(:ev AS uuid), CAST(:t AS uuid), CAST(:w AS uuid), :l, CAST(:b AS uuid), "
                ":av, :we, :st, :tp, :wm, :d)"
            ),
            {
                "i": str(uuid7()),
                "ev": event_id,
                "t": team_id,
                "w": workspace_id,
                "l": level_no,
                "b": created_by,
                "av": auth_version,
                "we": write_epoch,
                "st": state,
                "tp": toolchain_profile_id,
                "wm": workspace_watermark,
                "d": workspace_digest,
            },
        )
    except IntegrityError:
        # §3/§10.2: at most ONE admitted command context per team (partial
        # unique index from migration 0019).
        raise ApiError("SESSION_LIMIT_REACHED") from None
    return {"admitted": True, "level_no": level_no, "replaced_sessions": replaced}


def destroy_sessions_for_workspace(session: Session, workspace_id: str, *, reason: str) -> int:
    """§10.2: level freeze closes input, cancels active practice commands and
    destroys the session container (a command context is never authoritative)."""
    rows = session.execute(
        text(
            "SELECT session_id, state FROM app.execution_sessions WHERE workspace_id = CAST(:w AS uuid) "
            "AND state IN ('queued','active') FOR UPDATE"
        ),
        {"w": workspace_id},
    ).all()
    n = 0
    for session_id, _state in rows:
        session.execute(
            text(
                "UPDATE app.execution_sessions SET state = 'destroyed', last_activity_at = clock_timestamp() "
                "WHERE session_id = CAST(:s AS uuid)"
            ),
            {"s": str(session_id)},
        )
        n += 1
    return n


def issue_session_lease(session: Session, session_id: str, *, user_id: str, team_id: str, now=None) -> str:
    """§10.2: a short-lived lease bound to user, team, workspace, level,
    session, auth_version and expiry. Every request is reauthorized; the
    level is read from the server-owned session row (never the request)."""
    # Finding (session lifecycle): leasing a still-valid session REFRESHES
    # its workspace watermark to the workspace's current revision, so an
    # autosave that bumped the revision between admit and lease recovers by
    # renewing (the stale-watermark dispatch error becomes retryable-friendly).
    session.execute(
        text(
            "UPDATE app.execution_sessions s SET workspace_watermark = w.revision, last_activity_at = clock_timestamp() "
            "FROM app.workspace_state w WHERE w.workspace_id = s.workspace_id "
            "AND s.session_id = CAST(:s AS uuid) AND s.state = 'active'"
        ),
        {"s": session_id},
    )
    row = (
        session.execute(
            text(
                "SELECT s.team_id, s.workspace_id, s.level_no, s.auth_version, s.write_epoch, s.state, "
                "w.auth_version AS ws_auth_version FROM app.execution_sessions s "
                "JOIN app.workspace_state w ON w.workspace_id = s.workspace_id "
                "WHERE s.session_id = CAST(:s AS uuid)"
            ),
            {"s": session_id},
        )
        .mappings()
        .first()
    )
    if row is None or str(row["state"]) != "active" or str(row["team_id"]) != team_id:
        raise ApiError("SESSION_NOT_ADMITTED")
    if int(row["auth_version"]) != int(row["ws_auth_version"]):
        # finding (auth_version re-check): the workspace authorization moved
        # (revocation) after the context was admitted; the lease is refused.
        raise ApiError("AUTH_FORBIDDEN", message="The workspace authorization changed; reopen the level.")
    # Expiry arithmetic on the PostgreSQL clock (same rule as every other
    # lease in the execution plane).
    now = now or db_now(session)
    claims = {
        "iss": SESSION_LEASE_ISSUER,
        "aud": SESSION_LEASE_AUDIENCE,
        "sid": session_id,
        "uid": user_id,
        "tid": team_id,
        "wid": str(row["workspace_id"]),
        "lvl": int(row["level_no"]),
        "av": int(row["auth_version"]),
        "we": int(row["write_epoch"]),
        "exp": int(now.timestamp()) + SESSION_LEASE_TTL_S,
    }
    # F-A-02: the lease family is signed with its own derived key, not the raw
    # root secret; decode probes the retired keys so a re-key does not strand
    # the short-lived leases already in flight.
    return pyjwt.encode(claims, key_material("session_lease"), algorithm="HS256")


def decode_session_lease(token: str) -> dict:
    signature_error: pyjwt.PyJWTError | None = None
    for key in key_candidates("session_lease"):
        try:
            return pyjwt.decode(
                token,
                key,
                algorithms=["HS256"],
                audience=SESSION_LEASE_AUDIENCE,
                issuer=SESSION_LEASE_ISSUER,
            )
        except pyjwt.InvalidSignatureError as exc:
            signature_error = exc  # not this rotation candidate; try the next key
        except pyjwt.PyJWTError:
            pass  # claim-level rejection under this key; no key can fix it
    if signature_error is None:
        signature_error = pyjwt.InvalidTokenError()
    raise ApiError("AUTH_FORBIDDEN", message="Invalid or expired session lease.") from signature_error


# --- participant command dispatch (§10.0) ----------------------------------------


def queue_practice_command(
    session: Session,
    *,
    actor_id: str,
    event_id: str,
    session_id: str,
    challenge_version_id: str,
    command_key: str,
    lease_claims: dict,
    now: datetime | None = None,
) -> dict:
    """Validate session/team/level/lease/watermark/allowlist, then dispatch ONE
    P2_PRACTICE job to the isolated fallback (§10.0)."""
    from ..feature_flags import is_enabled as flag_enabled

    if not flag_enabled("flag_execution_enabled"):
        raise ApiError("EXECUTION_DISABLED")
    now = now or db_now(session)
    session_row = (
        session.execute(
            text(
                "SELECT s.session_id, s.team_id, s.event_id, s.level_no, s.workspace_id, s.state, "
                "s.workspace_watermark, s.auth_version, s.toolchain_profile_id, w.revision AS ws_revision, "
                "w.status AS ws_status, w.auth_version AS ws_auth_version "
                "FROM app.execution_sessions s JOIN app.workspace_state w ON w.workspace_id = s.workspace_id "
                "WHERE s.session_id = CAST(:s AS uuid) FOR UPDATE OF s"
            ),
            {"s": session_id},
        )
        .mappings()
        .first()
    )
    if session_row is None or str(session_row["state"]) != "active" or str(session_row["event_id"]) != event_id:
        raise ApiError("SESSION_NOT_ADMITTED")
    team_id = str(session_row["team_id"])
    if str(lease_claims["tid"]) != team_id or str(lease_claims["uid"]) != str(actor_id):
        raise ApiError("AUTH_FORBIDDEN")
    level_no = int(session_row["level_no"])
    if int(lease_claims["lvl"]) != level_no:
        raise ApiError("AUTH_FORBIDDEN")
    # Finding 11: session-lease expiry is verified against the PostgreSQL
    # clock inside this request transaction (consistent with workspace lease
    # discipline, §10.2/§6.2)  -  the JWT decode remains a host-clock pre-filter.
    exp = lease_claims.get("exp")
    if exp is not None and now.timestamp() >= float(exp):
        raise ApiError("AUTH_FORBIDDEN", message="Session lease expired.")
    if str(session_row["ws_status"]) != "open":
        raise ApiError("LEVEL_ALREADY_SUBMITTED", message="The workspace is frozen; commands are closed.")
    if int(session_row["auth_version"]) != int(session_row["ws_auth_version"]):
        # finding (auth_version re-check): the queue path re-checks the
        # workspace's CURRENT auth_version, not just the admit-time one.
        raise ApiError("AUTH_FORBIDDEN", message="The workspace authorization changed; reopen the level.")
    # Workspace watermark: the command must run on the acknowledged view. The
    # error is retryable-friendly (finding: session lifecycle): requesting a
    # fresh session lease refreshes the session watermark, so the retry
    # succeeds without re-admitting.
    watermark = int(session_row["workspace_watermark"] or 0)
    current = int(session_row["ws_revision"] or 0)
    if watermark != current:
        raise ApiError(
            "VALIDATION_ERROR",
            details={"workspace_watermark": f"stale watermark {watermark}; current revision {current}"},
        )
    member = session.execute(
        text("SELECT 1 FROM app.team_members WHERE team_id = CAST(:t AS uuid) AND user_id = CAST(:u AS uuid)"),
        {"t": team_id, "u": actor_id},
    ).first()
    if member is None:
        raise ApiError("AUTH_FORBIDDEN")
    cmd = (
        session.execute(
            text(
                "SELECT command_template, toolchain_profile_id, cwd FROM app.challenge_commands "
                "WHERE challenge_version_id = CAST(:c AS uuid) AND command_key = :k AND enabled"
            ),
            {"c": challenge_version_id, "k": command_key},
        )
        .mappings()
        .first()
    )
    if cmd is None:
        # §10.0/§10.3: the broker rejects commands outside the profile allowlist.
        raise ApiError("COMMAND_NOT_ALLOWED")
    check_practice_bounds(session, team_id)
    template = str(cmd["command_template"])
    job_id = enqueue_execution_job(
        session,
        event_id=event_id,
        task_type="practice_command",
        priority_class="P2_PRACTICE",
        session_id=str(session_row["session_id"]),
        team_id=team_id,
        workspace_id=str(session_row["workspace_id"]),
        workspace_watermark=watermark,
        toolchain_profile_id=str(cmd["toolchain_profile_id"]) if cmd["toolchain_profile_id"] else None,
        command_digest=sha256_hex(template),
        command_spec={"command": template, "command_key": command_key, "cwd": str(cmd["cwd"])},
        input_reference=f"workspace:{session_row['workspace_id']}@{watermark}",
    )
    _job_event(session, job_id, None, "queued", {"command_key": command_key, "team_id": team_id})
    return {"job_id": job_id, "status": "queued", "command_key": command_key}


def practice_status(session: Session, job_id: str, *, team_id: str) -> dict:
    """Participant-visible capped test-panel semantics (§10.1/§10.5): bounded
    status vocabulary, at most the retained 256 KiB replay window, no internal
    error detail, no hidden-bundle reference."""
    row = (
        session.execute(
            text(
                "SELECT j.status, j.task_type, j.team_id, r.exit_code, r.output_text, r.output_truncated, r.status AS result_status, "
                "r.structured_result FROM app.execution_jobs j LEFT JOIN app.execution_results r "
                "ON r.job_id = j.job_id AND r.status = 'accepted' "
                "WHERE j.job_id = CAST(:j AS uuid)"
            ),
            {"j": job_id},
        )
        .mappings()
        .first()
    )
    if row is None or str(row["team_id"]) != team_id:
        raise ApiError("NOT_FOUND")
    output = str(row["output_text"] or "")
    retain = settings.execution_output_retain_practice_bytes
    if len(output.encode("utf-8")) > retain:
        output = output.encode("utf-8")[:retain].decode("utf-8", "ignore") + "\n...[output truncated]...\n"
    structured = row["structured_result"] or {}
    status = PARTICIPANT_STATUSES.get(str(row["status"]), "failed")
    if status == "completed" and (
        structured.get("timed_out") or (row["exit_code"] is not None and int(row["exit_code"]) != 0)
    ):
        # A wall-limit hit or non-zero exit is a failed command in the capped
        # test panel vocabulary (§10.1); completion only means the job ended.
        status = "failed"
    return {
        "job_id": job_id,
        "status": status,
        "exit_code": row["exit_code"],
        "output": output,
        "output_truncated": bool(row["output_truncated"]) or bool(structured.get("timed_out")),
    }


def record_practice_completion(
    session: Session,
    *,
    job_id: str,
    exit_code: int | None,
    output_text: str,
    output_truncated: bool,
    timed_out: bool,
) -> None:
    """§15.3 output index rows for the retained practice output (participant
    replay window); called from the control plane after result acceptance."""
    retain = settings.execution_output_retain_practice_bytes
    retained = output_text
    if len(retained.encode("utf-8")) > retain:
        retained = retained.encode("utf-8")[:retain].decode("utf-8", "ignore") + "\n...[output truncated]...\n"
    session.execute(
        text(
            "INSERT INTO app.execution_output_index (id, job_id, seq, kind, payload, payload_hash, truncated) "
            "VALUES (CAST(:i AS uuid), CAST(:j AS uuid), 0, 'output', :p, :h, :t) ON CONFLICT (job_id, seq) DO NOTHING"
        ),
        {"i": str(uuid7()), "j": job_id, "p": retained, "h": sha256_hex(retained), "t": output_truncated or timed_out},
    )


def cancel_practice(session: Session, job_id: str, *, team_id: str, actor_id: str | None = None) -> dict:
    """§10.4 participant cancellation of their own practice job."""
    row = (
        session.execute(
            text("SELECT team_id, status FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid)"),
            {"j": job_id},
        )
        .mappings()
        .first()
    )
    if row is None or str(row["team_id"]) != team_id:
        raise ApiError("NOT_FOUND")
    if str(row["status"]) in ("accepted", "cancelled", "needs_review"):
        return {"job_id": job_id, "cancelled": False, "reason": f"already_{row['status']}"}
    from .control import cancel_job

    return cancel_job(session, job_id, actor_id=actor_id, reason="participant_cancel")
