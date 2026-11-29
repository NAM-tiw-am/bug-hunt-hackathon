"""Profile route (Option A: http/routes/profile.js)."""

from __future__ import annotations

from http.middleware.require_auth import require_auth
from http.middleware.validate import http_error
from typing import Any

from db.client import open_db
from fastapi import APIRouter, Depends
from services import notifications
from services import profile as profile_service

router = APIRouter(prefix="/api/profile")


@router.get("")
@router.get("/")
def get_profile(user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    db = open_db()
    profile = profile_service.build_profile(db, user["id"])
    if not profile:
        raise http_error(404, "not_found", "No account with that id.")
    digest = notifications.digest_for(db, user["id"])
    return {"profile": profile, "digest": [dict(row) for row in digest]}
