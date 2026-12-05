"""Durable job worker (D1: one trusted worker process).

Claims jobs with FOR UPDATE SKIP LOCKED + leases, runs handlers outside the
claim transaction, retries with backoff, dead-letters after max attempts.

REM-002 Wave 3: the LOOP lives in :func:`run_loop` so the real evaluator
entrypoint (``backend/evaluator_worker.py``: evaluator_app + gt_reader
identities — what compose/systemd/run_dev.sh all run) executes the exact
same semantics as this legacy combined entrypoint. REM-002 review M-6 /
D-004: ``main()`` here is a legacy rollback entrypoint, identity-pinned to
the SAME pair (evaluator_app + gt_reader — it refuses anything else at
boot), wired into NO deployment manifest; it is kept only until the
legacy-role revocation sign-off, then deleted.

REM-021: the singleton auto-submit deadline scan is guarded by a PostgreSQL
session advisory lock, so with N workers running only the elected leader runs
the scan each cycle; job claiming itself stays parallel.
REM-070: SIGTERM/SIGINT start a drain - no new claims, in-flight work finishes
or is reported, one lease requeue pass, then a clean exit.
"""

from __future__ import annotations

import contextlib
import logging
import signal
import threading
import time
from types import FrameType

from app import (
    artifact_lifecycle,
    artifacts,
    auto_submit,
    # REM-002 Wave 3: module import — the engine is read at CALL time (the
    # evaluator entrypoint rebinds it via db.init_app_engine).
    db,
    # DEC-6 (PR #67): validates role_matrix.json at worker boot too; no
    # role-gated routes run here.
    deps,  # noqa: F401
    evaluator,  # noqa: F401  (registers all handlers)
    evaluator_level,  # noqa: F401  (registers the level evaluation handler)
    jobs,
    workspace_submissions,
)
from app.auto_submit import AUTO_SUBMIT_LEADER_LOCK_KEY
from app.config import settings, validate_app_dsn_for_production, validate_gt_dsn_for_production
from app.config_evaluator import get_evaluator_settings
from app.db import app_session, requeue_owned_leases
from app.db_gt import init_gt_engine
from app.jobs import requeue_expired_leases
from sqlalchemy import text

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s worker %(message)s")
log = logging.getLogger("worker")

POLL_INTERVAL_S = 2.0
AUTO_SUBMIT_SCAN_INTERVAL_S = 10.0

# REM-070: set by the SIGTERM/SIGINT handlers; the loop exits when it is set.
# The lock is reentrant because the signal handler (main thread) may log the
# in-flight count while the main thread is inside the guarded section.
_shutdown = threading.Event()
_in_flight_lock = threading.RLock()
_in_flight = 0


def _request_shutdown(signum: int, _frame: FrameType | None) -> None:
    """Mark the worker draining: stop claiming, let in-flight work finish."""
    log.info("signal %d received: draining before exit (in-flight: %d)", signum, _in_flight_count())
    _shutdown.set()


def _enter_flight() -> None:
    global _in_flight
    with _in_flight_lock:
        _in_flight += 1


def _leave_flight() -> None:
    global _in_flight
    with _in_flight_lock:
        _in_flight -= 1


def _in_flight_count() -> int:
    with _in_flight_lock:
        return _in_flight


_leader_lock_conn: object | None = None


def _try_acquire_leader_lock() -> bool:
    """REM-021: hold the scheduler advisory lock on a DEDICATED connection.

    A session-scoped ``pg_try_advisory_lock`` taken on a per-cycle pooled
    checkout can be silently stranded (the pool hands that connection to the
    next session and the lock is never released nor re-checkable), so with
    more than one checkout the scan can stop running on every worker at once.
    The lock is therefore taken once on a dedicated AUTOCOMMIT connection that
    stays checked out for the whole worker lifetime; it is released when this
    process exits (graceful shutdown closes it, a crash closes the socket
    server-side), and every other worker's per-cycle ``pg_try_advisory_lock``
    keeps failing fast until then.

    The dedicated connection is re-verified each cycle: a database restart or
    network drop can kill it silently, and a dead leader that never re-acquires
    would stop the deadline scan on every worker at once.
    """
    global _leader_lock_conn
    if _leader_lock_conn is not None:
        try:
            _leader_lock_conn.execute(text("SELECT 1"))  # cheap liveness probe
        except Exception:  # noqa: BLE001 - any failure means the lock is unverifiable: re-acquire
            log.warning("scheduler leader lock connection lost; attempting to re-acquire")
            _release_leader_lock()
        else:
            return True
    # REM-002 Wave 3: read the engine as a module attribute at call time so a
    # process that rebound it via db.init_app_engine (the evaluator entrypoint,
    # evaluator_app DSN) locks on ITS OWN identity instead of the import-time
    # app_api default a ``from app.db import app_engine`` binding would freeze.
    conn = db.app_engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        acquired = conn.execute(
            text("SELECT pg_try_advisory_lock(:k) AS acquired"),
            {"k": AUTO_SUBMIT_LEADER_LOCK_KEY},
        ).scalar()
    except BaseException:
        # REM-002 review L-9: a failure between connect() and the lock query
        # used to leak the pool connection until GC; close it deterministically.
        conn.close()
        raise
    if not acquired:
        conn.close()
        return False
    _leader_lock_conn = conn
    # PR #72 fix (R5-4): keep auto_submit's leader-state flag truthful so the
    # admin-triggered auto_submit_levels job handler can honor the singleton
    # scan contract (this module cannot be imported from app.auto_submit —
    # it would be circular).
    auto_submit.set_leader_lock_state(True)
    log.info(
        "acquired scheduler leader lock (key %d): this worker runs the auto-submit scan", AUTO_SUBMIT_LEADER_LOCK_KEY
    )
    return True


def _release_leader_lock() -> None:
    """REM-021/070: release the scheduler lock on graceful shutdown."""
    global _leader_lock_conn
    if _leader_lock_conn is not None:
        with contextlib.suppress(Exception):
            # close() on a pooled connection returns it to the pool WITHOUT
            # ending the session, and session advisory locks survive that, so
            # the lock must be released explicitly first (otherwise a restart
            # of leadership inside the same process could never re-acquire).
            _leader_lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": AUTO_SUBMIT_LEADER_LOCK_KEY})
        with contextlib.suppress(Exception):
            _leader_lock_conn.close()
        _leader_lock_conn = None
        # PR #72 fix (R5-4): the flag must track reality on every release
        # path (graceful shutdown, dead-connection probe, re-acquire).
        auto_submit.set_leader_lock_state(False)
        log.info("released scheduler leader lock (key %d)", AUTO_SUBMIT_LEADER_LOCK_KEY)


def _run_auto_submit_scan_if_leader() -> None:
    """REM-021: only the advisory-lock leader runs the singleton deadline scan."""
    if _shutdown.is_set():
        return  # finding 17: never start new scans once drain begins
    if not _try_acquire_leader_lock():
        log.debug("auto-submit scan skipped: another worker holds the scheduler lock")
        return
    # the scheduler is the authority for deadline auto-submits even
    # when every browser is closed (baseline 7.5)
    # REM-002 review follow-up (M-10): the scan is individually wrapped like
    # every other leader-cycle task — a scan-PHASE DB failure (not the
    # per-participant failures auto_submit isolates internally) must not skip
    # the fenced scan, materialization and dispatch that follow in this cycle.
    #
    # PR #72 fix (R5-2): the FENCED workspace scan now runs BEFORE the legacy
    # per-participant scan. Both scanners cover the same pending L3/L4
    # participants; the fence closes the level for the WHOLE team (advancing
    # every member's status), so the legacy scan that follows finds nobody for
    # a fenced team and no longer mints an extra per-member draft-based
    # submission next to the team's workspace submission (N+1 submissions,
    # N+1 evaluation jobs and review items per team per deadline otherwise).
    # The reverse order could not converge: the fence's final-submission check
    # cannot see the legacy rows (they carry no workspace_id).
    try:
        fenced = workspace_submissions.scan_and_submit_fenced()
        if fenced:
            log.warning("fenced auto-submitted %d workspace(s) at level deadline", fenced)
    except Exception:
        log.exception("workspace fence auto-submit scan failed")
    try:
        submitted = auto_submit.scan_and_submit()
    except Exception:
        log.exception("auto-submit scan failed")
        submitted = 0
    if submitted:
        log.warning("auto-submitted %d participant(s) at level deadline", submitted)
    # v3.6 §7.3/§8: artifact materialization (P0_CORE, performed on the VPS
    # without execution slots) runs in the same singleton leader cycle; the
    # scan is idempotent per submission and drives the §9 two-pass judging
    # enqueue on freeze. Flag-gated (flag_execution_enabled) inside the scan.
    try:
        frozen = artifacts.scan_materializations()
        if frozen:
            log.warning("materialized %d submission artifact(s)", frozen)
    except Exception:
        log.exception("artifact materialization scan failed")
    # finding (backfill scan): submissions frozen while the execution flag
    # was OFF get their two-pass judging enqueued by this bounded scan once the
    # flag is on; per-target isolation mirrors scan_materializations.
    try:
        backfilled_jobs = artifacts.scan_unjudged_artifacts()
        if backfilled_jobs:
            log.info("backfilled judging jobs for %d unjudged submission(s)", backfilled_jobs)
    except Exception:
        log.exception("unjudged artifact scan failed")
    # REM-045: reap staged artifacts whose level window has closed. The scan
    # enqueues at most one cleanup job, so it is safe on every leader cycle.
    try:
        if artifact_lifecycle.scan_and_cleanup():
            log.info("queued stale-artifact cleanup")
    except Exception:
        log.exception("artifact cleanup scan failed")
    # finding 33: bounded backfill so hosts that gain git later complete the
    # §8 derived history without blocking the manifest-only receipt path.
    try:
        backfilled = artifacts.backfill_git_commits()
        if backfilled:
            log.info("backfilled %d pending git commit(s)", backfilled)
    except Exception:
        log.exception("git commit backfill failed")
    # v3.6 §12/§13: execution dispatch cycle (lease sweep, capacity state
    # machine, single-slot dispatch, attempt execution + result validation).
    # Flag-gated inside execution.execution_cycle; heavy attempts run
    # synchronously here on the leader (the fallback slot is serial anyway).
    try:
        from app.execution import control as execution_control

        # finding 17: attempts are tracked in the in-flight counter so a
        # signal during an attempt is reported on shutdown; the attempt loop
        # stays SYNCHRONOUS on the leader  -  the tradeoff is that a long
        # attempt delays the poll loop, accepted because §13.1 mandates a
        # single serial fallback slot anyway.
        _enter_flight()
        try:
            summary = execution_control.execution_cycle()
        finally:
            _leave_flight()
        if summary.get("dispatched"):
            log.info("execution dispatch: job %s -> %s", summary["dispatched"], summary.get("result", {}).get("status"))
        if summary.get("preempted_practice"):
            log.info("pre-empted %d practice attempt(s) for official demand", summary["preempted_practice"])
    except Exception:
        log.exception("execution dispatch cycle failed")
    # v3.6 §12.9: the advisory queue scan is entirely dormant while
    # flag_advisory_judging_enabled is off (the default): it never consumes an
    # execution slot and never touches deterministic results.
    try:
        from app.feature_flags import is_enabled as flag_enabled

        if flag_enabled("flag_advisory_judging_enabled"):
            from app.db import app_session
            from app.execution import advisory as execution_advisory

            with app_session() as s:
                advisory_summary = execution_advisory.scan_advisory(s)
            if advisory_summary["attempted"] or advisory_summary["needs_human"]:
                log.info("advisory scan: %s", advisory_summary)
    except Exception:
        log.exception("advisory scan failed")


def run_loop() -> None:
    """The durable job loop (REM-002 Wave 3: shared entrypoint body).

    Extracted VERBATIM from ``main()`` so ``worker.main()`` (legacy combined
    entrypoint, identity-pinned to the SAME evaluator_app + gt_reader pair —
    REM-002 review M-6) and ``evaluator_worker.main()`` (the real entrypoint;
    both engines initialized and probed explicitly before the loop) run
    IDENTICAL loop semantics:
    signal handlers, the REM-021 advisory leader lock, lease recovery, the
    auto-submit/artifact/execution leader scans and the REM-070 drain.
    """
    signal.signal(signal.SIGTERM, _request_shutdown)
    signal.signal(signal.SIGINT, _request_shutdown)
    log.info("worker starting (handlers: %s)", ", ".join(sorted(jobs.HANDLERS)))
    last_scan = 0.0
    while not _shutdown.is_set():
        try:
            with app_session() as s:
                recovered = requeue_expired_leases(s)
            if recovered:
                log.warning("recovered %d expired-lease job(s)", recovered)
            now = time.monotonic()
            if now - last_scan >= AUTO_SUBMIT_SCAN_INTERVAL_S:
                _run_auto_submit_scan_if_leader()
                last_scan = now
            if _shutdown.is_set():
                break  # REM-070: never claim new work after drain begins
            _enter_flight()
            try:
                # REM-070: the stop check makes drain stop CLAIMING new jobs
                # once the shutdown event is set; the job already running
                # when the signal arrived still finishes (in-flight rule).
                processed = jobs.drain(max_jobs=20, stop_when=_shutdown.is_set)
            finally:
                _leave_flight()
            if processed:
                log.info("processed %d job(s)", processed)
                continue  # keep draining while there is work
        except Exception:
            log.exception("worker loop error")
        # Event.wait doubles as an interruptible sleep: it returns immediately
        # once the shutdown event is set, so drain is not delayed by a poll.
        _shutdown.wait(POLL_INTERVAL_S)
    _on_shutdown()


def main() -> None:
    # REM-002 Wave 1: the evaluator worker is the process that reads ground
    # truth, so it initializes the gt engine EXPLICITLY from its own settings
    # (env DATABASE_URL_GT) before the loop. Without a GT URL there is no way
    # to evaluate anything, so fail fast instead of crashing per job.
    gt_url = get_evaluator_settings().database_url_gt
    if not gt_url:
        raise SystemExit(
            "DATABASE_URL_GT is not configured: the evaluator worker cannot read ground truth "
            "(REM-002: the gt engine is initialized explicitly per process; there is no ambient default)"
        )
    # W1-R2-a MAJOR-3: the evaluator process refuses to boot in production on
    # the dev-only GT credential, exactly like the staff API (the check is a
    # no-op outside production).
    gt_violations = validate_gt_dsn_for_production(gt_url, process_name="bughunt-evaluator")
    if gt_violations:
        raise SystemExit(
            "Refusing to start the evaluator worker with an insecure GT configuration: " + "; ".join(gt_violations)
        )
    # PR final R3 (reviewer 1 F-2): interim identity PINNING for the legacy
    # entrypoint (D-004 amendment — main() is kept until the legacy-role
    # revocation sign-off, but muscle-memory `python worker.py` must not be
    # able to resurrect a broad-credential evaluator either). The evaluator
    # only ever SELECTs from the gt schema, so gt_reader is sufficient even
    # for rollback; a wrong-but-present DSN (gt_admin, gt_author) must not
    # boot silently — same standard as evaluator_worker.py (W23-R1-a M1).
    from app.config import _dsn_role, dsn_has_identity_override

    if dsn_has_identity_override(gt_url):
        raise SystemExit(
            "Legacy evaluator identity pinning failed: a user=/username= query parameter would override "
            "the connect role (W23-R2-a M1); configure the DSN role in the userinfo, not the query"
        )
    gt_role = _dsn_role(gt_url)
    if gt_role != "gt_reader":
        raise SystemExit(
            "Legacy evaluator identity pinning failed: the GT DSN must use the gt_reader role "
            f"(got {gt_role or 'an unparseable DSN'}); use backend/evaluator_worker.py for the "
            "identity-pinned evaluator entrypoint"
        )
    init_gt_engine(gt_url, "bughunt-evaluator")
    # REM-002 review M-6: the APP side is pinned too. The legacy entrypoint
    # must not run the whole job loop as the over-privileged admin_api (what
    # the staff env file carries under DATABASE_URL_APP) or the participant
    # app_api: this is the evaluator workload, so the app identity is
    # evaluator_app — the same contract as backend/evaluator_worker.py. In
    # the staff environment the boot now refuses loudly with a pointer to the
    # real entrypoint instead of silently evaluating jobs as admin_api.
    app_url = settings.database_url_app
    app_violations = validate_app_dsn_for_production(app_url, process_name="bughunt-evaluator")
    if app_violations:
        raise SystemExit(
            "Refusing to start the evaluator worker with an insecure app configuration: " + "; ".join(app_violations)
        )
    if dsn_has_identity_override(app_url):
        raise SystemExit(
            "Legacy evaluator identity pinning failed: a user=/username= query parameter would override "
            "the connect role (W23-R2-a M1); configure the DSN role in the userinfo, not the query"
        )
    app_role = _dsn_role(app_url)
    if app_role != "evaluator_app":
        raise SystemExit(
            "Legacy evaluator identity pinning failed: the app DSN must use the evaluator_app role "
            f"(got {app_role or 'an unparseable DSN'}); use backend/evaluator_worker.py — the "
            "identity-pinned evaluator entrypoint"
        )
    db.init_app_engine(app_url, "bughunt-evaluator")
    run_loop()


def _on_shutdown() -> None:
    """REM-070: stop claiming, report in-flight work, requeue leases once, exit."""
    log.info("worker shutting down: in-flight jobs at signal time: %d", _in_flight_count())
    _release_leader_lock()
    try:
        with app_session() as s:
            # Own leases first (REM-021/070, migration 0012): jobs this worker
            # claimed and had not finished go straight back to the queue keyed on
            # jobs.WORKER_ID recorded by claim_next, instead of idling until lease
            # expiry. Then the crash-recovery sweep for any other expired lease.
            own = requeue_owned_leases(s, jobs.WORKER_ID)
            if own:
                log.warning("requeued %d own lease(s) on shutdown", own)
            recovered = requeue_expired_leases(s)
        if recovered:
            log.warning("requeued %d lease(s) on shutdown", recovered)
    except Exception:
        log.exception("shutdown lease requeue failed")
    log.info("worker stopped")


if __name__ == "__main__":
    main()
