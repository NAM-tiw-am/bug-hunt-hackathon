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

from .config import cors_origins, settings, validate_production_config
from .deps import Principal, get_principal, require_staff
from .errors import ApiError, api_error_handler, unhandled_error_handler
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


def _error_response(request_id: str, status: int, code: str, message: str) -> JSONResponse:
    """Uniform middleware-level error envelope (matches errors.py shape)."""
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "request_id": request_id, "details": {}}},
        headers={"X-Request-Id": request_id},
    )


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
    """Route-aware request-body caps, mirroring the early Content-Length check.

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

    Registered first so it sits directly inside the HTTP middleware: the 413
    response still flows through the outer layers, keeping the uniform
    security headers and the standard error envelope (request id included).
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = _route_body_limit(scope.get("path", ""), scope.get("method", ""))
        received = 0

        async def counting_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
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
                        "code": "SUBMISSION_INVALID",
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
                return _error_response(
                    request_id,
                    426,
                    "CLIENT_VERSION_UNSUPPORTED",
                    "Your app version is no longer supported. Please refresh.",
                )

        # body size limit (architecture 7.3). Route-aware caps: artifact
        # uploads get the upload cap; the workspace full-document PATCH gets
        # the 8 MiB workspace cap so the advertised cache-miss/recovery
        # window (§6.6) is actually reachable over the wire (the service's
        # 32 KiB normal-admission check stays authoritative for non-recovery
        # bodies); everything else uses the global request cap.
        is_upload = request.url.path == "/v1/uploads"
        is_workspace_change = (
            request.method == "PATCH"
            and request.url.path.startswith("/v1/workspaces/")
            and request.url.path.endswith("/changes")
        )
        if is_upload:
            limit = settings.max_upload_bytes
        elif is_workspace_change:
            limit = settings.workspace_max_bytes
        else:
            limit = settings.max_body_bytes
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
                return _error_response(request_id, 400, "VALIDATION_ERROR", "Invalid Content-Length.")
            if cl_int > limit:
                return _error_response(request_id, 413, "SUBMISSION_INVALID", "Request body too large.")

        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        # Security response headers (REM-026): a complete baseline set rather
        # than the previous partial two.  These are setdefault so a handler may
        # still override (e.g. public cache policy).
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
