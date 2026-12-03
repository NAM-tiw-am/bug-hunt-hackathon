"""Database engines and session helpers.

Two SQLAlchemy engines model the trust boundary from the architecture (§9.2):

- ``app_engine``  connects as the ``app_api`` role. It is used by every HTTP
  path in the participant API process.
- ``gt_engine``   connects as the ``gt_admin`` role and is built LAZILY by
  ``_get_gt_engine`` (via ``gt_session()``).

REM-002 (CRITICAL, NOT YET IMPLEMENTED): the goal is for the participant API
process to hold no gt credential and never construct this engine, with only a
separate evaluator/GT process (``worker.py`` / ``evaluator_worker.py``) and
``seed.py`` materializing it. Today that split is NOT realized: this process
holds ``DATABASE_URL_GT`` (the ``gt_admin`` credential) and the mounted
``routers/admin.py`` calls ``gt_session()`` (GT reads/writes) in the API
process; ``evaluator_worker.py`` is a thin alias for ``worker.main``;
``gt_credential_required`` is defined but not enforced; production merely
acknowledges pre-split via ``EVALUATOR_SPLIT=1``. Only SQL-role isolation
(``app_api`` cannot read/write gt, tests/test_gt_isolation.py) is in effect.

REM-002 WARNING: ``gt_engine``/``gt_session`` are ONLY for evaluator and
ground-truth paths (job handlers reading gt.gt_*). The ``app_api`` role must
NEVER read the gt schema - tests/test_gt_isolation.py connects with the real
app_api role and asserts that reading gt raises a permission error. Do NOT
import ``gt_session`` from participant-facing routers; the full fix (separate
participant/admin services without the GT credential) is tracked in REM-002,
which is open - the admin GT router in this process is exactly the gap.
"""

from __future__ import annotations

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


def _make_engine(url: str) -> Engine:
    engine = create_engine(
        _with_timeouts(url),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "application_name": "bughunt-api"},
    )
    return engine


app_engine: Engine = _make_engine(settings.database_url_app)
# REM-002 (open): the gt engine is built LAZILY, but the participant API
# process DOES hold the gt credential and DOES call gt_session() from the
# mounted admin/GT router (routers/admin.py), so it can construct this engine;
# only SQL-role isolation applies today. The split goal is for only the
# evaluator/GT process (worker.py / evaluator_worker.py) and seed.py to
# materialize it. ``_get_gt_engine`` is the single accessor.
_gt_engine: Engine | None = None
_gt_session_factory: sessionmaker | None = None


def _get_gt_engine() -> Engine:
    global _gt_engine
    if _gt_engine is None:
        _gt_engine = _make_engine(settings.database_url_gt)
    return _gt_engine


AppSession = sessionmaker(bind=app_engine, expire_on_commit=False, autoflush=False)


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


@contextmanager
def gt_session() -> Session:
    """Open a gt-scoped session, materializing the gt engine on first use.

    REM-002 (open): intended for only the evaluator/GT process and seed,
    but the API's mounted admin/GT router also calls this today.
    """
    global _gt_session_factory
    if _gt_session_factory is None:
        _gt_session_factory = sessionmaker(bind=_get_gt_engine(), expire_on_commit=False, autoflush=False)
    s = _gt_session_factory()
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

    REM-002 (open): GT health is not probed here. NOTE the process-split
    goal is not yet realized - this participant API process currently also
    holds the gt credential and serves admin/GT routes; only SQL-role
    isolation applies. `database_gt` is reported as `owned-by-evaluator` by
    design once the split lands; today readiness must not read that as proof
    of process separation (see SECURITY_ARCHITECTURE §13 / REM-002).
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
