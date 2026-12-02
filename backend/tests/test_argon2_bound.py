"""The Argon2 concurrency bound promised by security.py (audit Bug 3).

verify_password/hash_password must hold a process-global bounded semaphore
around the Argon2 work, so a burst of logins cannot run an unbounded number
of 64 MiB verifications at once inside one process.
"""

from __future__ import annotations

import threading
import time

from app import security
from app.config import settings
from argon2 import PasswordHasher


class _CountingHasher:
    """Delegates to a real PasswordHasher while recording hash/verify concurrency."""

    def __init__(self, delay_s: float) -> None:
        self._real = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_cost,
            parallelism=settings.argon2_parallelism,
        )
        self._delay_s = delay_s
        self._lock = threading.Lock()
        self.verify_samples: list[int] = []
        self.hash_samples: list[int] = []
        self._verify_in_flight = 0
        self._hash_in_flight = 0

    def hash(self, password: str) -> str:
        with self._lock:
            self._hash_in_flight += 1
            self.hash_samples.append(self._hash_in_flight)
        time.sleep(self._delay_s)
        try:
            return self._real.hash(password)
        finally:
            with self._lock:
                self._hash_in_flight -= 1

    def verify(self, encoded_hash: str, password: str) -> bool:
        with self._lock:
            self._verify_in_flight += 1
            self.verify_samples.append(self._verify_in_flight)
        time.sleep(self._delay_s)
        try:
            return self._real.verify(encoded_hash, password)
        finally:
            with self._lock:
                self._verify_in_flight -= 1


def _install_counting_hasher(monkeypatch, delay_s: float) -> _CountingHasher:
    counter = _CountingHasher(delay_s)
    monkeypatch.setattr(security, "_ph", counter)
    return counter


def test_verify_password_is_bounded_by_semaphore(monkeypatch):
    counter = _install_counting_hasher(monkeypatch, delay_s=0.03)
    password_hash = security._ph.hash("concurrency-probe")
    limit = int(settings.argon2_max_concurrent)

    threads = [
        threading.Thread(target=security.verify_password, args=("concurrency-probe", password_hash))
        for _ in range(limit * 3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()

    assert len(counter.verify_samples) == limit * 3
    assert max(counter.verify_samples) <= limit, (
        f"saw {max(counter.verify_samples)} concurrent verifications, bound is {limit}"
    )
    assert max(counter.verify_samples) > 1, "bound never allowed parallel work; the semaphore may be over-locked"


def test_hash_password_is_bounded_by_semaphore(monkeypatch):
    counter = _install_counting_hasher(monkeypatch, delay_s=0.03)
    limit = int(settings.argon2_max_concurrent)

    threads = [threading.Thread(target=security.hash_password, args=(f"pw-{i}",)) for i in range(limit * 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive()

    assert len(counter.hash_samples) == limit * 2
    assert max(counter.hash_samples) <= limit, f"saw {max(counter.hash_samples)} concurrent hashes, bound is {limit}"


def test_verify_password_still_rejects_wrong_password(monkeypatch):
    _install_counting_hasher(monkeypatch, delay_s=0.0)
    password_hash = security._ph.hash("right-password")

    assert security.verify_password("right-password", password_hash) is True
    assert security.verify_password("wrong-password", password_hash) is False
    # unknown-account path: dummy hash, always false
    assert security.verify_password("right-password", None) is False
