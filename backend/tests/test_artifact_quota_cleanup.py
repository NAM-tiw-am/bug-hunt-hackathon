"""Artifact quota and staged-artifact lifecycle (REM-045).

Covers the per-team quota at upload time, the staged-artifact status/delete
surface, and the cleanup job that abandons staged artifacts past their level
window.
"""

from __future__ import annotations

import uuid as uuidlib

from app import artifact_lifecycle
from app.config import settings
from app.db import app_session
from conftest import worker_drain
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, db_exec, enter_workspace, flow_client, go_live, open_level_window
from sqlalchemy import text


def _level3_client(client: TestClient) -> TestClient:
    """A Team Lambda participant at Level 3 exec (levels 1-2 submitted)."""
    go_live(client)
    from flow_helpers import advance_team

    advance_team(client, TEAM1, upto_level=2)
    open_level_window(3)
    pc = flow_client(client, TEAM1[0])
    enter_workspace(pc, 3).raise_for_status()
    return pc


def _upload(pc: TestClient, level: int = 3, name: str = "fix.patch", data: bytes = b"--- a\n+++ b\n") -> dict:
    r = pc.post("/v1/uploads", params={"level": level}, files={"file": (name, data)})
    return {"response": r, "json": r.json() if r.headers.get("content-type", "").startswith("application/json") else {}}


def test_team_artifact_quota_blocks_upload(client, monkeypatch):
    monkeypatch.setattr(settings, "artifact_team_quota_bytes", 8)
    pc = _level3_client(client)

    result = _upload(pc)

    assert result["response"].status_code == 429, result["response"].text
    assert result["json"]["error"]["code"] == "ARTIFACT_QUOTA_EXCEEDED"
    assert result["json"]["error"]["details"]["limit_bytes"] == 8


def test_quota_counts_the_whole_team(client, monkeypatch):
    """A second member's upload sees the first member's bytes (per-team, not per-user)."""
    monkeypatch.setattr(settings, "artifact_team_quota_bytes", 64)
    _level3_client(client)
    first = _upload(flow_client(client, TEAM1[0]), data=b"a" * 40)
    assert first["response"].status_code == 200, first["response"].text

    second = _upload(flow_client(client, TEAM1[1]), data=b"b" * 40)
    assert second["response"].status_code == 429, second["response"].text
    assert second["json"]["error"]["code"] == "ARTIFACT_QUOTA_EXCEEDED"


def test_status_and_delete_surface(client):
    pc = _level3_client(client)
    up = _upload(pc)
    assert up["response"].status_code == 200, up["response"].text
    artifact_id = up["json"]["artifact_id"]

    listed = pc.get("/v1/uploads").json()
    assert any(a["artifact_id"] == artifact_id and a["status"] == "staged" for a in listed["artifacts"])
    assert listed["quota_bytes"] == settings.artifact_team_quota_bytes

    one = pc.get(f"/v1/uploads/{artifact_id}")
    assert one.status_code == 200 and one.json()["status"] == "staged"

    deleted = pc.delete(f"/v1/uploads/{artifact_id}")
    assert deleted.status_code == 200, deleted.text

    assert pc.get(f"/v1/uploads/{artifact_id}").status_code == 404
    remaining = pc.get("/v1/uploads").json()["artifacts"]
    assert all(a["artifact_id"] != artifact_id for a in remaining)


def test_delete_rejects_a_submitted_artifact(client):
    pc = _level3_client(client)
    up = _upload(pc)
    artifact_id = up["json"]["artifact_id"]
    r = pc.post(
        "/v1/levels/3/submit",
        json={"artifact_id": artifact_id, "flags": []},
        headers={"Idempotency-Key": str(uuidlib.uuid4())},
    )
    assert r.status_code == 202, r.text

    deleted = pc.delete(f"/v1/uploads/{artifact_id}")
    assert deleted.status_code == 422, deleted.text
    assert deleted.json()["error"]["code"] == "ARTIFACT_INVALID"


def test_cleanup_abandons_stale_staged_artifacts(client):
    pc = _level3_client(client)
    up = _upload(pc)
    artifact_id = up["json"]["artifact_id"]

    # close the level 3 window
    db_exec(
        "UPDATE app.stages SET ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3",
        {},
    )

    with app_session() as s:
        summary = artifact_lifecycle.cleanup_stale_artifacts(s)
        status = s.execute(
            text("SELECT status FROM app.submission_artifacts WHERE id = CAST(:i AS uuid)"),
            {"i": artifact_id},
        ).scalar_one()
    assert summary["marked"] == 1
    assert status == "abandoned"

    # idempotent: a second pass finds nothing staged
    with app_session() as s:
        again = artifact_lifecycle.cleanup_stale_artifacts(s)
    assert again["marked"] == 0

    listed = pc.get("/v1/uploads", params={"status": "abandoned"}).json()["artifacts"]
    assert any(a["artifact_id"] == artifact_id for a in listed)


def test_cleanup_job_is_registered_and_runs(client):
    from app import artifact_lifecycle as lifecycle  # noqa: F401  (registers the handler)
    from app.jobs import HANDLERS, enqueue

    assert "cleanup_stale_artifacts" in HANDLERS

    pc = _level3_client(client)
    up = _upload(pc)
    artifact_id = up["json"]["artifact_id"]
    db_exec(
        "UPDATE app.stages SET ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3",
        {},
    )

    with app_session() as s:
        enqueue(s, "cleanup_stale_artifacts", {})
    # drain enough to get past the level-submission jobs queued by setup
    assert worker_drain(60) >= 1

    with app_session() as s:
        status = s.execute(
            text("SELECT status FROM app.submission_artifacts WHERE id = CAST(:i AS uuid)"),
            {"i": artifact_id},
        ).scalar_one()
    assert status == "abandoned"
