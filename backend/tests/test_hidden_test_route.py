"""Hidden-test runner route: the per-level gate (audit review finding 2).

POST /levels/{level_no}/tests/run hands the client-supplied level number to
the configured runner, so the route must enforce the same stage-window /
team-progression / pointer gate as the level-content routes. Without that
gate a team could invoke the runner for a level the gate has not opened yet,
whatever the configured runner does with the level argument.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from app.config import settings
from conftest import STAFF_PW, login
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, flow_client, go_live, lock_repo, open_level_window


def _enable_hidden_tests(client) -> TestClient:
    """Enable the runtime flag with a step-up-confirmed admin."""
    signed_in = login(client, "admin@example.com", STAFF_PW)
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {signed_in['access_token']}"})
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    r = admin.post(
        "/v1/admin/ops/flags/flag_hidden_tests_enabled",
        json={"enabled": True, "reason": "test setup: hidden tests on"},
    )
    assert r.status_code == 200, r.text
    return admin


def _stub_runner(tmp_path: Path) -> Path:
    """A runner that records its argv and emits a parseable JSON result."""
    argv_file = tmp_path / "runner-argv.json"
    script = tmp_path / "stub_runner.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"argv_file = {str(argv_file)!r}\n"
        "with open(argv_file, 'w') as f:\n"
        "    json.dump(sys.argv[1:], f)\n"
        "print(json.dumps({'tests_passed': 2, 'tests_total': 3}))\n"
    )
    script.chmod(0o755)
    return argv_file


def _run_tests(pc: TestClient, level_no: int):
    return pc.post(f"/v1/levels/{level_no}/tests/run", headers={"Idempotency-Key": f"run-{uuid.uuid4()}"})


def test_hidden_tests_unavailable_without_runner(client, tmp_path, monkeypatch):
    go_live(client)
    _enable_hidden_tests(client)
    monkeypatch.setattr(settings, "hidden_test_runner_path", "")
    lead = flow_client(client, TEAM1[0])
    lock_repo(lead).raise_for_status()
    open_level_window(1)

    r = _run_tests(lead, 1)

    assert r.status_code == 501, r.text
    assert r.json()["error"]["code"] == "HIDDEN_TESTS_UNAVAILABLE"


def test_hidden_tests_blocked_for_unopened_level(client, tmp_path, monkeypatch):
    """A team still inside Level 1 must not reach the runner for Level 2."""
    go_live(client)
    _enable_hidden_tests(client)
    argv_file = _stub_runner(tmp_path)
    monkeypatch.setattr(settings, "hidden_test_runner_path", str(tmp_path / "stub_runner.py"))
    lead = flow_client(client, TEAM1[0])
    lock_repo(lead).raise_for_status()
    open_level_window(1)
    # Open Level 2's window too: with the stage active, the block must come
    # from the team-progression gate (teammates still inside Level 1), not
    # merely from the closed stage window.
    open_level_window(2)

    r = _run_tests(lead, 2)

    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "TEAM_GATE_BLOCKED"
    # the runner was never invoked
    assert not argv_file.exists()


def test_hidden_tests_blocked_before_repo_lock(client, tmp_path, monkeypatch):
    go_live(client)
    _enable_hidden_tests(client)
    argv_file = _stub_runner(tmp_path)
    monkeypatch.setattr(settings, "hidden_test_runner_path", str(tmp_path / "stub_runner.py"))
    pc = flow_client(client, TEAM1[0])
    open_level_window(1)

    r = _run_tests(pc, 1)

    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "REPO_NOT_LOCKED"
    assert not argv_file.exists()


def test_hidden_tests_run_for_open_level(client, tmp_path, monkeypatch):
    go_live(client)
    _enable_hidden_tests(client)
    argv_file = _stub_runner(tmp_path)
    monkeypatch.setattr(settings, "hidden_test_runner_path", str(tmp_path / "stub_runner.py"))
    lead = flow_client(client, TEAM1[0])
    lock_repo(lead).raise_for_status()
    open_level_window(1)
    lead.get("/v1/levels/1/workspace").raise_for_status()

    r = _run_tests(lead, 1)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["level_no"] == 1
    assert body["exit_code"] == 0
    assert body["tests_passed"] == 2
    assert body["tests_total"] == 3
    # the runner received the level number, the team id and the locked challenge version
    argv = json.loads(argv_file.read_text())
    assert argv[0] == "1"
    team_id = lead.get("/v1/team").json()["team_id"]
    assert argv[1] == team_id
    assert len(argv[2]) == 36  # challenge_version_id (uuid)


def test_hidden_tests_blocked_after_level_submitted(client, tmp_path, monkeypatch):
    """After the level pointer moved on, the runner must not run that level."""
    from flow_helpers import submit_empty

    go_live(client)
    _enable_hidden_tests(client)
    argv_file = _stub_runner(tmp_path)
    monkeypatch.setattr(settings, "hidden_test_runner_path", str(tmp_path / "stub_runner.py"))
    lead = flow_client(client, TEAM1[0])
    lock_repo(lead).raise_for_status()
    open_level_window(1)
    lead.get("/v1/levels/1/workspace").raise_for_status()
    submit_empty(lead, 1).raise_for_status()

    r = _run_tests(lead, 1)

    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "LEVEL_ALREADY_SUBMITTED"
    assert not argv_file.exists()
