"""Liveness route (Option A: http/routes/health.js)."""

from __future__ import annotations

import time
from typing import Any

from db.client import open_db
from fastapi import APIRouter

# The version mirrors main.VERSION, which also drives the asset cache token.
VERSION = "2.0.0"
START_TIME = time.monotonic()

router = APIRouter(prefix="/api/health")


@router.get("")
@router.get("/")
def health() -> dict[str, Any]:
    db = open_db()
    db.execute("SELECT 1 AS ok").fetchone()
    return {
        "ok": True,
        "uptime_s": int(time.monotonic() - START_TIME),
        "version": VERSION,
        "db": "ok",
    }
