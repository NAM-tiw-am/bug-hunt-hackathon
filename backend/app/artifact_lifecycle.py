"""Artifact quota and staged-artifact lifecycle (REM-045).

Three server-owned pieces:

* ``team_used_bytes`` - the per-team quota input, summed from the artifact
  metadata rows (never from client input);
* ``cleanup_stale_artifacts`` - mark ``staged`` rows abandoned once their
  level window (ends_at + grace) has closed and remove the stored object;
* the ``cleanup_stale_artifacts`` job + ``scan_and_cleanup`` leader scan, so
  the worker reaps abandoned uploads on its normal cycle.

The score ledger is untouched: artifacts are metadata plus opaque bytes, and
the cleanup only ever changes ``submission_artifacts`` rows in the ``staged``
state.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import storage
from .db import app_session, db_now
from .errors import ApiError
from .jobs import enqueue, handler

CLEANUP_JOB_KIND = "cleanup_stale_artifacts"


def team_used_bytes(session: Session, event_id: str, team_id: str) -> int:
    """Bytes already used by a team's non-abandoned artifacts in one event."""
    value = session.execute(
        text(
            "SELECT COALESCE(sum(a.size_bytes), 0) "
            "FROM app.submission_artifacts a "
            "JOIN app.team_members tm ON tm.user_id = a.owner_id "
            "WHERE a.event_id = CAST(:e AS uuid) AND a.status <> 'abandoned' "
            "AND tm.team_id = CAST(:t AS uuid)"
        ),
        {"e": event_id, "t": team_id},
    ).scalar_one()
    return int(value or 0)


def _stale_rows(session: Session, now) -> list:
    """Staged artifacts whose level window (ends_at + grace) has closed."""
    return (
        session.execute(
            text(
                "SELECT a.id, a.storage_key "
                "FROM app.submission_artifacts a "
                "JOIN app.stages st "
                "  ON st.event_id = a.event_id AND st.kind = 'level' AND st.ordinal = a.level_no "
                "WHERE a.status = 'staged' AND st.ends_at IS NOT NULL "
                "AND :now > st.ends_at + make_interval(secs => st.grace_seconds)"
            ),
            {"now": now},
        )
        .mappings()
        .all()
    )


def cleanup_stale_artifacts(session: Session, now=None) -> dict:
    """Mark stale staged artifacts abandoned and delete their stored objects.

    Idempotent: the UPDATE is guarded on ``status='staged'`` and a missing
    object is not an error, so at-least-once delivery is safe.
    """
    now = now or db_now(session)
    marked = 0
    deleted = 0
    for row in _stale_rows(session, now):
        result = session.execute(
            text(
                "UPDATE app.submission_artifacts SET status = 'abandoned' "
                "WHERE id = CAST(:i AS uuid) AND status = 'staged'"
            ),
            {"i": str(row["id"])},
        )
        if not result.rowcount:
            continue
        marked += 1
        try:
            if storage.delete(row["storage_key"]):
                deleted += 1
        except ApiError:
            # The row is already abandoned; a later run retries the object.
            pass
    return {"marked": marked, "deleted": deleted}


@handler(CLEANUP_JOB_KIND)
def cleanup_stale_artifacts_job(payload: dict) -> None:
    with app_session() as session:
        cleanup_stale_artifacts(session)


def scan_and_cleanup() -> bool:
    """Leader scan: enqueue one cleanup job unless one is already active."""
    with app_session() as session:
        active = session.execute(
            text("SELECT 1 FROM app.jobs WHERE kind = :k AND status IN ('queued', 'running') LIMIT 1"),
            {"k": CLEANUP_JOB_KIND},
        ).first()
        if active is not None:
            return False
        enqueue(session, CLEANUP_JOB_KIND, {})
    return True
