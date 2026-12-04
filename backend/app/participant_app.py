"""Participant API application factory (REM-002 Wave 1).

This is the only app served on the public origin. Its import graph, settings
and route registry are participant-safe BY CONSTRUCTION:

- it imports ONLY the participant routers (``PARTICIPANT_ROUTERS`` below) —
  never an admin/review/GT module (spec §6: Python imports run before any
  registration check, so the import list itself is the boundary);
- it uses ``app.config.settings`` (participant-safe; GT fields deleted) and
  ``app.db`` (app-schema engine only);
- its lifespan runs ``validate_participant_startup`` in EVERY environment
  (no dev bypass): forbidden GT env names, forbidden loaded modules and
  privileged route paths fail closed with RuntimeError so uvicorn exits
  nonzero (spec §4.1/§4.3, WAVE_PLAN §4.4).

Staff/admin/GT-authoring capabilities live in ``app.staff_app`` (separate
process, separate credential). The former transitional combined entrypoint
(``app.main``) was deleted in Wave 4.
"""

from __future__ import annotations

import logging
import os
import sys
from contextlib import asynccontextmanager

# PR-71 review F2: declare the process identity for the shared config gates
# (documentation symmetry with staff/evaluator; the participant plane keeps
# the FULL rule — it signs with JWT_SECRET and requires it in production).
# Stack review P1 (PR #128): the process marker is a SECURITY input, not an
# operator knob. The former setdefault silently honored an operator-set
# BUGHUNT_PROCESS=staff/evaluator on this PUBLIC process, which exempted it
# from the participant JWT_SECRET floor in
# config._validate_production_jwt_secret while it kept signing participant
# tokens with JWT_SECRET — so the identity is pinned here and a marker naming
# a different process refuses the boot.
if "app.config" not in sys.modules:
    # Identity-defining import: in every real deployment this module is the
    # FIRST project import of its own process (uvicorn app.participant_app:app),
    # so the shared config's production secret floors are decided HERE. A
    # marker naming a different process is operator misconfiguration (or an
    # attempt to borrow that process's secret exemptions); refuse to boot
    # before any heavy import so the refusal is fast and dependency-free.
    # The literals mirror config.PROCESS_MARKER_ENV / PARTICIPANT_PROCESS;
    # they are spelled out here because this check must run BEFORE
    # `from .config import ...` (the config gates read the marker at import
    # time, so config cannot be the source of its own identity).
    _marker = os.environ.get("BUGHUNT_PROCESS")
    if _marker is not None and _marker != "participant":
        raise RuntimeError(
            f"BUGHUNT_PROCESS is set to {_marker!r} but this process is the "
            f"PARTICIPANT api; the process identity selects which production "
            f"secret floors apply and must not be overridden. Unset BUGHUNT_PROCESS "
            f"(or set it to 'participant') to boot this process."
        )
    os.environ["BUGHUNT_PROCESS"] = "participant"
# else: an in-process test imported another app module first; the shared
# config validation already ran under that identity and cannot be re-run,
# so this import must not re-declare one. Subprocess-based tests spawn each
# app in its own process (marker scrubbed), exactly like production services
# (tests/test_process_identity.py, tests/test_gt_isolation.py::_run_isolated).

from fastapi import Depends, FastAPI

from .config import settings, validate_participant_startup, validate_production_config
from .deps import validate_uuid_path_params
from .http_stack import (
    add_health_endpoint,
    add_readyz_endpoint,
    add_root_endpoint,
    configure_http_stack,
)
from .routers import (
    announcements,
    auth,
    challenges,
    execution,
    leaderboard,
    levels,
    malpractice_events,
    public,
    state,
    submissions,
    workspace,
)

log = logging.getLogger("bughunt")

# Frozen mount list (WAVE_PLAN §3.4): adding anything here requires lead
# review plus a matching update to the route-registry isolation tests in
# backend/tests/test_process_isolation.py, which lands with the
# isolation-test-suites slice (slice 5 of this split, PR #129).
PARTICIPANT_ROUTERS = (
    public,
    auth,
    state,
    challenges,
    levels,
    submissions,
    leaderboard,
    announcements,
    workspace,
    execution,
    malpractice_events,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail closed on insecure configuration (REM-025), exactly as the combined
    # app did: a production process must never boot on dev secrets / dev DB
    # URLs / an empty CORS allow-list.
    violations = validate_production_config()
    if violations:
        for v in violations:
            log.critical("startup config violation: %s", v)
        raise RuntimeError("Refusing to start in production with insecure configuration: " + "; ".join(violations))
    # REM-002 fail-closed startup: this process must be GT-free by structure —
    # no GT environment variables, no privileged modules loaded, no privileged
    # routes registered. Violations raise in EVERY environment (no dev bypass);
    # uvicorn exits nonzero.
    violations = validate_participant_startup(app)
    if violations:
        for v in violations:
            log.critical("participant startup violation: %s", v)
        raise RuntimeError(
            "Refusing to start the participant app with GT/privileged access present: " + "; ".join(violations)
        )
    # PR final R3 (reviewer 1 F-1): identity PINNING for the participant app
    # DSN, mirroring evaluator_worker.py / staff_app.py. The env-NAME check
    # above proves no DATABASE_URL_GT variable exists, but a GT-capable
    # credential placed under the ALLOWED name DATABASE_URL_APP (legacy
    # gt_admin, gt_reader, gt_author) would otherwise boot this internet-
    # facing process with a live GT-capable connection pool (spec §4
    # invariant 1: "or equivalent secret"). All shipped manifests already
    # use app_api, so a refusal here is always a misconfiguration. Names
    # only, never values, in the error.
    from .config import _dsn_role, dsn_has_identity_override

    app_url = settings.database_url_app
    if dsn_has_identity_override(app_url):
        raise RuntimeError(
            "Participant identity pinning failed: a user=/username= query parameter would override "
            "the connect role; configure the DSN role in the userinfo, not the query"
        )
    app_role = _dsn_role(app_url)
    if app_role != "app_api":
        raise RuntimeError(
            "Participant identity pinning failed: the app DSN must use the app_api role "
            f"(got {app_role or 'an unparseable DSN'})"
        )
    log.info(
        "starting Bug Hunt CTF participant API profile=%s environment=%s",
        settings.profile,
        settings.environment,
    )
    yield
    log.info("participant API shutdown complete")


def create_participant_app() -> FastAPI:
    app = FastAPI(
        title="Bug Hunt CTF Platform API",
        version="1.0.0",
        lifespan=lifespan,
        dependencies=[Depends(validate_uuid_path_params)],
        docs_url="/v1/docs" if settings.environment == "development" else None,
        openapi_url="/v1/openapi.json" if settings.environment == "development" else None,
    )
    configure_http_stack(app)
    # PR-71 review F2/F4: this app declares which portal it serves so the
    # shared auth stack (deps.get_principal, routers/auth.py) can enforce
    # per-portal JWT audiences, cookie names and login role gates. Set before
    # any router is mounted; get_principal fails closed when it is missing.
    app.state.portal = "participant"
    for router in PARTICIPANT_ROUTERS:
        app.include_router(router.router, prefix="/v1")
    # Public liveness probe only — the staff ?detail=full branch is NOT
    # registered here (worker/queue signals are staff-only).
    add_health_endpoint(app, staff_detail=False)
    add_readyz_endpoint(app)
    add_root_endpoint(app)
    return app


app = create_participant_app()
