"""Process-identity pin regression tests (stack review P1, PR #128).

THE ATTACK THESE TESTS PIN OUT
------------------------------
``config._validate_production_jwt_secret`` scopes the production JWT_SECRET
floor by the process marker: ``BUGHUNT_PROCESS`` in ("evaluator", "staff")
exempts a process from the participant JWT_SECRET length/placeholder rule
(PR-71 review F2 / D-005 — the staff and evaluator processes legitimately
run without the participant JWT root). Until this fix, every entrypoint
declared its marker with ``os.environ.setdefault("BUGHUNT_PROCESS", ...)``
BEFORE importing ``app.config``, and setdefault never overwrites: an
operator-set ``BUGHUNT_PROCESS=staff`` (or ``evaluator``) on the PUBLIC
participant service was silently honored, so the participant api booted with
the participant JWT_SECRET floor DISABLED while still signing participant
tokens with JWT_SECRET. A weak or dev-default JWT_SECRET then sailed through
the exact production gate that exists to refuse it.

The fix (see app/participant_app.py, app/staff_app.py, evaluator_worker.py):
each entrypoint refuses a marker naming a DIFFERENT process before any heavy
import, and pins its own identity otherwise.

WHY SUBPROCESSES
----------------
Each entrypoint is spawned in its own interpreter — exactly like the
production services (``uvicorn app.participant_app:app``,
``uvicorn app.staff_app:app``, ``python evaluator_worker.py``) — with the
marker controlled explicitly per test. The in-process pytest suite cannot
exercise the strict path: it imports several app modules in ONE interpreter
(conftest._gateway_app builds both apps), so after the first app import the
later entrypoints deliberately take the documented in-process leniency
branch and never re-declare an identity (see the entrypoint comments).

Every child environment is built from ``os.environ`` MINUS BUGHUNT_PROCESS
(and minus the GT/admin variables the participant process refuses at
startup, mirroring the conftest module-level scrub, so a developer shell
cannot leak them into the child), then re-set per test.

DEPENDENCY NOTE: the identity-refusal cases need NO backend dependencies by
design — the RuntimeError fires before the fastapi/config imports (that
ordering is itself part of the fix: a subprocess rejection must be fast and
dependency-free). The secret-floor controls reach ``app.config`` and
therefore need the CI dependency set.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest

BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent

# Child snippets. The print only runs when the import survives the identity
# check, which is exactly what the happy-path control asserts.
IMPORT_PARTICIPANT = "import app.participant_app; print('boot ok')"
IMPORT_STAFF = "import app.staff_app; print('boot ok')"
IMPORT_EVALUATOR = "import evaluator_worker; print('boot ok')"

# The refusal phrase shared by all three entrypoints; asserting on it (not
# just on "BUGHUNT_PROCESS") pins that the child died at the identity pin,
# not at some later boot gate that happens to mention the variable.
REFUSAL_PHRASE = "must not be overridden"

# Scrubbed from every child environment: the marker (always re-set
# explicitly by the caller) plus the GT/admin names conftest removes from
# the pytest process (the participant app's fail-closed startup rejects
# them, and no child here needs them).
_SCRUBBED_ENV_NAMES = frozenset(
    {
        "BUGHUNT_PROCESS",  # config.PROCESS_MARKER_ENV
        "DATABASE_URL_GT",
        "DATABASE_URL_ADMIN",
        "EVALUATOR_SPLIT",
    }
)


def _child_env(marker: str | None, **overrides: str) -> dict[str, str]:
    """Deterministic child env: parent env minus the scrubbed names, then the
    explicit per-test values (the marker when one is being tested, plus any
    secret/environment overrides)."""
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV_NAMES}
    if marker is not None:
        env["BUGHUNT_PROCESS"] = marker
    env.update(overrides)
    return env


def _run_entrypoint(code: str, marker: str | None, **overrides: str) -> subprocess.CompletedProcess[str]:
    """Import one entrypoint in a fresh interpreter from the backend dir."""
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR),
        env=_child_env(marker, **overrides),
        capture_output=True,
        text=True,
        timeout=60,
    )


# A long, non-placeholder verification root so the secret-floor controls
# isolate exactly ONE violation (JWT_SECRET); the same spelling discipline as
# tests/test_config.py ("prod-random-..."), never a dev/test sentinel.
_CONTROL_VERIFICATION_SECRET = "prod-control-verification-secret-" + "d" * 40


@pytest.mark.parametrize("marker", ["staff", "evaluator", "supervisor", ""])
def test_participant_app_refuses_foreign_process_marker(marker):
    """Stack review P1: BUGHUNT_PROCESS=staff/evaluator (or any unexpected
    value, including the empty string) must not boot the PUBLIC participant
    api — pre-fix, the staff/evaluator spellings silently disabled the
    participant JWT_SECRET production floor (verified against the pre-fix
    tree: that exact environment printed "boot ok")."""
    result = _run_entrypoint(IMPORT_PARTICIPANT, marker=marker)
    assert result.returncode != 0, (marker, result.stdout, result.stderr)
    assert "BUGHUNT_PROCESS" in result.stderr, (marker, result.stderr)
    assert "PARTICIPANT api" in result.stderr, (marker, result.stderr)
    assert REFUSAL_PHRASE in result.stderr, (marker, result.stderr)


@pytest.mark.parametrize("marker", ["participant", "evaluator", "supervisor"])
def test_staff_app_refuses_foreign_process_marker(marker):
    """The same refusal on the staff api: a foreign marker (e.g. participant)
    must not decide the staff process's secret contract either."""
    result = _run_entrypoint(IMPORT_STAFF, marker=marker)
    assert result.returncode != 0, (marker, result.stdout, result.stderr)
    assert "BUGHUNT_PROCESS" in result.stderr, (marker, result.stderr)
    assert "STAFF api" in result.stderr, (marker, result.stderr)
    assert REFUSAL_PHRASE in result.stderr, (marker, result.stderr)


@pytest.mark.parametrize("marker", ["staff", "participant", "supervisor"])
def test_evaluator_worker_refuses_foreign_process_marker(marker):
    """The same refusal on the evaluator worker entrypoint."""
    result = _run_entrypoint(IMPORT_EVALUATOR, marker=marker)
    assert result.returncode != 0, (marker, result.stdout, result.stderr)
    assert "BUGHUNT_PROCESS" in result.stderr, (marker, result.stderr)
    assert "EVALUATOR worker" in result.stderr, (marker, result.stderr)
    assert REFUSAL_PHRASE in result.stderr, (marker, result.stderr)


def test_staff_marker_cannot_borrow_the_participant_secret_floor():
    """Bypass-proof control for the P1: with ENVIRONMENT=production, a short
    JWT_SECRET and a VALID verification root, the pre-fix code imported the
    participant app cleanly when BUGHUNT_PROCESS=staff (the marker borrowed
    the staff process's JWT_SECRET exemption). Post-fix the same environment
    must die at the identity pin — before the config gates are even reached,
    which is what the JWT_SECRET-message-absent assertion pins."""
    result = _run_entrypoint(
        IMPORT_PARTICIPANT,
        marker="staff",
        ENVIRONMENT="production",
        JWT_SECRET="short",
        VERIFICATION_SECRET=_CONTROL_VERIFICATION_SECRET,
    )
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert "PARTICIPANT api" in result.stderr and REFUSAL_PHRASE in result.stderr, result.stderr
    # The identity refusal fired BEFORE the config secret floors: the boot
    # must not have died at (or even reached) the JWT_SECRET validation.
    assert "JWT_SECRET configuration is invalid" not in result.stderr, result.stderr


def test_participant_secret_floor_stays_enforced_under_correct_identity():
    """Floor control (proves the fix did not simply disable the gate): with
    the marker unset — the participant app self-pins its own identity — a
    production boot with a short JWT_SECRET still dies at the config.py
    validation with the JWT_SECRET message, not at the identity pin."""
    result = _run_entrypoint(
        IMPORT_PARTICIPANT,
        marker=None,
        ENVIRONMENT="production",
        JWT_SECRET="short",
        VERIFICATION_SECRET=_CONTROL_VERIFICATION_SECRET,
    )
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert "JWT_SECRET configuration is invalid for production" in result.stderr, result.stderr
    # The identity check passed (the participant process accepted its own
    # identity) and the boot proceeded to the config validation.
    assert REFUSAL_PHRASE not in result.stderr, result.stderr


@pytest.mark.parametrize(
    ("code", "marker"),
    [
        (IMPORT_PARTICIPANT, "participant"),
        (IMPORT_STAFF, "staff"),
        (IMPORT_EVALUATOR, "evaluator"),
    ],
    ids=["participant-api", "staff-api", "evaluator-worker"],
)
def test_own_identity_marker_is_not_refused(code, marker):
    """Happy-path control: a marker naming the process's OWN identity is the
    documented operator spelling and must never trigger the refusal — the
    boot proceeds through the FULL module import (this needs the backend
    dependency set, like the secret-floor controls; the participant variant
    also runs in CI via tests/test_gt_isolation.py::_run_isolated)."""
    result = _run_entrypoint(code, marker=marker)
    assert REFUSAL_PHRASE not in result.stderr, (marker, result.stdout, result.stderr)
    assert result.returncode == 0, (marker, result.stdout, result.stderr)
    assert "boot ok" in result.stdout, (marker, result.stdout, result.stderr)
