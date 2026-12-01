"""Organizer health/observability for the execution plane (v3.6 spec §15.5).

The dashboard exposes: execution capacity state (global + per toolchain key),
per-key official reserve, oldest queued job age, estimated drain time
(§13.3 arithmetic), fallback slot status, and advisory queue health. Structured
and job-scoped only  -  no tokens, answer keys, student code, or raw payloads.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import settings
from ..db import db_now
from . import advisory
from .control import current_capacity_state
from .judging import drain_estimate

# §12.4 per-key official reserve: R_key = min(C_key, max(1, ceil(0.8 * C_key))).


def official_reserve(measured_slots: int) -> int:
    if measured_slots <= 0:
        return 0
    import math

    return min(measured_slots, max(1, math.ceil(0.8 * measured_slots)))


def execution_health(session: Session) -> dict:
    now = db_now(session)
    capacity = current_capacity_state(session, now=now)
    rows = (
        session.execute(
            text(
                "SELECT scope, scope_key, state, reason, laptop_capacity_slots, fallback_healthy, last_transition_at FROM app.execution_capacity_state"
            )
        )
        .mappings()
        .all()
    )
    states = [
        {
            "scope": r["scope"],
            "key": r["scope_key"],
            "state": r["state"],
            "reason": r["reason"],
            "laptop_capacity_slots": int(r["laptop_capacity_slots"]),
            "fallback_healthy": bool(r["fallback_healthy"]),
            "official_reserve": official_reserve(int(r["laptop_capacity_slots"])),
            "last_transition_at": r["last_transition_at"].isoformat() if r["last_transition_at"] else None,
        }
        for r in rows
    ]
    queue = session.execute(
        text(
            "SELECT priority_class, count(*), min(created_at) FROM app.execution_jobs "
            "WHERE status = 'queued' GROUP BY priority_class"
        )
    ).all()
    by_class = {str(r[0]): {"count": int(r[1]), "oldest_created_at": r[2].isoformat() if r[2] else None} for r in queue}
    oldest_row = session.execute(
        text("SELECT min(created_at) FROM app.execution_jobs WHERE status = 'queued' AND priority_class <> 'P0_CORE'")
    ).scalar_one()
    oldest_age_s = int((now - oldest_row).total_seconds()) if oldest_row else None
    slot = (
        session.execute(
            text(
                "SELECT j.job_id, j.task_type, j.priority_class, l.lease_id, l.lease_expires_at, l.attempt_number "
                "FROM app.execution_leases l JOIN app.execution_jobs j ON j.job_id = l.job_id "
                "WHERE l.state = 'active' AND j.status IN ('dispatched','running') LIMIT 1"
            )
        )
        .mappings()
        .first()
    )
    fallback_slot = None
    if slot is not None:
        fallback_slot = {
            "job_id": str(slot["job_id"]),
            "task_type": str(slot["task_type"]),
            "priority_class": str(slot["priority_class"]),
            "attempt_number": int(slot["attempt_number"]),
            "lease_expires_at": slot["lease_expires_at"].isoformat() if slot["lease_expires_at"] else None,
            "state": "running",
        }
    official_submissions = int(
        session.execute(
            text(
                "SELECT count(*) FROM app.submissions WHERE materialization_state = 'frozen' AND workspace_id IS NOT NULL"
            )
        ).scalar_one()
    )
    workers = (
        session.execute(
            text(
                "SELECT worker_id, vm_role, compute_state, execution_slots, last_heartbeat_at FROM app.execution_workers "
                "ORDER BY worker_id"
            )
        )
        .mappings()
        .all()
    )
    return {
        "capacity": {
            "global": capacity["global"],
            "keys": capacity["keys"],
            "rows": states,
        },
        "queue": {
            "by_priority": by_class,
            "oldest_queued_age_s": oldest_age_s,
            "bounds": {
                "queued_practice_per_team": 1,
                "queue_bound_preset": settings.execution_queue_bound_preset,
                "queue_bound_cap": settings.execution_queue_bound_cap,
            },
        },
        "fallback_slot": fallback_slot,
        "official_drain_estimate": drain_estimate(official_submissions),
        "workers": [
            {
                "worker_id": w["worker_id"],
                "vm_role": w["vm_role"],
                "compute_state": w["compute_state"],
                "execution_slots": int(w["execution_slots"]),
                "last_heartbeat_at": w["last_heartbeat_at"].isoformat() if w["last_heartbeat_at"] else None,
            }
            for w in workers
        ],
        "advisory": advisory.advisory_health(session, now=now),
    }
