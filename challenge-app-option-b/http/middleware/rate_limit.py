"""Fixed-window rate limiter for the credential endpoints.

The window is 60 seconds; each client IP gets 40 attempts per window and the
41st within the same window receives a 429 with a Retry-After hint. Buckets
are process-global, exactly like Option A's module-level ``Map``.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from http.middleware.error_handler import error_response, get_request_id
from http.middleware.validate import http_error

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

WINDOW_MS = 60000
MAX_REQUESTS_PER_WINDOW = 40
CLEANUP_INTERVAL_SECONDS = (WINDOW_MS * 120) / 1000
DEFAULT_PATHS = (
    "/api/auth/register",
    "/api/auth/login",
    "/api/auth/register/",
    "/api/auth/login/",
)


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of one rate-limit check."""

    remaining: int
    retry_after: int | None


buckets: dict[str, dict[str, float]] = {}
_lock = threading.Lock()
_cleanup_started = False
_cleanup_event = threading.Event()


def reset_buckets() -> None:
    """Clear all buckets. Test fixtures call this before each test."""
    with _lock:
        buckets.clear()


def _cleanup_loop() -> None:
    while not _cleanup_event.wait(CLEANUP_INTERVAL_SECONDS):
        reset_buckets()


def _ensure_cleanup_timer() -> None:
    """Start the non-blocking cleanup timer once per process."""
    global _cleanup_started
    with _lock:
        if _cleanup_started:
            return
        _cleanup_started = True
    thread = threading.Thread(target=_cleanup_loop, name="marina-rate-limit-cleanup", daemon=True)
    thread.start()


def _now_ms() -> float:
    """Monotonic clock in milliseconds, the Python counterpart of Date.now()."""
    return time.monotonic() * 1000


def consume(key: str, now_ms: float | None = None) -> RateLimitDecision:
    """Consume one attempt for ``key`` and return the response hints.

    ``now_ms`` is injectable so unit tests can advance the fixed window
    without sleeping; production callers leave it at ``None``.
    """
    _ensure_cleanup_timer()
    now = _now_ms() if now_ms is None else now_ms
    with _lock:
        bucket = buckets.get(key)
        if bucket is None or now - bucket["started_at"] >= WINDOW_MS:
            buckets[key] = {"started_at": now, "count": 1}
            return RateLimitDecision(MAX_REQUESTS_PER_WINDOW - 1, None)
        bucket["count"] += 1
        count = int(bucket["count"])
        remaining = max(0, MAX_REQUESTS_PER_WINDOW - count)
        retry_after = None
        if count > MAX_REQUESTS_PER_WINDOW:
            elapsed = now - bucket["started_at"]
            retry_after = max(1, min(60, math.ceil((WINDOW_MS - elapsed) / 1000)))
        return RateLimitDecision(remaining, retry_after)


def client_key(request: Request) -> str:
    """Use the client host as the bucket key, with a stable fallback."""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    return str(host) if host else "unknown"


def rate_limit(request: Request, response: Response) -> None:
    """FastAPI dependency form of the limiter.

    Call it on the two credential endpoints with ``Depends(rate_limit)``.
    The remaining hint is written to the response; the 429 error carries the
    same hint plus Retry-After so the error handler can apply both.
    """
    decision = consume(client_key(request))
    response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    if decision.retry_after is not None:
        error = http_error(429, "rate_limited", "Too many attempts; slow down.")
        error.headers = {
            "X-RateLimit-Remaining": str(decision.remaining),
            "Retry-After": str(decision.retry_after),
        }
        raise error


class RateLimitMiddleware(BaseHTTPMiddleware):
    """ASGI form of the limiter, equivalent to Express middleware.

    Add it with ``app.add_middleware(RateLimitMiddleware)`` instead of using
    the dependency, never both. Only POST requests to the two credential
    paths are counted.
    """

    def __init__(self, app, paths: tuple[str, ...] = DEFAULT_PATHS) -> None:
        super().__init__(app)
        self.paths = paths

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method != "POST" or request.url.path not in self.paths:
            return await call_next(request)
        decision = consume(client_key(request))
        # The remaining hint is also parked on request state so a later 500
        # response keeps it: Starlette's 500 handler runs outside this
        # middleware, and Option A's Express middleware stamps the header
        # before the route runs, so its error responses carry the hint too.
        request.state.rate_limit_remaining = decision.remaining
        if decision.retry_after is not None:
            response = error_response(
                429,
                "rate_limited",
                "Too many attempts; slow down.",
                get_request_id(request),
            )
            response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
            response.headers["Retry-After"] = str(decision.retry_after)
            return response
        response = await call_next(request)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
        return response
