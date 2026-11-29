"""FastAPI application factory (participant + staff API).

Request pipeline (architecture 7.3): request ID -> size/type limits ->
authenticate -> authorize -> validate -> bounded transaction -> audit ->
stable error envelope with request ID. No scoring logic lives in handlers.
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError

from .config import cors_origins, settings
from .deps import validate_uuid_path_params
from .errors import ApiError, api_error_handler, error_response, unhandled_error_handler
from .routers import (
    admin,
    admin_levels,
    announcements,
    auth,
    challenges,
    leaderboard,
    levels,
    public,
    review,
    state,
    submissions,
)

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("bughunt")


def _header_value(headers, name: bytes) -> str | None:
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


class BodySizeLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = scope.get("headers", [])
        request_id = _header_value(headers, b"x-request-id") or uuid.uuid4().hex[:16]
        scope["headers"] = [(key, value) for key, value in headers if key.lower() != b"x-request-id"]
        scope["headers"].append((b"x-request-id", request_id.encode("latin-1")))
        limit = settings.max_upload_bytes if scope.get("path") == "/v1/uploads" else settings.max_body_bytes
        declared = _header_value(headers, b"content-length")
        if declared is not None:
            try:
                declared_bytes = int(declared)
            except ValueError:
                await error_response("VALIDATION_ERROR", request_id)(scope, receive, send)
                return
            if declared_bytes > limit:
                await error_response("PAYLOAD_TOO_LARGE", request_id)(scope, receive, send)
                return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > limit:
                await error_response("PAYLOAD_TOO_LARGE", request_id)(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        payload = bytes(body)

        async def replay_receive():
            return {"type": "http.request", "body": payload, "more_body": False}

        await self.app(scope, replay_receive, send)


async def data_error_handler(request: Request, _: DataError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", "-")
    return error_response("VALIDATION_ERROR", request_id)


@asynccontextmanager
async def lifespan(app: FastAPI):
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
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-BHCTF-Client"],
        max_age=600,
    )
    app.add_middleware(BodySizeLimitMiddleware)

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "private, no-store")
        if request.url.path.startswith("/v1/public") or request.url.path.startswith("/health"):
            response.headers["Cache-Control"] = "public, max-age=10"
        return response

    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(DataError, data_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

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
    ):
        app.include_router(router, prefix="/v1")

    @app.get("/health")
    def health():
        from .db import health_probe

        probe = health_probe()
        status = 200 if probe["database_app"] == "up" else 503
        return JSONResponse(status_code=status, content={"status": "ok" if status == 200 else "degraded", **probe})

    @app.get("/")
    def root() -> dict:
        # Root marker so the API URL is not a 404. The user-facing app is the
        # Vite SPA on the frontend port (default 5173).
        return {"app": app.title, "status": "ok"}

    return app


app = create_app()
