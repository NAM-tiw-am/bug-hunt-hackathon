"""Staff-identity session rebind for tests that drive staff write routes.

PR #71 review finding 2 (P1) narrowed the app_api role on the tables backing
authorization: app.users is writable only in the password_hash column,
app.sessions/app.refresh_tokens lose DELETE, app.feature_flags and
app.schema_migrations are read-only for the runtime role. The pytest process
pins its SHARED app-schema engine to the app_api DSN for the whole session
(conftest._app_engine_lock exists precisely so the staff lifespan rebind is a
no-op in-process), so staff routes that legitimately write users in
production — /v1/auth/register (auth.staff_router), the admin participant
lifecycle and the password resets (routers/admin.py) — would execute those
writes as app_api and fail at the privilege layer, which is exactly the
guarantee the narrowing installs.

Two scopes are offered:

- ``staff_identity_app_session`` (fixture): rebinds app.db.AppSession to the
  admin_api credential — the production staff identity — for the DURATION of
  one whole test and auto-restores it afterwards, for tests whose entire
  body drives staff write routes.

    from staff_identity import staff_identity_app_session

- ``admin_write_session_scope()`` (context manager): the same rebind for ONE
  with-block, for setup writes that call admin-plane helpers opening their
  own app_session() internally (e.g. routers.admin.set_runtime_flag writing
  app.feature_flags); the test body afterwards keeps exercising the app
  under the runtime role.

The per-role privilege boundary itself stays asserted against real per-role
connections in tests/test_db_role_grants.py (that suite lands with the
isolation-test-suites slice - slice 5 / PR #129); this module changes NO grants,
only which credential the in-process routes use while a staff-surface test
or setup write runs.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest


def _admin_engine():
    """A short-lived engine on the staff-side admin_api credential."""
    from conftest import PGPORT, TEST_DB
    from sqlalchemy import create_engine

    return create_engine(
        f"postgresql+psycopg://admin_api:admin_api_dev@127.0.0.1:{PGPORT}/{TEST_DB}?options=-c%20timezone%3DUTC",
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "application_name": "bughunt-staff-write-test"},
    )


@contextmanager
def admin_write_session_scope():
    """Rebind ``app.db.AppSession`` to admin_api for one with-block (setup
    writes the narrowed app_api role must not perform; see module docstring)."""
    from app import db
    from sqlalchemy.orm import sessionmaker

    engine = _admin_engine()
    original = db.AppSession
    db.AppSession = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        yield
    finally:
        db.AppSession = original
        engine.dispose()


@pytest.fixture()
def staff_identity_app_session(monkeypatch):
    from app import db
    from sqlalchemy.orm import sessionmaker

    engine = _admin_engine()
    monkeypatch.setattr(db, "AppSession", sessionmaker(bind=engine, expire_on_commit=False, autoflush=False))
    yield engine
    engine.dispose()
