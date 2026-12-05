"""Durable PostgreSQL-backed job queue (architecture 8.2, ADR-003).

- Claiming uses SELECT ... FOR UPDATE SKIP LOCKED with a lease; the claim is
  committed before work starts; long work never holds a row lock.
- Delivery is at-least-once; every handler is idempotent (unique constraints
  and claim tables enforce exactly-once business outcomes).
- Bounded retries with backoff; after max attempts the job goes to dead state
  and is surfaced in the admin health view.
- Every queue time decision (claim due-check, lease expiry sweep, retry
  backoff, completion timestamp) reads the PostgreSQL clock via db_now()
  (clock_timestamp()), never the host clock, so host/database clock skew
  cannot corrupt lease or retry arithmetic (run_after defaults to the same
  database clock at enqueue time).
"""

from __future__ import annotations

import logging
import os
import platform
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from .db import app_session, db_now, uuid7

logger = logging.getLogger(__name__)

RETRY_BACKOFF_S = [10, 60, 300, 900]

# REM-021/070: stable worker identity for lease ownership (migration 0012).
# hostname:pid is unique per process on one host and readable in logs; jobs
# claimed by this process record it so graceful shutdown can requeue exactly
# this worker's still-running leases (db.requeue_owned_leases).
WORKER_ID = f"{platform.node()}:{os.getpid()}"

# Submission-scoped evaluation job kinds (their payload carries submission_id)
# that count as unfinished evaluation work. Shared verbatim with the
# participant score card's "evaluating" arm (routers/levels.py) so the two
# surfaces cannot drift apart: the card used to match ANY
# submission_id-bearing job kind while the barrier restricted to this list,
# an agreement that held only because every existing kind happened to be
# listed (PR #114 review F3a/F3c). A new evaluation job kind that carries a
# submission_id must be added here -- otherwise it will neither block release
# nor surface on the card, silently breaking that agreement.
SUBMISSION_JOB_KINDS = (
    "evaluate_submission",
    "evaluate_level_submission",
    "verify_flag",
    "apply_review_outcome",
    "apply_test_results",
    "apply_level_test_results",
)


def stage_release_blockers(session: Session, stage_id: str) -> dict[str, int]:
    """Return work that must finish before participant feedback can be published.

    Job rows stay active until their handler's database transaction has committed.
    Including queued, running, and dead jobs makes this a fail-closed barrier for
    at-least-once delivery: an expired or dead scoring task must be requeued
    through the step-up requeue endpoint before the event can publish a partial
    ledger.

    Level stages additionally count the participants the deadline scanner
    still owes a submission (``auto_submit``): publication must not drop the
    promised auto-submissions of in-flight participants. The count mirrors
    ``auto_submit._pending_participants`` and is deliberately time-unconditional
    so a release during the grace window also waits for the scanner.
    """
    pending_jobs = int(
        session.execute(
            text(
                "SELECT count(*) FROM app.jobs j "
                "WHERE j.status IN ('queued', 'running', 'dead') AND ("
                # SUBMISSION_JOB_KINDS is shared with the participant card's
                # "evaluating" arm (routers/levels.py) -- keep both arms
                # identical on kind coverage (review F3a/F3c).
                "  (j.kind = ANY(:submission_kinds) "
                "   AND EXISTS (SELECT 1 FROM app.submissions s "
                "               WHERE s.id::text = j.payload ->> 'submission_id' "
                "                 AND s.stage_id = CAST(:s AS uuid))) "
                "  OR (j.kind = 'create_review_item' "
                # A queued auto-accept confirmation is bookkeeping publish was
                # designed NOT to wait for (its review item is auto-decided in
                # the publication transaction); the card's job arm ignores it
                # for the same reason.
                "      AND COALESCE(j.payload ->> 'reason', '') <> 'auto_accept_confirm' "
                "      AND EXISTS (SELECT 1 FROM app.submissions s "
                "                  WHERE s.id::text = j.payload ->> 'submission_id' "
                "                    AND s.stage_id = CAST(:s AS uuid))) "
                "  OR (j.kind = 'release_feedback' "
                "      AND j.payload ->> 'stage_id' = :stage_id "
                "      AND COALESCE(j.payload ->> 'publish', 'false') <> 'true')"
                ")"
            ),
            {"s": stage_id, "stage_id": stage_id, "submission_kinds": list(SUBMISSION_JOB_KINDS)},
        ).scalar_one()
    )
    unresolved_submissions = int(
        session.execute(
            text(
                "SELECT count(*) FROM app.submissions "
                "WHERE stage_id = CAST(:s AS uuid) AND status IN ('needs_review', 'in_review')"
            ),
            {"s": stage_id},
        ).scalar_one()
    )
    open_review_items = int(
        session.execute(
            text(
                "SELECT count(*) FROM app.review_items ri "
                "JOIN app.submissions s ON s.id = ri.submission_id "
                "WHERE s.stage_id = CAST(:s AS uuid) AND ri.status <> 'decided' "
                "AND COALESCE(ri.reason, '') <> 'auto_accept_confirm'"
            ),
            {"s": stage_id},
        ).scalar_one()
    )
    # Keep in sync with auto_submit._pending_participants and _expired_levels:
    # a level stage with a deadline owes every still-inside participant an
    # auto-submission at its effective close, so those participants count as
    # unfinished publication work until the scanner drains them.
    pending_auto_submit = int(
        session.execute(
            text(
                "SELECT count(*) FROM app.participant_progress pp "
                "JOIN app.participant_pointers ptr ON ptr.user_id = pp.user_id "
                "AND ptr.event_id = (SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid)) "
                "WHERE EXISTS ("
                "  SELECT 1 FROM app.stages st "
                "  JOIN app.events e ON e.id = st.event_id "
                "  WHERE st.id = CAST(:s AS uuid) AND st.kind = 'level' "
                "    AND st.results_published_at IS NULL AND st.ends_at IS NOT NULL "
                "    AND e.status IN ('ready', 'live', 'closed')) "
                "AND pp.event_id = (SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid)) "
                "AND pp.level_no = (SELECT ordinal FROM app.stages WHERE id = CAST(:s AS uuid)) "
                "AND pp.status IN ('locked', 'available', 'in_progress') "
                "AND ptr.level_no = pp.level_no AND ptr.node IN ('explain', 'exec') "
                "AND EXISTS (SELECT 1 FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                "            WHERE tm.user_id = pp.user_id AND t.event_id = pp.event_id)"
            ),
            {"s": stage_id},
        ).scalar_one()
    )
    return {
        "pending_scoring_jobs": pending_jobs,
        "unresolved_submissions": unresolved_submissions,
        "open_review_items": open_review_items,
        "pending_auto_submit_participants": pending_auto_submit,
    }


def enqueue(session: Session, kind: str, payload: dict, *, max_attempts: int = 5) -> str:
    job_id = str(uuid7())
    session.execute(
        text(
            "INSERT INTO app.jobs (id, kind, payload, status, max_attempts) "
            "VALUES (:id, :kind, CAST(:payload AS jsonb), 'queued', :max_attempts)"
        ),
        {
            "id": job_id,
            "kind": kind,
            "payload": __import__("json").dumps(payload, default=str),
            "max_attempts": max_attempts,
        },
    )
    return job_id


def claim_next(
    session: Session,
    *,
    lease_s: int = 120,
    kinds: list[str] | None = None,
    now: datetime | None = None,
) -> dict | None:
    # run_after and lease_until live on the database clock (db_now); compare
    # against that same clock so host/DB skew cannot leave a due job
    # unclaimable or a live lease re-claimed early.
    now = now or db_now(session)
    kind_filter = "AND kind = ANY(:kinds)" if kinds else ""
    params: dict = {"now": now, "lease": lease_s, "worker": WORKER_ID}
    if kinds:
        params["kinds"] = kinds
    row = (
        session.execute(
            text(
                # The only dynamic SQL fragment is one of two fixed literals
                # ("AND kind = ANY(:kinds)" or ""); every value crosses only as a bind parameter.
                # lease_owner (REM-021/070, migration 0012) records this worker as the
                # lease holder so shutdown can requeue exactly its own running jobs.
                "UPDATE app.jobs SET status='running', lease_until = :lease, lease_owner = :worker, "
                "attempts = attempts + 1, updated_at = :now "  # nosec B608
                "WHERE id = (SELECT id FROM app.jobs WHERE status='queued' AND run_after <= :now "
                "AND (lease_until IS NULL OR lease_until < :now) "
                + kind_filter
                + " ORDER BY run_after, created_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
                "RETURNING id, kind, payload, attempts, max_attempts"
            ),
            {**params, "lease": now + timedelta(seconds=lease_s)},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def claim_next_for_kind(session: Session, kind: str, *, lease_s: int = 120) -> dict | None:
    """Claim the next queued job of exactly one kind (REM-021).

    Thin wrapper over claim_next(kinds=[kind]) for call sites that drive a
    single kind of work (e.g. the scheduler's auto-submit scan) without
    competing with other kinds. Per-kind lease/backoff controls (attempts,
    backoff, jitter, timeout, retryable error classes, dead-letter handling)
    are still the shared RETRY_BACKOFF_S policy in fail(); introducing real
    per-kind policy tables remains follow-up work tracked by REM-021.
    """
    return claim_next(session, lease_s=lease_s, kinds=[kind])


def complete(session: Session, job_id: str, *, now: datetime | None = None) -> None:
    # REM-070: status flip to 'done' clears lease_until, releasing the lease so
    # requeue_expired_leases cannot reclaim a finished job; lease_owner is
    # cleared too (NULL when pending/done, per migration 0012). The timestamp
    # reads the database clock to stay comparable with lease_until.
    # BUG-026 / audit F-008: the flip now carries an ownership guard one
    # step stricter than fail()'s row-lock serialization (fail() takes the
    # job row FOR UPDATE before deciding; it has no lease_owner predicate):
    # only the worker that holds the lease (status='running' AND
    # lease_owner=this worker) may mark the job done. A
    # stale lease-holder whose job was requeued and re-claimed by another
    # worker must not mark the re-claimed (re-running or re-queued) job done
    # while that worker executes it; a rowcount of 0 is a lost lease,
    # logged and skipped, not an error.
    now = now or db_now(session)
    res = session.execute(
        text(
            "UPDATE app.jobs SET status='done', lease_until=NULL, lease_owner=NULL, updated_at=:now "
            "WHERE id=:id AND status='running' AND lease_owner=:worker"
        ),
        {"now": now, "id": job_id, "worker": WORKER_ID},
    )
    if not (res.rowcount or 0):
        logger.warning("jobs.complete: lease lost or already turned over for job %s; not marking done", job_id)


def fail(session: Session, job_id: str, error: str, *, now: datetime | None = None) -> None:
    # REM-070: both branches clear lease_until (status 'dead' or re-queued with a
    # backoff run_after), releasing the lease for the next attempt/worker.
    # Backoff run_after is computed from the database clock so a re-queued job
    # stays comparable with the claim path's db_now-based due-check.
    # PR #72 fix (R5-5, sibling of the BUG-026/F-008 guard in complete()):
    # both UPDATE branches now carry the lease-ownership predicate
    # (status='running' AND lease_owner=this worker). A worker whose handler
    # outlived the lease — the job was re-claimed by worker B while this
    # worker was still executing — must not flip B's live lease to
    # 'queued'/'dead' and schedule a re-delivery under B's feet; a rowcount
    # of 0 is a lost lease, logged and skipped, not an error.
    # R8-5: the predicate also heals the DB-anomaly shape (status='running'
    # with a NULL lease_owner — no legitimate path produces it; claim_next
    # always sets the owner). A running row with no owner is nobody's live
    # lease, so failing it back to 'queued' stays safe and the anomaly does
    # not become permanently stuck (requeue_expired_leases only matches a
    # non-NULL lease_until).
    now = now or db_now(session)
    row = session.execute(
        text("SELECT attempts, max_attempts, payload, kind FROM app.jobs WHERE id=:id FOR UPDATE"),
        {"id": job_id},
    ).first()
    if not row:
        return
    attempts, max_attempts = int(row.attempts), int(row.max_attempts)
    if attempts >= max_attempts:
        res = session.execute(
            text(
                "UPDATE app.jobs SET status='dead', last_error=:e, lease_until=NULL, lease_owner=NULL, updated_at=:now "
                "WHERE id=:id AND status='running' AND (lease_owner=:worker OR lease_owner IS NULL)"
            ),
            {"e": error[:2000], "now": now, "id": job_id, "worker": WORKER_ID},
        )
        if not (res.rowcount or 0):
            logger.warning("jobs.fail: lease lost or already turned over for job %s; not marking dead", job_id)
    else:
        backoff = RETRY_BACKOFF_S[min(attempts - 1, len(RETRY_BACKOFF_S) - 1)]
        res = session.execute(
            text(
                "UPDATE app.jobs SET status='queued', last_error=:e, run_after=:ra, lease_until=NULL, lease_owner=NULL, updated_at=:now "
                "WHERE id=:id AND status='running' AND (lease_owner=:worker OR lease_owner IS NULL)"
            ),
            {
                "e": error[:2000],
                "ra": now + timedelta(seconds=backoff),
                "now": now,
                "id": job_id,
                "worker": WORKER_ID,
            },
        )
        if not (res.rowcount or 0):
            logger.warning("jobs.fail: lease lost or already turned over for job %s; not requeueing", job_id)


def requeue_expired_leases(session: Session, *, now: datetime | None = None) -> int:
    """Worker crash recovery: jobs whose lease expired go back to queued.

    The lease_until column is written on the database clock (db_now at claim
    time), so the expiry comparison must read that same clock too: comparing
    against the host clock could requeue a live lease early (double execution
    of an at-least-once job) or linger expired leases when the host clock
    drifts the other way.
    """
    now = now or db_now(session)
    # F-A/lease-requeue: a job that outlives its lease is re-claimed forever
    # unless attempts are counted. Increment attempts and route to 'dead' once
    # max_attempts is reached, mirroring fail()'s post-claim threshold.
    # Budget asymmetry (deliberate, fail-closed): one lease-expiry cycle costs
    # TWO attempts for one execution -- claim_next increments at claim, this
    # sweep increments again on expiry -- so a pure lease-expiry loop
    # dead-letters after fewer executions than the fail() path (e.g. at the
    # 3rd execution for max_attempts=5). A job that keeps losing its lease is
    # wedged, not progressing; spending the budget faster is the safe
    # direction (review F7).
    res = session.execute(
        text(
            "UPDATE app.jobs SET "
            "status = CASE WHEN attempts + 1 >= max_attempts THEN 'dead' ELSE 'queued' END, "
            "attempts = attempts + 1, lease_until = NULL, lease_owner = NULL, "
            "last_error = CASE WHEN attempts + 1 >= max_attempts THEN 'lease expired' ELSE last_error END, "
            "updated_at = :now "
            "WHERE status='running' AND lease_until < :now"
        ),
        {"now": now},
    )
    return res.rowcount or 0


# --- handler registry ---------------------------------------------------------


HANDLERS: dict[str, callable] = {}


def handler(kind: str):
    def deco(fn):
        HANDLERS[kind] = fn
        return fn

    return deco


def run_one_job() -> bool:
    """Claim and run exactly one job. Returns True when a job was processed."""
    with app_session() as session:
        # Job rows default run_after using PostgreSQL's clock. Compare against
        # that same clock so small host/database clock skew cannot leave a new
        # queued job temporarily unclaimable.
        now = db_now(session)
        job = claim_next(session, now=now)
        if not job:
            return False
        job_id = str(job["id"])
        kind = job["kind"]
        fn = HANDLERS.get(kind)
        if fn is None:
            fail(session, job_id, f"no handler for kind {kind}")
            return True
    # work happens OUTSIDE the claim transaction (architecture 8.2)
    try:
        fn(job["payload"])
        with app_session() as session:
            complete(session, job_id)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        with app_session() as session:
            fail(session, job_id, f"{e.__class__.__name__}: {e}")
    return True


def drain(max_jobs: int = 1000, stop_when: Callable[[], bool] | None = None) -> int:
    """Claim and run up to ``max_jobs`` jobs.

    ``stop_when`` (REM-070) is checked before each claim so a draining worker
    stops claiming new work once shutdown begins; a job already running when
    the signal arrived still finishes.
    """
    n = 0
    for _ in range(max_jobs):
        if stop_when is not None and stop_when():
            break
        if not run_one_job():
            break
        n += 1
    return n
