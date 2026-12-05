"""DEVELOPMENT-ONLY fault injection for the v3.6 durability harness (§17.2/§20).

This module exists solely for ``durability_kill.py`` (Section 20) and the
commit-boundary kill tests. It is NOT part of the event path and MUST remain
impossible to enable outside development: the endpoint refuses every request
unless ``settings.allow_fault_injection`` is True AND
``settings.environment != "production"`` (403 otherwise, default OFF).

Contract shared with the durability-harness agent:

    POST /v1/testing/faults   body: {"point": ..., "workspace_id": ...}

    point = "post_commit"        -> fires AFTER the workspace DB commit, BEFORE
                                    the receipt is sent; process ends os._exit(70)
    point = "before_commit"      -> fires BEFORE the DB commit; process ends os._exit(70)
    point = "replay_conflict"    -> the next accept_change raises IDEMPOTENCY_CONFLICT
    point = "revision_conflict"  -> the next accept_change raises REVISION_CONFLICT
    point = "compaction_boundary"-> fires inside the compaction transaction
                                    before its commit; process ends os._exit(70)

Every fault is ONE-SHOT: it disarms when it fires. Kills terminate the whole
API process on purpose - the harness restarts it and replays from committed
state (§16: committed prefix recovers; retries obtain original receipts).
"""

from __future__ import annotations

import os
import threading

from .config import is_production, settings
from .errors import ApiError

FAULT_POINTS = (
    "post_commit",
    "before_commit",
    "replay_conflict",
    "revision_conflict",
    "compaction_boundary",
)

_FAULT_EXIT_CODE = 70

_armed: dict[tuple[str, str], bool] = {}
_armed_lock = threading.Lock()


def fault_injection_allowed() -> bool:
    """Fail-closed gate: dev environments only, and only when explicitly on."""
    # REM-002 review M-12: normalized production check — a capitalized
    # ENVIRONMENT must not silently allow fault injection in production.
    return bool(settings.allow_fault_injection) and not is_production()


def arm_fault(point: str, workspace_id: str) -> None:
    """Arm a one-shot fault. The router enforces the gate before calling this."""
    if point not in FAULT_POINTS:
        raise ApiError("VALIDATION_ERROR", details={"point": f"Unknown fault point; expected one of {FAULT_POINTS}."})
    with _armed_lock:
        _armed[(point, str(workspace_id))] = True


def maybe_fault(point: str, workspace_id: str) -> None:
    """Fire the armed one-shot fault for this boundary, if any.

    - kill points terminate the process with os._exit(70) immediately;
    - conflict points raise the deterministic conflict error.
    """
    key = (point, str(workspace_id))
    with _armed_lock:
        armed = _armed.pop(key, False)
    if not armed:
        return
    if point == "replay_conflict":
        raise ApiError("IDEMPOTENCY_CONFLICT", details={"fault_point": point})
    if point == "revision_conflict":
        raise ApiError("REVISION_CONFLICT", details={"fault_point": point, "deterministic": True})
    # post_commit / before_commit / compaction_boundary: process kill at the
    # exact commit boundary (the durability harness restarts the process).
    os._exit(_FAULT_EXIT_CODE)


def disarm_all() -> None:
    with _armed_lock:
        _armed.clear()
