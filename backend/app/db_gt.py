"""Ground-truth (``gt`` schema) engine — process-isolated accessor (REM-002 Wave 1).

This module is the ONLY place a gt engine/session may be materialized. It is
imported exclusively by the staff API (GT authoring), the evaluator worker
(read-only GT reads inside job handlers) and the dev seed — never by the
participant API process. ``backend/tests/test_process_isolation.py`` enforces
the import allowlist and the participant startup checks
(``app.config.validate_participant_startup``) fail closed if this module (or
anything importing it) is ever loaded there.

Unlike the pre-split lazy accessor, there is NO default URL and NO implicit
construction: a process must call :func:`init_gt_engine` explicitly at
startup (lifespan/entrypoint) before :func:`gt_session` will yield a session.
An uninitialized process raises ``RuntimeError`` instead of silently opening a
connection from an ambient setting — the credential boundary is the process,
and the process must opt in.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .db import _with_timeouts

log = logging.getLogger("bughunt")

_gt_engine: Engine | None = None
_gt_session_factory: sessionmaker | None = None


def init_gt_engine(url: str, application_name: str) -> None:
    """Create this process's gt engine + session factory (idempotent).

    Called once by the process entrypoint (staff app lifespan, evaluator
    worker ``main``, seed) with the process's OWN gt DSN. Repeat calls are
    no-ops so tests/entrypoints can re-enter safely; the first initialized
    engine wins for the process lifetime.
    """
    global _gt_engine, _gt_session_factory
    if _gt_engine is not None:
        log.debug("gt engine already initialized for this process; ignoring re-init")
        return
    _gt_engine = create_engine(
        _with_timeouts(url),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "application_name": application_name},
    )
    _gt_session_factory = sessionmaker(bind=_gt_engine, expire_on_commit=False, autoflush=False)


def get_gt_engine() -> Engine:
    """Return this process's gt engine, or raise if never initialized."""
    if _gt_engine is None:
        raise RuntimeError("gt engine not initialized for this process")
    return _gt_engine


@contextmanager
def gt_session() -> Session:
    """Open a gt-scoped session (commits on exit, rolls back on error).

    Same contextmanager semantics as the pre-split ``app.db.gt_session``;
    raises ``RuntimeError`` unless the process entrypoint called
    ``init_gt_engine`` first.
    """
    if _gt_session_factory is None:
        raise RuntimeError("gt engine not initialized for this process")
    s = _gt_session_factory()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
