"""Bookmark routes (Option A: http/routes/bookmarks.js)."""

from __future__ import annotations

from http.middleware.require_auth import require_auth
from http.middleware.validate import require_int
from typing import Any

from db.client import open_db
from fastapi import APIRouter, Body, Depends
from services import bookmarks as bookmarks_service

router = APIRouter(prefix="/api/bookmarks")


@router.get("")
@router.get("/")
def list_bookmarks(user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    db = open_db()
    return {"bookmarks": [dict(row) for row in bookmarks_service.list_bookmarks(db, user["id"])]}


@router.post("")
@router.post("/")
def set_bookmark(
    user: dict[str, Any] = Depends(require_auth),
    body: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    db = open_db()
    note_id = require_int(body.get("note_id"), "note id")
    action = "remove" if body.get("action") == "remove" else "add"
    result = bookmarks_service.set_bookmark(
        db,
        {"user_id": user["id"], "note_id": note_id, "action": action},
    )
    return {
        "bookmarked": result["bookmarked"],
        "note_title": result["note_title"],
        "bookmark_count": bookmarks_service.count_bookmarks(db, user["id"]),
    }
