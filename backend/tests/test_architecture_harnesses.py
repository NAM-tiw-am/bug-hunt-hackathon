"""Unit tests for the architecture evidence harnesses (spec v3.6 §17, §20).

These tests import the scripts in scripts/architecture as modules (no network,
no database) and pin every arithmetic predicate: if a threshold or formula is
mutated, the corresponding test fails. Each harness also has at least one
negative test proving violations are detected (exit nonzero / gate fail).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ARCH_DIR = Path(__file__).resolve().parents[2] / "scripts" / "architecture"
VPS = "https://vps.example.com"


def load_script(name: str):
    mod_name = f"architecture_harness_{name}"
    if mod_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(mod_name, ARCH_DIR / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    return sys.modules[mod_name]


evidence = load_script("evidence")
durability = load_script("durability_kill")
route = load_script("route_measure")
wifi = load_script("wifi_rehearsal")
judging = load_script("judging_drain")
churn = load_script("worker_churn")


# ---------------------------------------------------------------------------
# §13.3 drain arithmetic
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "submissions", "attempts", "pure", "overhead"),
    [("preset50", 40, 80, 4800, 6000), ("cap72", 72, 144, 8640, 10800)],
)
def test_drain_arithmetic_13_3(case, submissions, attempts, pure, overhead):
    assert CASES_ATTEMPTS(case, submissions) == attempts
    assert attempts * evidence.THRESHOLDS["judging_wall_limit_s"] == pure
    assert attempts * (evidence.THRESHOLDS["judging_wall_limit_s"] + CASES_OVERHEAD(case)) == overhead
    window = evidence.THRESHOLDS["judging_window_end_s"] - evidence.THRESHOLDS["judging_window_start_s"]
    assert window == 12600
    assert evidence.drain_window_break_even(window, attempts) == pytest.approx(12600 / attempts)
    # cap break-even is exactly 87.5 s/attempt
    assert evidence.drain_window_break_even(12600, 144) == 87.5


def CASES_ATTEMPTS(case, submissions):
    c = evidence.CASES[case]
    assert c["submissions"] == submissions
    return (
        submissions * c["judging_passes"]
        if "judging_passes" in c
        else submissions * evidence.THRESHOLDS["judging_passes_per_submission"]
    )


def CASES_OVERHEAD(case):
    return evidence.CASES[case]["overhead_per_attempt_s"]


def test_threshold_registry_exact_values():
    t = evidence.THRESHOLDS
    assert t["durable_receipt_p95_ms"] == 750
    assert t["durable_receipt_p99_ms"] == 2000
    assert t["teammate_visibility_p95_ms"] == 1000
    assert t["teammate_visibility_p99_ms"] == 2000
    assert t["reconnect_convergence_max_s"] == 30
    assert t["soak_unplanned_disconnect_max_pct"] == 5.0
    assert t["judging_wall_limit_s"] == 60
    assert t["judging_design_target_per_attempt_s"] == 75
    assert t["judging_window_s"] == 12600
    assert t["judging_window_start_s"] == 10800
    assert t["judging_window_end_s"] == 23400
    assert t["incremental_editor_budget_bytes"] == 250 * 1024
    assert t["cold_assets_budget_bytes_per_client"] == 2 * 1024 * 1024
    assert t["worker_loss_detection_max_s"] == 25
    assert t["lease_recovery_max_s"] == 30
    assert t["cancellation_propagation_max_s"] == 2
    assert t["cleanup_max_s"] == 5
    assert evidence.AP_PROFILES[4] == {"rtt_ms": 80, "loss_pct": 1.0, "jitter_ms": 10}
    assert evidence.AP_PROFILES[3] == {"rtt_ms": 110, "loss_pct": 2.0, "jitter_ms": 25}
    assert evidence.AP_PROFILES[2] == {"rtt_ms": 150, "loss_pct": 3.0, "jitter_ms": 40}


# ---------------------------------------------------------------------------
# §17.1 evidence schema
# ---------------------------------------------------------------------------


def test_evidence_schema_fields_complete():
    run = evidence.EvidenceRun(script="unit_test", run_id="r1", operator="op")
    record = run.to_record()
    for field in evidence.SCHEMA_FIELDS:
        assert field in record, f"§17.1 field missing: {field}"


def test_evidence_gate_failure_flips_status_and_exit():
    run = evidence.EvidenceRun(script="unit_test", run_id="r2", operator="op")
    run.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
    assert run.finalize_status() == evidence.STATUS_PASS
    run.evaluate_gate("G", "d2", evidence.GATE_FAIL, "bad")
    assert run.finalize_status() == evidence.STATUS_FAIL
    code, _ = evidence.finish(run, {}, Path("/tmp") / "unused-r2" / "result.json")
    assert code == 1


def test_evidence_not_applicable_exits_zero():
    run = evidence.EvidenceRun(script="unit_test", run_id="r3", operator="op", status=evidence.STATUS_NOT_APPLICABLE)
    code, _ = evidence.finish(run, {}, Path("/tmp") / "unused-r3" / "result.json")
    assert code == 0


def test_evidence_completeness_requires_reviewer_for_pass(tmp_path):
    run = evidence.EvidenceRun(script="unit_test", run_id="r4", operator="op", status=evidence.STATUS_PASS)
    problems = run.completeness_problems()
    assert any("independent reviewer" in p for p in problems)
    run.independent_reviewer = "reviewer"
    run.review_signature = "sig"
    assert not any("reviewer" in p or "signature" in p for p in run.completeness_problems())


def test_percentile_math():
    values = [float(x) for x in range(1, 101)]
    assert evidence.percentile(values, 0.5) == 50.5
    assert evidence.percentile(values, 0.95) == 95.05
    assert evidence.percentile([], 0.95) is None


def test_run_record_written_with_hashes(tmp_path):
    out = tmp_path / "run-1" / "result.json"
    run = evidence.EvidenceRun(script="unit_test", run_id="run-1", operator="op")
    run.evaluate_gate("G", "d", evidence.GATE_PASS, "ok")
    code, paths = evidence.finish(run, {"x": 1}, out)
    assert code == 0
    assert paths["result"].exists() and paths["evidence"].exists()
    record = json.loads(paths["evidence"].read_text())
    assert record["artifact_hashes"]["result.json"]
    assert record["status"] == "pass"


# ---------------------------------------------------------------------------
# §20.1 durability predicates
# ---------------------------------------------------------------------------


def test_durability_zero_acknowledged_missing_receipt():
    ok_changes = [
        {"client_change_id": "a", "outcome": "acknowledged", "receipt_hash": "h1", "revision": 3},
        {"client_change_id": "b", "outcome": "retried_ok", "receipt_hash": "h2", "revision": 4},
    ]
    ok, detail = durability.predicate_zero_acknowledged_change_missing_receipt(ok_changes)
    assert ok, detail
    # NEGATIVE: acknowledged change without a receipt must fail
    bad = [*ok_changes, {"client_change_id": "c", "outcome": "acknowledged", "receipt_hash": None, "revision": None}]
    ok, detail = durability.predicate_zero_acknowledged_change_missing_receipt(bad)
    assert not ok and "c" in detail


def test_durability_one_append_per_accepted_id():
    # a replay-conflict id was accepted once first, so its append count must stay 1
    ok, _ = durability.predicate_one_append_per_accepted_id({"a": 1, "b": 1, "r1": 1}, ["a", "b"], ["r1"])
    assert ok
    # NEGATIVE: double append and replay-conflict append are violations
    ok, detail = durability.predicate_one_append_per_accepted_id({"a": 2, "b": 1, "r1": 1}, ["a", "b"], ["r1"])
    assert not ok and "a=2" in detail
    ok, detail = durability.predicate_one_append_per_accepted_id({"a": 1, "r1": 2}, ["a"], ["r1"])
    assert not ok and "r1=2" in detail


def test_durability_replay_conflict_predicate_table():
    good = {
        "outcome": durability.OUTCOME_IDEMPOTENCY_CONFLICT,
        "error_code": "IDEMPOTENCY_CONFLICT",
        "receipt_hash": None,
        "append_count_before": 1,
        "append_count_after": 1,
    }
    ok, _ = durability.predicate_replay_conflict(good)
    assert ok
    for mutation in (
        {**good, "error_code": "REVISION_CONFLICT"},
        {**good, "receipt_hash": "h"},
        {**good, "append_count_after": 2},
        {**good, "outcome": "acknowledged"},
    ):
        ok, _ = durability.predicate_replay_conflict(mutation)
        assert not ok, f"predicate accepted violation: {mutation}"


def test_durability_revision_conflict_predicate_table():
    good = {
        "loser": {
            "outcome": "revision_conflict",
            "error_code": "REVISION_CONFLICT",
            "server_document": {"x": 1},
            "append_count": 0,
        },
        "winner_append_count": 1,
        "state_hash_after_accept": "H1",
        "state_hash_after_conflict": "H1",
        "resolution": "take-server",
        "resolution_receipt": True,
        "auto_merge_applied": False,
    }
    ok, _ = durability.predicate_revision_conflict(good)
    assert ok
    for mutation in (
        {"loser": {**good["loser"], "server_document": None}},
        {"loser": {**good["loser"], "error_code": "IDEMPOTENCY_CONFLICT"}},
        {"winner_append_count": 2},
        {"state_hash_after_conflict": "H2"},
        {"resolution": "auto-merge"},
        {"resolution_receipt": False},
        {"auto_merge_applied": True},
    ):
        mutated = {**good, **mutation}
        ok, _ = durability.predicate_revision_conflict(mutated)
        assert not ok, f"predicate accepted violation: {mutation}"


def test_durability_compaction_predicate_table():
    good = {
        "boundary_revision": 10,
        "revisions_above_boundary_before": [{"revision": 11}, {"revision": 12}],
        "revisions_above_boundary_after": [{"revision": 11}, {"revision": 12}],
        "final_state_hashes_match": True,
        "commit_completed": True,
    }
    ok, _ = durability.predicate_compaction_no_deletion_above_boundary(good)
    assert ok
    # NEGATIVE: a revision above the boundary deleted -> fail
    ok, detail = durability.predicate_compaction_no_deletion_above_boundary(
        {**good, "revisions_above_boundary_after": [{"revision": 12}]}
    )
    assert not ok and "11" in detail
    ok, _ = durability.predicate_compaction_no_deletion_above_boundary({**good, "final_state_hashes_match": False})
    assert not ok
    ok, _ = durability.predicate_compaction_no_deletion_above_boundary(
        {"refused": True, "refusal_reason": "open level"}
    )
    assert not ok


def test_durability_stale_authorization_predicate():
    ok, _ = durability.predicate_rejected_replay_of_stale_authorization(
        {"rejected": True, "error_code": "LEASE_EXPIRED", "receipt_hash": None}
    )
    assert ok
    ok, _ = durability.predicate_rejected_replay_of_stale_authorization(
        {"rejected": False, "status": 200, "receipt_hash": "h"}
    )
    assert not ok
    ok, _ = durability.predicate_rejected_replay_of_stale_authorization({"outcome": "backend_unavailable"})
    assert not ok


def test_durability_main_fails_without_backend(tmp_path):
    out = tmp_path / "durability" / "result.json"
    code = durability.main(
        [
            "--api-url",
            "http://127.0.0.1:9",  # discard port: connection refused
            "--workspace-id",
            "w-1",
            "--clients",
            "4",
            "--inject-at",
            "post-commit",
            "--out",
            str(out),
        ]
    )
    assert code == 1
    result = json.loads(out.read_text())
    assert result["backend_unavailable"] is True
    assert result["status"] == "fail"
    assert any(
        g["outcome"] == "backend_unavailable"
        for g in result["gates"].values()
        for g in list(g["dimensions"].values())
    )
    evidence_record = json.loads((tmp_path / "durability" / "evidence.json").read_text())
    assert evidence_record["status"] == "fail"


def test_durability_clients_range_gate(tmp_path):
    out = tmp_path / "durability-clients" / "result.json"
    code = durability.main(
        [
            "--api-url",
            "http://127.0.0.1:9",
            "--workspace-id",
            "w-1",
            "--clients",
            "1",
            "--inject-at",
            "replay-conflict",
            "--out",
            str(out),
        ]
    )
    assert code == 1
    result = json.loads(out.read_text())
    assert result["gates"]["INPUT_VALIDATION"]["passed"] is False


# ---------------------------------------------------------------------------
# §20.2 route measurement
# ---------------------------------------------------------------------------


def make_dist(base: Path, crdt: bool = False, big_language: bool = False) -> Path:
    dist = base / "dist"
    assets = dist / ".vite"
    assets.mkdir(parents=True)
    (dist / "assets").mkdir(exist_ok=True)
    manifest = {
        "index.html": {"file": "assets/index-abc.js", "isEntry": True, "css": ["assets/index-abc.css"]},
        "src/shared/vendor.ts": {"file": "assets/vendor-def.js"},
        "src/editor/EditorRoute.ts": {
            "file": "assets/editor-route-123.js",
            "css": ["assets/editor.css"],
            "dynamicImports": ["src/languages/lang-python.ts", "src/languages/lang-javascript.ts"],
            "imports": ["src/editor/worker.ts", "src/shared/vendor.ts"],
        },
        "src/editor/worker.ts": {"file": "assets/editorWorker-456.js"},
        "src/languages/lang-python.ts": {"file": "assets/lang-python-789.js"},
        "src/languages/lang-javascript.ts": {"file": "assets/lang-javascript-0abc.js"},
    }
    contents = {
        "assets/index-abc.js": b"console.log('entry')" + b"a" * 900,
        "assets/vendor-def.js": b"v" * 500,
        "assets/editor-route-123.js": b"editor()" + b"e" * 2900,
        "assets/editorWorker-456.js": b"w" * 400,
        "assets/lang-python-789.js": b"p" * 2000,
        "assets/lang-javascript-0abc.js": b"j" * 2500,
        "assets/index-abc.css": b"body{margin:0}" + b"c" * 180,
        "assets/editor.css": b"@font-face{src:url('./inter.woff2')}.editor{color:red}",
        "assets/inter.woff2": b"f" * 700,
    }
    if crdt:
        contents["assets/lang-python-789.js"] += b'import("yjs");import("y-indexeddb");'
    if big_language:
        # incompressible bytes so gzip-9 stays above the 250 KiB budget
        contents["assets/lang-python-789.js"] = __import__("random").Random(42).randbytes(300 * 1024)
    (dist / ".vite" / "manifest.json").write_text(json.dumps(manifest))
    for rel, data in contents.items():
        (dist / rel).write_bytes(data)
    return dist


def run_route(dist: Path, tmp_path: Path, capture: Path | None = None) -> tuple[int, dict, Path]:
    out = tmp_path / "route" / "result.json"
    argv = [
        "--frontend-dist",
        str(dist),
        "--manifest",
        str(dist / ".vite" / "manifest.json"),
        "--url",
        f"{VPS}/editor",
        "--browser",
        "chrome",
        "--cache",
        "cold",
        "--out",
        str(out),
    ]
    if capture:
        argv += ["--errors-json", str(capture)]
    code = route.main(argv)
    return code, json.loads(out.read_text()), out


def test_route_classification_and_budgets(tmp_path):
    dist = make_dist(tmp_path)
    code, result, _ = run_route(dist, tmp_path)
    assert result["editor_route"] == "src/editor/EditorRoute.ts"
    categories = {a["key"]: a["category"] for a in result["assets"]}
    assert categories["index.html"] == "entry"
    assert categories["src/editor/EditorRoute.ts"] == "editor"
    assert categories["src/editor/worker.ts"] == "worker"
    assert set(result["language_chunks"]) == {"src/languages/lang-python.ts", "src/languages/lang-javascript.ts"}
    assert result["brotli_available"] is True
    assert result["compression_basis"].startswith("brotli-11")
    assert result["per_language_compressed_bytes"], "per-language totals recorded"
    assert all(v <= 250 * 1024 for v in result["per_language_compressed_bytes"].values())
    assert result["cold_required_compressed_bytes"] <= 2 * 1024 * 1024
    assert result["gates"]["ROUTE_EDITOR_BUDGET"]["passed"] is True
    assert result["gates"]["ROUTE_COLD_BUDGET"]["passed"] is True
    assert result["gates"]["ROUTE_NO_CRDT"]["passed"] is True
    # capture-dependent gates honestly fail without a capture
    assert result["gates"]["ROUTE_NO_RUNTIME_ERRORS"]["passed"] is False
    assert result["gates"]["ROUTE_NO_UNREQUESTED_FETCHES"]["passed"] is False
    assert code == 1


def test_route_crdt_dependency_fails_the_run(tmp_path):
    dist = make_dist(tmp_path, crdt=True)
    code, result, _ = run_route(dist, tmp_path)
    assert result["gates"]["ROUTE_NO_CRDT"]["passed"] is False
    assert any(h["package"] == "yjs" for h in result["crdt_hits"])
    assert code == 1


def test_route_language_budget_violation(tmp_path):
    dist = make_dist(tmp_path, big_language=True)
    code, result, _ = run_route(dist, tmp_path)
    assert result["gates"]["ROUTE_EDITOR_BUDGET"]["passed"] is False
    assert any(v > 250 * 1024 for v in result["per_language_compressed_bytes"].values())
    assert code == 1


def make_capture(dist: Path, extra_origin: str | None = None, errors: int = 0, extra_language: bool = False) -> Path:
    requests = [
        {"url": f"{VPS}/assets/index-abc.js", "status": 200, "transferred_bytes": 900},
        {"url": f"{VPS}/assets/editor-route-123.js", "status": 200, "transferred_bytes": 2900},
        {"url": f"{VPS}/assets/lang-python-789.js", "status": 200, "transferred_bytes": 2000},
        {"url": f"{VPS}/assets/editorWorker-456.js", "status": 200, "transferred_bytes": 400},
        {"url": f"{VPS}/assets/inter.woff2", "status": 200, "transferred_bytes": 700},
    ]
    if extra_language:
        requests.append({"url": f"{VPS}/assets/lang-javascript-0abc.js", "status": 200, "transferred_bytes": 2500})
    if extra_origin:
        requests.append({"url": f"{extra_origin}/cdn.js", "status": 200, "transferred_bytes": 10})
    capture = {
        "browser": "chrome",
        "cache": "cold",
        "captured_at": "2026-11-30T00:00:00Z",
        "requests": requests,
        "runtime_errors": [{"message": "boom"}] * errors,
    }
    path = dist.parent / "capture.json"
    path.write_text(json.dumps(capture))
    return path


def test_route_with_capture_passes(tmp_path):
    dist = make_dist(tmp_path)
    capture = make_capture(dist)
    code, result, _ = run_route(dist, tmp_path, capture=capture)
    assert result["gates"]["ROUTE_NO_RUNTIME_ERRORS"]["passed"] is True
    assert result["gates"]["ROUTE_ORIGIN_VPS"]["passed"] is True
    assert result["gates"]["ROUTE_NO_UNREQUESTED_FETCHES"]["passed"] is True
    assert result["non_vps_origins"] == []
    assert result["status"] == "pass"
    assert code == 0


def test_route_capture_violations_fail(tmp_path):
    dist = make_dist(tmp_path)
    # second language fetched at runtime -> unrequested fetch
    code, result, _ = run_route(dist, tmp_path, capture=make_capture(dist, extra_language=True))
    assert result["gates"]["ROUTE_NO_UNREQUESTED_FETCHES"]["passed"] is False
    assert code == 1
    # non-VPS origin + runtime error -> both gates fail
    code, result, _ = run_route(
        dist, tmp_path, capture=make_capture(dist, extra_origin="https://cdn.evil.example", errors=2)
    )
    assert result["gates"]["ROUTE_ORIGIN_VPS"]["passed"] is False
    assert result["non_vps_origins"] == ["cdn.evil.example"]
    assert result["gates"]["ROUTE_NO_RUNTIME_ERRORS"]["passed"] is False
    assert len(result["runtime_errors"]) == 2
    assert code == 1


def test_route_brotli_fallback_recorded(monkeypatch):
    monkeypatch.setattr(route, "BROTLI_AVAILABLE", False)
    gz, br = route.compressed_size(b"hello")
    assert br is None and gz > 0


def test_route_static_absolute_origin_scan(tmp_path):
    dist = make_dist(tmp_path)
    # a fetch() to a non-VPS origin inside a built chunk is caught without any capture
    (dist / "assets" / "vendor-def.js").write_bytes(b'fetch("https://cdn.evil.example/x.js")')
    out = tmp_path / "route2" / "result.json"
    code = route.main(
        [
            "--frontend-dist",
            str(dist),
            "--manifest",
            str(dist / ".vite" / "manifest.json"),
            "--url",
            f"{VPS}/editor",
            "--browser",
            "chrome",
            "--cache",
            "cold",
            "--out",
            str(out),
        ]
    )
    result = json.loads(out.read_text())
    assert result["non_vps_origins"] == ["cdn.evil.example"]
    assert result["gates"]["ROUTE_ORIGIN_VPS"]["passed"] is False
    assert code == 1


# ---------------------------------------------------------------------------
# §20.3 / §14 wifi recomputation
# ---------------------------------------------------------------------------


def test_wifi_section14_recomputation_matches_recorded():
    for case in ("preset50", "cap72"):
        inputs = wifi.default_formula_inputs(case)
        recomputed = wifi.recompute_section14(case, inputs)
        ok, problems = wifi.compare_recomputed(case, recomputed)
        assert ok, problems
        c = evidence.CASES[case]
        assert recomputed["replay_total_mib"] == pytest.approx(c["replay_total_mib"])
        assert recomputed["cold_assets_mib"] == c["cold_assets_mib"]
        assert recomputed["full_workspace_recovery_mib"] == c["recovery_mib"]
        t = recomputed["terminal_output"]
        assert t["sustained_volume_mib"] == 10800
        assert t["strict_bucket_bound_mib"] == 10802
        assert t["units_crosscheck_180s_mib"] == 180  # minutes/seconds cross-check


def test_wifi_142_transfer_time_rows():
    inputs = wifi.default_formula_inputs("cap72")
    recomputed = wifi.recompute_section14("cap72", inputs)
    rows = {r["scenario"]: r for r in recomputed["transfer_time_rows"]}
    expected = {
        "preset_cold_assets": (0.1111, 0.9321, 1.2117, 100),
        "cap_cold_assets": (0.16, 1.3422, 1.7448, 36),
        "preset_full_workspace_recovery": (0.4444, 3.7283, 4.8468, 400),
        "cap_full_workspace_recovery": (0.64, 5.3687, 6.9793, 144),
        "cap_combined_cold_plus_recovery": (0.8, 6.7109, 8.7242, 180),
        "admitted_terminal_output": (1, 8.3886, 10.9052, 10800),
    }
    for scenario, want in expected.items():
        row = rows[scenario]
        got = (
            row["required_mib_s"],
            row["required_mbps"],
            row["required_mbps_with_30pct_headroom"],
            row["time_at_cap_s"],
        )
        assert got == want, f"{scenario}: {got} != {want}"


def test_wifi_142_peak_rates():
    # preset: 0.0977 MiB/s ingress, 0.0610 notification egress; cap: 0.1406 / 0.0879
    assert round(evidence.peak_change_ingress_mib_s(100), 4) == 0.0977
    assert round(evidence.peak_change_ingress_mib_s(144), 4) == 0.1406
    assert round(evidence.notification_egress_mib_s(100), 4) == 0.0610
    assert round(evidence.notification_egress_mib_s(144), 4) == 0.0879
    assert evidence.autosave_attempts_per_second(50) == 100
    assert evidence.autosave_attempts_per_second(72) == 144


def test_wifi_recomputation_catches_mutated_inputs():
    inputs = wifi.default_formula_inputs("preset50")
    inputs["participants"] = 60  # silently resized case
    recomputed = wifi.recompute_section14("preset50", inputs)
    ok, problems = wifi.compare_recomputed("preset50", recomputed)
    assert not ok and problems


def test_wifi_replay_totals_1125_2025():
    assert evidence.replay_total_mib(10) == pytest.approx(11.25)
    assert evidence.replay_total_mib(18) == pytest.approx(20.25)


def test_wifi_main_case_identity_gates(tmp_path):
    out = tmp_path / "wifi" / "result.json"
    code = wifi.main(
        [
            "--case",
            "preset50",
            "--clients",
            "51",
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
            str(out),
        ]
    )
    assert code == 1
    result = json.loads(out.read_text())
    assert result["gates"]["INPUT_VALIDATION"]["passed"] is False
    # the arithmetic recomputation still ran and matched
    assert result["gates"]["SECTION14_RECOMPUTATION"]["passed"] is True
    assert any(
        d["outcome"] == "backend_unavailable" for g in result["gates"].values() for d in g["dimensions"].values()
    )


def test_wifi_main_declared_profile_mismatch(tmp_path):
    out = tmp_path / "wifi2" / "result.json"
    code = wifi.main(
        [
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
            "90",
            "--loss-pct",
            "1",
            "--jitter-ms",
            "10",
            "--out",
            str(out),
        ]
    )
    assert code == 1
    result = json.loads(out.read_text())
    assert result["gates"]["INPUT_VALIDATION"]["passed"] is False


def test_wifi_threshold_predicates_no_average_pass():
    # every client must meet the threshold: one bad client fails the cohort
    measured = wifi.cohort_distribution({"a": [100.0, 200.0], "b": [900.0]})
    ok, detail = wifi.predicate_receipt_latency(measured)
    assert not ok and "worst client" in detail
    measured = wifi.cohort_distribution({"a": [100.0], "b": [200.0]})
    ok, detail = wifi.predicate_receipt_latency(measured)
    assert ok, detail
    ok, _ = wifi.predicate_reconnect_convergence({"per_client": {"a": {"max": 12.0}, "b": {"max": 31.0}}})
    assert not ok
    ok, _ = wifi.predicate_disconnect_rate(3, 100, 3600)
    assert ok
    ok, detail = wifi.predicate_disconnect_rate(3, 100, 600)
    assert not ok  # 60-minute soak required before the rate is provable


# ---------------------------------------------------------------------------
# §20.5 judging drain
# ---------------------------------------------------------------------------


def make_attempts_record(
    case: str,
    submissions: int,
    per_test_mismatch: bool = False,
    duplicate: bool = False,
    stale: bool = False,
    early_feedback: bool = False,
    location: str | None = None,
    no_review: bool = False,
) -> dict:
    subs = []
    for i in range(submissions):
        attempts = [
            {
                "pass": "A",
                "accepted_at": f"2026-11-30T01:{i % 60:02d}:{i // 60:02d}Z",
                "verdict": "pass",
                "per_test_score": {"t1": "pass"},
            },
            {
                "pass": "B",
                "accepted_at": f"2026-11-30T02:{i % 60:02d}:{i // 60:02d}Z",
                "verdict": "fail" if per_test_mismatch and i == 0 else "pass",
                "per_test_score": {"t1": "fail"} if per_test_mismatch and i == 0 else {"t1": "pass"},
            },
        ]
        if duplicate and i == 0:
            attempts.append(
                {
                    "pass": "A",
                    "accepted_at": "2026-11-30T03:00:00Z",
                    "verdict": "pass",
                    "per_test_score": {"t1": "pass"},
                }
            )
        if stale and i == 0:
            attempts.append(
                {
                    "pass": "C",
                    "accepted_at": "2026-11-30T03:01:00Z",
                    "verdict": "pass",
                    "per_test_score": {"t1": "pass"},
                }
            )
        for att in attempts:
            att["accepted"] = True
            att["location"] = location or "isolated_fallback_vm"
        subs.append({"submission_id": f"sub-{i:03d}", "attempts": attempts})
    record = {
        "case": case,
        "submissions": subs,
        "feedback_released_at": "2026-11-30T00:30:00Z" if early_feedback else "2026-11-30T04:00:00Z",
        "review_signature": None if no_review else "review-sig",
        "independent_reviewer": None if no_review else "reviewer-1",
        "execution_locations": {"default": "isolated_fallback_vm"},
    }
    return record


def run_judging(
    tmp_path: Path, record: dict | None, case: str = "cap72", submissions: int = 72, extra: list[str] | None = None
) -> tuple[int, dict]:
    out = tmp_path / "judging" / "result.json"
    argv = [
        "--case",
        case,
        "--submissions",
        str(submissions),
        "--passes",
        "2",
        "--slots",
        "1",
        "--wall-limit-s",
        "60",
        "--window-start-s",
        "10800",
        "--window-end-s",
        "23400",
        "--out",
        str(out),
    ]
    if record is not None:
        path = tmp_path / "attempts.json"
        path.write_text(json.dumps(record))
        argv += ["--attempts-json", str(path)]
    if extra:
        argv += extra
    code = judging.main(argv)
    return code, json.loads(out.read_text())


def test_judging_margin_case_76s_passes_but_is_reported(tmp_path):
    record = make_attempts_record("cap72", 72)
    code, result = run_judging(tmp_path, record, extra=["--measured-per-attempt-s", "76"])
    assert code == 0, result["gates"]
    margin = result["margin_accounting"]
    assert margin["margin_consumed_but_passing"] is True
    assert result["measured_drain_s"] == pytest.approx(72 * 2 * 76)
    assert result["measured_drain_s"] <= 12600
    assert result["recomputed_bound_s"] == 8640
    assert result["window_break_even_s"] == 87.5
    assert result["gates"]["DRAIN_WITHIN_WINDOW"]["passed"] is True
    assert result["gates"]["RECOMPUTED_CAP_BOUND"]["passed"] is True
    assert result["gates"]["WINDOW_BREAK_EVEN"]["passed"] is True


def test_judging_drain_above_window_fails(tmp_path):
    record = make_attempts_record("cap72", 72)
    code, result = run_judging(tmp_path, record, extra=["--measured-per-attempt-s", "88"])
    assert code == 1
    assert result["measured_drain_s"] == pytest.approx(12672)
    assert result["gates"]["DRAIN_WITHIN_WINDOW"]["passed"] is False


def test_judging_preset_case_passes(tmp_path):
    record = make_attempts_record("preset50", 40)
    code, result = run_judging(
        tmp_path, record, case="preset50", submissions=40, extra=["--measured-per-attempt-s", "70"]
    )
    assert code == 0, result["gates"]
    assert result["recomputed_bound_s"] == 4800
    assert result["window_break_even_s"] == 157.5
    assert result["aggregate_accepted_attempts"] == 80


def test_judging_per_submission_records(tmp_path):
    record = make_attempts_record("cap72", 72)
    code, result = run_judging(tmp_path, record, extra=["--measured-per-attempt-s", "76"])
    assert code == 0
    first = result["per_submission"][0]
    assert set(first) == {"submission_id", "pass_a_accepted_at", "pass_b_accepted_at", "verdict_match", "attempt_count"}
    assert first["verdict_match"] is True and first["attempt_count"] == 2
    assert len(result["per_submission"]) == 72


def test_judging_negative_cases(tmp_path):
    # verdict mismatch
    code, result = run_judging(tmp_path, make_attempts_record("cap72", 72, per_test_mismatch=True))
    assert code == 1
    assert result["gates"]["TWO_ACCEPTED_PASSES"]["passed"] is False
    # duplicate acceptance
    code, result = run_judging(tmp_path, make_attempts_record("cap72", 72, duplicate=True))
    assert code == 1
    assert result["duplicate_count"] >= 1
    assert result["gates"]["ZERO_DUPLICATE_STALE"]["passed"] is False
    # stale acceptance
    code, result = run_judging(tmp_path, make_attempts_record("cap72", 72, stale=True))
    assert code == 1
    assert result["stale_count"] >= 1
    # feedback before the last accepted pass
    code, result = run_judging(tmp_path, make_attempts_record("cap72", 72, early_feedback=True))
    assert code == 1
    assert result["gates"]["FEEDBACK_RELEASE"]["passed"] is False
    # missing review signature
    code, result = run_judging(tmp_path, make_attempts_record("cap72", 72, no_review=True))
    assert code == 1
    assert result["gates"]["FEEDBACK_RELEASE"]["passed"] is False
    # laptop capacity consumed
    code, result = run_judging(tmp_path, make_attempts_record("cap72", 72, location="laptop"))
    assert code == 1
    assert result["gates"]["NO_PAID_OR_LAPTOP"]["passed"] is False


def test_judging_input_validation_and_missing_evidence(tmp_path):
    # submissions count wrong for the case
    code, result = run_judging(tmp_path, make_attempts_record("cap72", 72), submissions=40)
    assert code == 1
    assert result["gates"]["INPUT_VALIDATION"]["passed"] is False
    # no observation source at all -> missing evidence is a failure
    out = tmp_path / "judging2" / "result.json"
    code = judging.main(
        [
            "--case",
            "cap72",
            "--submissions",
            "72",
            "--passes",
            "2",
            "--slots",
            "1",
            "--wall-limit-s",
            "60",
            "--window-start-s",
            "10800",
            "--window-end-s",
            "23400",
            "--out",
            str(out),
        ]
    )
    assert code == 1
    # modified approved window fails the O19 gate
    make_attempts_record("cap72", 72)
    out = tmp_path / "judging3" / "result.json"
    code = judging.main(
        [
            "--case",
            "cap72",
            "--submissions",
            "72",
            "--passes",
            "2",
            "--slots",
            "1",
            "--wall-limit-s",
            "60",
            "--window-start-s",
            "10800",
            "--window-end-s",
            "30000",
            "--attempts-json",
            str(tmp_path / "attempts.json"),
            "--out",
            str(out),
        ]
    )
    assert code == 1
    result = json.loads(out.read_text())
    assert result["gates"]["APPROVED_WINDOW"]["passed"] is False


def test_judging_timestamp_parsing():
    # 1795996800 = 2026-11-30T00:00:00Z (verified against datetime)
    assert judging.parse_timestamp("2026-11-30T00:00:00Z") == judging.parse_timestamp(1795996800)
    iso = judging.parse_timestamp("2026-11-30T00:00:00Z")
    epoch = judging.parse_timestamp(iso)
    assert epoch == iso
    assert judging.parse_timestamp("not-a-time") is None
    assert judging.parse_timestamp(None) is None


# ---------------------------------------------------------------------------
# §20.4 worker churn (O18-conditional)
# ---------------------------------------------------------------------------


def test_worker_churn_self_test_not_applicable_exit_zero(tmp_path):
    out = tmp_path / "churn" / "result.json"
    code = churn.main(["--self-test", "--out", str(out)])
    assert code == 0
    result = json.loads(out.read_text())
    assert result["status"] == "not_applicable"
    assert result["self_test"] is True
    assert result["gates"]["PLACEMENT_CAPABILITY"]["passed"] is True
    assert result["gates"]["RESULT_DEDUPLICATION"]["passed"] is True
    assert result["gates"]["LOSS_DETECTION"]["passed"] is True
    assert result["gates"]["LEASE_RECOVERY"]["passed"] is True
    assert result["gates"]["CANCELLATION"]["passed"] is True
    assert result["gates"]["CLEANUP"]["passed"] is True
    assert result["gates"]["OFFICIAL_PRIORITY"]["passed"] is True
    assert result["gates"]["NO_INFERENCE_CAPABILITY"]["passed"] is True
    assert result["gates"]["SELF_TEST"]["passed"] is True
    record = json.loads((tmp_path / "churn" / "evidence.json").read_text())
    assert record["status"] == "not_applicable"
    assert record["not_applicable_reason"]


def test_worker_churn_default_no_inputs_is_not_applicable(tmp_path):
    out = tmp_path / "churn-default" / "result.json"
    code = churn.main(["--out", str(out)])
    assert code == 0
    result = json.loads(out.read_text())
    assert result["status"] == "not_applicable"
    assert result["o18_enabled"] is None


def make_churn_inputs(
    tmp_path: Path,
    *,
    o18_enabled: bool = True,
    incapable: bool = False,
    duplicate: bool = False,
    slow_detection: bool = False,
    official_behind: bool = False,
    inference: bool = False,
    slow_cancel: bool = False,
) -> dict[str, Path]:
    workers = {
        "workers": [
            {
                "worker_id": "w1",
                "state": "active",
                "capabilities": {
                    "arch": "x86_64",
                    "cpu_cores": 8,
                    "ram_mb": 16384,
                    "disk_mb": 512000,
                    "toolchains": ["python-3.12"],
                },
            },
            {
                "worker_id": "w2",
                "state": "active",
                "capabilities": {
                    "arch": "x86_64",
                    "cpu_cores": 4,
                    "ram_mb": 8192,
                    "disk_mb": 256000,
                    "toolchains": ["python-3.12", "gcc-13"],
                },
            },
        ],
        "o18": {"enabled": o18_enabled},
    }
    if inference:
        workers["workers"][0]["capabilities"]["gpu"] = "RTX"
    schedule = {"events": [{"at_s": 10, "type": "leave", "worker_id": "w2"}]}
    official_job = {
        "job_id": "o1",
        "kind": "official",
        "dispatched_to": "w1",
        "dispatched_at_s": 20,
        "enqueued_at_s": 3,
        "required_capabilities": {"arch": "x86_64", "toolchains": ["python-3.12"]},
        "accepted_result_ids": ["r-o1"],
        "accepted_at_s": [25],
        "detected_lost_capacity_s": 25,
        "lease_recovered_at_s": 45,
        "cancel_requested_at_s": 60,
        "cancelled_at_s": 61.5,
        "terminated_at_s": 61.5,
        "cleaned_at_s": 65.5,
    }
    if incapable:
        official_job["dispatched_to"] = "w2"
        official_job["required_capabilities"] = {"arch": "x86_64", "cpu_cores": 8, "toolchains": ["python-3.12"]}
    if duplicate:
        official_job["accepted_result_ids"] = ["r-o1", "r-o1"]
    if slow_cancel:
        official_job["cancelled_at_s"] = 65.0
    if official_behind:
        official_job["dispatched_at_s"] = 50  # practice got the slot while official waited
    practice_job = {
        "job_id": "p1",
        "kind": "practice",
        "dispatched_to": "w2",
        "dispatched_at_s": 5,
        "enqueued_at_s": 2,
        "required_capabilities": {"toolchains": ["python-3.12"]},
        "accepted_result_ids": ["r-p1"],
        "accepted_at_s": [40],
        "detected_lost_capacity_s": 30,
        "lease_recovered_at_s": 45,
    }
    if official_behind:
        practice_job["enqueued_at_s"] = 10  # official (enqueued 3) was already queued
    if slow_detection:
        practice_job["detected_lost_capacity_s"] = 40  # leave at 10 -> 30 s > 25 s
        practice_job["lease_recovered_at_s"] = 60
    paths = {}
    for name, payload in (
        ("inventory.json", workers),
        ("schedule.json", schedule),
        ("official.json", {"jobs": [official_job]}),
        ("practice.json", {"jobs": [practice_job]}),
    ):
        p = tmp_path / name
        p.write_text(json.dumps(payload))
        paths[name] = p
    return paths


def run_churn(tmp_path: Path, paths: dict[str, Path]) -> tuple[int, dict]:
    out = tmp_path / "churn-run" / "result.json"
    code = churn.main(
        [
            "--worker-inventory",
            str(paths["inventory.json"]),
            "--churn-schedule",
            str(paths["schedule.json"]),
            "--official-jobs",
            str(paths["official.json"]),
            "--practice-jobs",
            str(paths["practice.json"]),
            "--out",
            str(out),
        ]
    )
    return code, json.loads(out.read_text())


def test_worker_churn_o18_enabled_valid_inputs_pass(tmp_path):
    paths = make_churn_inputs(tmp_path)
    code, result = run_churn(tmp_path, paths)
    assert code == 0, result["gates"]
    assert result["status"] == "pass"
    assert result["o18_enabled"] is True


def test_worker_churn_predicate_violations_fail(tmp_path):
    # placement on an incapable worker
    code, result = run_churn(tmp_path, make_churn_inputs(tmp_path, incapable=True))
    assert code == 1
    assert result["gates"]["PLACEMENT_CAPABILITY"]["passed"] is False
    # duplicate accepted results
    code, result = run_churn(tmp_path, make_churn_inputs(tmp_path, duplicate=True))
    assert code == 1
    assert result["gates"]["RESULT_DEDUPLICATION"]["passed"] is False
    # loss detection slower than 25 s
    code, result = run_churn(tmp_path, make_churn_inputs(tmp_path, slow_detection=True))
    assert code == 1
    assert result["gates"]["LOSS_DETECTION"]["passed"] is False
    # official job waiting behind practice
    code, result = run_churn(tmp_path, make_churn_inputs(tmp_path, official_behind=True))
    assert code == 1
    assert result["gates"]["OFFICIAL_PRIORITY"]["passed"] is False
    # inference capability advertised
    code, result = run_churn(tmp_path, make_churn_inputs(tmp_path, inference=True))
    assert code == 1
    assert result["gates"]["NO_INFERENCE_CAPABILITY"]["passed"] is False
    # cancellation slower than 2 s
    code, result = run_churn(tmp_path, make_churn_inputs(tmp_path, slow_cancel=True))
    assert code == 1
    assert result["gates"]["CANCELLATION"]["passed"] is False


def test_worker_churn_o18_disabled_with_inputs_still_not_applicable(tmp_path):
    paths = make_churn_inputs(tmp_path, o18_enabled=False, incapable=True)
    code, result = run_churn(tmp_path, paths)
    assert code == 0  # not a release gate when O18 is off (§20.4)
    assert result["status"] == "not_applicable"
    # but the predicates still ran informationally and caught the violation
    assert result["gates"]["PLACEMENT_CAPABILITY"]["passed"] is False


def test_worker_churn_revoked_worker_rejected(tmp_path):
    paths = make_churn_inputs(tmp_path)
    inventory = json.loads(paths["inventory.json"].read_text())
    inventory["workers"][1]["state"] = "active"
    inventory["workers"][1]["capabilities"]["toolchains"] = ["python-3.12", "gcc-13"]
    paths["inventory.json"].write_text(json.dumps(inventory))
    # revoke w1 before the dispatch at t=20
    schedule = json.loads(paths["schedule.json"].read_text())
    schedule["events"].append({"at_s": 15, "type": "revoke", "worker_id": "w1"})
    paths["schedule.json"].write_text(json.dumps(schedule))
    code, result = run_churn(tmp_path, paths)
    assert code == 1
    assert result["gates"]["PLACEMENT_CAPABILITY"]["passed"] is False
    assert (
        "REVOKED"
        in result["gates"]["PLACEMENT_CAPABILITY"]["dimensions"]["zero_placements_on_incapable_or_revoked"]["detail"]
    )
