"""Deadline classification for the optional schedule audit route."""

from __future__ import annotations

from datetime import UTC, datetime

from db.seeds.audit import AUDIT_NOW, AUDIT_SCHEDULE_ROWS
from http.middleware.validate import http_error


def _parse(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def normalize_now(raw: object) -> str:
    if raw is None or raw == "":
        return AUDIT_NOW
    text = str(raw)
    try:
        _parse(text)
    except ValueError:
        raise http_error(400, "field_invalid", "now must be an ISO timestamp.") from None
    return text


def classify(now_raw: object) -> list[dict[str, object]]:
    now = _parse(normalize_now(now_raw))
    rows: list[dict[str, object]] = []
    for row in AUDIT_SCHEDULE_ROWS:
        due = _parse(f"{row['due_on']}T00:00:00.000Z")
        rows.append(
            {
                "id": row["id"],
                "title": row["title"],
                "due_on": row["due_on"],
                "status": "on_time" if now <= due else "overdue",
                "fragment": row["fragment"],
            }
        )
    return rows
