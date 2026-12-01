"""Behavior + negative tests for the validated v3.6 review findings (finding 20
and fix coverage): pass_b gating + runtime auto-finalize through the real
signing flow, receipt verification against the stored payload, materialization
failure ceiling + scan isolation, bounded streaming output cap, all-optional
toolchain profile insert, organizer requeue, and the §20.1 harness endpoints."""

from __future__ import annotations

import uuid

import pytest
from app import artifacts
from app.config import settings
from app.db import app_session
from app.errors import ApiError
from app.execution import control, judging
from app.execution.executors import AttemptRequest, SubprocessSandboxTestDouble
from sqlalchemy import text
from tests.test_artifacts_pipeline import _fenced_submission


@pytest.fixture()
def organizer_client(client):
    from tests.conftest import organizer_client as _make_organizer_client

    return _make_organizer_client(client)


@pytest.fixture()
def execution_env(monkeypatch, seeded_db):
    monkeypatch.setattr(settings, "execution_enabled", True)
    monkeypatch.setattr(settings, "execution_executor", "subprocess_sandbox")
    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)


def _frozen(client) -> dict:
    ctx = _fenced_submission(client)
    with app_session() as s:
        result = artifacts.materialize_submission(s, ctx["submission_id"])
    assert result["outcome"] == "frozen", result
    ctx["artifact_sha256"] = result["artifact_sha256"]
    return ctx


def _pass_jobs(submission_id: str) -> dict:
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT job_id, pass_label, status, COALESCE((output_policy->>'held')::boolean, false) AS held "
                    "FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid) AND pass_label IS NOT NULL"
                ),
                {"s": submission_id},
            )
            .mappings()
            .all()
        )
    out: dict = {}
    for r in rows:
        d = dict(r)
        d["job_id"] = str(d["job_id"])
        out[str(d["pass_label"])] = d
    return out


def test_pass_b_gating_auto_finalize_and_receipt(client, execution_env):
    """Finding 5b/5c/2: pass_b held -> released on pass_a acceptance -> verdict
    finalized at runtime; verify_pass_receipt checks the stored payload."""
    ctx = _frozen(client)
    with app_session() as s:
        artifacts._enqueue_official_judging(s, ctx["submission_id"], ctx["artifact_sha256"])
    jobs = _pass_jobs(ctx["submission_id"])
    assert jobs["pass_a"]["status"] == "queued" and not jobs["pass_a"]["held"]
    assert jobs["pass_b"]["status"] == "queued" and jobs["pass_b"]["held"]

    with app_session() as s:
        job_a = jobs["pass_a"]["job_id"]
        lease_id, nonce = str(uuid.uuid4()), uuid.uuid4().hex[:24]
        s.execute(
            text(
                "UPDATE app.execution_jobs SET status = 'dispatched', attempt_count = 1 WHERE job_id = CAST(:j AS uuid)"
            ),
            {"j": job_a},
        )
        s.execute(
            text(
                "INSERT INTO app.execution_leases (lease_id, job_id, attempt_number, nonce, worker_id, state, "
                "lease_expires_at, renewed_at) VALUES (CAST(:l AS uuid), CAST(:j AS uuid), 1, :n, 'fallback-vm', "
                "'active', clock_timestamp() + interval '120 seconds', clock_timestamp())"
            ),
            {"l": lease_id, "j": job_a, "n": nonce},
        )
        validation = control.submit_result(
            s,
            job_a,
            attempt_number=1,
            lease_id=lease_id,
            nonce=nonce,
            exit_code=0,
            output_text="ok",
            output_truncated=False,
            structured_result={"exit_code": 0, "points": 0},
            result_hash="rh-a",
            receipt_payload={"worker_id": "fallback-vm", "job_id": job_a},
        )
        assert validation["status"] == "accepted"
        judging.record_accepted_pass(
            s,
            job_id=job_a,
            attempt_number=1,
            pass_label="pass_a",
            submission_id=ctx["submission_id"],
            exit_code=0,
            structured_result={"exit_code": 0, "points": 0},
            output_text="ok",
            image_digest="img@sha256:" + "0" * 64,
            container_config_hash="cc",
            timing={},
            receipt_signature=validation["receipt_signature"],
            artifact_digest=ctx["artifact_sha256"],
        )
    jobs = _pass_jobs(ctx["submission_id"])
    assert not jobs["pass_b"]["held"], "pass_b must release only after pass_a is accepted"

    # pass_b accepted through the record path (fallback receipt signature).
    with app_session() as s:
        judging.record_accepted_pass(
            s,
            job_id=jobs["pass_b"]["job_id"],
            attempt_number=1,
            pass_label="pass_b",
            submission_id=ctx["submission_id"],
            exit_code=0,
            structured_result={"exit_code": 0, "points": 0},
            output_text="ok",
            image_digest="img@sha256:" + "0" * 64,
            container_config_hash="cc",
            timing={},
            receipt_signature=control.sign_receipt(
                {
                    "job_id": jobs["pass_b"]["job_id"],
                    "attempt_number": None,
                    "pass_label": "pass_b",
                    "submission_id": ctx["submission_id"],
                    "artifact_digest": ctx["artifact_sha256"],
                    "image_digest": "img@sha256:" + "0" * 64,
                    "container_config_hash": "cc",
                }
            ),
            artifact_digest=ctx["artifact_sha256"],
        )
        verdict = s.execute(
            text("SELECT verdict FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"),
            {"s": ctx["submission_id"]},
        ).scalar_one()
    assert verdict == "pass"  # finding 5c: verdict written at RUNTIME

    # finding 2: verification against the stored execution_results payload.
    with app_session() as s:
        assert judging.verify_pass_receipt(s, ctx["submission_id"], "pass_a") is True
        assert judging.verify_pass_receipt(s, ctx["submission_id"], "pass_b") is True
        # tamper the DERIVED pass-row signature: verification anchors on the
        # stored execution_results payload submit_result signed, so this must
        # NOT flip the verdict of the check.
        s.execute(
            text(
                "UPDATE app.judging_passes SET receipt_signature = 'deadbeef' "
                "WHERE submission_id = CAST(:s AS uuid) AND pass_label = 'pass_a'"
            ),
            {"s": ctx["submission_id"]},
        )
    with app_session() as s:
        assert judging.verify_pass_receipt(s, ctx["submission_id"], "pass_a") is True
        # tamper the AUTHORITATIVE anchor (stored result signature): both the
        # result-row and the pass-row cross-check now fail.
        s.execute(
            text(
                "UPDATE app.execution_results SET receipt_signature = 'deadbeef' "
                "WHERE job_id = CAST(:j AS uuid) AND status = 'accepted'"
            ),
            {"j": jobs["pass_a"]["job_id"]},
        )
    with app_session() as s:
        assert judging.verify_pass_receipt(s, ctx["submission_id"], "pass_a") is False
    # finding 5c: organizer sign-off works on the finalized verdict.
    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.judging_passes SET receipt_signature = :sig "
                "WHERE submission_id = CAST(:s AS uuid) AND pass_label = 'pass_a'"
            ),
            {"sig": validation["receipt_signature"], "s": ctx["submission_id"]},
        )
        out = judging.sign_official_run(s, ctx["submission_id"], reviewer_id=str(uuid.uuid4()))
        assert out["feedback_released"] is True


def test_materialization_failure_ceiling(client, monkeypatch):
    """Finding 26+7: a poison submission never aborts the scan, and repeated
    failures flip it to terminal 'failed' at the ceiling."""
    ctx = _fenced_submission(client)

    def _boom(*a, **k):
        raise artifacts.ArtifactValidationError("ARTIFACT_INVALID", details={"reason": "poison"})

    monkeypatch.setattr(artifacts, "reconstruct_workspace_state", _boom)
    for _ in range(artifacts.MATERIALIZATION_FAILURE_CEILING):
        assert artifacts.scan_materializations() == 0
    with app_session() as s:
        state = s.execute(
            text("SELECT materialization_state FROM app.submissions WHERE id = CAST(:s AS uuid)"),
            {"s": ctx["submission_id"]},
        ).scalar_one()
        attempts = s.execute(
            text(
                "SELECT count(*) FROM app.artifact_materializations WHERE submission_id = CAST(:s AS uuid) AND outcome = 'failed'"
            ),
            {"s": ctx["submission_id"]},
        ).scalar_one()
    assert state == "failed", "ceiling must flip the submission to terminal failed"
    assert int(attempts) >= artifacts.MATERIALIZATION_FAILURE_CEILING

    # a hard crash (non-ApiError) in one target is isolated and logged, not raised
    def _explode(session, submission_id):
        raise RuntimeError("poison target")

    monkeypatch.setattr(artifacts, "materialize_submission", _explode)
    with app_session() as s:
        s.execute(
            text("UPDATE app.submissions SET materialization_state = 'materializing' WHERE id = CAST(:s AS uuid)"),
            {"s": ctx["submission_id"]},
        )
    assert artifacts.scan_materializations() == 0  # no exception escapes the scan


def test_streaming_output_cap_kills_within_wall(execution_env):
    """Finding 6: the cap stops reading (kill on overflow) within the wall limit."""
    executor = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id="job-cap",
        attempt_number=1,
        lease_id="lease",
        nonce="nonce",
        artifact_ref="artifact:x",
        toolchain_profile_id="p",
        image_ref="x@sha256:" + "0" * 64,
        command=["python3", "-c", "import sys; sys.stdout.write('A' * 1_000_000)"],
        wall_limit_s=20,
        output_cap_bytes=1000,
    )
    result = executor.run_attempt(request)
    assert result.output_truncated is True
    body = result.output_text.replace("\n...[output truncated]...\n", "")
    assert len(body.encode("utf-8")) <= 1000, "the cap must stop the read (never buffer the whole stream)"
    assert result.resource_use["wall_s"] < 20
    # wall limit enforced by the watchdog
    slow = AttemptRequest(
        job_id="job-slow",
        attempt_number=1,
        lease_id="lease",
        nonce="nonce",
        artifact_ref="artifact:x",
        toolchain_profile_id="p",
        image_ref="x@sha256:" + "0" * 64,
        command=["python3", "-c", "import time; time.sleep(8); print('late')"],
        wall_limit_s=1,
        output_cap_bytes=1000,
    )
    slow_result = executor.run_attempt(slow)
    assert slow_result.timed_out is True
    assert slow_result.exit_code is None
    assert slow_result.resource_use["wall_s"] < 6


def test_toolchain_profile_all_optional_insert(seeded_db):
    """Finding 25: the all-optional documented pre-staging body must succeed."""
    with app_session() as s:
        out = control.record_toolchain_profile(s, toolchain_profile_id="tc-optional", toolchain_id="node20")
        assert out["status"] == "draft"
        row = (
            s.execute(
                text(
                    "SELECT base_image_digest_verified, wall_limit_official_s, wall_limit_practice_s "
                    "FROM app.toolchain_profiles WHERE toolchain_profile_id = 'tc-optional'"
                )
            )
            .mappings()
            .first()
        )
        assert row["base_image_digest_verified"] is False
        assert row["wall_limit_official_s"] == 60 and row["wall_limit_practice_s"] == 10


def test_preset_queue_bound_is_operative(seeded_db):
    """Finding 9: the preset (18), not the cap (72), is the operative bound."""
    assert settings.execution_queue_bound_preset < settings.execution_queue_bound_cap
    with app_session() as s:
        # saturate the preset bound: one more queued compute job must be refused
        with app_session() as setup:
            team = setup.execute(text("SELECT id FROM app.teams LIMIT 1")).scalar_one()
            event = setup.execute(text("SELECT id FROM app.events LIMIT 1")).scalar_one()
            for _ in range(settings.execution_queue_bound_preset):
                control.enqueue_execution_job(
                    setup,
                    event_id=str(event),
                    task_type="official_deterministic",
                    priority_class="P1_OFFICIAL_DETERMINISTIC",
                    team_id=str(team),
                )
        with pytest.raises(ApiError) as exc:
            control.check_practice_bounds(s, str(team))
        assert exc.value.code == "EXECUTION_QUEUE_FULL"


def test_requeue_endpoint_gates(client, organizer_client):
    """Finding 27 (backend half): organizer-gated requeue endpoint."""
    missing = "00000000-0000-7000-8000-000000000000"
    assert client.post(f"/v1/admin/execution/jobs/{missing}/requeue").status_code in (401, 403)
    r = organizer_client.post(f"/v1/admin/execution/jobs/{missing}/requeue")
    assert r.status_code == 404
    with app_session() as s:
        event = s.execute(text("SELECT id FROM app.events LIMIT 1")).scalar_one()
        job_id = control.enqueue_execution_job(
            s,
            event_id=str(event),
            task_type="artifact_verification",
            priority_class="P0_CORE",
            command_digest="d",
            command_spec={"command": ["true"]},
        )
        s.execute(
            text("UPDATE app.execution_jobs SET status = 'failed' WHERE job_id = CAST(:j AS uuid)"), {"j": job_id}
        )
    r = organizer_client.post(f"/v1/admin/execution/jobs/{job_id}/requeue")
    assert r.status_code == 200 and r.json()["requeued"] is True
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT status FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid)"), {"j": job_id}
            ).scalar_one()
            == "queued"
        )


def test_harness_endpoints_double_gated(client, organizer_client, monkeypatch):
    """Finding 34: /testing/* double-gated; state/resolve-conflict are real
    member surfaces."""
    assert client.get("/v1/testing/health").status_code in (401, 403)
    monkeypatch.setattr(settings, "allow_fault_injection", True)
    assert organizer_client.get("/v1/testing/health").status_code == 200
    r = organizer_client.get("/v1/testing/append-counts", params={"workspace_id": str(uuid.uuid4())})
    assert r.status_code == 200 and "counts" in r.json()
    monkeypatch.setattr(settings, "allow_fault_injection", False)
    assert organizer_client.get("/v1/testing/health").status_code == 403
    # real workspace surfaces: auth still required (no fault gate)
    assert client.get(f"/v1/workspaces/{uuid.uuid4()}/state").status_code in (401, 403)
