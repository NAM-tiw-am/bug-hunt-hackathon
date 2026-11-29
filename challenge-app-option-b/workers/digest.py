"""Digest worker: turn pending outbox rows into grouped digest rows.

Safe to run repeatedly; an empty outbox is a no-op. One transaction covers
the pending read, every digest insert and the processed marks, so a crash
midway leaves the outbox untouched.
"""

from __future__ import annotations

import sys
import threading
from typing import Any

from db.client import close_worker_db, open_worker_db
from db.queries import notes as note_queries
from db.queries import outbox as outbox_queries

LOG_PREFIX = "[marina:digest]"
MIN_INTERVAL_SECONDS = 30


def run_once(db: Any) -> dict[str, int]:
    """Process every pending outbox row in a single transaction."""
    db.execute("BEGIN IMMEDIATE")
    try:
        pending = outbox_queries.pending_rows(db)
        if not pending:
            db.execute("COMMIT")
            return {"processed": 0, "digests": 0}

        by_recipient: dict[Any, list[Any]] = {}
        for row in pending:
            by_recipient.setdefault(row["recipient_id"], []).append(row)

        finished_at = outbox_queries.now_iso()
        digests = 0
        for recipient_id, recipient_rows in by_recipient.items():
            by_note: dict[Any, list[Any]] = {}
            for row in recipient_rows:
                by_note.setdefault(row["note_id"], []).append(row)
            for note_id, note_rows in by_note.items():
                note = note_queries.get_note(db, note_id)
                title = note["title"] if note is not None else "(deleted note)"
                db.execute(
                    "INSERT INTO digests "
                    "(recipient_id, note_title, comment_count, period_start, period_end, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        recipient_id,
                        title,
                        len(note_rows),
                        note_rows[0]["created_at"],
                        finished_at,
                        finished_at,
                    ),
                )
                digests += 1

        outbox_queries.mark_processed(db, [row["id"] for row in pending])
        db.execute("COMMIT")
        return {"processed": len(pending), "digests": digests}
    except Exception:
        db.execute("ROLLBACK")
        raise


class DigestWorker:
    """Daemon-thread timer with a stoppable ``Event.wait`` loop."""

    def __init__(self, db: Any, interval_seconds: float) -> None:
        self.db = db
        self.interval = max(MIN_INTERVAL_SECONDS, float(interval_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> DigestWorker:
        if self._thread is not None:
            return self
        self._thread = threading.Thread(target=self._run, name="marina-digest-worker", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                run_once(self.db)
            except Exception as exc:  # noqa: BLE001
                print(f"{LOG_PREFIX} {exc}", file=sys.stderr)

    def stop(self, timeout: float | None = None) -> None:
        """Request graceful shutdown and join the thread when it is alive."""
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout)


_active_worker: DigestWorker | None = None


def start_worker(interval_seconds: float) -> DigestWorker:
    """Open a dedicated DB connection once and start a daemon digest timer.

    The worker's connection is separate from the shared one used by request
    handlers, so a worker transaction can never absorb a request write.
    Repeated calls reuse the live worker instead of creating a second timer.
    """
    global _active_worker
    if _active_worker is not None and _active_worker.is_running:
        return _active_worker
    worker = DigestWorker(open_worker_db(), interval_seconds).start()
    _active_worker = worker
    return worker


def stop_worker() -> None:
    """Stop the worker, close its connection, for application shutdown."""
    global _active_worker
    worker = _active_worker
    if worker is not None:
        worker.stop()
        close_worker_db(worker.db)
        _active_worker = None
