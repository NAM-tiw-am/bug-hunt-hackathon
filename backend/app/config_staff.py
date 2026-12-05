"""Staff/admin API process settings (REM-002 Wave 1).

The staff API is a separate process with its own credential boundary: it MAY
hold a GT authoring DSN (``database_url_gt``) which its lifespan passes to
``app.db_gt.init_gt_engine`` (identity-pinned to ``gt_author`` in every
environment — PR final review R1 NOTE-2). This module is imported only by
the staff app; the participant app must never import it — enforced by the
participant startup checks and the import-graph tests (the transitional
combined shim that also imported it was deleted in Wave 4).

The default env name stays ``DATABASE_URL_GT``: the PROCESS BOUNDARY, not the
variable name, separates the staff authoring credential from the evaluator's
reader credential (WAVE_PLAN §3.3). The participant process forbids the name
entirely, so a shared environment cannot smuggle it in.

PR #71 review finding (staff GT readiness): in PRODUCTION the GT DSN is not
optional. The staff process is the platform's only GT-authoring surface —
:func:`validate_staff_production_settings` fails a production boot closed when
``database_url_gt`` is empty, so the misconfiguration surfaces at deploy time
instead of as 500s on every GT route mid-event while ``/readyz`` stays green.
Development/test boots without GT stay legal (the documented dev guard: the
app constructs and GT-dependent routes raise at call time).
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

from .config import JWT_SECRET_MIN_BYTES, _secret_is_placeholder, is_production, settings


class StaffSettings(BaseSettings):
    """Process-specific settings for the staff/admin API.

    Only the GT URL lives here; every participant-safe field (CORS, limits,
    auth knobs) is shared through ``app.config.settings`` so the two apps can
    never drift on the request contract.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # GT authoring DSN — identity-pinned to the gt_author role in every
    # environment (Wave 3 + PR final review R1 NOTE-2; the legacy gt_admin
    # credential is refused at boot). Empty means "this staff process has no
    # GT access": the app still constructs and its non-GT routes work, but
    # gt-dependent routes raise at call time. Tests that need GT inject the
    # URL via the constructor, never via the env.
    database_url_gt: str = ""


def get_staff_settings(database_url_gt: str | None = None) -> StaffSettings:
    """Build staff settings; an explicit param ALWAYS wins over the env.

    Constructor injection is how tests and explicit entrypoints pass the DSN
    (``get_staff_settings(database_url_gt=GT_URL)``); operators use the
    ``DATABASE_URL_GT`` environment variable. pydantic-settings gives init
    kwargs precedence over env values, so an explicit param is authoritative.
    """
    if database_url_gt is not None:
        return StaffSettings(database_url_gt=database_url_gt)
    return StaffSettings()


def validate_staff_production_settings(staff_settings: StaffSettings) -> list[str]:
    """Fail-closed production checks for the staff process's own settings.

    Empty list = OK to boot; each entry is one violation the staff lifespan
    must refuse to start on (same contract as
    ``config.validate_production_config``). Production semantics only — in
    development an empty GT URL is the documented degraded-but-legal boot.

    PR #71 review finding: ``database_url_gt`` MUST be set in production. The
    staff API is the GT-authoring surface; a production staff boot without GT
    previously constructed "fine", logged one warning, answered ``/readyz``
    ready (readiness only checked the app DB + schema) and then failed every
    GT-authoring route at first organizer use — mid-event. That is a
    misconfiguration to refuse at boot, not a degraded mode to serve.

    Violation messages carry the variable NAME only, never the value (a DSN
    or secret must not be echoed back, even in a startup error).

    PR-71 review F2: this is also where the STAFF JWT signing root
    (JWT_SECRET_STAFF) is validated — deliberately NOT in the shared
    config validator, which runs in every process including the PUBLIC
    participant app. Requiring the staff root there would force the
    participant env file to carry it, handing the very secret the per-portal
    key separation protects to the public process. The rules mirror the
    shared ones (placeholder spellings, min length) plus the separation
    invariant: the staff root must DIFFER from the participant root, or
    every staff token would verify with participant material.
    """
    violations: list[str] = []
    if not is_production():
        return violations  # dev/test may boot without GT (routes fail at call time)
    if not staff_settings.database_url_gt:
        violations.append(
            "DATABASE_URL_GT is not configured; the staff API is the GT-authoring surface and "
            "must not run in production without it (GT-authoring routes would fail at call time "
            "while /readyz reports ready)"
        )
    staff_secret = settings.jwt_secret_staff
    if _secret_is_placeholder(staff_secret) or len(staff_secret.encode("utf-8")) < JWT_SECRET_MIN_BYTES:
        violations.append(
            "JWT_SECRET_STAFF configuration is invalid for production: it matches a known "
            "insecure default or is shorter than "
            f"{JWT_SECRET_MIN_BYTES} bytes. Set a unique random secret (e.g. "
            "`openssl rand -base64 48`) distinct from JWT_SECRET."
        )
    elif staff_secret == settings.jwt_secret:
        violations.append(
            "JWT_SECRET_STAFF must differ from JWT_SECRET in production: the per-portal key "
            "separation (PR-71 review F2) requires two independent signing roots; a shared "
            "secret makes every staff token verifiable with participant material and vice versa."
        )
    return violations
