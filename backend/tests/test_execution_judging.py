"""Two-pass deterministic judging tests (v3.6 §9/§13.3): exactly two accepted
passes on the fallback slot, agreement gate, needs_review on any mismatch,
signed receipts + reproducibility records, drain arithmetic, run_and_record
round trip through the dev double, and the §15.5 health view.
"""

from __future__ import annotations

import pytest
from app import artifacts
from app.config import settings
from app.db import app_session
from app.execution import control, judging
from app.execution.executors import AttemptRequest, AttemptResult, parse_judge_block
from conftest import STAFF_PW, organizer_client
from flow_helpers import TEAM1, TEAM2
from sqlalchemy import text
from tests.test_artifacts_pipeline import _fenced_submission


@pytest.fixture()
def judging_env(monkeypatch, seeded_db):
    """Execution + dev double enabled; node20 ready; fallback healthy."""
    monkeypatch.setattr(settings, "execution_enabled", True)
    monkeypatch.setattr(settings, "execution_executor", "subprocess_sandbox")
    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.toolchain_profiles (toolchain_profile_id, toolchain_id, base_image_digest, "
                "base_image_digest_verified, command_template, status) "
                "VALUES ('node20', 'node20', 'localhost/bh-test@sha256:"
                + "0"
                * 64
                + "', true, 'python3 -c print(42)', 'ready') "
                "ON CONFLICT (toolchain_profile_id) DO UPDATE SET base_image_digest = EXCLUDED.base_image_digest, "
                "base_image_digest_verified = true, command_template = EXCLUDED.command_template, status = 'ready'"
            )
        )
        control.record_worker_heartbeat(s, "fallback-vm")
        control.evaluate_capacity(s)


def _frozen_submission(client, team=TEAM1) -> dict:
    ctx = _fenced_submission(client, team=team)
    with app_session() as s:
        result = artifacts.materialize_submission(s, ctx["submission_id"])
    assert result["outcome"] == "frozen", result
    ctx["artifact_sha256"] = result["artifact_sha256"]
    return ctx


class StubExecutor:
    """Scripted executor for agreement / mismatch scenarios (no processes)."""

    def __init__(self, outputs: list[str], exit_codes: list[int] | None = None):
        self.outputs = outputs
        self.exit_codes = exit_codes or [0] * len(outputs)
        self.calls = 0

    def run_attempt(self, request: AttemptRequest) -> AttemptResult:
        i = min(self.calls, len(self.outputs) - 1)
        self.calls += 1
        return AttemptResult(
            exit_code=self.exit_codes[i],
            output_text=self.outputs[i],
            output_truncated=False,
            timed_out=False,
            image_digest="localhost/bh-test@sha256:" + "0" * 64,
            container_config_hash="cc" * 16,
            resource_use={"wall_s": 0.1},
            # the real executors parse the runner's judge block (§13.3); the
            # stub mirrors that so sr flows through run_and_record identically
            structured_output=parse_judge_block(self.outputs[i]),
        )

    def cancel(self, job_id: str, *, graceful_s: int = 2) -> bool:
        return False


def _run_pass(monkeypatch, outputs: list[str], exit_codes: list[int] | None = None) -> str:
    """Dispatch + execute the next queued official pass with a stub executor."""
    with app_session() as s:
        envelope = control.dispatch_one(s)
    assert envelope is not None and envelope["task_type"] == "official_deterministic", envelope
    monkeypatch.setattr(control, "get_executor", lambda: StubExecutor(outputs, exit_codes))
    validation = control.run_and_record(envelope)
    assert validation["status"] == "accepted", validation
    return envelope["job_id"]


def _passes(submission_id: str) -> dict:
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT pass_label, exit_code, output_hash, image_digest, test_bundle_digest, container_config_hash, receipt_signature FROM app.judging_passes WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": submission_id},
            )
            .mappings()
            .all()
        )
    return {str(r["pass_label"]): dict(r) for r in rows}


def test_two_agreeing_passes_record_verdict(client, monkeypatch, judging_env):
    """§9: both passes agree exactly -> verdict recorded, never re-dispatched.
    The runner judge block is present, so the recorded judge-block expectation
    is satisfied."""
    import json as _json

    ctx = _frozen_submission(client)
    with app_session() as s:
        created = judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    assert len(created["created"]) == 2

    out = "ALL TESTS PASSED\n" + _json.dumps({"points": 0})
    _run_pass(monkeypatch, [out])  # pass_a
    passes = _passes(ctx["submission_id"])
    assert set(passes) == {"pass_a"}, "pass_b must wait until pass_a is durably accepted"
    _run_pass(monkeypatch, [out, out])  # pass_b
    passes = _passes(ctx["submission_id"])
    assert set(passes) == {"pass_a", "pass_b"}
    # §9 reproducibility record: image digest, container config hash, timing
    assert passes["pass_a"]["image_digest"].startswith("localhost/bh-test@")
    assert len(passes["pass_a"]["container_config_hash"]) == 32

    with app_session() as s:
        verdict = judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    assert verdict is not None and verdict["verdict"] == "pass" and verdict["agreement"] is True
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT verdict, agreement, pass_a_id, pass_b_id, review_signature, feedback_released FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert row["verdict"] == "pass" and row["agreement"] is True
        assert row["pass_a_id"] is not None and row["pass_b_id"] is not None
        # §13.3: feedback releases only after BOTH passes AND a reviewer signature
        assert row["feedback_released"] is False and row["review_signature"] == ""
    # both passes accepted -> no further dispatch for this submission
    with app_session() as s:
        assert control.dispatch_one(s) is None


def test_pass_b_dispatches_only_after_pass_a_accepts(client, judging_env):
    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    # single slot + official-first: pass_a goes first; pass_b waits queued
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
        control.evaluate_capacity(s)
        first = control.dispatch_one(s)
        second = control.dispatch_one(s)
    assert first is not None and second is None
    with app_session() as s:
        labels = {
            str(r[0])
            for r in s.execute(text("SELECT pass_label FROM app.execution_jobs WHERE status = 'dispatched'")).all()
        }
    assert labels == {"pass_a"}


def _ready(_control):
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
        control.evaluate_capacity(s)


def test_pass_mismatch_needs_review_and_no_preferred_result(client, monkeypatch, judging_env):
    """§9: any unexplained nondeterminism -> needs_review; it is never resolved
    by choosing the preferred result."""
    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    _run_pass(monkeypatch, ["ALL TESTS PASSED\n"])  # pass_a
    _run_pass(monkeypatch, ["FLAKY OUTPUT\n"])  # pass_b: differs -> unexplained nondeterminism
    with app_session() as s:
        verdict = judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    assert verdict is not None and verdict["verdict"] == "needs_review" and verdict["agreement"] is False
    with app_session() as s:
        row = (
            s.execute(
                text("SELECT verdict, points FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert row["verdict"] == "needs_review" and int(row["points"]) == 0


def test_receipts_verifiable_and_reproducibility_recorded(client, monkeypatch, judging_env):
    import json as _json

    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    out = "PASS\n" + _json.dumps({"points": 0})
    _run_pass(monkeypatch, [out])
    _run_pass(monkeypatch, [out, out])
    with app_session() as s:
        verdict = judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    assert verdict["verdict"] == "pass"
    passes = _passes(ctx["submission_id"])
    # §12.6/§9: each accepted pass keeps a signed attempt receipt
    with app_session() as s:
        for label, row in passes.items():
            result_row = (
                s.execute(
                    text(
                        "SELECT receipt_payload FROM app.execution_results r JOIN app.execution_jobs j ON j.job_id = r.job_id "
                        "WHERE j.submission_id = CAST(:s AS uuid) AND j.pass_label = :p AND r.status = 'accepted'"
                    ),
                    {"s": ctx["submission_id"], "p": label},
                )
                .mappings()
                .first()
            )
            assert result_row is not None
            assert control.verify_receipt(dict(result_row["receipt_payload"]), row["receipt_signature"]) is True


def test_compare_passes_rejects_volatile_only_differences(judging_env):
    """§9: output hashes match after normalizing ONLY declared-volatile fields."""
    a = {"exit_code": 0, "structured_result": {"verdict": "pass", "wall_s": 12.3}, "output_hash": "h"}
    b = {"exit_code": 0, "structured_result": {"verdict": "pass", "wall_s": 99.9}, "output_hash": "h"}
    assert judging.compare_passes(a, b)["agreement"] is True  # wall_s is volatile
    c = {"exit_code": 0, "structured_result": {"verdict": "pass", "score": 7}, "output_hash": "h"}
    d = {"exit_code": 0, "structured_result": {"verdict": "pass", "score": 8}, "output_hash": "h"}
    assert judging.compare_passes(c, d)["agreement"] is False  # score must match exactly


def test_review_signature_releases_feedback(client, monkeypatch, judging_env):
    """§13.3: feedback releases only after both passes + an independent
    reviewer signature."""
    import json as _json

    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    out = "PASS\n" + _json.dumps({"points": 0})
    _run_pass(monkeypatch, [out])
    with pytest.raises(Exception) as exc:
        with app_session() as s:
            judging.sign_official_run(s, ctx["submission_id"], reviewer_id="reviewer-1")
    assert exc.value.code == "VALIDATION_ERROR"  # pass_b not yet accepted
    _run_pass(monkeypatch, [out, out])
    with app_session() as s:
        judging.finalize_verdict_if_complete(s, ctx["submission_id"])
        result = judging.sign_official_run(s, ctx["submission_id"], reviewer_id="reviewer-1")
    assert result["feedback_released"] is True and result["review_signature"]
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT review_signature, feedback_released FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert row["feedback_released"] is True and row["review_signature"]
        # the signature is verifiable (HMAC with the server secret)
        assert control.verify_receipt(
            {"submission_id": ctx["submission_id"], "reviewer_id": "reviewer-1", "kind": "official_run_review"},
            row["review_signature"],
        )


# --- §13.3 drain arithmetic ----------------------------------------------------------


def test_drain_arithmetic_matches_spec_13_3():
    preset = judging.drain_estimate(40)
    assert preset["attempts"] == 80
    assert preset["pure_wall_s"] == 4800
    assert preset["with_overhead_s"] == 6000
    assert preset["window_s"] == 12600
    assert preset["breakeven_per_attempt_s"] == 157.5
    cap = judging.drain_estimate(72)
    assert cap["attempts"] == 144
    assert cap["pure_wall_s"] == 8640
    assert cap["with_overhead_s"] == 10800
    assert cap["breakeven_per_attempt_s"] == 87.5
    assert cap["within_window"] is True
    burst = judging.drain_estimate(18)  # cap worst single-level deadline burst
    assert burst["attempts"] == 36 and burst["with_overhead_s"] == 2700
    assert judging.drain_estimate(0)["breakeven_per_attempt_s"] is None


def test_run_and_record_dev_double_round_trip(client, judging_env):
    """The §11.3 dev double executes a real bounded subprocess end-to-end and
    the result is validated + provenance-recorded."""
    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    _ready(control)
    with app_session() as s:
        envelope = control.dispatch_one(s)
    assert envelope is not None
    validation = control.run_and_record(envelope)
    assert validation["status"] == "accepted"
    passes = _passes(ctx["submission_id"])
    assert set(passes) == {"pass_a"}
    assert passes["pass_a"]["exit_code"] == 0  # print(42) -> exit 0
    with app_session() as s:
        prov = (
            s.execute(
                text(
                    "SELECT p.worker_id, p.runtime_image_digest, p.canonical_result_hash FROM app.execution_provenance p "
                    "JOIN app.execution_jobs j ON j.job_id = p.job_id WHERE j.submission_id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert prov is not None and prov["worker_id"] == "fallback-vm"
        assert prov["canonical_result_hash"]


# --- review-wave regression tests (official-run signature route, per_test/points) ---


def test_official_run_signature_route_releases_feedback(client, monkeypatch, judging_env):
    """Finding (official-run signature route): the organizer HTTP route writes
    judging_verdicts.feedback_released; the function still enforces both
    accepted passes + the finalized verdict. Reviewer identity comes from the
    token principal (never a client-supplied body field) and the audit row
    records it."""
    organizer = organizer_client(client)
    organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    ctx = _frozen_submission(client)
    import json as _json

    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    route = f"/v1/execution/submissions/{ctx['submission_id']}/official-run-signature"
    # unauthenticated -> 401 (AUTH_TOKEN_EXPIRED: no bearer credentials)
    unauth = client.post(route, json={})
    assert unauth.status_code == 401 and unauth.json()["error"]["code"] == "AUTH_TOKEN_EXPIRED", unauth.text
    out = "PASS\n" + _json.dumps({"points": 0})
    _run_pass(monkeypatch, [out])
    # only pass_a accepted: the route refuses (VALIDATION_ERROR)
    early = organizer.post(route, json={})
    assert early.status_code == 422 and early.json()["error"]["code"] == "VALIDATION_ERROR", early.text
    _run_pass(monkeypatch, [out, out])
    with app_session() as s:
        judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    # a stale client-supplied reviewer_id is ignored: identity is the principal
    r = organizer.post(route, json={"reviewer_id": "spoofed-reviewer"})
    assert r.status_code == 200 and r.json()["feedback_released"] is True and r.json()["review_signature"], r.text
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT feedback_released, review_signature FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert row["feedback_released"] is True and row["review_signature"] == r.json()["review_signature"]
        principal_id = s.execute(text("SELECT id FROM app.users WHERE email = 'organizer@example.com'")).scalar_one()
        audit = (
            s.execute(
                text(
                    "SELECT details, request_id FROM audit.entries WHERE action = 'judging.official_run_signed' AND entity_id = :s"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert audit is not None
        # the audit record attributes the signature to the token principal
        assert audit["details"]["reviewer_id"] == str(principal_id), audit["details"]
        # a real middleware request id is written, not the "-" placeholder
        assert audit["request_id"] and audit["request_id"] != "-", audit["request_id"]


def test_official_run_signature_requires_step_up(client):
    """Finding (official-run signature route): the route is step-up gated like
    the release-results transition; a fresh organizer session without a recent
    password confirmation is rejected with ADMIN_STEP_UP_REQUIRED."""
    organizer = organizer_client(client)  # no /v1/auth/step-up on this session
    ctx = _frozen_submission(client)
    r = organizer.post(f"/v1/execution/submissions/{ctx['submission_id']}/official-run-signature", json={})
    assert r.status_code == 403 and r.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED", r.text


def test_official_run_signature_rejects_foreign_tenant_submission(client):
    """Finding (official-run signature route): the submission is scoped to the
    organizer's tenant via its event; a foreign-tenant submission reads as 404."""
    import uuid as uuidlib

    organizer = organizer_client(client)
    organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    ctx = _frozen_submission(client)
    with app_session() as s:
        src = (
            s.execute(text("SELECT * FROM app.submissions WHERE id = CAST(:s AS uuid)"), {"s": ctx["submission_id"]})
            .mappings()
            .first()
        )
        assert src is not None
        other_tenant = str(uuidlib.uuid4())
        s.execute(
            text("INSERT INTO app.tenants (id, name, slug) VALUES (CAST(:i AS uuid), :n, :sl)"),
            {"i": other_tenant, "n": "Other Club", "sl": "other-club-judging"},
        )
        other_event = str(uuidlib.uuid4())
        s.execute(
            text(
                "INSERT INTO app.events (id, tenant_id, slug, name, timezone) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :sl, :n, 'Asia/Kolkata')"
            ),
            {"i": other_event, "t": other_tenant, "sl": "other-tenant-event", "n": "Other Event"},
        )
        foreign_sub = str(uuidlib.uuid4())
        s.execute(
            text(
                "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, "
                "author_id, kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "SELECT CAST(:i AS uuid), CAST(:t AS uuid), CAST(:e AS uuid), stage_id, challenge_version_id, team_id, "
                "author_id, kind, idempotency_key || '-foreign', payload, payload_hash, status, 'RCFOREIGN1', title, received_at "
                "FROM app.submissions WHERE id = CAST(:s AS uuid)"
            ),
            {"i": foreign_sub, "t": other_tenant, "e": other_event, "s": ctx["submission_id"]},
        )
    r = organizer.post(f"/v1/execution/submissions/{foreign_sub}/official-run-signature", json={})
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND", r.text
    with app_session() as s:
        # and nothing was written: no verdict change, no audit entry
        verdict = s.execute(
            text("SELECT count(*) FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"), {"s": foreign_sub}
        ).scalar_one()
        audits = s.execute(
            text("SELECT count(*) FROM audit.entries WHERE entity_id = :s"), {"s": foreign_sub}
        ).scalar_one()
    assert int(verdict) == 0 and int(audits) == 0


def test_per_test_points_flow_to_verdict(client, monkeypatch, judging_env):
    """Finding (per_test/points contract): a runner judge block flows through
    run_and_record into the verdict row; a malformed per_test key is dropped
    while valid keys are kept (executors.validate_judge_block), so the
    verdict records the points with an empty per_test map."""
    import json as _json

    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    good = "verdict line\n" + _json.dumps(
        {"points": 7, "per_test": {"t1": {"verdict": "pass"}, "t2": {"verdict": "fail"}}}
    )
    _run_pass(monkeypatch, [good])
    _run_pass(monkeypatch, [good, good])
    with app_session() as s:
        verdict = judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    assert verdict is not None and verdict["verdict"] == "pass" and verdict["points"] == 7
    with app_session() as s:
        row = (
            s.execute(
                text("SELECT per_test, points FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert int(row["points"]) == 7 and row["per_test"]["t1"]["verdict"] == "pass"

    # malformed per_test key: dropped, valid points kept (validate_judge_block
    # contract); a second team because a team's repo-lock choice is final (spec 7.1)
    ctx2 = _frozen_submission(client, team=TEAM2)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s,
            submission_id=ctx2["submission_id"],
            artifact_digest=ctx2["artifact_sha256"],
            toolchain_profile_id="node20",
        )
    bad = _json.dumps({"points": 5, "per_test": {"t1": "not-a-dict"}})
    _run_pass(monkeypatch, [bad])
    _run_pass(monkeypatch, [bad, bad])
    with app_session() as s:
        verdict2 = judging.finalize_verdict_if_complete(s, ctx2["submission_id"])
    assert verdict2 is not None and verdict2["verdict"] == "pass" and verdict2["points"] == 5
    with app_session() as s:
        row2 = (
            s.execute(
                text("SELECT per_test, points FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"),
                {"s": ctx2["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert int(row2["points"]) == 5 and row2["per_test"] == {}


def test_missing_judge_block_routes_to_needs_review_with_signal(client, monkeypatch, judging_env):
    """Finding (judge-block enforcement): official pass jobs record the
    expected_output_schema judge-block expectation; an accepted run whose
    passes carry NO valid judge block is finalized as needs_review with an
    explicit ``judge_block: missing`` signal, never a silent pass/0."""
    ctx = _frozen_submission(client)
    with app_session() as s:
        jobs = judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
        # the expectation is recorded on the pass jobs
        eos = s.execute(
            text("SELECT expected_output_schema FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid)"),
            {"j": jobs["created"][0]},
        ).scalar_one()
        assert eos == {"judge_block": "required"}
    # judge block entirely absent from both passes
    _run_pass(monkeypatch, ["ALL TESTS PASSED\n"])
    _run_pass(monkeypatch, ["ALL TESTS PASSED\n", "ALL TESTS PASSED\n"])
    with app_session() as s:
        verdict = judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    assert verdict is not None and verdict["verdict"] == "needs_review" and verdict["points"] == 0
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT verdict, per_test, points FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert row["verdict"] == "needs_review" and int(row["points"]) == 0
        assert row["per_test"] == {"judge_block": "missing"}


def test_garbled_judge_block_also_routes_to_needs_review(client, monkeypatch, judging_env):
    """Finding (judge-block enforcement): a block whose only judge keys all
    fail validation (validate_judge_block drops them) leaves no judge evidence
    on the accepted pass, so the expectation fires and the verdict lands in
    needs_review with the same recorded signal."""
    import json as _json

    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    garbled = "verdict line\n" + _json.dumps({"points": -1, "per_test": {"t1": "nope"}})
    _run_pass(monkeypatch, [garbled])
    _run_pass(monkeypatch, [garbled, garbled])
    with app_session() as s:
        verdict = judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    assert verdict is not None and verdict["verdict"] == "needs_review"
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT verdict, per_test, points FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert row["verdict"] == "needs_review" and row["per_test"] == {"judge_block": "missing"}


def test_partial_judge_block_keeps_drop_invalid_semantics(client, monkeypatch, judging_env):
    """The pinned contract: a PARTIAL block (valid points, invalid per_test)
    keeps the valid key and satisfies the expectation - pass with the kept
    points, no needs_review signal."""
    import json as _json

    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    partial = _json.dumps({"points": 6, "per_test": {"t1": "not-a-dict"}})
    _run_pass(monkeypatch, [partial])
    _run_pass(monkeypatch, [partial, partial])
    with app_session() as s:
        verdict = judging.finalize_verdict_if_complete(s, ctx["submission_id"])
    assert verdict is not None and verdict["verdict"] == "pass" and verdict["points"] == 6
    with app_session() as s:
        row = (
            s.execute(
                text("SELECT per_test, points FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert int(row["points"]) == 6 and row["per_test"] == {}
