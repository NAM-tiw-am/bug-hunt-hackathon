"""Execution control-plane tests (v3.6 §10.4/§12.4-§12.7/§13): queue priority
official-first, single-slot serialization, one-active-lease constraint, lease
renewal/expiry on db_now arithmetic, stale-result rejection, attempt ceiling,
practice pre-emption + bounds, capacity state machine (20 s detection,
degraded/fallback modeling), and the §11.3 executor profile.
"""

from __future__ import annotations

import uuid as uuidlib
from pathlib import Path

import pytest
from app.config import settings
from app.db import app_session, db_now
from app.execution import control, executors
from app.execution.executors import AttemptRequest, SubprocessSandboxTestDouble
from conftest import login
from sqlalchemy import text

EVENT_ID_SQL = "SELECT id FROM app.events LIMIT 1"
FRESH_DIGEST = "sha256:" + "0" * 64


@pytest.fixture()
def exec_env(monkeypatch, seeded_db):
    """Execution enabled + dev-double executor (no real isolation; gated).

    Depends on seeded_db so the execution tables are truncated between tests
    (these tests drive the control plane directly, without the HTTP client)."""
    monkeypatch.setattr(settings, "execution_enabled", True)
    monkeypatch.setattr(settings, "execution_executor", "subprocess_sandbox")
    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.toolchain_profiles (toolchain_profile_id, toolchain_id, base_image_digest, "
                "base_image_digest_verified, command_template, status) "
                "VALUES ('node20', 'node20', 'localhost/bh-test@"
                + FRESH_DIGEST
                + "', true, 'python3 -c print(42)', 'ready') "
                "ON CONFLICT (toolchain_profile_id) DO UPDATE SET base_image_digest = EXCLUDED.base_image_digest, "
                "base_image_digest_verified = true, command_template = EXCLUDED.command_template, status = 'ready'"
            )
        )
        row = s.execute(text(EVENT_ID_SQL)).first()
    return {"event_id": str(row[0])}


def _env_event_id() -> str:
    with app_session() as s:
        return str(s.execute(text(EVENT_ID_SQL)).first()[0])


def _enqueue(
    task_type: str, priority: str, *, team_id: str | None = None, profile: str = "node20", command: list | None = None
) -> str:
    with app_session() as s:
        return control.enqueue_execution_job(
            s,
            event_id=_env_event_id(),
            task_type=task_type,
            priority_class=priority,
            team_id=team_id,
            toolchain_profile_id=profile,
            command_spec={"command": command or ["python3", "-c", "print('ok')"]},
        )


def _job(job_id: str) -> dict:
    with app_session() as s:
        row = (
            s.execute(text("SELECT * FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid)"), {"j": job_id})
            .mappings()
            .one()
        )
    return dict(row)


def _lease(job_id: str) -> dict:
    with app_session() as s:
        row = (
            s.execute(text("SELECT * FROM app.execution_leases WHERE job_id = CAST(:j AS uuid)"), {"j": job_id})
            .mappings()
            .first()
        )
    return dict(row) if row else {}


def _seeded_team_id() -> str:
    with app_session() as s:
        return str(s.execute(text("SELECT id FROM app.teams ORDER BY name LIMIT 1")).first()[0])


def _ready() -> None:
    """Mirror the worker leader-cycle order: heartbeat, then evaluate, then dispatch."""
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
        control.evaluate_capacity(s)


def _expire_lease(lease_id: str) -> None:
    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.execution_leases SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE lease_id = CAST(:l AS uuid)"
            ),
            {"l": lease_id},
        )


def _dispatch() -> dict | None:
    with app_session() as s:
        return control.dispatch_one(s)


# --- §12.4 priority + §13.1 single slot --------------------------------------------


def test_official_first_admission_before_practice(exec_env):
    practice = _enqueue("practice_command", "P2_PRACTICE")
    official = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    _ready()
    envelope = _dispatch()
    assert envelope is not None
    assert envelope["job_id"] == official
    assert envelope["task_type"] == "official_deterministic"
    assert _job(official)["status"] == "dispatched"
    assert _job(practice)["status"] == "queued"
    lease = _lease(official)
    assert lease["attempt_number"] == 1 and lease["nonce"] and lease["state"] == "active"


def test_single_slot_serialization_blocks_second_dispatch(exec_env):
    official = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    second = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    _ready()
    first = _dispatch()
    assert first is not None and first["job_id"] == official
    # §13.1: one slot; the second P1 job must stay queued
    assert _dispatch() is None
    assert _job(second)["status"] == "queued"


def test_practice_uses_slot_when_no_official_demand(exec_env):
    practice = _enqueue("practice_command", "P2_PRACTICE")
    _ready()
    envelope = _dispatch()
    assert envelope is not None and envelope["job_id"] == practice
    assert envelope["wall_limit_s"] == settings.execution_wall_limit_practice_s


def test_unready_toolchain_profile_fails_job_stably(exec_env):
    """§12.3/§10.6: a draft profile is never schedulable  -  stable TOOLCHAIN_UNAVAILABLE."""
    job = _enqueue("practice_command", "P2_PRACTICE", profile="python312")
    _ready()
    envelope = _dispatch()
    assert envelope is None
    assert _job(job)["status"] == "failed"
    with app_session() as s:
        events = s.execute(
            text("SELECT to_status, detail FROM app.execution_job_events WHERE job_id = CAST(:j AS uuid)"), {"j": job}
        ).all()
        assert any(st == "failed" and d.get("reason") == "TOOLCHAIN_UNAVAILABLE" for st, d in events)


def test_unavailable_capacity_queues_everything(exec_env):
    """§13.2: capacity unavailable -> dispatch stops; work stays durably queued."""
    job = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    with app_session() as s:
        # no heartbeat recorded: two missed heartbeats = unavailable
        control.evaluate_capacity(s)
    assert _dispatch() is None
    assert _job(job)["status"] == "queued"


# --- §12.5 leases -------------------------------------------------------------------


def test_one_active_lease_per_job_database_constraint(exec_env):
    """§10.4/§12.5: the database permits ONE valid active lease per job
    (partial unique index, migration 0019)."""
    job = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    _ready()
    envelope = _dispatch()
    assert envelope is not None
    with pytest.raises(Exception) as exc:
        with app_session() as s:
            s.execute(
                text(
                    "INSERT INTO app.execution_leases (lease_id, job_id, attempt_number, nonce, state, lease_expires_at) "
                    "VALUES (CAST(:l AS uuid), CAST(:j AS uuid), 2, :n, 'active', clock_timestamp() + interval '60 seconds')"
                ),
                {"l": str(uuidlib.uuid4()), "j": job, "n": "other-nonce"},
            )
    assert "uq_execution_leases_one_active" in str(exc.value)


def test_renew_lease_extends_and_mismatch_is_rejected(exec_env):
    job = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    _ready()
    envelope = _dispatch()
    assert envelope is not None
    with app_session() as s:
        result = control.renew_lease(s, job, envelope["lease_id"], envelope["nonce"])
    assert result["renewed"] is True
    renewed = _lease(job)
    assert renewed["renewed_at"] is not None
    with pytest.raises(Exception) as exc:
        with app_session() as s:
            control.renew_lease(s, job, envelope["lease_id"], "wrong-nonce")
    assert exc.value.code == "LEASE_MISMATCH"
    with pytest.raises(Exception) as exc:
        with app_session() as s:
            control.renew_lease(s, job, str(uuidlib.uuid4()), envelope["nonce"])
    assert exc.value.code == "LEASE_MISMATCH"


def test_expired_lease_sweep_requeues_with_new_attempt(exec_env):
    """§10.4: worker disappearance expires the lease and requeues the same
    job identity with a new attempt number; output from an expired attempt
    cannot be accepted (stale)."""
    job = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    _ready()
    envelope = _dispatch()
    assert envelope is not None
    _expire_lease(envelope["lease_id"])
    with app_session() as s:
        summary = control.sweep_leases(s)
    assert summary["expired_leases"] == 1 and summary["requeued_jobs"] == 1
    assert _job(job)["status"] == "queued"
    assert _lease(job)["state"] == "expired"
    # a late result from the expired lease is stale audit evidence (§12.6)
    with app_session() as s:
        validation = control.submit_result(
            s,
            job,
            attempt_number=1,
            lease_id=envelope["lease_id"],
            nonce=envelope["nonce"],
            exit_code=0,
            output_text="late output",
            output_truncated=False,
            structured_result={},
            result_hash="0" * 64,
        )
    assert validation["status"] == "stale"
    assert _job(job)["status"] == "queued"
    with app_session() as s:
        row = s.execute(
            text(
                "SELECT status, output_text FROM app.execution_results WHERE job_id = CAST(:j AS uuid) AND attempt_number = 1"
            ),
            {"j": job},
        ).first()
        assert row[0] == "stale" and row[1] == "late output"


def test_stale_result_nonce_mismatch_never_accepted(exec_env):
    job = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    _ready()
    envelope = _dispatch()
    assert envelope is not None
    with app_session() as s:
        validation = control.submit_result(
            s,
            job,
            attempt_number=1,
            lease_id=envelope["lease_id"],
            nonce="forged-nonce",
            exit_code=0,
            output_text="forged",
            output_truncated=False,
            structured_result={},
            result_hash="0" * 64,
        )
    assert validation["status"] == "stale" and validation["stale_reason"] == "lease_nonce_mismatch"
    assert _job(job)["status"] == "dispatched"  # unchanged; sweep will recover it


def test_attempt_ceiling_four_then_needs_review(exec_env):
    """§10.4/§12.6: four attempts maximum, exhaustion -> needs_review."""
    job = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    for attempt in range(1, settings.execution_attempt_ceiling):
        _ready()
        envelope = _dispatch()
        assert envelope is not None and envelope["attempt_number"] == attempt
        _expire_lease(envelope["lease_id"])
        with app_session() as s:
            summary = control.sweep_leases(s)
        assert summary["requeued_jobs"] == 1
    assert _job(job)["attempt_count"] == settings.execution_attempt_ceiling - 1
    # the 4th attempt: dispatch, expire, sweep -> needs_review (ceiling reached)
    _ready()
    envelope = _dispatch()
    assert envelope is not None and envelope["attempt_number"] == settings.execution_attempt_ceiling
    _expire_lease(envelope["lease_id"])
    with app_session() as s:
        summary = control.sweep_leases(s)
    assert summary["needs_review"] == 1
    assert _job(job)["status"] == "needs_review"
    # a needs_review job is never dispatched again
    assert _dispatch() is None


def test_accepted_result_on_valid_lease(exec_env):
    """§12.6 result validation fields + signed receipt + provenance record."""
    job = _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    _ready()
    envelope = _dispatch()
    assert envelope is not None
    receipt = {"worker_id": "fallback-vm", "artifact_digest": "abc", "runtime_image_digest": "img"}
    with app_session() as s:
        now = db_now(s)
        validation = control.submit_result(
            s,
            job,
            attempt_number=1,
            lease_id=envelope["lease_id"],
            nonce=envelope["nonce"],
            exit_code=0,
            output_text="tests passed",
            output_truncated=False,
            structured_result={"verdict": "pass"},
            result_hash="1" * 64,
            receipt_payload=receipt,
            provenance={"worker_id": "fallback-vm", "container_config_hash": "cc", "runtime_image_digest": "img"},
            now=now,
        )
    assert validation["status"] == "accepted"
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT status, exit_code, receipt_signature, receipt_payload, accepted_at, validation FROM app.execution_results WHERE job_id = CAST(:j AS uuid)"
                ),
                {"j": job},
            )
            .mappings()
            .first()
        )
        assert row["status"] == "accepted" and row["exit_code"] == 0 and row["accepted_at"] is not None
        # the signed receipt (§12.6) binds job/attempt/lease/nonce to the
        # result: the VPS verifies the signature over the stored payload
        stored_receipt = dict(row["receipt_payload"])
        assert control.verify_receipt(stored_receipt, row["receipt_signature"]) is True
        assert stored_receipt["attempt_number"] == 1 and stored_receipt["nonce"] == envelope["nonce"]
        assert (
            control.verify_receipt({**stored_receipt, "runtime_image_digest": "tampered"}, row["receipt_signature"])
            is False
        )
        assert row["validation"]["stale_reason"] is None
        prov = s.execute(
            text(
                "SELECT canonical_result_hash, container_config_hash FROM app.execution_provenance WHERE job_id = CAST(:j AS uuid)"
            ),
            {"j": job},
        ).first()
        assert prov is not None and prov[1] == "cc"
        assert _lease(job)["state"] == "completed"
        assert _job(job)["status"] == "accepted"


# --- §12.4 official-first pre-emption -----------------------------------------------


def test_preemption_cancels_active_practice_when_official_arrives(exec_env):
    practice = _enqueue("practice_command", "P2_PRACTICE")
    _ready()
    envelope = _dispatch()
    assert envelope is not None and envelope["task_type"] == "practice_command"
    _enqueue("official_deterministic", "P1_OFFICIAL_DETERMINISTIC")
    with app_session() as s:
        cancelled = control.preempt_practice_for_official(s)
    assert cancelled == 1
    assert _job(practice)["status"] == "cancelled"
    assert _lease(practice)["state"] == "revoked"
    with app_session() as s:
        events = s.execute(
            text("SELECT to_status FROM app.execution_job_events WHERE job_id = CAST(:j AS uuid)"), {"j": practice}
        ).all()
        assert "cancelled" in {e[0] for e in events}


# --- §13.3 queue bounds --------------------------------------------------------------


def test_practice_bounds_one_inflight_one_queued_per_team(exec_env):
    """§13.3: a team holds at most ONE queued practice while another is
    in-flight  -  the pair (in-flight, queued) is the per-team limit."""
    team = _seeded_team_id()
    first = _enqueue("practice_command", "P2_PRACTICE", team_id=team)
    with app_session() as s:
        control.check_practice_bounds(s, team)  # 1 queued, nothing in flight
    second = _enqueue("practice_command", "P2_PRACTICE", team_id=team)
    with app_session() as s:
        with pytest.raises(Exception) as exc:
            control.check_practice_bounds(s, team)  # 2 queued: no third slot
    assert exc.value.code == "EXECUTION_ALREADY_QUEUED"
    _ready()
    envelope = _dispatch()  # first job leaves the queue (in-flight)
    assert envelope is not None and envelope["job_id"] == first
    with app_session() as s:
        # one in-flight + one queued: the pair is complete
        with pytest.raises(Exception) as exc:
            control.check_practice_bounds(s, team)
    assert exc.value.code == "EXECUTION_ALREADY_QUEUED"
    assert first and second


def test_global_queue_bound_cap(exec_env, monkeypatch):
    """§13.3: the global queued-compute bound (18 preset / 72 cap sizing,
    tightened here) rejects the next queued job regardless of team."""
    monkeypatch.setattr(settings, "execution_queue_bound_cap", 2)
    team_a, team_b = _seeded_team_id(), None
    with app_session() as s:
        team_b = str(s.execute(text("SELECT id FROM app.teams ORDER BY name DESC LIMIT 1")).first()[0])
    with app_session() as s:
        control.enqueue_execution_job(
            s,
            event_id=_env_event_id(),
            task_type="practice_command",
            priority_class="P2_PRACTICE",
            team_id=team_a,
            toolchain_profile_id="node20",
            command_spec={"command": ["python3", "-c", "print(1)"]},
        )
        # per-team rule passes for the first queued job...
        control.check_practice_bounds(s, team_a)
        control.enqueue_execution_job(
            s,
            event_id=_env_event_id(),
            task_type="practice_command",
            priority_class="P2_PRACTICE",
            team_id=team_b,
            toolchain_profile_id="node20",
            command_spec={"command": ["python3", "-c", "print(1)"]},
        )
        # ...but the global bound is now full for any team
        with pytest.raises(Exception) as exc:
            control.check_practice_bounds(s, team_b)
    assert exc.value.code == "EXECUTION_QUEUE_FULL"


# --- §13.2 capacity state machine -----------------------------------------------------


def _insert_laptop(worker_id: str, slots: int, key: str = "node20", fresh: bool = True) -> None:
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.execution_workers (worker_id, vm_role, compute_state, execution_slots, "
                "no_inference_attested, last_heartbeat_at) "
                "VALUES (:w, 'laptop', 'ready', :s, true, CASE WHEN :f THEN clock_timestamp() ELSE clock_timestamp() - interval '60 seconds' END) "
                "ON CONFLICT (worker_id) DO UPDATE SET compute_state = 'ready', execution_slots = :s, last_heartbeat_at = "
                "CASE WHEN :f THEN clock_timestamp() ELSE clock_timestamp() - interval '60 seconds' END"
            ),
            {"w": worker_id, "s": slots, "f": fresh},
        )
        s.execute(
            text(
                "INSERT INTO app.execution_worker_capabilities (worker_id, toolchain_key, image_digest, verified) "
                "VALUES (:w, :k, 'localhost/x@" + FRESH_DIGEST + "', true) "
                "ON CONFLICT (worker_id, toolchain_key) DO UPDATE SET verified = true"
            ),
            {"w": worker_id, "k": key},
        )


def test_capacity_states_with_laptops_absent_normal_means_healthy_fallback(exec_env, monkeypatch):
    """§13.1/§13.2: laptops treated as absent while the tier is disabled;
    normal = healthy fallback; two missed 10 s heartbeats (~20 s) -> unavailable."""
    monkeypatch.setattr(settings, "laptop_tier_enabled", False)
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
        state = control.evaluate_capacity(s)
        assert state["global"] == "normal"
        # heartbeat goes stale: 20+ s detection
        s.execute(
            text(
                "UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '21 seconds' WHERE worker_id = 'fallback-vm'"
            )
        )
        state = control.evaluate_capacity(s)
        assert state["global"] == "unavailable"
    with app_session() as s:
        rows = s.execute(text("SELECT scope, scope_key, state FROM app.execution_capacity_state")).all()
        assert all(r[2] == "unavailable" for r in rows)


def test_capacity_19s_heartbeat_still_healthy(exec_env):
    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '19 seconds' WHERE worker_id = 'fallback-vm'"
            )
        )
        assert control.fallback_healthy(s) is True
        s.execute(
            text(
                "UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '21 seconds' WHERE worker_id = 'fallback-vm'"
            )
        )
        assert control.fallback_healthy(s) is False


def test_capacity_states_laptop_tier_modeled(exec_env, monkeypatch):
    """Dormant-but-modeled O18 semantics: ready laptops -> normal; loss ->
    fallback (healthy fallback absorbs); loss of both -> unavailable; partial
    loss -> degraded below the approved reserve."""
    monkeypatch.setattr(settings, "laptop_tier_enabled", True)
    _insert_laptop("laptop-1", slots=2)
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
        state = control.evaluate_capacity(s)
    assert state["global"] == "normal"
    assert state["keys"]["node20"]["state"] == "normal"
    assert state["keys"]["node20"]["approved_reserve"] >= 1  # §12.4 R_key = min(C, ceil(0.8C))

    # laptop disappears: no laptop capacity, healthy fallback -> fallback state
    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '60 seconds' WHERE worker_id = 'laptop-1'"
            )
        )
        state = control.evaluate_capacity(s)
    assert state["global"] == "fallback"
    assert state["keys"]["node20"]["state"] == "fallback"

    # fallback also lost -> unavailable (two missed heartbeats, ~20 s)
    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '21 seconds' WHERE worker_id = 'fallback-vm'"
            )
        )
        state = control.evaluate_capacity(s)
    assert state["global"] == "unavailable"

    # laptop returns at REDUCED capacity: below the approved reserve -> degraded
    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() WHERE worker_id = 'fallback-vm'"
            )
        )
        s.execute(
            text(
                "UPDATE app.execution_workers SET execution_slots = 1, last_heartbeat_at = clock_timestamp() WHERE worker_id = 'laptop-1'"
            )
        )
        state = control.evaluate_capacity(s)
    assert state["keys"]["node20"]["state"] == "degraded"
    assert state["global"] == "degraded"


# --- executor profile (§11.3) ----------------------------------------------------------


def test_podman_profile_argument_set(monkeypatch, tmp_path):
    """The §11.3 isolation profile flags, testable without a container runtime.
    The legacy direct-host-path bind source is accepted only inside the
    authorized bundle/artifact base directories (containment finding)."""
    from app.errors import ApiError

    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path))
    contained = tmp_path / "artifact"
    contained.mkdir()
    podman = executors.PodmanProfile()
    request = AttemptRequest(
        job_id="j",
        attempt_number=1,
        lease_id="l",
        nonce="n",
        artifact_ref=str(contained),
        toolchain_profile_id="node20",
        image_ref="registry.example/node20@" + FRESH_DIGEST,
        command=["python3", "-c", "print(1)"],
        wall_limit_s=60,
        output_cap_bytes=1024 * 1024,
    )
    args = podman.container_args(request)
    joined = " ".join(args)
    for flag in (
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=128",
        "--memory=1073741824",
        "--cpus=1",
        "--tmpfs=/tmp:",
        "--user=",
        "--ulimit=core=0",
    ):
        assert flag in joined, flag
    # verified submission bytes mounted read-only; no docker socket / host home
    assert "/workspace:ro" in joined and "docker.sock" not in joined and "/home" not in joined
    # §9 step 7: an unpinned image (no digest) never runs
    unpinned = AttemptRequest(
        job_id="j",
        attempt_number=1,
        lease_id="l",
        nonce="n",
        artifact_ref=str(contained),
        toolchain_profile_id="node20",
        image_ref="node:20",
        command=["x"],
        wall_limit_s=60,
        output_cap_bytes=1024,
    )
    with pytest.raises(ApiError):
        podman.container_args(unpinned)
    # a direct path outside the authorized bases is refused (finding: the
    # executor must never bind-mount /, /etc or the host repo read-only)
    outside = AttemptRequest(
        job_id="j",
        attempt_number=1,
        lease_id="l",
        nonce="n",
        artifact_ref="/srv/artifact",
        toolchain_profile_id="node20",
        image_ref="registry.example/node20@" + FRESH_DIGEST,
        command=["python3", "-c", "print(1)"],
        wall_limit_s=60,
        output_cap_bytes=1024 * 1024,
    )
    with pytest.raises(ApiError) as exc:
        podman.container_args(outside)
    assert exc.value.code == "VALIDATION_ERROR"


def test_subprocess_double_refuses_without_gate(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_local_runner", False)
    double = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id="j",
        attempt_number=1,
        lease_id="l",
        nonce="n",
        artifact_ref="a",
        toolchain_profile_id="p",
        image_ref="dev",
        command=["true"],
        wall_limit_s=5,
        output_cap_bytes=1024,
    )
    with pytest.raises(Exception) as exc:
        double.run_attempt(request)
    assert exc.value.code == "EXECUTION_DISABLED"


def test_subprocess_double_output_cap_and_truncation_marker(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)
    double = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id=str(uuidlib.uuid4()),
        attempt_number=1,
        lease_id="l",
        nonce="n",
        artifact_ref="a",
        toolchain_profile_id="p",
        image_ref="dev",
        command=["python3", "-c", "print('x' * 500000)"],
        wall_limit_s=15,
        output_cap_bytes=1024,
    )
    result = double.run_attempt(request)
    assert result.output_truncated is True
    assert len(result.output_text.encode()) <= 1024 + len(executors.TRUNCATION_MARKER.encode())
    assert executors.TRUNCATION_MARKER in result.output_text


def test_subprocess_double_wall_limit(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)
    double = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id=str(uuidlib.uuid4()),
        attempt_number=1,
        lease_id="l",
        nonce="n",
        artifact_ref="a",
        toolchain_profile_id="p",
        image_ref="dev",
        command=["python3", "-c", "import time; time.sleep(3)"],
        wall_limit_s=1,
        output_cap_bytes=4096,
    )
    result = double.run_attempt(request)
    assert result.timed_out is True and result.exit_code is None


def test_admin_health_view_fields(exec_env, client):
    """§15.5: the organizer dashboard exposes capacity state, queue age, drain
    estimate, fallback slot status and advisory health."""
    oc = login(client, "organizer@example.com")
    organizer = client.app
    from fastapi.testclient import TestClient

    oclient = TestClient(organizer)
    oclient.headers.update({"Authorization": f"Bearer {oc['access_token']}"})
    r = oclient.get("/v1/admin/execution/health")
    assert r.status_code == 200, r.text
    body = r.json()
    for field in ("capacity", "queue", "fallback_slot", "official_drain_estimate", "advisory", "workers"):
        assert field in body, field
    assert body["capacity"]["global"] in ("normal", "degraded", "fallback", "unavailable")
    # the fallback heartbeat drill endpoint records on the DB clock
    r = oclient.post("/v1/admin/execution/fallback/heartbeat")
    assert r.status_code == 200 and r.json()["heartbeat"] == "recorded"


# --- review-wave regression tests (resolver, judge block, merged profile status, cancel) ---


def test_resolver_materializes_artifact_bundle(exec_env):
    """Finding (artifact resolver): an artifact:<sha256> reference resolves to a
    fresh host directory holding the stored bundle's file map."""
    import os
    import tempfile

    from app import artifacts

    files = {
        "src/a.py": {"content": "print(1)\n", "mode": "100644"},
        "docs/readme.md": {"content": "hi", "mode": "100644"},
    }
    manifest = artifacts.build_manifest(artifacts.validate_canonical_file_map(files))
    with app_session() as s:
        digest, _len = artifacts.store_artifact_object(s, artifacts.artifact_bundle_bytes(files, manifest))
        base = tempfile.mkdtemp(prefix="resolver-test-")
        import app.config as cfg

        cfg.settings.execution_bundle_tmp_dir = base
        try:
            resolved = control.resolve_attempt_bundle(s, input_reference=f"artifact:{digest}")
            assert resolved and os.path.isdir(resolved)
            assert (os.path.basename(resolved)).startswith("bh-attempt-")
            with open(os.path.join(resolved, "src/a.py")) as fh:
                assert fh.read() == "print(1)\n"
            with open(os.path.join(resolved, "docs/readme.md")) as fh:
                assert fh.read() == "hi"
            control.cleanup_bundle_dir(resolved)
            assert not os.path.exists(resolved)
        finally:
            cfg.settings.execution_bundle_tmp_dir = ""


def test_dispatch_rejects_unresolvable_reference(exec_env):
    """Finding (artifact resolver): an unresolvable input reference refuses
    dispatch and follows the TOOLCHAIN_UNAVAILABLE terminal path."""
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        event_id = str(s.execute(text(EVENT_ID_SQL)).first()[0])
        job_id = control.enqueue_execution_job(
            s,
            event_id=event_id,
            task_type="official_deterministic",
            priority_class="P1_OFFICIAL_DETERMINISTIC",
            toolchain_profile_id="node20",
            command_spec={"command": ["python3", "-c", "print(1)"]},
            input_reference="artifact:" + "f" * 64,
        )
    _ready()
    assert _dispatch() is None
    assert _job(job_id)["status"] == "failed"
    with app_session() as s:
        events = s.execute(
            text("SELECT to_status, detail FROM app.execution_job_events WHERE job_id = CAST(:j AS uuid)"),
            {"j": job_id},
        ).all()
        assert any(st == "failed" and d.get("reason") == "UNRESOLVABLE_INPUT" for st, d in events)


def test_resolver_rejects_direct_host_path_outside_authorized_bases(exec_env):
    """Finding (legacy path containment): a direct /host/path input reference
    is accepted only inside the configured bundle base dir / artifact store;
    /, /etc or the host repo would otherwise be mounted read-only."""
    import tempfile

    from app.errors import ApiError

    base = tempfile.mkdtemp(prefix="resolver-containment-")
    import app.config as cfg

    cfg.settings.execution_bundle_tmp_dir = base
    try:
        with app_session() as s:
            for bad in ("/", "/etc", str(Path(__file__).resolve().parent.parent)):
                with pytest.raises(ApiError) as exc:
                    control.resolve_attempt_bundle(s, input_reference=bad)
                assert exc.value.code == "VALIDATION_ERROR", bad
        # a path inside the authorized bundle base resolves unchanged
        allowed = Path(base) / "prebuilt"
        allowed.mkdir()
        with app_session() as s:
            assert control.resolve_attempt_bundle(s, input_reference=str(allowed)) == str(allowed)
    finally:
        cfg.settings.execution_bundle_tmp_dir = ""
    # dispatch-side: the out-of-bounds direct path follows the terminal
    # UNRESOLVABLE_INPUT path instead of reaching container_args
    with app_session() as s:
        event_id = str(s.execute(text(EVENT_ID_SQL)).first()[0])
        job_id = control.enqueue_execution_job(
            s,
            event_id=event_id,
            task_type="official_deterministic",
            priority_class="P1_OFFICIAL_DETERMINISTIC",
            toolchain_profile_id="node20",
            command_spec={"command": ["python3", "-c", "print(1)"]},
            input_reference="/etc",
        )
    _ready()
    assert _dispatch() is None
    assert _job(job_id)["status"] == "failed"
    with app_session() as s:
        events = s.execute(
            text("SELECT to_status, detail FROM app.execution_job_events WHERE job_id = CAST(:j AS uuid)"),
            {"j": job_id},
        ).all()
        assert any(st == "failed" and d.get("reason") == "UNRESOLVABLE_INPUT" for st, d in events)


def test_dispatch_ceiling_check_runs_before_bundle_resolution(exec_env, monkeypatch):
    """Finding (bundle leak): the attempt-ceiling refusal happens BEFORE the
    input bundle is materialized, so a ceiling-exceeded dispatch never leaves
    a bh-attempt-* directory behind on the host."""
    import os
    import tempfile

    from app import artifacts

    base = tempfile.mkdtemp(prefix="ceiling-bundle-base-")
    monkeypatch.setattr(settings, "execution_bundle_tmp_dir", base)
    files = {"src/a.py": {"content": "print(1)\n", "mode": "100644"}}
    manifest = artifacts.build_manifest(artifacts.validate_canonical_file_map(files))
    with app_session() as s:
        digest, _len = artifacts.store_artifact_object(s, artifacts.artifact_bundle_bytes(files, manifest))
        event_id = str(s.execute(text(EVENT_ID_SQL)).first()[0])
        job_id = control.enqueue_execution_job(
            s,
            event_id=event_id,
            task_type="official_deterministic",
            priority_class="P1_OFFICIAL_DETERMINISTIC",
            toolchain_profile_id="node20",
            command_spec={"command": ["python3", "-c", "print(1)"]},
            input_reference=f"artifact:{digest}",
        )
        # the next attempt would exceed the ceiling
        s.execute(
            text("UPDATE app.execution_jobs SET attempt_count = :c WHERE job_id = CAST(:j AS uuid)"),
            {"c": settings.execution_attempt_ceiling, "j": job_id},
        )
    _ready()
    assert _dispatch() is None
    assert _job(job_id)["status"] == "needs_review"
    # no bundle directory was materialized for the refused dispatch
    assert [n for n in os.listdir(base) if n.startswith("bh-attempt-")] == []


def test_dev_double_runs_in_resolved_bundle_dir(monkeypatch):
    """Finding (artifact resolver): the dev double mounts the resolved dir as
    the attempt working directory (its /workspace bind analog)."""
    import tempfile

    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)
    bundle = tempfile.mkdtemp(prefix="bh-attempt-test-")
    double = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id=str(uuidlib.uuid4()),
        attempt_number=1,
        lease_id="l",
        nonce="n",
        artifact_ref="artifact:x",
        bundle_host_dir=bundle,
        toolchain_profile_id="p",
        image_ref="dev",
        command=["python3", "-c", "import os; print(os.getcwd())"],
        wall_limit_s=10,
        output_cap_bytes=4096,
    )
    result = double.run_attempt(request)
    assert result.structured_output is None
    assert double.last_invocation["cwd"] == bundle
    assert result.output_text.strip() == bundle


def test_judge_block_contract_validation():
    """Finding (per_test/points contract): points must be int >= 0 (no bools),
    per_test values must be dicts with a verdict string; invalid keys are
    dropped, valid ones kept, and a non-JSON tail is ignored."""
    from app.execution.executors import parse_judge_block, validate_judge_block

    assert validate_judge_block({"points": 7, "per_test": {"t1": {"verdict": "pass"}}}) == {
        "points": 7,
        "per_test": {"t1": {"verdict": "pass"}},
    }
    assert validate_judge_block({"points": True}) is None
    assert validate_judge_block({"points": -1}) is None
    assert validate_judge_block({"per_test": {"t1": {"verdict": ""}}}) is None
    assert validate_judge_block({"per_test": {"t1": "pass"}}) is None
    assert validate_judge_block({"per_test": {}}) is None
    assert parse_judge_block(
        "noise\n" + __import__("json").dumps({"points": 3, "per_test": {"t1": {"verdict": "fail"}}})
    ) == {"points": 3, "per_test": {"t1": {"verdict": "fail"}}}
    assert parse_judge_block("plain output") is None
    assert parse_judge_block(__import__("json").dumps({"exit_code": 0})) is None  # no judge keys -> None


def test_toolchain_partial_update_stays_ready(exec_env):
    """Finding (partial update): completeness is computed from the POST-merge
    row; a partial update (only env_allowlist) keeps a ready profile ready."""
    from app.db import app_session

    with app_session() as s:
        control.record_toolchain_profile(
            s,
            toolchain_profile_id="tc-partial",
            toolchain_id="node20",
            base_image_digest="localhost/x@" + FRESH_DIGEST,
            digest_verified=True,
            command_template="python3 -c print(1)",
        )
        out = control.record_toolchain_profile(
            s, toolchain_profile_id="tc-partial", toolchain_id="node20", env_allowlist=["PATH"]
        )
        assert out["status"] == "ready", out
        row = (
            s.execute(
                text(
                    "SELECT status, env_allowlist, base_image_digest FROM app.toolchain_profiles WHERE toolchain_profile_id = 'tc-partial'"
                )
            )
            .mappings()
            .first()
        )
        assert row["status"] == "ready"
        assert row["base_image_digest"] == "localhost/x@" + FRESH_DIGEST


def test_cancel_route_refuses_queued_job(exec_env, client, monkeypatch):
    """Finding (cancellation route): an organizer cancel marks a queued job
    cancelled and dispatch refuses it; running attempts are not killed
    in-process (stale-result rejection enforces cancellation logically)."""
    from fastapi.testclient import TestClient

    oc = login(client, "organizer@example.com")
    oclient = TestClient(client.app)
    oclient.headers.update({"Authorization": f"Bearer {oc['access_token']}"})
    # no token -> 401/403
    unauth = client.post(f"/v1/execution/jobs/{uuidlib.uuid4()}/cancel", json={})
    assert unauth.status_code == 401 and unauth.json()["error"]["code"] == "AUTH_TOKEN_EXPIRED", unauth.text
    job = _enqueue("practice_command", "P2_PRACTICE")
    r = oclient.post(f"/v1/execution/jobs/{job}/cancel", json={"reason": "drill-cancel"})
    assert r.status_code == 200 and r.json()["cancelled"] is True, r.text
    assert _job(job)["status"] == "cancelled"
    _ready()
    assert _dispatch() is None  # the cancelled job is never dispatched
    # already-terminal cancel is a no-op answer
    r2 = oclient.post(f"/v1/execution/jobs/{job}/cancel", json={})
    assert r2.status_code == 200 and r2.json()["cancelled"] is False


# --- REM-002 review M-7/M-8 (+ reviewer follow-ups): lock order + lease TTL ---


def test_submit_paths_lock_stage_before_pointer():
    """M-7 + reviewer follow-up: BOTH submit paths (manual levels submit and
    the legacy auto-submit scanner) must take the stage row lock BEFORE the
    participant pointer lock — the same order as the workspace fence. The
    reviewer found the follow-up inversion (auto_submit locked pointer first)
    recreated the deadline-rush AB-BA M-7 was filed against; this pins the
    order so any future flip fails CI instead of deadlocking in production.

    PR #72 merge resolution (2026-12-04): the fence is pinned too. A merge
    once left the fence locking member pointers BEFORE the stage row while
    both sibling paths locked stage first — re-creating the AB-BA window
    across the two families. submit_workspace_level must contain NO
    participant_pointers FOR UPDATE of its own (the member pointer locks all
    live in _close_team_level, which runs after the stage and workspace
    locks), and _close_team_level must keep locking the member pointers in
    sorted order with the DB-4 event-scoped predicate.
    """
    import ast as _ast
    import pathlib as _pl

    def _order(module_path: str, func_name: str) -> tuple[int, int]:
        src = _pl.Path(module_path).read_text(encoding="utf-8")
        tree = _ast.parse(src)
        func = next(n for n in _ast.walk(tree) if isinstance(n, _ast.FunctionDef) and n.name == func_name)
        stage_line = pointer_line = -1
        for node in _ast.walk(func):
            if (
                isinstance(node, _ast.Constant)
                and isinstance(node.value, str)
                and "FROM app.stages" in node.value
                and "FOR UPDATE" in node.value
            ):
                stage_line = max(stage_line, node.lineno)
            if (
                isinstance(node, _ast.Call)
                and isinstance(node.func, _ast.Attribute)
                and node.func.attr == "get_pointer_for_update"
            ):
                pointer_line = max(pointer_line, node.lineno)
        assert stage_line > 0 and pointer_line > 0, f"{module_path}:{func_name} lost one of the locks"
        return stage_line, pointer_line

    stage, pointer = _order("app/routers/levels.py", "submit_level")
    assert stage < pointer, (
        f"levels.submit_level locks pointer (line {pointer}) before stage (line {stage}) — AB-BA vs the fence"
    )
    stage, pointer = _order("app/auto_submit.py", "_auto_submit_one")
    assert stage < pointer, (
        f"auto_submit._auto_submit_one locks pointer (line {pointer}) before stage (line {stage}) — AB-BA vs the fence"
    )

    def _func_def(module_path: str, func_name: str):
        src = _pl.Path(module_path).read_text(encoding="utf-8")
        tree = _ast.parse(src)
        return next(n for n in _ast.walk(tree) if isinstance(n, _ast.FunctionDef) and n.name == func_name)

    ws_mod = "app/workspace_submissions.py"
    fence = _func_def(ws_mod, "submit_workspace_level")
    fence_ptr_locks = [
        node
        for node in _ast.walk(fence)
        if isinstance(node, _ast.Constant)
        and isinstance(node.value, str)
        and "FROM app.participant_pointers" in node.value
        and "FOR UPDATE" in node.value
    ]
    assert not fence_ptr_locks, (
        "submit_workspace_level locks participant_pointers FOR UPDATE itself "
        f"(first at line {fence_ptr_locks[0].lineno}) — the fence must lock the stage row "
        "first and the member pointers only inside _close_team_level, or it re-creates "
        "the deadline-rush AB-BA deadlock against levels.py submit and the auto-submit scanner"
    )
    closer = _func_def(ws_mod, "_close_team_level")
    closer_ptr_locks = [
        node
        for node in _ast.walk(closer)
        if isinstance(node, _ast.Constant)
        and isinstance(node.value, str)
        and "FROM app.participant_pointers" in node.value
        and "FOR UPDATE" in node.value
    ]
    assert closer_ptr_locks, "_close_team_level lost its member pointer locks"
    for node in closer_ptr_locks:
        assert "event_id = CAST(:e AS uuid)" in node.value or "event_id = CAST(:ev AS uuid)" in node.value, (
            f"_close_team_level pointer lock at line {node.lineno} lost the DB-4 event scope"
        )


def test_lease_ttl_derives_from_wall_limit():
    """M-8: the dispatch lease TTL must cover the ATTEMPT — max(base, 3*p95,
    wall + base) — so a staff-configured 3600 s wall cannot have its attempt
    recorded stale mid-run and requeued into the attempt ceiling."""
    from datetime import UTC, datetime

    from app.config import settings
    from app.execution.control import _lease_ttl

    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    base = settings.execution_lease_ttl_s

    ttl = _lease_ttl(now)
    assert (ttl - now).total_seconds() == base

    ttl = _lease_ttl(now, wall_limit_s=3600)
    assert (ttl - now).total_seconds() == 3600 + base, "a 3600 s wall must outlive the attempt plus the base margin"

    ttl = _lease_ttl(now, measured_p95_s=100.0)
    assert (ttl - now).total_seconds() == max(base, 300)

    ttl = _lease_ttl(now, measured_p95_s=100.0, wall_limit_s=60)
    assert (ttl - now).total_seconds() == max(base, 300, 60 + base)
