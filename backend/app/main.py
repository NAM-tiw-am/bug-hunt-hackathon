"""FastAPI application factory (participant + staff API).

Request pipeline (architecture 7.3): request ID -> size/type limits ->
authenticate -> authorize -> validate -> bounded transaction -> audit ->
stable error envelope with request ID. No scoring logic lives in handlers.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import MutableMapping
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.exc import DataError

from .config import cors_origins, settings, validate_production_config
from .deps import Principal, get_principal, require_staff, validate_uuid_path_params
from .errors import ApiError, api_error_handler, error_response, unhandled_error_handler
from .routers import (
    admin,
    admin_levels,
    admin_malpractice,
    announcements,
    auth,
    challenges,
    execution,
    leaderboard,
    levels,
    public,
    review,
    state,
    submissions,
    workspace,
)

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("bughunt")


def _header_value(headers, name: bytes) -> str | None:
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _body_size_limit(method: str, path: str) -> int:
    """Route-aware request-body cap (architecture 7.3, §6.6).

    Delegates to ``_route_body_limit`` so the HTTP guard's early Content-Length
    check and the ASGI guards' streaming counters count against the SAME
    number: two independent route tables had drifted, and a declared-length
    admin challenge-file upload at the endpoint's documented 512 KiB cap was
    rejected by the outer guard (global cap, no multipart headroom) before the
    route-aware cap could apply.
    Artifact uploads get the upload cap; the workspace full-document PATCH
    (which carries the cache-miss/recovery window) gets the 8 MiB workspace
    cap so that window is actually reachable over the wire -- the service's
    32 KiB normal-admission check stays authoritative for non-recovery
    bodies; POST admin challenge-file uploads get ``max_admin_file_body_bytes``
    (512 KiB file cap + 128 KiB multipart headroom) so the route's 512 KiB
    per-file cap stays authoritative; everything else uses the global request
    cap.
    """
    return _route_body_limit(path, method)


def _body_size_error_code(method: str, path: str) -> str:
    """Error code emitted when a body exceeds ``_body_size_limit``.

    Mirrors the HTTP ``request_context_middleware`` so a client sees the same
    code regardless of which guard (declared Content-Length vs streamed bytes)
    fires. Workspace-change bodies are part of the submission contract, so
    they surface ``SUBMISSION_INVALID``; every other route keeps the generic
    ``PAYLOAD_TOO_LARGE`` envelope the global cap has always used (and which
    ``test_body_size_limits.py`` asserts for ``/v1/auth/login``).
    """
    if method == "PATCH" and path.startswith("/v1/workspaces/") and path.endswith("/changes"):
        return "SUBMISSION_INVALID"
    return "PAYLOAD_TOO_LARGE"


class _BodyTooLarge(Exception):
    """Raised by the counting receive when the streamed body exceeds the cap."""


class BodySizeLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = scope.get("headers", [])
        # Request-id correlation: reuse the id the outer HTTP middleware
        # already stamped into scope["state"] (it runs before this ASGI
        # guard and injects it into request.state for logging) instead of
        # minting a fresh one. A streamed 413 envelope previously carried a
        # different request_id from the X-Request-Id response header, and
        # neither matched the server logs - defeating the correlation the id
        # exists for.
        state = scope.setdefault("state", {})
        request_id = state.get("request_id") or _header_value(headers, b"x-request-id") or uuid.uuid4().hex[:16]
        state["request_id"] = request_id
        scope["headers"] = [(key, value) for key, value in headers if key.lower() != b"x-request-id"]
        scope["headers"].append((b"x-request-id", request_id.encode("latin-1")))
        limit = _body_size_limit(scope.get("method", ""), scope.get("path", ""))
        error_code = _body_size_error_code(scope.get("method", ""), scope.get("path", ""))
        declared = _header_value(headers, b"content-length")
        if declared is not None:
            try:
                declared_bytes = int(declared)
            except ValueError:
                await error_response("VALIDATION_ERROR", request_id)(scope, receive, send)
                return
            if declared_bytes > limit:
                await error_response(error_code, request_id)(scope, receive, send)
                return
        # Stream bodies through instead of buffering them (REM-083): chunks are
        # forwarded to the app as they arrive and only the running byte total
        # is kept, so an over-limit body is rejected without ever holding it in
        # memory. The previous implementation replayed a fully buffered copy,
        # which pinned ~max_upload_bytes per in-flight request and turned the
        # artifact-upload burst at event start into an OOM-shaped hazard.
        transferred = 0
        response_started = False

        async def send_wrapper(message):
            # Track whether the app has already begun its response so the
            # _BodyTooLarge catch below can never emit a second (illegal)
            # response start. Reading the body and streaming a response
            # concurrently is not a pattern any current route uses; this
            # guard makes that invariant structural instead of documented.
            nonlocal response_started
            if message["type"] in ("http.response.start", "http.response.body"):
                response_started = True
            await send(message)

        async def counting_receive():
            nonlocal transferred
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                if chunk:
                    transferred += len(chunk)
                    if transferred > limit:
                        raise _BodyTooLarge
            return message

        try:
            await self.app(scope, counting_receive, send_wrapper)
        except _BodyTooLarge:
            # Invariant enforced above: the app had not started a response
            # (it was still reading the body), so emitting the envelope here
            # is a legal ASGI sequence. If a future route ever streams a
            # response while reading the body, we log loudly instead of
            # corrupting the exchange with a second response.
            if response_started:
                log.error(
                    "body-size guard hit after response start (request_id=%s); cannot send the over-limit envelope",
                    request_id,
                )
                raise
            await error_response(error_code, request_id)(scope, receive, send)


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


class _BodyTooLarge(BaseException):
    """Raised by the streaming body counter once a request body exceeds its cap.

    Subclasses BaseException, not Exception: FastAPI's request handler wraps body
    parsing in a broad ``except Exception`` that would otherwise convert this
    short-circuit into a 400 "error parsing the body" before BodyLimitMiddleware
    can answer 413. BaseException lets it propagate to the middleware's handler.
    """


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
    """REM-024 authoritative request-size guard (audit review finding 1).

    Streams every request body through a byte counter and aborts with the 413
    envelope once the route-aware cap is exceeded. This closes the gap the
    early Content-Length check cannot: a chunked request without a
    Content-Length header used to bypass the early check and be buffered in
    full by the endpoint before its own size check ran.

    Added before CORS and BodySizeLimitMiddleware, so it sits innermost, two
    layers deep inside the HTTP middleware: its own counter below can only
    fire as defense-in-depth (the outer BodySizeLimitMiddleware counts the
    same chunks against the same route-aware cap and sheds first), and its
    413 response still flows through the outer layers, keeping the uniform
    security headers and the standard error envelope (request id included).
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = _route_body_limit(scope.get("path", ""), scope.get("method", ""))
        # Same route-aware error code the HTTP guard and
        # BodySizeLimitMiddleware emit: one code per route regardless of
        # which guard sheds the body or which transport carried it. The
        # hardcoded SUBMISSION_INVALID this replaces answered SUBMISSION_INVALID
        # for every streamed over-cap body while the same body with a declared
        # Content-Length got PAYLOAD_TOO_LARGE (or SUBMISSION_INVALID only on
        # the workspace route) -- the exact split the TODO's DB-7 pre-fix
        # symptom text describes.
        error_code = _body_size_error_code(scope.get("method", ""), scope.get("path", ""))
        received = 0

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
            await self.app(scope, counting_receive, send)
        except _BodyTooLarge:
            request_id = str(scope.get("state", {}).get("request_id", ""))
            response = JSONResponse(
                status_code=413,
                content={
                    "error": {
                        "code": error_code,
                        "message": "Request body too large.",
                        "request_id": request_id,
                        "details": {},
                    }
                },
                headers={"X-Request-Id": request_id, "Cache-Control": "private, no-store"},
            )
            await response(scope, receive, send)


# REM-036: runtime feature flags (operator kill switches) live in the
# app.feature_flags table; backend/app/feature_flags.py owns the catalog,
# the fail-closed environment ceilings and the read cache. GET /v1/ops/flags
# (staff view) and POST /v1/admin/ops/flags/{name} (admin + step-up, audited)
# are the only surfaces.


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail closed on insecure configuration (REM-025): a production process
    # must never boot on dev secrets / dev DB URLs / an empty CORS allow-list.
    violations = validate_production_config()
    if violations:
        for v in violations:
            log.critical("startup config violation: %s", v)
        raise RuntimeError("Refusing to start in production with insecure configuration: " + "; ".join(violations))
    # REM-002: fail-loud marker so a production boot can never silently run
    # pre-split.  The durable fix is a separate evaluator service that owns
    # the GT credential while this API runs as app_api only (owner decision
    # ADR-007); until the split lands, the warning fires once per process.
    if settings.environment == "production":
        log.warning(
            "REM-002: the participant API process still holds the GT credential; "
            "the evaluator split (docs/SECURITY_ARCHITECTURE.md) must be completed before the event."
        )
    log.info("starting Bug Hunt CTF API profile=%s environment=%s", settings.profile, settings.environment)
    yield
    log.info("shutdown complete")


def create_app() -> FastAPI:
    app = FastAPI(
        title="Bug Hunt CTF Platform API",
        version="1.0.0",
        lifespan=lifespan,
        dependencies=[Depends(validate_uuid_path_params)],
        docs_url="/v1/docs" if settings.environment == "development" else None,
        openapi_url="/v1/openapi.json" if settings.environment == "development" else None,
    )

    # Exact-origin CORS allow-list; no wildcards (NET-05).
    # BodyLimitMiddleware is added FIRST so it lands innermost: it must count
    # the bytes the endpoint is about to buffer, and its 413 responses still
    # pass through the HTTP middleware's header/envelope post-processing.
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
    app.add_middleware(BodySizeLimitMiddleware)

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

        # body size limit (architecture 7.3). Route-aware caps resolved by the
        # shared ``_body_size_limit`` helper so this guard and the ASGI
        # ``BodySizeLimitMiddleware`` enforce the same limit per route. The
        # outermost HTTP middleware runs *before* the ASGI body guard, so a
        # declared over-limit body is shed here; the error code must match what
        # the ASGI guard would emit for the same route (``_body_size_error_code``)
        # or a client sees one code when it sends Content-Length and another
        # when it streams -- e.g. an oversized /v1/auth/login body returned
        # SUBMISSION_INVALID here while the ASGI guard returned PAYLOAD_TOO_LARGE.
        limit = _body_size_limit(request.method, request.url.path)
        error_code = _body_size_error_code(request.method, request.url.path)
        cl = request.headers.get("content-length")
        if cl:
            # Content-Length is client-controlled and only a hint; we still
            # enforce it early to shed obvious abuse, but the streaming byte
            # counter in BodyLimitMiddleware is the authoritative guard
            # (REM-024): it also caps chunked requests that arrive without a
            # Content-Length header.
            try:
                cl_int = int(cl)
            except ValueError:
                return _apply_security_headers(_error_response(request_id, 400, "VALIDATION_ERROR", "Invalid Content-Length."))
            if cl_int > limit:
                return _apply_security_headers(_error_response(request_id, 413, error_code, "Request body too large."))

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

    for router in (
        public.router,
        auth.router,
        state.router,
        challenges.router,
        levels.router,
        submissions.router,
        leaderboard.router,
        announcements.router,
        review.router,
        admin.router,
        admin_levels.router,
        # --- v3.6: workspace service routes ---
        workspace.router,
        admin_malpractice.router,
        # --- v3.6: execution control plane routes ---
        execution.router,
    ):
        app.include_router(router, prefix="/v1")

    @app.get("/health")
    def health(request: Request, detail: str | None = None):
        from .db import health_probe

        probe = health_probe()
        status = 200 if probe["database_app"] == "up" else 503
        body = {"status": "ok" if status == 200 else "degraded", **probe}
        # REM-056: staff-only ?detail=full adds worker/queue signals for
        # incident diagnosis. The principal is resolved from the bearer
        # header (401 without a token, 403 for non-staff); queue depth and
        # lease owners come from the app.jobs table via the app session.
        if detail == "full":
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
                    _text(
                        "SELECT lease_owner, max(updated_at) FROM app.jobs WHERE status='running' GROUP BY lease_owner"
                    )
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

    @app.get("/v1/ops/flags")
    def ops_flags(p: Principal = Depends(require_staff())):
        """REM-036: current runtime feature flags (staff-only view)."""
        from .feature_flags import status as flags_status

        return {"flags": flags_status()}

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
        ready = checks["database_app"] == "up" and checks.get("schema") == "up"
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"status": "ready" if ready else "not-ready", "checks": checks},
        )

    @app.get("/")
    def root() -> dict:
        # Root marker so the API URL is not a 404. The user-facing app is the
        # Vite SPA on the frontend port (default 5173).
        return {"app": app.title, "status": "ok"}

    return app


app = create_app()
