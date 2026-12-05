"""Staff GT readiness: /readyz GT probe, fail-closed production boot, D-005 env wiring.

PR #71 review findings pinned here (Agent B):

- The staff API booted "fine" in production with NO DATABASE_URL_GT: the
  lifespan only warned, /readyz reported ready (it checked the app DB +
  schema only) and every GT-authoring route failed at first organizer use,
  mid-event. Now the staff /readyz carries a ``database_gt`` check and a
  production boot without GT is refused twice over (config brace in
  ``config_staff.validate_staff_production_settings`` + the no-GT-engine
  belt in the lifespan).
- The participant /readyz must NOT gain the ``database_gt`` key: a GT outage
  pulls the STAFF service out of load balancing only — the participant API
  holds no GT credential and its readiness stays the app surface (REM-002
  post-split invariant, kept byte-identical in ``add_readyz_endpoint``).
- docker-compose.yml env wiring (decision D-005, executed): the evaluator
  worker carries VERIFICATION_SECRET and NO JWT_SECRET; the staff-api signs
  with JWT_SECRET_STAFF and receives no plain JWT_SECRET; the participant
  api receives VERIFICATION_SECRET but never the staff root or a GT DSN;
  the participant healthcheck probes /readyz (readiness), matching the staff
  service, instead of /health (liveness only).
"""

from __future__ import annotations

import pytest
import yaml
from app import config
from conftest import GT_URL, REPO_ROOT
from fastapi.testclient import TestClient

COMPOSE = REPO_ROOT / "docker-compose.yml"

# REM-002 gating: this suite pins the staff app's GT readiness (/readyz), the
# staff-side production validators (app.config_staff / app.staff_app) and the
# split compose wiring (staff-api service, VERIFICATION_SECRET env contract),
# all of which land with the backend process split (slice 4). Skip the module
# on a pre-split tree; every test activates automatically once the split
# merges into main and this branch is updated with it.
REM002_SPLIT_PRESENT = (REPO_ROOT / "backend" / "app" / "staff_app.py").is_file() and (
    REPO_ROOT / "backend" / "app" / "config_staff.py"
).is_file()

pytestmark = pytest.mark.skipif(
    not REM002_SPLIT_PRESENT,
    reason="requires the REM-002 staff app and split compose wiring (slice 4: app.staff_app, "
    "app.config_staff, the /readyz GT probe, the staff-api compose service); activates when "
    "that slice merges into main and this branch is updated",
)

# Same shape as tests/test_config.py::VALID_SECRET: long enough to clear the
# 32-byte production floor and free of placeholder spellings.
VALID_SECRET = "prod-random-secret-" + "a" * 40


def _compose_services() -> dict:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    services = compose.get("services", {})
    assert services, "docker-compose.yml parsed to no services"
    return services


def _production_clean_settings(monkeypatch) -> None:
    """Point the shared settings singleton at a fully valid PRODUCTION config
    (the recipe from tests/test_config.py::_clean_production_settings) with
    the app DSN on the admin_api role the staff lifespan pins, so the staff-GT
    refusal under test is the only violation that can fire. The per-process
    secrets are set with raising=False: they land with the parallel config PR
    (PR-71 review F2/D-005) and this file must not depend on merge order."""
    monkeypatch.setattr(config.settings, "environment", "production")
    monkeypatch.setattr(config.settings, "profile", "d1-free-vm")
    monkeypatch.setattr(config.settings, "jwt_secret", VALID_SECRET)
    monkeypatch.setattr(
        config.settings,
        "database_url_app",
        "postgresql+psycopg://admin_api:strong-app-pass@postgres:5432/bughunt",
    )
    monkeypatch.setattr(config.settings, "frontend_origin", "https://ctf.example.com")
    monkeypatch.setattr(config.settings, "jwt_secret_staff", "prod-staff-secret-" + "b" * 40, raising=False)
    monkeypatch.setattr(config.settings, "verification_secret", "prod-verify-secret-" + "c" * 40, raising=False)


# --- staff /readyz: the GT engine is part of staff readiness --------------------


def test_staff_readyz_reports_the_gt_engine_check(staff_client):
    """PR #71 review: the staff /readyz must include the GT engine. The
    staff_client fixture builds the staff app with a constructor-injected GT
    URL and runs the lifespan (boot probe included), so a reachable GT engine
    reports ``database_gt: "up"`` and the response is exactly the participant
    body plus the GT check."""
    response = staff_client.get("/readyz")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "status": "ready",
        "checks": {"database_app": "up", "schema": "up", "database_gt": "up"},
    }


def test_staff_readyz_503_names_the_down_gt_check(seeded_db, _gt_engine, _app_engine_lock, monkeypatch):
    """A DOWN GT engine must produce a 503 body naming the failed check
    (``database_gt: "down"``), never an exception — while the app-surface
    checks stay up (a GT outage degrades GT authoring, not the whole staff
    API). The engine is swapped for one pointed at the canonical dead port
    (127.0.0.1:1, same convention as test_process_isolation.DUMMY-style
    unreachable DSNs): connection refused is immediate and deterministic, and
    the shared test GT engine is never poisoned (the monkeypatch only affects
    ``db_gt.get_gt_engine`` lookups, which both the boot probe and the
    readiness probe resolve at call time)."""
    from app import db_gt
    from app.config_staff import get_staff_settings
    from app.staff_app import create_staff_app
    from conftest import PGPORT, TEST_DB
    from sqlalchemy import create_engine

    # The staff lifespan pins DATABASE_URL_APP to the admin_api role (PR final
    # R3); the process-wide test value is the participant app_api DSN, so point
    # the pin's view of the setting at the admin_api test credential exactly
    # like the staff_client fixture does (the shared app engine itself stays
    # bound to the app_api DSN — _app_engine_lock, first init wins).
    admin_app_url = (
        f"postgresql+psycopg://admin_api:admin_api_dev@127.0.0.1:{PGPORT}/{TEST_DB}?options=-c%20timezone%3DUTC"
    )
    monkeypatch.setattr(config.settings, "database_url_app", admin_app_url, raising=False)
    dead_engine = create_engine("postgresql+psycopg://gt_author:pw@127.0.0.1:1/bughunt")
    monkeypatch.setattr(db_gt, "get_gt_engine", lambda: dead_engine)
    staff_app = create_staff_app(get_staff_settings(database_url_gt=GT_URL))

    # Dev environment: the boot probe logs CRITICAL and continues (the
    # documented dev tolerance — REM-002 review M-1), then readiness reports
    # the outage. Entering the client runs that exact boot path.
    with TestClient(staff_app) as client:
        response = client.get("/readyz")

    assert response.status_code == 503, response.text
    body = response.json()
    assert body["status"] == "not-ready"
    assert body["checks"]["database_gt"] == "down"
    assert body["checks"]["database_app"] == "up"
    assert body["checks"]["schema"] == "up"


def test_staff_gt_readiness_probe_swallows_a_never_initialized_engine(monkeypatch):
    """The probe catches EVERYTHING, not just SQLAlchemy errors: a dev boot
    without GT leaves the engine uninitialized and ``get_gt_engine`` raises
    RuntimeError — readiness must answer "down" for that check, not 500 the
    whole endpoint."""
    from app import db_gt
    from app.staff_app import staff_gt_readiness_probe

    def _uninitialized():
        raise RuntimeError("gt engine not initialized for this process")

    monkeypatch.setattr(db_gt, "get_gt_engine", _uninitialized)
    assert staff_gt_readiness_probe() is False


# --- participant /readyz: byte-identical, never a GT key ------------------------


def test_participant_readyz_has_no_gt_check(participant_app_client):
    """REM-002 post-split invariant (kept through the PR #71 review change):
    the participant process holds no GT credential, so its /readyz stays the
    app surface ONLY — a GT outage must not pull the participant API out of
    load balancing. Exact-dict equality pins the byte-identical shape."""
    response = participant_app_client.get("/readyz")

    assert response.status_code == 200, response.text
    body = response.json()
    assert "database_gt" not in body["checks"]
    assert body == {"status": "ready", "checks": {"database_app": "up", "schema": "up"}}


# --- validate_staff_production_settings: the config brace -----------------------


def _production_shaped_signing_roots(monkeypatch) -> None:
    """Give the shared settings production-shaped signing roots (PR-71 review
    F2): the conftest test secrets carry the repo's "not-for-production"
    marker, which the placeholder gate MUST refuse in production — so tests
    that simulate production isolate the rule under test by patching the
    roots to genuinely production-shaped values instead."""
    monkeypatch.setattr(config.settings, "jwt_secret", "prod-random-secret-" + "a" * 40, raising=False)
    monkeypatch.setattr(config.settings, "jwt_secret_staff", "prod-staff-root-" + "b" * 40, raising=False)


def test_validate_staff_production_settings_requires_gt_in_production(monkeypatch):
    """Production semantics: an empty GT URL is one violation naming
    DATABASE_URL_GT (names only, never a value). The shared settings carry
    production-shaped signing roots so the staff-secret rules (PR-71 review
    F2, same validator) stay satisfied and THIS test isolates the GT rule."""
    from app.config_staff import StaffSettings, validate_staff_production_settings

    monkeypatch.setattr(config.settings, "environment", "production", raising=False)
    _production_shaped_signing_roots(monkeypatch)

    violations = validate_staff_production_settings(StaffSettings(database_url_gt=""))

    assert len(violations) == 1, violations
    assert "DATABASE_URL_GT" in violations[0]


def test_validate_staff_production_settings_accepts_a_configured_gt_in_production(monkeypatch):
    """The gate must not over-reject: a genuinely configured GT DSN passes
    (the sentinel/role checks live in validate_gt_dsn_for_production and the
    lifespan pin, not here)."""
    from app.config_staff import StaffSettings, validate_staff_production_settings

    monkeypatch.setattr(config.settings, "environment", "production", raising=False)
    _production_shaped_signing_roots(monkeypatch)

    violations = validate_staff_production_settings(
        StaffSettings(database_url_gt="postgresql+psycopg://gt_author:real-pass@db.internal:5432/bughunt")
    )

    assert violations == []


def test_validate_staff_production_settings_allows_dev_boot_without_gt():
    """Development keeps the documented no-GT boot (warning + call-time
    guard) — the conftest environment is development, so the plain call
    proves the gate is production-only."""
    from app.config_staff import StaffSettings, validate_staff_production_settings

    assert validate_staff_production_settings(StaffSettings(database_url_gt="")) == []


# --- the staff lifespan refuses a production boot without GT --------------------


def test_staff_lifespan_refuses_production_boot_without_a_gt_url(monkeypatch, _app_engine_lock):
    """The brace: under production-clean shared settings the staff lifespan
    must refuse to boot when the staff settings carry no GT URL, with a
    RuntimeError naming DATABASE_URL_GT (the pre-fix behavior booted, warned
    once and served /readyz ready while every GT-authoring route failed)."""
    from app.config_staff import StaffSettings
    from app.staff_app import create_staff_app

    _production_clean_settings(monkeypatch)
    staff_app = create_staff_app(StaffSettings(database_url_gt=""))

    with pytest.raises(RuntimeError) as caught:
        with TestClient(staff_app):
            pass  # pragma: no cover - the lifespan raises before startup completes
    # The refusal names the variable (never a value) and mirrors the shared
    # production-config refusal style.
    assert "Refusing to start the staff API in production" in str(caught.value)
    assert "DATABASE_URL_GT" in str(caught.value)


def test_staff_lifespan_refuses_production_boot_without_a_gt_engine(monkeypatch, _app_engine_lock):
    """The belt: even with the config brace satisfied (a GT URL IS configured),
    the boot path stays fail-closed when the engine wiring reports no GT
    engine — ``init_staff_gt_engine`` returning False in production must
    refuse the boot, not fall through to the development warning."""
    import app.staff_app as staff_app_module
    from app.config_staff import StaffSettings
    from app.staff_app import create_staff_app

    _production_clean_settings(monkeypatch)
    monkeypatch.setattr(staff_app_module, "init_staff_gt_engine", lambda url, application_name: False)
    staff_app = create_staff_app(
        StaffSettings(database_url_gt="postgresql+psycopg://gt_author:real-pass@db.internal:5432/bughunt")
    )

    with pytest.raises(RuntimeError) as caught:
        with TestClient(staff_app):
            pass  # pragma: no cover - the lifespan raises before startup completes
    assert "Refusing to start the staff API in production without a GT engine" in str(caught.value)
    assert "DATABASE_URL_GT" in str(caught.value)


# --- compose manifest: healthcheck + D-005 env wiring ---------------------------


def test_compose_participant_api_healthcheck_probes_readiness():
    """PR #71 review: the participant api service healthcheck must probe
    /readyz (readiness = app DB + schema + jobs + feature_flags verified),
    not /health (liveness only) — matching the staff-api service, so an api
    booted against a missing or half-migrated schema stops looking healthy.
    The timing values are pinned so this change never silently rewrites the
    boot tolerance (compose boot follows db-init: bootstrap + migrations)."""
    api = _compose_services()["api"]
    healthcheck = api["healthcheck"]
    probe = " ".join(healthcheck["test"])

    assert "/readyz" in probe, probe
    assert "/health" not in probe, probe
    assert healthcheck["start_period"] == "30s"
    assert healthcheck["interval"] == "10s"
    assert healthcheck["timeout"] == "5s"
    assert healthcheck["retries"] == 10


def test_compose_env_wiring_matches_the_d005_secret_split():
    """Decision D-005, executed (PR #71 review): the evaluator worker REQUIRES
    VERIFICATION_SECRET and carries NO JWT_SECRET (no auth root in a process
    with no HTTP surface); the staff-api signs with its OWN root
    (JWT_SECRET_STAFF) plus VERIFICATION_SECRET for audit/receipt material and
    receives NO plain JWT_SECRET; the participant api receives
    VERIFICATION_SECRET (it mints submission receipts and writes audit
    entries) but never the staff root or a GT DSN. Required-variable form
    everywhere so a verbatim production deploy fails at `docker compose
    config`, not at runtime."""
    services = _compose_services()
    api_env = services["api"]["environment"]
    staff_env = services["staff-api"]["environment"]
    worker_env = services["worker"]["environment"]

    # Worker: the D-005 core assertion — no JWT root, verification root required.
    assert "JWT_SECRET" not in worker_env, "compose worker: the evaluator must not carry JWT_SECRET (decision D-005)"
    assert "JWT_SECRET_STAFF" not in worker_env
    assert str(worker_env["VERIFICATION_SECRET"]).startswith("${VERIFICATION_SECRET:?"), worker_env[
        "VERIFICATION_SECRET"
    ]

    # Staff: signs with its own root, writes audit/receipt material, no JWT root.
    assert "JWT_SECRET" not in staff_env, (
        "compose staff-api: the staff process must not receive the participant JWT root"
    )
    assert str(staff_env["JWT_SECRET_STAFF"]).startswith("${JWT_SECRET_STAFF:?"), staff_env["JWT_SECRET_STAFF"]
    assert str(staff_env["VERIFICATION_SECRET"]).startswith("${VERIFICATION_SECRET:?")

    # Participant api: verification root yes; staff root and GT DSN never
    # (the participant app fails closed on GT-flavored env by design).
    assert "JWT_SECRET_STAFF" not in api_env
    assert "DATABASE_URL_GT" not in api_env
    assert str(api_env["VERIFICATION_SECRET"]).startswith("${VERIFICATION_SECRET:?")
