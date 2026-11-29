"""Note routes (Option A: http/routes/notes.js)."""

from __future__ import annotations

from http.middleware.query import query_value
from http.middleware.require_auth import require_auth
from http.middleware.validate import require_int
from http.serializers import serialize_note, serialize_note_summary
from typing import Any

from config import env
from db.client import open_db
from domain.pagination import clamp_limit, clamp_offset
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import Response
from services import notes as notes_service

router = APIRouter(prefix="/api/notes")


@router.get("")
@router.get("/")
def list_notes(request: Request) -> dict[str, Any]:
    db = open_db()
    limit = clamp_limit(query_value(request, "limit"), env.page_limit)
    offset = clamp_offset(query_value(request, "page"), limit)
    rows = notes_service.list_notes(
        db,
        {
            "subject": query_value(request, "subject"),
            "sort": query_value(request, "sort"),
            "order": query_value(request, "order"),
            "limit": limit,
            "offset": offset,
        },
    )
    return {"notes": [serialize_note_summary(row) for row in rows], "page": {"limit": limit, "offset": offset}}


@router.get("/mine")
@router.get("/mine/")
def list_mine(request: Request, user: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    db = open_db()
    limit = clamp_limit(query_value(request, "limit"), env.page_limit)
    rows = notes_service.list_mine(db, {"author_id": user["id"], "limit": limit})
    return {"notes": [serialize_note_summary(row) for row in rows], "page": {"limit": limit}}


@router.get("/{id}")
@router.get("/{id}/")
def get_note(id: str) -> dict[str, Any]:
    db = open_db()
    note_id = require_int(id, "note id")
    result = notes_service.note_with_tags(db, note_id)
    tags = [{"id": tag["id"], "name": tag["name"]} for tag in result["tags"]]
    return {"note": serialize_note(result["note"], tags)}


@router.post("", status_code=201)
@router.post("/", status_code=201)
def create_note(
    user: dict[str, Any] = Depends(require_auth),
    body: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    db = open_db()
    note = notes_service.create_note(db, body, user["id"])
    return {"note": serialize_note(note)}


@router.put("/{id}")
@router.put("/{id}/")
def update_note(
    id: str,
    user: dict[str, Any] = Depends(require_auth),
    body: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    db = open_db()
    note_id = require_int(id, "note id")
    note = notes_service.update_note(db, note_id, body, user["id"])
    return {"note": serialize_note(note)}


@router.delete("/{id}")
@router.delete("/{id}/")
def delete_note(id: str, user: dict[str, Any] = Depends(require_auth)) -> Response:
    db = open_db()
    note_id = require_int(id, "note id")
    notes_service.delete_note(db, note_id, user["id"])
    return Response(status_code=204)
