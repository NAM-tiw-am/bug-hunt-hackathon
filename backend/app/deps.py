"""FastAPI dependencies: authentication, roles, rate limiting, request context.

Identity ALWAYS comes from the signed access token, never from the request
body (architecture 8.1 step 1). Every object access is ownership-scoped here
and again in the service queries (SEC-02 / IDOR defense in depth).
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text

from . import security
from .config import cors_origins
from .db import app_session
from .errors import ApiError

_bearer = HTTPBearer(auto_error=False)

# In-process token bucket keyed by identity (identity-based limits, NET-01).
# PostgreSQL/DB-backed quotas remain authoritative for submission caps; this
# bucket only sheds abusive request volume before they hit the transaction.
# Keys expire after idle TTL and the map is bounded; active keys are never
# evicted to make room, so correctness is preserved over availability.
_bucket: dict[str, tuple[list[float], float]] = {}
_bucket_lock = threading.Lock()
_BUCKET_KEY_TTL_S = 3600.0
_MAX_BUCKET_KEYS = 10000


def _evict_expired(now: float) -> None:
    for key, (hits, last_seen) in list(_bucket.items()):
        live = [t for t in hits if now - t < _BUCKET_KEY_TTL_S]
        if live:
            _bucket[key] = (live, last_seen)
        elif now - last_seen >= _BUCKET_KEY_TTL_S:
            del _bucket[key]
        else:
            _bucket[key] = ([], last_seen)

# Bounded memory: unauthenticated login attempts use attacker-chosen emails as
# keys, so the key space must not grow without limit (slow memory exhaustion).
# Past the soft cap the map is pruned to the most recently used keys.
_BUCKET_SOFT_CAP = 10_000
_BUCKET_PRUNE_KEEP = 5_000


def _prune_buckets_if_large(now: float) -> None:
    if len(_bucket) < _BUCKET_SOFT_CAP:
        return
    recent = sorted(_bucket.items(), key=lambda kv: kv[1][-1] if kv[1] else 0.0, reverse=True)[:_BUCKET_PRUNE_KEEP]
    _bucket.clear()
    _bucket.update(recent)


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
<<<<<<< HEAD
    with _bucket_lock:
        _evict_expired(now)
        known = key in _bucket
        hits = list(_bucket[key][0]) if known else []
        hits = [t for t in hits if now - t < window_s]
        if len(hits) >= limit:
            _bucket[key] = (hits[-60:], now)
            raise ApiError("AUTH_RATE_LIMITED", details={"n": int(window_s)})
        if not known and len(_bucket) >= _MAX_BUCKET_KEYS:
            raise ApiError("AUTH_RATE_LIMITED", details={"n": int(window_s)})
        hits.append(now)
        _bucket[key] = (hits[-60:], now)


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
}


def validate_uuid_path_params(request: Request) -> None:
    for name, value in request.path_params.items():
        if name not in _UUID_PATH_PARAMS or not isinstance(value, str):
            continue
        try:
            uuid.UUID(value)
        except (TypeError, ValueError, AttributeError):
            raise ApiError("VALIDATION_ERROR", details={name: "Must be a UUID."}) from None
=======
    _prune_buckets_if_large(now)
    hits = [t for t in _bucket[key] if now - t < window_s]
    if len(hits) >= limit:
        # Earliest hit that will fall out of the window = when a slot frees up.
        retry_after = max(1, round(hits[0] + window_s - now))
        raise ApiError("AUTH_RATE_LIMITED", details={"n": int(window_s), "retry_after_s": retry_after})
    hits.append(now)
    _bucket[key] = hits[-60:]
>>>>>>> 6b1aa19909074db435abab22a26d6559f3371b88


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
    try:
        claims = security.decode_access_token(creds.credentials)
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
    from datetime import datetime, timedelta

    with app_session() as s:
        row = s.execute(
            text("SELECT step_up_at FROM app.sessions WHERE id = CAST(:sid AS uuid)"),
            {"sid": p.session_id},
        ).first()
        step_up_at = row[0] if row else None
    now = datetime.now(UTC)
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
