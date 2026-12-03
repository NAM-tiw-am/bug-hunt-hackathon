#!/usr/bin/env python3
"""test_harness_units.py  -  self-asserting unit checks for the v3.6 harness fixes.

Run:  python scripts/architecture/test_harness_units.py      (exit 0 on success)

Plain python, no network, no database, no pytest required. Each check prints a
``PASS:`` line and any failure prints ``FAIL:`` with the assertion error, then
the process exits nonzero. Covers the Section-20 harness defects verified
against the shipped backend (F1-F4 of the v3.6 orchestration round):

- F1a  WorkspaceClient bearer auth (workspace + organizer principals, header only)
- F1b  auto_merge_applied decided on the fields GET /state actually returns
- F1c  resolution receipt read from the fields POST /resolve-conflict returns;
       change hashes always computed over the exact bytes submitted
- F1d  --inject-at with --inject_at accepted as an alias
- F2a  wifi autosave PATCHes the shipped change contract with the lease header
- F2b  freeze observed on the real server-owned path (submission fence)
- F2c  WIFI_REHEARSAL_ORGANIZER_TOKEN wired into the drill-surface probe
- F2d  3600 s default soak with CLI override
- F2e  five-metric collaboration gate evaluated end to end
- F3a  route set digest populated (run digests + result envelope)
- F3b  result.json hashed AFTER the status is finalized (hash covers final bytes)
- F3c  compression basis label matches the bytes the budgets actually used
- F4a  finalize_status refuses a pass with an unmet hard completeness requirement
- F4b  finish exits nonzero for any failure (including a declared FAILED status)
- F4c  review_signature populated as an explicit harness self-signature

Red-team round (FINDING n labels below are that round's, distinct from F1-F4):

- FINDING 4  wifi failed reconnect after a prior success still counts a disconnect
- FINDING 6  the "unrecorded" operator sentinel cannot bypass the hard completeness
             check; route_measure --operator is optional with no sentinel default
- FINDING 7  e2e_journey drain_jobs fails on dead letters at drain completion
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import httpx

ARCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ARCH_DIR))


def load_script(name: str):
    mod_name = f"harness_units_{name}"
    if mod_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(mod_name, ARCH_DIR / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    return sys.modules[mod_name]


def load_repo_script(rel_path: str):
    """Load a script from the repo's scripts/ directory (relative to ARCH_DIR's
    parent) as a module, e.g. e2e_journey.py for offline wait-helper checks."""
    path = ARCH_DIR.parent / rel_path
    mod_name = f"harness_units_{path.stem.replace('-', '_')}"
    if mod_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(mod_name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    return sys.modules[mod_name]


evidence = load_script("evidence")
durability = load_script("durability_kill")
route = load_script("route_measure")
wifi = load_script("wifi_rehearsal")

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, fn) -> None:
    try:
        fn()
    except AssertionError as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"FAIL: {name}: {exc}")
    except Exception as exc:  # noqa: BLE001 - report unexpected errors as failures
        RESULTS.append((name, False, f"unexpected {type(exc).__name__}: {exc}"))
        print(f"FAIL: {name}: unexpected {type(exc).__name__}: {exc}")
    else:
        RESULTS.append((name, True, ""))
        print(f"PASS: {name}")


# ---------------------------------------------------------------------------
# evidence.py  -  F4a / F4b / F4c / F3b
# ---------------------------------------------------------------------------


def test_finalize_status_gates_on_hard_completeness():
    # a run with no recorded operator must not finalize as pass (F4a)
    run = evidence.EvidenceRun(script="unit", run_id="u1", operator=None)
    run.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
    problems = run.completeness_problems(evidence.STATUS_PASS)
    assert "operator not recorded" in problems, problems
    assert run.finalize_status() == evidence.STATUS_FAIL, run.finalize_status()
    run.operator = "operator-1"
    assert run.finalize_status() == evidence.STATUS_PASS


def test_operator_sentinel_cannot_bypass_hard_completeness():
    # FINDING 6: the literal "unrecorded" sentinel is NOT an operator identity.
    # A run that records it (the old CLI default) must hit the hard
    # completeness check exactly like a run with no operator at all.
    sentinel = evidence.EvidenceRun(script="unit", run_id="rt6a", operator=evidence.OPERATOR_UNRECORDED)
    sentinel.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
    problems = sentinel.completeness_problems(evidence.STATUS_PASS)
    assert "operator not recorded" in problems, problems
    assert sentinel.finalize_status() == evidence.STATUS_FAIL, sentinel.finalize_status()
    # the explicit harness-self identity documents the gap on the record
    # without flipping the status (a harness self-run stays a pass candidate
    # whose record states it is not a signed acceptance)
    selfrun = evidence.EvidenceRun(script="unit", run_id="rt6b", operator=evidence.OPERATOR_HARNESS_SELF)
    selfrun.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
    self_problems = selfrun.completeness_problems(evidence.STATUS_PASS)
    assert "operator not recorded" not in self_problems, self_problems
    assert any("harness-self" in p and "operator" in p for p in self_problems), self_problems
    assert selfrun.finalize_status() == evidence.STATUS_PASS, selfrun.finalize_status()
    # a real recorded operator clears the operator problem entirely
    real = evidence.EvidenceRun(script="unit", run_id="rt6c", operator="operator-1")
    real.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
    real_problems = real.completeness_problems(evidence.STATUS_PASS)
    assert "operator not recorded" not in real_problems, real_problems
    assert all("harness-self" not in p for p in real_problems), real_problems


def test_finalize_status_explicit_fail_and_not_applicable():
    run = evidence.EvidenceRun(script="unit", run_id="u2", operator="op", status=evidence.STATUS_FAIL)
    run.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
    # an explicitly declared FAILED status is never upgraded to pass (F4b)
    assert run.finalize_status() == evidence.STATUS_FAIL
    na = evidence.EvidenceRun(script="unit", run_id="u3", operator="op", status=evidence.STATUS_NOT_APPLICABLE)
    assert na.finalize_status() == evidence.STATUS_NOT_APPLICABLE


def test_finish_exit_codes():
    with tempfile.TemporaryDirectory() as td:
        ok = evidence.EvidenceRun(script="unit", run_id="u4", operator="op")
        ok.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
        code, _ = evidence.finish(ok, {"status": None}, Path(td) / "ok" / "result.json")
        assert code == 0 and ok.status == evidence.STATUS_PASS
        bad = evidence.EvidenceRun(script="unit", run_id="u5", operator="op")
        bad.evaluate_gate("G", "d", evidence.GATE_FAIL, "bad")
        code, _ = evidence.finish(bad, {"status": None}, Path(td) / "bad" / "result.json")
        assert code == 1 and bad.status == evidence.STATUS_FAIL
        declared_fail = evidence.EvidenceRun(script="unit", run_id="u6", operator="op", status=evidence.STATUS_FAIL)
        declared_fail.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
        code, _ = evidence.finish(declared_fail, {"status": None}, Path(td) / "df" / "result.json")
        assert code == 1 and declared_fail.status == evidence.STATUS_FAIL
        na = evidence.EvidenceRun(script="unit", run_id="u7", operator="op", status=evidence.STATUS_NOT_APPLICABLE)
        code, _ = evidence.finish(na, {"status": None}, Path(td) / "na" / "result.json")
        assert code == 0


def test_result_hash_covers_final_status():
    # F3b: write_run finalizes the status INTO the result envelope before the
    # artifact hash, so the recorded hash always matches the bytes on disk.
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "run" / "result.json"
        run = evidence.EvidenceRun(script="unit", run_id="u8", operator="op")
        run.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
        result = {"script": "unit", "status": None, "payload": {"k": 1}}
        code, paths = evidence.finish(run, result, out)
        assert code == 0
        on_disk = json.loads(out.read_text())
        assert on_disk["status"] == "pass", "final status must be injected before writing"
        recorded = json.loads(paths["evidence"].read_text())["artifact_hashes"]["result.json"]
        actual = evidence.bytes_sha256(out.read_bytes())
        assert recorded == actual, f"artifact hash {recorded} != file hash {actual}"
        # a harness self-run is recorded as such: pass WITHOUT an independent
        # reviewer carries the explicit limitation in completeness_problems
        problems = json.loads(paths["evidence"].read_text())["completeness_problems"]
        assert any("independent reviewer" in p for p in problems), problems


def test_review_signature_is_harness_self_signature():
    # F4c: populated from the artifacts the harness has, deterministic for the
    # same inputs, bound to the exact result bytes, prefixed harness-self:.
    with tempfile.TemporaryDirectory() as td:
        r1 = evidence.EvidenceRun(script="unit", run_id="u9", operator="op")
        r1.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
        _, paths1 = evidence.finish(r1, {"x": 1}, Path(td) / "a" / "result.json")
        assert r1.review_signature and r1.review_signature.startswith("harness-self:"), r1.review_signature
        assert len(r1.review_signature.split(":", 1)[1]) == 64
        # same run id + same result bytes + same digests -> same signature
        r2 = evidence.EvidenceRun(script="unit", run_id="u9", operator="op")
        r2.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
        r2.architecture_sha256 = r1.architecture_sha256
        r2.code_sha256 = r1.code_sha256
        r2.config_sha256 = r1.config_sha256
        evidence.finish(r2, {"x": 1}, Path(td) / "b" / "result.json")
        assert r2.review_signature == r1.review_signature
        # different result bytes -> different signature (tamper-evident)
        r3 = evidence.EvidenceRun(script="unit", run_id="u9", operator="op")
        r3.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
        evidence.finish(r3, {"x": 2}, Path(td) / "c" / "result.json")
        assert r3.review_signature != r1.review_signature
        # the evidence record documents the nature of the value
        record = json.loads(paths1["evidence"].read_text())
        assert record["review_signature"] == r1.review_signature
        assert "NOT a human sign-off" in evidence.__doc__ or "not a human sign-off" in evidence.__doc__


def test_workspace_change_payload_hash_over_exact_bytes():
    # F1c server rule: the backend re-hashes change_bytes and rejects a
    # mismatch, so the harness hash must cover exactly the submitted bytes and
    # mirror app.workspace.encode_document.
    body = evidence.workspace_change_payload("a" * 32, 7, "payload-content")
    assert body["client_change_id"] == "a" * 32
    assert body["base_revision"] == 7
    expected_bytes = json.dumps(
        {"files": {"note.txt": {"content": "payload-content", "mode": "100644"}}},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    assert body["change_bytes"] == expected_bytes
    assert body["change_hash"] == hashlib.sha256(expected_bytes.encode("utf-8")).hexdigest()
    assert 32 <= len(body["client_change_id"]) <= 64


# ---------------------------------------------------------------------------
# durability_kill.py  -  F1a / F1b / F1c / F1d
# ---------------------------------------------------------------------------


class RecordingHttp:
    """Offline stand-in for httpx.Client: records requests, replays canned
    responses; NO network."""

    def __init__(self, response_by_path: dict[str, httpx.Response]):
        self.response_by_path = response_by_path
        self.requests: list[tuple[str, str, dict | None, dict]] = []

    def request(self, method, url, json=None, params=None, headers=None):
        path = url.split("//", 1)[1].split("/", 1)[1] if "//" in url else url
        key = "/" + path.split("?")[0] if "/" in path else path
        for pattern, resp in self.response_by_path.items():
            if key.startswith(pattern.split("{")[0]) and (
                pattern.endswith("changes") or pattern in key or key.startswith(pattern)
            ):
                self.requests.append((method, key, json, dict(headers or {})))
                return resp
        self.requests.append((method, key, json, dict(headers or {})))
        return httpx.Response(404, json={})

    def close(self):
        return None


def test_workspace_client_sends_bearer_headers():
    # F1a: every request carries Authorization: Bearer <token>; the
    # organizer-only drill routes use the organizer principal.
    client = durability.WorkspaceClient(
        "http://harness.test", "w-1", bearer_token="participant-jwt", organizer_token="organizer-jwt"
    )
    fake = RecordingHttp({})
    client.http = fake  # type: ignore[assignment]
    client.request("GET", "/v1/workspaces/w-1/state")
    client.request("PATCH", "/v1/workspaces/w-1/changes", {})
    client.request("POST", "/v1/testing/faults", {})
    client.request("POST", "/v1/testing/revoke-membership", {})
    client.request("POST", "/v1/testing/compaction", {})
    auth = [h.get("Authorization") for _, _, _, h in fake.requests]
    assert auth[0] == "Bearer participant-jwt", auth
    assert auth[1] == "Bearer participant-jwt", auth
    assert auth[2] == "Bearer organizer-jwt", auth
    assert auth[3] == "Bearer organizer-jwt", auth
    assert auth[4] == "Bearer organizer-jwt", auth
    client.close()
    # without tokens no Authorization header is sent (honest 401 instead of a fake claim)
    client2 = durability.WorkspaceClient("http://harness.test", "w-1")
    fake2 = RecordingHttp({})
    client2.http = fake2  # type: ignore[assignment]
    client2.request("GET", "/v1/workspaces/w-1/state")
    assert "Authorization" not in fake2.requests[0][3]
    client2.close()


def test_inject_at_flag_accepts_both_spellings():
    base = ["--api-url", "http://x", "--workspace-id", "w", "--clients", "3", "--out", "o.json"]
    args_hyphen = durability.build_parser().parse_args([*base, "--inject-at", "post-commit"])
    args_under = durability.build_parser().parse_args([*base, "--inject_at", "post-commit"])
    assert args_hyphen.inject_at == args_under.inject_at == "post-commit"


class ScriptedWorkspaceClient:
    """Offline stand-in driving phase_revision_race with canned httpx responses
    (consumed in send order)."""

    def __init__(self, states, send_responses, resolve_response):
        self._states = list(states)  # popped per state() call; last repeats
        self._send_responses = list(send_responses)
        self._resolve = resolve_response
        self.counts: dict[str, int] = {}
        self.workspace_id = "w-1"
        self.api_url = "http://harness.test"

    def state(self) -> dict:
        return self._states.pop(0) if len(self._states) > 1 else self._states[0]

    def append_counts(self) -> dict:
        return dict(self.counts)

    def send_change(self, cid, base, content, *, recovery=False):
        resp = self._send_responses.pop(0)
        if resp.status_code == 200:
            self.counts[cid] = self.counts.get(cid, 0) + 1
        return resp

    def resolve_conflict(self, cid, resolution):
        return self._resolve


def _race_fixtures(final_state_hash: str, resolve_body: dict) -> tuple[ScriptedWorkspaceClient, str, str]:
    stable = {"workspace_id": "w-1", "revision": 11, "state_hash": "H2", "locked": False, "status": "open"}
    changed = {**stable, "state_hash": final_state_hash}
    win_id, lose_id = "b" * 32, "c" * 32
    conflict = httpx.Response(
        409,
        request=httpx.Request("PATCH", "http://harness.test/changes"),
        json={
            "error": {
                "code": "REVISION_CONFLICT",
                "details": {"current_revision": 11, "state_hash": "H2", "document": {"files": {"x": 1}}},
            }
        },
    )
    client = ScriptedWorkspaceClient(
        states=[stable, stable, changed],
        send_responses=[
            httpx.Response(
                200,
                request=httpx.Request("PATCH", "http://harness.test/changes"),
                json={"client_change_id": win_id, "revision": 11, "change_hash": "HW"},
            ),
            conflict,
        ],
        resolve_response=httpx.Response(
            200, request=httpx.Request("POST", "http://harness.test/resolve-conflict"), json=resolve_body
        ),
    )
    return client, win_id, lose_id


def test_revision_race_no_merge_and_resolution_receipt():
    # F1b/F1c happy path: state hash stable across the conflict -> no automatic
    # merge; the resolution receipt is read from {resolved, revision, state_hash}.
    run = evidence.EvidenceRun(script="unit", run_id="u10", operator="op")
    resolve_body = {
        "workspace_id": "w-1",
        "client_change_id": "c" * 32,
        "resolution": "take-server",
        "revision": 11,
        "state_hash": "H2",
        "resolved": True,
    }
    client, _win, _lose = _race_fixtures("H2", resolve_body)
    info = durability.phase_revision_race(client, run)  # type: ignore[arg-type]
    assert info["auto_merge_applied"] is False, info
    assert info["state_hash_after_accept"] == "H2" == info["state_hash_after_conflict"]
    assert info["resolution"] == "take-server"
    assert info["resolution_receipt"] is True, info
    assert info["resolution_state_hash"] == "H2"
    ok, detail = durability.predicate_revision_conflict(info)
    assert ok, detail
    assert run.gates["REVISION_CONFLICT"]["passed"] is True


def test_revision_race_detects_state_mutation_as_merge():
    # F1b negative: if the durable state hash moved between the winner's accept
    # and the post-conflict read, the merge flag is True and the predicate fails.
    run = evidence.EvidenceRun(script="unit", run_id="u11", operator="op")
    resolve_body = {"resolved": True, "revision": 11, "state_hash": "H3"}
    client, _win, _lose = _race_fixtures("H3", resolve_body)
    info = durability.phase_revision_race(client, run)  # type: ignore[arg-type]
    assert info["auto_merge_applied"] is True, info
    ok, _ = durability.predicate_revision_conflict(info)
    assert not ok
    assert run.gates["REVISION_CONFLICT"]["passed"] is False


def test_revision_race_resolution_receipt_requires_resolved_flag():
    # F1c negative: the shipped endpoint returns no change_hash receipt; a
    # response without resolved=True / revision / state_hash is NOT a receipt.
    run = evidence.EvidenceRun(script="unit", run_id="u12", operator="op")
    resolve_body = {"workspace_id": "w-1", "resolution": "take-server"}  # no resolved/revision/state_hash
    client, _win, _lose = _race_fixtures("H2", resolve_body)
    info = durability.phase_revision_race(client, run)  # type: ignore[arg-type]
    assert info["resolution_receipt"] is False
    ok, _detail = durability.predicate_revision_conflict(info)
    assert not ok


def test_change_ids_meet_the_uuid_contract():
    cid = durability.new_change_id()
    assert len(cid) == 32, "ChangeIn bounds client_change_id at 32-64 chars; uuid column requires a UUID"
    rec = durability.change_record(cid, "receipt_burst", label="burst-c1-n1")
    assert rec["label"] == "burst-c1-n1" and rec["client_change_id"] == cid


# ---------------------------------------------------------------------------
# wifi_rehearsal.py  -  F2a / F2b / F2c / F2d / F2e
# ---------------------------------------------------------------------------


class WifiFakeHttp:
    """Offline stand-in for the wifi SyntheticClient httpx.Client."""

    def __init__(
        self, state_queue: list[dict], patch_receipts: list[dict] | None = None, lease_tokens: list[str] | None = None
    ):
        self._states = list(state_queue)
        self._patches = list(patch_receipts or [])
        self._leases = list(lease_tokens or [])
        self.patch_calls: list[dict] = []

    def _next_state(self) -> dict:
        return self._states.pop(0) if len(self._states) > 1 else self._states[-1]

    def get(self, url, headers=None, json=None):
        return httpx.Response(200, request=httpx.Request("GET", url), json=self._next_state())

    def post(self, url, headers=None, json=None):
        token = self._leases.pop(0) if self._leases else "lease-token"
        return httpx.Response(200, request=httpx.Request("POST", url), json={"lease_token": token})

    def patch(self, url, headers=None, json=None):
        self.patch_calls.append({"json": json, "headers": dict(headers or {})})
        return httpx.Response(200, request=httpx.Request("PATCH", url), json=self._patches.pop(0))

    def close(self):
        return None


class WifiFailingHttp:
    """Offline stand-in whose every GET fails at the transport layer (impaired
    network): the reconnect loop can never re-establish a server state hash."""

    def get(self, url, headers=None, json=None):
        raise httpx.ConnectError("impaired network: no route to host")

    def close(self):
        return None


def _pin_fake_client(fake: WifiFakeHttp):
    """Context manager pinning wifi.httpx.Client to the offline fake (the
    harness re-creates its http client on every disconnect)."""
    import contextlib

    @contextlib.contextmanager
    def _ctx():
        original = wifi.httpx.Client
        wifi.httpx.Client = lambda timeout=None: fake  # type: ignore[assignment]
        try:
            yield fake
        finally:
            wifi.httpx.Client = original

    return _ctx()


def test_wifi_autosave_uses_patch_contract():
    # F2a: PATCH with canonical change_bytes/change_hash + X-Workspace-Lease;
    # acknowledged receipts feed the survival/divergence instrumentation.
    client = wifi.SyntheticClient("http://harness.test", "client-001", 1, 1, "a@example.test", "pw")
    receipts = [{"revision": 4 + i, "change_hash": f"h{4 + i}"} for i in range(1, 21)]
    fake = WifiFakeHttp(
        state_queue=[{"revision": 4, "state_hash": "s4"}, {"revision": 24, "state_hash": "s24"}],
        patch_receipts=receipts,
        lease_tokens=["lease-1", "lease-2"],
    )
    with _pin_fake_client(fake):
        client.http = fake  # type: ignore[assignment]
        client.workspace_id = "w-1"
        client.token = "participant-jwt"
        client._acquire_lease()
        assert client.lease_token == "lease-1"
        client._autosave_burst()
        assert client.acked_changes == 20
        assert client.last_acked == (24, "h24"), client.last_acked
        first = client.http.patch_calls[0]
        assert len(client.http.patch_calls) == 20
        body = first["json"]
        assert set(body) == {"client_change_id", "base_revision", "change_bytes", "change_hash", "recovery"}
        assert 32 <= len(body["client_change_id"]) <= 64
        assert body["change_hash"] == hashlib.sha256(body["change_bytes"].encode("utf-8")).hexdigest()
        assert '"files"' in body["change_bytes"] and "client-001" in body["change_bytes"]
        assert first["headers"].get("X-Workspace-Lease") == "lease-1"
        assert first["headers"].get("Authorization") == "Bearer participant-jwt"
        # successive changes rebase on the acknowledged revision (no stale base)
        bases = [c["json"]["base_revision"] for c in client.http.patch_calls]
        assert bases == sorted(bases) and len(set(bases)) == 20, bases
        client._lease_renewal()
        assert client.lease_token == "lease-2"
        client.http.close()


def test_wifi_reconnect_survival_and_divergence_checks():
    # F2e metrics 4+5 against the real endpoint fields.
    scenarios = [
        # (acked, state, expect_violation, expect_divergence)
        ((7, "acked-hash"), {"revision": 7, "state_hash": "acked-hash"}, False, False),
        ((7, "acked-hash"), {"revision": 6, "state_hash": "older-hash"}, True, False),
        ((7, "acked-hash"), {"revision": 7, "state_hash": "different-hash"}, False, True),
    ]
    for idx, (acked, state, want_violation, want_divergence) in enumerate(scenarios, start=1):
        client = wifi.SyntheticClient("http://harness.test", f"client-{idx:03d}", 1, 1, f"{idx}@example.test", "pw")
        client.workspace_id = "w-1"
        client.acked_changes = 1
        client.last_acked = acked
        fake = WifiFakeHttp(state_queue=[state])
        with _pin_fake_client(fake):
            client._disconnect_reconnect()
        assert client.reconnect_s and client.disconnects == 0, (client.reconnect_s, client.disconnects)
        assert client.survival_checks == 1, client.survival_checks
        assert bool(client.survival_violations) is want_violation, client.survival_violations
        assert bool(client.divergence_events) is want_divergence, client.divergence_events
        if want_violation:
            assert client.survival_violations[0]["acked_revision"] == 7
        if want_divergence:
            assert client.divergence_events[0]["detail"]


def test_wifi_reconnect_failure_after_success_counts_disconnect():
    # FINDING 4 (red-team round): a failed reconnect AFTER a prior successful
    # reconnect still increments disconnects (and reconnect_s grows by
    # MAX_RECONNECT_S), instead of only becoming a divergence event - the
    # §14.6 unplanned-disconnect rate must see every failed reconnect.
    client = wifi.SyntheticClient("http://harness.test", "client-004", 1, 1, "4@example.test", "pw")
    client.workspace_id = "w-1"
    ok_fake = WifiFakeHttp(state_queue=[{"revision": 3, "state_hash": "s3", "locked": False, "status": "open"}])
    with _pin_fake_client(ok_fake):
        client._disconnect_reconnect()
    assert client.disconnects == 0, client.disconnects
    assert client.reconnect_s and client.reconnect_s[0] < wifi.MAX_RECONNECT_S, client.reconnect_s
    assert not client.divergence_events, client.divergence_events
    # second reconnect: every read fails (impaired network), so state stays None
    client.acked_changes = 1
    client.last_acked = (3, "acked-hash")
    real_max = wifi.MAX_RECONNECT_S
    patched_max = 0.05  # patched small so the offline unit stays fast
    wifi.MAX_RECONNECT_S = patched_max
    try:
        with _pin_fake_client(WifiFailingHttp()):
            client._disconnect_reconnect()
    finally:
        wifi.MAX_RECONNECT_S = real_max
    assert client.disconnects == 1, client.disconnects
    assert client.reconnect_s[-1] == patched_max, (
        "a failed reconnect appends the MAX_RECONNECT_S penalty to reconnect_s",
        client.reconnect_s,
    )
    # the survival/divergence check still runs on the failed reconnect: the
    # server view never settled, so the divergence record keeps that evidence
    assert any("never settled" in e["detail"] for e in client.divergence_events), client.divergence_events


def test_soak_default_is_the_60_minute_requirement():
    # F2d
    assert wifi.SOAK_DEFAULT_S == 3600
    parser = wifi.build_parser()
    argv = [
        "--case",
        "preset50",
        "--clients",
        "50",
        "--teams",
        "10",
        "--command-contexts",
        "10",
        "--ap-profile",
        "4",
        "--impairment-rtt-ms",
        "80",
        "--loss-pct",
        "1",
        "--jitter-ms",
        "10",
        "--out",
        "o.json",
    ]
    args = parser.parse_args([*argv, "--soak-s", "45"])
    assert args.soak_s == 45, "CLI override must be kept"
    args2 = parser.parse_args(argv)
    assert args2.soak_s is None, "default defers to env / SOAK_DEFAULT_S"


def test_freeze_predicate_and_threshold_selection():
    # F2b: freeze completion on the server-owned path; freeze10 vs freeze18.
    good = [
        {"team_id": 1, "submitted": True, "freeze_s": 0.5, "error": None},
        {"team_id": 2, "submitted": True, "freeze_s": 0.7, "error": None},
    ]
    ok, detail = wifi.predicate_freeze_completion(good, 10)
    assert ok, detail
    ok, _ = wifi.predicate_freeze_completion(good, 18)
    assert ok
    slow18 = [{"team_id": 1, "submitted": True, "freeze_s": 40.0, "error": None}]
    ok, detail = wifi.predicate_freeze_completion(slow18, 18)
    assert not ok and "freeze18" in detail, detail
    ok, detail = wifi.predicate_freeze_completion(slow18, 10)
    assert not ok and "freeze10" in detail, detail
    not_driven = [{"team_id": 1, "submitted": False, "freeze_s": None, "error": "HTTP 409 LEVEL_ALREADY_SUBMITTED"}]
    ok, detail = wifi.predicate_freeze_completion(not_driven, 10)
    assert not ok and "server-owned freeze not driven" in detail, detail


def test_mutation_survival_and_zero_divergence_predicates():
    # F2e
    ok, detail = wifi.predicate_mutation_survival(
        {"per_client": {"a": {"acked": 3, "checks": 2, "violations": []}}, "total_acked": 3}
    )
    assert ok, detail
    ok, _ = wifi.predicate_mutation_survival(
        {"per_client": {"a": {"acked": 3, "checks": 2, "violations": [{"acked_revision": 3}]}}, "total_acked": 3}
    )
    assert not ok
    ok, detail = wifi.predicate_mutation_survival(
        {"per_client": {"a": {"acked": 0, "checks": 0, "violations": []}}, "total_acked": 0}
    )
    assert not ok and "unproven" in detail, detail
    ok, detail = wifi.predicate_zero_divergence({"per_client": {"a": {"events": []}}, "total_reads": 2})
    assert ok, detail
    ok, _ = wifi.predicate_zero_divergence({"per_client": {"a": {"events": [{"revision": 1}]}}, "total_reads": 2})
    assert not ok
    ok, detail = wifi.predicate_zero_divergence({"per_client": {"a": {"events": []}}, "total_reads": 0})
    assert not ok and "unproven" in detail, detail


def _synthetic_drive() -> dict:
    return {
        "ran": True,
        "receipt": wifi.cohort_distribution({"a": [100.0, 200.0], "b": [150.0]}),
        "visibility": wifi.cohort_distribution({"a": [300.0], "b": [400.0]}),
        "reconnect": {"per_client": {"a": {"max": 1.0}, "b": {"max": 2.0}}},
        "survival": {
            "per_client": {
                "a": {"acked": 5, "checks": 2, "violations": []},
                "b": {"acked": 5, "checks": 2, "violations": []},
            },
            "total_acked": 10,
            "total_checks": 4,
        },
        "divergence": {"per_client": {"a": {"events": []}, "b": {"events": []}}, "total_reads": 4},
        "freeze": [
            {"team_id": 1, "submitted": True, "freeze_s": 0.5, "error": None},
            {"team_id": 2, "submitted": True, "freeze_s": 0.7, "error": None},
        ],
        "disconnects": 0,
        "sessions": 2,
        "per_ap": {1: {"avg_mib_s": 0.1, "p95_mib_s": 0.2, "capacity_utilization": None}},
    }


def test_five_metric_gate_evaluated_end_to_end():
    # F2e: the live path evaluates every one of the five named metrics plus the
    # §14.6 disconnect / per-AP rows and freeze completion.
    run = evidence.EvidenceRun(script="unit", run_id="u13", operator="op")
    wifi.evaluate_live_gates(run, _synthetic_drive(), 3600.0, 10)
    expected = {
        "RECEIPT_LATENCY",
        "TEAMMATE_VISIBILITY",
        "RECONNECT_CONVERGENCE",
        "MUTATION_SURVIVAL",
        "ZERO_DIVERGENCE",
        "FREEZE_COMPLETION",
        "DISCONNECT_RATE",
        "PER_AP_BANDWIDTH",
    }
    assert expected <= set(run.gates), sorted(set(expected) - set(run.gates))
    assert all(g["passed"] for g in run.gates.values()), {k: v["dimensions"] for k, v in run.gates.items()}
    # metric 1 (p95 first-byte) actually gates: blow the receipt threshold
    run2 = evidence.EvidenceRun(script="unit", run_id="u14", operator="op")
    drive = _synthetic_drive()
    drive["receipt"] = wifi.cohort_distribution({"a": [900.0, 1000.0]})
    wifi.evaluate_live_gates(run2, drive, 3600.0, 10)
    assert run2.gates["RECEIPT_LATENCY"]["passed"] is False


def test_offline_drive_marks_all_live_gates_backend_unavailable():
    run = evidence.EvidenceRun(script="unit", run_id="u15", operator="op")
    wifi.evaluate_live_gates(run, {"ran": False, "reason": "no env"}, 3600.0, 10)
    for gate_id in (
        "RECEIPT_LATENCY",
        "TEAMMATE_VISIBILITY",
        "RECONNECT_CONVERGENCE",
        "MUTATION_SURVIVAL",
        "ZERO_DIVERGENCE",
        "FREEZE_COMPLETION",
        "DISCONNECT_RATE",
        "PER_AP_BANDWIDTH",
    ):
        dims = run.gates[gate_id]["dimensions"]
        assert all(d["outcome"] == evidence.GATE_BACKEND_UNAVAILABLE for d in dims.values()), gate_id


def test_live_endpoints_match_shipped_backend():
    # F2a/F2b: PATCH contract, no freeze route, submission fence present
    joined = " | ".join(wifi.LIVE_ENDPOINTS)
    assert "PATCH /v1/workspaces/{id}/changes" in joined
    assert "POST /v1/workspaces/{id}/submit" in joined
    assert "POST /v1/workspaces/{id}/freeze" not in joined


def test_organizer_token_probe_wiring():
    # F2c: the probe carries the organizer bearer when provided; no token value
    # is ever printed into results (main() records only WHERE it was used).
    import inspect

    src = inspect.getsource(wifi.main)
    assert "WIFI_REHEARSAL_ORGANIZER_TOKEN" in src
    assert 'probe_headers = {"Authorization": f"Bearer {organizer_token}"}' in src
    assert "organizer_token_used_for" in src


# ---------------------------------------------------------------------------
# route_measure.py  -  F3a / F3c
# ---------------------------------------------------------------------------


def make_dist(base: Path) -> Path:
    dist = base / "dist"
    (dist / ".vite").mkdir(parents=True)
    (dist / "assets").mkdir(exist_ok=True)
    manifest = {
        "index.html": {"file": "assets/index-abc.js", "isEntry": True, "css": ["assets/index-abc.css"]},
        "src/editor/EditorRoute.ts": {
            "file": "assets/editor-route-123.js",
            "css": ["assets/editor.css"],
            "dynamicImports": ["src/languages/lang-python.ts"],
        },
        "src/languages/lang-python.ts": {"file": "assets/lang-python-789.js"},
    }
    contents = {
        "assets/index-abc.js": b"console.log('entry')" + b"a" * 400,
        "assets/index-abc.css": b"body{margin:0}",
        "assets/editor-route-123.js": b"editor()" + b"e" * 300,
        "assets/editor.css": b".editor{color:red}",
        "assets/lang-python-789.js": b"p" * 200,
    }
    (dist / ".vite" / "manifest.json").write_text(json.dumps(manifest))
    for rel, data in contents.items():
        (dist / rel).write_bytes(data)
    return dist


def run_route_measure(dist: Path, tmp_path: Path) -> tuple[int, dict, dict]:
    out = tmp_path / "route" / "result.json"
    code = route.main(
        [
            "--frontend-dist",
            str(dist),
            "--manifest",
            str(dist / ".vite" / "manifest.json"),
            "--url",
            "https://vps.example.com/editor",
            "--browser",
            "chrome",
            "--cache",
            "cold",
            "--out",
            str(out),
        ]
    )
    return code, json.loads(out.read_text()), json.loads((tmp_path / "route" / "evidence.json").read_text())


def test_route_set_digest_populated():
    # F3a: the route set digest is recorded in the result envelope and on the
    # evidence run, and matches a recomputation over the measured assets.
    with tempfile.TemporaryDirectory() as td:
        dist = make_dist(Path(td))
        _code, result, record = run_route_measure(dist, Path(td))
        expected = route.route_set_digest(result["assets"])
        assert result["set_digests"]["route_set_sha256"] == expected
        assert record["editor_bundle_manifest"]["route_set_sha256"] == expected
        # F3a: the §17.1 run digests are populated like every other harness
        assert record["architecture_sha256"] and record["code_sha256"], "set_digests must populate the run record"
        # digest changes when the measured set changes
        (dist / "assets" / "lang-python-789.js").write_bytes(b"p" * 400)
        _code2, result2, _ = run_route_measure(dist, Path(td))
        assert result2["set_digests"]["route_set_sha256"] != expected


def test_compression_basis_label_matches_arithmetic():
    # F3c: budgets run on Brotli-11 when available, gzip-9 otherwise, and the
    # label states exactly that basis.
    data = b"compressible " * 400
    basis = route.predicate_basis_bytes(data)
    if route.BROTLI_AVAILABLE:
        assert basis == route.brotli11_bytes(data) < route.gzip9_bytes(data)
    else:
        assert basis == route.gzip9_bytes(data)
    with tempfile.TemporaryDirectory() as td:
        dist = make_dist(Path(td))
        _code, result, _ = run_route_measure(dist, Path(td))
        if route.BROTLI_AVAILABLE:
            assert result["compression_basis"] == "brotli-11", result["compression_basis"]
        else:
            assert result["compression_basis"].startswith("gzip-9 fallback"), result["compression_basis"]
        # the recorded budget bytes are the sum of the per-asset basis bytes
        core_files = [
            dist / "assets" / "index-abc.js",
            dist / "assets" / "index-abc.css",
            dist / "assets" / "editor-route-123.js",
            dist / "assets" / "editor.css",
        ]
        recomputed = sum(route.predicate_basis_bytes(p.read_bytes()) for p in core_files)
        assert result["editor_core_compressed_bytes"] == recomputed, (
            result["editor_core_compressed_bytes"],
            recomputed,
        )


def test_route_measure_operator_flag_optional_records_harness_self():
    # FINDING 6: --operator stays optional and defaults to None (never the
    # "unrecorded" sentinel); an omitted flag records the explicit harness-self
    # identity on the evidence run (with the gap recorded), a given operator is
    # recorded verbatim.
    base = ["--frontend-dist", "d", "--manifest", "m", "--url", "https://vps.example.com/editor"]
    plain = [*base, "--browser", "chrome", "--cache", "cold", "--out", "o.json"]
    args = route.build_parser().parse_args(plain)
    assert args.operator is None, "the CLI default must not be a truthy sentinel"
    assert route.build_parser().parse_args([*plain, "--operator", "operator-9"]).operator == "operator-9"
    with tempfile.TemporaryDirectory() as td:
        dist = make_dist(Path(td))
        argv = [
            "--frontend-dist",
            str(dist),
            "--manifest",
            str(dist / ".vite" / "manifest.json"),
            "--url",
            "https://vps.example.com/editor",
            "--browser",
            "chrome",
            "--cache",
            "cold",
        ]
        out1 = Path(td) / "r1" / "result.json"
        route.main([*argv, "--out", str(out1)])
        record1 = json.loads((Path(td) / "r1" / "evidence.json").read_text())
        assert record1["operator"] == evidence.OPERATOR_HARNESS_SELF, record1["operator"]
        assert any("harness-self" in p and "operator" in p for p in record1["completeness_problems"]), (
            record1["completeness_problems"],
        )
        out2 = Path(td) / "r2" / "result.json"
        route.main([*argv, "--out", str(out2), "--operator", "operator-9"])
        record2 = json.loads((Path(td) / "r2" / "evidence.json").read_text())
        assert record2["operator"] == "operator-9", record2["operator"]
        assert all("harness-self" not in p for p in record2["completeness_problems"]), record2["completeness_problems"]


def test_e2e_drain_jobs_fails_on_dead_letters():
    # FINDING 7: drain_jobs observes dead_letters and must FAIL the drain when
    # the queue still reports dead letters at completion, with the same
    # expected-vs-observed diagnostics as the other wait helpers. Offline
    # check: live_ops is scripted, so no running stack is needed.
    journey = load_repo_script("e2e_journey.py")

    def scripted_live(states):
        remaining = list(states)

        def _live(oc, event_id):
            return remaining.pop(0) if len(remaining) > 1 else remaining[0]

        return _live

    def view(age: float, dead: int) -> dict:
        return {"job_queue": {"oldest_queued_age_s": age, "dead_letters": dead}, "review_backlog": 1}

    original = journey.live_ops
    try:
        journey.live_ops = scripted_live([view(12, 0), view(0, 0), view(0, 0)])
        journey.drain_jobs(None, "event-1", timeout_s=10)  # a clean drain passes
        journey.live_ops = scripted_live([view(5, 3), view(0, 3), view(0, 3)])
        try:
            journey.drain_jobs(None, "event-1", timeout_s=10)
        except AssertionError as exc:
            assert "dead letters" in str(exc), str(exc)
            assert "expected: dead_letters == 0 at drain completion" in str(exc), str(exc)
            assert "dead_letters" in str(exc) and "3" in str(exc), str(exc)
        else:
            raise AssertionError("drain_jobs must fail when dead letters remain at drain completion")
    finally:
        journey.live_ops = original


# ---------------------------------------------------------------------------


def main() -> int:
    checks = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith("test_") and callable(fn)]
    for name, fn in checks:
        check(name, fn)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n{passed}/{len(RESULTS)} checks passed")
    if failed:
        print("FAILED:", ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
