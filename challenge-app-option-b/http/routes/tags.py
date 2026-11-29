"""Tag routes (Option A: http/routes/tags.js)."""

from __future__ import annotations

from http.middleware.query import query_value
from http.middleware.require_auth import require_auth
from http.middleware.validate import http_error, require_int, require_string
from http.serializers import serialize_note_summary
from typing import Any

from config import env
from db.client import open_db
from db.queries import notes as notes_queries
from db.queries import tags as tags_queries
from domain.pagination import clamp_limit
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse, Response

router = APIRouter(prefix="/api/tags")


@router.get("")
@router.get("/")
def list_tags() -> dict[str, Any]:
    db = open_db()
    return {"tags": [dict(row) for row in tags_queries.list_tags(db)]}


@router.post("", status_code=201)
@router.post("/", status_code=201)
def create_tag(
    user: dict[str, Any] = Depends(require_auth),
    body: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    db = open_db()
    name = require_string(body.get("name"), "tag name", min=2, max=40).lower()
    if tags_queries.find_tag_by_name(db, name):
        raise http_error(409, "tag_taken", "That tag already exists.")
    return {"tag": dict(tags_queries.create_tag(db, name))}


@router.post("/{tagId}/notes")
@router.post("/{tagId}/notes/")
def attach_tag(
    tagId: str,
    user: dict[str, Any] = Depends(require_auth),
    body: dict[str, Any] = Body(default_factory=dict),
) -> Response:
    db = open_db()
    tag_id = require_int(tagId, "tag id")
    note_id = require_int(body.get("note_id"), "note id")
    tag = tags_queries.get_tag(db, tag_id)
    if not tag:
        raise http_error(404, "tag_not_found", "No tag with that id.")
    if not notes_queries.get_note(db, note_id):
        raise http_error(404, "note_not_found", "That note does not exist.")
    attached = tags_queries.attach_tag(db, note_id, tag_id)
    response = JSONResponse(
        status_code=201 if attached else 200,
        content={"tag": dict(tag), "note_id": note_id, "attached": attached},
    )
    return response


@router.get("/{tagId}/notes")
@router.get("/{tagId}/notes/")
def list_notes_by_tag(tagId: str, request: Request) -> dict[str, Any]:
    db = open_db()
    tag_id = require_int(tagId, "tag id")
    tag = tags_queries.get_tag(db, tag_id)
    if not tag:
        raise http_error(404, "tag_not_found", "No tag with that id.")
    limit = clamp_limit(query_value(request, "limit"), env.page_limit)
    rows = tags_queries.list_notes_by_tag(db, tag["id"], limit)
    return {"tag": dict(tag), "notes": [serialize_note_summary(row) for row in rows]}
