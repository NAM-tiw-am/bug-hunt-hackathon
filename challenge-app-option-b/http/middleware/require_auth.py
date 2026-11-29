"""Route guards for session and admin access.

The admin corner answers 403 (not 401) so anonymous probing is
indistinguishable from non-admin access. Identity always comes from request
state, never from a body field, query flag or cookie the client invents.
"""

from __future__ import annotations

from http.middleware.validate import http_error
from typing import Any

from fastapi import Request


def _is_admin(user: object) -> bool:
    if isinstance(user, dict):
        return bool(user.get("is_admin"))
    return bool(getattr(user, "is_admin", False))


def require_auth(request: Request) -> dict[str, Any]:
    """Return the signed-in user or raise 401 ``unauthorized``."""
    user = getattr(request.state, "user", None)
    if not user:
        raise http_error(401, "unauthorized", "Sign in first.")
    return user


def require_admin(request: Request) -> dict[str, Any]:
    """Return an admin user or raise 403 ``forbidden`` for everyone else."""
    user = getattr(request.state, "user", None)
    if not user or not _is_admin(user):
        raise http_error(403, "forbidden", "Admins only.")
    return user
