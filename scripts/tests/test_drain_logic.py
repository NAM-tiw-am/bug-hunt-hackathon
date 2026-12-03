"""Logic verification for the condition-based drain helpers (no live stack).

Run directly: python scripts/tests/test_drain_logic.py (backend venv has httpx).
Not collected by pytest (scripts/ is outside the test path); the backend-e2e
CI job is the live-stack gate for scripts/e2e_journey.py.

Stubs the HTTP layer for scripts/e2e_journey.py drain_jobs/_drain_diagnostics
and scripts/four_level_journey.py jobs_drained/_print_dead_letters and asserts:
quiet-return, converge, timeout -> failed check + SystemExit(1), dead-letter
diagnostics, quiet polling (record=False), correct status keys.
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


class SeqClient:
    """Returns queued responses, repeating the last one forever."""

    def __init__(self, seq, live=None):
        self.seq = list(seq)
        self.last = seq[-1]
        self.live = live
        self.health_calls = 0

    def get(self, url):
        if "system/health" in url:
            self.health_calls += 1
            r = self.seq.pop(0) if self.seq else self.last
            return r
        if "/live" in url:
            return self.live if self.live is not None else FakeResp({}, 404)
        raise AssertionError("unexpected url " + url)


# Case 1: quiet immediately -> returns after one poll, no results entry.
fc = SeqClient([FakeResp({"jobs": {"queued": 0, "running": 0}})])
ej.drain_jobs(fc, "ev", label="t1", timeout_s=5.0)
assert fc.health_calls == 1 and not ej.results
print("e2e case1 ok: quiet on first poll, returns, no check recorded")

# Case 2: queued then running then quiet -> converges, no check recorded.
fc = SeqClient(
    [
        FakeResp({"jobs": {"queued": 2, "running": 0}}),
        FakeResp({"jobs": {"queued": 0, "running": 1}}),
        FakeResp({"jobs": {"queued": 0, "running": 0}}),
    ]
)
ej.drain_jobs(fc, "ev", label="t2", timeout_s=30.0)
assert fc.health_calls == 3 and not ej.results
print("e2e case2 ok: waits for queued AND running, converges on 3rd poll")

# Case 3: never quiet -> failed check + SystemExit(1) + diagnostics string.
fc = SeqClient([FakeResp({"jobs": {"queued": 1, "running": 0, "done": 9}})])
try:
    ej.drain_jobs(fc, "ev", label="t3", timeout_s=0.3)
    raise AssertionError("expected SystemExit")
except SystemExit as e:
    assert e.code == 1
assert len(ej.results) == 1
name, ok, detail = ej.results[-1]
assert ok is False and "t3" in name and "timed out" in name
assert "queued" in detail and "dead_letters=none" in detail and "run_dev.sh" in detail
print("e2e case3 ok: timeout -> failed check + exit(1); detail:", detail[:90])

# Case 4: dead letters surfaced from the live endpoint (id/kind/last_error).
fc = SeqClient(
    [FakeResp({"jobs": {"queued": 3, "running": 1}})],
    live=FakeResp(
        {
            "job_queue": {
                "dead_letter_jobs": [
                    {"id": "abcdef1234567890", "kind": "evaluate", "last_error": "boom happened"},
                ]
            }
        }
    ),
)
try:
    ej.drain_jobs(fc, "ev", label="t4", timeout_s=0.3)
    raise AssertionError("expected SystemExit")
except SystemExit:
    pass
detail = ej.results[-1][2]
assert "evaluate abcdef12 err=boom happened" in detail
print("e2e case4 ok: dead letter formatted as 'kind id err=last_error'")

# Case 5: live endpoint error is swallowed, diagnostics still emitted.
fc = SeqClient([FakeResp({"jobs": {"queued": 1, "running": 0}})], live=FakeResp({}, 500))
with contextlib.suppress(SystemExit):
    ej.drain_jobs(fc, "ev", label="t5", timeout_s=0.3)
assert "dead_letters=none" in ej.results[-1][2]
print("e2e case5 ok: non-200 live endpoint -> dead_letters=none, no crash")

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

# Case 11 (review cycle 1): quiet WITH dead letters -> fail here, not later.
ej.results.clear()
fc = SeqClient(
    [FakeResp({"jobs": {"queued": 0, "running": 0, "dead": 2}})],
    live=FakeResp(
        {
            "job_queue": {
                "dead_letter_jobs": [
                    {"id": "f00dcafe12345678", "kind": "apply_level_test_results", "last_error": "Unresolvable ticket"},
                ]
            }
        }
    ),
)
try:
    ej.drain_jobs(fc, "ev", label="t11", timeout_s=5.0)
    raise AssertionError("expected SystemExit")
except SystemExit as e:
    assert e.code == 1
name, ok, detail = ej.results[-1]
assert ok is False and "dead-lettered" in name, name
assert "apply_level_test_results f00dcafe err=Unresolvable ticket" in detail
print("e2e case11 ok: quiet with dead letters fails immediately with diagnostics")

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
