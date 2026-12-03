"""Pytest fixtures: isolated bughunt_test database, seeded once per session.

The API app is imported AFTER the test database URLs are set, so all engines
and sessions point at the isolated test DB. Tests talk to the app through
Starlette's TestClient (no network sockets needed).
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
BACKEND = REPO_ROOT / "backend"
sys.path.insert(0, str(BACKEND))

TEST_DB = os.environ.get("TEST_DB", "bughunt_test")
# Port follows PGPORT (dev cluster default 5434; the CI service container
# exports PGPORT=5433). Keep scripts/dev_db.sh and backend/.env in sync.
PGPORT = os.environ.get("PGPORT", "5434")
APP_URL = f"postgresql+psycopg://app_api:app_api_dev@127.0.0.1:{PGPORT}/{TEST_DB}?options=-c%20timezone%3DUTC"
GT_URL = f"postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:{PGPORT}/{TEST_DB}?options=-c%20timezone%3DUTC"
# F-D-06/07 (DB-5): the seed reset's TRUNCATE statements and the audit.entries
# cleanup run on the privileged owner role (pgadmin, trust auth locally and in
# the CI service container), never on the app_api runtime role.
ADMIN_URL = f"postgresql+psycopg://pgadmin@127.0.0.1:{PGPORT}/{TEST_DB}?options=-c%20timezone%3DUTC"

os.environ["DATABASE_URL_APP"] = APP_URL
os.environ["DATABASE_URL_GT"] = GT_URL
os.environ["DATABASE_URL_ADMIN"] = ADMIN_URL
os.environ["ENVIRONMENT"] = "development"
os.environ["JWT_SECRET"] = "test-secret-not-for-production-0123456789abcdef32bytes"


def _flag_manifest_in_sync(plaintext_path: pathlib.Path, manifest_path: pathlib.Path) -> bool:
    """True when the hash manifest exists and its hashes match the plaintexts
    under the current JWT_SECRET (version-0 semantics: the raw jwt_secret is the
    HMAC key). A missing or stale manifest, for example one generated under a
    different JWT_SECRET or an older packaging run, returns False so the
    bootstrap regenerates it instead of leaving a leftover artifact behind.
    """
    import hashlib
    import hmac
    import json

    if not plaintext_path.exists() or not manifest_path.exists():
        return False
    secret = os.environ.get("JWT_SECRET", "dev-only-insecure-secret-replace-me")
    fingerprint = hashlib.sha256(secret.encode()).hexdigest()[:16]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        plaintext = json.loads(plaintext_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if manifest.get("secret_fingerprint") != fingerprint:
        return False
    hashes = {row.get("flag_key"): row.get("code_hash") for row in manifest.get("flags", [])}
    for row in plaintext.get("flags", []):
        expected = hmac.new(secret.encode(), row["plaintext"].strip().encode(), hashlib.sha256).hexdigest()
        if hashes.get(row["flag_key"]) != expected:
            return False
    return True


def _ensure_packaging_flag_manifests() -> None:
    """AUD-041: flag material is untracked packaging output, not repo files.

    The side quest plaintexts, FLAG-1 and the build-time hash manifest live in
    untracked organizer-only files that scripts/build_marina_challenge.py
    produces. Seeding (and the tests that submit flag codes) need them to exist
    and to agree with each other, so a fresh checkout bootstraps them here
    exactly like the database bootstrap below keeps bare `pytest` working. A
    missing or stale hash manifest (for example one left over from a different
    JWT_SECRET or an older packaging run) is regenerated so the consistency test
    does not fail on a leftover artifact. Values generated this way are fresh
    random event flags; they never print and never get committed.
    """
    needed = [
        REPO_ROOT / "organizer" / "sidequest-plaintext.json",
        REPO_ROOT / "organizer" / "flag-1-plaintext.json",
        REPO_ROOT / "organizer" / "sidequest-flags.json",
    ]
    if all(path.exists() for path in needed) and _flag_manifest_in_sync(needed[0], needed[2]):
        return
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "build_marina_challenge.py"), "--flags-only"],
        capture_output=True,
        text=True,
    )
    if (
        proc.returncode != 0
        or not all(path.exists() for path in needed)
        or not _flag_manifest_in_sync(needed[0], needed[2])
    ):
        raise RuntimeError(
            "packaging bootstrap failed: could not generate consistent untracked flag manifests "
            "(python scripts/build_marina_challenge.py --flags-only).\n" + (proc.stderr or proc.stdout)[-1500:]
        )


_ensure_packaging_flag_manifests()


@pytest.fixture(scope="session")
def _test_db():
    """Create and migrate the test database once per session.

    In CI the workflow already creates the database, roles, schemas and applies
    migrations before pytest starts, so the bootstrap here is skipped when
    CI_PREPARED_DB=1. Locally (no such flag) this fixture does the full
    bootstrap via dev_db.sh + migrate.sh so a bare `pytest` just works.
    """
    if os.environ.get("CI_PREPARED_DB") == "1":
        return TEST_DB
    env = {**os.environ, "DB": TEST_DB, "PGUSER": "pgadmin", "PGPASSWORD": ""}
    subprocess.run(["bash", str(REPO_ROOT / "scripts" / "dev_db.sh")], check=True, env=env, capture_output=True)
    subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "migrate.sh")],
        check=True,
        env={**env, "DB": TEST_DB},
        capture_output=True,
    )
    return TEST_DB


@pytest.fixture()
def seeded_db(_test_db):
    """Reset seed data before every test so tests are order-independent."""
    from seed import main as seed_main

    seed_main(reset=True)
    return TEST_DB


@pytest.fixture()
def _clear_rate_limits():
    """The in-process token buckets must not leak between tests."""
    from app import deps
    from app.workspace import reset_admission_state

    deps._bucket.clear()
    reset_admission_state()
    yield
    deps._bucket.clear()
    reset_admission_state()


@pytest.fixture()
def client(seeded_db, _clear_rate_limits):
    from app.main import app
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c


STAFF_PW = "Dev-only!Passw0rd!"


def organizer_client(client: TestClient) -> TestClient:
    """An organizer-authenticated TestClient reusing the given client's app."""
    resp = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW})
    assert resp.status_code == 200, resp.text
    org = resp.json()
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    return oc


def login(client, email: str, password: str = STAFF_PW) -> dict:
    r = client.post("/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def participant_client(client, email: str) -> TestClient:
    """A participant client with rules accepted, on a live event and active stage.

    Idempotent: calling it twice within one test continues from current state
    instead of replaying forbidden transitions.
    """
    org = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    # Admin lifecycle routes (event status / readiness / stage control) are
    # step-up gated (REM-003/005); the shared harness confirms once per
    # organizer session so tests exercise the guarded paths as an operator
    # who has actually confirmed identity.
    oc.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    event_id = oc.get("/v1/admin/events").json()["events"][0]["id"]
    event_status = oc.get("/v1/admin/events").json()["events"][0]["status"]
    if event_status == "configured":
        oc.post(
            f"/v1/admin/events/{event_id}/status", json={"status": "ready", "reason": "test setup: event to ready"}
        ).raise_for_status()
        for item in oc.get(f"/v1/admin/events/{event_id}/readiness").json()["items"]:
            oc.post(
                f"/v1/admin/events/{event_id}/readiness/{item['key']}",
                json={"state": "checked", "reason": "test setup: readiness checked"},
            )
        _r = oc.post(
            f"/v1/admin/events/{event_id}/status", json={"status": "live", "reason": "test setup: event live"}
        )
        if _r.status_code >= 400:
            print("PROBE to-live response:", _r.status_code, _r.text[:1200])
        _r.raise_for_status()
    stage = oc.get(f"/v1/admin/events/{event_id}/live").json()["stages"][0]
    stage_id = stage["id"]
    # advance the stage to active from wherever it currently is
    for action in ("seal", "arm", "start"):
        if stage["status"] in ("released", "final", "ended", "evaluating"):
            break  # late-stage tests must not rewind state
        r = oc.post(f"/v1/admin/stages/{stage_id}/control", json={"action": action, "reason": "test setup"})
        if r.status_code == 200:
            stage["status"] = {"seal": "sealed", "arm": "armed", "start": "active"}[action]

    token = login(client, email)["access_token"]
    pc = TestClient(client.app)
    pc.headers.update({"Authorization": f"Bearer {token}"})
    me = pc.get("/v1/me").json()
    if not me.get("rules_accepted"):
        pc.post("/v1/me/acceptances", json={}).raise_for_status()
    pc.headers.update({"X-Stage-Id": stage_id})
    pc._stage_id = stage_id  # type: ignore[attr-defined]
    return pc


def worker_drain(n: int = 30) -> int:
    """Run pending jobs synchronously (no worker process needed in tests)."""
    from app import auto_submit, evaluator, evaluator_level  # noqa: F401  (register all handlers)
    from app.jobs import drain

    return drain(max_jobs=n)
