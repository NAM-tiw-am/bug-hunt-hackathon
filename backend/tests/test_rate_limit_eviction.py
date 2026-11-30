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
    monkeypatch.setattr(deps, "_BUCKET_KEY_TTL_S", 10.0)

    deps.rate_limit("stale", limit=2, window_s=5)
    clock.now = 111.0
    deps.rate_limit("fresh", limit=2, window_s=5)

    assert "stale" not in deps._bucket
    assert "fresh" in deps._bucket


def test_active_keys_survive_eviction_sweep(_clear_rate_limits, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(deps, "_BUCKET_KEY_TTL_S", 10.0)

    deps.rate_limit("active", limit=3, window_s=5)
    clock.now = 109.0
    deps.rate_limit("active", limit=3, window_s=5)
    clock.now = 111.0
    deps.rate_limit("other", limit=3, window_s=5)

    assert deps._bucket["active"][0] == [109.0]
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
    assert deps._bucket["key-0"][0] == [100.0, 100.0]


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


def test_expired_keys_release_capacity(_clear_rate_limits, monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(deps.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(deps, "_BUCKET_KEY_TTL_S", 10.0)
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
    assert len(deps._bucket["concurrent"][0]) == 5
