"""REM-036: audited runtime feature flags (operator kill switches).

Design (finding step 1 and 2):
- ``app.feature_flags`` is a small typed table (migration 0014) holding the
  runtime overlay: flag name, enabled value, operator reason, actor, change
  time and optional expiry. Writes happen only through the admin + step-up
  endpoint in ``routers/admin.py`` and every write is audited.
- ``FLAG_CATALOG`` is a strict allow-list. It maps each flag to the Settings
  field that acts as its fail-closed ceiling (or None for functional flows
  whose ceiling is the enabled boot default). A runtime flip can therefore
  only ever DISABLE a capability: the effective value is
  ``overlay AND env_ceiling``, so no flag can grant a permission that the
  boot configuration denies, and no flag can expose ground truth.
- Propagation: API processes read the table with a short 5-second per-process
  cache (``_CACHE_TTL_S``); the worker reads it once per scan cycle. A flip is
  visible to the API within 5 seconds and to the worker on its next cycle.
  This is deliberately cache-based rather than event-based: the kill switch
  must degrade to "still disabled" if the cache cannot refresh.
- The runtime overlay is the emergency OFF path only. Permanent configuration
  stays in the environment (fail-closed boot defaults); flipping a flag back
  on can never exceed the environment ceiling.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from sqlalchemy import text

from .config import settings
from .db import app_session

logger = logging.getLogger(__name__)

# name -> (Settings attribute acting as the fail-closed ceiling, description)
FLAG_CATALOG: dict[str, tuple[str | None, str]] = {
    "flag_runner_enabled": ("runner_enabled", "Functional test runner (platform runner)"),
    "flag_ai_assessment_enabled": ("ai_assessment_enabled", "AI-assisted assessment"),
    "flag_auto_submit_enabled": (None, "Automatic submission of expired levels"),
    "flag_submissions_enabled": (None, "Participant submission intake"),
    "flag_disputes_enabled": (None, "Dispute creation"),
    "flag_hidden_tests_enabled": (None, "Hidden functional test execution"),
    # v3.6 spec 6.5: post-event compaction is a gated operator action; the
    # environment ceiling (workspace_compaction_enabled) is False by default,
    # so the compactor can never run on the required 6 December path.
    "flag_workspace_compaction_enabled": ("workspace_compaction_enabled", "Post-event workspace revision compaction"),
    # v3.6 spec 10-13: execution plane gates. Every ceiling defaults False
    # (fail closed): the isolated fallback path is enabled per gate by the
    # organizer, and the laptop tier (O18) / interactive terminal (O9) stay
    # dormant until their own gates pass.
    "flag_execution_enabled": ("execution_enabled", "Isolated execution control plane (fallback runner + judging)"),
    "flag_advisory_judging_enabled": ("advisory_judging_enabled", "External advisory judging (§12.9, advisory only)"),
    "flag_laptop_tier_enabled": ("laptop_tier_enabled", "Elastic gaming-laptop execution tier (O18)"),
    "flag_interactive_terminal_enabled": ("interactive_terminal_enabled", "Interactive terminal (O9, deferred)"),
}

_CACHE_TTL_S = 5.0
_cache: dict[str, tuple[float, bool]] = {}


def _ceiling(name: str) -> bool:
    """The fail-closed boot ceiling for a flag (True means the env allows it)."""
    env_attr = FLAG_CATALOG[name][0]
    if env_attr is None:
        return True
    return bool(getattr(settings, env_attr, False))


def invalidate_cache() -> None:
    """Drop the per-process cache (called after a local flip)."""
    _cache.clear()


def _overlay(name: str) -> bool:
    """Read the runtime overlay row for a flag (default: enabled)."""
    hit = _cache.get(name)
    now = time.monotonic()
    if hit is not None and now - hit[0] < _CACHE_TTL_S:
        return hit[1]
    try:
        with app_session() as s:
            row = s.execute(
                text("SELECT enabled, expires_at FROM app.feature_flags WHERE name = :n"),
                {"n": name},
            ).first()
    except Exception as exc:  # noqa: BLE001 - a kill switch must fail closed, never crash the caller
        # Fail closed, but never silently: a missing feature_flags table (a
        # deploy that started before migration 0014) or a transient DB error
        # otherwise looks exactly like an operator flip, and every gated
        # request would 503 with no signal. The warning is rate-limited by
        # the 5-second cache: one line per flag per TTL window at most.
        logger.warning(
            "feature flag %s unreadable (%s); failing closed (disabled)",
            name,
            type(exc).__name__,
        )
        enabled = False
    else:
        enabled = True
        if row is not None:
            enabled = bool(row[0])
            expires_at = row[1]
            if expires_at is not None and expires_at <= datetime.now(UTC):
                # An expired emergency switch reverts to the fail-closed boot default.
                enabled = True
    _cache[name] = (now, enabled)
    return enabled


def is_enabled(name: str) -> bool:
    """Effective value: runtime overlay AND the fail-closed env ceiling."""
    if name not in FLAG_CATALOG:
        raise KeyError(f"unknown feature flag: {name}")
    if not _overlay(name):
        return False
    return _ceiling(name)


def set_flag(name: str, enabled: bool, reason: str, actor_id: str) -> None:
    """Upsert the runtime overlay row. Caller is responsible for audit + auth."""
    if name not in FLAG_CATALOG:
        raise KeyError(f"unknown feature flag: {name}")
    if enabled and not _ceiling(name):
        # Locked flag: the boot configuration denies this capability, so a
        # runtime flip may not grant it.
        raise PermissionError(f"flag {name} is locked by the boot configuration")
    # A manual flip clears any expiry: an emergency OFF window must never
    # silently re-enable the capability when the leftover expiry passes.
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.feature_flags (name, enabled, reason, changed_by, expires_at) "
                "VALUES (:n, :e, :r, CAST(:a AS uuid), NULL) "
                "ON CONFLICT (name) DO UPDATE SET enabled = EXCLUDED.enabled, "
                "reason = EXCLUDED.reason, changed_by = EXCLUDED.changed_by, "
                "changed_at = now(), expires_at = NULL"
            ),
            {"n": name, "e": enabled, "r": reason, "a": actor_id},
        )
    invalidate_cache()


def status() -> list[dict]:
    """Operator view of every flag: raw overlay, ceiling and effective value."""
    with app_session() as s:
        rows = s.execute(text("SELECT name, enabled, reason, changed_at, expires_at FROM app.feature_flags")).mappings()
        overlay = {r["name"]: r for r in rows}
    out: list[dict] = []
    for name, (env_attr, description) in FLAG_CATALOG.items():
        row = overlay.get(name)
        out.append(
            {
                "name": name,
                "description": description,
                "overlay_enabled": bool(row["enabled"]) if row is not None else None,
                "ceiling_enabled": _ceiling(name),
                "effective_enabled": is_enabled(name),
                "reason": row["reason"] if row is not None else None,
                "changed_at": row["changed_at"].isoformat() if row is not None and row["changed_at"] else None,
                "ceiling_setting": env_attr,
            }
        )
    return out
