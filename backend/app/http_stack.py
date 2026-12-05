"""Shared HTTP request pipeline for every FastAPI app factory (REM-002 Wave 1).

Single source of truth for the middleware stack (request-id, body limits,
CORS, security headers, client-version gate), the uniform error envelope and
the non-router endpoints (/health, /readyz, /, /v1/ops/flags), so the
participant app and the staff app can never
drift on request/response semantics. Imported by ``app.participant_app``,
``app.staff_app`` — never copy-pasted.

Nothing in this module may import GT-capable code at module scope: it is
loaded by the participant process. The staff-only health detail branch and
the ops-flags endpoint import their (app-schema only) dependencies lazily
inside the handlers, and those helpers are simply not registered on the
participant app.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.exc import DataError

from .config import cors_origins, settings
from .deps import Principal, get_principal, require_staff
from .errors import ApiError, api_error_handler, error_response, unhandled_error_handler

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("bughunt")


def _header_value(headers, name: bytes) -> str | None:
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _body_size_limit(method: str, path: str) -> int:
    """Route-aware request-body cap (architecture 7.3, §6.6).

    REM-002 review M-20: THE single source of truth for the body cap, used by
    the one authoritative guard (``BodyLimitMiddleware``) for BOTH the
    declared Content-Length early check and the streamed byte counter — the
    pre-fix stack had TWO limit helpers that drifted (the outer one lacked
    the admin challenge-file case, so the 640 KiB upload headroom was
    unreachable: every admin file upload over the plain 512 KiB global cap
    was rejected by the transport before the route-aware cap could apply).
    Artifact uploads get the upload cap; the workspace full-document PATCH
    (which carries the cache-miss/recovery window) gets the 8 MiB workspace
    cap so that window is actually reachable over the wire -- the service's
    32 KiB normal-admission check stays authoritative for non-recovery
    bodies; the admin challenge-file upload gets the endpoint's 512 KiB
    per-file cap plus multipart-encoding headroom; everything else uses the
    global request cap.
    """
    return _route_body_limit(path, method)


def _body_size_error_code(method: str, path: str) -> str:
    """Error code emitted when a body exceeds ``_body_size_limit``.

    REM-002 review M-20: same single-source contract as the limit — the ONE
    guard uses this for both the declared and the streamed rejection paths,
    so a client sees the same code regardless of how the over-limit body was
    sent. Workspace-change bodies are part of the submission contract, so
    they surface ``SUBMISSION_INVALID``; every other route keeps the generic
    ``PAYLOAD_TOO_LARGE`` envelope the global cap has always used (and which
    ``test_body_size_limits.py`` asserts for ``/v1/auth/login``).
    """
    if method == "PATCH" and path.startswith("/v1/workspaces/") and path.endswith("/changes"):
        return "SUBMISSION_INVALID"
    return "PAYLOAD_TOO_LARGE"


class _BodyTooLarge(BaseException):
    """Raised by the streaming body counter once a request body exceeds its cap.

    Subclasses BaseException, not Exception: FastAPI's request handler wraps body
    parsing in a broad ``except Exception`` that would otherwise convert this
    short-circuit into a 400 "error parsing the body" before BodyLimitMiddleware
    can answer 413. BaseException lets it propagate to the middleware's handler.
    """


async def data_error_handler(request: Request, _: DataError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "-")
    return error_response("VALIDATION_ERROR", request_id)


def _error_response(request_id: str, status: int, code: str, message: str) -> JSONResponse:
    """Uniform middleware-level error envelope (matches errors.py shape)."""
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "request_id": request_id, "details": {}}},
        headers={"X-Request-Id": request_id},
    )


def _apply_security_headers(response: JSONResponse) -> JSONResponse:
    """REM-026 security-header baseline, shared by every response this
    middleware emits -- including the early-shed 426/400/413 returns, which
    previously returned before the post-call_next setdefault block and shipped
    without the baseline the same logical failure gets on any other transport
    (review F6). setdefault so a handler may still override (e.g. public cache
    policy)."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "private, no-store")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    # A restrictive default CSP; the SPA ships no inline scripts and loads
    # only self-hosted assets, so 'self' is sufficient.  Handlers that need
    # to relax this (none today) must do so explicitly.
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'",
    )
    return response


def _client_version_lt(candidate: str, minimum: str) -> bool:
    """Loose semver-ish comparison: True when ``candidate`` < ``minimum``.

    Used by the minimum-client-version gate (REM-075).  We compare dot-separated
    numeric components left to right; non-numeric segments sort below numeric
    ones so a dev build like ``0.0.0-dev`` is treated as older than ``1.0.0``.
    """

    def parts(v: str):
        out = []
        for p in v.split("."):
            try:
                out.append((0, int(p)))
            except ValueError:
                out.append((1, p))
        return out

    try:
        return parts(candidate) < parts(minimum)
    except Exception:  # noqa: BLE001 - comparison must never crash the request
        return False


def _route_body_limit(path: str, method: str) -> int:
    """Route-aware request-body caps, shared by every size guard.

    The admin challenge-file route gets its own cap: the endpoint enforces
    512 KiB per file exactly, so the transport cap only adds headroom for
    multipart encoding overhead instead of the plain global cap.
    """
    if path == "/v1/uploads":
        return settings.max_upload_bytes
    if method == "PATCH" and path.startswith("/v1/workspaces/") and path.endswith("/changes"):
        return settings.workspace_max_bytes
    if method == "POST" and path.startswith("/v1/admin/challenges/") and path.endswith("/files"):
        return settings.max_admin_file_body_bytes
    return settings.max_body_bytes


class BodyLimitMiddleware:
    """REM-024 authoritative request-size guard (audit review finding 1;
    REM-002 review M-20: the ONE guard).

    Enforces the route-aware cap (``_body_size_limit``) on BOTH paths with
    the SAME route-aware error code (``_body_size_error_code``):

    - a declared over-limit Content-Length is rejected before the body is
      read at all (the pre-fix stack shed these in an outer guard that sat
      OUTSIDE CORS, so browser clients could not even read the 413 envelope);
    - streamed/chunked bodies are counted as they flow through and rejected
      mid-stream without buffering (this closes the gap a Content-Length
      check alone cannot: a chunked request with no length header).

    It sits innermost — inside CORS — so every 413 it emits still flows
    through the outer request-context middleware: uniform security headers,
    the standard error envelope, and request-id correlation (the id the
    outer middleware already stamped into ``scope["state"]`` is reused, never
    re-minted). The pre-fix stack ran a SECOND, outer ASGI guard whose
    streamed catch never fired (this one caught first) and whose code was
    hardcoded ``SUBMISSION_INVALID`` — so a streamed over-limit login body
    answered SUBMISSION_INVALID while a declared one answered
    PAYLOAD_TOO_LARGE; that second guard was removed (M-20).
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "")
        path = scope.get("path", "")
        limit = _body_size_limit(method, path)
        error_code = _body_size_error_code(method, path)
        state = scope.setdefault("state", {})
        request_id = str(
            state.get("request_id") or _header_value(scope.get("headers", []), b"x-request-id") or uuid.uuid4().hex[:16]
        )
        state["request_id"] = request_id

        async def _reject(code: str) -> None:
            # Transport-level rejection: always HTTP 413 (the catalog status
            # for the CODE may differ — e.g. SUBMISSION_INVALID maps to 422
            # when the workspace service raises it; the transport cap itself
            # is a 413 by definition).
            response = error_response(code, request_id, message="Request body too large.")
            response.status_code = 413
            response.headers["X-Request-Id"] = request_id
            response.headers["Cache-Control"] = "private, no-store"
            await response(scope, receive, send)

        # Declared Content-Length: client-controlled and only a hint, but an
        # obviously over-limit declaration is shed before reading any bytes.
        declared = _header_value(scope.get("headers", []), b"content-length")
        if declared is not None:
            try:
                declared_bytes = int(declared)
            except ValueError:
                # Catalog status (422 for VALIDATION_ERROR), matching the
                # ApiError envelope a handler would raise for bad input.
                response = error_response("VALIDATION_ERROR", request_id, message="Invalid Content-Length.")
                response.headers["X-Request-Id"] = request_id
                await response(scope, receive, send)
                return
            if declared_bytes > limit:
                await _reject(error_code)
                return

        received = 0
        response_started = False

        async def send_wrapper(message):
            # The over-limit envelope below may only be emitted when the app
            # has NOT started its own response; a route that answers before
            # finishing the body would otherwise get a second (illegal)
            # response start.
            nonlocal response_started
            if message["type"] in ("http.response.start", "http.response.body"):
                response_started = True
            await send(message)

        async def counting_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    # Defense-in-depth: unreachable in the wired stack (see
                    # the class docstring) -- kept so this class stays a
                    # complete standalone guard for any future stack where
                    # nothing outer counts bodies.
                    raise _BodyTooLarge()
            return message

        try:
            await self.app(scope, counting_receive, send_wrapper)
        except _BodyTooLarge:
            if response_started:
                log.error(
                    "body-size guard hit after response start (request_id=%s); cannot send the over-limit envelope",
                    request_id,
                )
                raise
            await _reject(error_code)


def configure_http_stack(app: FastAPI) -> None:
    """Apply the shared middleware stack, CORS and exception handlers.

    Both app factories call this exactly once;
    the middleware registration order below is: request-context (outermost)
    -> CORS -> body-limit (innermost), then the uniform error handlers.
    REM-002 review M-20: the request-body cap has exactly ONE guard
    (BodyLimitMiddleware, innermost — inside CORS so its 413 envelopes carry
    the CORS headers browser clients need to read them). The old second,
    outer ASGI guard was removed: its streamed catch could never fire (the
    inner guard caught first with a hardcoded code), its declared-CL check
    shadowed the route-aware cap for admin uploads, and its early 413s
    bypassed CORS.
    """
    # BodyLimitMiddleware is added FIRST so it lands innermost: it must count
    # the bytes the endpoint is about to buffer, and its 413 responses still
    # pass through CORS and the HTTP middleware's header/envelope
    # post-processing.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-BHCTF-Client",
            # v3.6 §6.3: the workspace lease travels in this header on every
            # autosave request, so it must survive the CORS preflight.
            "X-Workspace-Lease",
            # REM-075: the SPA sends its build version on every /v1 request;
            # the header must survive CORS preflight for the gate to work.
            settings.client_version_header,
        ],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        # Minimum client version gate (REM-075): a stale cached SPA must not
        # drive a broken contract against a newer API.  Empty setting = off
        # (dev).  We only gate the versioned /v1 surface so health checks and
        # the public root are unaffected.  When the gate is armed it fails
        # closed: the stale cached SPA this control exists for is exactly the
        # client that sends no version header (the platform SPA always sends
        # one, see frontend/src/lib/api.ts), so a missing header is treated
        # as unsupported rather than skipped.
        mv = settings.minimum_client_version
        if mv and request.url.path.startswith("/v1"):
            cv = request.headers.get(settings.client_version_header, "")
            if not cv or _client_version_lt(cv, mv):
                return _apply_security_headers(
                    _error_response(
                        request_id,
                        426,
                        "CLIENT_VERSION_UNSUPPORTED",
                        "Your app version is no longer supported. Please refresh.",
                    )
                )

        # REM-002 review M-20: the request-body cap is enforced by exactly ONE
        # guard — BodyLimitMiddleware (innermost, inside CORS) — for declared
        # and streamed bodies alike, with one route-aware error code. The
        # early declared-Content-Length shed that used to live here was
        # removed: it answered before CORS (browser clients could not read
        # the 413 envelope) and duplicated the inner guard's check.

        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        # Security response headers (REM-026): a complete baseline set; the
        # same helper also covers the early-shed returns above so the header
        # set cannot drift between response paths.
        response = _apply_security_headers(response)
        # Public, cacheable surfaces: the static public event/rules reads and the
        # lightweight liveness probe. The staff-only ?detail=full health response
        # carries job counts and lease owners, so it must stay private and
        # uncached (audit Bug 8); the setdefault above already pins it to
        # "private, no-store".
        is_public_path = request.url.path.startswith("/v1/public") or request.url.path.startswith("/health")
        if is_public_path and request.query_params.get("detail") != "full":
            response.headers["Cache-Control"] = "public, max-age=10"
        return response

    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(DataError, data_error_handler)

    # Keep the error envelope uniform: FastAPI's default RequestValidationError
    # body is a bare {"detail": [...]}; wrap it in the same {"error": {...}}
    # envelope every other error uses so clients (and the frontend error
    # parser) never see two 422 shapes.
    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "-")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed.",
                    "request_id": request_id,
                    "details": {
                        "errors": [
                            {"loc": list(e.get("loc", [])), "type": e.get("type"), "msg": e.get("msg")}
                            for e in exc.errors()
                        ]
                    },
                }
            },
        )

    # REM-056: every unhandled 500 gets a request-correlated structured log
    # (request id, route, method, error class) so incident diagnosis does not
    # depend on guessing from a generic client error. The response envelope
    # already carries the same request id.
    @app.exception_handler(Exception)
    async def logged_unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "-")
        log.error(
            "unhandled_error request_id=%s method=%s route=%s error=%s",
            request_id,
            request.method,
            request.url.path,
            f"{exc.__class__.__module__}.{exc.__class__.__name__}: {exc}",
            exc_info=exc,
        )
        return await unhandled_error_handler(request, exc)


# --- shared non-router endpoints ---------------------------------------------


def add_health_endpoint(app: FastAPI, *, staff_detail: bool) -> None:
    """Register GET /health.

    ``staff_detail=False`` (participant app): the public probe only — the
    staff ``?detail=full`` branch is NOT registered on the participant
    surface, so worker/queue signals cannot leak there.

    ``staff_detail=True`` (staff app): the combined
    behavior verbatim, including the staff-only ``?detail=full`` branch.
    """

    @app.get("/health")
    def health(request: Request, detail: str | None = None):
        from .db import health_probe

        probe = health_probe()
        status = 200 if probe["database_app"] == "up" else 503
        body = {"status": "ok" if status == 200 else "degraded", **probe}
        if not staff_detail or detail != "full":
            return JSONResponse(status_code=status, content=body)
        # REM-056: staff-only ?detail=full adds worker/queue signals for
        # incident diagnosis. The principal is resolved from the bearer
        # header (401 without a token, 403 for non-staff); queue depth and
        # lease owners come from the app.jobs table via the app session.
        # Resolve the bearer credentials explicitly: calling get_principal
        # directly would leave its `creds` parameter at the FastAPI
        # `Depends(...)` sentinel object (audit finding) instead of parsing
        # the header, turning this branch into a 500 for every caller.
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        creds = HTTPAuthorizationCredentials(scheme=scheme, credentials=token) if token else None
        principal = get_principal(request, creds)
        if principal.role not in ("reviewer", "organizer", "admin"):
            raise ApiError("AUTH_FORBIDDEN")
        from .db import app_session

        with app_session() as s:
            from sqlalchemy import text as _text

            jobs = s.execute(_text("SELECT status, count(*) FROM app.jobs GROUP BY status")).all()
            running = s.execute(
                _text("SELECT lease_owner, max(updated_at) FROM app.jobs WHERE status='running' GROUP BY lease_owner")
            ).all()
            # REM-021: is a scheduler leader elected? The worker holds the
            # singleton advisory lock on a dedicated connection for its
            # lifetime, so "free" with workers deployed means the deadline
            # auto-submit scan is NOT running anywhere - a silent scoring
            # outage no job counter can express.
            from .auto_submit import AUTO_SUBMIT_LEADER_LOCK_KEY as _leader_key

            leader = s.execute(
                _text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = :k"),
                {"k": _leader_key},
            ).scalar_one()
        body["jobs"] = {r[0]: int(r[1]) for r in jobs}
        body["worker_lease_owners"] = [
            {"lease_owner": r[0], "last_seen": r[1].isoformat() if r[1] else None} for r in running
        ]
        body["scheduler_leader_lock"] = "held" if int(leader) > 0 else "free"
        return JSONResponse(status_code=status, content=body)


def add_ops_flags_endpoint(app: FastAPI) -> None:
    """Register GET /v1/ops/flags (staff-only runtime feature-flag view)."""

    @app.get("/v1/ops/flags")
    def ops_flags(p: Principal = Depends(require_staff())):
        """REM-036: current runtime feature flags (staff-only view)."""
        from .feature_flags import status as flags_status

        return {"flags": flags_status()}


def add_readyz_endpoint(app: FastAPI, *, extra_checks: Mapping[str, Callable[[], bool]] | None = None) -> None:
    """Register GET /readyz (app-surface readiness probe).

    ``extra_checks`` (default None) appends per-process dependency probes to
    the checks dict: each callable returns True (reported "up") or False
    ("down"), a raised exception counts as "down", and any "down" entry
    makes the response 503. It exists for the STAFF app's GT-engine probe
    (PR #71 review: the staff process is the GT-authoring surface, so its
    readiness must include the GT engine). The participant app passes
    nothing and keeps the app-surface-only body — see the invariant comment
    inside the handler.
    """

    @app.get("/readyz")
    def readyz():
        """REM-056: readiness = the app can actually serve traffic.

        Lightweight liveness stays on /health; readiness adds the schema
        state (migrations applied) and the app.jobs table so a booting API
        that has not migrated yet, or a DB that lost its schema, is reported
        NOT ready rather than half-broken. 503 body carries the failed probe.
        """
        from sqlalchemy import text as _text

        from .db import app_session, health_probe

        probe = health_probe()
        checks: dict[str, str] = {"database_app": probe.get("database_app", "down")}
        # REM-002 (post-split): this process holds no gt credential and does
        # not run evaluation, so readiness is the app surface only (app DB,
        # schema, jobs). The evaluator/GT process reports its own readiness;
        # a GT outage must not pull the participant API out of load balancing.
        # PR #71 review: that invariant still holds — the GT probe reaches
        # /readyz ONLY through the staff app's extra_checks wiring below, so
        # the participant body can never gain a database_gt key by drift.
        if checks["database_app"] == "up":
            try:
                with app_session() as s:
                    s.execute(_text("SELECT 1 FROM app.schema_migrations LIMIT 1"))
                    s.execute(_text("SELECT 1 FROM app.jobs LIMIT 1"))
                    # REM-036: the runtime flag overlay must exist too; an API
                    # started before migration 0014 fails every gated request
                    # closed (503) while looking ready.
                    s.execute(_text("SELECT 1 FROM app.feature_flags LIMIT 1"))
                checks["schema"] = "up"
            except Exception:  # noqa: BLE001 - readiness reports the failure, not the reason
                checks["schema"] = "down"
        else:
            checks["schema"] = "unknown"
        for name, check in (extra_checks or {}).items():
            # Per-process dependency probes (staff GT engine): a probe must
            # never be able to crash readiness — a raise counts as "down" so
            # the 503 body still names the failed check.
            try:
                checks[name] = "up" if check() else "down"
            except Exception:  # noqa: BLE001 - readiness reports the failure, not the reason
                checks[name] = "down"
        ready = all(value == "up" for value in checks.values())
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"status": "ready" if ready else "not-ready", "checks": checks},
        )


def add_root_endpoint(app: FastAPI) -> None:
    """Register GET / (root marker; the user-facing app is the Vite SPA)."""

    @app.get("/")
    def root() -> dict:
        return {"app": app.title, "status": "ok"}
