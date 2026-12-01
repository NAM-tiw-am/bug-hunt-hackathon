"""Bounded practice command runner tests (v3.6 §10.0/§10.2/§10.5): session
admission (one context per team), short-lived session leases, allowlist
membership, per-team practice bounds, capped panel output, wall limit, and
the harness testing endpoints' double gate.
"""

from __future__ import annotations

import uuid as uuidlib

import pytest
from app.config import settings
from app.db import app_session
from app.execution import control
from app.workspace import encode_document, reset_admission_state
from conftest import STAFF_PW
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, advance_team, flow_client, go_live, open_level_window
from sqlalchemy import text


@pytest.fixture()
def practice_env(monkeypatch):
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


def _workspace_with_revision(client: TestClient) -> dict:
    """Level 3 workspace with one acknowledged revision (the §10.2 context)."""
    reset_admission_state()
    go_live(client)
    advance_team(client, TEAM1, upto_level=2)
    open_level_window(3)
    pc = flow_client(client, TEAM1[0])
    data = pc.post("/v1/workspaces/lease", json={"level_no": 3}).json()
    doc = pc.get(f"/v1/workspaces/{data['workspace_id']}/document").json()
    merged = {path: entry["content"] for path, entry in doc["files"].items()}
    merged["docs/practice.md"] = "team work before practice"
    file_map = {p: {"content": c, "mode": "100644"} for p, c in merged.items()}
    body, digest, _ = encode_document(file_map)
    r = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={
            "client_change_id": str(uuidlib.uuid4()),
            "base_revision": 0,
            "change_bytes": body,
            "change_hash": digest,
            "recovery": len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes,
        },
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert r.status_code == 200, r.text
    with app_session() as s:
        ws = (
            s.execute(
                text(
                    "SELECT level_no, auth_version, write_epoch, revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
                ),
                {"w": data["workspace_id"]},
            )
            .mappings()
            .first()
        )
        s.execute(
            text("SELECT team_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).first()
    data.update(
        level_no=int(ws["level_no"]),
        auth_version=int(ws["auth_version"]),
        write_epoch=int(ws["write_epoch"]),
        revision=int(ws["revision"]),
    )
    return {
        "pc": pc,
        "workspace_id": data["workspace_id"],
        "auth_version": data["auth_version"],
        "write_epoch": data["write_epoch"],
        "revision": data["revision"],
    }


def _register_command(
    client: TestClient,
    workspace_id: str,
    command_key: str = "run-public-suite",
    template: str = "python3 -c \"print('public suite ok')\"",
) -> str:
    oc = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
    with app_session() as s:
        challenge_version_id = str(
            s.execute(
                text(
                    "SELECT challenge_version_id FROM app.team_repo_choices WHERE team_id = (SELECT team_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid))"
                ),
                {"w": workspace_id},
            ).first()[0]
        )
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {oc['access_token']}"})
    r = organizer.post(
        f"/v1/admin/execution/challenges/{challenge_version_id}/commands",
        json={
            "command_key": command_key,
            "command_template": template,
            "display_name": "Run public suite",
            "toolchain_profile_id": "node20",
        },
    )
    assert r.status_code == 200, r.text
    return challenge_version_id


def _admit(pc: TestClient, workspace_id: str) -> str:
    r = pc.post("/v1/execution/sessions", json={"workspace_id": workspace_id, "level_no": 3})
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


def _lease_token(pc: TestClient, session_id: str) -> str:
    r = pc.post("/v1/execution/sessions/lease", json={"session_id": session_id})
    assert r.status_code == 200, r.text
    return r.json()["lease_token"]


def test_flag_off_blocks_practice_surface(client):
    go_live(client)
    pc = flow_client(client, TEAM1[0])
    r = pc.post("/v1/execution/sessions", json={"workspace_id": str(uuidlib.uuid4()), "level_no": 3})
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "EXECUTION_DISABLED"


def test_practice_happy_path_allowlist_and_capped_output(client, practice_env):
    """§10.0: allowlisted command dispatches ONE job; the capped panel reports
    queued -> completed with the 256 KiB retained window."""
    ctx = _workspace_with_revision(client)
    challenge_version_id = _register_command(client, ctx["workspace_id"])
    pc = ctx["pc"]
    session_id = _admit(pc, ctx["workspace_id"])
    token = _lease_token(pc, session_id)

    # allowlist membership is visible to participants
    r = pc.get(f"/v1/execution/challenges/{challenge_version_id}/commands")
    assert r.status_code == 200
    keys = [c["command_key"] for c in r.json()["commands"]]
    assert "run-public-suite" in keys

    # a command outside the allowlist is rejected before dispatch (§10.0)
    r = pc.post(
        "/v1/execution/practice",
        json={
            "session_id": session_id,
            "challenge_version_id": challenge_version_id,
            "command_key": "rm -rf /",
            "lease_token": token,
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "COMMAND_NOT_ALLOWED"

    r = pc.post(
        "/v1/execution/practice",
        json={
            "session_id": session_id,
            "challenge_version_id": challenge_version_id,
            "command_key": "run-public-suite",
            "lease_token": token,
        },
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    assert r.json()["status"] == "queued"

    # run the job through the control plane (dev double, wall limit 10 s)
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
        control.evaluate_capacity(s)
        envelope = control.dispatch_one(s)
    assert envelope is not None and envelope["task_type"] == "practice_command"
    assert envelope["wall_limit_s"] == settings.execution_wall_limit_practice_s
    validation = control.run_and_record(envelope)
    assert validation["status"] == "accepted"

    r = pc.get(f"/v1/execution/practice/{job_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed"
    assert body["exit_code"] == 0
    assert "public suite ok" in body["output"]
    # §15.3 output index holds the retained replay window
    with app_session() as s:
        indexed = s.execute(
            text("SELECT payload, truncated FROM app.execution_output_index WHERE job_id = CAST(:j AS uuid)"),
            {"j": job_id},
        ).first()
        assert indexed is not None and indexed[0] == body["output"]


def test_session_lease_binds_team_and_stale_watermark_rejected(client, practice_env):
    """§10.2: the lease carries team/session/level binding; a stale workspace
    watermark is rejected (the command must run on the acknowledged view)."""
    ctx = _workspace_with_revision(client)
    challenge_version_id = _register_command(client, ctx["workspace_id"])
    pc = ctx["pc"]
    session_id = _admit(pc, ctx["workspace_id"])
    token = _lease_token(pc, session_id)

    # a member of another team cannot lease this session (403/409, non-enumerating)
    other_pc = flow_client(client, "p1.team2@example.com")
    r = other_pc.post("/v1/execution/sessions/lease", json={"session_id": session_id})
    assert r.status_code in (403, 409)

    # advance the workspace convergence point so the session watermark is stale
    with app_session() as s:
        s.execute(
            text("UPDATE app.workspace_state SET revision = revision + 1 WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": ctx["workspace_id"]},
        )
    r = pc.post(
        "/v1/execution/practice",
        json={
            "session_id": session_id,
            "challenge_version_id": challenge_version_id,
            "command_key": "run-public-suite",
            "lease_token": token,
        },
    )
    assert r.status_code == 422
    assert "stale watermark" in r.json()["error"]["details"]["workspace_watermark"]


def test_one_command_context_per_team(client, practice_env):
    """§3/§10.2: at most one admitted command context per team (partial unique
    index); a re-admit REPLACES the context (finding: session lifecycle) instead
    of 429 forever after any autosave bumps the revision."""
    ctx = _workspace_with_revision(client)
    pc = ctx["pc"]
    first = _admit(pc, ctx["workspace_id"])
    r = pc.post("/v1/execution/sessions", json={"workspace_id": ctx["workspace_id"], "level_no": 3})
    assert r.status_code == 200, r.text
    second = r.json()["session_id"]
    assert second and second != first
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        states = {
            str(r[0]): str(r[1])
            for r in s.execute(
                text(
                    "SELECT session_id, state FROM app.execution_sessions "
                    "WHERE session_id = CAST(:a AS uuid) OR session_id = CAST(:b AS uuid)"
                ),
                {"a": first, "b": second},
            ).all()
        }
    assert states[first] == "destroyed" and states[second] == "active"


def test_edit_renew_refreshes_watermark_then_queue_succeeds(client, practice_env):
    """Finding (session lifecycle): edit -> watermark bump -> renew (a fresh
    session lease refreshes the session watermark) -> queue succeeds; the
    stale-watermark dispatch error is retryable-friendly."""
    ctx = _workspace_with_revision(client)
    challenge_version_id = _register_command(client, ctx["workspace_id"])
    pc = ctx["pc"]
    session_id = _admit(pc, ctx["workspace_id"])
    # mint the session lease BEFORE the edit: the stale-watermark dispatch
    # must be observed with the pre-edit lease. Minting AFTER the edit would
    # refresh the watermark (a fresh session lease tracks the workspace
    # revision) and make the 422 unreachable.
    stale_lease = _lease_token(pc, session_id)
    # an autosave bumps the workspace revision after admission
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        s.execute(
            text("UPDATE app.workspace_state SET revision = revision + 1 WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": ctx["workspace_id"]},
        )
    stale = pc.post(
        "/v1/execution/practice",
        json={
            "session_id": session_id,
            "challenge_version_id": challenge_version_id,
            "command_key": "run-public-suite",
            "lease_token": stale_lease,
        },
    )
    assert stale.status_code == 422 and "stale watermark" in stale.json()["error"]["details"]["workspace_watermark"], (
        stale.text
    )
    # renew: a fresh session lease refreshes the watermark
    _lease_token(pc, session_id)
    ok = pc.post(
        "/v1/execution/practice",
        json={
            "session_id": session_id,
            "challenge_version_id": challenge_version_id,
            "command_key": "run-public-suite",
            "lease_token": _lease_token(pc, session_id),
        },
    )
    assert ok.status_code == 202, ok.text
    assert ok.json()["status"] == "queued"


def test_session_lease_refused_after_auth_version_change(client, practice_env):
    """Finding (auth_version re-check): the queue/lease path re-checks the
    workspace's CURRENT auth_version and refuses on mismatch."""
    ctx = _workspace_with_revision(client)
    pc = ctx["pc"]
    session_id = _admit(pc, ctx["workspace_id"])
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.workspace_state SET auth_version = auth_version + 1 WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"w": ctx["workspace_id"]},
        )
    r = pc.post("/v1/execution/sessions/lease", json={"session_id": session_id})
    assert r.status_code == 403 and r.json()["error"]["code"] == "AUTH_FORBIDDEN", r.text


def test_practice_wall_limit_produces_failed_status(client, practice_env):
    """§10.5/§10.6: the practice wall limit is the 10 s default (tightened to
    1 s here via a reviewed profile change); a wall-limit hit shows failed in
    the capped panel vocabulary, never completed."""
    ctx = _workspace_with_revision(client)
    with app_session() as s:
        s.execute(
            text("UPDATE app.toolchain_profiles SET wall_limit_practice_s = 1 WHERE toolchain_profile_id = 'node20'")
        )
    challenge_version_id = _register_command(
        client, ctx["workspace_id"], "sleep-cmd", 'python3 -c "import time; time.sleep(3)"'
    )
    pc = ctx["pc"]
    session_id = _admit(pc, ctx["workspace_id"])
    token = _lease_token(pc, session_id)
    r = pc.post(
        "/v1/execution/practice",
        json={
            "session_id": session_id,
            "challenge_version_id": challenge_version_id,
            "command_key": "sleep-cmd",
            "lease_token": token,
        },
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    with app_session() as s:
        control.record_worker_heartbeat(s, "fallback-vm")
        control.evaluate_capacity(s)
        envelope = control.dispatch_one(s)
    assert envelope is not None and envelope["wall_limit_s"] == 1
    validation = control.run_and_record(envelope)
    assert validation["status"] == "accepted"
    body = pc.get(f"/v1/execution/practice/{job_id}").json()
    assert body["status"] == "failed"  # wall-limit hit is failed in the panel vocabulary
    assert body["exit_code"] is None


def test_testing_endpoints_double_gated(client):
    """The harness endpoints share the testing_faults double gate: 403 unless
    allow_fault_injection AND environment != production."""
    oc = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {oc['access_token']}"})
    assert organizer.get("/v1/testing/official-jobs").status_code == 403
    assert organizer.get("/v1/testing/queue-state").status_code == 403


def test_testing_official_jobs_and_queue_state_contract(client, practice_env, monkeypatch):
    """Harness contract: GET /v1/testing/official-jobs lists official job
    records with attempt timestamps; GET /v1/testing/queue-state carries the
    §15.5 fields."""
    monkeypatch.setattr(settings, "allow_fault_injection", True)
    from app.execution import judging
    from tests.test_execution_judging import _frozen_submission

    ctx = _frozen_submission(client)
    with app_session() as s:
        judging.ensure_official_judging_jobs(
            s, submission_id=ctx["submission_id"], artifact_digest=ctx["artifact_sha256"], toolchain_profile_id="node20"
        )
    oc = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {oc['access_token']}"})
    r = organizer.get("/v1/testing/official-jobs")
    assert r.status_code == 200
    jobs = r.json()["jobs"]
    assert len(jobs) == 2 and {j["pass_label"] for j in jobs} == {"pass_a", "pass_b"}
    for job in jobs:
        assert job["submission_id"] == ctx["submission_id"]
        assert job["attempts"] == []
        assert job["verdict"] is None
    r = organizer.get("/v1/testing/queue-state")
    assert r.status_code == 200
    state = r.json()
    for field in ("capacity", "queue", "fallback_slot", "official_drain_estimate", "advisory", "workers"):
        assert field in state, field
    assert state["official_drain_estimate"]["attempts"] == 2 * state["official_drain_estimate"]["submissions"]
