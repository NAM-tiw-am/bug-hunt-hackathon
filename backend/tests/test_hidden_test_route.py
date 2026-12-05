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
    """Enable the runtime flag with a step-up-confirmed admin.

    Every caller must request the ``staff_identity_app_session`` fixture: the
    ops-flag route writes app.feature_flags, admin_api's surface in production
    (PR #71 review finding 2), which the shared pytest engine's app_api role
    cannot INSERT/UPDATE."""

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
    """A runner that records its argv AND its process environment, then emits
    a parseable JSON result.

    REM-002 review H-5: the env recording is what makes the spawn-site scrub
    assertable — the suite used to pin only the helper seam
    (``_build_runner_env``), so deleting ``env=_build_runner_env()`` at the
    ``subprocess.run`` call site survived every test.
    """
    argv_file = tmp_path / "runner-argv.json"
    env_file = tmp_path / "runner-env.json"
    script = tmp_path / "stub_runner.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"argv_file = {str(argv_file)!r}\n"
        f"env_file = {str(env_file)!r}\n"
        "with open(argv_file, 'w') as f:\n"
        "    json.dump(sys.argv[1:], f)\n"
        "with open(env_file, 'w') as f:\n"
        "    json.dump(dict(os.environ), f)\n"
        "print(json.dumps({'tests_passed': 2, 'tests_total': 3}))\n"
    )
    script.chmod(0o755)
    return argv_file


def _run_tests(pc: TestClient, level_no: int):
    return pc.post(f"/v1/levels/{level_no}/tests/run", headers={"Idempotency-Key": f"run-{uuid.uuid4()}"})


def test_hidden_tests_unavailable_without_runner(client, staff_identity_app_session, tmp_path, monkeypatch):
    go_live(client)
    _enable_hidden_tests(client)
    monkeypatch.setattr(settings, "hidden_test_runner_path", "")
    lead = flow_client(client, TEAM1[0])
    lock_repo(lead).raise_for_status()
    open_level_window(1)

    r = _run_tests(lead, 1)

    assert r.status_code == 501, r.text
    assert r.json()["error"]["code"] == "HIDDEN_TESTS_UNAVAILABLE"


def test_hidden_tests_blocked_for_unopened_level(client, staff_identity_app_session, tmp_path, monkeypatch):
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


def test_hidden_tests_blocked_before_repo_lock(client, staff_identity_app_session, tmp_path, monkeypatch):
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


def test_hidden_tests_run_for_open_level(client, staff_identity_app_session, tmp_path, monkeypatch):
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


def test_hidden_test_runner_child_env_is_scrubbed_at_spawn(client, staff_identity_app_session, tmp_path, monkeypatch):
    """REM-002 review H-5: the env scrub must hold at the SPAWN, not only at
    the helper seam. The stub runner records its real process environment;
    with the API-process environment poisoned the way a merged dev process
    would carry it, the child must see ONLY the PATH/LANG/TZ/HOME allowlist —
    deleting ``env=_build_runner_env()`` at the ``subprocess.run`` call site
    (levels.py) makes this test fail with the leaked names.
    """
    go_live(client)
    _enable_hidden_tests(client)
    _stub_runner(tmp_path)
    monkeypatch.setattr(settings, "hidden_test_runner_path", str(tmp_path / "stub_runner.py"))
    # Poison the parent (API-process) environment — the same pattern as
    # test_process_isolation.test_hidden_test_runner_env_is_scrubbed.
    monkeypatch.setenv("DATABASE_URL_GT", "postgresql+psycopg://gt_admin:SECRETVALUE@127.0.0.1/db")
    monkeypatch.setenv("DATABASE_URL_APP", "postgresql+psycopg://app_api:SECRETVALUE@127.0.0.1/db")
    monkeypatch.setenv("DATABASE_URL_ADMIN", "postgresql+psycopg://pgadmin@127.0.0.1/db")
    monkeypatch.setenv("JWT_SECRET", "secret-jwt-value")
    monkeypatch.setenv("EVALUATOR_SPLIT", "1")
    lead = flow_client(client, TEAM1[0])
    lock_repo(lead).raise_for_status()
    open_level_window(1)
    lead.get("/v1/levels/1/workspace").raise_for_status()

    r = _run_tests(lead, 1)

    assert r.status_code == 200, r.text
    child_env = json.loads((tmp_path / "runner-env.json").read_text())
    # Python's PEP 538 C-locale coercion sets LC_CTYPE in the CHILD's own
    # environment at interpreter startup (the stub runner IS a python
    # process) — it is not inherited through execve, so it is not a leak.
    # Every other variable must come from the allowlist.
    interpreter_added = {"LC_CTYPE"}
    leaked = sorted(set(child_env) - {"PATH", "LANG", "TZ", "HOME"} - interpreter_added)
    assert not leaked, f"the runner child inherited non-allowlisted env vars: {leaked}"
    for key, value in child_env.items():
        assert "SECRETVALUE" not in str(value), f"runner child env leaked a secret value via {key}"
        assert "secret-jwt-value" not in str(value), f"runner child env leaked the JWT secret via {key}"


def test_hidden_tests_blocked_after_level_submitted(client, staff_identity_app_session, tmp_path, monkeypatch):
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
