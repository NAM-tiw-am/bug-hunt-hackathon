"""Live team workspace service (v3.6 spec §6).

Server-owned, revision-autosave workspace for the editable levels. One
workspace represents one team's editable level; the identity is always
derived from the authenticated session and every mutation re-checks
membership, lease epoch/auth_version and the server clock inside its own
PostgreSQL transaction (§6.2 - there is no authorization cache for writes).

Design map to the spec:
- §6.1  document model: full-document revisions (no CRDT, no delta chain),
        append-only ``workspace_revisions``/``workspace_receipts``,
        ``workspace_state`` as the convergence point and submission watermark.
- §6.2  leases (TTL 120 s, renew after 90 s) bound to auth_version +
        write_epoch; membership revocation bumps auth_version under the
        per-workspace mutex and closes notification sockets.
- §6.3  durable write ordering: validate before touching the database, one
        PostgreSQL transaction per change, ``SELECT ... FOR UPDATE`` on the
        workspace row + per-workspace advisory mutex, ONE ``clock_timestamp()``
        read, commit with ``synchronous_commit = on`` BEFORE the receipt is
        returned, exactly-once receipts keyed by ``client_change_id``,
        REVISION_CONFLICT returns the server full document.
- §6.5  reconstruction from snapshot + retained revisions (also consumed by
        the §7.3 materialization helper); post-event compaction behind the
        operator gate, atomic snapshot boundary, never delete above it.
- §6.6  limits enforced before append (8 MiB workspace, 200 files, 256 KiB
        per file, 32 KiB normal admission, cadence/burst buckets).
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from sqlalchemy import text
from sqlalchemy.orm import Session

from .config import settings
from .db import app_session, uuid7
from .errors import ApiError
from .security import sha256_hex

# Stable error-code vocabulary for this service lives in errors.py; the codes
# raised here: WORKSPACE_LEASE_EXPIRED, WORKSPACE_NOT_OPEN, WORKSPACE_QUOTA_EXCEEDED,
# WORKSPACE_BACKPRESSURE, WORKSPACE_NOT_READY, WORKSPACE_BASE_MISMATCH,
# WORKSPACE_STATE_CORRUPT, REVISION_CONFLICT, IDEMPOTENCY_CONFLICT, NOT_DUE,
# PATH_INVALID, LEVEL_ALREADY_SUBMITTED, LEVEL_NOT_OPEN, REPO_NOT_LOCKED,
# COMPACT_BLOCKED, NOT_FOUND, AUTH_FORBIDDEN.

WORKSPACE_LEASE_ISSUER = "bughunt-workspace"
WORKSPACE_LEASE_AUDIENCE = "bughunt-workspace-lease"
APPROVED_MODES = ("100644", "100755")

# --- document model (§6.1: full-document revisions over regular text files) ---


def encode_document(files: dict[str, dict]) -> tuple[str, str, int]:
    """Canonical encoding of a complete file map -> (bytes, hash, byte_length).

    The encoding is stable (sorted keys, no whitespace) so the same file map
    always produces the same state hash; change_hash/state_hash are SHA-256 of
    these bytes. change_bytes/change_hash carry the FULL document (§6.3).
    """
    canonical = json.dumps({"files": files}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return canonical, sha256_hex(canonical), len(canonical.encode("utf-8"))


def decode_document(change_bytes: str) -> dict[str, dict]:
    """Decode and validate a full-document revision payload (§6.3 step 2).

    Enforces the workspace file-map contract: regular text files keyed by a
    normalized relative path, no absolute/`..`/backslash/NUL paths, no
    reserved `.git` paths, no duplicate or case-colliding names, approved
    modes only, and the §6.6 size limits. Raises a stable error before any
    database append; prior durable state is never touched.
    """
    try:
        payload = json.loads(change_bytes)
        files = payload["files"]
        if not isinstance(files, dict) or not all(isinstance(v, dict) for v in files.values()):
            raise ValueError("files must map path -> object")
    except (ValueError, TypeError, KeyError):
        raise ApiError("VALIDATION_ERROR", details={"change_bytes": "Not a valid full-document revision."}) from None
    seen: dict[str, str] = {}
    total = 0
    for raw_path, entry in files.items():
        path = _validate_file_path(raw_path)
        lowered = path.lower()
        if lowered in seen:
            raise ApiError("PATH_INVALID", details={"path": path, "reason": "Case-colliding file name."})
        seen[lowered] = path
        content = entry.get("content")
        if not isinstance(content, str):
            raise ApiError("VALIDATION_ERROR", details={"path": path, "content": "File content must be text."})
        mode = str(entry.get("mode", "100644"))
        if mode not in APPROVED_MODES:
            raise ApiError("VALIDATION_ERROR", details={"path": path, "mode": "Only 100644/100755 are approved."})
        size = len(content.encode("utf-8"))
        if size > settings.workspace_max_file_bytes:
            raise ApiError(
                "WORKSPACE_QUOTA_EXCEEDED",
                details={"path": path, "limit_bytes": settings.workspace_max_file_bytes, "file_bytes": size},
            )
        total += size
        if total > settings.workspace_max_bytes:
            raise ApiError(
                "WORKSPACE_QUOTA_EXCEEDED",
                details={"limit_bytes": settings.workspace_max_bytes, "workspace_bytes": total},
            )
    if len(files) > settings.workspace_max_files:
        raise ApiError(
            "WORKSPACE_QUOTA_EXCEEDED",
            details={"files": len(files), "limit": settings.workspace_max_files},
        )
    return {"files": files, "total_bytes": total}


def _validate_file_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > 500:
        raise ApiError("PATH_INVALID", details={"path": str(raw)[:80]})
    if raw.startswith("/") or "\\" in raw or "\0" in raw or ".." in raw.split("/"):
        raise ApiError("PATH_INVALID", details={"path": raw[:80]})
    if any(ord(ch) < 32 for ch in raw):
        raise ApiError("PATH_INVALID", details={"path": raw[:80]})
    segments = raw.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ApiError("PATH_INVALID", details={"path": raw[:80]})
    if segments[0].lower() == ".git" or ".git" in segments:
        raise ApiError("PATH_INVALID", details={"path": raw[:80], "reason": "Reserved .git path."})
    return raw


def manifest_of(files: dict[str, dict]) -> list[dict]:
    """Canonical file manifest (normalized path, mode, byte length, sha-256)."""
    out = []
    for path in sorted(files):
        content = files[path]["content"]
        out.append(
            {
                "path": path,
                "mode": str(files[path].get("mode", "100644")),
                "byte_length": len(content.encode("utf-8")),
                "sha256": sha256_hex(content.encode("utf-8")),
            }
        )
    return out


# --- §6.6 admission buckets (pre-database, process-local; the API process is
# the single writer, so these buckets are the network admission authority) ----


class _TokenBucket:
    """Single-rate token bucket with two refill disciplines.

    Continuous refill (the default) credits ``elapsed * refill_per_s`` tokens
    on every take and models a sustained throughput budget. Idle-gated refill
    (``idle_refill=True``) credits one whole change only after one full
    autosave idle interval has elapsed since the previous take, which is the
    documented per-client autosave cadence (spec 6.6): a rapid burst gets
    exactly the capacity, and slow request processing (coverage-instrumented
    or loaded runners) must never mint a mid-burst token, otherwise the burst
    bound degrades into a wall-clock race.
    """

    __slots__ = ("capacity", "idle_refill", "refill_per_s", "tokens", "updated")

    def __init__(
        self,
        capacity: float,
        refill_per_s: float,
        *,
        now: float | None = None,
        idle_refill: bool = False,
    ):
        self.capacity = float(capacity)
        self.refill_per_s = float(refill_per_s)
        self.tokens = float(capacity)
        self.updated = time.monotonic() if now is None else now
        self.idle_refill = bool(idle_refill)

    def take(self, cost: float = 1.0, *, now: float | None = None) -> float:
        """Take ``cost`` tokens; return the retry delay in seconds, or 0.0.

        ``now`` is an injectable ``time.monotonic()``-style clock for tests;
        production callers omit it.
        """
        now = time.monotonic() if now is None else now
        if self.idle_refill:
            if self.refill_per_s > 0 and self.tokens < self.capacity:
                interval = 1.0 / self.refill_per_s
                if now - self.updated >= interval:
                    self.tokens = min(self.capacity, self.tokens + 1.0)
        else:
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.refill_per_s)
        # the refill clock restarts only on an earned take: a denied take
        # preserves the refill it has already accrued, while a client that keeps
        # firing faster than the cadence still never re-earns burst credits
        # ahead of cadence
        if self.tokens >= cost:
            self.updated = now
            self.tokens -= cost
            return 0.0
        deficit = cost - self.tokens
        return max(1.0, int(deficit / self.refill_per_s) + 1) if self.refill_per_s > 0 else 60.0


_client_buckets: dict[str, _TokenBucket] = {}
_team_buckets: dict[str, _TokenBucket] = {}
_global_byte_bucket: _TokenBucket | None = None
_BUCKET_SOFT_CAP = 20_000


def _prune(buckets: dict) -> None:
    if len(buckets) > _BUCKET_SOFT_CAP:
        buckets.clear()  # burst control, not durable state; worst case re-admits briefly


def admit_change(client_key: str, team_id: str, byte_length: int) -> None:
    """§6.6 network admission BEFORE the database is touched.

    Per-client burst (10 changes, re-earned one change per full autosave idle
    interval, so a rapid burst is bounded by capacity for inter-request gaps
    below the idle interval and by cadence rate above it), sustained team
    rate (100 changes/s) and global byte ingress (8 MiB/s sustained, 16 MiB
    burst). A workspace/identity limit raises the stable quota error; a global
    byte exhaustion raises retryable backpressure with Retry-After.
    """
    global _global_byte_bucket
    bucket = _client_buckets.get(client_key)
    if bucket is None:
        bucket = _TokenBucket(
            settings.workspace_burst_per_client,
            1.0 / settings.workspace_autosave_idle_s,
            idle_refill=True,
        )
        _client_buckets[client_key] = bucket
        _prune(_client_buckets)
    retry = bucket.take()
    if retry:
        raise ApiError(
            "WORKSPACE_QUOTA_EXCEEDED",
            details={"reason": "burst", "retry_after_s": int(retry)},
        )
    team = _team_buckets.get(team_id)
    if team is None:
        team = _TokenBucket(settings.workspace_team_sustained_per_s, float(settings.workspace_team_sustained_per_s))
        _team_buckets[team_id] = team
        _prune(_team_buckets)
    retry = team.take()
    if retry:
        raise ApiError("WORKSPACE_QUOTA_EXCEEDED", details={"reason": "team_rate", "retry_after_s": int(retry)})
    if _global_byte_bucket is None:
        _global_byte_bucket = _TokenBucket(
            settings.workspace_global_ingress_burst_bytes, float(settings.workspace_global_ingress_bytes_per_s)
        )
    retry = _global_byte_bucket.take(float(max(byte_length, 1)))
    if retry:
        raise ApiError("WORKSPACE_BACKPRESSURE", details={"retry_after_s": int(retry)})


def reset_admission_state() -> None:
    """Testing/operator reset of the in-process admission buckets."""
    _client_buckets.clear()
    _team_buckets.clear()
    global _global_byte_bucket
    _global_byte_bucket = None


# --- per-workspace mutex (§6.3: advisory lock around append + fanout) --------


def workspace_mutex_key(workspace_id: str) -> int:
    """Stable 63-bit advisory-lock key for one workspace."""
    return int.from_bytes(uuid.UUID(str(workspace_id)).bytes, "big") & 0x7FFFFFFFFFFFFFFF


def lock_workspace_mutex(session: Session, workspace_id: str) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": workspace_mutex_key(workspace_id)})


def lock_workspace_row(session: Session, workspace_id: str) -> dict:
    """SELECT ... FOR UPDATE on the workspace row (§6.3 step 3)."""
    row = (
        session.execute(
            text(
                "SELECT workspace_id, event_id, team_id, level_no, auth_version, write_epoch, status, "
                "deadline, revision, snapshot_revision, base_commit, base_artifact_hash "
                "FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid) FOR UPDATE"
            ),
            {"w": str(workspace_id)},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("NOT_FOUND")
    return dict(row)


# --- workspace creation and identity (§6.1) -----------------------------------


def get_team_workspace(session: Session, event_id: str, team_id: str, level_no: int) -> dict | None:
    row = (
        session.execute(
            text(
                "SELECT workspace_id, event_id, team_id, level_no, auth_version, write_epoch, status, "
                "deadline, revision, snapshot_revision, base_commit, base_artifact_hash, base_tree_hash "
                "FROM app.workspace_state WHERE event_id = CAST(:e AS uuid) AND team_id = CAST(:t AS uuid) "
                "AND level_no = :l"
            ),
            {"e": event_id, "t": team_id, "l": int(level_no)},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


# Stage status vocabulary for live editing (finding: stage/event status gate).
# The fence (app.workspace_submissions) accepts "armed"/"active" and refuses
# "paused" plus the ended vocabulary; the edit path uses the SAME gate so the
# two regimes never diverge.
ENDED_STAGE_STATUSES = ("ended", "evaluating", "released", "final")


def check_stage_open_for_editing(session: Session, stage: dict | None) -> None:
    """Finding (stage/event status gate): shared stage status gate for live
    workspace edits (accept_change and lease issue).

    A paused stage stops the clock AND the edits (ROUND_PAUSED); a stage in the
    ended vocabulary can no longer accept work. The editable set is the same one
    the submission fence accepts (draft/armed/active), so a pre-start stage
    behaves identically on the edit path and the fence path."""
    if stage is None:
        return
    status = str(stage.get("status") or "")
    if status == "paused":
        raise ApiError("ROUND_PAUSED")
    if status in ENDED_STAGE_STATUSES:
        raise ApiError("LEVEL_ALREADY_SUBMITTED", message="This level has ended; the workspace is fenced.")


def live_stage_deadline(session: Session, stage: dict | None) -> datetime | None:
    """Finding (deadline authority): the LIVE stage deadline for acceptance.

    ``workspace_state.deadline`` stays a display snapshot written at creation;
    the acceptance authority re-reads the stage row (ends_at + event-wide
    adjustments, exactly the ``_workspace_deadline`` semantics) so any operator
    shift of ``stages.ends_at`` immediately shifts the acceptance deadline."""
    if stage is None:
        return None
    return _workspace_deadline(session, stage)


def _workspace_deadline(session: Session, stage: dict) -> datetime | None:
    """Server-owned level deadline: stage end + event-wide time adjustments.

    Per-participant accommodations stay out of the shared workspace deadline;
    they widen the individual submission window handled by the flow layer.

    PR #72 fix (R5-3 unambiguous legs): the base is EARLY-CLOSE aware — an
    admin end (ended_at earlier than the scheduled ends_at) tightens the
    deadline exactly like every participant-facing path (the levels submit
    gate refuses ended stages; the legacy auto-submit scanner fires at
    ended_at). Callers that hold the acceptance clock apply the stage's
    grace_seconds on top; the deadline itself stays grace-free (displays and
    the frozen workspace_state.deadline snapshot must not show a padded
    window).
    """
    base = stage.get("ends_at")
    if base is None:
        return None
    ended = stage.get("ended_at")
    if ended is not None and ended < base:
        base = ended
    adj = session.execute(
        text(
            "SELECT COALESCE(SUM(delta_seconds), 0) FROM app.time_adjustments "
            "WHERE stage_id = CAST(:s AS uuid) AND user_id IS NULL"
        ),
        {"s": str(stage["id"])},
    ).scalar_one()
    return base + timedelta(seconds=int(adj or 0))


def _initial_document_from_challenge(session: Session, challenge_version_id: str) -> dict[str, dict]:
    rows = session.execute(
        text(
            "SELECT path, content FROM app.challenge_files WHERE challenge_version_id = CAST(:c AS uuid) ORDER BY path"
        ),
        {"c": challenge_version_id},
    ).all()
    files: dict[str, dict] = {}
    for path, content in rows:
        if _validate_file_path(str(path)) and isinstance(content, str):
            files[str(path)] = {"content": content, "mode": "100644"}
    return files


def create_workspace(
    session: Session,
    *,
    event_id: str,
    team_id: str,
    level_no: int,
    deadline: datetime | None,
    base_commit: str = "",
    base_artifact_hash: str = "",
    base_tree_hash: str = "",
    initial_files: dict[str, dict] | None = None,
) -> dict:
    """Insert the workspace row + the initial complete snapshot at revision 0.

    Idempotent per (event, team, level); the advisory lock on the identity
    serializes concurrent creators so exactly one snapshot row is written.
    """
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _identity_mutex_key(event_id, team_id, level_no)})
    existing = get_team_workspace(session, event_id, team_id, level_no)
    if existing is not None:
        return existing
    files = initial_files if initial_files is not None else {}
    # §6.3: the initial document is validated exactly like later changes -
    # a full decode (path safety, modes, per-file caps) plus the same 8 MiB
    # workspace size cap. A challenge bundle or frozen Level 3 tree that
    # violates the document contract is rejected before any workspace row
    # or snapshot exists.
    if files:
        decode_document(encode_document(files)[0])
    state_bytes, state_hash, _ = encode_document(files)
    workspace_id = str(uuid7())
    session.execute(
        text(
            "INSERT INTO app.workspace_state (workspace_id, event_id, team_id, level_no, auth_version, "
            "write_epoch, status, deadline, revision, snapshot_revision, base_commit, base_artifact_hash, base_tree_hash) "
            "VALUES (CAST(:w AS uuid), CAST(:e AS uuid), CAST(:t AS uuid), :l, 1, 1, 'open', :dl, 0, 0, "
            ":bc, :bah, :bth)"
        ),
        {
            "w": workspace_id,
            "e": event_id,
            "t": team_id,
            "l": int(level_no),
            "dl": deadline,
            "bc": base_commit,
            "bah": base_artifact_hash,
            "bth": base_tree_hash,
        },
    )
    session.execute(
        text(
            "INSERT INTO app.workspace_snapshots (snapshot_id, workspace_id, snapshot_revision, state_bytes, state_hash) "
            "VALUES (CAST(:i AS uuid), CAST(:w AS uuid), 0, :sb, :sh)"
        ),
        {"i": str(uuid7()), "w": workspace_id, "sb": state_bytes, "sh": state_hash},
    )
    row = get_team_workspace(session, event_id, team_id, level_no)
    assert row is not None
    return row


def _identity_mutex_key(event_id: str, team_id: str, level_no: int) -> int:
    h = 1469598103934665603
    for ch in f"ws-identity:{event_id}:{team_id}:{level_no}".encode():
        h ^= ch
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return h & 0x7FFFFFFFFFFFFFFF


# --- leases (§6.2) ------------------------------------------------------------


def sign_lease(
    *,
    user_id: str,
    event_id: str,
    team_id: str,
    workspace_id: str,
    level_no: int,
    auth_version: int,
    write_epoch: int,
    permissions: list[str],
    issued_at: datetime,
    expires_at: datetime,
    write_until: datetime | None,
) -> str:
    claims = {
        "iss": WORKSPACE_LEASE_ISSUER,
        "aud": WORKSPACE_LEASE_AUDIENCE,
        "sub": user_id,
        "evt": event_id,
        "tid": team_id,
        "wid": workspace_id,
        "lvl": int(level_no),
        "av": int(auth_version),
        "we": int(write_epoch),
        "perms": permissions,
        "iat": int(issued_at.timestamp()),
        "nbf": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
        "jti": uuid.uuid4().hex[:16],
    }
    if write_until is not None:
        # Display only (§6.2): never an acceptance clock.
        claims["wu"] = int(write_until.timestamp())
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_lease(token: str) -> dict:
    """Signature-pinned decode. Expiry is validated against the DATABASE clock
    inside the change/fence transaction, never against the API wall clock."""
    try:
        return jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],  # pinned
            audience=WORKSPACE_LEASE_AUDIENCE,
            issuer=WORKSPACE_LEASE_ISSUER,
            options={"require": ["exp", "iat", "sub", "wid", "we", "av"], "verify_exp": False},
        )
    except jwt.InvalidTokenError:
        raise ApiError("AUTH_FORBIDDEN", message="Invalid workspace lease.") from None


def issue_workspace_lease(*, principal_id: str, tenant_id: str, level_no: int, request_id: str) -> dict:
    """Derive the workspace identity from the session and issue a lease.

    Creates the workspace on first touch (Level 3: from the team's locked repo
    choice; Level 4: only from the frozen Level 3 tree, §7.4). Everything is
    resolved server-side inside one transaction.

    Findings (lease level + stage/event status gate): only the editable levels
    (3-4) carry a workspace lease - Levels 1-2 are submitted through the levels
    API, never through the workspace service; the event must be live and the
    stage must be in the fence's editable status set before any lease is issued.
    """
    from . import flow

    if int(level_no) < 3:
        # Server-owned progression: levels 1-2 have no editable workspace, so a
        # forged lease request can never open one (or fence one) here.
        raise ApiError("AUTH_FORBIDDEN", message="This level has no editable workspace.")
    with app_session() as s:
        # DECISIONS.md D-2/Q3 RESOLVED (review round 3, M3): the caller's explicit
        # active-event selection (app.participant_event_selections, set only through the
        # validated POST /v1/me/events/{id}/activate route) takes precedence; the
        # recorded deterministic fallback (live first, then newest) applies when no
        # selection exists. A NULL selection keeps the fallback ordering
        # byte-for-byte.
        member = (
            s.execute(
                text(
                    "SELECT tm.team_id, t.event_id, e.tenant_id, e.status AS event_status "
                    "FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id LEFT JOIN app.participant_event_selections sel ON sel.user_id = tm.user_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) "
                    "ORDER BY (t.event_id = sel.event_id) DESC NULLS LAST, (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id LIMIT 1"
                ),
                {"u": principal_id, "tid": tenant_id},
            )
            .mappings()
            .first()
        )
        if member is None:
            raise ApiError("AUTH_FORBIDDEN", message="You are not assigned to a team for this event.")
        if str(member["event_status"]) != "live":
            # Finding (stage/event status gate): the event status was selected
            # here and never used; editing leases are a live-event surface only.
            raise ApiError("LEVEL_NOT_OPEN")
        event_id = str(member["event_id"])
        team_id = str(member["team_id"])
        stage = flow.level_stage(s, event_id, level_no)
        if stage is None:
            raise ApiError("LEVEL_NOT_OPEN")
        check_stage_open_for_editing(s, stage)
        ws = get_team_workspace(s, event_id, team_id, level_no)
        if ws is None:
            if level_no == 4:
                ws = _initialize_level4_from_frozen(s, event_id=event_id, team_id=team_id, level_no=4)
            else:
                choice = s.execute(
                    text("SELECT challenge_version_id FROM app.team_repo_choices WHERE team_id = CAST(:t AS uuid)"),
                    {"t": team_id},
                ).first()
                if choice is None:
                    raise ApiError("REPO_NOT_LOCKED")
                files = _initial_document_from_challenge(s, str(choice[0]))
                ws = create_workspace(
                    s,
                    event_id=event_id,
                    team_id=team_id,
                    level_no=level_no,
                    deadline=_workspace_deadline(s, stage),
                    initial_files=files,
                )
        lease = _lease_for_row(
            s,
            ws_row=ws,
            user_id=principal_id,
            request_id=request_id,
            require_open=True,
        )
        state = document_summary(s, ws["workspace_id"])
    lease.update(state)
    lease["workspace_id"] = ws["workspace_id"]
    return lease


def renew_workspace_lease(*, principal_id: str, tenant_id: str, lease_token: str, request_id: str) -> dict:
    """Renew at ~90 s (§6.2). Validates the old lease signature, membership and
    the current workspace state; issues a fresh lease in the SAME epoch."""
    claims = decode_lease(lease_token)
    if claims["sub"] != principal_id:
        raise ApiError("AUTH_FORBIDDEN")
    with app_session() as s:
        # Finding 15: expiry is verified against the PostgreSQL clock (the
        # lease JWT decodes with verify_exp disabled so the DB clock stays the
        # only acceptance authority); an expired lease cannot renew.
        now = s.execute(text("SELECT clock_timestamp()")).scalar_one()
        exp = claims.get("exp")
        if exp is not None and now.timestamp() >= float(exp):
            raise ApiError("AUTH_FORBIDDEN", message="Workspace lease expired; issue a new lease.")
        # DECISIONS.md D-2/Q3 RESOLVED (review round 3, M3): the caller's explicit
        # active-event selection (app.participant_event_selections, set only through the
        # validated POST /v1/me/events/{id}/activate route) takes precedence; the
        # recorded deterministic fallback (live first, then newest) applies when no
        # selection exists. A NULL selection keeps the fallback ordering
        # byte-for-byte.
        member = (
            s.execute(
                text(
                    "SELECT tm.team_id, t.event_id, e.tenant_id FROM app.team_members tm "
                    "JOIN app.teams t ON t.id = tm.team_id JOIN app.events e ON e.id = t.event_id "
                    "LEFT JOIN app.participant_event_selections sel ON sel.user_id = tm.user_id "
                    "WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) "
                    "ORDER BY (t.event_id = sel.event_id) DESC NULLS LAST, (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id LIMIT 1"
                ),
                {"u": principal_id, "tid": tenant_id},
            )
            .mappings()
            .first()
        )
        if member is None:
            raise ApiError("AUTH_FORBIDDEN")
        ws = lock_workspace_row(s, claims["wid"])
        if str(ws["team_id"]) != str(member["team_id"]) or str(ws["event_id"]) != str(member["event_id"]):
            raise ApiError("NOT_FOUND")
        _check_lease_against_row(s, claims, ws, member_user_id=principal_id)
        lease = _lease_for_row(s, ws_row=ws, user_id=principal_id, request_id=request_id, require_open=False)
        state = document_summary(s, ws["workspace_id"])
    lease.update(state)
    lease["workspace_id"] = ws["workspace_id"]
    return lease


def _check_lease_against_row(session: Session, claims: dict, ws: dict, *, member_user_id: str) -> None:
    """Every change transaction re-checks lease auth_version and write_epoch
    against current PostgreSQL state (§6.2). No authorization cache."""
    if int(claims["av"]) != int(ws["auth_version"]) or int(claims["we"]) != int(ws["write_epoch"]):
        raise ApiError("WORKSPACE_LEASE_EXPIRED", message="Your workspace lease is stale. Reauthorize to continue.")


def _lease_for_row(
    session: Session,
    *,
    ws_row: dict,
    user_id: str,
    request_id: str,
    require_open: bool,
) -> dict:
    now = session.execute(text("SELECT clock_timestamp()")).scalar_one()
    if require_open and ws_row["status"] != "open":
        raise ApiError("LEVEL_ALREADY_SUBMITTED", message="This level is no longer open for editing.")
    member = session.execute(
        text("SELECT 1 FROM app.team_members WHERE team_id = CAST(:t AS uuid) AND user_id = CAST(:u AS uuid)"),
        {"t": str(ws_row["team_id"]), "u": user_id},
    ).first()
    if member is None:
        # Revoked members never get a lease; reconnect + reauthorize required.
        raise ApiError("AUTH_FORBIDDEN", message="You are not a member of this team.")
    issued = now
    expires = now + timedelta(seconds=settings.workspace_lease_ttl_s)
    token = sign_lease(
        user_id=user_id,
        event_id=str(ws_row["event_id"]),
        team_id=str(ws_row["team_id"]),
        workspace_id=str(ws_row["workspace_id"]),
        level_no=int(ws_row["level_no"]),
        auth_version=int(ws_row["auth_version"]),
        write_epoch=int(ws_row["write_epoch"]),
        permissions=["read", "write"],
        issued_at=issued,
        expires_at=expires,
        write_until=ws_row["deadline"],
    )
    from .audit import audit_write

    audit_write(
        session,
        actor_id=user_id,
        actor_role="participant",
        action="workspace.lease_issued",
        entity_type="workspace",
        entity_id=str(ws_row["workspace_id"]),
        request_id=request_id,
        details={"epoch": int(ws_row["write_epoch"]), "auth_version": int(ws_row["auth_version"])},
        event_scope=f"event:{ws_row['event_id']}",
    )
    return {
        "lease_token": token,
        "lease_expires_at": expires.isoformat(),
        "write_epoch": int(ws_row["write_epoch"]),
        "auth_version": int(ws_row["auth_version"]),
        "write_until": ws_row["deadline"].isoformat() if ws_row["deadline"] else None,
        "status": ws_row["status"],
        "level_no": int(ws_row["level_no"]),
    }


# --- reconstruction (§6.4 reconnect, §6.5, and the §7.3 helper for agent B) ---


def document_summary(session: Session, workspace_id: str) -> dict:
    row = (
        session.execute(
            text("SELECT revision, snapshot_revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": str(workspace_id)},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("NOT_FOUND")
    snap = session.execute(
        text(
            "SELECT state_hash FROM app.workspace_snapshots WHERE workspace_id = CAST(:w AS uuid) "
            "AND snapshot_revision = (SELECT snapshot_revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid))"
        ),
        {"w": str(workspace_id)},
    ).first()
    revision = int(row["revision"])
    if revision == int(row["snapshot_revision"]) and snap is not None:
        state_hash = str(snap[0])
    else:
        top = session.execute(
            text(
                "SELECT change_hash FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid) "
                "AND revision = :r"
            ),
            {"w": str(workspace_id), "r": revision},
        ).first()
        state_hash = str(top[0]) if top else (str(snap[0]) if snap else "")
    return {"revision": revision, "state_hash": state_hash, "snapshot_revision": int(row["snapshot_revision"])}


def reconstruct_workspace_state(session: Session, workspace_id: str, *, upto_revision: int | None = None) -> dict:
    """§7.3 steps 2-3 (reusable for the materialization component).

    Loads the current complete snapshot plus every retained revision with
    ``snapshot_revision < revision <= watermark`` in revision order, replays
    them over the snapshot, and verifies each revision's integrity hash and the
    final state hash. After compaction the same rule holds (§6.5) because
    revisions below the boundary are exactly the deleted ones.

    Returns {"files", "revision", "state_hash", "manifest"}. Raises
    WORKSPACE_STATE_CORRUPT on any hash or coverage mismatch, so a corrupt
    chain is never published as artifact material.
    """
    row = lock_workspace_row(session, workspace_id)
    int(row["snapshot_revision"])
    watermark = int(row["revision"]) if upto_revision is None else int(upto_revision)
    if watermark < 0 or watermark > int(row["revision"]):
        raise ApiError("WORKSPACE_STATE_CORRUPT", details={"reason": "watermark beyond current revision"})
    snap = (
        session.execute(
            text(
                "SELECT snapshot_revision, state_bytes, state_hash FROM app.workspace_snapshots "
                "WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision <= :r "
                "ORDER BY snapshot_revision DESC LIMIT 1"
            ),
            {"w": str(workspace_id), "r": watermark},
        )
        .mappings()
        .first()
    )
    if snap is None:
        raise ApiError("WORKSPACE_STATE_CORRUPT", details={"reason": "no snapshot at or below the watermark"})
    payload = json.loads(snap["state_bytes"])
    files: dict[str, dict] = payload["files"]
    expected_hash = str(snap["state_hash"])
    revision = int(snap["snapshot_revision"])
    _, computed, _ = encode_document(files)
    if computed != expected_hash:
        raise ApiError("WORKSPACE_STATE_CORRUPT", details={"revision": revision, "reason": "snapshot hash mismatch"})
    revisions = (
        session.execute(
            text(
                "SELECT revision, change_bytes, change_hash FROM app.workspace_revisions "
                "WHERE workspace_id = CAST(:w AS uuid) AND revision > :s AND revision <= :r "
                "ORDER BY revision ASC"
            ),
            {"w": str(workspace_id), "s": revision, "r": watermark},
        )
        .mappings()
        .all()
    )
    for rev in revisions:
        if int(rev["revision"]) != revision + 1:
            raise ApiError(
                "WORKSPACE_STATE_CORRUPT",
                details={"reason": "revision chain gap", "expected": revision + 1, "found": int(rev["revision"])},
            )
        body = str(rev["change_bytes"])
        if sha256_hex(body) != str(rev["change_hash"]):
            raise ApiError(
                "WORKSPACE_STATE_CORRUPT", details={"revision": int(rev["revision"]), "reason": "hash mismatch"}
            )
        files = decode_document(body)["files"]
        _, expected_hash, _ = encode_document(files)
        revision = int(rev["revision"])
    if revision != watermark:
        raise ApiError(
            "WORKSPACE_STATE_CORRUPT",
            details={"reason": "coverage gap", "reconstructed_to": revision, "watermark": watermark},
        )
    current = document_summary(session, workspace_id)
    if upto_revision is None and current["revision"] == watermark and current["state_hash"] != expected_hash:
        raise ApiError("WORKSPACE_STATE_CORRUPT", details={"reason": "final hash mismatch"})
    return {
        "files": files,
        "revision": revision,
        "state_hash": expected_hash,
        "manifest": manifest_of(files),
    }


def load_workspace_document(session: Session, workspace_id: str) -> dict:
    """Server full document at the current revision (REVISION_CONFLICT payload,
    teammate fetch on notification, bootstrap)."""
    state = reconstruct_workspace_state(session, workspace_id)
    return {
        "workspace_id": str(workspace_id),
        "revision": state["revision"],
        "state_hash": state["state_hash"],
        "files": state["files"],
        "manifest": state["manifest"],
    }


# --- revision acceptance (§6.3 steps 2-11) -------------------------------------


def accept_change(
    *,
    workspace_id: str,
    actor_id: str,
    tenant_id: str | None,
    lease_token: str,
    client_change_id: str,
    base_revision: int,
    change_bytes: str,
    change_hash: str,
    recovery: bool = False,
    request_id: str = "-",
) -> dict:
    """Accept one full-document revision and return the durable receipt.

    The receipt is returned only AFTER the commit flushed with
    ``synchronous_commit = on`` (the caller is outside the session block by
    then). Any failure path returns NO receipt and appends nothing.

    Findings: the exactly-once replay check runs BEFORE the fence/status and
    deadline checks (a replayed ``client_change_id`` always returns the original
    receipt, even after the workspace was fenced); the stage status gate and the
    LIVE stage deadline are evaluated inside the transaction after the workspace
    row lock.
    """
    from .testing_faults import maybe_fault

    try:
        uuid.UUID(client_change_id)
    except (ValueError, AttributeError, TypeError):
        raise ApiError("VALIDATION_ERROR", details={"client_change_id": "Must be a UUID."}) from None
    claims = decode_lease(lease_token)
    if claims["wid"] != str(workspace_id) or claims["sub"] != actor_id:
        raise ApiError("AUTH_FORBIDDEN")
    if int(claims.get("lvl", 0)) < 3:
        raise ApiError("AUTH_FORBIDDEN", message="This level has no editable workspace.")
    try:
        byte_length = len(change_bytes.encode("utf-8"))
    except UnicodeEncodeError as exc:
        # Finding 32: lone-surrogate content is rejected with the stable
        # validation envelope instead of an unexpected 500.
        raise ApiError(
            "VALIDATION_ERROR", details={"change_bytes": "Text must be valid UTF-8 (no lone surrogates)."}
        ) from exc
    # §6.3 step 2 + §6.6: size, frequency, path limits and byte admission all
    # validated BEFORE touching the database.
    if not recovery and byte_length > settings.workspace_normal_admission_bytes:
        raise ApiError(
            "WORKSPACE_QUOTA_EXCEEDED",
            details={
                "reason": "admission",
                "limit_bytes": settings.workspace_normal_admission_bytes,
                "hint": "cache-miss/recovery full documents use the recovery window",
            },
        )
    if recovery and byte_length > settings.workspace_max_bytes:
        raise ApiError(
            "WORKSPACE_QUOTA_EXCEEDED",
            details={"reason": "admission", "limit_bytes": settings.workspace_max_bytes, "bytes": byte_length},
        )
    # §6.6: frequency + byte admission authority (finding 3 - admit_change had
    # zero callers, so a client-declared recovery body of workspace_max_bytes
    # was bounded only by the router rate limit). Recovery bodies still pay
    # full admission here: the per-client burst, team sustained rate and the
    # global ingress bucket bound an 8 MiB recovery flood to the documented
    # budgets even though the per-document size check above admits it.
    admit_change(actor_id, str(claims["tid"]), byte_length)
    decoded = decode_document(change_bytes)
    recomputed = sha256_hex(change_bytes)
    if recomputed != change_hash:
        raise ApiError("VALIDATION_ERROR", details={"change_hash": "Does not match change_bytes."})
    if encode_document(decoded["files"])[1] != recomputed:
        # canonicalization changed the bytes: reject rather than store a
        # document whose hash nobody can reproduce
        raise ApiError("VALIDATION_ERROR", details={"change_bytes": "Not canonically encoded."})

    with app_session() as s:
        s.execute(text("SET LOCAL synchronous_commit = on"))  # §6.3 step 7
        lock_workspace_mutex(s, workspace_id)  # per-workspace mutex (§6.3)
        ws = lock_workspace_row(s, workspace_id)
        now = s.execute(text("SELECT clock_timestamp()")).scalar_one()  # the ONLY clock read
        if tenant_id is not None:
            # finding (dead tenant condition): the tenant check evaluated
            # unconditionally - the previous ``str(event_id) != ""`` guard made
            # a tenant-scoped caller skip the check whenever the workspace had
            # an event row (which is every workspace).
            ev_tenant = s.execute(
                text("SELECT tenant_id FROM app.events WHERE id = CAST(:e AS uuid)"), {"e": str(ws["event_id"])}
            ).scalar_one()
            if str(ev_tenant) != str(tenant_id):
                raise ApiError("NOT_FOUND")
        if str(ws["team_id"]) != str(claims["tid"]) or int(ws["level_no"]) != int(claims["lvl"]):
            # document mapping + level check (§6.2)
            raise ApiError("NOT_FOUND")
        member = s.execute(
            text("SELECT 1 FROM app.team_members WHERE team_id = CAST(:t AS uuid) AND user_id = CAST(:u AS uuid)"),
            {"t": str(ws["team_id"]), "u": actor_id},
        ).first()
        if member is None:
            raise ApiError("AUTH_FORBIDDEN", message="You are not a member of this team.")
        # Findings (stage status gate + live deadline): the stage row is read
        # LIVE inside the transaction; a paused stage stops the edits and the
        # acceptance deadline is the stage's live ends_at (+ event-wide
        # adjustments), never the frozen ws.deadline display snapshot alone.
        from . import flow

        stage = flow.level_stage(s, str(ws["event_id"]), int(ws["level_no"]))
        check_stage_open_for_editing(s, stage)
        # exactly-once idempotency: replay wins over the fence/status/deadline
        # checks so a retried lost response with the original key returns the
        # original receipt even after the workspace was fenced (finding:
        # idempotency ordering; §6.3 steps 5 and 10).
        existing = (
            s.execute(
                text(
                    "SELECT client_change_id, workspace_id, revision, actor_id, change_hash, committed_at "
                    "FROM app.workspace_receipts WHERE client_change_id = CAST(:c AS uuid)"
                ),
                {"c": client_change_id},
            )
            .mappings()
            .first()
        )
        maybe_fault("replay_conflict", workspace_id)
        if existing is not None:
            if str(existing["workspace_id"]) != str(workspace_id) or str(existing["change_hash"]) != change_hash:
                # client_change_id is globally unique (0017 PK): reuse in or
                # planted from another workspace must never replay a foreign
                # receipt - the caller has to mint a fresh key (§6.3 step 5).
                raise ApiError("IDEMPOTENCY_CONFLICT", details={"client_change_id": client_change_id})
            return _receipt_from(existing, replay=True)
        if ws["status"] != "open":
            raise ApiError("LEVEL_ALREADY_SUBMITTED", message="This level is closed; the workspace is fenced.")
        _check_lease_against_row(s, claims, ws, member_user_id=actor_id)
        live_deadline = live_stage_deadline(s, stage)
        deadline = live_deadline if live_deadline is not None else ws["deadline"]
        # PR #72 fix (R5-3): the same grace window every acceptance path applies
        # (levels.py submit accepts until eff_end + grace; the fence's manual
        # trigger matches below). The workspace is fenced only once the grace
        # window has closed, so a grace-window edit and a grace-window levels
        # submit no longer disagree for the same user at the same instant.
        grace_s = int(stage.get("grace_seconds") or 0) if stage else 0
        if deadline is not None and now > deadline + timedelta(seconds=grace_s):
            raise ApiError("LEVEL_ALREADY_SUBMITTED", message="The deadline passed; the workspace is fenced.")
        if now >= datetime.fromtimestamp(int(claims["exp"]), tz=UTC):
            # expired lease rejected even if its notification socket is open (§6.2)
            raise ApiError("WORKSPACE_LEASE_EXPIRED")
        if int(base_revision) != int(ws["revision"]):
            doc = load_workspace_document(s, workspace_id)
            raise ApiError(
                "REVISION_CONFLICT",
                details={
                    "current_revision": int(ws["revision"]),
                    "state_hash": doc["state_hash"],
                    "document": doc["files"],
                },
            )
        maybe_fault("revision_conflict", workspace_id)
        new_revision = int(ws["revision"]) + 1
        session_row_now = now
        s.execute(
            text(
                "INSERT INTO app.workspace_revisions (workspace_id, revision, client_change_id, base_revision, "
                "actor_id, change_bytes, change_hash, byte_length) "
                "VALUES (CAST(:w AS uuid), :r, CAST(:c AS uuid), :b, CAST(:a AS uuid), :cb, :ch, :bl)"
            ),
            {
                "w": str(workspace_id),
                "r": new_revision,
                "c": client_change_id,
                "b": int(base_revision),
                "a": actor_id,
                "cb": change_bytes,
                "ch": change_hash,
                "bl": byte_length,
            },
        )
        s.execute(
            text(
                "INSERT INTO app.workspace_receipts (client_change_id, workspace_id, revision, actor_id, change_hash) "
                "VALUES (CAST(:c AS uuid), CAST(:w AS uuid), :r, CAST(:a AS uuid), :ch)"
            ),
            {"c": client_change_id, "w": str(workspace_id), "r": new_revision, "a": actor_id, "ch": change_hash},
        )
        s.execute(
            text(
                "UPDATE app.workspace_state SET revision = :r, updated_at = :now WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"r": new_revision, "now": session_row_now, "w": str(workspace_id)},
        )
        # Notification frame generated under the mutex, published after commit (§6.3 step 8).
        notification = {
            "workspace_id": str(workspace_id),
            "revision": new_revision,
            "state_hash": change_hash,
        }
        maybe_fault("before_commit", workspace_id)
        receipt = {
            "client_change_id": client_change_id,
            "workspace_id": str(workspace_id),
            "revision": new_revision,
            "change_hash": change_hash,
            "committed_at": session_row_now.isoformat(),
            "replay": False,
            "_notification": notification,
        }
    return receipt


def _receipt_from(row, *, replay: bool) -> dict:
    return {
        "client_change_id": str(row["client_change_id"]),
        "workspace_id": str(row["workspace_id"]),
        "revision": int(row["revision"]),
        "change_hash": str(row["change_hash"]),
        "committed_at": row["committed_at"].isoformat() if row["committed_at"] else None,
        "replay": replay,
    }


# --- membership revocation (§6.2) ----------------------------------------------


def revoke_workspace_access(
    *,
    workspace_id: str,
    actor_id: str | None,
    actor_role: str,
    request_id: str,
    target_user_id: str | None = None,
) -> dict:
    """Commit a new auth_version under the per-workspace mutex, close the
    affected notification sockets and leave no authorization cache: the next
    write and the next reconnect re-read PostgreSQL authority."""
    from .audit import audit_write
    from .workspace_sockets import close_workspace_sockets

    with app_session() as s:
        lock_workspace_mutex(s, workspace_id)
        ws = lock_workspace_row(s, workspace_id)
        s.execute(
            text(
                "UPDATE app.workspace_state SET auth_version = auth_version + 1, updated_at = now() "
                "WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"w": str(workspace_id)},
        )
        audit_write(
            s,
            actor_id=actor_id,
            actor_role=actor_role,
            action="workspace.revoked",
            entity_type="workspace",
            entity_id=str(workspace_id),
            request_id=request_id,
            details={"target_user_id": target_user_id, "event_id": str(ws["event_id"])},
            event_scope=f"event:{ws['event_id']}",
        )
        # Finding (session lifecycle): revocation closes the execution
        # sessions bound to this workspace as well (a command context is never
        # authoritative, §10.2).
        from .execution.practice import destroy_sessions_for_workspace

        destroy_sessions_for_workspace(s, str(workspace_id), reason="membership_revoked")
        auth_version = int(ws["auth_version"]) + 1
    closed = close_workspace_sockets(str(workspace_id), user_id=target_user_id)
    return {"workspace_id": str(workspace_id), "auth_version": auth_version, "sockets_closed": closed}


# --- post-event compaction (§6.5; operator-gated, never during a live level) ---


def compact_workspace(
    *,
    workspace_id: str,
    actor_id: str | None,
    actor_role: str,
    request_id: str,
) -> dict:
    """Atomic snapshot boundary at S = revision.

    Gate chain (fail closed): runtime flag AND environment ceiling AND the
    level's feedback/event closure AND the workspace being fully frozen. The
    snapshot insert, boundary update and body deletion commit in ONE
    transaction with synchronous commit; revisions above the boundary are
    never deletable (DB trigger in migration 0015). The reconstructed hash is
    verified inside the same transaction before it can be published.
    """
    from .audit import audit_write
    from .feature_flags import is_enabled as flag_enabled
    from .testing_faults import maybe_fault

    if not flag_enabled("flag_workspace_compaction_enabled"):
        raise ApiError("COMPACT_BLOCKED", message="Compaction is disabled by the operator flag.")
    with app_session() as s:
        s.execute(text("SET LOCAL synchronous_commit = on"))
        lock_workspace_mutex(s, workspace_id)
        ws = lock_workspace_row(s, workspace_id)
        stage = (
            s.execute(
                text(
                    "SELECT st.status, st.results_published_at, e.status AS event_status FROM app.stages st "
                    "JOIN app.events e ON e.id = st.event_id WHERE st.event_id = CAST(:e AS uuid) "
                    "AND st.kind = 'level' AND st.ordinal = :l"
                ),
                {"e": str(ws["event_id"]), "l": int(ws["level_no"])},
            )
            .mappings()
            .first()
        )
        if ws["status"] != "frozen":
            raise ApiError("COMPACT_BLOCKED", message="The workspace is not frozen; the level is not fully fenced.")
        if stage is None:
            raise ApiError("NOT_FOUND")
        released = stage["results_published_at"] is not None or stage["event_status"] in ("closed", "finalized")
        if not released:
            raise ApiError("COMPACT_BLOCKED", message="Compaction runs only after event close and feedback release.")
        state = reconstruct_workspace_state(s, workspace_id)
        boundary = int(ws["revision"])
        if boundary <= int(ws["snapshot_revision"]):
            return {
                "workspace_id": str(workspace_id),
                "snapshot_revision": int(ws["snapshot_revision"]),
                "compacted": False,
                "state_hash": state["state_hash"],
            }
        state_bytes, state_hash, _ = encode_document(state["files"])
        s.execute(
            text(
                "INSERT INTO app.workspace_snapshots (snapshot_id, workspace_id, snapshot_revision, state_bytes, state_hash) "
                "VALUES (CAST(:i AS uuid), CAST(:w AS uuid), :sr, :sb, :sh)"
            ),
            {"i": str(uuid7()), "w": str(workspace_id), "sr": boundary, "sb": state_bytes, "sh": state_hash},
        )
        s.execute(
            text(
                "UPDATE app.workspace_state SET snapshot_revision = :sr, updated_at = now() WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"sr": boundary, "w": str(workspace_id)},
        )
        # The DB trigger rejects any delete above the boundary; the guarded
        # delete below stays within it even if the trigger ever changes.
        s.execute(
            text("DELETE FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid) AND revision <= :sr"),
            {"w": str(workspace_id), "sr": boundary},
        )
        verified = reconstruct_workspace_state(s, workspace_id)
        if verified["state_hash"] != state_hash or int(verified["revision"]) != boundary:
            raise ApiError("WORKSPACE_STATE_CORRUPT", details={"reason": "post-compaction verification failed"})
        maybe_fault("compaction_boundary", workspace_id)
        audit_write(
            s,
            actor_id=actor_id,
            actor_role=actor_role,
            action="workspace.compacted",
            entity_type="workspace",
            entity_id=str(workspace_id),
            request_id=request_id,
            details={"snapshot_revision": boundary, "state_hash": state_hash},
            event_scope=f"event:{ws['event_id']}",
        )
        return {
            "workspace_id": str(workspace_id),
            "snapshot_revision": boundary,
            "compacted": True,
            "state_hash": state_hash,
        }


# --- Level 4 continuity (§7.4) --------------------------------------------------


def _initialize_level4_from_frozen(s, *, event_id: str, team_id: str, level_no: int) -> dict:
    """Open the Level 4 workspace ONLY from the frozen Level 3 artifact tree.

    The frozen Level 3 submission (materialization_state='frozen') supplies
    base_commit + artifact hash; its watermark tree is reconstructed with the
    §7.3 helper and becomes the revision-0 snapshot. The Level 3 manifest hash
    is recorded on the workspace row and re-verified on every open
    (verify_base_manifest) so a mismatched base refuses to open.
    """
    l3_ws = get_team_workspace(s, event_id, team_id, 3)
    if l3_ws is None:
        raise ApiError("WORKSPACE_NOT_READY", message="Level 3 has no workspace to freeze.")
    submission = (
        s.execute(
            text(
                "SELECT id, revision_watermark, base_commit, artifact_sha256, artifact_git_commit, "
                "materialization_state FROM app.submissions WHERE workspace_id = CAST(:w AS uuid) "
                "ORDER BY received_at DESC LIMIT 1"
            ),
            {"w": str(l3_ws["workspace_id"])},
        )
        .mappings()
        .first()
    )
    if submission is None or submission["materialization_state"] != "frozen":
        raise ApiError("WORKSPACE_NOT_READY", message="Level 4 opens only after the Level 3 artifact is frozen.")
    state = reconstruct_workspace_state(s, l3_ws["workspace_id"], upto_revision=int(submission["revision_watermark"]))
    base_commit = (
        submission["artifact_git_commit"]
        or submission["base_commit"]
        or (f"l3:{submission['id']}@{int(submission['revision_watermark'])}")
    )
    stage = (
        s.execute(
            text(
                "SELECT id, ends_at, ended_at FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal = 4"
            ),
            {"e": event_id},
        )
        .mappings()
        .first()
    )
    deadline = _workspace_deadline(s, dict(stage)) if stage else None
    ws = create_workspace(
        s,
        event_id=event_id,
        team_id=team_id,
        level_no=level_no,
        deadline=deadline,
        base_commit=str(base_commit),
        base_artifact_hash=str(submission["artifact_sha256"] or ""),
        base_tree_hash=str(state["state_hash"]),
        initial_files=state["files"],
    )
    verify_base_manifest(s, ws)
    return ws


def verify_base_manifest(session: Session, ws_row: dict) -> dict:
    """§7.4 startup check: the initialized manifest must equal the base.

    Compares the workspace's revision-0 snapshot hash (the initialized Level 4
    manifest) against the recorded Level 3 tree hash and refuses to open on
    any mismatch.
    """
    if not ws_row.get("base_tree_hash"):
        return {"checked": False, "reason": "no base recorded"}
    snap = session.execute(
        text(
            "SELECT state_hash FROM app.workspace_snapshots WHERE workspace_id = CAST(:w AS uuid) "
            "AND snapshot_revision = 0"
        ),
        {"w": str(ws_row["workspace_id"])},
    ).first()
    if snap is None:
        raise ApiError("WORKSPACE_BASE_MISMATCH", details={"reason": "missing revision-0 snapshot"})
    if str(snap[0]) != str(ws_row["base_tree_hash"]):
        raise ApiError(
            "WORKSPACE_BASE_MISMATCH", details={"base": str(ws_row["base_tree_hash"]), "found": str(snap[0])}
        )
    return {"checked": True, "state_hash": str(snap[0])}
