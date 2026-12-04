"""Canonical published-leaderboard snapshot refresh (AUD-021).

One home for the post-publication snapshot refresh used by every
post-publication ledger correction: dispute resolution and manual
adjustments (``routers/admin.py``) and malpractice penalties
(``routers/admin_malpractice.py``). The helper keeps its published-only
guard (never mutates snapshots for unpublished stages) and deduplicates
against an already queued or running public refresh, so duplicate
correction delivery stays idempotent.

Import direction: routers import from this domain module; it depends only
on the queue and the DB, never on app.routers.
"""

from __future__ import annotations

from sqlalchemy import text

from .jobs import enqueue


def refresh_public_snapshot_if_published(s, stage_id: str) -> bool:
    """Queue a public leaderboard refresh after a post-publication ledger change.

    Dispute adjustments and manual corrections legitimately append ledger rows
    after the publication marker; without a fresh public snapshot the closing
    standings would silently diverge from the corrected ledger. Deduplicated
    against an already queued or running public refresh.
    """
    published = s.execute(
        # FOR SHARE (PDF-MIN-8): serializes against the publisher's stage-row
        # FOR UPDATE in the same transaction the caller already opened, so a
        # publication committing mid-correction cannot slip past this read.
        text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid) FOR SHARE"),
        {"s": stage_id},
    ).first()
    if published is None or published[0] is None:
        return False
    pending = s.execute(
        text(
            "SELECT 1 FROM app.jobs WHERE kind = 'refresh_leaderboard' "
            "AND payload ->> 'stage_id' = :s AND payload ->> 'visibility' = 'public' "
            "AND status IN ('queued', 'running') LIMIT 1"
        ),
        {"s": stage_id},
    ).first()
    if pending is not None:
        return False
    enqueue(s, "refresh_leaderboard", {"stage_id": stage_id, "visibility": "public"})
    return True
