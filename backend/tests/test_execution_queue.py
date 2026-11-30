"""Execution control-plane tests (v3.6 §10.4/§12.4-§12.7/§13): queue priority
official-first, single-slot serialization, one-active-lease constraint, lease
renewal/expiry on db_now arithmetic, stale-result rejection, attempt ceiling,
practice pre-emption + bounds, capacity state machine (20 s detection,
degraded/fallback modeling), and the §11.3 executor profile.
"""

from __future__ import annotations

import uuid as uuidlib

import pytest
from app.config import settings
from app.db import app_session, db_now
from app.execution import control, executors
from app.execution.executors import AttemptRequest, SubprocessSandboxTestDouble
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
                "VALUES ('node20', 'node20', 'localhost/bh-test@" + FRESH_DIGEST + "', true, 'python3 -c print(42)', 'ready') "
                "ON CONFLICT (toolchain_profile_id) DO UPDATE SET base_image_digest = EXCLUDED.base_image_digest, "
                "base_image_digest_verified = true, command_template = EXCLUDED.command_template, status = 'ready'"
            )
        )
        row = s.execute(text(EVENT_ID_SQL)).first()
    return {"event_id": str(row[0])}


def _env_event_id() -> str:
    with app_session() as s:
        return str(s.execute(text(EVENT_ID_SQL)).first()[0])


def _enqueue(task_type: str, priority: str, *, team_id: str | None = None, profile: str = "node20", command: list | None = None) -> str:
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
        row = s.execute(text("SELECT * FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid)"), {"j": job_id}).mappings().one()
    return dict(row)


def _lease(job_id: str) -> dict:
    with app_session() as s:
        row = s.execute(text("SELECT * FROM app.execution_leases WHERE job_id = CAST(:j AS uuid)"), {"j": job_id}).mappings().first()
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
            text("UPDATE app.execution_leases SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE lease_id = CAST(:l AS uuid)"),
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
    """§12.3/§10.6: a draft profile is never schedulable — stable TOOLCHAIN_UNAVAILABLE."""
    job = _enqueue("practice_command", "P2_PRACTICE", profile="python312")
    _ready()
    envelope = _dispatch()
    assert envelope is None
    assert _job(job)["status"] == "failed"
    with app_session() as s:
        events = s.execute(text("SELECT to_status, detail FROM app.execution_job_events WHERE job_id = CAST(:j AS uuid)"), {"j": job}).all()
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
        row = s.execute(text("SELECT status, output_text FROM app.execution_results WHERE job_id = CAST(:j AS uuid) AND attempt_number = 1"), {"j": job}).first()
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
        row = s.execute(
            text("SELECT status, exit_code, receipt_signature, receipt_payload, accepted_at, validation FROM app.execution_results WHERE job_id = CAST(:j AS uuid)"),
            {"j": job},
        ).mappings().first()
        assert row["status"] == "accepted" and row["exit_code"] == 0 and row["accepted_at"] is not None
        # the signed receipt (§12.6) binds job/attempt/lease/nonce to the
        # result: the VPS verifies the signature over the stored payload
        stored_receipt = dict(row["receipt_payload"])
        assert control.verify_receipt(stored_receipt, row["receipt_signature"]) is True
        assert stored_receipt["attempt_number"] == 1 and stored_receipt["nonce"] == envelope["nonce"]
        assert control.verify_receipt({**stored_receipt, "runtime_image_digest": "tampered"}, row["receipt_signature"]) is False
        assert row["validation"]["stale_reason"] is None
        prov = s.execute(text("SELECT canonical_result_hash, container_config_hash FROM app.execution_provenance WHERE job_id = CAST(:j AS uuid)"), {"j": job}).first()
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
        events = s.execute(text("SELECT to_status FROM app.execution_job_events WHERE job_id = CAST(:j AS uuid)"), {"j": practice}).all()
        assert "cancelled" in {e[0] for e in events}


# --- §13.3 queue bounds --------------------------------------------------------------


def test_practice_bounds_one_inflight_one_queued_per_team(exec_env):
    """§13.3: a team holds at most ONE queued practice while another is
    in-flight — the pair (in-flight, queued) is the per-team limit."""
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
            s, event_id=_env_event_id(), task_type="practice_command", priority_class="P2_PRACTICE", team_id=team_a,
            toolchain_profile_id="node20", command_spec={"command": ["python3", "-c", "print(1)"]},
        )
        # per-team rule passes for the first queued job...
        control.check_practice_bounds(s, team_a)
        control.enqueue_execution_job(
            s, event_id=_env_event_id(), task_type="practice_command", priority_class="P2_PRACTICE", team_id=team_b,
            toolchain_profile_id="node20", command_spec={"command": ["python3", "-c", "print(1)"]},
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
        s.execute(text("UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '21 seconds' WHERE worker_id = 'fallback-vm'"))
        state = control.evaluate_capacity(s)
        assert state["global"] == "unavailable"
    with app_session() as s:
        rows = s.execute(text("SELECT scope, scope_key, state FROM app.execution_capacity_state")).all()
        assert all(r[2] == "unavailable" for r in rows)


def test_capacity_19s_heartbeat_still_healthy(exec_env):
    with app_session() as s:
        s.execute(text("UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '19 seconds' WHERE worker_id = 'fallback-vm'"))
        assert control.fallback_healthy(s) is True
        s.execute(text("UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '21 seconds' WHERE worker_id = 'fallback-vm'"))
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
        s.execute(text("UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '60 seconds' WHERE worker_id = 'laptop-1'"))
        state = control.evaluate_capacity(s)
    assert state["global"] == "fallback"
    assert state["keys"]["node20"]["state"] == "fallback"

    # fallback also lost -> unavailable (two missed heartbeats, ~20 s)
    with app_session() as s:
        s.execute(text("UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() - interval '21 seconds' WHERE worker_id = 'fallback-vm'"))
        state = control.evaluate_capacity(s)
    assert state["global"] == "unavailable"

    # laptop returns at REDUCED capacity: below the approved reserve -> degraded
    with app_session() as s:
        s.execute(text("UPDATE app.execution_workers SET last_heartbeat_at = clock_timestamp() WHERE worker_id = 'fallback-vm'"))
        s.execute(text("UPDATE app.execution_workers SET execution_slots = 1, last_heartbeat_at = clock_timestamp() WHERE worker_id = 'laptop-1'"))
        state = control.evaluate_capacity(s)
    assert state["keys"]["node20"]["state"] == "degraded"
    assert state["global"] == "degraded"


# --- executor profile (§11.3) ----------------------------------------------------------


def test_podman_profile_argument_set():
    """The §11.3 isolation profile flags, testable without a container runtime."""
    from app.errors import ApiError

    podman = executors.PodmanProfile()
    request = AttemptRequest(
        job_id="j", attempt_number=1, lease_id="l", nonce="n", artifact_ref="/srv/artifact",
        toolchain_profile_id="node20", image_ref="registry.example/node20@" + FRESH_DIGEST,
        command=["python3", "-c", "print(1)"], wall_limit_s=60, output_cap_bytes=1024 * 1024,
    )
    args = podman.container_args(request)
    joined = " ".join(args)
    for flag in (
        "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=128", "--memory=1073741824", "--cpus=1", "--tmpfs=/tmp:", "--user=", "--ulimit=core=0",
    ):
        assert flag in joined, flag
    # verified submission bytes mounted read-only; no docker socket / host home
    assert "/workspace:ro" in joined and "docker.sock" not in joined and "/home" not in joined
    # §9 step 7: an unpinned image (no digest) never runs
    unpinned = AttemptRequest(
        job_id="j", attempt_number=1, lease_id="l", nonce="n", artifact_ref="/srv",
        toolchain_profile_id="node20", image_ref="node:20",
        command=["x"], wall_limit_s=60, output_cap_bytes=1024,
    )
    with pytest.raises(ApiError):
        podman.container_args(unpinned)


def test_subprocess_double_refuses_without_gate(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_local_runner", False)
    double = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id="j", attempt_number=1, lease_id="l", nonce="n", artifact_ref="a",
        toolchain_profile_id="p", image_ref="dev", command=["true"], wall_limit_s=5, output_cap_bytes=1024,
    )
    with pytest.raises(Exception) as exc:
        double.run_attempt(request)
    assert exc.value.code == "EXECUTION_DISABLED"


def test_subprocess_double_output_cap_and_truncation_marker(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)
    double = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id=str(uuidlib.uuid4()), attempt_number=1, lease_id="l", nonce="n", artifact_ref="a",
        toolchain_profile_id="p", image_ref="dev", command=["python3", "-c", "print('x' * 500000)"],
        wall_limit_s=15, output_cap_bytes=1024,
    )
    result = double.run_attempt(request)
    assert result.output_truncated is True
    assert len(result.output_text.encode()) <= 1024 + len(executors.TRUNCATION_MARKER.encode())
    assert executors.TRUNCATION_MARKER in result.output_text


def test_subprocess_double_wall_limit(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_local_runner", True)
    double = SubprocessSandboxTestDouble()
    request = AttemptRequest(
        job_id=str(uuidlib.uuid4()), attempt_number=1, lease_id="l", nonce="n", artifact_ref="a",
        toolchain_profile_id="p", image_ref="dev", command=["python3", "-c", "import time; time.sleep(3)"],
        wall_limit_s=1, output_cap_bytes=4096,
    )
    result = double.run_attempt(request)
    assert result.timed_out is True and result.exit_code is None


def test_admin_health_view_fields(exec_env, client):
    """§15.5: the organizer dashboard exposes capacity state, queue age, drain
    estimate, fallback slot status and advisory health."""
    oc = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": "Dev-only!Passw0rd!"}).json()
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
