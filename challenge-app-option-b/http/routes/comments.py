"""Comment routes (Option A: http/routes/comments.js)."""

from __future__ import annotations

from http.middleware.require_auth import require_auth
from http.middleware.validate import require_int
from http.serializers import serialize_comment
from typing import Any

from db.client import open_db
from fastapi import APIRouter, Body, Depends
from fastapi.responses import Response
from services import comments as comments_service

router = APIRouter(prefix="/api/comments")


@router.get("/{noteId}")
@router.get("/{noteId}/")
def list_comments(noteId: str) -> dict[str, Any]:
    db = open_db()
    note_id = require_int(noteId, "note id")
    return {"comments": [serialize_comment(row) for row in comments_service.list_comments(db, note_id)]}


@router.post("", status_code=201)
@router.post("/", status_code=201)
def create_comment(
    user: dict[str, Any] = Depends(require_auth),
    body: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    db = open_db()
    note_id = require_int(body.get("note_id"), "note id", "note_id_invalid")
    comment = comments_service.create_comment(
        db,
        {"note_id": note_id, "author_id": user["id"], "body": body.get("body")},
    )
    return {"comment": serialize_comment(comment)}


@router.put("/{id}")
@router.put("/{id}/")
def edit_comment(
    id: str,
    user: dict[str, Any] = Depends(require_auth),
    body: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    db = open_db()
    comment_id = require_int(id, "comment id")
    comment = comments_service.edit_comment(
        db,
        {"comment_id": comment_id, "author_id": user["id"], "body": body.get("body")},
    )
    return {"comment": serialize_comment(comment)}


@router.delete("/{id}")
@router.delete("/{id}/")
def delete_comment(id: str, user: dict[str, Any] = Depends(require_auth)) -> Response:
    db = open_db()
    comment_id = require_int(id, "comment id")
    comments_service.remove_comment(db, {"comment_id": comment_id, "author_id": user["id"]})
    return Response(status_code=204)
