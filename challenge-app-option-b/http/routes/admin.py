"""Admin routes (Option A: http/routes/admin.js)."""

from __future__ import annotations

from http.middleware.require_auth import require_admin
from typing import Any

from db.client import open_db
from db.queries import admin as admin_queries
from db.queries import comments as comments_queries
from db.queries import notes as notes_queries
from db.queries import users as users_queries
from fastapi import APIRouter, Depends

router = APIRouter(prefix="/api/admin")


@router.get("/overview")
@router.get("/overview/")
def overview(user: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    db = open_db()
    counts = {
        "users": users_queries.count_users(db),
        "notes": notes_queries.count_notes(db),
        "comments": comments_queries.count_comments(db),
        "pending_outbox": admin_queries.count_pending_outbox(db),
    }
    return {
        "overview": {
            "counts": counts,
            "notices": [dict(row) for row in admin_queries.list_notices(db)],
            "digest": [dict(row) for row in admin_queries.list_digest(db)],
            "generated_by": "marina-admin/2.0",
        }
    }


@router.get("/queue")
@router.get("/queue/")
def queue(user: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    db = open_db()
    return {"queue": [dict(row) for row in admin_queries.list_open_moderation(db)]}
