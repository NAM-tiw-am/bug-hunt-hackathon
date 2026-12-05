"""Application database engine and session helpers (participant-safe).

REM-002 process isolation (Wave 1): this module owns ONLY the ``app`` schema
engine. It connects as the ``app_api`` role and is the single database module
the participant API process may import. Every ground-truth (``gt`` schema)
symbol moved to :mod:`app.db_gt`, which is imported exclusively by the
evaluator worker, the staff API and the dev seed; importing it in the
participant process is a startup violation asserted by
``app.config.validate_participant_startup``.

Exports (frozen interface, WAVE_PLAN §3.1): ``app_engine``, ``app_session()``,
``db_now(session)``, ``uuid7()``, ``short_code(n)``, ``health_probe()``,
``requeue_owned_leases(session, worker_id)``; plus ``init_app_engine(url,
application_name)`` (REM-002 Wave 3, evaluator entrypoint only) which rebinds
the process's app engine to its own DSN. No GT symbol may ever reappear
here.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from contextlib import contextmanager
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from .config import settings

log = logging.getLogger("bughunt")


def _with_timeouts(url: str) -> str:
    """Append F-D-03 statement/lock/idle timeouts to a URL's libpq options.

    Existing options (for example the test URLs' ``timezone=UTC``) are kept.
    """
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    existing = query.get("options", "")
    extra = (
        f"-c statement_timeout={settings.db_statement_timeout_ms} "
        f"-c lock_timeout={settings.db_lock_timeout_ms} "
        f"-c idle_in_transaction_session_timeout={settings.db_idle_in_transaction_timeout_ms}"
    )
    query["options"] = f"{existing} {extra}".strip() if existing else extra
    return urlunsplit(parts._replace(query=urlencode(query)))


def _make_engine(url: str, application_name: str = "bughunt-api") -> Engine:
    """Create an engine with the F-D-03 timeouts and a pg_stat_activity label.

    ``application_name`` identifies the process class in ``pg_stat_activity``
    (REM-002 evidence: participant API vs staff API vs evaluator vs seed).
    """
    engine = create_engine(
        _with_timeouts(url),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "application_name": application_name},
    )
    return engine


app_engine: Engine = _make_engine(settings.database_url_app)

AppSession = sessionmaker(bind=app_engine, expire_on_commit=False, autoflush=False)

# REM-002 Wave 3: set by init_app_engine; guards the idempotent rebind below.
_app_engine_explicit = False


def init_app_engine(url: str, application_name: str) -> None:
    """Rebind this process's app engine + session factory to its OWN DSN.

    Mirror of :func:`app.db_gt.init_gt_engine` (REM-002 Wave 3): the evaluator
    worker is a separate process whose app-schema identity is ``evaluator_app``,
    so its entrypoint rebinds the module-global engine/sessionmaker explicitly
    instead of silently using the import-time default (which connects as
    ``app_api`` from the participant settings). Idempotent per process: the
    first initialized engine wins for the process lifetime, repeat calls are
    no-ops.

    ``app_session()`` and :func:`health_probe` read the module globals at call
    time, so every caller sees the rebound engine; code that needs the engine
    object itself must read ``app.db.app_engine`` (module attribute) at call
    time rather than binding it with ``from app.db import app_engine``.
    """
    global app_engine, AppSession, _app_engine_explicit
    if _app_engine_explicit:
        log.debug("app engine already explicitly initialized for this process; ignoring re-init")
        return
    previous_engine = app_engine
    app_engine = _make_engine(url, application_name)
    AppSession = sessionmaker(bind=app_engine, expire_on_commit=False, autoflush=False)
    _app_engine_explicit = True
    # W23-R1-b minor: dispose the replaced import-time engine so its (idle)
    # pool cannot linger for the process lifetime. dispose() closes pooled
    # connections without invalidating in-flight ones held by other threads.
    if previous_engine is not None and previous_engine is not app_engine:
        try:
            previous_engine.dispose()
        except Exception:  # pragma: no cover - disposal must never block boot
            log.warning("failed to dispose the replaced default app engine", exc_info=True)


@contextmanager
def app_session() -> Session:
    s = AppSession()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def db_now(session: Session):
    """Database wall-clock time (the only clock used for decisions, TIM-01/02)."""
    return session.execute(text("SELECT clock_timestamp()")).scalar_one()


# --- identifiers -------------------------------------------------------------


def uuid7() -> uuid.UUID:
    """UUIDv7: time-sortable, opaque. Sequential IDs are never an access control (spec section 0)."""
    # 48-bit unix millisecond timestamp
    ts = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_a = int.from_bytes(os.urandom(2), "big") & 0x0FFF  # 12 bits
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)  # 62 bits
    value = (ts << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    return uuid.UUID(int=value)


def short_code(n: int = 4) -> str:
    """Human-friendly receipt fragment from secure randomness."""
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "".join(alphabet[b % len(alphabet)] for b in os.urandom(n))


def health_probe() -> dict:
    """Real readiness signals, not fabricated green lights (master prompt §2).

    REM-002: this runs in the participant API process, which holds NO gt
    credential, so it does not probe gt. The evaluator/GT process reports its
    own gt health; the API reports that ownership explicitly.
    """
    out = {"database_app": "down", "database_gt": "owned-by-evaluator", "clock": None}
    try:
        with app_engine.connect() as c:
            out["database_app"] = "up"
            out["clock"] = c.execute(text("SELECT clock_timestamp()")).scalar_one().isoformat()
    except SQLAlchemyError as e:  # pragma: no cover
        out["database_app_error"] = str(e.__class__.__name__)
    # REM-056: pool stats are cheap already-maintained counters; expose them so
    # operators can see pool pressure without a metrics endpoint.
    try:
        out["pool_app"] = app_engine.pool.status()
    except Exception as e:  # pragma: no cover  # noqa: BLE001
        out["pool_app"] = f"unavailable ({e.__class__.__name__})"
    return out


def requeue_owned_leases(session: Session, worker_id: str) -> int:
    """REM-070: requeue jobs still leased by this worker back to the queue.

    worker.py calls this on graceful shutdown (drain) so leases this worker
    claimed but could not finish are released immediately instead of idling
    until lease expiry; retries are safe because job handlers are idempotent
    (REM-053). Column names follow the repo schema ('queued', lease_until).
    Selectivity is the lease_owner column recorded by claim_next (jobs.py);
    migration 0012 (REM-021/070) adds it.
    """
    # F-A/lease-requeue: count attempts and dead-letter at the cap instead of
    # requeueing forever.
    res = session.execute(
        text(
            "UPDATE app.jobs SET "
            "status = CASE WHEN attempts + 1 >= max_attempts THEN 'dead' ELSE 'queued' END, "
            "attempts = attempts + 1, lease_until=NULL, lease_owner=NULL, "
            "last_error = CASE WHEN attempts + 1 >= max_attempts THEN 'lease released on shutdown' ELSE last_error END, "
            "updated_at=now() "
            "WHERE lease_owner=:w AND status='running'"
        ),
        {"w": worker_id},
    )
    return res.rowcount or 0
