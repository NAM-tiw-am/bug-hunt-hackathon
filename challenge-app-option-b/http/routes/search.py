"""Keyword search route (Option A: http/routes/search.js)."""

from __future__ import annotations

from http.middleware.query import query_value
from http.serializers import serialize_note_summary
from typing import Any

from config import env
from db.client import open_db
from db.queries import search as search_queries
from domain import notes as notes_domain
from domain import search as search_domain
from domain.pagination import clamp_limit
from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/search")


@router.get("")
@router.get("/")
def search(request: Request) -> dict[str, Any]:
    db = open_db()
    term = search_domain.require_search_term(query_value(request, "q"))
    raw_subject = query_value(request, "subject")
    subject = notes_domain.normalize_subject(raw_subject) if raw_subject else None
    pattern = search_domain.build_like_pattern(term)
    limit = clamp_limit(query_value(request, "limit"), env.page_limit)
    rows = search_queries.search_notes(
        db,
        pattern,
        subject,
        query_value(request, "sort"),
        query_value(request, "order"),
        limit,
    )
    return {"q": term, "results": [serialize_note_summary(row) for row in rows]}
