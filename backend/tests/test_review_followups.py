"""Regression tests for the PR #55 multi-lens review follow-ups.

Covers the review findings that shipped without a failing test: the own-team
rank fan-out (REM-049), the rescore gates (REM-007), the /v1/submissions kill
switch (REM-036), the minimum-client-version gate (REM-075), ETag/304 round
trips (REM-055), the concurrent same-key idempotency race (REM-053),
announcements audience and cursor semantics (REM-034/028), finalize preflight
blockers (REM-006), audit tamper detection (REM-017), the retained
first-password claim boundary (REM-004), REASON_REQUIRED (REM-005), and the
worker leader lock / lease requeue / drain stop (REM-021/070).
"""

from __future__ import annotations

import threading
import uuid

import psycopg
import pytest
from conftest import PGPORT, STAFF_PW, TEST_DB, login, participant_client, worker_drain
from fastapi.testclient import TestClient
from sqlalchemy import text

PGADMIN_DSN = f"host=127.0.0.1 port={PGPORT} dbname={TEST_DB} user=pgadmin"


def _report(challenge_id: str, **over):
    body = {
        "kind": "bug_report",
        "challenge_id": challenge_id,
        "file_path": "http/routes/notes.js",
        "line_start": 44,
        "line_end": 46,
        "category": "data_handling",
        "title": "Delete uses author id as note id",
        "description": "The delete route passes note.author_id into a query that matches by note id.",
        "evidence": "DELETE /api/notes/2 removed note 1 for user id 1.",
    }
    body.update(over)
    return body


def _stepped_up(client: TestClient, email: str = "organizer@example.com") -> TestClient:
    from fastapi.testclient import TestClient as TC

    token = login(client, email)["access_token"]
    oc = TC(client.app)
    oc.headers.update({"Authorization": f"Bearer {token}"})
    r = oc.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert r.status_code == 200, r.text
    return oc


def _team_context(email: str) -> dict:
    from app.db import app_session

    with app_session() as s:
        return dict(
            s.execute(
                text(
                    "SELECT u.id AS author_id, tm.team_id, t.event_id, e.tenant_id "
                    "FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "WHERE u.email = :e LIMIT 1"
                ),
                {"e": email},
            )
            .mappings()
            .one()
        )


def _submit_report(client: TestClient, email: str) -> dict:
    pc = participant_client(client, email)
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    r = pc.post("/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    return r.json()


# --- REM-049: own-team rank ------------------------------------------------------


def test_own_team_rank_counts_teams_not_member_rows(client):
    """The rank must count teams with higher totals, not member-row multiples.

    The buggy query joined team_members to the ledger, multiplying each team's
    total by its member count (and counting the caller's own team), so every
    multi-member team got a wrong rank and the top team ranked >= 2.
    """
    pc = participant_client(client, "p1.team1@example.com")
    stage_id = pc._stage_id
    t1 = _team_context("p1.team1@example.com")
    t2 = _team_context("p1.team2@example.com")
    from app.db import app_session

    with app_session() as s:
        for team, points in ((t1, 100.0), (t1, 10.0), (t2, 40.0)):
            s.execute(
                text(
                    "INSERT INTO app.score_ledger_entries "
                    "(id, tenant_id, event_id, stage_id, team_id, component, kind, points, reason_code) "
                    "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), "
                    "CAST(:stage AS uuid), CAST(:team AS uuid), 'bug_award', 'award', :points, 'review-fixture')"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "tenant": str(t1["tenant_id"]),
                    "event": str(t1["event_id"]),
                    "stage": stage_id,
                    "team": str(team["team_id"]),
                    "points": points,
                },
            )
    _set_stage_via_sql(stage_id, status="released", published=True)

    top = pc.get(f"/v1/results/{stage_id}")
    assert top.status_code == 200, top.text
    assert top.json()["total"] == 110.0
    assert top.json()["rank"] == 1, top.json()

    other = participant_client(client, "p1.team2@example.com")
    below = other.get(f"/v1/results/{stage_id}")
    assert below.status_code == 200, below.text
    assert below.json()["total"] == 40.0
    assert below.json()["rank"] == 2, below.json()


def _set_stage_via_sql(stage_id: str, *, status: str, published: bool) -> None:
    from app.db import app_session

    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.stages SET status = :status, "
                "results_published_at = CASE WHEN :published THEN now() ELSE NULL END "
                "WHERE id = CAST(:s AS uuid)"
            ),
            {"status": status, "published": published, "s": stage_id},
        )


# --- REM-007: rescore gates ------------------------------------------------------


def test_rescore_happy_path_reruns_terminal_bug_report(client):
    pc = participant_client(client, "p1.team1@example.com")
    receipt = _submit_report(client, "p1.team1@example.com")
    worker_drain()
    # The evaluator routes this classic report to a human reviewer first;
    # rescore accepts a terminal submission, so finish the review first.
    from app.db import app_session

    with app_session() as s:
        status = s.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:sid AS uuid)"),
            {"sid": receipt["submission_id"]},
        ).scalar_one()
    if status not in ("matched_auto", "decided", "duplicate", "rejected_auto", "ledgered", "disputed"):
        with app_session() as s:
            item = s.execute(
                text("SELECT id FROM app.review_items WHERE submission_id = CAST(:sid AS uuid) LIMIT 1"),
                {"sid": receipt["submission_id"]},
            ).first()
        assert item is not None, status
        reviewer_token = login(client, "reviewer1@example.com")["access_token"]
        reviewer = TestClient(pc.app)
        reviewer.headers.update({"Authorization": f"Bearer {reviewer_token}"})
        assert reviewer.post(f"/v1/review/items/{item[0]}/claim").status_code == 200
        decision = reviewer.post(
            f"/v1/review/items/{item[0]}/decision",
            json={"decision": "accept_full", "rubric": {}, "notes": "Terminal decision before rescore."},
        )
        assert decision.status_code == 200, decision.text
        worker_drain()
    oc = _stepped_up(client)
    r = oc.post(
        f"/v1/admin/submissions/{receipt['submission_id']}/rescore",
        json={"reason": "Re-run after a ground-truth revision."},
    )
    assert r.status_code == 202, r.text
    assert r.json() == {"ok": True, "submission_id": receipt["submission_id"]}
    worker_drain()
    with app_session() as s:
        audited = s.execute(
            text("SELECT count(*) FROM audit.entries WHERE action = 'scoring.rescore_requested' AND entity_id = :sid"),
            {"sid": receipt["submission_id"]},
        ).scalar_one()
    assert int(audited) == 1


def test_rescore_refused_after_publication(client):
    participant_client(client, "p1.team1@example.com")
    fixture = _decided_report_fixture("p1.team1@example.com")
    _set_stage_via_sql(pc_stage_id(client), status="released", published=True)
    oc = _stepped_up(client)
    r = oc.post(
        f"/v1/admin/submissions/{fixture['submission_id']}/rescore",
        json={"reason": "Late rescore must be refused."},
    )
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "RESCORE_NOT_AVAILABLE"
    assert r.json()["error"]["details"]["published"] is True
    # The refusal must leave the terminal verdict untouched.
    from app.db import app_session

    with app_session() as s:
        row = s.execute(
            text("SELECT status, matched_bug_code FROM app.submissions WHERE id = CAST(:sid AS uuid)"),
            {"sid": fixture["submission_id"]},
        ).one()
    assert row[0] in ("matched_auto", "decided", "duplicate", "ledgered"), row


def pc_stage_id(client) -> str:
    pc = participant_client(client, "p1.team1@example.com")
    return str(pc._stage_id)


def _decided_report_fixture(email: str) -> dict:
    """A terminal bug_report submission on the caller's main stage (direct SQL)."""
    from app.db import app_session

    ctx = _team_context(email)
    with app_session() as s:
        stage_id = str(
            s.execute(
                text(
                    "SELECT st.id FROM app.stages st WHERE st.event_id = CAST(:e AS uuid) "
                    "AND st.kind <> 'level' ORDER BY st.ordinal DESC LIMIT 1"
                ),
                {"e": str(ctx["event_id"])},
            ).scalar_one()
        )
        challenge_version_id = str(
            s.execute(
                text("SELECT id FROM app.challenge_versions WHERE event_id = CAST(:e AS uuid) LIMIT 1"),
                {"e": str(ctx["event_id"])},
            ).scalar_one()
        )
        submission_id = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                "idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:cv AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), 'bug_report', :key, '{}'::jsonb, "
                ":hash, 'decided', :receipt, 'Decided fixture', now())"
            ),
            {
                "id": submission_id,
                "tenant": str(ctx["tenant_id"]),
                "event": str(ctx["event_id"]),
                "stage": stage_id,
                "cv": challenge_version_id,
                "team": str(ctx["team_id"]),
                "author": str(ctx["author_id"]),
                "key": f"decided-{uuid.uuid4().hex[:12]}",
                "hash": "c" * 64,
                "receipt": uuid.uuid4().hex[:16].upper(),
            },
        )
    return {"submission_id": submission_id}


def test_rescore_refused_for_level_kind(client):
    participant_client(client, "p1.team1@example.com")
    from app.db import app_session

    with app_session() as s:
        level_stage = str(
            s.execute(
                text(
                    "SELECT st.id FROM app.stages st JOIN app.events e ON e.id = st.event_id "
                    "JOIN app.teams t ON t.event_id = e.id "
                    "JOIN app.team_members tm ON tm.team_id = t.id "
                    "JOIN app.users u ON u.id = tm.user_id "
                    "WHERE u.email = 'p1.team1@example.com' AND st.kind = 'level' AND st.ordinal = 1 LIMIT 1"
                )
            ).scalar_one()
        )
    fixture = _insert_level_submission(level_stage)
    oc = _stepped_up(client)
    r = oc.post(
        f"/v1/admin/submissions/{fixture['submission_id']}/rescore",
        json={"reason": "Level submissions use another evaluator."},
    )
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "RESCORE_NOT_AVAILABLE"
    assert r.json()["error"]["details"]["kind"] == "level_report"


def _insert_level_submission(level_stage_id: str, *, status: str = "matched_auto") -> dict:
    from app.db import app_session

    ctx = _team_context("p1.team1@example.com")
    submission_id = str(uuid.uuid4())
    with app_session() as s:
        challenge_version_id = str(
            s.execute(
                text("SELECT id FROM app.challenge_versions WHERE event_id = CAST(:e AS uuid) LIMIT 1"),
                {"e": str(ctx["event_id"])},
            ).scalar_one()
        )
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                "idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:cv AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), 'level_report', :key, '{}'::jsonb, "
                ":hash, :status, :receipt, 'Level fixture', now())"
            ),
            {
                "id": submission_id,
                "tenant": str(ctx["tenant_id"]),
                "event": str(ctx["event_id"]),
                "stage": level_stage_id,
                "cv": challenge_version_id,
                "team": str(ctx["team_id"]),
                "author": str(ctx["author_id"]),
                "key": f"level-{uuid.uuid4().hex[:12]}",
                "hash": "b" * 64,
                "status": status,
                "receipt": uuid.uuid4().hex[:16].upper(),
            },
        )
    return {"submission_id": submission_id}


# --- REM-036: kill switch scope --------------------------------------------------


def test_submissions_kill_switch_gates_classic_intake_too(client, staff_identity_app_session):
    # staff_identity_app_session (PR #71 review finding 2): the admin flag
    # flip writes app.feature_flags (admin-plane; the narrowed app_api role
    # is refused, exactly as in production where the staff app runs as
    # admin_api).
    pc = participant_client(client, "p1.team1@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    oc = _stepped_up(client, "admin@example.com")
    try:
        off = oc.post(
            "/v1/admin/ops/flags/flag_submissions_enabled",
            json={"enabled": False, "reason": "incident drill"},
        )
        assert off.status_code == 200, off.text
        blocked = pc.post(
            "/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": str(uuid.uuid4())}
        )
        assert blocked.status_code == 503, blocked.text
        assert blocked.json()["error"]["code"] == "SUBMISSIONS_DISABLED"
    finally:
        oc.post(
            "/v1/admin/ops/flags/flag_submissions_enabled",
            json={"enabled": True, "reason": "restore after drill"},
        ).raise_for_status()
    ok = pc.post(
        "/v1/submissions",
        json=_report(asg["challenge_id"], title="Accepted again after restore"),
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert ok.status_code == 202, ok.text


# --- REM-075: minimum client version ---------------------------------------------


def test_minimum_client_version_gate_fails_closed(client):
    from app.config import settings

    pc = participant_client(client, "p1.team1@example.com")
    old = settings.minimum_client_version
    settings.minimum_client_version = "9.9.9"
    try:
        # A stale cached SPA sends no version header: the gate must reject it,
        # not skip it, otherwise arming MINIMUM_CLIENT_VERSION protects nothing.
        no_header = pc.get("/v1/state")
        assert no_header.status_code == 426, no_header.text
        assert no_header.json()["error"]["code"] == "CLIENT_VERSION_UNSUPPORTED"
        stale = pc.get("/v1/state", headers={"X-Client-Version": "1.0.0"})
        assert stale.status_code == 426, stale.text
        current = pc.get("/v1/state", headers={"X-Client-Version": "9.9.9"})
        assert current.status_code == 200, current.text
    finally:
        settings.minimum_client_version = old
    after = pc.get("/v1/state")
    assert after.status_code == 200, after.text


# --- REM-055: ETag/304 -----------------------------------------------------------


def test_state_and_config_etag_round_trip(client):
    pc = participant_client(client, "p1.team1@example.com")
    for path in ("/v1/state", "/v1/config"):
        first = pc.get(path)
        assert first.status_code == 200, (path, first.text)
        etag = first.headers.get("ETag")
        assert etag, f"{path} returned no ETag"
        cached = pc.get(path, headers={"If-None-Match": etag})
        assert cached.status_code == 304, (path, cached.status_code, cached.text)
        assert not cached.content, "a 304 must carry an empty body"


# --- REM-053: concurrent same-key race -------------------------------------------


def test_concurrent_same_key_converges_to_one_receipt(client):
    pc = participant_client(client, "p1.team1@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    key = str(uuid.uuid4())
    token = pc.headers["Authorization"]
    outcomes: list = []
    barrier = threading.Barrier(2)

    def submit():
        c = TestClient(pc.app)
        c.headers.update({"Authorization": token})
        barrier.wait()
        outcomes.append(c.post("/v1/submissions", json=_report(asg["challenge_id"]), headers={"Idempotency-Key": key}))

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(outcomes) == 2
    # The savepoint/IntegrityError replay must converge both callers on the
    # SAME receipt: no 500, no second submission row.
    assert all(r.status_code == 202 for r in outcomes), [r.status_code for r in outcomes]
    ids = {r.json()["submission_id"] for r in outcomes}
    assert len(ids) == 1, ids
    from app.db import app_session

    with app_session() as s:
        rows = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE idempotency_key = :k"), {"k": key}
        ).scalar_one()
    assert int(rows) == 1


def test_concurrent_same_key_different_payload_yields_one_winner(client):
    pc = participant_client(client, "p2.team2@example.com")
    asg = pc.get("/v1/assignments").json()["assignments"][0]
    key = str(uuid.uuid4())
    token = pc.headers["Authorization"]
    outcomes: list = []
    barrier = threading.Barrier(2)

    def submit(title: str):
        c = TestClient(pc.app)
        c.headers.update({"Authorization": token})
        barrier.wait()
        outcomes.append(
            c.post(
                "/v1/submissions",
                json=_report(asg["challenge_id"], title=title),
                headers={"Idempotency-Key": key},
            )
        )

    threads = [
        threading.Thread(target=submit, args=("Payload A",)),
        threading.Thread(target=submit, args=("Payload B",)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    codes = sorted(r.status_code for r in outcomes)
    assert codes == [202, 409], [r.status_code for r in outcomes]
    conflict = next(r for r in outcomes if r.status_code == 409)
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    from app.db import app_session

    with app_session() as s:
        rows = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE idempotency_key = :k"), {"k": key}
        ).scalar_one()
    assert int(rows) == 1


# --- REM-034/028: announcements audience + cursor ---------------------------------


def test_announcements_audience_and_cursor_pagination(client):
    pc = participant_client(client, "p1.team1@example.com")
    from app.db import app_session

    ctx = _team_context("p1.team1@example.com")
    with app_session() as s:
        organizer_id = str(
            s.execute(text("SELECT id FROM app.users WHERE email = 'organizer@example.com'")).scalar_one()
        )
        for i in range(25):
            s.execute(
                text(
                    "INSERT INTO app.announcements (id, event_id, severity, audience, body, created_by, created_at) "
                    "VALUES (CAST(:id AS uuid), CAST(:event AS uuid), 'info', 'all', :body, "
                    "CAST(:author AS uuid), now() - make_interval(mins => :mins))"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "event": str(ctx["event_id"]),
                    "body": f"Announcement {i}",
                    "author": organizer_id,
                    "mins": 60 - i,
                },
            )
        s.execute(
            text(
                "INSERT INTO app.announcements (id, event_id, severity, audience, body, created_by, created_at) "
                "VALUES (CAST(:id AS uuid), CAST(:event AS uuid), 'warning', 'staff', :body, "
                "CAST(:author AS uuid), now())"
            ),
            {
                "id": str(uuid.uuid4()),
                "event": str(ctx["event_id"]),
                "body": "Staff-only coordination note",
                "author": organizer_id,
            },
        )

    # Audience: participants never see the staff row; staff see everything.
    page = pc.get("/v1/announcements", params={"limit": 50}).json()
    participant_bodies = [a["body"] for a in page["announcements"]]
    assert "Staff-only coordination note" not in participant_bodies
    assert len(participant_bodies) >= 25
    oc = TestClient(pc.app)
    oc.headers.update({"Authorization": f"Bearer {login(client, 'organizer@example.com')['access_token']}"})
    staff_page = oc.get("/v1/announcements", params={"limit": 50}).json()
    assert "Staff-only coordination note" in [a["body"] for a in staff_page["announcements"]]

    # Cursor: follow next_cursor to the end; the union is exactly the
    # participant-visible set, with no duplicates and no skipped rows.
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        params = {"limit": 10}
        if cursor:
            params["cursor"] = cursor
        resp = pc.get("/v1/announcements", params=params)
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        seen.extend(a["body"] for a in payload["announcements"])
        cursor = payload["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)), "cursor pagination duplicated a row"
    assert set(seen) == set(participant_bodies), "cursor pagination lost or invented rows"

    # A tampered cursor is a 422, not a 500 from inside PostgreSQL.
    bad = pc.get("/v1/announcements", params={"cursor": "not a timestamp xyz"})
    assert bad.status_code == 422, bad.text
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_admin = oc.get("/v1/admin/events", params={"cursor": "not a timestamp xyz"})
    assert bad_admin.status_code == 422, bad_admin.text
    assert bad_admin.json()["error"]["code"] == "VALIDATION_ERROR"


# --- REM-006: finalize preflight -------------------------------------------------


def test_finalize_blocked_by_open_review_item(client):
    _heal_audit_chain()
    participant_client(client, "p1.team1@example.com")  # event live
    oc = _stepped_up(client)
    event_id = oc.get("/v1/admin/events").json()["events"][0]["id"]
    ctx = _team_context("p1.team1@example.com")
    with psycopg.connect(PGADMIN_DSN) as conn:
        stage_id = conn.execute(
            "SELECT st.id FROM app.stages st JOIN app.events e ON e.id = st.event_id "
            "WHERE e.id = %s AND st.kind <> 'level' ORDER BY st.ordinal LIMIT 1",
            (str(ctx["event_id"]),),
        ).fetchone()[0]
    from test_release_barrier_and_late_mutations import _insert_review_fixture

    fixture = _insert_review_fixture(str(stage_id), status="needs_review", with_item=True)
    with psycopg.connect(PGADMIN_DSN) as conn:
        conn.execute("UPDATE app.events SET status = 'closed' WHERE id = %s", (str(event_id),))

    blocked = oc.post(f"/v1/admin/events/{event_id}/status", json={"status": "finalized", "reason": "Finalize test"})
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "FINALIZE_BLOCKED"

    # Resolve the review work; finalization proceeds.
    reviewer_token = login(client, "reviewer1@example.com")["access_token"]
    reviewer = TestClient(oc.app)
    reviewer.headers.update({"Authorization": f"Bearer {reviewer_token}"})
    claimed = reviewer.post(f"/v1/review/items/{fixture['item_id']}/claim")
    assert claimed.status_code == 200, claimed.text
    decision = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/decision",
        json={"decision": "accept_full", "rubric": {}, "notes": "Resolved to unblock finalization."},
    )
    assert decision.status_code == 200, decision.text
    worker_drain()

    allowed = oc.post(f"/v1/admin/events/{event_id}/status", json={"status": "finalized", "reason": "Finalize test"})
    assert allowed.status_code == 200, allowed.text


def _last_review_item() -> dict:
    from app.db import app_session

    with app_session() as s:
        row = s.execute(
            text("SELECT id FROM app.review_items WHERE status <> 'decided' ORDER BY created_at DESC LIMIT 1")
        ).first()
    assert row is not None
    return {"item_id": str(row[0])}


def _heal_audit_chain() -> None:
    """Strip leftover tamper markers so a chain break is always this test's own.

    audit.entries is not reset by the per-test seed reset, so a tampered row
    from an interrupted run of the tamper test would otherwise fail every
    later finalize/release preflight in the session (and this test's own
    baseline assertion). Removing the marker key restores the original
    payload exactly, so the healed chain verifies intact again.
    """
    with psycopg.connect(PGADMIN_DSN) as conn:
        conn.execute("UPDATE audit.entries SET details = details - 'tampered' WHERE details ? 'tampered'")


# --- REM-017: audit tamper detection ---------------------------------------------


def test_audit_tamper_detection_reports_break(client):
    _heal_audit_chain()
    oc = _stepped_up(client)
    before = oc.get("/v1/admin/audit/verify")
    assert before.status_code == 200, before.text
    assert before.json()["intact"] is True

    # app_api cannot UPDATE audit.entries (append-only grants), so the tamper
    # uses the database-owner connection, as an attacker with that level of
    # access would. audit.entries is NOT reset by the per-test seed reset, so
    # the original row is restored in a finally block: a permanently broken
    # chain would fail every later finalize/release preflight in the session.
    with psycopg.connect(PGADMIN_DSN) as conn:
        row = conn.execute("SELECT id, details FROM audit.entries ORDER BY event_scope, seq LIMIT 1").fetchone()
        assert row is not None
        tampered_id, original_details = str(row[0]), row[1]
        conn.execute(
            "UPDATE audit.entries SET details = details || '{\"tampered\": true}'::jsonb WHERE id = %s",
            (tampered_id,),
        )
    try:
        after = oc.get("/v1/admin/audit/verify")
        assert after.status_code == 200, after.text
        payload = after.json()
        assert payload["intact"] is False, payload
        assert payload["broken_at"], payload
        assert payload["verified"] < payload["entries"], payload
    finally:
        with psycopg.connect(PGADMIN_DSN) as conn:
            conn.execute(
                "UPDATE audit.entries SET details = %s WHERE id = %s",
                (psycopg.types.json.Jsonb(original_details), tampered_id),
            )


# --- REM-004: first-password claim boundary ---------------------------------------


def test_first_password_claim_requires_team_membership(client, staff_identity_app_session):
    # staff_identity_app_session (PR #71 review finding 2): app_api can no
    # longer INSERT INTO app.users (the narrowed grants pin the escalation
    # path), so the fixture row is created with the staff-side admin_api
    # credential — the identity that legitimately manages accounts.
    from app.db import app_session

    email = f"lone.{uuid.uuid4().hex[:8]}@example.com"
    with app_session() as s:
        tenant_id = s.execute(text("SELECT tenant_id FROM app.events LIMIT 1")).scalar_one()
        s.execute(
            text(
                "INSERT INTO app.users (id, tenant_id, email, name, role) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), :email, 'Lone Participant', 'participant')"
            ),
            {"id": str(uuid.uuid4()), "tenant": str(tenant_id), "email": email},
        )
    # A passwordless participant with NO team membership must not have their
    # password claimable by email knowledge; the response is the generic 401.
    r = client.post("/v1/auth/login", json={"email": email, "password": "SomeNew!Password1"})
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    with app_session() as s:
        stored = s.execute(text("SELECT password_hash FROM app.users WHERE email = :e"), {"e": email}).scalar_one()
    assert stored is None, "the login attempt must not set the first password for a teamless user"


# --- REM-005: REASON_REQUIRED -----------------------------------------------------


def test_require_reason_rejects_blank_and_short():
    from app.errors import ApiError
    from app.routers.admin import _require_reason

    with pytest.raises(ApiError) as blank:
        _require_reason("   ")
    assert blank.value.code == "REASON_REQUIRED"
    with pytest.raises(ApiError) as short:
        _require_reason("xx")
    assert short.value.code == "REASON_REQUIRED"
    assert _require_reason("  valid reason  ") == "valid reason"


def test_stage_control_rejects_blank_reason(client):
    pc = participant_client(client, "p1.team1@example.com")
    oc = _stepped_up(client)
    r = oc.post(f"/v1/admin/stages/{pc._stage_id}/control", json={"action": "pause", "reason": "x"})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] in ("REASON_REQUIRED", "VALIDATION_ERROR")


# --- REM-021/070: worker leader lock, drain stop, lease requeue -------------------


def test_leader_lock_mutual_exclusion_and_release():
    import worker
    from app.auto_submit import AUTO_SUBMIT_LEADER_LOCK_KEY
    from app.db import app_engine

    worker._release_leader_lock()  # defensive: start each run from a clean state
    assert worker._try_acquire_leader_lock() is True
    try:
        with app_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as other:
            assert (
                other.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": AUTO_SUBMIT_LEADER_LOCK_KEY}).scalar()
                is False
            ), "a second connection must not acquire the held scheduler lock"
    finally:
        worker._release_leader_lock()
    assert worker._leader_lock_conn is None
    with app_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as other:
        assert (
            other.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": AUTO_SUBMIT_LEADER_LOCK_KEY}).scalar() is True
        ), "releasing the lock must let another worker take leadership"
        other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": AUTO_SUBMIT_LEADER_LOCK_KEY})


def test_drain_stop_when_prevents_new_claims():
    from app import jobs
    from app.db import app_session

    with app_session() as s:
        jid = jobs.enqueue(s, "refresh_leaderboard", {"stage_id": None})
    try:
        # A draining worker must stop claiming: the queued job stays queued.
        processed = jobs.drain(max_jobs=10, stop_when=lambda: True)
        assert processed == 0
        with app_session() as s:
            status = s.execute(text("SELECT status FROM app.jobs WHERE id = CAST(:j AS uuid)"), {"j": jid}).scalar_one()
        assert status == "queued"
    finally:
        with app_session() as s:
            s.execute(text("DELETE FROM app.jobs WHERE id = CAST(:j AS uuid)"), {"j": jid})


def test_requeue_owned_leases_only_requeues_own_jobs():
    from app.db import app_session, requeue_owned_leases

    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    mine_job, theirs_job = str(uuid.uuid4()), str(uuid.uuid4())
    with app_session() as s:
        for job_id, owner in ((mine_job, mine), (theirs_job, theirs)):
            s.execute(
                text(
                    "INSERT INTO app.jobs (id, kind, payload, status, attempts, lease_owner, lease_until) "
                    "VALUES (CAST(:id AS uuid), 'refresh_leaderboard', '{}'::jsonb, 'running', 1, "
                    ":owner, now() + interval '5 minutes')"
                ),
                {"id": job_id, "owner": owner},
            )
    try:
        with app_session() as s:
            requeued = requeue_owned_leases(s, mine)
        assert requeued == 1
        with app_session() as s:
            rows = dict(
                s.execute(
                    text("SELECT id::text, status FROM app.jobs WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                    {"a": mine_job, "b": theirs_job},
                ).all()
            )
        # Only this worker's lease is back on the queue (owner cleared); the
        # other worker's in-flight job is untouched.
        assert rows[mine_job] == "queued"
        assert rows[theirs_job] == "running"
    finally:
        with app_session() as s:
            s.execute(
                text("DELETE FROM app.jobs WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                {"a": mine_job, "b": theirs_job},
            )


def test_audit_chain_new_rows_use_keyed_hmac():
    """F-A-06: new audit rows are HMAC-keyed and the chain verifies."""
    import uuid as _uuid

    from app.audit import audit_verify, audit_write
    from app.db import app_session
    from sqlalchemy import text

    scope = f"test:hmac:{_uuid.uuid4()}"
    with app_session() as s:
        audit_write(
            s,
            actor_id=None,
            actor_role="system",
            action="test.hmac",
            entity_type="t",
            entity_id="1",
            request_id=f"r-hmac-{scope}",
            event_scope=scope,
        )
        algo = s.execute(
            text("SELECT hash_algo FROM audit.entries WHERE request_id = :r"),
            {"r": f"r-hmac-{scope}"},
        ).scalar_one()
        assert algo == "hmac"
        assert audit_verify(s, event_scope=scope)["intact"] is True


def test_audit_chain_verifies_legacy_sha256_rows():
    """F-A-06 back-compat: historical SHA-256 rows still verify after the upgrade."""
    import json
    import uuid as _uuid

    from app.audit import audit_verify
    from app.db import app_session
    from app.security import sha256_hex
    from sqlalchemy import text

    scope = f"test:legacy:{_uuid.uuid4()}"
    with app_session() as s:
        material = (
            f"GENESIS|None|system|test.legacy|t|1|r-legacy|{json.dumps({}, sort_keys=True, separators=(',', ':'))}"
        )
        legacy_hash = sha256_hex(material)
        s.execute(
            text(
                "INSERT INTO audit.entries (id, event_scope, seq, actor_id, actor_role, action, entity_type, "
                "entity_id, request_id, details, prev_hash, hash, hash_algo) "
                "VALUES (gen_random_uuid(), :scope, nextval('audit.entries_seq'), NULL, 'system', 'test.legacy', "
                "'t', '1', 'r-legacy', '{}'::jsonb, 'GENESIS', :h, 'sha256')"
            ),
            {"scope": scope, "h": legacy_hash},
        )
        assert audit_verify(s, event_scope=scope)["intact"] is True
