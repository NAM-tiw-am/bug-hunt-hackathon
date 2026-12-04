"""AUD-021: post-publication malpractice penalties refresh the public snapshot.

``apply_penalty`` appends the penalty ledger row and audits the incident; it
must ALSO queue the canonical public-leaderboard refresh (the same
``refresh_public_snapshot_if_published`` helper that dispute resolution and
manual adjustments use) so the closing standings cannot diverge from the
corrected ledger. The helper keeps its published-only guard: an unpublished
stage gets no snapshot mutation. The incident-level idempotency conflict
keeps duplicate delivery at exactly one penalty row.
"""

from __future__ import annotations

import uuid

from app.db import app_session
from conftest import STAFF_PW, login, participant_client, worker_drain
from fastapi.testclient import TestClient
from sqlalchemy import text


def _staff(client: TestClient, email: str) -> TestClient:
    token = login(client, email)["access_token"]
    sc = TestClient(client.app)
    sc.headers.update({"Authorization": f"Bearer {token}"})
    return sc


def _admin_with_step_up(client: TestClient) -> TestClient:
    admin = _staff(client, "admin@example.com")
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    return admin


def _team_context(email: str) -> dict:
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT tm.team_id, t.event_id, e.tenant_id FROM app.team_members tm "
                    "JOIN app.teams t ON t.id = tm.team_id JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.users u ON u.id = tm.user_id WHERE u.email = :e LIMIT 1"
                ),
                {"e": email},
            )
            .mappings()
            .one()
        )
    return {k: str(v) for k, v in dict(row).items()}


def _level_stage(event_id: str, ordinal: int) -> str:
    with app_session() as s:
        return str(
            s.execute(
                text("SELECT id FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind='level' AND ordinal = :n"),
                {"e": event_id, "n": ordinal},
            ).scalar_one()
        )


def _create_incident(client: TestClient) -> str:
    """One telemetry event from a Team Lambda participant: one incident row
    bound to the (then active) stage."""
    pc = participant_client(client, "p1.team1@example.com")
    assert pc.post("/v1/malpractice/events", json={"type": "ctrl_c"}).status_code == 200
    ctx = _team_context("p1.team1@example.com")
    with app_session() as s:
        return str(
            s.execute(
                text(
                    "SELECT id FROM app.incidents WHERE participant_id = (SELECT id FROM app.users WHERE email = :e) "
                    "AND team_id = CAST(:t AS uuid) AND type = 'ctrl_c' ORDER BY detected_at DESC LIMIT 1"
                ),
                {"e": "p1.team1@example.com", "t": ctx["team_id"]},
            ).scalar_one()
        )


def _bind_incident_to_published_stage(client: TestClient, incident_id: str, event_id: str, *, publish: bool) -> str:
    """Point the incident at the seeded Level 1 stage and (optionally) mark
    that stage released + published, seeding a base award so the snapshot has
    a meaningful pre-penalty total."""
    stage_id = _level_stage(event_id, 1)
    ctx = _team_context("p1.team1@example.com")
    with app_session() as s:
        s.execute(
            text("UPDATE app.incidents SET stage_id = CAST(:st AS uuid) WHERE id = CAST(:i AS uuid)"),
            {"st": stage_id, "i": incident_id},
        )
        s.execute(
            text(
                "INSERT INTO app.score_ledger_entries (id, tenant_id, event_id, stage_id, team_id, "
                "component, kind, points, reason_code) VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), "
                "CAST(:event AS uuid), CAST(:stage AS uuid), CAST(:team AS uuid), 'bug_award', 'award', "
                "50.0, 'snapshot-fixture')"
            ),
            {
                "id": str(uuid.uuid4()),
                "tenant": ctx["tenant_id"],
                "event": ctx["event_id"],
                "stage": stage_id,
                "team": ctx["team_id"],
            },
        )
        if publish:
            s.execute(
                text(
                    "UPDATE app.stages SET status='released', results_published_at = now() WHERE id = CAST(:st AS uuid)"
                ),
                {"st": stage_id},
            )
    return stage_id


def _confirm_incident(organizer: TestClient, incident_id: str) -> None:
    organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "under_review"}).raise_for_status()
    organizer.patch(f"/v1/admin/incidents/{incident_id}/status", json={"status": "confirmed"}).raise_for_status()


def _public_snapshot_count(stage_id: str) -> int:
    with app_session() as s:
        return int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.leaderboard_snapshots WHERE stage_id = CAST(:s AS uuid) "
                    "AND visibility = 'public'"
                ),
                {"s": stage_id},
            ).scalar_one()
        )


def _snapshot_row_score(stage_id: str, team_id: str) -> dict | None:
    with app_session() as s:
        payload = s.execute(
            text(
                "SELECT payload FROM app.leaderboard_snapshots WHERE stage_id = CAST(:s AS uuid) "
                "AND visibility = 'public' ORDER BY version DESC LIMIT 1"
            ),
            {"s": stage_id},
        ).scalar_one()
    rows = [r for r in (payload or {}).get("rows", []) if r.get("team_id") == team_id]
    return rows[0] if rows else None


def _ledger_total(stage_id: str, team_id: str) -> float:
    with app_session() as s:
        total = s.execute(
            text(
                "SELECT COALESCE(SUM(points), 0) FROM app.score_ledger_entries "
                "WHERE stage_id = CAST(:s AS uuid) AND team_id = CAST(:t AS uuid)"
            ),
            {"s": stage_id, "t": team_id},
        ).scalar_one()
    return float(total)


def _penalty_rows(incident_id: str) -> list[dict]:
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT points, kind, category FROM app.score_ledger_entries WHERE incident_id = CAST(:i AS uuid)"
                ),
                {"i": incident_id},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def _apply_penalty(admin: TestClient, incident_id: str):
    return admin.post(
        f"/v1/admin/incidents/{incident_id}/penalty",
        json={"amount": 10, "reason": "Confirmed misconduct (snapshot refresh)", "confirm": True},
    )


# --- post-publication penalty refreshes the snapshot ---------------------------


def test_post_publication_penalty_refreshes_public_snapshot(client):
    from app import evaluator

    incident_id = _create_incident(client)
    organizer = _staff(client, "organizer@example.com")
    event_id = _team_context("p1.team1@example.com")["event_id"]
    stage_id = _bind_incident_to_published_stage(client, incident_id, event_id, publish=True)
    team_id = _team_context("p1.team1@example.com")["team_id"]

    # pre-penalty public snapshot (total 50.0)
    evaluator.refresh_leaderboard({"stage_id": stage_id, "visibility": "public"})
    assert _public_snapshot_count(stage_id) == 1
    assert _snapshot_row_score(stage_id, team_id)["score"] == 50.0

    _confirm_incident(organizer, incident_id)
    admin = _admin_with_step_up(client)
    applied = _apply_penalty(admin, incident_id)

    assert applied.status_code == 200, applied.text
    assert applied.json()["snapshot_refresh_queued"] is True
    worker_drain()

    penalties = _penalty_rows(incident_id)
    assert len(penalties) == 1 and float(penalties[0]["points"]) == -10.0
    assert penalties[0]["kind"] == "penalty" and penalties[0]["category"] == "malpractice"

    # refreshed public snapshot now carries the adjusted total
    assert _public_snapshot_count(stage_id) == 2, "post-publication penalty must build a NEW public snapshot"
    row = _snapshot_row_score(stage_id, team_id)
    assert row["score"] == 40.0, row

    # ledger net, participant results endpoint and snapshot agree
    expected = _ledger_total(stage_id, team_id)
    assert expected == 40.0
    pc = participant_client(client, "p1.team1@example.com")
    results = pc.get(f"/v1/results/{stage_id}").json()
    assert results["released"] is True, results
    assert results["total"] == expected, results
    board = pc.get(f"/v1/leaderboard/{stage_id}").json()
    assert board["visible"] is True, board
    board_rows = [r for r in board["snapshot"]["rows"] if r["team_id"] == team_id]
    assert board_rows and board_rows[0]["score"] == expected, board["snapshot"]


def test_unpublished_stage_gets_no_snapshot_mutation(client):
    incident_id = _create_incident(client)
    organizer = _staff(client, "organizer@example.com")
    event_id = _team_context("p1.team1@example.com")["event_id"]
    stage_id = _bind_incident_to_published_stage(client, incident_id, event_id, publish=False)

    _confirm_incident(organizer, incident_id)
    admin = _admin_with_step_up(client)
    applied = _apply_penalty(admin, incident_id)

    assert applied.status_code == 200, applied.text
    # PDF-Q9: the flag is now always present on apply_penalty; False here
    # means the stage is unpublished, so no public refresh was queued (the
    # pre-Q9 contract was field absence). The behavioral pins below carry
    # the real no-snapshot-mutation invariant.
    assert applied.json()["snapshot_refresh_queued"] is False, applied.text
    worker_drain()
    # penalty landed, but no public snapshot exists and none was built
    assert len(_penalty_rows(incident_id)) == 1
    assert _public_snapshot_count(stage_id) == 0


def test_duplicate_penalty_delivery_stays_one_row(client):
    incident_id = _create_incident(client)
    organizer = _staff(client, "organizer@example.com")
    event_id = _team_context("p1.team1@example.com")["event_id"]
    stage_id = _bind_incident_to_published_stage(client, incident_id, event_id, publish=True)
    team_id = _team_context("p1.team1@example.com")["team_id"]

    _confirm_incident(organizer, incident_id)
    admin = _admin_with_step_up(client)
    first = _apply_penalty(admin, incident_id)
    assert first.status_code == 200, first.text
    duplicate = _apply_penalty(admin, incident_id)

    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    worker_drain()
    assert len(_penalty_rows(incident_id)) == 1
    assert _ledger_total(stage_id, team_id) == 40.0
