"""Evaluator worker process settings (REM-002 Wave 1; Wave 3 adds the app DSN).

The evaluator worker is a separate process whose GT access is READ-ONLY
(scoring reads gt_bugs/gt_aliases/gt_locations/gt_flags; no GT writes
anywhere in evaluator code — WAVE0_RECON §3). Its DSNs are intentionally a
distinct settings object from the staff authoring one: the GT DSN is bound to
the ``gt_reader`` role and the app DSN to ``evaluator_app`` (Wave 3). Both
default to EMPTY: the evaluator entrypoint refuses to start without them, so
a misconfigured deployment fails fast instead of silently falling back to an
ambient participant/staff credential. Importing this module in the
participant process is a startup violation; importing it in the worker is the
required wiring.

The default env names stay ``DATABASE_URL_APP`` / ``DATABASE_URL_GT``
(WAVE_PLAN §3.3): the process boundary, not the variable name, separates the
evaluator's credentials from the participant and staff ones.
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class EvaluatorSettings(BaseSettings):
    """Process-specific settings for the evaluator worker."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # App-schema worker DSN (evaluator_app role, Wave 3: SELECT all + the
    # traced write set only). Empty means the worker cannot run any handler
    # and refuses to start.
    database_url_app: str = ""

    # GT reader DSN (gt_reader role: SELECT on gt_bugs/gt_aliases/gt_locations/
    # gt_flags only). Empty means the worker cannot read ground truth and
    # refuses to start.
    database_url_gt: str = ""


def get_evaluator_settings(database_url_gt: str | None = None) -> EvaluatorSettings:
    """Build evaluator settings; an explicit param ALWAYS wins over the env."""
    if database_url_gt is not None:
        return EvaluatorSettings(database_url_gt=database_url_gt)
    return EvaluatorSettings()
