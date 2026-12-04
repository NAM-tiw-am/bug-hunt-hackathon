#!/usr/bin/env python3
"""Evaluator worker entry point (REM-002 Wave 3 — a REAL process now).

The durable job loop (``worker.run_loop``) is unchanged; what changed with
Wave 3 is the IDENTITY this process boots with, built from its own settings
(``app.config_evaluator.EvaluatorSettings``):

- ``DATABASE_URL_APP`` must point at the ``evaluator_app`` role (SELECT on
  every app table + INSERT/UPDATE on the traced worker write set only — see
  docs/implementation/REM-002/DB_ROLE_MATRIX.md). The app engine is rebound
  explicitly via ``app.db.init_app_engine`` so the process never runs on the
  import-time ``app_api`` default.
- ``DATABASE_URL_GT`` must point at the ``gt_reader`` role (SELECT on
  gt_bugs/gt_aliases/gt_locations/gt_flags ONLY — the evaluator can read the
  answer key but never write or alter it).

The worker carries ``VERIFICATION_SECRET`` (owner decision D-005, resolved):
the deadline auto-submit and fenced workspace-submit paths mint verifiable
receipt codes, flag hashes and audit-chain links, and those key families
derive from the VERIFICATION chain — no longer from the API's shared JWT
root. The worker therefore does NOT receive ``JWT_SECRET`` at all (per-portal
JWT signing, PR-71 review F2, is API-plane business); it refuses to boot
without verification material so a misconfigured deployment fails at start
instead of minting unverifiable receipts per job.

Both DSNs are validated for production (dev-only credential sentinels) and
the process fails fast when either is missing: an evaluator without GT access
or without its own app identity must not boot at all, and the failure names
the variable (never its value). The legacy combined entrypoint
(``python worker.py``) keeps working unchanged until Wave 4 retires it.

Both engines are PROBED at boot (``SELECT 1``): a wrong password or an
unreachable database exits the process immediately with a named-variable
diagnostic instead of failing per job forever while looking "up" to the
supervisor (REM-002 review M-2).

Run with:  python evaluator_worker.py   (Wave 4 wires compose/systemd here)
"""

from __future__ import annotations

import logging
import os
import sys

# D-005 (resolved): declare the process identity BEFORE any app import so the
# shared config's production gates know which secrets THIS process consumes.
# The evaluator's keyed outputs (receipt codes, flag hashes, audit-chain
# links, execution receipts) derive from VERIFICATION_SECRET, not the JWT
# root, so the worker neither carries nor is gated on JWT_SECRET in
# production (config.PROCESS_MARKER_ENV / EVALUATOR_PROCESS).
# Stack review P1 (PR #128): the process marker is a SECURITY input, not an
# operator knob. The former "setdefault: an explicit operator/test override
# always wins" behavior was exactly the vulnerability — an operator-set
# marker must never decide this process's secret contract (a foreign value
# either borrows another process's exemptions or imposes a foreign floor on
# this worker), so the identity is pinned here and a marker naming a
# different process refuses the boot.
if "app.config" not in sys.modules:
    # Identity-defining import: in every real deployment this module is the
    # FIRST project import of its own process (python evaluator_worker.py), so
    # the shared config's production secret floors are decided HERE. A marker
    # naming a different process is operator misconfiguration (or an attempt
    # to borrow that process's secret exemptions); refuse to boot before any
    # heavy import so the refusal is fast and dependency-free. The literals
    # mirror config.PROCESS_MARKER_ENV / EVALUATOR_PROCESS; they are spelled
    # out here because this check must run BEFORE `from app import db` (the
    # config gates read the marker at import time, so config cannot be the
    # source of its own identity).
    _marker = os.environ.get("BUGHUNT_PROCESS")
    if _marker is not None and _marker != "evaluator":
        raise RuntimeError(
            f"BUGHUNT_PROCESS is set to {_marker!r} but this process is the "
            f"EVALUATOR worker; the process identity selects which production "
            f"secret floors apply and must not be overridden. Unset BUGHUNT_PROCESS "
            f"(or set it to 'evaluator') to boot this process."
        )
    os.environ["BUGHUNT_PROCESS"] = "evaluator"
# else: an in-process test imported another app module first; the shared
# config validation already ran under that identity and cannot be re-run,
# so this import must not re-declare one. Subprocess-based tests spawn each
# app in its own process (marker scrubbed), exactly like production services
# (tests/test_process_identity.py, tests/test_gt_isolation.py::_run_isolated).

from app import db
from app.config import settings as shared_settings
from app.config import validate_app_dsn_for_production, validate_gt_dsn_for_production
from app.config_evaluator import get_evaluator_settings
from app.db_gt import get_gt_engine, init_gt_engine
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s evaluator-worker %(message)s")
log = logging.getLogger("evaluator-worker")

PROCESS_NAME = "bughunt-evaluator"


def _probe_engine(engine, *, label: str, env_var: str) -> None:
    """REM-002 review M-2: prove a freshly built engine can actually connect.

    ``create_engine`` is lazy, so a wrong password or an unreachable host
    would otherwise surface as a per-job failure with the process looking
    "up" to the supervisor (Restart=on-failure never engages). One ``SELECT 1``
    per engine turns that into a boot-time SystemExit that names the
    variable (never the value), matching the fail-fast contract of the DSN
    validation above.
    """
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise SystemExit(
            f"Refusing to start the evaluator worker: the {label} engine could not connect "
            f"(check {env_var}); the boot probe failed with: {exc.__class__.__name__}"
        ) from exc


def main() -> None:
    """Boot the evaluator worker on its own least-privilege identities."""
    settings = get_evaluator_settings()
    # D-005 (resolved): the worker's keyed outputs (receipt codes, flag
    # hashes, audit-chain links, execution receipts) derive from the
    # VERIFICATION chain, so the worker requires VERIFICATION_SECRET instead
    # of JWT_SECRET. Fail fast with the variable NAME in the message (never
    # the value): without verification material every receipt the worker
    # mints would be unverifiable by the API, which is a silent scoring
    # integrity outage, not a crash the supervisor can restart on.
    if not shared_settings.verification_secret:
        raise SystemExit(
            "VERIFICATION_SECRET is not configured: the evaluator worker mints receipt codes, "
            "flag hashes and audit-chain links from the verification key chain (owner decision "
            "D-005), not from the JWT root. Set VERIFICATION_SECRET (a unique random secret of "
            "at least 32 bytes, e.g. `openssl rand -base64 48`) so worker-minted values verify "
            "against the API; JWT_SECRET is no longer part of this process's requirements"
        )
    # Fail fast with the variable NAME in the message (never the value):
    # without its own app identity the process would silently run as the
    # import-time app_api default, which is exactly the over-privilege this
    # split removes (spec section 4.6).
    app_url = settings.database_url_app
    if not app_url:
        raise SystemExit(
            "DATABASE_URL_APP is not configured: the evaluator worker must boot with its own "
            "evaluator_app identity (REM-002 Wave 3: no ambient app_api fallback; bind the app "
            "engine explicitly via DATABASE_URL_APP)"
        )
    # Same fail-fast contract as the GT side (worker.py since Wave 1): without
    # a GT URL there is no way to evaluate anything.
    gt_url = settings.database_url_gt
    if not gt_url:
        raise SystemExit(
            "DATABASE_URL_GT is not configured: the evaluator worker cannot read ground truth "
            "(REM-002: the gt engine is initialized explicitly per process; there is no ambient default)"
        )
    gt_violations = validate_gt_dsn_for_production(gt_url, process_name=PROCESS_NAME)
    if gt_violations:
        raise SystemExit(
            "Refusing to start the evaluator worker with an insecure GT configuration: " + "; ".join(gt_violations)
        )
    # W23-R1-a MAJOR M1: identity PINNING. A wrong-but-present DSN (e.g. the
    # broad app_api or gt_admin credentials) must not boot silently — the
    # evaluator process is only ever evaluator_app + gt_reader (spec section
    # 4.6: least privilege, derived from the actual SQL, proven by the grant
    # tests). Names only, never values, in the error.
    app_violations = validate_app_dsn_for_production(app_url, process_name=PROCESS_NAME)
    if app_violations:
        raise SystemExit(
            "Refusing to start the evaluator worker with an insecure app configuration: " + "; ".join(app_violations)
        )
    from app.config import _dsn_role, dsn_has_identity_override

    if dsn_has_identity_override(app_url) or dsn_has_identity_override(gt_url):
        raise SystemExit(
            "Evaluator identity pinning failed: a user=/username= query parameter would override "
            "the connect role (W23-R2-a M1); configure the DSN role in the userinfo, not the query"
        )
    _expected = {"app": "evaluator_app", "gt": "gt_reader"}
    _actual = {"app": _dsn_role(app_url), "gt": _dsn_role(gt_url)}
    _wrong = [side for side, role in _expected.items() if _actual[side] != role]
    if _wrong:
        raise SystemExit(
            "Evaluator identity pinning failed: "
            + "; ".join(
                f"{side} DSN must use the {role} role (got {_actual[side] or 'an unparseable DSN'})"
                for side, role in _expected.items()
                if side in _wrong
            )
        )
    # Both engines are initialized BEFORE the loop so a bad credential fails
    # at boot, not per job. init_app_engine rebinds the module-global app
    # engine/sessionmaker (idempotent, first init wins); run_loop reads it at
    # call time, so the leader advisory lock also connects as evaluator_app.
    db.init_app_engine(app_url, PROCESS_NAME)
    init_gt_engine(gt_url, PROCESS_NAME)
    # REM-002 review M-2: engine creation alone proves nothing (lazy connect);
    # probe both so a wrong password fails the BOOT, not every job. Without
    # this, a rotated-password typo in the env file leaves a process that
    # crash-loops per job while systemd considers it running.
    _probe_engine(db.app_engine, label="app (evaluator_app)", env_var="DATABASE_URL_APP")
    _probe_engine(get_gt_engine(), label="gt (gt_reader)", env_var="DATABASE_URL_GT")
    log.info(
        "evaluator worker booting on split identities (app role: %s, gt role: %s)",
        db.app_engine.url.username,
        get_gt_engine().url.username,
    )
    # Imported late: worker.run_loop registers every job handler module and
    # runs the durable loop with the exact same semantics as worker.main().
    import worker

    worker.run_loop()


if __name__ == "__main__":
    main()
