"""Stateful retry handling for the optional digest audit route."""

from __future__ import annotations

from typing import Any

from db.seeds.audit import AUDIT_DIGEST_EVENTS


def fresh_state() -> dict[str, Any]:
    return {"cursor": 0, "seen": set(), "last_event": None, "outbox": []}


state = fresh_state()


def reset() -> None:
    global state
    state = fresh_state()


def snapshot() -> dict[str, Any]:
    return {
        "cursor": state["cursor"],
        "outbox_count": len(state["outbox"]),
        "entries": [
            {"event_id": entry["event_id"], "fragment": entry["fragment"]} for entry in state["outbox"]
        ],
    }


def result(event_id: str, emitted: bool, reason: str) -> dict[str, Any]:
    return {"event_id": event_id, "emitted": emitted, "reason": reason, **snapshot()}


def run(event_id: str, title: str) -> dict[str, Any]:
    event = next((item for item in AUDIT_DIGEST_EVENTS if item["event_id"] == event_id), None)
    if event is None:
        return result(event_id, False, "unknown_event")

    # Observations are remembered by their display title.
    dedupe_key = f"{event_id}:{title}"
    if dedupe_key in state["seen"]:
        return result(event_id, False, "duplicate")
    if event["ordinal"] < state["cursor"] and event is not state["last_event"]:
        return result(event_id, False, "behind_cursor")

    state["seen"].add(dedupe_key)
    state["outbox"].append({"event_id": event["event_id"], "fragment": event["fragment"]})
    state["cursor"] += 1
    state["last_event"] = event
    return result(event_id, True, "emitted")
