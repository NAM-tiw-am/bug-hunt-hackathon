"""FastAPI dependencies: authentication, roles, rate limiting, request context.

Identity ALWAYS comes from the signed access token, never from the request
body (architecture 8.1 step 1). Every object access is ownership-scoped here
and again in the service queries (SEC-02 / IDOR defense in depth).
"""

from __future__ import annotations

import json
import logging
import pathlib
import threading
import time
import uuid

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from starlette.exceptions import WebSocketException
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocket

from . import security
from .config import cors_origins
from .db import app_session, db_now
from .errors import ApiError

log = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)

# In-process token bucket keyed by identity (identity-based limits, NET-01).
# PostgreSQL/DB-backed quotas remain authoritative for submission caps; this
# bucket only sheds abusive request volume before they hit the transaction.
# Keys are dropped once their newest hit is older than the widest window in
# use: a key with no live hits behaves exactly like a fresh key, so eviction
# is lossless and an attacker cannot pin stale keys alive with 429 traffic
# (REM-082). At the map cap we sweep, and if the cap still binds a brand-new
# key is served untracked (fail open) instead of locking every new identity
# out of the platform for an hour.
_bucket: dict[str, list[float]] = {}
_bucket_lock = threading.Lock()
_MAX_BUCKET_KEYS = 10000
# Largest window_s any rate_limit call site passes (step-up uses 300s). Hits
# older than this can never count toward any window again. rate_limit logs a
# warning if a call site ever passes a larger window: eviction above would
# silently weaken such a limit, so the constant must be widened with it.
_MAX_WINDOW_S = 300.0
_oversized_windows: set[float] = set()
# The eviction sweep walks the whole map; small maps sweep on every call and
# stay deterministic, large maps sweep at most once per second. The sweep
# runs under the single global lock, so a hot path pays an O(map) walk on
# every call until the map crosses the threshold - fine at hackathon scale
# (~hundreds of keys); revisit with a probabilistic sweep before any
# high-traffic deployment.
_SWEEP_FULL_MAP_KEYS = 512
_SWEEP_MIN_INTERVAL_S = 1.0
_sweep_last = 0.0


def _evict_expired(now: float) -> None:
    # A key whose newest hit is older than _MAX_WINDOW_S behaves exactly like
    # a brand-new key (no window can count it), so dropping it is lossless.
    # The entry tuple is just the retained hit list; there is no separate
    # last-seen or TTL to track (a previous revision carried a dead 3600s
    # TTL filter that could never bind, since keys die at _MAX_WINDOW_S).
    for key, hits in list(_bucket.items()):
        if not hits or now - hits[-1] >= _MAX_WINDOW_S:
            del _bucket[key]


def rate_limit(key: str, limit: int, window_s: float) -> None:
    """In-process token bucket keyed by identity (NET-01 / REM-022).

    PostgreSQL/DB-backed quotas remain authoritative for submission caps; this
    bucket only sheds abusive request volume before they hit the transaction.
    It is per-process by design (a multi-worker deployment must front the API
    with a shared limiter such as Cloudflare rate limiting); here we make the
    429 carry an explicit ``retry_after_s`` so clients (and our own frontend)
    can honour ``Retry-After`` instead of guessing.
    """
    now = time.monotonic()
    global _sweep_last
    with _bucket_lock:
        # Window-size sanity check inside the same critical section so every
        # piece of limiter state follows one locking discipline; the set
        # membership + add is idempotent, the worst case without the lock was
        # a duplicate warning, but consistency in a security-sensitive path
        # is worth the microsecond.
        if window_s > _MAX_WINDOW_S and window_s not in _oversized_windows:
            _oversized_windows.add(window_s)
            log.warning(
                "rate_limit window_s=%s exceeds _MAX_WINDOW_S=%s; window-based eviction "
                "would drop hits that still count - widen _MAX_WINDOW_S with this call site",
                window_s,
                _MAX_WINDOW_S,
            )
        # Throttle the O(map-size) sweep once the map grows past the threshold.
        if len(_bucket) < _SWEEP_FULL_MAP_KEYS or now - _sweep_last >= _SWEEP_MIN_INTERVAL_S:
            _evict_expired(now)
            _sweep_last = now
        known = key in _bucket
        hits = list(_bucket[key]) if known else []
        hits = [t for t in hits if now - t < window_s]
        if len(hits) >= limit:
            _bucket[key] = hits[-max(limit, 60) :]
            retry_after = max(1, round(hits[0] + window_s - now))
            raise ApiError("AUTH_RATE_LIMITED", details={"n": int(window_s), "retry_after_s": retry_after})
        if not known and len(_bucket) >= _MAX_BUCKET_KEYS and now - _sweep_last >= _SWEEP_MIN_INTERVAL_S:
            # Last-resort sweep, on the same 1s budget as the routine
            # sweep: an attacker pinning the map full must not turn every
            # new-key check into an O(map) scan under the global lock.
            _evict_expired(now)
            _sweep_last = now
        if not known and len(_bucket) >= _MAX_BUCKET_KEYS:
            # Fail OPEN: the cap is full of attacker-chosen pre-auth keys
            # (login emails, source IPs). Rejecting a brand-new identity here
            # turns a 10k-request flood into a platform-wide lockout, so we
            # serve the request untracked instead; tracked keys keep their
            # limits and the attacker cannot pin stale keys (REM-082).
            return
        hits.append(now)
        _bucket[key] = hits[-max(limit, 60) :]


_UUID_PATH_PARAMS = {
    "challenge_id",
    "dispute_id",
    "event_id",
    "flag_id",
    "item_id",
    "session_id",
    "stage_id",
    "submission_id",
    "team_id",
    "user_id",
    # Workspace routes: a malformed workspace_id used to surface as a DB
    # CAST error (500/traceback on the WS handshake, DataError 422 on HTTP)
    # before the SQL ever ran; validating it up front gives HTTP routes the
    # stable 422 VALIDATION_ERROR envelope and the WS handshake a clean
    # 4400 close.
    "workspace_id",
}


def validate_uuid_path_params(request: HTTPConnection) -> None:
    # An app-level dependency runs for *every* route, including WebSocket
    # handshakes (e.g. /v1/workspaces/{workspace_id}/notify). FastAPI cannot
    # inject an HTTP ``Request`` for a WebSocket, which previously raised
    # "validate_uuid_path_params() missing 1 required positional argument:
    # 'request'" and tore down every WSS connection. ``HTTPConnection`` is the
    # shared base of ``Request`` and ``WebSocket`` and carries the path params
    # for both, so the same validator now covers HTTP and WS routes.
    for name, value in request.path_params.items():
        if name not in _UUID_PATH_PARAMS or not isinstance(value, str):
            continue
        try:
            uuid.UUID(value)
        except (TypeError, ValueError, AttributeError):
            if isinstance(request, WebSocket):
                # A malformed UUID on a WebSocket handshake cannot use the
                # ApiError envelope: our app-wide ApiError handler renders a
                # JSONResponse, which is unspeakable over a websocket scope
                # and turns a client error into a server-side protocol
                # traceback. Starlette's built-in WebSocketException handler
                # closes the handshake cleanly; 4400 mirrors the 4xxx close
                # codes ws_notify already uses (4403/4404/4401) for its
                # other failure modes.
                raise WebSocketException(code=4400, reason="workspace_id must be a UUID.") from None
            raise ApiError("VALIDATION_ERROR", details={name: "Must be a UUID."}) from None


class Principal:
    """Authenticated caller resolved from server-side state.

    ``tenant_id`` is server-derived from the joined ``app.users`` row and is
    NEVER accepted from the request body (REM-001).  It is the root of every
    tenant-scoped query in the API; routers consume it via the helpers in
    :mod:`app.tenancy`.
    """

    def __init__(self, row):
        self.id = str(row.id)
        self.email = row.email
        self.name = row.name
        self.role = row.role
        self.tenant_id = str(row.tenant_id) if getattr(row, "tenant_id", None) is not None else None
        self.session_id = str(row.session_id)
        self.token_version = int(row.token_version)


def get_principal(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if creds is None or creds.scheme.lower() != "bearer":
        raise ApiError("AUTH_TOKEN_EXPIRED")
    # PR-71 review F2/F4: the app factory declares which portal this process
    # serves (app.state.portal). Fail CLOSED when it is missing or unknown:
    # an app that never stated its portal must not fall back to some default
    # audience, because that would silently re-blur the portal boundary the
    # split exists to enforce. HTTPConnection-compatible requests (Request
    # and WebSocket) both carry .app, and a scope without an app at all
    # (Starlette raises KeyError there, not AttributeError) is treated as
    # "no portal stated" rather than crashing the auth stack.
    try:
        app = request.app
    except (AttributeError, KeyError):
        app = None
    portal = getattr(getattr(app, "state", None), "portal", None)
    if portal not in (security.PORTAL_PARTICIPANT, security.PORTAL_STAFF):
        raise ApiError("AUTH_SESSION_REVOKED")
    try:
        claims = security.decode_access_token(creds.credentials, expected_audience=security.audience_for_portal(portal))
    except jwt.ExpiredSignatureError:
        raise ApiError("AUTH_TOKEN_EXPIRED") from None
    except jwt.InvalidTokenError:
        raise ApiError("AUTH_SESSION_REVOKED") from None

    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT u.id, u.email, u.name, u.role, u.tenant_id, u.token_version, "
                    "s.id AS session_id, s.revoked_at FROM app.users u "
                    "JOIN app.sessions s ON s.id = CAST(:sid AS uuid) "
                    "WHERE u.id = CAST(:uid AS uuid)"
                ),
                {"sid": claims["sid"], "uid": claims["sub"]},
            )
            .mappings()
            .first()
        )
    if row is None:
        raise ApiError("AUTH_SESSION_REVOKED")
    if row["revoked_at"] is not None:
        raise ApiError("AUTH_SESSION_REVOKED")
    if int(claims.get("tv", 1)) != int(row["token_version"]):
        raise ApiError("AUTH_SESSION_REVOKED")
    # PR-71 review F2: the signed role claim must still equal the DATABASE
    # role. Without this, a participant-process SQL injection that flips
    # app.users.role to a staff role would turn an outstanding participant
    # token into staff authorization. A role change now invalidates every
    # outstanding token of that user (they re-authenticate and receive a
    # token with the new role, portal chain and audience).
    if claims.get("role") != row["role"]:
        raise ApiError("AUTH_SESSION_REVOKED")
    # Portal membership: the participant portal serves only participants and
    # the staff portal only reviewer/organizer/admin, so even a correctly
    # signed token cannot act on the portal that does not serve its role.
    if row["role"] not in security.roles_for_portal(portal):
        raise ApiError("AUTH_SESSION_REVOKED")
    return Principal(row)


def require_role(*roles: str):
    def checker(p: Principal = Depends(get_principal)) -> Principal:
        if p.role not in roles:
            raise ApiError("AUTH_FORBIDDEN")
        return p

    return checker


def require_staff() -> callable:
    def checker(p: Principal = Depends(get_principal)) -> Principal:
        if p.role not in ("reviewer", "organizer", "admin"):
            raise ApiError("AUTH_FORBIDDEN")
        return p

    return checker


def require_admin(p: Principal = Depends(get_principal)) -> Principal:
    if p.role != "admin":
        raise ApiError("AUTH_FORBIDDEN")
    return p


def require_organizer(p: Principal = Depends(get_principal)) -> Principal:
    if p.role not in ("organizer", "admin"):
        raise ApiError("AUTH_FORBIDDEN")
    return p


# --- DEC-6: data-driven role matrix ----------------------------------------
#
# Per DEC-6 the matrix in role_matrix.json next to this file governs the
# review-queue actions ONLY (review.claim/decide/release/view). Other
# privileged routes use the dedicated dependencies above (require_organizer,
# admin_step_up_verified, require_staff); the JSON format itself carries no
# comment syntax, so the scope note lives here. The file is
# read and validated exactly once, at module import - i.e. at process boot -
# and a malformed matrix (bad JSON, duplicate action, unknown role, empty
# action list) raises RoleMatrixError and refuses to boot the process instead
# of silently widening access (fail closed).
#
# Reload behaviour (required to be documented by DEC-6): permissions are NOT
# live-editable. Change role_matrix.json, then restart the API (and any
# worker) processes; every process re-validates the file at its own boot.

KNOWN_ROLES = ("participant", "reviewer", "organizer", "admin")
ROLE_MATRIX_PATH = pathlib.Path(__file__).resolve().parent / "role_matrix.json"


class RoleMatrixError(RuntimeError):
    """Boot-time validation failure of role_matrix.json (DEC-6: fail closed)."""


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    # json.load normally lets a duplicate object key silently win, which would
    # hide a matrix edit conflict; DEC-6 requires duplicates to fail closed.
    seen: dict = {}
    for key, value in pairs:
        if key in seen:
            raise RoleMatrixError(f"role matrix: duplicate key {key!r}.")
        seen[key] = value
    return seen


def validate_role_matrix(raw: object) -> dict[str, tuple[str, ...]]:
    """Validate a parsed role matrix; return action -> ordered roles.

    Fails closed (RoleMatrixError) on: non-object payload, unknown
    top-level keys, missing/empty "actions" object, empty or non-string
    action names, non-list role sets, empty role sets, duplicate roles
    within an action, unknown or non-string roles.
    """
    if not isinstance(raw, dict):
        raise RoleMatrixError("role matrix: top level must be a JSON object.")
    unknown_top = sorted(set(raw) - {"actions"})
    if unknown_top:
        # Review fix (wave 3, cycle 2): a typo like "action" or "role" must
        # fail closed, not silently produce a matrix with no entries.
        raise RoleMatrixError(f"role matrix: unknown top-level keys {unknown_top}; expected only 'actions'.")
    actions = raw.get("actions")
    if not isinstance(actions, dict) or not actions:
        raise RoleMatrixError('role matrix: "actions" must be a non-empty JSON object.')
    matrix: dict[str, tuple[str, ...]] = {}
    for action, roles in actions.items():
        if not isinstance(action, str) or not action.strip():
            raise RoleMatrixError("role matrix: every action name must be a non-empty string.")
        if not isinstance(roles, list) or not roles:
            raise RoleMatrixError(f"role matrix: action {action!r} must list at least one role.")
        # Review fix (wave 3, cycle 2): validate each element is a known role
        # BEFORE the set-based duplicate check, so an unhashable element (e.g.
        # a nested list) raises the documented RoleMatrixError instead of a
        # raw TypeError (both fail closed, only one is the documented error).
        for role in roles:
            if not isinstance(role, str) or role not in KNOWN_ROLES:
                raise RoleMatrixError(
                    f"role matrix: action {action!r} lists unknown role {role!r}; "
                    f"known roles: {', '.join(KNOWN_ROLES)}."
                )
        if len(set(roles)) != len(roles):
            raise RoleMatrixError(f"role matrix: action {action!r} lists a duplicate role.")
        matrix[action] = tuple(roles)
    return matrix


def load_role_matrix(path: pathlib.Path) -> dict[str, frozenset[str]]:
    """Read and validate the role matrix from ``path`` (DEC-6)."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh, object_pairs_hook=_reject_duplicate_keys)
    except OSError as err:
        raise RoleMatrixError(f"role matrix: cannot read {path}: {err}.") from err
    except json.JSONDecodeError as err:
        raise RoleMatrixError(f"role matrix: {path} is not valid JSON: {err}.") from err
    except UnicodeDecodeError as err:
        # Review fix (wave 3, cycle 1): a non-UTF-8 matrix file must surface
        # as the documented boot error, not an unrelated codec traceback.
        raise RoleMatrixError(f"role matrix: {path} is not valid UTF-8: {err}.") from err
    return {action: frozenset(roles) for action, roles in validate_role_matrix(raw).items()}


# Loaded and validated once at import (process boot); restart to reload.
ROLE_MATRIX: dict[str, frozenset[str]] = load_role_matrix(ROLE_MATRIX_PATH)


def require_matrix_action(action: str):
    """FastAPI dependency factory: allow only the matrix roles for ``action``.

    The action is resolved against the boot-loaded matrix when the factory
    runs (route registration / module import), so code requiring an action the
    matrix does not define fails at startup instead of silently allowing
    every authenticated caller. The per-request check only trusts the
    server-resolved Principal role, never request input.
    """
    if action not in ROLE_MATRIX:
        raise RoleMatrixError(f"role matrix: code requires action {action!r}, which role_matrix.json does not define.")
    allowed = ROLE_MATRIX[action]

    def checker(p: Principal = Depends(get_principal)) -> Principal:
        if p.role not in allowed:
            raise ApiError("AUTH_FORBIDDEN", message="Your role is not permitted to perform this action.")
        return p

    return checker


def require_rules_accepted(p: Principal) -> None:
    """Blocking rules gate (AUTH-04): participants must accept the current rules version.

    The active event and its rules version are resolved WITHIN the caller's
    tenant (REM-001) so a participant in tenant A is never gated by tenant B's
    rules.  When no event exists in the tenant we return rather than fail,
    matching the original "no event yet" behaviour.
    """
    if p.role != "participant":
        return
    with app_session() as s:
        ev = (
            s.execute(
                text(
                    "SELECT rules_version FROM app.events "
                    "WHERE tenant_id = CAST(:t AS uuid) "
                    "AND status IN ('ready','live','closed','finalized') "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"t": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if ev is None:
            return
        acc = s.execute(
            text("SELECT 1 FROM app.acceptances WHERE user_id = CAST(:u AS uuid) AND rules_version = :v"),
            {"u": p.id, "v": int(ev["rules_version"])},
        ).first()
    if acc is None:
        raise ApiError("RULES_NOT_ACCEPTED")


# REM-003: session-bound step-up validity window. The proof time is stored
# server-side on the session row (app.sessions.step_up_at) by
# /v1/auth/step-up; step_up_verified re-reads it on EVERY step-up-gated
# route and rejects anything older than this window, so a step-up grant can
# never outlive the session it was granted on (and cannot be replayed from
# another session). Shared by deps.step_up_verified and the /auth/step-up
# response so the client clock can never widen the server-side window.
STEP_UP_WINDOW_S = 300


def step_up_verified(request: Request, p: Principal = Depends(get_principal)) -> Principal:
    """ADMIN_STEP_UP_REQUIRED: sensitive routes require recent step-up (AUTH-09).

    In v1 without MFA infrastructure, step-up is implemented as a re-entered
    password check recorded server-side in the session row (see
    /v1/auth/step-up) and re-verified here on every gated route within
    STEP_UP_WINDOW_S. Cloudflare Access + WebAuthn are the documented
    production path (ADR-008 / SECURITY_ARCHITECTURE.md).
    """
    if p.role not in ("organizer", "admin"):
        raise ApiError("AUTH_FORBIDDEN")
    from datetime import timedelta

    with app_session() as s:
        row = s.execute(
            text("SELECT step_up_at FROM app.sessions WHERE id = CAST(:sid AS uuid)"),
            {"sid": p.session_id},
        ).first()
        step_up_at = row[0] if row else None
        # PDF-Q5: step_up_at is written by PostgreSQL now(); compare it against
        # the DB clock (TIM-01/02) so app/DB skew cannot widen the step-up
        # window. Same alignment as review.claim_item's claim-freshness check.
        now = db_now(s)
    if step_up_at is None or step_up_at < now - timedelta(seconds=STEP_UP_WINDOW_S):
        raise ApiError("ADMIN_STEP_UP_REQUIRED")
    return p


def request_context(request: Request) -> str:
    rid = getattr(request.state, "request_id", str(uuid.uuid4()))
    return rid


def check_csrf(request: Request) -> None:
    """Origin validation for the cookie-authenticated refresh endpoint (NET-05)."""
    origin = request.headers.get("origin")
    allowed = cors_origins()
    if origin is None or origin not in allowed:
        raise ApiError("AUTH_FORBIDDEN", message="Origin not allowed.")
    if not request.headers.get("x-bhctf-client"):
        raise ApiError("AUTH_FORBIDDEN", message="Missing client header.")
