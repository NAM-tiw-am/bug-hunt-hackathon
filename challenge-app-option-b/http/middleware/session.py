"""Cookie sessions for the Marina app.

The session id is an opaque random token stored in the sessions table; the
cookie is HttpOnly so client scripts cannot read it. The cookie string is
written directly to preserve Option A's exact attribute spelling and order.
"""

from __future__ import annotations

import re
import sqlite3
from http.middleware.validate import _js_trim
from typing import Any
from urllib.parse import unquote

from config import default as config
from db.client import open_db
from db.queries import users as user_queries
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

COOKIE_NAME = "marina_sid"
TTL_SECONDS = config.session_ttl_seconds
_INVALID_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def parse_cookies(header: str | None) -> dict[str, str]:
    """Parse a Cookie header, tolerating one malformed percent escape."""
    jar: dict[str, str] = {}
    for part in str(header or "").split(";"):
        idx = part.find("=")
        if idx == -1:
            continue
        key = _js_trim(part[:idx])
        value = _js_trim(part[idx + 1 :])
        if not key:
            continue
        try:
            # decodeURIComponent rejects a stray percent sign; match that by
            # dropping only this cookie, never the whole request.
            if _INVALID_ESCAPE.search(value):
                continue
            jar[key] = unquote(value, encoding="utf-8", errors="strict")
        except (UnicodeDecodeError, ValueError):
            # One bad escape must not take down the whole request.
            continue
    return jar


def build_session_cookie(sid: str) -> str:
    """Return the exact Set-Cookie value issued on register and login."""
    return f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TTL_SECONDS}"


def build_clear_cookie() -> str:
    """Return the exact Set-Cookie value used on logout."""
    return f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"


def load_session(request: Request, db: sqlite3.Connection | None = None) -> None:
    """Attach ``session_id`` and ``user`` to request state for every request."""
    request.state.session_id = None
    request.state.user = None
    sid = parse_cookies(request.headers.get("cookie")).get(COOKIE_NAME)
    if not sid:
        return
    connection = db if db is not None else open_db()
    row = user_queries.find_session(connection, sid)
    if row is not None:
        request.state.session_id = sid
        request.state.user = {
            "id": row["user_id"],
            "email": row["email"],
            "name": row["name"],
            "is_admin": row["is_admin"] == 1,
        }


async def session_middleware(request: Request, call_next) -> Response:
    """``@app.middleware("http")`` form of the session loader."""
    load_session(request)
    return await call_next(request)


class SessionMiddleware(BaseHTTPMiddleware):
    """ASGI form of the session loader, added with ``app.add_middleware``."""

    async def dispatch(self, request: Request, call_next) -> Response:
        load_session(request)
        return await call_next(request)


def issue_session(response: Response, user_id: int, db: sqlite3.Connection | None = None) -> str:
    """Create a session row, set the cookie on ``response`` and return the id."""
    connection = db if db is not None else open_db()
    sid = user_queries.create_session(connection, user_id, TTL_SECONDS)
    response.headers["set-cookie"] = build_session_cookie(sid)
    return sid


def clear_session(request: Request, response: Response, db: sqlite3.Connection | None = None) -> None:
    """Delete the current session row if any, then clear the cookie."""
    sid = getattr(request.state, "session_id", None)
    if sid:
        connection = db if db is not None else open_db()
        user_queries.delete_session(connection, sid)
    response.headers["set-cookie"] = build_clear_cookie()


def session_user(request: Request) -> dict[str, Any] | None:
    """Convenience accessor for routes that need the current user."""
    return getattr(request.state, "user", None)
