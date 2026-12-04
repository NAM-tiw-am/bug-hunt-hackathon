"""Central error envelope and exception handlers for the Marina app.

Full details go to the server log only. Response bodies never contain driver
messages, stack traces or file paths. This is the Python counterpart of
``http/middleware/error-handler.js``.
"""

from __future__ import annotations

import sys
import uuid
from http.middleware.validate import ApiError
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

LOG_PREFIX = "[marina:error]"
GENERIC_DETAIL = "Something went wrong on our side."


def get_request_id(request: Request | None) -> str:
    """Return the request id placed on request state by the entrypoint.

    A fresh UUID is used as a last resort so every envelope carries a valid
    id even when a handler is invoked outside the request-id middleware.
    """
    state = getattr(request, "state", None)
    if state is not None:
        for name in ("request_id", "id"):
            value = getattr(state, name, None)
            if value:
                return str(value)
    return str(uuid.uuid4())


def error_body(status: int, code: str, detail: str, request_id: str) -> dict[str, Any]:
    """Build the three-field JSON body shared by every error response."""
    return {"error": code, "detail": detail, "request_id": request_id}


def error_response(status: int, code: str, detail: str, request_id: str) -> JSONResponse:
    """Build a JSON error response with the project envelope."""
    safe_status = status if isinstance(status, int) and not isinstance(status, bool) and 400 <= status <= 599 else 500
    return JSONResponse(status_code=safe_status, content=error_body(safe_status, code, detail, request_id))


def _log_server_error(request: Request | None, message: str) -> None:
    """Write the full message to stderr, never to the response body."""
    method = getattr(request, "method", "") or ""
    url = getattr(request, "url", None)
    path = ""
    if url is not None:
        path = str(getattr(url, "path", "") or "")
        query = str(getattr(url, "query", "") or "")
        if query:
            path = f"{path}?{query}"
    print(f"{LOG_PREFIX} {method} {path} - {message}", file=sys.stderr)


def _safe_response(request: Request | None, status: int, code: str, detail: str, message: str | None) -> JSONResponse:
    """Map 5xx to the generic envelope and log the original message."""
    safe_status = status if isinstance(status, int) and not isinstance(status, bool) and 400 <= status <= 599 else 500
    if safe_status >= 500:
        _log_server_error(request, message if message is not None else detail)
        response = error_response(500, "internal_error", GENERIC_DETAIL, get_request_id(request))
        remaining = getattr(getattr(request, "state", None), "rate_limit_remaining", None)
        if remaining is not None:
            # A 500 is rendered outside the rate-limit middleware, but Option A
            # stamps the remaining hint before the route runs, so error
            # responses on the credential paths carry it too.
            response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
    return error_response(safe_status, code, detail, get_request_id(request))


def _apply_extra_headers(response: JSONResponse, exc: object) -> None:
    """Carry headers attached by middleware (rate limit hints) onto the response."""
    headers = getattr(exc, "headers", None)
    if not headers:
        return
    for name, value in headers.items():
        response.headers[str(name)] = str(value)


def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    """Render an app-raised ``ApiError`` using the shared envelope."""
    status = getattr(exc, "status", 500)
    code = getattr(exc, "code", None) or "request_invalid"
    detail = getattr(exc, "detail", None) or str(exc)
    response = _safe_response(request, status, code, detail, str(exc))
    _apply_extra_headers(response, exc)
    return response


def handle_request_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Convert a framework validation error into the project envelope."""
    errors = exc.errors()
    detail = str(errors[0].get("msg", "Invalid request.")) if errors else "Invalid request."
    return error_response(400, "request_invalid", detail, get_request_id(request))


def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Convert framework HTTP exceptions (404, 405, ...) into the envelope."""
    status = exc.status_code
    if status == 404:
        return error_response(404, "not_found", "No such route.", get_request_id(request))
    if isinstance(status, int) and status >= 500:
        return _safe_response(request, status, "internal_error", GENERIC_DETAIL, str(exc))
    detail = str(exc.detail) if exc.detail else "Invalid request."
    return error_response(status, "request_invalid", detail, get_request_id(request))


def handle_unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all handler: log the real message, expose only the generic one."""
    return _safe_response(request, 500, "internal_error", GENERIC_DETAIL, str(exc))


def register_error_handlers(app: FastAPI) -> None:
    """Register every exception handler on ``app``. W5 calls this in create_app()."""
    app.add_exception_handler(ApiError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_request_validation_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(Exception, handle_unhandled_error)
