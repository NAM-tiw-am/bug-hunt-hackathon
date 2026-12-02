"""Bounded in-process rate limiter behavior under expiry and load."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from app import deps
from app.errors import ApiError


def test_stale_keys_are_evicted(_clear_rate_limits, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    # Shrink the widest-window bound so "stale" (11s old) is beyond every
    # window in use and must be losslessly evicted (the constant stands in
    # for "no window can count this key any more").
    monkeypatch.setattr(deps, "_MAX_WINDOW_S", 10.0)

    deps.rate_limit("stale", limit=2, window_s=5)
    clock.now = 111.0
    deps.rate_limit("fresh", limit=2, window_s=5)

    assert "stale" not in deps._bucket
    assert "fresh" in deps._bucket


def test_active_keys_survive_eviction_sweep(_clear_rate_limits, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)

    deps.rate_limit("active", limit=3, window_s=5)
    clock.now = 109.0
    deps.rate_limit("active", limit=3, window_s=5)
    clock.now = 111.0
    deps.rate_limit("other", limit=3, window_s=5)

    assert deps._bucket["active"] == [109.0]
    assert "other" in deps._bucket


def test_high_cardinality_fails_open_without_evicting_active_keys(_clear_rate_limits, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(deps, "_MAX_BUCKET_KEYS", 3)

    for index in range(3):
        deps.rate_limit(f"key-{index}", limit=2, window_s=60)

    # At the cap a brand-new key is served untracked (fail open, REM-082):
    # rejecting it would let an attacker pin the map full and lock every new
    # identity out of the platform.
    deps.rate_limit("overflow", limit=2, window_s=60)
    assert len(deps._bucket) == 3
    assert "overflow" not in deps._bucket

    # Tracked keys keep their limits while the map stays full.
    deps.rate_limit("key-0", limit=2, window_s=60)
    with pytest.raises(ApiError):
        deps.rate_limit("key-0", limit=2, window_s=60)
    assert deps._bucket["key-0"] == [100.0, 100.0]


def test_cap_sweeps_window_stale_keys_before_failing_open(_clear_rate_limits, monkeypatch):
    """Window-stale entries are losslessly evicted, so a full map frees up."""
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(deps, "_MAX_BUCKET_KEYS", 2)

    deps.rate_limit("first", limit=2, window_s=60)
    clock.now = 100.5
    deps.rate_limit("second", limit=2, window_s=60)
    assert len(deps._bucket) == 2

    clock.now = 100.0 + deps._MAX_WINDOW_S
    deps.rate_limit("third", limit=2, window_s=60)

    # "first" (newest hit exactly 300s old) is losslessly evicted; "second"
    # (299.5s) is still inside the widest window and survives.
    assert set(deps._bucket) == {"second", "third"}


def test_large_map_sweep_is_throttled_and_still_frees_capacity(_clear_rate_limits, monkeypatch):
    """Large maps sweep on the interval budget only; stale keys still free slots."""
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(deps, "_SWEEP_FULL_MAP_KEYS", 1)
    monkeypatch.setattr(deps, "_SWEEP_MIN_INTERVAL_S", 1000.0)
    monkeypatch.setattr(deps, "_MAX_BUCKET_KEYS", 2)

    deps.rate_limit("first", limit=2, window_s=60)
    deps.rate_limit("second", limit=2, window_s=60)
    assert set(deps._bucket) == {"first", "second"}

    # At the cap inside the throttle interval: no O(map) sweep runs and the
    # new key is served untracked (fail open) instead of being rejected.
    clock.now = 100.5
    deps.rate_limit("third", limit=2, window_s=60)
    assert set(deps._bucket) == {"first", "second"}

    # After the interval the sweep runs again and window-stale keys free up.
    clock.now = 1100.0
    deps.rate_limit("fourth", limit=2, window_s=60)
    assert set(deps._bucket) == {"fourth"}


def test_limiter_above_sixty_trips(_clear_rate_limits, monkeypatch):
    """Hits are kept up to max(limit, 60): a limit=120 limiter must trip."""
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)

    for _ in range(120):
        deps.rate_limit("wide", limit=120, window_s=60)
    assert len(deps._bucket["wide"]) == 120

    with pytest.raises(ApiError) as caught:
        deps.rate_limit("wide", limit=120, window_s=60)
    assert caught.value.code == "AUTH_RATE_LIMITED"
    assert caught.value.details["retry_after_s"] == 60


def test_expired_keys_release_capacity(_clear_rate_limits, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(deps, "_MAX_WINDOW_S", 10.0)
    monkeypatch.setattr(deps, "_MAX_BUCKET_KEYS", 2)

    deps.rate_limit("first", limit=2, window_s=5)
    deps.rate_limit("second", limit=2, window_s=5)
    clock.now = 111.0
    deps.rate_limit("third", limit=2, window_s=5)

    assert set(deps._bucket) == {"third"}


def test_concurrent_calls_never_exceed_limit(_clear_rate_limits, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    start = Barrier(12)
    outcomes = []

    def worker():
        start.wait(timeout=10)
        try:
            deps.rate_limit("concurrent", limit=5, window_s=60)
            outcomes.append("accepted")
        except ApiError:
            outcomes.append("limited")

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(worker) for _ in range(12)]
        for future in futures:
            future.result(timeout=30)

    assert outcomes.count("accepted") == 5
    assert outcomes.count("limited") == 7
    assert len(deps._bucket["concurrent"]) == 5


def test_oversized_window_warning_emitted_once(_clear_rate_limits, monkeypatch, caplog):
    """A call site passing window_s > _MAX_WINDOW_S logs exactly one warning
    (the check is idempotent under the lock); repeated calls stay silent."""
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    deps._oversized_windows.clear()

    import logging

    with caplog.at_level(logging.WARNING, logger="app.deps"):
        deps.rate_limit("wide-window", limit=2, window_s=deps._MAX_WINDOW_S + 1)
        deps.rate_limit("wide-window", limit=2, window_s=deps._MAX_WINDOW_S + 1)

    warnings = [r for r in caplog.records if "exceeds _MAX_WINDOW_S" in r.message]
    assert len(warnings) == 1
    deps._oversized_windows.clear()
