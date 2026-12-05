"""Durable execution queue, leases, and fallback capacity state machine.

Spec map:
- §12.4  queue `queued -> dispatched -> running -> result_received -> accepted |
         stale | failed | cancelled | needs_review`; every transition audited;
         P0_CORE > P1_OFFICIAL_DETERMINISTIC > P2_PRACTICE; official-first
         admission with practice pre-emption.
- §10.4/§12.5  at-least-once dispatch; ONE valid active lease per job
         (partial unique index from migration 0019); renewal every 10 s;
         attempt ceiling 4 -> needs_review; stale-result rejection on
         lease nonce + attempt match.
- §12.6  result accepted only when job/attempt/lease/nonce match and the
         result arrives before the lease acceptance cutoff.
- §13.2  capacity states normal/degraded/fallback/unavailable, two missed
         10 s heartbeats (~20 s) -> unavailable, modeled globally and per
         toolchain key (laptop tier dormant but implemented).
- §13.1/§13.3  single fallback slot on the required path; P1 before P2.

ALL queue-time decisions (lease creation, renewal, expiry sweep, acceptance
cutoff) read the PostgreSQL clock via ``db_now`` (clock_timestamp())  -  the
same pattern as app.jobs (migration-0012), never the host clock.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import shlex
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import settings
from ..db import db_now, uuid7
from ..errors import ApiError
from ..feature_flags import is_enabled as flag_enabled
from ..security import key_candidates, key_material, sha256_hex
from .executors import AttemptRequest, get_executor

PRIORITY_RANK = {"P0_CORE": 0, "P1_OFFICIAL_DETERMINISTIC": 1, "P2_PRACTICE": 2}
ACTIVE_STATUSES = ("dispatched", "running")
TERMINAL_STATUSES = ("accepted", "cancelled", "needs_review")
NONCE_BYTES = 24

# --- receipts (§12.6 signed attempt receipts; HMAC with the server secret) ----


def _receipt_key() -> bytes:
    # Derived (not raw) from the boot secret through the per-family derivation
    # (F-A-02); receipts are server-authenticity proofs, never exposed to
    # workers or participants.
    return key_material("execution_receipt")


def canonical_receipt_bytes(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_receipt(payload: dict) -> str:
    return hmac.new(_receipt_key(), canonical_receipt_bytes(payload), hashlib.sha256).hexdigest()


def verify_receipt(payload: dict, signature: str) -> bool:
    # F-A-02: accept a receipt signed under any still-accepted family key, so a
    # re-key does not invalidate receipts already handed out.
    for key in key_candidates("execution_receipt"):
        expected = hmac.new(key, canonical_receipt_bytes(payload), hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected, str(signature or "")):
            return True
    return False


# --- job enqueue ---------------------------------------------------------------


def _job_event(session: Session, job_id: str, from_status: str | None, to_status: str, detail: dict | None) -> None:
    """§12.4: every transition is audited."""
    session.execute(
        text(
            "INSERT INTO app.execution_job_events (id, job_id, from_status, to_status, detail) "
            "VALUES (CAST(:i AS uuid), CAST(:j AS uuid), :f, :t, CAST(:d AS jsonb))"
        ),
        {"i": str(uuid7()), "j": job_id, "f": from_status, "t": to_status, "d": json.dumps(detail or {})},
    )


def enqueue_execution_job(
    session: Session,
    *,
    event_id: str,
    task_type: str,
    priority_class: str,
    submission_id: str | None = None,
    session_id: str | None = None,
    team_id: str | None = None,
    workspace_id: str | None = None,
    workspace_watermark: int = 0,
    artifact_digest: str = "",
    toolchain_profile_id: str | None = None,
    command_digest: str = "",
    command_spec: dict | None = None,
    input_reference: str = "",
    expected_output_schema: dict | None = None,
    pass_label: str | None = None,
    output_policy: dict | None = None,
) -> str:
    if priority_class not in PRIORITY_RANK:
        raise ApiError("VALIDATION_ERROR", details={"priority_class": "Unknown priority class."})
    job_id = str(uuid7())
    session.execute(
        text(
            "INSERT INTO app.execution_jobs (job_id, event_id, submission_id, session_id, team_id, workspace_id, "
            "workspace_watermark, artifact_digest, toolchain_profile_id, command_digest, command_spec, task_type, "
            "priority_class, input_reference, expected_output_schema, pass_label, output_policy) "
            "VALUES (CAST(:id AS uuid), CAST(:ev AS uuid), CAST(:sub AS uuid), CAST(:ses AS uuid), CAST(:t AS uuid), "
            "CAST(:w AS uuid), :wm, :ad, :tp, :cd, CAST(:cs AS jsonb), :tt, :pc, :ir, CAST(:eos AS jsonb), :pl, CAST(:op AS jsonb))"
        ),
        {
            "id": job_id,
            "ev": event_id,
            "sub": submission_id,
            "ses": session_id,
            "t": team_id,
            "w": workspace_id,
            "wm": workspace_watermark,
            "ad": artifact_digest,
            "tp": toolchain_profile_id,
            "cd": command_digest,
            "cs": json.dumps(command_spec) if command_spec is not None else None,
            "tt": task_type,
            "pc": priority_class,
            "ir": input_reference,
            "eos": json.dumps(expected_output_schema) if expected_output_schema is not None else None,
            "pl": pass_label,
            "op": json.dumps(output_policy or {}),
        },
    )
    _job_event(session, job_id, None, "queued", {"task_type": task_type, "priority": priority_class})
    return job_id


# --- §12.3 toolchain profile registry service ------------------------------------


def record_toolchain_profile(
    session: Session,
    *,
    toolchain_profile_id: str,
    toolchain_id: str,
    base_image_digest: str | None = None,
    digest_verified: bool | None = None,
    command_template: str | None = None,
    env_allowlist: list | None = None,
    wall_limit_official_s: int | None = None,
    wall_limit_practice_s: int | None = None,
) -> dict:
    """Record/refresh a toolchain profile manifest (§12.3). Digests are
    pre-staging inputs recorded by the organizer  -  never invented here. A
    profile stays ``draft`` (unschedulable) until an explicitly verified
    digest AND a command template exist; ``ready`` flips only then."""
    import json as _json

    config_digest = sha256_hex(
        _json.dumps(
            {"p": toolchain_profile_id, "t": toolchain_id, "d": base_image_digest or "", "c": command_template or ""},
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    # Finding 25: a fresh INSERT must not bind explicit NULLs into the NOT NULL
    # DEFAULT columns (base_image_digest_verified, wall limits)  -  optional
    # fields are omitted so the DDL defaults apply; the all-optional documented
    # pre-staging body succeeds.
    # Finding (partial update): a static COALESCE(EXCLUDED.x, ...) merge is
    # wrong for omittable columns  -  for a column missing from the INSERT list,
    # EXCLUDED.x is the column DEFAULT (not NULL), so the merge would reset
    # e.g. base_image_digest_verified to false on every partial update. The
    # DO UPDATE SET list is built dynamically: only columns the request
    # actually carries are merged (NULL binds still COALESCE); omitted
    # columns keep their stored values untouched.
    pairs: list[tuple[str, str]] = [("toolchain_profile_id", "p"), ("toolchain_id", "t")]
    values: dict = {"p": toolchain_profile_id, "t": toolchain_id}
    set_parts: list[str] = ["toolchain_id = EXCLUDED.toolchain_id"]
    if base_image_digest is not None:
        pairs.append(("base_image_digest", "d"))
        values["d"] = base_image_digest
        set_parts.append(
            "base_image_digest = COALESCE(EXCLUDED.base_image_digest, app.toolchain_profiles.base_image_digest)"
        )
    if digest_verified is not None:
        pairs.append(("base_image_digest_verified", "dv"))
        values["dv"] = bool(digest_verified)
        set_parts.append(
            "base_image_digest_verified = COALESCE(EXCLUDED.base_image_digest_verified, "
            "app.toolchain_profiles.base_image_digest_verified)"
        )
    if command_template is not None:
        pairs.append(("command_template", "ct"))
        values["ct"] = command_template
        set_parts.append(
            "command_template = COALESCE(EXCLUDED.command_template, app.toolchain_profiles.command_template)"
        )
    pairs.append(("env_allowlist", "ea"))
    values["ea"] = _json.dumps(env_allowlist or [])
    set_parts.append("env_allowlist = COALESCE(CAST(:ea AS jsonb), app.toolchain_profiles.env_allowlist)")
    if wall_limit_official_s is not None:
        pairs.append(("wall_limit_official_s", "w1"))
        values["w1"] = wall_limit_official_s
        set_parts.append(
            "wall_limit_official_s = COALESCE(EXCLUDED.wall_limit_official_s, app.toolchain_profiles.wall_limit_official_s)"
        )
    if wall_limit_practice_s is not None:
        pairs.append(("wall_limit_practice_s", "w2"))
        values["w2"] = wall_limit_practice_s
        set_parts.append(
            "wall_limit_practice_s = COALESCE(EXCLUDED.wall_limit_practice_s, app.toolchain_profiles.wall_limit_practice_s)"
        )
    pairs.append(("status", "st"))
    values["st"] = "draft"  # a fresh INSERT is draft; readiness is merged below
    pairs.append(("config_digest", "cd"))
    values["cd"] = config_digest
    col_sql = ", ".join(c for c, _ in pairs)
    val_sql = ", ".join(f":{v}" for _, v in pairs)
    session.execute(
        text(
            f"INSERT INTO app.toolchain_profiles ({col_sql}) VALUES ({val_sql}) "  # nosec B608 - columns are a code-built whitelist, values are :bind placeholders
            "ON CONFLICT (toolchain_profile_id) DO UPDATE SET "
            + ", ".join(set_parts)
            + ", updated_at = clock_timestamp()"
        ),
        values,
    )
    # Finding (partial update): completeness AND the manifest digest are
    # computed from the POST-merge row, never from the request args, so a
    # partial update that only changes env_allowlist keeps a ready profile
    # ready and keeps the digest that identifies the effective manifest.
    # A quarantined profile is never un-quarantined by an upsert (§16).
    merged = (
        session.execute(
            text(
                "SELECT base_image_digest, base_image_digest_verified, command_template, status "
                "FROM app.toolchain_profiles WHERE toolchain_profile_id = :p"
            ),
            {"p": toolchain_profile_id},
        )
        .mappings()
        .first()
    )
    complete = (
        bool(merged["base_image_digest"])
        and bool(merged["base_image_digest_verified"])
        and bool(merged["command_template"])
    )
    status = "quarantined" if str(merged["status"]) == "quarantined" else ("ready" if complete else "draft")
    config_digest = sha256_hex(
        _json.dumps(
            {
                "p": toolchain_profile_id,
                "t": toolchain_id,
                "d": str(merged["base_image_digest"] or ""),
                "c": str(merged["command_template"] or ""),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    session.execute(
        text(
            "UPDATE app.toolchain_profiles SET status = :s, config_digest = :cd, updated_at = clock_timestamp() "
            "WHERE toolchain_profile_id = :p"
        ),
        {"s": status, "cd": config_digest, "p": toolchain_profile_id},
    )
    return {"toolchain_profile_id": toolchain_profile_id, "status": status, "config_digest": config_digest}


def set_profile_status(session: Session, toolchain_profile_id: str, status: str) -> dict:
    """Organizer profile transition (ready | draft | quarantined); a corrupt
    artifact quarantines the capability (§16)."""
    if status not in ("ready", "draft", "quarantined"):
        raise ApiError("VALIDATION_ERROR", details={"status": "ready|draft|quarantined"})
    res = session.execute(
        text(
            "UPDATE app.toolchain_profiles SET status = :s, updated_at = clock_timestamp() WHERE toolchain_profile_id = :p"
        ),
        {"s": status, "p": toolchain_profile_id},
    )
    if not res.rowcount:
        raise ApiError("NOT_FOUND")
    return {"toolchain_profile_id": toolchain_profile_id, "status": status}


# --- §12.4 queue bounds (§13.3: one queued practice per team; 18 preset / 72 cap) ----


def _queued_compute_count(session: Session) -> int:
    return int(
        session.execute(
            text("SELECT count(*) FROM app.execution_jobs WHERE status = 'queued' AND priority_class <> 'P0_CORE'")
        ).scalar_one()
    )


# --- attempt input bundle resolver (finding: executor mount path) -------------------
#
# A dispatch envelope carries LOGICAL references ("artifact:<sha256>",
# "workspace:<uuid>@<watermark>"). Nothing may mount such a reference: the
# dispatch path resolves it to a REAL host directory of files before the
# attempt starts (control.resolve_attempt_bundle), the executors mount/run in
# THAT directory, and the directory is removed after the attempt is recorded.
# An unresolvable reference refuses dispatch with a validation error and the
# job follows the same terminal path as TOOLCHAIN_UNAVAILABLE.


_BUNDLE_TEMP_PREFIX = "bh-attempt-"


def _bundle_base_dir() -> str | None:
    base = getattr(settings, "execution_bundle_tmp_dir", "") or None
    if base:
        Path(base).mkdir(parents=True, exist_ok=True)
    return base


def _write_bundle_files(files: dict[str, dict]) -> str:
    """Materialize a validated file map into a fresh bounded temp directory.

    Defensive path re-check (the maps come from validated canonical stores,
    but the writer never trusts that): no absolute paths, no ``..`` segments,
    no backslashes. Bounded by the §6.6 workspace caps."""
    import os
    import tempfile

    if len(files) > settings.workspace_max_files:
        raise ApiError("VALIDATION_ERROR", details={"reason": "bundle exceeds the file cap"})
    total = 0
    for path, entry in files.items():
        if not isinstance(path, str) or path.startswith("/") or "\\" in path or ".." in path.split("/"):
            raise ApiError("PATH_INVALID", details={"path": str(path)[:80]})
        content = entry.get("content") if isinstance(entry, dict) else None
        if not isinstance(content, str):
            raise ApiError("VALIDATION_ERROR", details={"path": str(path)[:80], "content": "text content expected"})
        total += len(content.encode("utf-8"))
        if total > settings.workspace_max_bytes:
            raise ApiError("VALIDATION_ERROR", details={"reason": "bundle exceeds the workspace byte cap"})
    dirpath = tempfile.mkdtemp(prefix=_BUNDLE_TEMP_PREFIX, dir=_bundle_base_dir())
    os.chmod(dirpath, 0o700)  # restrictive permissions: the attempt owner only
    try:
        for path, entry in files.items():
            target = Path(dirpath) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(entry["content"], encoding="utf-8")
    except BaseException:
        # a partial write failure must not leak the freshly created directory
        cleanup_bundle_dir(dirpath)
        raise
    return dirpath


def resolve_attempt_bundle(
    session: Session,
    *,
    input_reference: str,
    artifact_digest: str = "",
    workspace_id: str | None = None,
    workspace_watermark: int = 0,
) -> str | None:
    """Resolve a logical input reference into a host directory (finding).

    - ``artifact:<sha256>``: the content-addressed artifact store row used by
      artifacts.py; the stored gzip bundle is decompressed and its canonical
      file map written to a fresh temp dir.
    - ``workspace:<uuid>@<n>``: the workspace document reconstructed at that
      revision watermark with the §7.3 helper (hash-verified).
    - a direct ``/host/path``: returned unchanged ONLY when it resolves inside
      the authorized bundle base dir / artifact store (legacy dev/rehearsal
      form, containment-gated); anything else is a validation error.
    - empty/unknown: a validation error (dispatch refuses the job).
    """
    from .. import artifacts
    from ..workspace import reconstruct_workspace_state

    ref = str(input_reference or "").strip()
    if not ref and artifact_digest:
        ref = f"artifact:{artifact_digest}"
    if not ref:
        # No declared input: nothing to materialize (the executor runs without
        # a bundle); only a PRESENT but unresolvable reference fails dispatch.
        return None
    if ref.startswith("/"):
        # Legacy dev/rehearsal form (finding: resolved-path containment). A raw
        # host path is accepted ONLY when it resolves inside the authorized
        # bundle base dir / artifact store; anything else (/, /etc, the host
        # repo) is refused here so dispatch takes the UNRESOLVABLE_INPUT
        # terminal path instead of mounting an arbitrary host directory.
        from .executors import legacy_host_path_contained

        if legacy_host_path_contained(ref):
            return ref  # direct host path: nothing to materialize
        raise ApiError(
            "VALIDATION_ERROR",
            details={"input_reference": "direct host path is outside the authorized bundle/artifact directories"},
        )
    if ref.startswith("artifact:"):
        sha = ref.split(":", 1)[1].strip()
        if not sha:
            raise ApiError("VALIDATION_ERROR", details={"input_reference": "artifact reference without a digest"})
        payload = json.loads(artifacts.load_artifact_bytes(session, sha))
        files = payload.get("files")
        if not isinstance(files, dict) or not files:
            raise ApiError("ARTIFACT_INVALID", details={"reason": "artifact bundle carries no file map"})
        return _write_bundle_files(files)
    if ref.startswith("workspace:"):
        body = ref.split(":", 1)[1]
        ws_id, _, watermark = body.partition("@")
        if not ws_id:
            raise ApiError("VALIDATION_ERROR", details={"input_reference": "workspace reference without an id"})
        state = reconstruct_workspace_state(session, ws_id, upto_revision=int(watermark or workspace_watermark or 0))
        return _write_bundle_files(state["files"])
    raise ApiError("VALIDATION_ERROR", details={"input_reference": f"unresolvable reference: {ref[:80]}"})


def cleanup_bundle_dir(path: str | None) -> None:
    """Remove a per-attempt bundle directory (bounded cleanup, §12.4).

    Only directories created by :func:`_write_bundle_files` (our temp prefix)
    are ever removed; a legacy direct host path is left untouched."""
    import shutil

    if not path:
        return
    if Path(path).name.startswith(_BUNDLE_TEMP_PREFIX):
        shutil.rmtree(path, ignore_errors=True)


def check_practice_bounds(session: Session, team_id: str) -> None:
    """One in-flight + one queued practice per team; global queued bound
    (§11.2/§13.3): a team holds at most TWO non-terminal practice jobs (one
    running/dispatched, one waiting), and queued compute jobs globally never
    exceed the cap-sized bound."""
    rows = session.execute(
        text(
            "SELECT status, count(*) FROM app.execution_jobs "
            "WHERE team_id = CAST(:t AS uuid) AND task_type = 'practice_command' "
            "AND status IN ('queued','dispatched','running') GROUP BY status"
        ),
        {"t": team_id},
    ).all()
    counts = {r[0]: int(r[1]) for r in rows}
    in_flight = counts.get("dispatched", 0) + counts.get("running", 0)
    queued = counts.get("queued", 0)
    if in_flight >= 1 and queued >= 1:
        raise ApiError(
            "EXECUTION_ALREADY_QUEUED", message="One in-flight and one queued command is the per-team limit."
        )
    if in_flight + queued >= 2:
        raise ApiError(
            "EXECUTION_ALREADY_QUEUED", message="One in-flight and one queued command is the per-team limit."
        )
    # Finding 9: the preset bound (18) is the operative queued-compute bound;
    # the cap (72) is only the configuration ceiling (§13.3).
    bound = min(int(settings.execution_queue_bound_preset), int(settings.execution_queue_bound_cap))
    if _queued_compute_count(session) >= bound:
        raise ApiError("EXECUTION_QUEUE_FULL", details={"bound": bound})


# --- lease creation / dispatch (§10.4, §12.5) -----------------------------------


def _lease_ttl(now: datetime, measured_p95_s: float | None = None, wall_limit_s: int | None = None) -> datetime:
    # §12.5: default max(120 s, 3 * measured p95 job seconds).
    ttl = (
        max(settings.execution_lease_ttl_s, int(3 * measured_p95_s))
        if measured_p95_s
        else settings.execution_lease_ttl_s
    )
    # REM-002 review M-8: the lease must outlive the ATTEMPT, not the
    # average. A staff-configurable wall limit reaches 3600 s while the flat
    # TTL default is 120 s: every long attempt was recorded stale mid-run,
    # requeued, and after the attempt ceiling dead-lettered — a deterministic
    # self-DDoS of long official jobs. Derive the TTL from the dispatched
    # profile's wall limit plus the full base TTL as the safety margin (the
    # executor enforces the wall itself; the margin covers result writes and
    # clock skew).
    if wall_limit_s:
        ttl = max(ttl, int(wall_limit_s) + settings.execution_lease_ttl_s)
    return now + timedelta(seconds=ttl)


def _profile_ready(session: Session, toolchain_profile_id: str | None) -> dict | None:
    if not toolchain_profile_id:
        # A job without a declared toolchain profile is not schedulable (§12.3).
        raise ApiError("TOOLCHAIN_UNAVAILABLE", details={"reason": "job declares no toolchain profile"})
    row = (
        session.execute(
            text(
                "SELECT toolchain_profile_id, base_image_digest, base_image_digest_verified, command_template, "
                "wall_limit_official_s, wall_limit_practice_s, status FROM app.toolchain_profiles "
                "WHERE toolchain_profile_id = :p"
            ),
            {"p": toolchain_profile_id},
        )
        .mappings()
        .first()
    )
    if row is None or row["status"] != "ready" or not row["base_image_digest"] or not row["base_image_digest_verified"]:
        # §12.3: no profile is schedulable until complete; §12.7/§10.6: an
        # unsupported toolchain returns a stable TOOLCHAIN_UNAVAILABLE result.
        raise ApiError("TOOLCHAIN_UNAVAILABLE", details={"toolchain_profile_id": toolchain_profile_id})
    return dict(row)


def dispatch_one(session: Session, *, now: datetime | None = None) -> dict | None:
    """Claim the next eligible job onto the single fallback slot (P1 before P2).

    Returns the dispatch envelope (job/lease/nonce/attempt) or None when the
    slot is busy, capacity is unavailable, or nothing is eligible. The lease
    commit happens HERE; execution runs outside the transaction (at-least-once:
    a crash leaves an expiring lease that the sweep recovers, §12.5).
    """
    now = now or db_now(session)
    capacity = current_capacity_state(session, now=now)
    if capacity["global"] == "unavailable":
        return None
    busy = session.execute(
        text(
            "SELECT count(*) FROM app.execution_leases l JOIN app.execution_jobs j ON j.job_id = l.job_id "
            "WHERE l.state = 'active' AND j.status IN ('dispatched','running')"
        )
    ).scalar_one()
    if int(busy) >= max(1, settings.execution_fallback_slots):
        return None  # single slot serialisation (§13.1)
    for rank in (0, 1, 2):
        classes = [c for c, r in PRIORITY_RANK.items() if r == rank]
        row = (
            session.execute(
                text(
                    "SELECT job_id, toolchain_profile_id, artifact_digest, task_type, command_spec, output_policy, "
                    "team_id, submission_id, workspace_id, workspace_watermark, attempt_count, input_reference, "
                    "expected_output_schema, pass_label FROM app.execution_jobs WHERE status = 'queued' "
                    "AND priority_class = ANY(:c) "
                    "AND NOT COALESCE((output_policy->>'held')::boolean, false) "
                    "ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED"
                ),
                {"c": classes},
            )
            .mappings()
            .first()
        )
        if row is None:
            continue
        try:
            profile = _profile_ready(session, row["toolchain_profile_id"])
        except ApiError:
            # Toolchain not ready: surface a stable failed result for THIS job
            # (§10.6) without blocking other keys, then keep scanning.
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET status = 'failed', updated_at = :n WHERE job_id = CAST(:j AS uuid)"
                ),
                {"n": now, "j": str(row["job_id"])},
            )
            _job_event(session, str(row["job_id"]), "queued", "failed", {"reason": "TOOLCHAIN_UNAVAILABLE"})
            # Finding 5b: a terminally failed pass job never dispatches its
            # sibling pass_b; the submission is surfaced as needs_review.
            if row["pass_label"]:
                from . import judging as _judging

                _judging.handle_pass_terminal_failure(session, str(row["job_id"]), "TOOLCHAIN_UNAVAILABLE")
            continue
        # Finding: the attempt ceiling is checked BEFORE the input bundle is
        # materialized - resolving the bundle creates a temp directory on the
        # host, and a dispatch that refuses the job (ceiling exceeded) must
        # never leak it.
        attempt_number = int(row["attempt_count"]) + 1
        if attempt_number > settings.execution_attempt_ceiling:
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET status = 'needs_review', updated_at = :n WHERE job_id = CAST(:j AS uuid)"
                ),
                {"n": now, "j": str(row["job_id"])},
            )
            _job_event(session, str(row["job_id"]), "queued", "needs_review", {"reason": "attempt_ceiling"})
            # Finding 5b: terminal failure of a pass job cancels its sibling.
            if row["pass_label"]:
                from . import judging as _judging

                _judging.handle_pass_terminal_failure(session, str(row["job_id"]), "attempt_ceiling")
            continue
        try:
            # Finding (artifact resolver): the logical input reference is
            # resolved to a real host bundle directory BEFORE the lease; an
            # unresolvable ref follows the TOOLCHAIN_UNAVAILABLE terminal path.
            bundle_host_dir = resolve_attempt_bundle(
                session,
                input_reference=str(row["input_reference"] or ""),
                artifact_digest=str(row["artifact_digest"] or ""),
                workspace_id=str(row["workspace_id"]) if row["workspace_id"] else None,
                workspace_watermark=int(row["workspace_watermark"] or 0),
            )
        except ApiError as exc:
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET status = 'failed', updated_at = :n WHERE job_id = CAST(:j AS uuid)"
                ),
                {"n": now, "j": str(row["job_id"])},
            )
            _job_event(
                session,
                str(row["job_id"]),
                "queued",
                "failed",
                {"reason": "UNRESOLVABLE_INPUT", "error_code": exc.code},
            )
            if row["pass_label"]:
                from . import judging as _judging

                _judging.handle_pass_terminal_failure(session, str(row["job_id"]), "UNRESOLVABLE_INPUT")
            continue
        lease_id, nonce = str(uuid7()), uuid7().hex[:NONCE_BYTES]
        # REM-002 review M-8: pick the wall limit that matches the attempt's
        # task type (practice jobs run under the practice wall, everything
        # else under the official wall).
        wall_limit_s = None
        if profile is not None:
            if str(row["task_type"]).startswith("practice"):
                wall_limit_s = profile.get("wall_limit_practice_s")
            if wall_limit_s is None:
                # `is not None`, not truthiness: a wall of 0 is not a
                # legitimate value (the admin route validates ge=1) but a
                # falsy-check would silently fall through to the official
                # wall and mis-derive the lease TTL.
                wall_limit_s = profile.get("wall_limit_official_s")
        expires = _lease_ttl(now, wall_limit_s=wall_limit_s)
        try:
            session.execute(
                text(
                    "INSERT INTO app.execution_leases (lease_id, job_id, attempt_number, nonce, worker_id, state, lease_expires_at, renewed_at) "
                    "VALUES (CAST(:l AS uuid), CAST(:j AS uuid), :a, :n, 'fallback-vm', 'active', :e, :r)"
                ),
                {"l": lease_id, "j": str(row["job_id"]), "a": attempt_number, "n": nonce, "e": expires, "r": now},
            )
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET status = 'dispatched', attempt_count = :a, "
                    "dispatch_expires_at = :e, updated_at = :n WHERE job_id = CAST(:j AS uuid)"
                ),
                {"a": attempt_number, "e": expires, "n": now, "j": str(row["job_id"])},
            )
            _job_event(
                session, str(row["job_id"]), "queued", "dispatched", {"attempt": attempt_number, "lease_id": lease_id}
            )
        except BaseException:
            # Finding: any dispatch-side failure after resolution (lease insert
            # error, crash before run_and_record) must not leak the resolved
            # bundle directory; run_and_record's finally only covers successes.
            cleanup_bundle_dir(bundle_host_dir)
            raise
        profile_id = str(row["toolchain_profile_id"] or "")
        task_type = str(row["task_type"])
        wall = int(
            profile["wall_limit_official_s"]
            if task_type == "official_deterministic"
            else profile["wall_limit_practice_s"]
        )
        output_cap = int(
            settings.execution_output_cap_official_bytes
            if task_type == "official_deterministic"
            else settings.execution_output_cap_practice_bytes
        )
        raw_command = row["command_spec"].get("command") if row["command_spec"] else None
        if raw_command is None and profile["command_template"]:
            # §12.3: the profile's pre-staged command template is the default
            # execution command (official bundle runs from the pinned image).
            raw_command = str(profile["command_template"])
        command = shlex.split(raw_command) if isinstance(raw_command, str) else list(raw_command or [])
        return {
            "job_id": str(row["job_id"]),
            "lease_id": lease_id,
            "nonce": nonce,
            "attempt_number": attempt_number,
            "toolchain_profile_id": profile_id,
            "artifact_digest": str(row["artifact_digest"] or ""),
            "image_ref": str(profile["base_image_digest"]),  # full name@sha256 pinned reference (§9 step 7)
            "command": command,
            "wall_limit_s": wall,
            "output_cap_bytes": output_cap,
            "input_reference": str(row["input_reference"] or ""),
            "bundle_host_dir": bundle_host_dir,
            "task_type": task_type,
            "pass_label": str(row["pass_label"] or ""),
            "submission_id": str(row["submission_id"]) if row["submission_id"] else None,
        }
    return None


def renew_lease(session: Session, job_id: str, lease_id: str, nonce: str, *, now: datetime | None = None) -> dict:
    """§10.4: the worker renews every 10 s; the VPS extends only a valid,
    non-revoked attempt."""
    now = now or db_now(session)
    row = (
        session.execute(
            text(
                "SELECT l.state, l.lease_expires_at, l.nonce, j.status FROM app.execution_leases l "
                "JOIN app.execution_jobs j ON j.job_id = l.job_id "
                "WHERE l.lease_id = CAST(:l AS uuid) AND l.job_id = CAST(:j AS uuid)"
            ),
            {"l": lease_id, "j": job_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("LEASE_MISMATCH")
    if row["nonce"] != nonce or row["state"] != "active" or row["status"] not in ACTIVE_STATUSES:
        raise ApiError("LEASE_MISMATCH")
    expires = _lease_ttl(now)
    session.execute(
        text(
            "UPDATE app.execution_leases SET lease_expires_at = :e, renewed_at = :n WHERE lease_id = CAST(:l AS uuid)"
        ),
        {"e": expires, "n": now, "l": lease_id},
    )
    return {"lease_id": lease_id, "lease_expires_at": expires.isoformat(), "renewed": True}


def sweep_leases(session: Session, *, now: datetime | None = None) -> dict:
    """§10.4/§12.5 lease expiry sweep on db_now: expire, requeue same identity
    with a new attempt number, or needs_review at the attempt ceiling.

    Finding 14: the lock order matches submit_result  -  the JOB rows are locked
    first (FOR UPDATE), then each job's expired lease; never
    lease-before-job."""
    now = now or db_now(session)
    jobs = (
        session.execute(
            text(
                "SELECT j.job_id, j.status, j.attempt_count, j.pass_label FROM app.execution_jobs j "
                "WHERE EXISTS ("
                "  SELECT 1 FROM app.execution_leases l WHERE l.job_id = j.job_id AND l.state = 'active' "
                "  AND l.lease_expires_at < :n) ORDER BY j.job_id FOR UPDATE"
            ),
            {"n": now},
        )
        .mappings()
        .all()
    )
    out = {"expired_leases": 0, "requeued_jobs": 0, "needs_review": 0}
    for row in jobs:
        job_id = str(row["job_id"])
        lease = (
            session.execute(
                text(
                    "SELECT lease_id, attempt_number FROM app.execution_leases "
                    "WHERE job_id = CAST(:j AS uuid) AND state = 'active' AND lease_expires_at < :n "
                    "ORDER BY attempt_number FOR UPDATE"
                ),
                {"j": job_id, "n": now},
            )
            .mappings()
            .first()
        )
        if lease is None:
            continue
        session.execute(
            text("UPDATE app.execution_leases SET state = 'expired' WHERE lease_id = CAST(:l AS uuid)"),
            {"l": str(lease["lease_id"])},
        )
        out["expired_leases"] += 1
        if str(row["status"]) not in ACTIVE_STATUSES:
            continue
        if int(row["attempt_count"]) >= settings.execution_attempt_ceiling:
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET status = 'needs_review', updated_at = :n WHERE job_id = CAST(:j AS uuid)"
                ),
                {"n": now, "j": job_id},
            )
            _job_event(session, job_id, str(row["status"]), "needs_review", {"reason": "lease_expired_attempt_ceiling"})
            out["needs_review"] += 1
            # Finding 5b: terminal failure of a pass job cancels its sibling.
            if row["pass_label"]:
                from . import judging as _judging

                _judging.handle_pass_terminal_failure(session, job_id, "lease_expired_attempt_ceiling")
        else:
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET status = 'queued', updated_at = :n WHERE job_id = CAST(:j AS uuid)"
                ),
                {"n": now, "j": job_id},
            )
            _job_event(
                session,
                job_id,
                str(row["status"]),
                "queued",
                {"reason": "lease_expired", "attempt": int(lease["attempt_number"])},
            )
            out["requeued_jobs"] += 1
    return out


# --- result submission + validation (§12.6) -------------------------------------


def submit_result(
    session: Session,
    job_id: str,
    *,
    attempt_number: int,
    lease_id: str,
    nonce: str,
    exit_code: int | None,
    output_text: str,
    output_truncated: bool,
    structured_result: dict | None,
    result_hash: str,
    receipt_payload: dict | None = None,
    provenance: dict | None = None,
    timed_out: bool = False,
    now: datetime | None = None,
) -> dict:
    """Validate and record one attempt result. Returns a validation dict.

    A result whose (job, attempt, lease, nonce) do not match an ACTIVE lease,
    or that arrives after the lease acceptance cutoff, is recorded with
    status='stale' as audit evidence and can never overwrite an accepted
    result (§12.5/§12.6). The caller routes accepted results onward by
    task_type (judging / practice completion).
    """
    now = now or db_now(session)
    job = (
        session.execute(
            text(
                "SELECT job_id, status, task_type, attempt_count, submission_id, team_id, artifact_digest, "
                "toolchain_profile_id, priority_class, session_id FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid) FOR UPDATE"
            ),
            {"j": job_id},
        )
        .mappings()
        .first()
    )
    if job is None:
        raise ApiError("NOT_FOUND")
    lease = (
        session.execute(
            text(
                "SELECT lease_id, attempt_number, nonce, state, lease_expires_at FROM app.execution_leases "
                "WHERE job_id = CAST(:j AS uuid) AND attempt_number = :a"
            ),
            {"j": job_id, "a": attempt_number},
        )
        .mappings()
        .first()
    )
    validation: dict = {"job_id": job_id, "attempt_number": attempt_number}
    stale_reason = None
    if lease is None or str(lease["lease_id"]) != str(lease_id) or str(lease["nonce"]) != str(nonce):
        stale_reason = "lease_nonce_mismatch"
    elif str(lease["state"]) != "active":
        stale_reason = f"lease_{lease['state']}"
    elif now > lease["lease_expires_at"]:
        stale_reason = "lease_acceptance_cutoff_passed"
    elif str(job["status"]) not in ACTIVE_STATUSES:
        # NOTE (dead vocabulary): the 0019 CHECK declares ``result_received``
        # and the results CHECK declares ``rejected`` for forward
        # compatibility, but nothing in this build sets them (DDL kept for
        # compat); jobs go dispatched -> accepted/stale/failed/cancelled.
        stale_reason = f"job_status_{job['status']}"
    validation["stale_reason"] = stale_reason
    status = "stale" if stale_reason else "accepted"
    accepted_at = None if stale_reason else now
    if stale_reason:
        # Expired/revoked lease: expire it so the sweep requeues deterministically.
        if lease is not None and str(lease["state"]) == "active":
            session.execute(
                text("UPDATE app.execution_leases SET state = 'expired' WHERE lease_id = CAST(:l AS uuid)"),
                {"l": str(lease["lease_id"])},
            )
    else:
        session.execute(
            text("UPDATE app.execution_leases SET state = 'completed' WHERE lease_id = CAST(:l AS uuid)"),
            {"l": str(lease["lease_id"])},
        )
        session.execute(
            text("UPDATE app.execution_jobs SET status = 'accepted', updated_at = :n WHERE job_id = CAST(:j AS uuid)"),
            {"n": now, "j": job_id},
        )
        _job_event(session, job_id, str(job["status"]), "accepted", {"attempt": attempt_number, "timed_out": timed_out})
    # Deduplicated audit row per (job_id, attempt_number): a late duplicate is
    # never written twice (§12.6); a stale one is retained as evidence.
    receipt = dict(receipt_payload or {})
    receipt.setdefault("job_id", job_id)
    receipt["attempt_number"] = attempt_number
    receipt.setdefault("lease_id", str(lease_id))
    receipt["nonce"] = str(nonce)
    signature = sign_receipt(receipt)
    session.execute(
        text(
            "INSERT INTO app.execution_results (result_id, job_id, attempt_number, lease_id, nonce, status, exit_code, "
            "output_text, output_truncated, output_bytes, structured_result, result_hash, receipt_payload, "
            "receipt_signature, validation, accepted_at, received_at) "
            "VALUES (CAST(:r AS uuid), CAST(:j AS uuid), :a, CAST(:l AS uuid), :n, :st, :ec, :o, :tr, :ob, "
            "CAST(:sr AS jsonb), :rh, CAST(:rp AS jsonb), :sig, CAST(:v AS jsonb), :acc, :now) "
            "ON CONFLICT (job_id, attempt_number) DO NOTHING"
        ),
        {
            "r": str(uuid7()),
            "j": job_id,
            "a": attempt_number,
            "l": lease_id,
            "n": nonce,
            "st": status,
            "ec": exit_code,
            "o": output_text,
            "tr": output_truncated,
            "ob": len(output_text.encode("utf-8")),
            "sr": json.dumps(structured_result) if structured_result is not None else None,
            "rh": result_hash,
            "rp": json.dumps(receipt),
            "sig": signature,
            "v": json.dumps(validation),
            "acc": accepted_at,
            "now": now,
        },
    )
    if not stale_reason:
        prov = dict(provenance or {})
        session.execute(
            text(
                "INSERT INTO app.execution_provenance (id, job_id, attempt_number, worker_id, certificate_fingerprint, "
                "artifact_digest, toolchain_profile_digest, runtime_image_digest, cache_manifest_hash, "
                "container_config_hash, started_at, ended_at, resource_use, result_schema_version, "
                "canonical_result_hash, receipt_signature) "
                "VALUES (CAST(:i AS uuid), CAST(:j AS uuid), :a, :w, :cf, :ad, :tp, :ri, :cm, :cc, :sa, :ea, "
                "CAST(:ru AS jsonb), 'v1', :crh, :sig) ON CONFLICT (job_id, attempt_number) DO NOTHING"
            ),
            {
                "i": str(uuid7()),
                "j": job_id,
                "a": attempt_number,
                "w": prov.get("worker_id", "fallback-vm"),
                "cf": prov.get("certificate_fingerprint", ""),
                "ad": str(job["artifact_digest"] or ""),
                "tp": prov.get("toolchain_profile_digest", str(job["toolchain_profile_id"] or "")),
                "ri": prov.get("runtime_image_digest", ""),
                "cm": prov.get("cache_manifest_hash", ""),
                "cc": prov.get("container_config_hash", ""),
                "sa": prov.get("started_at"),
                "ea": prov.get("ended_at"),
                "ru": json.dumps(prov.get("resource_use", {})),
                "crh": result_hash,
                "sig": signature,
            },
        )
    validation["status"] = status
    validation["task_type"] = str(job["task_type"])
    validation["receipt_signature"] = signature
    return validation


def cancel_job(
    session: Session,
    job_id: str,
    *,
    actor_id: str | None,
    reason: str,
    now: datetime | None = None,
    grace_s: int | None = None,
) -> dict:
    """§10.4/§12.4 cancellation: graceful grace period, then forced; the lease
    is revoked and later output is ignored. An already-accepted result stays
    accepted (§13.4)."""

    now = now or db_now(session)
    job = (
        session.execute(
            text("SELECT status FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid) FOR UPDATE"),
            {"j": job_id},
        )
        .mappings()
        .first()
    )
    if job is None:
        raise ApiError("NOT_FOUND")
    if str(job["status"]) in TERMINAL_STATUSES:
        return {"job_id": job_id, "cancelled": False, "reason": f"already_{job['status']}"}
    lease = (
        session.execute(
            text(
                "SELECT lease_id, nonce, attempt_number FROM app.execution_leases "
                "WHERE job_id = CAST(:j AS uuid) AND state = 'active'"
            ),
            {"j": job_id},
        )
        .mappings()
        .first()
    )
    session.execute(
        text("UPDATE app.execution_jobs SET status = 'cancelled', updated_at = :n WHERE job_id = CAST(:j AS uuid)"),
        {"n": now, "j": job_id},
    )
    if lease is not None:
        session.execute(
            text("UPDATE app.execution_leases SET state = 'revoked' WHERE lease_id = CAST(:l AS uuid)"),
            {"l": str(lease["lease_id"])},
        )
    _job_event(session, job_id, str(job["status"]), "cancelled", {"reason": reason, "actor": actor_id})
    grace = settings.execution_cancellation_grace_s if grace_s is None else grace_s
    cancelled_running = False
    try:
        cancelled_running = get_executor().cancel(job_id, graceful_s=grace)
    except ApiError:
        cancelled_running = False
    return {"job_id": job_id, "cancelled": True, "grace_s": grace, "was_running": cancelled_running}


def requeue_job(
    session: Session, job_id: str, *, actor_id: str | None, reason: str, now: datetime | None = None
) -> dict:
    """Finding 27 (backend half): organizer requeue of a stalled job.

    Allowed from failed/stale/cancelled/needs_review back to queued with the
    attempt count preserved; the transition is audited like every other one
    (§12.4). A requeued pass_b has its held marker cleared only when pass_a is
    already durably accepted."""
    now = now or db_now(session)
    job = (
        session.execute(
            text("SELECT status, pass_label FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid) FOR UPDATE"),
            {"j": job_id},
        )
        .mappings()
        .first()
    )
    if job is None:
        raise ApiError("NOT_FOUND")
    if str(job["status"]) not in ("failed", "stale", "cancelled", "needs_review"):
        raise ApiError(
            "VALIDATION_ERROR",
            details={
                "status": f"job is {job['status']}; only failed/stale/cancelled/needs_review jobs can be requeued"
            },
        )
    session.execute(
        text("UPDATE app.execution_jobs SET status = 'queued', updated_at = :n WHERE job_id = CAST(:j AS uuid)"),
        {"n": now, "j": job_id},
    )
    if str(job["pass_label"] or "") == "pass_b":
        # keep the §9 gate: release only if pass_a is durably accepted
        accepted = session.execute(
            text(
                "SELECT 1 FROM app.judging_passes WHERE submission_id = ("
                "  SELECT submission_id FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid)) "
                "AND pass_label = 'pass_a'"
            ),
            {"j": job_id},
        ).first()
        if accepted is not None:
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET output_policy = CAST(:op AS jsonb) WHERE job_id = CAST(:j AS uuid)"
                ),
                {"op": json.dumps({}), "j": job_id},
            )
    _job_event(session, job_id, str(job["status"]), "queued", {"reason": reason, "actor": actor_id})
    return {"job_id": job_id, "requeued": True, "from_status": str(job["status"])}


# --- §13.2 capacity state machine ------------------------------------------------


def record_worker_heartbeat(session: Session, worker_id: str, *, now: datetime | None = None) -> None:
    now = now or db_now(session)
    session.execute(
        text(
            "UPDATE app.execution_workers SET last_heartbeat_at = :n, updated_at = :n "
            "WHERE worker_id = :w AND compute_state NOT IN ('revoked','quarantined')"
        ),
        {"n": now, "w": worker_id},
    )


def fallback_healthy(session: Session, *, now: datetime | None = None) -> bool:
    """Two missed 10 s heartbeats (~20 s) mark the fallback unavailable (§13.2)."""
    now = now or db_now(session)
    row = session.execute(
        text("SELECT last_heartbeat_at FROM app.execution_workers WHERE worker_id = 'fallback-vm'")
    ).first()
    if row is None or row[0] is None:
        return False
    cutoff = now - timedelta(
        seconds=settings.execution_heartbeat_interval_s * settings.execution_heartbeat_missed_limit
    )
    return row[0] >= cutoff


def _laptop_capacity(session: Session, toolchain_key: str | None = None) -> float:
    """Measured sustainable laptop capacity C(key) (O18): ready, non-revoked,
    verified capability, inference-free attestation, fresh heartbeat
    (§12.2/§12.7), scaled by the approved utilization factor. Laptops are
    treated as absent while the tier is disabled."""
    if not flag_enabled("flag_laptop_tier_enabled"):
        return 0.0
    params: dict = {"n": settings.execution_heartbeat_interval_s * settings.execution_heartbeat_missed_limit}
    key_filter = "AND c.toolchain_key = :k" if toolchain_key else ""
    if toolchain_key:
        params["k"] = toolchain_key
    row = session.execute(
        text(
            "SELECT COALESCE(sum(w.execution_slots), 0) FROM app.execution_workers w "  # nosec B608 - key_filter is "" or the fixed "AND c.toolchain_key = :k" fragment; the value binds as a param
            "JOIN app.execution_worker_capabilities c ON c.worker_id = w.worker_id "
            "WHERE w.vm_role = 'laptop' AND w.compute_state IN ('ready','busy') "
            "AND w.execution_slots > 0 AND w.no_inference_attested "
            "AND (w.last_heartbeat_at IS NOT NULL AND w.last_heartbeat_at >= clock_timestamp() - (:n || ' seconds')::interval) "
            "AND c.verified " + key_filter
        ),
        params,
    ).scalar_one()
    # §12.7: measured sustainable slots after OS/runtime headroom; the approved
    # utilization factor is a dispatch-time concern (§12.7) and never masks a
    # capacity loss in the state machine below.
    return float(row)


def _set_capacity(
    session: Session,
    scope: str,
    scope_key: str,
    state: str,
    reason: str,
    *,
    laptop_slots: int,
    fallback_healthy: bool,
    now: datetime,
) -> None:
    row = session.execute(
        text(
            "SELECT state, laptop_capacity_slots FROM app.execution_capacity_state WHERE scope = :s AND scope_key = :k FOR UPDATE"
        ),
        {"s": scope, "k": scope_key},
    ).first()
    if row is None:
        session.execute(
            text(
                "INSERT INTO app.execution_capacity_state (scope, scope_key, state, reason, laptop_capacity_slots, "
                "fallback_healthy, last_transition_at) VALUES (:s, :k, :st, :r, :ls, :fh, :n)"
            ),
            {
                "s": scope,
                "k": scope_key,
                "st": state,
                "r": reason,
                "ls": laptop_slots,
                "fh": fallback_healthy,
                "n": now,
            },
        )
        return
    if str(row[0]) != state or int(row[1] or 0) != int(laptop_slots):
        session.execute(
            text(
                "UPDATE app.execution_capacity_state SET state = :st, reason = :r, laptop_capacity_slots = :ls, "
                "fallback_healthy = :fh, last_transition_at = :n, updated_at = :n WHERE scope = :s AND scope_key = :k"
            ),
            {
                "st": state,
                "r": reason,
                "ls": laptop_slots,
                "fh": fallback_healthy,
                "n": now,
                "s": scope,
                "k": scope_key,
            },
        )


def _state_for_key(session: Session, key: str, capacity: float, fallback_healthy: bool) -> tuple[str, str, int]:
    """§13.2 per-key state against the APPROVED reserve (§12.4).

    The approved reserve is the per-key reserve recorded at the last ``normal``
    evaluation (``laptop_capacity_slots``); the §12.4 formula
    ``R_key = min(C_key, max(1, ceil(0.8 * C_key)))`` re-arms it whenever
    capacity meets the reserve. Worker loss that drops a key below its stored
    reserve but not to zero -> ``degraded``; zero capacity -> ``fallback`` /
    ``unavailable`` by fallback health. Returns (state, reason, approved_reserve).
    """
    import math

    prev = session.execute(
        text(
            "SELECT laptop_capacity_slots FROM app.execution_capacity_state WHERE scope = 'toolchain_key' AND scope_key = :k"
        ),
        {"k": key},
    ).first()
    approved_reserve = int(prev[0]) if prev and prev[0] else None
    formula_reserve = int(min(capacity, max(1, math.ceil(0.8 * capacity)))) if capacity > 0 else 0
    if approved_reserve is None or capacity >= approved_reserve:
        reserve = formula_reserve
        return "normal", "laptop capacity meets the official reserve", reserve
    # The APPROVED reserve survives the degradation: a later partial recovery
    # is still measured against it (§13.4 failback keeps the reserve honest).
    if capacity > 0:
        return "degraded", "worker loss reduced a required key below its reserve; throttling practice", approved_reserve
    if fallback_healthy:
        return "fallback", "no ready laptop capacity for this key; routing to the isolated fallback", approved_reserve
    return (
        "unavailable",
        "two missed heartbeats (~20 s): neither laptop nor fallback capacity is healthy",
        approved_reserve,
    )


def evaluate_capacity(session: Session, *, now: datetime | None = None) -> dict:
    """Compute + persist global and per-toolchain-key capacity states (§13.2).

    With the laptop tier disabled, laptops are absent: ``normal`` means a
    healthy fallback and there is no laptop capacity to reroute to (§13.1);
    ``degraded``/``fallback`` arise only while the tier is enabled.
    """
    now = now or db_now(session)
    fb_healthy = fallback_healthy(session, now=now)
    tier_on = flag_enabled("flag_laptop_tier_enabled")
    keys = [
        str(r[0])
        for r in session.execute(
            text("SELECT toolchain_profile_id FROM app.toolchain_profiles WHERE status = 'ready'")
        ).all()
    ]
    per_key: dict[str, dict] = {}
    capacity_total = 0.0
    any_below_reserve = False
    for key in keys:
        capacity = _laptop_capacity(session, toolchain_key=key)
        capacity_total = max(capacity_total, capacity)
        if tier_on:
            state, reason, reserve = _state_for_key(session, key, capacity, fb_healthy)
        else:
            # §13.1: with laptops absent, normal means a healthy fallback.
            state, reason, reserve = (
                ("normal", "healthy fallback (laptops absent, §13.1)", 0)
                if fb_healthy
                else ("unavailable", "two missed heartbeats (~20 s): fallback unhealthy", 0)
            )
        any_below_reserve = any_below_reserve or state in ("degraded", "fallback")
        _set_capacity(
            session, "toolchain_key", key, state, reason, laptop_slots=reserve, fallback_healthy=fb_healthy, now=now
        )
        per_key[key] = {"state": state, "capacity": capacity, "approved_reserve": reserve}
    if not tier_on:
        global_state, global_reason, global_reserve = (
            ("normal", "healthy fallback (laptops absent, §13.1)", 0)
            if fb_healthy
            else ("unavailable", "two missed heartbeats (~20 s): fallback unhealthy", 0)
        )
    elif capacity_total <= 0:
        global_state, global_reason, global_reserve = (
            ("fallback", "no ready laptop execution capacity; official first on the fallback", 0)
            if fb_healthy
            else ("unavailable", "two missed heartbeats (~20 s): neither laptop nor fallback capacity is healthy", 0)
        )
    elif any_below_reserve:
        global_state, global_reason, global_reserve = (
            "degraded",
            "a required toolchain key is below its reserve; rerouting/throttling",
            int(capacity_total),
        )
    else:
        global_state, global_reason, global_reserve = (
            "normal",
            "ready laptop capacity meets the approved reserve",
            int(capacity_total),
        )
    _set_capacity(
        session,
        "global",
        "",
        global_state,
        global_reason,
        laptop_slots=global_reserve,
        fallback_healthy=fb_healthy,
        now=now,
    )
    return {"global": global_state, "keys": per_key}


def current_capacity_state(session: Session, *, now: datetime | None = None) -> dict:
    now = now or db_now(session)
    rows = session.execute(text("SELECT scope, scope_key, state FROM app.execution_capacity_state")).all()
    out = {"global": "unavailable", "keys": {}}
    for scope, key, state in rows:
        if scope == "global":
            out["global"] = str(state)
        else:
            out["keys"][str(key)] = str(state)
    return out


# --- dispatch scan + in-process attempt execution -------------------------------


def _build_attempt_request(envelope: dict) -> AttemptRequest:
    command = list(envelope["command"])
    if not command and envelope["task_type"] == "practice_command":
        raise ApiError("COMMAND_NOT_ALLOWED", details={"reason": "empty command template"})
    if not command:
        # §12.3: profiles without a complete command template are not
        # schedulable; dispatch refused before execution.
        raise ApiError("TOOLCHAIN_UNAVAILABLE", details={"reason": "profile has no command template"})
    return AttemptRequest(
        job_id=envelope["job_id"],
        attempt_number=envelope["attempt_number"],
        lease_id=envelope["lease_id"],
        nonce=envelope["nonce"],
        artifact_ref=envelope["input_reference"] or f"artifact:{envelope['artifact_digest']}",
        # Finding (artifact resolver): the executors receive the RESOLVED host
        # bundle directory; a logical artifact_ref is never mounted.
        bundle_host_dir=envelope.get("bundle_host_dir"),
        toolchain_profile_id=envelope["toolchain_profile_id"],
        image_ref=envelope["image_ref"],
        command=command,
        wall_limit_s=int(envelope["wall_limit_s"]),
        output_cap_bytes=int(envelope["output_cap_bytes"]),
        env={},
        cwd="/",
    )


def _mark_running(job_id: str) -> None:
    """§12.4 vocabulary: dispatched -> running when the attempt actually starts
    (a short transaction before execution; a crash here leaves the lease to
    expire and the sweep recovers deterministically)."""
    from ..db import app_session

    with app_session() as session:
        row = session.execute(
            text("SELECT status FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid) FOR UPDATE"),
            {"j": job_id},
        ).first()
        if row is not None and str(row[0]) == "dispatched":
            session.execute(
                text(
                    "UPDATE app.execution_jobs SET status = 'running', updated_at = clock_timestamp() WHERE job_id = CAST(:j AS uuid)"
                ),
                {"j": job_id},
            )
            _job_event(session, job_id, "dispatched", "running", {"worker": "fallback-vm"})


def run_and_record(envelope: dict) -> dict:
    """Run one dispatched attempt OUTSIDE any database transaction, then
    record + validate the result in a fresh transaction (at-least-once: a
    crash before recording leaves an expiring lease the sweep recovers)."""

    _mark_running(envelope["job_id"])
    request = _build_attempt_request(envelope)
    executor = get_executor()
    try:
        result = executor.run_attempt(request)
        output = result.output_text
        result_hash = hashlib.sha256(output.encode("utf-8")).hexdigest()
        receipt = {
            "worker_id": "fallback-vm",
            "certificate_fingerprint": "",
            "job_id": envelope["job_id"],
            "attempt_number": envelope["attempt_number"],
            "lease_id": envelope["lease_id"],
            "nonce": envelope["nonce"],
            "artifact_digest": envelope["artifact_digest"],
            "toolchain_profile_digest": envelope["toolchain_profile_id"],
            "runtime_image_digest": result.image_digest,
            "signed_local_cache_manifest_hash": "",
            "resource_use": result.resource_use,
            "result_schema_version": "v1",
        }
        structured = {
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "cancelled": result.cancelled,
            "output_truncated": result.output_truncated,
        }
        # Finding (per_test/points contract): the runner's validated judge
        # block (per_test dict + points int) rides on the executor flags; an
        # invalid block was already dropped by the executor parser.
        if result.structured_output:
            structured.update(result.structured_output)
        from ..db import app_session

        with app_session() as session:
            validation = submit_result(
                session,
                envelope["job_id"],
                attempt_number=envelope["attempt_number"],
                lease_id=envelope["lease_id"],
                nonce=envelope["nonce"],
                exit_code=result.exit_code,
                output_text=output,
                output_truncated=result.output_truncated,
                structured_result=structured,
                result_hash=result_hash,
                receipt_payload=receipt,
                timed_out=result.timed_out,
                provenance={
                    "worker_id": "fallback-vm",
                    "runtime_image_digest": result.image_digest,
                    "container_config_hash": result.container_config_hash,
                    "started_at": None,
                    "ended_at": None,
                    "resource_use": result.resource_use,
                },
            )
            if validation["status"] == "accepted":
                _route_accepted(session, envelope, validation, result, structured)
        return validation
    finally:
        # Finding (artifact resolver): the per-attempt bundle directory is
        # bounded cleanup; a crash still removes it after the attempt.
        cleanup_bundle_dir(envelope.get("bundle_host_dir"))


def _route_accepted(session: Session, envelope: dict, validation: dict, result, structured: dict | None = None) -> None:
    """Route an accepted result to its task-specific completion handler."""
    from . import judging, practice

    if envelope["task_type"] == "official_deterministic":
        judging.record_accepted_pass(
            session,
            job_id=envelope["job_id"],
            attempt_number=envelope["attempt_number"],
            pass_label=str(envelope.get("pass_label") or ""),
            submission_id=envelope.get("submission_id"),
            exit_code=result.exit_code,
            # Finding (per_test/points contract): the FULL structured result
            # (flags + validated judge block) is what the verdict comparison
            # and the per-test points read.
            structured_result=structured or {"exit_code": result.exit_code, "timed_out": result.timed_out},
            output_text=result.output_text,
            image_digest=result.image_digest,
            container_config_hash=result.container_config_hash,
            timing=result.resource_use,
            receipt_signature=validation["receipt_signature"],
            artifact_digest=envelope["artifact_digest"],
        )
    elif envelope["task_type"] == "practice_command":
        practice.record_practice_completion(
            session,
            job_id=envelope["job_id"],
            exit_code=result.exit_code,
            output_text=result.output_text,
            output_truncated=result.output_truncated,
            timed_out=result.timed_out,
        )


def execution_cycle(*, run_attempts: bool = True) -> dict:
    """One worker leader-cycle step: sweep expired leases, re-evaluate the
    capacity state machine, dispatch the next eligible job onto the single
    fallback slot, execute + record it. Returns a summary for the health log."""
    from ..db import app_session

    summary: dict = {"dispatched": None, "sweep": None, "capacity": None}
    with app_session() as session:
        summary["sweep"] = sweep_leases(session)
        summary["capacity"] = evaluate_capacity(session)
    if not flag_enabled("flag_execution_enabled"):
        return summary
    with app_session() as session:
        # Finding 5d (§12.4): an arriving official job pre-empts a running
        # practice attempt BEFORE dispatch  -  bounded graceful cancellation
        # (default 2 s, §10.4), then forced, inside the leader cycle.
        summary["preempted_practice"] = preempt_practice_for_official(session)
        envelope = dispatch_one(session)
    if envelope is None:
        return summary
    summary["dispatched"] = envelope["job_id"]
    if run_attempts:
        summary["result"] = run_and_record(envelope)
    return summary


def preempt_practice_for_official(session: Session, *, now: datetime | None = None) -> int:
    """§12.4: when official demand exists and practice holds the slot, the
    active practice attempt receives a bounded graceful cancellation (default
    2 s), then forced; partial output is marked cancelled and never accepted
    as an official result."""
    official_waiting = session.execute(
        text(
            "SELECT count(*) FROM app.execution_jobs WHERE status = 'queued' AND priority_class = 'P1_OFFICIAL_DETERMINISTIC'"
        )
    ).scalar_one()
    if not int(official_waiting):
        return 0
    rows = session.execute(
        text(
            "SELECT j.job_id FROM app.execution_jobs j JOIN app.execution_leases l ON l.job_id = j.job_id "
            "WHERE l.state = 'active' AND j.status IN ('dispatched','running') AND j.priority_class = 'P2_PRACTICE'"
        )
    ).all()
    cancelled = 0
    for (job_id,) in rows:
        result = cancel_job(session, str(job_id), actor_id=None, reason="official_preemption", now=now)
        if result["cancelled"]:
            cancelled += 1
    return cancelled
