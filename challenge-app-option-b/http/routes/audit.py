"""Optional side-quest audit routes (Option A: http/routes/audit.js)."""

from __future__ import annotations

from http.middleware.query import query_value
from http.middleware.validate import http_error, require_int, require_string
from typing import Any

from domain.audit import digest as digest_domain
from domain.audit import pages as pages_domain
from domain.audit import schedule as schedule_domain
from fastapi import APIRouter, Body, Request

router = APIRouter(prefix="/api/audit")


@router.get("/pages")
@router.get("/pages/")
def audit_pages(request: Request) -> dict[str, Any]:
    first_raw = query_value(request, "first")
    last_raw = query_value(request, "last")
    first = 1 if first_raw is None else require_int(first_raw, "first")
    last = 3 if last_raw is None else require_int(last_raw, "last")
    if first > last:
        raise http_error(400, "field_invalid", "first must not exceed last.")
    return {
        "first": first,
        "last": last,
        "total": pages_domain.total(),
        "promise": "The upper bound is inclusive.",
        "rows": pages_domain.select_page(first, last),
    }


@router.get("/schedule")
@router.get("/schedule/")
def audit_schedule(request: Request) -> dict[str, Any]:
    now = schedule_domain.normalize_now(query_value(request, "now"))
    return {
        "now": now,
        "promise": "Campus deadlines are 23:59 IST.",
        "rows": schedule_domain.classify(now),
    }


@router.post("/digest/reset")
@router.post("/digest/reset/")
def audit_digest_reset() -> dict[str, Any]:
    digest_domain.reset()
    return {"reset": True, **digest_domain.snapshot()}


@router.post("/digest/run")
@router.post("/digest/run/")
def audit_digest_run(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    event_id = require_string(body.get("event_id"), "event_id", 2, 40)
    title = require_string(body.get("title"), "title", 2, 80)
    return digest_domain.run(event_id, title)
