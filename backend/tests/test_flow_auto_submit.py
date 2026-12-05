"""Server-side auto-submit at the deadline: browser-closed durability,
idempotence and the manual-submit race (spec 7.5, acceptance 8/14)."""

from __future__ import annotations

import uuid

from conftest import worker_drain
from flow_helpers import TEAM1, TEAM2, enter_workspace, flow_client, go_live, lock_repo, submit_empty, submit_flags


def _expire_level(level_no: int, minutes_past: int = 10) -> None:
    from flow_helpers import db_exec

    db_exec(
        "UPDATE app.stages SET ends_at = now() - make_interval(mins => :m) WHERE kind = 'level' AND ordinal = :n",
        {"m": minutes_past, "n": level_no},
    )


def test_auto_submit_converts_server_draft_when_browser_closed(client):
    go_live(client)
    pcs = {e: flow_client(client, e) for e in TEAM1}
    lock_repo(pcs[TEAM1[0]]).raise_for_status()
    # the lead saved a flag draft, then the browser died before submitting
    line_a = 20
    draft = {
        "flags": [
            {
                "title": "Search never matches notes",
                "category": "input_validation",
                "description": "The LIKE comparison binds the raw term so wildcards are never applied.",
                "locations": [{"file_path": "config/env.js", "line_start": line_a, "line_end": line_a + 1}],
            }
        ]
    }
    r = pcs[TEAM1[0]].put("/v1/levels/1/draft", json={"payload": draft})
    assert r.status_code == 200
    for pc in pcs.values():
        enter_workspace(pc, 1)

    _expire_level(1)
    from app import auto_submit

    submitted = auto_submit.scan_and_submit()
    # Team 1 (4 members) converts their drafts; Team 2 (no lock) records misses
    assert submitted >= 4

    # the participant with the draft got their flag submitted server-side
    progress = pcs[TEAM1[0]].get("/v1/progress").json()
    assert progress["pointer"]["level_no"] == 2
    l1 = next(lvl for lvl in progress["levels"] if lvl["level_no"] == 1)
    assert l1["status"] == "auto_submitted"
    worker_drain()
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT payload FROM app.submissions WHERE author_id = CAST(:u AS uuid) "
                    "AND kind = 'level_report' ORDER BY received_at DESC LIMIT 1"
                ),
                {"u": pcs[TEAM1[0]].get("/v1/me").json()["id"]},
            )
            .mappings()
            .first()
        )
        assert row is not None
        assert row["payload"]["auto"] is True
        assert len(row["payload"]["flags"]) == 1

    # teammates without drafts got explicit empty auto-submissions
    empty_progress = pcs[TEAM1[1]].get("/v1/progress").json()
    l1_empty = next(lvl for lvl in empty_progress["levels"] if lvl["level_no"] == 1)
    assert l1_empty["status"] == "auto_submitted"


def test_auto_submit_is_idempotent_under_repeats(client):
    go_live(client)
    pcs = [flow_client(client, e) for e in TEAM1]
    lock_repo(pcs[0]).raise_for_status()
    for pc in pcs:
        enter_workspace(pc, 1)
    _expire_level(1)
    from app import auto_submit

    first = auto_submit.scan_and_submit()
    assert first >= 4
    second = auto_submit.scan_and_submit()
    assert second == 0
    third = auto_submit.scan_and_submit()
    assert third == 0

    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        n = s.execute(
            text(
                "SELECT count(*) FROM app.submissions s JOIN app.stages st ON st.id = s.stage_id "
                "WHERE st.kind = 'level' AND st.ordinal = 1"
            )
        ).scalar_one()
        assert int(n) == 4


def test_manual_submit_beats_the_scan_exactly_once(client):
    """A manual submit racing the deadline yields exactly one effective
    submission; whichever path wins, the other is a no-op (acceptance 14)."""
    go_live(client)
    pc = flow_client(client, TEAM1[0])
    lock_repo(pc).raise_for_status()
    enter_workspace(pc, 1).raise_for_status()
    _expire_level(1, minutes_past=10)
    from app import auto_submit

    auto_submit.scan_and_submit()
    # the scan already auto-submitted this participant
    r = submit_flags(
        pc,
        1,
        [
            {
                "title": "Late manual attempt after auto-submit",
                "category": "logic",
                "description": "This manual attempt arrives after the scheduler already submitted the level.",
                "locations": [{"file_path": "config/env.js", "line_start": 20, "line_end": 22}],
            }
        ],
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "LEVEL_ALREADY_SUBMITTED"

    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        n = s.execute(
            text(
                "SELECT count(*) FROM app.submissions s JOIN app.team_members tm ON tm.user_id = s.author_id "
                "JOIN app.users u ON u.id = s.author_id WHERE u.email = 'p1.team1@example.com' "
                "AND s.kind = 'level_report'"
            )
        ).scalar_one()
        assert int(n) == 1


def test_manual_submit_inside_grace_window_wins_over_deadline(client):
    go_live(client)
    pc = flow_client(client, TEAM2[0])
    lock_repo(pc, "A", key="lock-team2-grace").raise_for_status()
    enter_workspace(pc, 1).raise_for_status()
    # expire just past the window but WITHIN the 3 s grace seconds
    from flow_helpers import db_exec

    db_exec("UPDATE app.stages SET ends_at = now() - interval '2 seconds' WHERE kind = 'level' AND ordinal = 1")
    r = submit_empty(pc, 1)
    assert r.status_code == 202, r.text
    # now fully expire: the next participant is auto-submitted by the scheduler
    db_exec("UPDATE app.stages SET ends_at = now() - interval '30 seconds' WHERE kind = 'level' AND ordinal = 1")
    from app import auto_submit

    auto_submit.scan_and_submit()
    progress = pc.get("/v1/progress").json()
    l1 = next(lvl for lvl in progress["levels"] if lvl["level_no"] == 1)
    assert l1["status"] == "submitted"  # the manual receipt stands
    other = flow_client(client, TEAM2[1]).get("/v1/progress").json()
    l1_other = next(lvl for lvl in other["levels"] if lvl["level_no"] == 1)
    assert l1_other["status"] == "auto_submitted"


def test_no_lock_team_gets_missed_status_not_a_fabricated_submission(client):
    go_live(client)
    pc = flow_client(client, TEAM1[0])
    # no repo lock; the deadline passes
    _expire_level(1, minutes_past=5)
    from app import auto_submit

    auto_submit.scan_and_submit()
    progress = pc.get("/v1/progress").json()
    l1 = next(lvl for lvl in progress["levels"] if lvl["level_no"] == 1)
    assert l1["status"] == "missed"

    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        n = s.execute(
            text(
                "SELECT count(*) FROM app.submissions s JOIN app.users u ON u.id = s.author_id "
                "WHERE u.email = 'p1.team1@example.com'"
            )
        ).scalar_one()
        assert int(n) == 0


def test_admin_can_trigger_auto_submit_scan(client):
    go_live(client)
    from conftest import STAFF_PW, login
    from fastapi.testclient import TestClient

    # PR-71 review F4: the organizer credential is served by the STAFF portal.
    org = login(client, "organizer@example.com")
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    oc.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    r = oc.post("/v1/admin/jobs/auto-submit")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


def test_auto_submit_releases_the_stage_lock_before_payload_io(client, monkeypatch):
    """F-D-02: the stage row lock must not be held across the slow payload I/O."""
    from app import auto_submit
    from sqlalchemy import text

    go_live(client)
    pcs = {e: flow_client(client, e) for e in TEAM1}
    lock_repo(pcs[TEAM1[0]]).raise_for_status()
    for pc in pcs.values():
        enter_workspace(pc, 1)
    _expire_level(1)

    stage_id = pcs[TEAM1[0]].get("/v1/state").json()["round"]["id"]
    observed = {}
    real = auto_submit._auto_payload_for

    def spy(session, *args, **kwargs):
        # If the stage row were locked by this transaction, NOWAIT would fail.
        locked = (
            session.execute(
                text("SELECT 1 FROM app.stages WHERE id = CAST(:s AS uuid) FOR NO KEY UPDATE NOWAIT"),
                {"s": stage_id},
            ).first()
            is None
        )
        observed["stage_locked_during_io"] = locked
        return real(session, *args, **kwargs)

    monkeypatch.setattr(auto_submit, "_auto_payload_for", spy)
    auto_submit.scan_and_submit()

    assert observed, "the payload builder was never called"
    assert observed["stage_locked_during_io"] is False


def test_over_cap_draft_flags_are_dropped_explicitly(client):
    """F-B-09: an over-12 draft is truncated with an explicit note, not silently."""
    go_live(client)
    pcs = {e: flow_client(client, e) for e in TEAM1}
    lock_repo(pcs[TEAM1[0]]).raise_for_status()
    draft = {
        "flags": [
            {
                "title": f"Flag {i}",
                "category": "input_validation",
                "description": "A plausible finding used to exercise the cap.",
                "locations": [{"file_path": "config/env.js", "line_start": 1, "line_end": 2}],
            }
            for i in range(14)
        ]
    }
    pcs[TEAM1[0]].put("/v1/levels/1/draft", json={"payload": draft}).raise_for_status()
    for pc in pcs.values():
        enter_workspace(pc, 1)
    _expire_level(1)

    from app import auto_submit

    auto_submit.scan_and_submit()

    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        payload = s.execute(
            text(
                "SELECT payload FROM app.submissions WHERE author_id = CAST(:u AS uuid) "
                "AND kind = 'level_report' ORDER BY received_at DESC LIMIT 1"
            ),
            {"u": pcs[TEAM1[0]].get("/v1/me").json()["id"]},
        ).scalar_one()
    assert "over the 12-flag cap were dropped" in payload["auto_note"]
    assert len(payload["flags"]) == 12


def test_paused_stage_is_not_auto_submitted(client):
    """F-B-03: a paused stage's stopped clock must not trigger auto-submit."""
    go_live(client)
    pcs = {e: flow_client(client, e) for e in TEAM1}
    lock_repo(pcs[TEAM1[0]]).raise_for_status()
    for pc in pcs.values():
        enter_workspace(pc, 1)
    _expire_level(1)
    from flow_helpers import db_exec

    db_exec("UPDATE app.stages SET status = 'paused' WHERE kind = 'level' AND ordinal = 1", {})

    from app import auto_submit
    from app.db import app_session
    from sqlalchemy import text

    assert auto_submit.scan_and_submit() == 0
    with app_session() as s:
        count = s.execute(
            text(
                "SELECT count(*) FROM app.submissions s JOIN app.stages st ON st.id = s.stage_id "
                "WHERE st.kind = 'level' AND st.ordinal = 1 AND s.author_id = CAST(:u AS uuid)"
            ),
            {"u": pcs[TEAM1[0]].get("/v1/me").json()["id"]},
        ).scalar_one()
    assert count == 0


def test_scan_honors_user_scoped_time_adjustment_windows(client):
    """F-001 / BUG-003 regression: the auto-submit scan's prefilter sums only
    the GLOBAL (user_id IS NULL) adjustment rows; each participant's OWN window
    (global rows plus their personal rows, plus grace) decides their
    auto-submit.

    A level stage whose global close has just passed (30 s ago, grace 3 s):
    participant X holds a personal +60 s time_adjustment row keeping X's own
    window OPEN, participant Y holds none. The first scan auto-submits Y and
    leaves X untouched (in_progress, no submission, pointer unchanged);
    without the per-user fix the prefilter summed ALL adjustment rows, both
    users shared one shifted deadline and X would have been auto-submitted
    inside their still-open window. Flipping X's accommodation to -60 s
    (deterministic, no sleeping) closes X's own window, and the second scan
    auto-submits X from X's saved draft.
    """
    from app import auto_submit
    from app.db import app_session
    from flow_helpers import db_exec
    from sqlalchemy import text

    go_live(client)
    lead, other = (flow_client(client, email) for email in (TEAM1[0], TEAM1[1]))
    lock_repo(lead).raise_for_status()
    for pc in (lead, other):
        enter_workspace(pc, 1).raise_for_status()
    draft = {
        "flags": [
            {
                "title": "Search never matches notes",
                "category": "input_validation",
                "description": "The LIKE comparison binds the raw term so wildcards are never applied.",
                "locations": [{"file_path": "config/env.js", "line_start": 20, "line_end": 21}],
            }
        ]
    }
    saved = lead.put("/v1/levels/1/draft", json={"payload": draft})
    assert saved.status_code == 200, saved.text

    user_x = lead.get("/v1/me").json()["id"]
    user_y = other.get("/v1/me").json()["id"]
    with app_session() as s:
        stage_id = str(s.execute(text("SELECT id FROM app.stages WHERE kind = 'level' AND ordinal = 1")).scalar_one())
        admin_id = str(s.execute(text("SELECT id FROM app.users WHERE email = 'admin@example.com'")).scalar_one())
        pointer_x = tuple(
            s.execute(
                text(
                    "SELECT level_no, node FROM app.participant_pointers "
                    "WHERE user_id = CAST(:u AS uuid) AND event_id = "
                    "(SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid))"
                ),
                {"u": user_x, "s": stage_id},
            ).one()
        )

    # the global close has passed (30 s ago; grace is 3 s) and the scan
    # prefilter must see the stage as expired
    db_exec("UPDATE app.stages SET ends_at = now() - interval '30 seconds' WHERE kind = 'level' AND ordinal = 1", {})
    # X's personal +60 s accommodation keeps X's OWN window open
    adjustment = str(uuid.uuid4())
    db_exec(
        "INSERT INTO app.time_adjustments (id, stage_id, user_id, delta_seconds, reason_code, created_by) "
        "VALUES (CAST(:i AS uuid), CAST(:s AS uuid), CAST(:u AS uuid), 60, 'accommodation', CAST(:c AS uuid))",
        {"i": adjustment, "s": stage_id, "u": user_x, "c": admin_id},
    )

    first = auto_submit.scan_and_submit()
    assert first >= 1, "the scan must still process the globally-expired stage for the unadjusted participants"

    # Y is auto-submitted at the global close
    progress_y = other.get("/v1/progress").json()
    l1_y = next(lvl for lvl in progress_y["levels"] if lvl["level_no"] == 1)
    assert l1_y["status"] == "auto_submitted", progress_y
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM app.submissions WHERE author_id = CAST(:u AS uuid)"),
                {"u": user_y},
            ).scalar_one()
            >= 1
        ), "Y (no accommodation) must be auto-submitted by the first scan"

    # X is NOT: still in_progress, no submission, pointer unchanged
    progress_x = lead.get("/v1/progress").json()
    l1_x = next(lvl for lvl in progress_x["levels"] if lvl["level_no"] == 1)
    assert l1_x["status"] == "in_progress", progress_x
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM app.submissions WHERE author_id = CAST(:u AS uuid)"),
                {"u": user_x},
            ).scalar_one()
            == 0
        ), "X's own window is still open: the first scan must not auto-submit them"
        assert (
            tuple(
                s.execute(
                    text(
                        "SELECT level_no, node FROM app.participant_pointers "
                        "WHERE user_id = CAST(:u AS uuid) AND event_id = "
                        "(SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid))"
                    ),
                    {"u": user_x, "s": stage_id},
                ).one()
            )
            == pointer_x
        )

    # deterministically close X's window (no sleeping): flip the accommodation to -60 s
    db_exec("UPDATE app.time_adjustments SET delta_seconds = -60 WHERE id = CAST(:i AS uuid)", {"i": adjustment})
    second = auto_submit.scan_and_submit()
    assert second >= 1, "the second scan must now own X"

    progress_x2 = lead.get("/v1/progress").json()
    l1_x2 = next(lvl for lvl in progress_x2["levels"] if lvl["level_no"] == 1)
    assert l1_x2["status"] == "auto_submitted", progress_x2
    assert progress_x2["pointer"]["level_no"] == 2
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT payload FROM app.submissions WHERE author_id = CAST(:u AS uuid) "
                    "AND kind = 'level_report' ORDER BY received_at DESC LIMIT 1"
                ),
                {"u": user_x},
            )
            .mappings()
            .first()
        )
        assert row is not None, "X must now be auto-submitted from X's saved draft"
        assert row["payload"]["auto"] is True
        assert row["payload"]["flags"][0]["title"] == "Search never matches notes"


def test_scan_selects_stage_at_earliest_per_user_close(client):
    """Review round 2 (H1) regression: a personal deadline REDUCTION (negative
    delta_seconds; the admin validator caps only the absolute value) closes
    that participant's own window EARLIER than the stage's global close.

    Stage 1's global close is 50 minutes in the FUTURE; participant X holds a
    personal -3600 s reduction, so X's own window is already closed (their
    access is cut at their own deadline), while participant Y (no adjustment)
    still has the whole global window ahead. The scan must select the stage at
    the EARLIEST per-user close and auto-submit X from X's saved draft now -
    the old global-only prefilter never selected the stage until the global
    deadline passed, stranding X for the remaining 50 minutes. Y must be left
    untouched: their own window is still open (the per-user gate is a silent
    no-op, so early stage selection can never mis-submit them).
    """
    from app import auto_submit
    from app.db import app_session
    from flow_helpers import db_exec
    from sqlalchemy import text

    go_live(client)
    lead, other = (flow_client(client, email) for email in (TEAM1[0], TEAM1[1]))
    lock_repo(lead).raise_for_status()
    for pc in (lead, other):
        enter_workspace(pc, 1).raise_for_status()
    draft = {
        "flags": [
            {
                "title": "Search never matches notes",
                "category": "input_validation",
                "description": "The LIKE comparison binds the raw term so wildcards are never applied.",
                "locations": [{"file_path": "config/env.js", "line_start": 20, "line_end": 21}],
            }
        ]
    }
    saved = lead.put("/v1/levels/1/draft", json={"payload": draft})
    assert saved.status_code == 200, saved.text

    user_x = lead.get("/v1/me").json()["id"]
    user_y = other.get("/v1/me").json()["id"]
    with app_session() as s:
        stage_id = str(s.execute(text("SELECT id FROM app.stages WHERE kind = 'level' AND ordinal = 1")).scalar_one())
        admin_id = str(s.execute(text("SELECT id FROM app.users WHERE email = 'admin@example.com'")).scalar_one())
        pointer_y = tuple(
            s.execute(
                text(
                    "SELECT level_no, node FROM app.participant_pointers "
                    "WHERE user_id = CAST(:u AS uuid) AND event_id = "
                    "(SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid))"
                ),
                {"u": user_y, "s": stage_id},
            ).one()
        )

    # the GLOBAL close is far in the future (50 minutes); the global-only
    # prefilter would not select this stage at all yet
    db_exec("UPDATE app.stages SET ends_at = now() + interval '50 minutes' WHERE kind = 'level' AND ordinal = 1", {})
    # X's personal -3600 s reduction (the per-call cap) closes X's OWN window
    # 59 minutes before the global close: already closed at scan time
    db_exec(
        "INSERT INTO app.time_adjustments (id, stage_id, user_id, delta_seconds, reason_code, created_by) "
        "VALUES (CAST(:i AS uuid), CAST(:s AS uuid), CAST(:u AS uuid), -3600, 'penalty', CAST(:c AS uuid))",
        {"i": str(uuid.uuid4()), "s": stage_id, "u": user_x, "c": admin_id},
    )

    first = auto_submit.scan_and_submit()
    assert first >= 1, "the scan must select the stage at X's earliest per-user close and process X"

    # X is auto-submitted at X's OWN (reduced) deadline, from X's saved draft
    progress_x = lead.get("/v1/progress").json()
    l1_x = next(lvl for lvl in progress_x["levels"] if lvl["level_no"] == 1)
    assert l1_x["status"] == "auto_submitted", progress_x
    assert progress_x["pointer"]["level_no"] == 2, progress_x
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT payload FROM app.submissions WHERE author_id = CAST(:u AS uuid) "
                    "AND kind = 'level_report' ORDER BY received_at DESC LIMIT 1"
                ),
                {"u": user_x},
            )
            .mappings()
            .first()
        )
        assert row is not None, "X must be auto-submitted at their own reduced deadline, not at the global one"
        assert row["payload"]["auto"] is True
        assert row["payload"]["flags"][0]["title"] == "Search never matches notes"

    # Y is untouched: their own window is still open (global close ahead), and
    # the per-user gate makes the early stage selection a silent no-op for them
    progress_y = other.get("/v1/progress").json()
    l1_y = next(lvl for lvl in progress_y["levels"] if lvl["level_no"] == 1)
    assert l1_y["status"] == "in_progress", progress_y
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM app.submissions WHERE author_id = CAST(:u AS uuid)"),
                {"u": user_y},
            ).scalar_one()
            == 0
        ), "Y's own window is still open: the scan must not auto-submit them"
        assert (
            tuple(
                s.execute(
                    text(
                        "SELECT level_no, node FROM app.participant_pointers "
                        "WHERE user_id = CAST(:u AS uuid) AND event_id = "
                        "(SELECT event_id FROM app.stages WHERE id = CAST(:s AS uuid))"
                    ),
                    {"u": user_y, "s": stage_id},
                ).one()
            )
            == pointer_y
        ), "Y's pointer must be unchanged"
