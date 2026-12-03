"""Logic verification for the condition-based drain helpers (no live stack).

Run directly: python scripts/tests/test_drain_logic.py (backend venv has httpx).
Not collected by pytest (scripts/ is outside the test path); the backend-e2e
CI job is the live-stack gate for scripts/e2e_journey.py.

Stubs the HTTP layer for scripts/e2e_journey.py live_ops/drain_jobs
(_drain_diagnostics) and scripts/four_level_journey.py jobs_drained/
_print_dead_letters and asserts: two-poll drained streak, busy reset,
timeout -> AssertionError with expected-vs-observed diagnostics, dead-letter
gate at drain completion (absolute + baseline-relative), loud control-room
failures, quiet polling (record=False), correct status keys.
"""

import contextlib
import io
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# ---------------------------------------------------------------- e2e_journey
import e2e_journey as ej


class FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


class LiveSeqClient:
    """Returns queued /live responses, repeating the last one forever."""

    def __init__(self, seq):
        self.seq = list(seq)
        self.last = seq[-1]
        self.live_calls = 0

    def get(self, url):
        if "/live" in url:
            self.live_calls += 1
            r = self.seq.pop(0) if self.seq else self.last
            return r
        raise AssertionError("unexpected url " + url)


def _live_view(age, dead, dead_letter_jobs=None):
    payload = {
        "job_queue": {
            "oldest_queued_age_s": age,
            "dead_letters": dead,
            "dead_letter_jobs": dead_letter_jobs or [],
        },
        "review_backlog": 0,
    }
    return FakeResp(payload)


# Case 1: two consecutive drained polls (after a busy poll) -> pass.
fc = LiveSeqClient([_live_view(5, 0), _live_view(0, 0), _live_view(0, 0)])
ej.drain_jobs(fc, "ev", label="t1", timeout_s=30.0)
assert fc.live_calls == 3 and not ej.results
print("e2e case1 ok: two-poll drained streak passes; busy poll resets the streak")

# Case 2: a re-queued (claimed-but-running) poll resets the streak: one drained
# poll is not proof. drained, busy, drained, drained -> passes on the 4th.
fc = LiveSeqClient([_live_view(0, 0), _live_view(2, 0), _live_view(0, 0), _live_view(0, 0)])
ej.drain_jobs(fc, "ev", label="t2", timeout_s=30.0)
assert fc.live_calls == 4
print("e2e case2 ok: a re-queued poll resets the streak; converges after 4 polls")

# Case 3: never drained -> AssertionError with expected-vs-observed diagnostics.
fc = LiveSeqClient([_live_view(9, 0)])
ej._DEAD_BASELINE = None
try:
    ej.drain_jobs(fc, "ev", label="t3", timeout_s=0.3)
    raise AssertionError("expected AssertionError")
except AssertionError as exc:
    assert "timed out" in str(exc) and "t3" in str(exc)
    assert "oldest_queued_age_s" in str(exc) and "dead_letter_jobs=none" in str(exc)
assert len(ej.results) == 0
print("e2e case3 ok: timeout -> AssertionError with diagnostics; no check entry")

# Case 4: dead letters at drain completion -> AssertionError (absolute gate).
dead_row = {"id": "dead1234567890ab", "kind": "evaluate", "last_error": "boom happened"}
fc = LiveSeqClient(
    [
        _live_view(5, 3),
        _live_view(0, 3),
        _live_view(0, 3, dead_letter_jobs=[dead_row]),
    ]
)
try:
    ej.drain_jobs(fc, "ev", label="t4", timeout_s=30.0)
    raise AssertionError("expected AssertionError")
except AssertionError as exc:
    assert "dead letters" in str(exc)
    assert "expected: dead_letters == 0 at drain completion" in str(exc)
    assert "'dead_letters': 3" in str(exc)
    assert "evaluate dead1234 err=boom happened" in str(exc)
print("e2e case4 ok: drained-with-dead-letters fails with the dead letter row")

# Case 5: the pre-run baseline is honored (nit 16) and named in the error.
ej._DEAD_BASELINE = 3
fc = LiveSeqClient([_live_view(0, 3), _live_view(0, 3)])
ej.drain_jobs(fc, "ev", label="t5a", timeout_s=30.0)  # 3 <= baseline: clean
fc = LiveSeqClient([_live_view(0, 4), _live_view(0, 4)])
try:
    ej.drain_jobs(fc, "ev", label="t5b", timeout_s=30.0)
    raise AssertionError("expected AssertionError")
except AssertionError as exc:
    assert "beyond the pre-run baseline of 3" in str(exc)
    assert "'dead_letters': 4" in str(exc)
ej._DEAD_BASELINE = None
print("e2e case5 ok: baseline-relative gate; absolute when no baseline is set")

# Case 6: live endpoint error is swallowed by diagnostics, no crash.
fc = LiveSeqClient([FakeResp({}, 500)])
try:
    ej.drain_jobs(fc, "ev", label="t6", timeout_s=0.3)
    raise AssertionError("expected AssertionError")
except RuntimeError:
    pass  # live_ops raise_for_status propagates: a broken control-room read is fatal
print("e2e case6 ok: non-200 live endpoint fails loud (no silent masking)")

# --------------------------------------------------------- four_level_journey
import four_level_journey as flj  # noqa: E402

poll_log = []


def fake_call(method, path, token=None, body=None, expect=200, label="", headers=None, record=True):
    poll_log.append((path, record))
    if "system/health" in path:
        return flj_health.pop(0) if flj_health else flj_last[0]
    if "/live" in path:
        return flj_live
    return {}


flj.call = fake_call
flj_live = {
    "job_queue": {
        "dead_letter_jobs": [
            {"id": "deadbeefcafe1234", "kind": "evaluate_level", "last_error": "dead boom"},
        ]
    }
}

# Case 6: quiet (queued==0 AND running==0) -> True, poll is quiet (record=False).
flj_health = [{"jobs": {"queued": 0, "running": 0, "done": 4}}]
flj_last = [{"jobs": {"queued": 0, "running": 0}}]
assert flj.jobs_drained("tok", "ev") is True
assert poll_log == [("/v1/admin/system/health", False)]
print("flj case6 ok: quiet -> True; single poll with record=False")

# Case 7: the old latent bug is gone -> waits for queued, not just running.
flj_health = [
    {"jobs": {"queued": 1, "running": 0}},  # old code returned True here (pending bug)
    {"jobs": {"queued": 0, "running": 1}},
    {"jobs": {"queued": 0, "running": 0}},
]
poll_log.clear()
assert flj.jobs_drained("tok", "ev", timeout_s=30.0, label="t7") is True
assert len(poll_log) == 3
print("flj case7 ok: does NOT stop while queued>0 (old pending-key bug fixed)")

# Case 8: timeout -> FAIL print + dead-letter dump + SystemExit(1).
flj_health = [{"jobs": {"queued": 2, "running": 1}}]
flj_last = [{"jobs": {"queued": 2, "running": 1}}]
poll_log.clear()
buf = io.StringIO()
try:
    with contextlib.redirect_stdout(buf):
        flj.jobs_drained("tok", "ev", timeout_s=0.3, label="t8")
    raise AssertionError("expected SystemExit")
except SystemExit as e:
    assert e.code == 1
out = buf.getvalue()
assert "FAIL: drain t8 timed out after 0s; jobs={'queued': 2, 'running': 1}" in out
assert "dead letter: evaluate_level deadbeef err=dead boom" in out
assert all(rec is False for _, rec in poll_log)
print("flj case8 ok: timeout prints job counts + dead letters, exits 1, polls stay quiet")

# Case 9: no 'jobs' key (endpoint error body) -> treated as NOT drained -> timeout.
flj_health = [{"error": {"code": "AUTH_BAD_TOKEN"}}]
flj_last = [{"error": {"code": "AUTH_BAD_TOKEN"}}]
poll_log.clear()
buf = io.StringIO()
with contextlib.suppress(SystemExit), contextlib.redirect_stdout(buf):
    flj.jobs_drained("tok", "ev", timeout_s=0.3, label="t9")
assert "jobs=None" in buf.getvalue()
print("flj case9 ok: error body (no jobs key) never reads as quiet; fails loud at timeout")


# Case 10: dead-letter dump survives a network error on the live endpoint.
def exploding_call(method, path, token=None, body=None, expect=200, label="", headers=None, record=True):
    if "/live" in path:
        raise OSError("conn refused")
    return {"jobs": {"queued": 1, "running": 0}}


flj.call = exploding_call
buf = io.StringIO()
with contextlib.suppress(SystemExit), contextlib.redirect_stdout(buf):
    flj.jobs_drained("tok", "ev", timeout_s=0.3, label="t10")
assert "dead-letter dump unavailable: conn refused" in buf.getvalue()
print("flj case10 ok: dead-letter dump degrades gracefully on network error")

# Case 11 (review cycle 1): dead letters at completion fail HERE, not later.
dead_row = {"id": "f00dcafe12345678", "kind": "apply_level_test_results", "last_error": "Unresolvable ticket"}
fc = LiveSeqClient([_live_view(0, 1, dead_letter_jobs=[dead_row])])
try:
    ej.drain_jobs(fc, "ev", label="t11", timeout_s=5.0)
    raise AssertionError("expected AssertionError")
except AssertionError as exc:
    assert "dead letters" in str(exc) and "'dead_letters': 1" in str(exc)
    assert "apply_level_test_results f00dcafe err=Unresolvable ticket" in str(exc)
assert len(ej.results) == 0
print("e2e case11 ok: dead letters at drain completion fail immediately with diagnostics")

# Case 12 (review cycle 1): four_level - quiet WITH dead letters -> exit(1).
flj.call = fake_call
flj_health = [{"jobs": {"queued": 0, "running": 0, "dead": 1}}]
flj_last = [{"jobs": {"queued": 0, "running": 0, "dead": 1}}]
poll_log.clear()
buf = io.StringIO()
try:
    with contextlib.redirect_stdout(buf):
        flj.jobs_drained("tok", "ev", timeout_s=30.0, label="t12")
    raise AssertionError("expected SystemExit")
except SystemExit as e:
    assert e.code == 1
out = buf.getvalue()
assert "FAIL: drain t12 found dead-lettered jobs" in out
assert "dead letter: evaluate_level deadbeef err=dead boom" in out
print("flj case12 ok: quiet with dead letters prints FAIL + dead letters, exits 1")

print("\nALL DRAIN LOGIC CASES PASSED")
