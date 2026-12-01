"""FastAPI entrypoint for the Marina challenge app (Option A: server.js)."""

from __future__ import annotations

import mimetypes
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http.middleware.error_handler import error_response, register_error_handlers
from http.middleware.rate_limit import RateLimitMiddleware
from http.middleware.session import session_middleware
from http.middleware.validate import http_error
from http.routes import admin, audit, auth, bookmarks, comments, health, notes, profile, search, tags
from pathlib import Path
from typing import Any

import uvicorn
from config import default as config
from config import env
from db.client import open_db
from db.seeds.campus import seed_if_empty
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from workers.digest import start_worker, stop_worker

VERSION = "2.0.0"
PUBLIC_DIR = Path(__file__).with_name("public")

# Express/serve-static labels .js assets as application/javascript. Python's
# mimetypes defaults to text/javascript, so register the Option A label once
# before StaticFiles resolves media types. Only .js is affected.
mimetypes.add_type("application/javascript", ".js")

ASSET_TOKEN = "__ASSET_VERSION__"
HTML_FILES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/admin": "admin.html",
    "/admin.html": "admin.html",
}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    start_worker(env.digest_interval_seconds)
    yield
    stop_worker()


class RequestContextMiddleware:
    """Attach a request id and enforce the JSON body byte limit.

    The id is stored in the ASGI scope state before any other middleware or
    route runs, so error envelopes and the 404 fallback can echo it. Bodies
    are buffered once and replayed downstream; an oversized body is rejected
    with the project's error envelope instead of a framework 413 page.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id

        # express.json only parses application/json. Other media types leave
        # the body untouched, so replay an empty body and let Body defaults
        # supply {}. The byte limit applies only to JSON requests.
        media_type = ""
        for name, value in scope.get("headers", []):
            if name.lower() == b"content-type":
                media_type = value.decode("latin-1").split(";", 1)[0].strip().lower()
                break
        is_json = media_type == "application/json"

        body = b""
        if is_json:
            chunks: list[bytes] = []
            total = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                total += len(chunk)
                if total > config.json_body_limit_bytes:
                    response = error_response(413, "body_too_large", "Request body is too large.", request_id)
                    await response(scope, receive, send)
                    return
                chunks.append(chunk)
                if not message.get("more_body", False):
                    break
            body = b"".join(chunks)
        else:
            # express.json ignores non-JSON media types. Consume the real body
            # so no http.request message stays queued for the inner
            # BaseHTTPMiddleware/StaticFiles stream, then replay an empty one.
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                if not message.get("more_body", False):
                    break

        delivered = False

        async def replay() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def create_app() -> FastAPI:
    """Build the Marina application with the Option A middleware order."""
    db = open_db()
    seed_if_empty(db)

    app = FastAPI(
        title="Marina",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    # Starlette wraps middleware in reverse registration order. The request
    # context must be outermost, the asset shell handler next, then the rate
    # limiter, then sessions, so routes see a fully prepared request.
    app.middleware("http")(session_middleware)

    @app.middleware("http")
    async def asset_version_middleware(request: Request, call_next: Any) -> Any:
        filename = HTML_FILES.get(request.url.path) if request.method in ("GET", "HEAD") else None
        if filename is None:
            return await call_next(request)
        html = (PUBLIC_DIR / filename).read_bytes().decode("utf-8").replace(ASSET_TOKEN, VERSION)
        return HTMLResponse(content="" if request.method == "HEAD" else html)

    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(RequestContextMiddleware)

    register_error_handlers(app)

    routers = (
        auth.router,
        notes.router,
        search.router,
        comments.router,
        tags.router,
        bookmarks.router,
        profile.router,
        admin.router,
        audit.router,
        health.router,
    )
    for router in routers:
        app.include_router(router)

    # Express routes GET and HEAD identically. FastAPI's APIRoutes do not add
    # HEAD automatically, so mirror GET onto HEAD for every declared route.
    # Included routers keep their own route objects, so cover both the app and
    # the routers. The catch-all is declared below and has no GET, so it is
    # left untouched.
    route_sets = [app.routes]
    route_sets.extend(router.routes for router in routers)
    for routes in route_sets:
        for route in routes:
            if isinstance(route, APIRoute) and "GET" in route.methods:
                route.methods.add("HEAD")

    # Snapshot the declared API routes before the fallback routes are added.
    # Express answers OPTIONS from the routes it declared, not from its final
    # 404 middleware, so the catch-all and the OPTIONS handler below are excluded.
    declared_api_routes = tuple(route for router in routers for route in router.routes if isinstance(route, APIRoute))

    # A path with the wrong HTTP method is still an unmatched path in Option
    # A. StaticFiles would answer 405, so catch those methods here and keep
    # the hand-built 404 envelope.
    @app.api_route(
        "/{path:path}",
        methods=["POST", "PUT", "PATCH", "DELETE", "TRACE"],
        include_in_schema=False,
    )
    def unmatched_method(path: str) -> None:
        raise http_error(404, "not_found", "No such route.")

    # Express auto-answers OPTIONS for declared paths with the methods of
    # every matching route, in registration order with HEAD after GET.
    @app.api_route("/{path:path}", methods=["OPTIONS"], include_in_schema=False)
    async def options_for_declared_route(request: Request, path: str) -> Any:
        allowed: list[str] = []
        for route in declared_api_routes:
            if not route.path_regex.match(request.scope["path"]):
                continue
            ordered = [method for method in ("GET", "HEAD") if method in route.methods]
            ordered.extend(sorted(route.methods - {"GET", "HEAD"}))
            for method in ordered:
                if method not in allowed:
                    allowed.append(method)
        if not allowed:
            raise http_error(404, "not_found", "No such route.")
        value = ",".join(allowed)
        return HTMLResponse(value, status_code=200, headers={"Allow": value})

    # Unmatched GET and HEAD paths fall through to this root mount;
    # StaticFiles raises a 404 that the registered handler renders as the
    # project's JSON envelope.
    app.mount("/", StaticFiles(directory=str(PUBLIC_DIR)))
    return app


app = create_app()


if __name__ == "__main__":
    # nginx proxies /api to this fixed loopback target (owner decision Q8).
    uvicorn.run(app, host="127.0.0.1", port=8081, log_level="info")
