"""Staff/admin API application factory (REM-002 Wave 1).

Separately supervised service (spec §5.2): organizer/admin configuration,
review, malpractice incidents, organizer workspace/execution control and —
since Wave 2 — the GT-authoring routes, which now live in
``routers/admin_gt.py`` (moved verbatim out of ``routers/admin.py``; the
mixed admin router is GT-free). It is never mounted inside the participant
app and is placed behind the admin-origin gateway. Wave 3 swaps the
credential behind ``gt_session`` to the narrowly scoped ``gt_author`` role.

GT wiring: the lifespan calls ``init_gt_engine`` ONLY when a GT URL is
configured (``StaffSettings.database_url_gt`` — env ``DATABASE_URL_GT`` for
operators, constructor injection for tests). In PRODUCTION a missing URL is
refused at boot twice over (PR #71 review):
``config_staff.validate_staff_production_settings`` (the brace, run right
after the shared production config validation) and the no-GT-engine branch
below (the belt). In development the app still constructs without GT —
route/dependency tests can run without it — logging a warning, and
gt-dependent routes raise ``RuntimeError("gt engine not initialized for
this process")`` at call time. That is the documented dev guard; it fails
closed, never silently degrades.

Staff readiness (PR #71 review): the staff /readyz carries a ``database_gt``
check (SELECT 1 on this process's GT engine via
``staff_gt_readiness_probe``), wired through ``add_readyz_endpoint(...,
extra_checks=...)``. The participant /readyz never gains the key — a GT
outage must not pull the participant API out of load balancing.

``auth``, ``leaderboard`` and ``announcements`` are mounted here as well as
on the participant app (same handlers, same server-side auth) so staff log
in and refresh on their own origin with no cross-origin cookies, and the
staff notification surfaces (AdminShell bell, Notification Centre) read
the same announcements feed without a cross-origin call (WAVE_PLAN §4.2;
the announcements read side is role-branched at the SQL audience predicate
and GT-free).
"""

from __future__ import annotations

import logging
import os
import sys
from contextlib import asynccontextmanager

# PR-71 review F2: declare the process identity BEFORE any app import so the
# shared config's production gates know which secrets THIS process consumes.
# The staff portal signs with JWT_SECRET_STAFF and encrypts its refresh
# successors on the staff chain, so the staff env file carries NO participant
# JWT_SECRET (compose and the systemd unit assert its absence); the marker
# exempts this process from the shared JWT_SECRET floor accordingly.
# Stack review P1 (PR #128): the process marker is a SECURITY input, not an
# operator knob. The former "setdefault: an explicit test/operator override
# always wins" behavior was exactly the vulnerability — an operator-set
# marker must never decide this process's secret contract (a foreign value
# either borrows another process's exemptions or imposes the participant
# JWT_SECRET floor on this staff service), so the identity is pinned here and
# a marker naming a different process refuses the boot.
if "app.config" not in sys.modules:
    # Identity-defining import: in every real deployment this module is the
    # FIRST project import of its own process (uvicorn app.staff_app:app), so
    # the shared config's production secret floors are decided HERE. A marker
    # naming a different process is operator misconfiguration (or an attempt
    # to borrow that process's secret exemptions); refuse to boot before any
    # heavy import so the refusal is fast and dependency-free. The literals
    # mirror config.PROCESS_MARKER_ENV / STAFF_PROCESS; they are spelled out
    # here because this check must run BEFORE `from .config import ...` (the
    # config gates read the marker at import time, so config cannot be the
    # source of its own identity).
    _marker = os.environ.get("BUGHUNT_PROCESS")
    if _marker is not None and _marker != "staff":
        raise RuntimeError(
            f"BUGHUNT_PROCESS is set to {_marker!r} but this process is the "
            f"STAFF api; the process identity selects which production secret "
            f"floors apply and must not be overridden. Unset BUGHUNT_PROCESS "
            f"(or set it to 'staff') to boot this process."
        )
    os.environ["BUGHUNT_PROCESS"] = "staff"
# else: an in-process test imported another app module first; the shared
# config validation already ran under that identity and cannot be re-run,
# so this import must not re-declare one. Subprocess-based tests spawn each
# app in its own process (marker scrubbed), exactly like production services
# (tests/test_process_identity.py, tests/test_gt_isolation.py::_run_isolated).

from fastapi import Depends, FastAPI

from .config import (
    is_production,
    settings,
    validate_gt_dsn_for_production,
    validate_production_config,
)
from .config_staff import (
    StaffSettings,
    get_staff_settings,
    validate_staff_production_settings,
)
from .db_gt import init_gt_engine
from .deps import validate_uuid_path_params
from .http_stack import (
    add_health_endpoint,
    add_ops_flags_endpoint,
    add_readyz_endpoint,
    add_root_endpoint,
    configure_http_stack,
)
from .routers import (
    admin,
    admin_gt,
    admin_levels,
    admin_malpractice,
    admin_sidequest,
    announcements,
    auth,
    execution_admin,
    leaderboard,
    review,
    workspace_admin,
)

log = logging.getLogger("bughunt")

# Frozen mount list (WAVE_PLAN §3.4). Agent B adds routers only here; the
# participant mount list is untouchable without lead review.
STAFF_ROUTERS = (
    auth,
    leaderboard,
    announcements,
    review,
    admin,
    admin_gt,
    admin_levels,
    admin_malpractice,
    admin_sidequest,
    workspace_admin,
    execution_admin,
)


def init_staff_gt_engine(
    database_url_gt: str | None = None,
    *,
    application_name: str = "bughunt-staff-api",
) -> bool:
    """Initialize this process's GT engine from explicit settings/env.

    Returns True when a gt engine exists for this process afterwards. Shared
    by this app's lifespans (the former combined shim used it too, before its
    Wave 4 deletion) so an entrypoint can wire the GT URL without importing
    ``app.db_gt`` itself (the import allowlist in test_process_isolation.py
    keeps db_gt imports inside this module).

    W1-R2-a MAJOR-1: the production GT-DSN sentinel check lives HERE — the
    single wiring point every caller goes through — so the staff app (and,
    until its Wave 4 deletion, the combined shim) refuses to boot on the
    dev-only GT credential (the pre-split config did this for the merged
    app; the check must not regress during the transition).

    PR final review R1 NOTE-2 (defense-in-depth, mirroring the evaluator
    worker): the GT DSN is IDENTITY-PINNED to the ``gt_author`` role in
    every environment — a wrong-but-present DSN (e.g. the over-privileged
    legacy ``gt_admin`` credential) must not boot silently, and a
    ``user=``/``username=`` query parameter that would override the
    connect role is refused. Names only, never values, in errors.
    """
    url = database_url_gt if database_url_gt is not None else get_staff_settings().database_url_gt
    if not url:
        return False
    gt_violations = validate_gt_dsn_for_production(url, process_name=application_name)
    if gt_violations:
        for v in gt_violations:
            log.critical("startup config violation: %s", v)
        raise RuntimeError("Refusing to start with an insecure GT configuration: " + "; ".join(gt_violations))
    from .config import _dsn_role, dsn_has_identity_override

    if dsn_has_identity_override(url):
        raise RuntimeError(
            "Staff identity pinning failed: a user=/username= query parameter would override "
            "the connect role; configure the DSN role in the userinfo, not the query"
        )
    role = _dsn_role(url)
    if role != "gt_author":
        raise RuntimeError(
            "Staff identity pinning failed: the GT DSN must use the gt_author role "
            f"(got {role or 'an unparseable DSN'})"
        )
    init_gt_engine(url, application_name)
    return True


def staff_gt_readiness_probe() -> bool:
    """SELECT 1 on this process's GT engine, for the staff /readyz (PR #71 review).

    The staff process is the GT-authoring surface, so its readiness includes
    the GT engine: a GT outage must turn the staff /readyz 503 with a
    ``database_gt: "down"`` check instead of surfacing as 500s on the
    GT-authoring routes while the probe reports ready. Catches EVERYTHING —
    an unreachable engine, a dropped pooled connection, or a never-initialized
    engine (dev boot without GT) is a "down" check, never an exception out
    of /readyz; readiness reports the failure, not the reason. Lazy imports
    keep the GT-capable modules out of the import graph until the first probe
    (the import allowlist in test_process_isolation.py keeps db_gt imports
    inside this module).
    """
    from sqlalchemy import text as _text

    from .db_gt import get_gt_engine

    try:
        with get_gt_engine().connect() as conn:
            conn.execute(_text("SELECT 1"))
    except Exception:  # noqa: BLE001 - readiness reports the failure, not the reason
        return False
    return True


def create_staff_app(staff_settings: StaffSettings | None = None) -> FastAPI:
    """Build the staff app. ``staff_settings`` (constructor-injected GT URL)
    wins over the module default; tests use it to pass an explicit DSN
    without ever touching the environment."""

    @asynccontextmanager
    async def staff_lifespan(app: FastAPI):
        violations = validate_production_config()
        if violations:
            for v in violations:
                log.critical("startup config violation: %s", v)
            raise RuntimeError("Refusing to start in production with insecure configuration: " + "; ".join(violations))
        # PR #71 review (staff GT readiness): fail-closed brace — the staff
        # process is the GT-authoring surface, so a production boot without a
        # GT DSN is a misconfiguration to refuse at deploy time, not a
        # degraded mode to serve (previously the app booted, warned once and
        # answered /readyz ready while every GT-authoring route failed
        # mid-event). Names only, never values, in the error. Development
        # keeps the documented no-GT boot (warning + call-time guard).
        effective_staff_settings = staff_settings if staff_settings is not None else get_staff_settings()
        staff_violations = validate_staff_production_settings(effective_staff_settings)
        if staff_violations:
            # Static log line only (PR #71 review): the violation strings
            # themselves ride the raised RuntimeError below — uvicorn/systemd
            # surface the full boot error — because CodeQL's taint analysis
            # cannot prove that validator messages carry variable NAMES only
            # (they never embed values, by the validator's documented
            # contract) and flags any settings-derived argument at a logging
            # sink. Names-only detail is preserved in the exception.
            log.critical(
                "refusing to start the staff API in production: staff configuration violations "
                "present; see the boot error for the named variables"
            )
            raise RuntimeError(
                "Refusing to start the staff API in production with an incomplete configuration: "
                + "; ".join(staff_violations)
            )
        # PR final R3 (reviewer 1 F-3): identity PINNING for the staff app's
        # app-schema DSN, mirroring the GT-side pin below and the evaluator's
        # dual pinning. The staff process must use the bounded admin_api role
        # for app-schema work (spec §7 role table); a legacy gt_admin or
        # evaluator_app credential under DATABASE_URL_APP must not boot
        # silently. Names only, never values, in the error.
        from .config import _dsn_role, dsn_has_identity_override

        staff_app_url = settings.database_url_app
        if dsn_has_identity_override(staff_app_url):
            raise RuntimeError(
                "Staff identity pinning failed: a user=/username= query parameter would override "
                "the connect role; configure the DSN role in the userinfo, not the query"
            )
        staff_app_role = _dsn_role(staff_app_url)
        if staff_app_role != "admin_api":
            raise RuntimeError(
                "Staff identity pinning failed: the app DSN must use the admin_api role "
                f"(got {staff_app_role or 'an unparseable DSN'})"
            )
        # REM-002 review M-3: rebind the app-schema engine with the STAFF
        # label so pg_stat_activity distinguishes staff connections from the
        # participant API's (both would otherwise run as "bughunt-api"). The
        # DSN is the already-pinned admin_api URL; init_app_engine is
        # idempotent (first init wins — tests pre-bind the shared engine).
        from . import db

        db.init_app_engine(settings.database_url_app, "bughunt-staff-api")
        effective_gt_url = effective_staff_settings.database_url_gt
        if init_staff_gt_engine(
            effective_gt_url,
            application_name="bughunt-staff-api",
        ):  # validates the GT DSN for production
            # REM-002 review M-1: prove the GT engine can actually CONNECT
            # before declaring the app up. create_engine is lazy, so a wrong
            # gt_author password (e.g. a rotation typo in the staff env file)
            # otherwise passes sentinel validation and would surface as 500s
            # on the GT-authoring routes at first organizer use — mid-event.
            # (The GT boot probe stays the boot-time gate even though the
            # staff /readyz now also carries a database_gt check (PR #71
            # review): readiness FLAPS on an ongoing outage, but a wrong
            # credential is a deployment-time failure that must fail the
            # boot, naming the variable, never the value.) Production REFUSES
            # to boot; development logs CRITICAL and continues, because
            # dev/test boots legitimately happen without a reachable database
            # (the no-DB test battery boots this app with unreachable DSNs by
            # design).
            from sqlalchemy import text as _text
            from sqlalchemy.exc import SQLAlchemyError

            from .db_gt import get_gt_engine

            try:
                with get_gt_engine().connect() as conn:
                    conn.execute(_text("SELECT 1"))
            except SQLAlchemyError as exc:
                if is_production():
                    raise RuntimeError(
                        "Refusing to start the staff API: the GT engine could not connect "
                        "(check DATABASE_URL_GT / the gt_author credential in the staff env file); "
                        f"the boot probe failed with: {exc.__class__.__name__}"
                    ) from exc
                log.critical(
                    "staff API booting with an UNREACHABLE GT engine (development): GT-authoring "
                    "routes will fail until DATABASE_URL_GT points at a reachable gt_author "
                    "credential (probe failed with %s)",
                    exc.__class__.__name__,
                )
            else:
                log.info("gt engine initialized and probed for the staff API (application_name=bughunt-staff-api)")
        else:
            # PR #71 review: the belt to the config-level brace above. The
            # brace already refuses a production boot on an empty GT URL, but
            # the boot path stays fail-closed on its own — if the engine
            # wiring ever reports no GT engine in production (a future
            # refactor bypassing the settings validation), the process must
            # refuse to serve rather than answer /readyz ready while every
            # GT-authoring route fails at call time. Development keeps the
            # existing warning-only boot.
            if is_production():
                raise RuntimeError(
                    "Refusing to start the staff API in production without a GT engine: "
                    "DATABASE_URL_GT is not wired for this process (GT-authoring routes would "
                    "fail at call time while /readyz reports ready)"
                )
            log.warning(
                "no GT URL configured for the staff API; GT-authoring routes will fail at call time until one is"
            )
        log.info(
            "starting Bug Hunt CTF staff API profile=%s environment=%s",
            settings.profile,
            settings.environment,
        )
        yield
        log.info("staff API shutdown complete")

    app = FastAPI(
        title="Bug Hunt CTF Platform API",
        version="1.0.0",
        lifespan=staff_lifespan,
        dependencies=[Depends(validate_uuid_path_params)],
        docs_url="/v1/docs" if settings.environment == "development" else None,
        openapi_url="/v1/openapi.json" if settings.environment == "development" else None,
    )
    configure_http_stack(app)
    # PR-71 review F2/F4: this app declares which portal it serves so the
    # shared auth stack (deps.get_principal, routers/auth.py) can enforce
    # per-portal JWT audiences, cookie names and login role gates. Set before
    # any router is mounted; get_principal fails closed when it is missing.
    app.state.portal = "staff"
    for router in STAFF_ROUTERS:
        app.include_router(router.router, prefix="/v1")
    # PR final R3 (reviewer 2 F-2): the admin-only registration route rides a
    # dedicated staff-only router (auth.staff_router) — mounted HERE only, so
    # POST /v1/auth/register is served on the admin origin exclusively.
    app.include_router(auth.staff_router, prefix="/v1")
    add_health_endpoint(app, staff_detail=True)
    add_ops_flags_endpoint(app)
    # PR #71 review (staff GT readiness): the staff /readyz carries the GT
    # engine check the participant /readyz must never gain — a GT outage
    # fails the STAFF probe only and must not pull the participant API out
    # of load balancing (see the invariant comment in add_readyz_endpoint).
    add_readyz_endpoint(app, extra_checks={"database_gt": staff_gt_readiness_probe})
    add_root_endpoint(app)
    return app


app = create_staff_app()
