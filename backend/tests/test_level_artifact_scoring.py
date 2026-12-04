"""Level 3/4 artifact scoring regressions (AUD-002, decision packet Q1-Q4).

Proves the L3/L4 claim+pay flow end to end through the real API surface:
artifact submission -> review accept -> per-ticket test results -> ledger,
with exactly-once behaviour under both orderings, per-ticket independence,
fail-closed ticket validation, reconciliation across ledger / submission
scores / leaderboard after publication, and the ADR-021 publication barrier
staying intact for artifact stages.
"""

from __future__ import annotations

import json
import time
import uuid

from app.db import app_session
from conftest import STAFF_PW, login, worker_drain
from flow_helpers import (
    TEAM1,
    advance_team,
    enter_workspace,
    flow_client,
    go_live,
    gt_level_points,
    lock_repo,
    open_level_window,
    submit_empty,
)
from sqlalchemy import text

RUBRIC_ACCEPT = {
    "functionality": 1.0,
    "root_cause": 0.9,
    "code_quality": 0.8,
    "testing": 0.7,
    "evidence": 0.75,
}


def _diff_bytes() -> bytes:
    return (
        b"--- a/http/routes/notes.js\n"
        b"+++ b/http/routes/notes.js\n"
        b"@@ -40,7 +40,7 @@\n"
        b"-    db.q.deleteNote.run(note.author_id)\n"
        b"+    db.q.deleteNote.run(note.id)\n"
    )


def _team_at_level(client, level: int, emails=TEAM1):
    """Advance the team to `level`, open the level window and return a
    signed-in participant client for the first member.

    Levels 1-2 advance with the standard empty-flag journey. To reach Level
    4, every member must pass Level 3, which requires an artifact: each
    member uploads and submits a diff artifact (the same fixture the L3
    scoring tests use), then the team gate lets the first member enter L4.
    """
    go_live(client)
    if level <= 2:
        advance_team(client, emails, upto_level=level - 1)
    else:
        advance_team(client, emails, upto_level=2)
        open_level_window(3)
        if level == 4:
            # every member must clear Level 3 before the team gate opens L4;
            # each submits a filler artifact (the caller scores the primary
            # member's real L3 journey separately; here L3 is a waypoint).
            for email in emails:
                member = flow_client(client, email)
                r = enter_workspace(member, 3)
                assert r.status_code == 200, f"{email} enter L3: {r.text}"
                _submit_artifact(client, member, 3)
    open_level_window(level)
    pc = flow_client(client, emails[0])
    r = enter_workspace(pc, level)
    assert r.status_code == 200, r.text
    return pc


def _submit_artifact(client, pc, level: int) -> str:
    up = pc.post(
        "/v1/uploads",
        params={"level": level},
        files={"file": (f"level{level}.diff", _diff_bytes())},
    )
    assert up.status_code == 200, up.text
    r = pc.post(
        f"/v1/levels/{level}/submit",
        json={"artifact_id": up.json()["artifact_id"]},
        headers={"Idempotency-Key": f"l{level}-{uuid.uuid4()}"},
    )
    assert r.status_code == 202, r.text
    worker_drain()
    return r.json()["submission_id"]


def _reviewer_client(client, email="reviewer1@example.com") -> object:
    rc = _bare_client(client, email)
    return rc


def _bare_client(client, email: str):
    from fastapi.testclient import TestClient

    token = login(client, email)["access_token"]
    c = TestClient(client.app)
    c.headers.update({"Authorization": f"Bearer {token}"})
    return c


def _decide_open_item(client, submission_id: str, decision: str, rubric: dict) -> None:
    """A reviewer claims and decides the open review item of a submission."""
    rc = _reviewer_client(client)
    q = rc.get("/v1/review/queue").json()
    item = next(
        (i for i in q["items"] if i["submission_id"] == submission_id and i["status"] == "open"),
        None,
    )
    assert item is not None, f"no open review item for {submission_id}: {q['items']}"
    r = rc.post(f"/v1/review/items/{item['review_item_id']}/claim")
    assert r.status_code == 200, r.text
    r = rc.post(
        f"/v1/review/items/{item['review_item_id']}/decision",
        json={"decision": decision, "rubric": rubric, "notes": "artifact review"},
    )
    assert r.status_code == 200, r.text
    worker_drain()


def _stepped_up_organizer(client):
    oc = _bare_client(client, "organizer@example.com")
    r = oc.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert r.status_code == 200, r.text
    return oc


def _level_stage_id(level: int) -> str:
    with app_session() as s:
        return str(
            s.execute(
                text("SELECT id FROM app.stages WHERE kind = 'level' AND ordinal = :n"),
                {"n": level},
            ).scalar_one()
        )


def _challenge_id() -> str:
    with app_session() as s:
        return str(s.execute(text("SELECT id FROM app.challenge_versions WHERE slug = 'papyrus'")).scalar_one())


def _team_id_for(email: str) -> str:
    with app_session() as s:
        return str(
            s.execute(
                text(
                    "SELECT tm.team_id FROM app.team_members tm JOIN app.users u ON u.id = tm.user_id "
                    "WHERE u.email = :e"
                ),
                {"e": email},
            ).scalar_one()
        )


def _ledger_rows(stage_id: str, team_id: str) -> list[dict]:
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT component, points, award_unit_id, reason_code, note "
                    "FROM app.score_ledger_entries WHERE stage_id = CAST(:s AS uuid) "
                    "AND team_id = CAST(:t As uuid) AND kind = 'award' ORDER BY award_unit_id, component"
                ),
                {"s": stage_id, "t": team_id},
            )
            .mappings()
            .all()
        )
    return [{**dict(r), "points": float(r["points"])} for r in rows]


def _record_tickets(oc, submission_id: str, tickets: list[dict]):
    return oc.post(
        f"/v1/admin/challenges/{_challenge_id()}/ground-truth/test-results",
        json={"submission_id": submission_id, "tickets": tickets},
    )


def test_base_points_sum_equals_stage_max_points(seeded_db):
    """Task 2 assertion: the frozen per-ticket mapping sums to the seeded
    stage max_points for L3 and L4 (no invented numbers)."""
    from app.award_units import resolve_stage_tickets

    for level in (3, 4):
        stage_id = _level_stage_id(level)
        with app_session() as s:
            max_points = float(
                s.execute(
                    text("SELECT (config->>'max_points')::numeric FROM app.stages WHERE id = CAST(:i AS uuid)"),
                    {"i": stage_id},
                ).scalar_one()
            )
            units = resolve_stage_tickets(s, stage_id)
        assert len(units) == 10
        assert {u.award_unit_id for u in units} == (
            {f"L4-{t}" for t in _manifest_ticket_ids()} if level == 4 else set(_manifest_ticket_ids())
        )
        assert sum(u.base_points for u in units) == max_points == gt_level_points(level) == 315


def _manifest_ticket_ids() -> list[str]:
    from flow_helpers import REPAIR_SET_TICKETS

    return list(REPAIR_SET_TICKETS)


def test_accepted_l3_artifact_with_ticket_results_scores_nonzero_and_per_ticket_independent(client):
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    # partial per-ticket outcomes: only P1-01 fully passes, P2-04 half,
    # P2-01 records zero passes (must pay NO functional row for that ticket)
    r = _record_tickets(
        oc,
        submission_id,
        [
            {"ticket_id": "P1-01", "tests_passed": 4, "tests_total": 4},
            {"ticket_id": "P2-04", "tests_passed": 2, "tests_total": 4},
            {"ticket_id": "P2-01", "tests_passed": 0, "tests_total": 5},
        ],
    )
    assert r.status_code == 200, r.text
    worker_drain()
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)

    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    rows = _ledger_rows(stage_id, team_id)
    assert rows, "accepted L3 artifact must produce ledger entries"
    by_unit: dict[str, dict[str, dict]] = {}
    for row in rows:
        by_unit.setdefault(row["award_unit_id"], {})[row["component"]] = row
    # all ten tickets are claimed by the accept
    assert set(by_unit) == set(_manifest_ticket_ids())
    ticket_points = _ticket_base_points()
    for comps in by_unit.values():
        assert "code_review" in comps and comps["code_review"]["points"] > 0
        assert "evidence_report" in comps and comps["evidence_report"]["points"] > 0
    # per-ticket independence: functional_test exists only for tickets with
    # recorded passes, and the fraction applies to that ticket ONLY
    assert "functional_test" in by_unit["P1-01"]
    assert abs(by_unit["P1-01"]["functional_test"]["points"] - ticket_points["P1-01"] * 0.5 * 1.0) < 0.01
    assert abs(by_unit["P2-04"]["functional_test"]["points"] - ticket_points["P2-04"] * 0.5 * 0.5) < 0.01
    assert "functional_test" not in by_unit["P2-01"], "0 passed tests must pay no functional component"
    assert "functional_test" not in by_unit["P2-09"], "unrecorded ticket must pay no functional component"
    # evidence quality floors at max(axis, 0.6) -> axis 0.75 wins here
    assert abs(by_unit["P1-01"]["evidence_report"]["points"] - ticket_points["P1-01"] * 0.2 * 0.75) < 0.01


def _ticket_base_points() -> dict[str, float]:
    from flow_helpers import REPAIR_SET_TICKETS, gt_manifest

    ticket_points = {b["ticket"]: int(b["points"]) for b in gt_manifest()["bugs"]}
    return {t: float(ticket_points[t]) for t in REPAIR_SET_TICKETS}


def test_accepted_l4_artifact_scores_nonzero_with_l4_unit_keys(client):
    pc = _team_at_level(client, 4)
    submission_id = _submit_artifact(client, pc, 4)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P2-07", "tests_passed": 3, "tests_total": 3}])
    assert r.status_code == 200, r.text
    worker_drain()
    _decide_open_item(client, submission_id, "accept_partial", RUBRIC_ACCEPT)

    stage_id = _level_stage_id(4)
    team_id = _team_id_for(TEAM1[0])
    rows = _ledger_rows(stage_id, team_id)
    assert rows, "accepted L4 artifact must produce ledger entries"
    units = {row["award_unit_id"] for row in rows}
    assert units == {f"L4-{t}" for t in _manifest_ticket_ids()}, "L4 uses L4-<ticket> unit keys"
    ticket_points = _ticket_base_points()
    review_quality = (0.8 * 0.4 + 0.9 * 0.6) * 0.5  # accept_partial halves quality
    cr = next(r for r in rows if r["award_unit_id"] == "L4-P2-07" and r["component"] == "code_review")
    assert abs(cr["points"] - ticket_points["P2-07"] * 0.3 * review_quality) < 0.01
    fn = next(r for r in rows if r["award_unit_id"] == "L4-P2-07" and r["component"] == "functional_test")
    assert abs(fn["points"] - ticket_points["P2-07"] * 0.5 * 1.0) < 0.01


def test_duplicate_delivery_and_job_rerun_cannot_double_award(client):
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-04", "tests_passed": 2, "tests_total": 2}])
    assert r.status_code == 200, r.text
    worker_drain()
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)

    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    before = _ledger_rows(stage_id, team_id)
    total_before = sum(r["points"] for r in before)

    # re-run BOTH job kinds (at-least-once redelivery) - exactly-once must hold
    from app.evaluator import apply_level_test_results, apply_review_outcome

    with app_session() as s:
        review_id = str(
            s.execute(
                text("SELECT id FROM app.reviews WHERE submission_id = CAST(:s As uuid) ORDER BY created_at DESC"),
                {"s": submission_id},
            ).scalar_one()
        )
    apply_review_outcome({"submission_id": submission_id, "review_id": review_id, "decision": "accept_full"})
    apply_level_test_results({"submission_id": submission_id})

    after = _ledger_rows(stage_id, team_id)
    assert sum(r["points"] for r in after) == total_before, "redelivered jobs must not double-pay"
    # claims stay unique per (stage, team, unit)
    with app_session() as s:
        claims = int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.award_claims WHERE stage_id = CAST(:s As uuid) "
                    "AND team_id = CAST(:t As uuid)"
                ),
                {"s": stage_id, "t": team_id},
            ).scalar_one()
        )
    assert claims == 10, "one claim per ticket unit, re-runs add none"


def test_unknown_ticket_fails_closed_with_422_and_no_silent_zero(client):
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(
        oc,
        submission_id,
        [
            {"ticket_id": "P1-01", "tests_passed": 1, "tests_total": 1},
            {"ticket_id": "NOT-A-TICKET", "tests_passed": 1, "tests_total": 1},
        ],
    )
    assert r.status_code == 422, r.text
    details = r.json()["error"]["details"]
    assert details["tickets"]["unknown"] == ["NOT-A-TICKET"]
    assert "P1-01" in details["tickets"]["expected"]
    # nothing was written: no result rows, no jobs
    with app_session() as s:
        n = int(s.execute(text("SELECT count(*) FROM app.level_ticket_results")).scalar_one())
        assert n == 0
        j = int(s.execute(text("SELECT count(*) FROM app.jobs WHERE kind = 'apply_level_test_results'")).scalar_one())
        assert j == 0


def test_first_outcome_final_rejects_re_recording_with_operator_guidance(client):
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-06", "tests_passed": 1, "tests_total": 2}])
    assert r.status_code == 200, r.text
    r2 = _record_tickets(oc, submission_id, [{"ticket_id": "P1-06", "tests_passed": 2, "tests_total": 2}])
    assert r2.status_code == 422, r2.text
    details = r2.json()["error"]["details"]
    assert details["tickets"]["already_recorded"] == ["P1-06"]
    assert "adjustment" in details["tickets"]["message"]


def test_both_orderings_converge_to_identical_totals(client):
    """results-before-review and review-before-results reach the same ledger
    total for the same tickets (team 2 runs the mirrored ordering)."""
    from flow_helpers import TEAM2

    # ordering A (team 1): results first, then review accept
    pc1 = _team_at_level(client, 3, TEAM1)
    sub1 = _submit_artifact(client, pc1, 3)
    oc = _stepped_up_organizer(client)
    tickets = [{"ticket_id": "P1-12", "tests_passed": 3, "tests_total": 4}]
    assert _record_tickets(oc, sub1, tickets).status_code == 200
    worker_drain()
    _decide_open_item(client, sub1, "accept_full", RUBRIC_ACCEPT)

    # ordering B (team 2): review accept first, then results
    pc2 = _team_at_level(client, 3, TEAM2)
    sub2 = _submit_artifact(client, pc2, 3)
    _decide_open_item(client, sub2, "accept_full", RUBRIC_ACCEPT)
    assert _record_tickets(oc, sub2, tickets).status_code == 200
    worker_drain()

    stage_id = _level_stage_id(3)
    rows1 = _ledger_rows(stage_id, _team_id_for(TEAM1[0]))
    rows2 = _ledger_rows(stage_id, _team_id_for(TEAM2[0]))
    total1 = round(sum(r["points"] for r in rows1), 2)
    total2 = round(sum(r["points"] for r in rows2), 2)
    assert total1 > 0
    assert total1 == total2, f"orderings must converge: {total1} != {total2}"
    fn1 = next(r for r in rows1 if r["component"] == "functional_test")
    fn2 = next(r for r in rows2 if r["component"] == "functional_test")
    assert fn1["points"] == fn2["points"] == round(_ticket_base_points()["P1-12"] * 0.5 * 0.75, 2)


def test_rejected_artifact_never_claims_or_pays(client):
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    _decide_open_item(client, submission_id, "reject_invalid", RUBRIC_ACCEPT)
    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    assert _ledger_rows(stage_id, team_id) == []
    with app_session() as s:
        claims = int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.award_claims WHERE stage_id = CAST(:s As uuid) "
                    "AND team_id = CAST(:t As uuid)"
                ),
                {"s": stage_id, "t": team_id},
            ).scalar_one()
        )
    assert claims == 0


def test_publication_reconciles_and_unpublished_stage_stays_hidden(client):
    """Ledger sum == submission_scores == leaderboard total after publish;
    before publish, participants cannot see artifact scores (ADR-021)."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    assert (
        _record_tickets(oc, submission_id, [{"ticket_id": "P2-09", "tests_passed": 2, "tests_total": 2}]).status_code
        == 200
    )
    worker_drain()
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)

    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])

    # --- barrier intact: nothing participant-visible before publication ---
    r = pc.get(f"/v1/results/{stage_id}")
    assert r.status_code in (403, 404, 409), r.text
    score = pc.get("/v1/team/score").json()
    level3 = next(lvl for lvl in score["levels"] if lvl["level_no"] == 3)
    assert level3["released"] is False
    assert level3["points"] is None and level3["total"] is None, "unpublished artifact scores must stay hidden"

    # --- publish the stage, then reconcile every total ---
    _publish_stage(client, stage_id)
    with app_session() as s:
        ledger_total = float(
            s.execute(
                text(
                    "SELECT COALESCE(SUM(points), 0) FROM app.score_ledger_entries "
                    "WHERE stage_id = CAST(:s As uuid) AND team_id = CAST(:t As uuid)"
                ),
                {"s": stage_id, "t": team_id},
            ).scalar_one()
        )
        ss_total = float(
            s.execute(
                text("SELECT total_points FROM app.submission_scores WHERE submission_id = CAST(:sub As uuid)"),
                {"sub": submission_id},
            ).scalar_one()
        )
        snap = s.execute(
            text(
                "SELECT payload FROM app.leaderboard_snapshots WHERE stage_id = CAST(:s As uuid) "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"s": stage_id},
        ).scalar_one()
    lb_row = next(r for r in snap["rows"] if r["team_id"] == team_id)
    assert ledger_total > 0
    assert abs(ledger_total - ss_total) < 0.01, "submission_scores must equal the ledger sum"
    assert abs(lb_row["score"] - ledger_total) < 0.01, "leaderboard must equal the ledger sum"
    # and the published view now shows the components
    pub = pc.get(f"/v1/results/{stage_id}").json()
    assert pub["released"] is True
    assert abs(pub["total"] - ledger_total) < 0.01


def _publish_stage(client, stage_id: str, *, grace_seconds: int = 0) -> None:
    """Drive one level stage to publication: end -> evaluate -> release.

    The end transition goes through the real control endpoint (the seeded
    window is active, so 'end' is legal); evaluate and release are retried
    while the REM-006 barrier holds (open review items from other seeded
    level submissions are decided by a reviewer between attempts, exactly
    like the four-level journey script does).

    PDF-MIN-21: the helper pins the stage's grace_seconds to an explicit
    small value (default 0) instead of sleeping past the production default
    (3 s). The auto-submit scanner fires once the ended stage's effective
    close (min(ends_at, ended_at) + adjustments + grace_seconds) has passed,
    so with grace_seconds=0 the wait becomes a bounded deadline poll around
    the work that unblocks release - fast and deterministic, with no fixed
    sleep coupled to a production constant.
    """
    from fastapi.testclient import TestClient

    token = login(client, "admin@example.com")["access_token"]
    ac = TestClient(client.app)
    ac.headers.update({"Authorization": f"Bearer {token}"})
    r = ac.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert r.status_code == 200, r.text
    with app_session() as s:
        s.execute(
            text("UPDATE app.stages SET grace_seconds = :g WHERE id = CAST(:s AS uuid)"),
            {"g": grace_seconds, "s": stage_id},
        )
        s.commit()
    r = ac.post(f"/v1/admin/stages/{stage_id}/control", json={"action": "end", "reason": "AUD-002 test"})
    assert r.status_code == 200, r.text
    for action in ("evaluate", "release"):
        last = None
        deadline = time.monotonic() + 2.0
        while True:
            r = ac.post(f"/v1/admin/stages/{stage_id}/release", json={"action": action, "reason": "AUD-002 test"})
            last = r
            if r.status_code == 200:
                break
            # the barrier holds: run the deadline scanner (it owes the
            # teammates who entered but never submitted their auto
            # submissions), decide leftover review items, and retry. With
            # grace_seconds=0 the scanner fires as soon as the stage's
            # effective close has passed; poll until the 2 s deadline.
            from app import auto_submit

            auto_submit.scan_and_submit()
            _drain_review_queue(client)
            worker_drain()
            if time.monotonic() >= deadline:
                break
        assert last is not None and last.status_code == 200, (action, last.text if last else None)
    worker_drain()


def _drain_review_queue(client) -> None:
    rc = _reviewer_client(client)
    for _ in range(6):
        q = rc.get("/v1/review/queue").json()
        items = [i for i in q["items"] if i["status"] in ("open", "claimed")]
        if not items:
            break
        for item in items:
            if item["status"] == "open":
                rc.post(f"/v1/review/items/{item['review_item_id']}/claim")
            rc.post(
                f"/v1/review/items/{item['review_item_id']}/decision",
                json={"decision": "accept_full", "rubric": RUBRIC_ACCEPT, "notes": "drain"},
            )
        worker_drain()


def test_organizer_without_step_up_gets_403_and_audit_row_written(client):
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    # organizer session WITHOUT /v1/auth/step-up
    oc = _bare_client(client, "organizer@example.com")
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-01", "tests_passed": 1, "tests_total": 1}])
    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"
    with app_session() as s:
        wrote = s.execute(
            text("SELECT count(*) FROM app.level_ticket_results WHERE submission_id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).scalar_one()
        # PDF-NIT-22: the name promises an audit-row assertion - pin the
        # audited artifact submission itself (level.submitted carries the
        # level and kind details) and the absence of any scoring.* action
        # for the denied recording attempt.
        submitted = (
            s.execute(
                text(
                    "SELECT details FROM audit.entries WHERE action = 'level.submitted' "
                    "AND entity_type = 'submission' AND entity_id = :s"
                ),
                {"s": submission_id},
            )
            .mappings()
            .all()
        )
        scoring_actions = s.execute(
            text("SELECT count(*) FROM audit.entries WHERE action LIKE 'scoring.%' AND entity_id = :s"),
            {"s": submission_id},
        ).scalar_one()
        assert int(wrote) == 0
    assert len(submitted) == 1, "the artifact submission must carry its level.submitted audit row"
    assert submitted[0]["details"]["kind"] == "level_artifact"
    assert submitted[0]["details"]["level"] == 3
    assert int(scoring_actions) == 0, "a step-up-denied recording attempt must write no scoring audit row"


def test_live_transition_fails_closed_when_level_content_package_is_missing(client):
    """Backlog §3 side-quest item: an event whose Level 3/4 stages exist but
    carry no frozen content package (brief / ticket mapping / side-quest
    material) must not go live; the operator sees exactly which material is
    missing. An event WITHOUT level stages is not gated."""
    oc = _stepped_up_organizer(client)
    ev = oc.post(
        "/v1/admin/events",
        json={"name": "Empty Levels Event", "slug": f"empty-levels-{uuid.uuid4().hex[:8]}"},
    ).json()["event_id"]
    # bootstrap creates the four level stages with EMPTY config (the gap)
    r = oc.post(f"/v1/admin/events/{ev}/levels/bootstrap")
    assert r.status_code == 200, r.text
    r = oc.post(f"/v1/admin/events/{ev}/status", json={"status": "configured", "reason": "content gate test"})
    assert r.status_code == 200, r.text
    r = oc.post(f"/v1/admin/events/{ev}/status", json={"status": "ready", "reason": "content gate test"})
    assert r.status_code == 200, r.text
    r = oc.post(f"/v1/admin/events/{ev}/status", json={"status": "live", "reason": "content gate test"})
    assert r.status_code == 422, r.text
    details = r.json()["error"]["details"]
    blockers = details["level_content"]
    assert any("workspace brief" in b and "Level 3" in b for b in blockers)
    assert any("repair-ticket mapping" in b for b in blockers)
    assert any("side-quest award mapping" in b for b in blockers)
    with app_session() as s:
        status = s.execute(text("SELECT status FROM app.events WHERE id = CAST(:e As uuid)"), {"e": ev}).scalar_one()
    assert status == "ready", "the event must stay non-live while content is missing"

    # an event without level stages is NOT gated (classic single-stage events)
    ev2 = oc.post(
        "/v1/admin/events",
        json={"name": "Classic Event", "slug": f"classic-{uuid.uuid4().hex[:8]}"},
    ).json()["event_id"]
    r = oc.post(f"/v1/admin/events/{ev2}/status", json={"status": "configured", "reason": "content gate test"})
    assert r.status_code == 200, r.text
    r = oc.post(f"/v1/admin/events/{ev2}/status", json={"status": "ready", "reason": "content gate test"})
    assert r.status_code == 200, r.text
    r = oc.post(f"/v1/admin/events/{ev2}/status", json={"status": "live", "reason": "content gate test"})
    assert r.status_code == 200, r.text


# --- wave 1 review cycle-1 regressions ------------------------------------------


def test_tickets_payload_rejected_for_aggregate_kind_submissions(client):
    """Review cycle 1: a per-ticket payload sent for an aggregate-kind
    submission (bug_report/level_report) must fail closed with 422 instead of
    falling through to the aggregate enqueue, where the None counts would
    record a bogus 0/1 aggregate while the operator believes their per-ticket
    data was stored."""
    go_live(client)
    pc = flow_client(client, TEAM1[0])
    lock_repo(pc)
    open_level_window(1)
    r = enter_workspace(pc, 1)
    assert r.status_code == 200, r.text
    r = submit_empty(pc, 1)
    assert r.status_code == 202, r.text
    submission_id = r.json()["submission_id"]
    worker_drain()
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-01", "tests_passed": 3, "tests_total": 4}])
    assert r.status_code == 422, r.text
    details = r.json()["error"]["details"]["tickets"]
    assert "level_artifact" in details, details
    with app_session() as s:
        rows = s.execute(
            text("SELECT count(*) FROM app.level_ticket_results WHERE submission_id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).scalar_one()
        aggregate_jobs = s.execute(
            text(
                "SELECT count(*) FROM app.jobs WHERE kind = 'apply_test_results' AND payload ->> 'submission_id' = :s"
            ),
            {"s": submission_id},
        ).scalar_one()
    assert rows == 0, "no per-ticket rows may be written for an aggregate kind"
    assert aggregate_jobs == 0, "no aggregate job may be enqueued from a tickets payload"


def test_aggregate_payload_rejected_for_level_artifact_submissions(client):
    """Review cycle 1: an aggregate-only payload on a level_artifact
    submission must 422 with the per-ticket guidance (fail closed; nothing
    recorded, nothing enqueued)."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = oc.post(
        f"/v1/admin/challenges/{_challenge_id()}/ground-truth/test-results",
        json={"submission_id": submission_id, "tests_passed": 3, "tests_total": 4},
    )
    assert r.status_code == 422, r.text
    details = r.json()["error"]["details"]["tickets"]
    assert "per-ticket" in details.lower(), details
    with app_session() as s:
        rows = s.execute(
            text("SELECT count(*) FROM app.level_ticket_results WHERE submission_id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).scalar_one()
        jobs = s.execute(
            text(
                "SELECT count(*) FROM app.jobs WHERE kind = 'apply_level_test_results' "
                "AND payload ->> 'submission_id' = :s"
            ),
            {"s": submission_id},
        ).scalar_one()
    assert rows == 0
    assert jobs == 0


def test_convergence_job_fails_closed_on_unresolvable_ticket(client):
    """Review cycle 1: when a recorded ticket no longer resolves against the
    stage's frozen unit set (the config changed after recording), the
    convergence job must raise so it retries/dead-letters and the release
    barrier surfaces it - never silently succeed with the component unpaid."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-01", "tests_passed": 3, "tests_total": 4}])
    assert r.status_code == 200, r.text

    stage_id = _level_stage_id(3)
    with app_session() as s:
        cfg = s.execute(text("SELECT config FROM app.stages WHERE id = CAST(:s As uuid)"), {"s": stage_id}).scalar_one()
        stripped = {k: v for k, v in (cfg.get("repair_tickets") or {}).items() if k != "P1-01"}
        s.execute(
            text(
                "UPDATE app.stages SET config = jsonb_set(config, '{repair_tickets}', CAST(:rt AS jsonb)) "
                "WHERE id = CAST(:s As uuid)"
            ),
            {"s": stage_id, "rt": json.dumps(stripped)},
        )
        s.commit()
    try:
        worker_drain()
        with app_session() as s:
            job = (
                s.execute(
                    text(
                        "SELECT status, attempts, last_error FROM app.jobs WHERE kind = 'apply_level_test_results' "
                        "AND payload ->> 'submission_id' = :s ORDER BY created_at DESC"
                    ),
                    {"s": submission_id},
                )
                .mappings()
                .first()
            )
        assert job is not None, "the convergence job must exist"
        assert job["status"] != "done", "the job must not silently succeed on an unresolvable ticket"
        assert int(job["attempts"]) >= 1 and job["last_error"], "the failure must be recorded on the job row"
        with app_session() as s:
            paid = s.execute(
                text(
                    "SELECT count(*) FROM app.score_ledger_entries WHERE submission_id = CAST(:s As uuid) "
                    "AND component = 'functional_test'"
                ),
                {"s": submission_id},
            ).scalar_one()
        assert paid == 0, "no functional_test row may land from a failed convergence run"
    finally:
        with app_session() as s:
            s.execute(
                text(
                    "UPDATE app.stages SET config = jsonb_set(config, '{repair_tickets}', CAST(:rt AS jsonb)) "
                    "WHERE id = CAST(:s As uuid)"
                ),
                {"s": stage_id, "rt": json.dumps(cfg["repair_tickets"])},
            )
            s.commit()


def test_results_recorded_against_non_holder_submission_pay_the_claim_holder(client):
    """Review cycle 2: per-ticket results are team-keyed; when an organizer
    records them against a NON-holder submission (a second member's artifact,
    not the one the accepted review claimed units for), the convergence job
    must pay the claim holder - previously the payment was silently dropped
    and first-outcome-final made the loss permanent."""
    pc = _team_at_level(client, 3)
    holder_submission = _submit_artifact(client, pc, 3)
    # a second member submits their own L3 artifact (the non-holder)
    pc2 = flow_client(client, TEAM1[1])
    r = enter_workspace(pc2, 3)
    assert r.status_code == 200, r.text
    non_holder_submission = _submit_artifact(client, pc2, 3)
    assert non_holder_submission != holder_submission
    # only the FIRST member's artifact is accepted (it holds all claims)
    _decide_open_item(client, holder_submission, "accept_full", RUBRIC_ACCEPT)
    # record results against the NON-holder submission
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, non_holder_submission, [{"ticket_id": "P1-01", "tests_passed": 4, "tests_total": 4}])
    assert r.status_code == 200, r.text
    worker_drain()
    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    rows = [e for e in _ledger_rows(stage_id, team_id) if e["component"] == "functional_test"]
    assert rows, "the functional_test component must be paid despite the non-holder recording"
    with app_session() as s:
        holder_paid = s.execute(
            text(
                "SELECT count(*) FROM app.score_ledger_entries "
                "WHERE submission_id = CAST(:h As uuid) AND component = 'functional_test'"
            ),
            {"h": holder_submission},
        ).scalar_one()
        non_holder_paid = s.execute(
            text(
                "SELECT count(*) FROM app.score_ledger_entries "
                "WHERE submission_id = CAST(:n As uuid) AND component = 'functional_test'"
            ),
            {"n": non_holder_submission},
        ).scalar_one()
    assert holder_paid >= 1, "the payment must attach to the claim-holder submission"
    assert non_holder_paid == 0, "the best-member loser must not carry payments"


def test_accept_self_enqueues_the_convergence_job(client):
    """Review cycle 2 (concurrency guarantee): an accepted artifact must
    self-enqueue apply_level_test_results inside the accept transaction, so
    the job runs strictly AFTER the claims commit. Without it, a convergence
    job that ran while the accept transaction was in flight (results recorded
    before the decision) saw no claims and paid nothing - and neither job
    would ever pay the functional_test component."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    # no results recorded at all: the only apply_level_test_results job for
    # this submission can be the accept path's self-enqueue
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)
    with app_session() as s:
        jobs = (
            s.execute(
                text(
                    "SELECT status FROM app.jobs WHERE kind = 'apply_level_test_results' "
                    "AND payload ->> 'submission_id' = :s"
                ),
                {"s": submission_id},
            )
            .scalars()
            .all()
        )
    assert jobs, "the accept path must self-enqueue the convergence job"
    assert all(j == "done" for j in jobs), jobs


def test_mixed_tickets_and_aggregates_rejected(client):
    """Review cycle 2: one contract per request - a payload carrying BOTH the
    per-ticket list and aggregate counts is ambiguous (one would be silently
    ignored) and must 422 before anything is written."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = oc.post(
        f"/v1/admin/challenges/{_challenge_id()}/ground-truth/test-results",
        json={
            "submission_id": submission_id,
            "tests_passed": 3,
            "tests_total": 4,
            "tickets": [{"ticket_id": "P1-01", "tests_passed": 3, "tests_total": 4}],
        },
    )
    assert r.status_code == 422, r.text
    assert "not both" in r.json()["error"]["details"]["tests"]
    with app_session() as s:
        rows = s.execute(
            text("SELECT count(*) FROM app.level_ticket_results WHERE submission_id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).scalar_one()
        jobs = s.execute(
            text(
                "SELECT count(*) FROM app.jobs WHERE kind IN ('apply_test_results', 'apply_level_test_results') "
                "AND payload ->> 'submission_id' = :s"
            ),
            {"s": submission_id},
        ).scalar_one()
    assert rows == 0
    assert jobs == 0


def test_concurrent_same_team_artifact_accepts_serialize_without_point_loss(client):
    """Review round 3 (M1) regression: concurrent same-team artifact accepts
    must stay deterministic - one claim holder, no deadlock churn.

    Without the team-row lock at the top of _apply_level_artifact_accept the
    claim loop relied on ON CONFLICT row-lock arbitration: with the same
    sorted unit order the second worker stalls on the winner's first
    uncommitted claim and converges to a no-op, but with DIVERGENT iteration
    order (e.g. a future non-deterministic resolver refactor) the two
    transactions deadlock, PostgreSQL aborts one, and the job retries to
    convergence - ledger integrity holds, but which submission holds the
    pool depends on the deadlock victim and the retry is operator noise.
    This test simulates the divergent-order world (one worker walks the
    units in reverse) and proves the lock keeps the serialized outcome: the
    loser claims nothing, scores 0 and is not reversed, so the team keeps
    ONE full pool regardless of which reviewer decided first.
    """
    import threading
    import time

    import app.award_units as award_units_mod
    import app.evaluator as evaluator_mod
    from app.evaluator import _submission

    pc_a = _team_at_level(client, 3)
    pc_b = flow_client(client, TEAM1[1])
    r = enter_workspace(pc_b, 3)
    assert r.status_code == 200, r.text
    sub_a = _submit_artifact(client, pc_a, 3)
    sub_b = _submit_artifact(client, pc_b, 3)
    assert sub_a != sub_b

    # Simulate iteration-order divergence between the two concurrent accept
    # workers: worker B walks the units in reverse while worker A keeps the
    # sorted order. Without the team lock this is the deadlock recipe (each
    # transaction ends up holding uncommitted claims the other waits on);
    # with the lock, worker B never reaches the claim loop before A
    # commits.
    real_resolve = award_units_mod.resolve_stage_tickets
    real_claim = evaluator_mod.claim_award_unit
    reverse_thread: list[int] = []
    claim_log: list[tuple[int, str, bool]] = []

    def diverging_resolve(session, stage_id):
        units = real_resolve(session, stage_id)
        if threading.get_ident() in reverse_thread:
            units = list(reversed(units))
        return units

    def slow_claim(session, **kwargs):
        time.sleep(0.05)
        ok = real_claim(session, **kwargs)
        claim_log.append((threading.get_ident(), kwargs["award_unit_id"], ok))
        return ok

    award_units_mod.resolve_stage_tickets = diverging_resolve
    evaluator_mod.claim_award_unit = slow_claim
    errors: list[Exception] = []

    def worker(sid: str, reverse: bool) -> None:
        if reverse:
            reverse_thread.append(threading.get_ident())
        try:
            with app_session() as session:
                sub = _submission(session, sid)
                evaluator_mod._apply_level_artifact_accept(session, sub, "accept_full", RUBRIC_ACCEPT)
        except Exception as exc:  # noqa: BLE001 - deliberately broad: any worker failure is collected and asserted below
            errors.append(exc)
        finally:
            if reverse:
                reverse_thread.remove(threading.get_ident())

    try:
        threads = [
            threading.Thread(target=worker, args=(sub_a, False)),
            threading.Thread(target=worker, args=(sub_b, True)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert not any(t.is_alive() for t in threads), "accept workers deadlocked"
    finally:
        award_units_mod.resolve_stage_tickets = real_resolve
        evaluator_mod.claim_award_unit = real_claim
    assert not errors, errors
    # R4-M10 remainder: self-check the divergent-order machinery itself. If a
    # future edit stops the two workers from walking the units in different
    # orders (or from both reaching the claim loop at all), the deadlock
    # recipe this test simulates disappears silently and the outcome
    # assertions below would pin nothing. claim_log records every claim
    # attempt per thread: both workers must have attempted a FIRST claim on
    # DIFFERENT award units (worker B walks the sorted order reversed).
    per_thread_order: dict[int, list[str]] = {}
    for tid, unit, _ok in claim_log:
        per_thread_order.setdefault(tid, []).append(unit)
    assert len(per_thread_order) == 2, f"both accept workers must reach the claim loop: {claim_log}"
    first_attempted = [units[0] for units in per_thread_order.values()]
    assert len(set(first_attempted)) == 2, (
        f"the divergent-order setup stopped diverging: both workers first attempted {first_attempted}"
    )
    worker_drain()

    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    with app_session() as s:
        claim_rows = s.execute(
            text(
                "SELECT submission_id FROM app.award_claims "
                "WHERE stage_id = CAST(:s As uuid) AND team_id = CAST(:t As uuid)"
            ),
            {"s": stage_id, "t": team_id},
        ).all()
        totals = {
            str(row["submission_id"]): float(row["total_points"] or 0)
            for row in s.execute(
                text(
                    "SELECT submission_id, total_points FROM app.submission_scores "
                    "WHERE stage_id = CAST(:s As uuid) AND team_id = CAST(:t As uuid)"
                ),
                {"s": stage_id, "t": team_id},
            ).mappings()
        }
        reversals = int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.score_ledger_entries "
                    "WHERE stage_id = CAST(:s As uuid) AND team_id = CAST(:t As uuid) "
                    "AND reason_code = 'BEST_MEMBER_REPLACED'"
                ),
                {"s": stage_id, "t": team_id},
            ).scalar_one()
        )
        team_total = float(
            s.execute(
                text(
                    "SELECT COALESCE(SUM(points), 0) FROM app.score_ledger_entries "
                    "WHERE stage_id = CAST(:s As uuid) AND team_id = CAST(:t As uuid)"
                ),
                {"s": stage_id, "t": team_id},
            ).scalar_one()
        )
    # exactly the ten frozen units, ALL held by ONE submission (no split)
    assert len(claim_rows) == 10
    holders = {str(row[0]) for row in claim_rows}
    assert holders == {sub_a} or holders == {sub_b}, f"claims split between same-team submissions: {holders}"
    holder = next(iter(holders))
    loser = sub_b if holder == sub_a else sub_a
    # the loser claimed nothing, so it scored nothing and was never reversed
    assert set(totals) == {sub_a, sub_b}
    assert totals[loser] == 0.0
    assert reversals == 0, "the accept path must never trigger best-member reversal"
    # the team keeps the holder's FULL pool: total equals the holder's ledger
    assert totals[holder] > 0
    assert round(team_total, 2) == round(totals[holder], 2), "team total must equal one holder's pool"


def test_convergence_job_fails_closed_on_unresolvable_zero_pass_ticket(client):
    """Review round 3 (m4): the resolvability fail-closed check must cover
    zero-pass tickets too. The payment loop only walks tests_passed >= 1
    rows, and the old in-loop check inherited that filter: a zero-pass
    ticket whose id left the frozen stage config was silently skipped - the
    exact silent-skip behaviour the adjacent comment forbids."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P2-01", "tests_passed": 0, "tests_total": 5}])
    assert r.status_code == 200, r.text

    stage_id = _level_stage_id(3)
    with app_session() as s:
        cfg = s.execute(text("SELECT config FROM app.stages WHERE id = CAST(:s As uuid)"), {"s": stage_id}).scalar_one()
        stripped = {k: v for k, v in (cfg.get("repair_tickets") or {}).items() if k != "P2-01"}
        s.execute(
            text(
                "UPDATE app.stages SET config = jsonb_set(config, '{repair_tickets}', CAST(:rt AS jsonb)) "
                "WHERE id = CAST(:s As uuid)"
            ),
            {"s": stage_id, "rt": json.dumps(stripped)},
        )
        s.commit()
    try:
        worker_drain()
        with app_session() as s:
            job = (
                s.execute(
                    text(
                        "SELECT status, attempts, last_error FROM app.jobs WHERE kind = 'apply_level_test_results' "
                        "AND payload ->> 'submission_id' = :s ORDER BY created_at DESC"
                    ),
                    {"s": submission_id},
                )
                .mappings()
                .first()
            )
        assert job is not None, "the convergence job must exist"
        assert job["status"] != "done", "a zero-pass unresolvable ticket must not silently succeed"
        assert "P2-01" in (job["last_error"] or ""), "the diagnostic must name the offending ticket id"
    finally:
        with app_session() as s:
            s.execute(
                text(
                    "UPDATE app.stages SET config = jsonb_set(config, '{repair_tickets}', CAST(:rt AS jsonb)) "
                    "WHERE id = CAST(:s As uuid)"
                ),
                {"s": stage_id, "rt": json.dumps(cfg["repair_tickets"])},
            )
            s.commit()


# --- R4 remediation regressions (evaluator lock/serialization fixes) -------------


def test_concurrent_same_team_level_reports_serialize_without_deadlock(client):
    """R4-H4 regression: the per-team lock must cover the claim loop.

    Two same-team level_report submissions whose flag lists name the SAME GT
    bug codes in REVERSED order run their evaluate_level_submission jobs
    concurrently (separate app_sessions, mirroring the artifact-accept
    concurrency test above). The team FOR UPDATE must sit in the SAME
    transaction as the claim loop: the pre-fix shape took it in the read
    transaction, which committed before the claim transaction opened, so the
    lock was already released when the claims began and the divergent claim
    order could interleave into a PostgreSQL DeadlockDetected abort. With the
    fix, one job claims every unit and the other resolves all-overlapping
    flags to duplicate, both jobs complete without error, and the team holds
    exactly one claim per named unit.
    """
    import threading

    from app.evaluator_level import evaluate_level_submission
    from flow_helpers import gt_bug_report, submit_flags

    go_live(client)
    pc = flow_client(client, TEAM1[0])
    lock_repo(pc)
    open_level_window(1)
    assert enter_workspace(pc, 1).status_code == 200
    # a second member submits the reversed-order report (one submission per
    # participant per level, so two same-team submissions need two members)
    pc2 = flow_client(client, TEAM1[1])
    assert enter_workspace(pc2, 1).status_code == 200

    # two overlapping codes in opposite orders per submission: BUG-01/BUG-02
    # for the first job, BUG-02/BUG-01 for the second
    r1 = submit_flags(pc, 1, [gt_bug_report("BUG-01"), gt_bug_report("BUG-02")])
    assert r1.status_code == 202, r1.text
    r2 = submit_flags(pc2, 1, [gt_bug_report("BUG-02"), gt_bug_report("BUG-01")])
    assert r2.status_code == 202, r2.text
    sub1, sub2 = r1.json()["submission_id"], r2.json()["submission_id"]
    assert sub1 != sub2
    # clear the queued jobs without running them: the concurrency window is
    # opened by hand below
    with app_session() as s:
        s.execute(
            text(
                "DELETE FROM app.jobs WHERE kind = 'evaluate_level_submission' "
                "AND payload ->> 'submission_id' IN (:a, :b)"
            ),
            {"a": sub1, "b": sub2},
        )
        s.commit()

    barrier = threading.Barrier(2, timeout=30)
    errors: list[Exception] = []

    def worker(sid: str) -> None:
        try:
            barrier.wait()  # maximize the overlap of the two claim loops
            evaluate_level_submission({"submission_id": sid, "level_no": 1})
        except Exception as exc:  # noqa: BLE001 - any worker failure is collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(sub1,)), threading.Thread(target=worker, args=(sub2,))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads), "level report evaluation deadlocked"
    assert not errors, errors
    worker_drain()

    stage_id = _level_stage_id(1)
    team_id = _team_id_for(TEAM1[0])
    with app_session() as s:
        claims = {
            str(row[0])
            for row in s.execute(
                text(
                    "SELECT award_unit_id FROM app.award_claims "
                    "WHERE stage_id = CAST(:s As uuid) AND team_id = CAST(:t As uuid) "
                    "AND award_unit_id IN ('BUG-01', 'BUG-02')"
                ),
                {"s": stage_id, "t": team_id},
            ).all()
        }
        outcome_rows = (
            s.execute(
                text(
                    "SELECT submission_id::text AS sid, count(*) FILTER (WHERE outcome = 'accept_full') AS accepted, "
                    "count(*) FILTER (WHERE outcome = 'duplicate') AS dupes "
                    "FROM app.submission_flag_results WHERE submission_id IN (CAST(:a As uuid), CAST(:b As uuid)) "
                    "GROUP BY submission_id"
                ),
                {"a": sub1, "b": sub2},
            )
            .mappings()
            .all()
        )
        outcomes = {row["sid"]: (int(row["accepted"]), int(row["dupes"])) for row in outcome_rows}
    # convergent outcome: each named unit claimed exactly once, every other
    # flag for that unit resolved to duplicate; no deadlock error surfaced.
    assert claims == {"BUG-01", "BUG-02"}, claims
    total_accepted = sum(int(v[0]) for v in outcomes.values())
    total_dupes = sum(int(v[1]) for v in outcomes.values())
    assert total_accepted == 2, f"exactly one accept per unit expected, got {outcomes}"
    assert total_dupes == 2, f"the losing submission's overlapping flags must be duplicates, got {outcomes}"


def test_reject_after_ticket_payment_nets_to_zero_and_accept_after_reject_does_not_pay(client):
    """R4-H3/R4-M6 regression (sequential form, deliberately chosen over the
    threaded interleaving for determinism): the reject branch must reverse
    every awarded component and release claims, and a redelivered accept for
    an already-rejected artifact must not pay.

    The concurrent reject-vs-late-payment interleaving is the motivating
    scenario, but its outcome depends on which transaction wins the race;
    the sequential orderings below pin the same invariants deterministically
    (reject AFTER payment nets the ledger to zero; accept AFTER reject does
    not pay because _apply_level_artifact_accept re-reads the terminal
    status under the team lock).
    """
    from app.evaluator import apply_level_test_results, apply_review_outcome

    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    # results land first, then the accept pays, then a reject arrives late
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-01", "tests_passed": 4, "tests_total": 4}])
    assert r.status_code == 200, r.text
    worker_drain()
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)

    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    with app_session() as s:
        review_id = str(
            s.execute(
                text("SELECT id FROM app.reviews WHERE submission_id = CAST(:s As uuid) ORDER BY created_at DESC"),
                {"s": submission_id},
            ).scalar_one()
        )
        # A late reject lands as a NEW persisted review row (the handler reads
        # the decision from app.reviews, never from the job payload - the
        # persisted-decision override is itself a pinned behaviour in
        # test_evaluator_handlers).
        reviewer_id = s.execute(
            text("SELECT id FROM app.users WHERE role = 'reviewer' AND email = 'reviewer2@example.com'")
        ).scalar_one()
        reject_review_id = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality, notes) "
                "VALUES (CAST(:id As uuid), CAST(:s As uuid), CAST(:r As uuid), 'reject_invalid', "
                "CAST(:rub As jsonb), 0, 'late reject')"
            ),
            {"id": reject_review_id, "s": submission_id, "r": str(reviewer_id), "rub": json.dumps(RUBRIC_ACCEPT)},
        )
        s.commit()
    # 1) reject AFTER payment: the reversal branch must net the submission's
    # ledger to exactly zero and release every claim.
    apply_review_outcome({"submission_id": submission_id, "review_id": reject_review_id, "decision": "reject_invalid"})
    with app_session() as s:
        net = float(
            s.execute(
                text(
                    "SELECT COALESCE(SUM(points), 0) FROM app.score_ledger_entries "
                    "WHERE submission_id = CAST(:s As uuid)"
                ),
                {"s": submission_id},
            ).scalar_one()
        )
        claims = int(
            s.execute(
                text("SELECT count(*) FROM app.award_claims WHERE submission_id = CAST(:s As uuid)"),
                {"s": submission_id},
            ).scalar_one()
        )
        state = s.execute(
            text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).one()
    assert net == 0.0, f"a rejected artifact's ledger must net to zero, got {net}"
    assert claims == 0, "the reject must release every award claim"
    assert state == ("rejected_auto", "SCORED"), state

    # 2) accept AFTER reject (redelivered accept job): the accept path must
    # re-read the terminal status under the team lock and pay nothing. The
    # persisted accept review is the ORIGINAL one from step 0 - replaying it
    # simulates an at-least-once redelivery of the accept job.
    apply_review_outcome({"submission_id": submission_id, "review_id": review_id, "decision": "accept_full"})
    apply_level_test_results({"submission_id": submission_id})
    with app_session() as s:
        net_after = float(
            s.execute(
                text(
                    "SELECT COALESCE(SUM(points), 0) FROM app.score_ledger_entries "
                    "WHERE submission_id = CAST(:s As uuid)"
                ),
                {"s": submission_id},
            ).scalar_one()
        )
        claims_after = int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.award_claims WHERE stage_id = CAST(:s As uuid) "
                    "AND team_id = CAST(:t As uuid)"
                ),
                {"s": stage_id, "t": team_id},
            ).scalar_one()
        )
        status_after = s.execute(
            text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).one()
    assert net_after == 0.0, f"a redelivered accept must not pay a rejected artifact, got {net_after}"
    assert claims_after == 0, "a redelivered accept must not re-claim released units"
    assert status_after == ("rejected_auto", "SCORED"), status_after


def test_redelivered_artifact_evaluation_keeps_scored_state(client):
    """R4-M6 regression: after a review accept scores an artifact
    (evaluation_state='SCORED'), a redelivered evaluate_level_submission job
    must not re-park it as NEEDS_REVIEW."""
    from app.evaluator_level import evaluate_level_submission

    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    _decide_open_item(client, submission_id, "accept_full", RUBRIC_ACCEPT)

    with app_session() as s:
        before = s.execute(
            text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).one()
    assert before == ("decided", "SCORED"), before

    # at-least-once redelivery of the evaluation job (e.g. lease expiry)
    evaluate_level_submission({"submission_id": submission_id, "level_no": 3})
    worker_drain()

    with app_session() as s:
        after = s.execute(
            text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:s As uuid)"),
            {"s": submission_id},
        ).one()
    assert after == ("decided", "SCORED"), f"redelivery must not re-park a SCORED artifact: {after}"


# --- PDF-MAJ-3 scoring-boundary regressions (floors, ticket payload bounds) ------


def test_accept_with_below_floor_rubric_pays_at_the_floors(client):
    """PDF-MAJ-3 (1a): an accepted artifact whose rubric sits BELOW both
    scoring floors (review quality < 0.5, evidence < 0.6) is still paid -
    the floors are payout floors, not gates that refuse the award.

    Verified against app/evaluator._apply_level_artifact_accept (the floors
    live there, applied through scoring.compute_award_points):
    accept_full floors review_quality at 0.5 and the evidence axis at
    max(axis, 0.6). Below-boundary rubric values must therefore produce the
    FLOOR amounts exactly - never zero, never the raw below-floor value -
    with the outcome recorded and the finalize score matching the ledger."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    # raw review quality = 0.2 * 0.4 + 0.2 * 0.6 = 0.2 (< 0.5); evidence 0.3 (< 0.6)
    low_rubric = {
        "functionality": 0.3,
        "root_cause": 0.2,
        "code_quality": 0.2,
        "testing": 0.1,
        "evidence": 0.3,
    }
    _decide_open_item(client, submission_id, "accept_full", low_rubric)

    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    rows = _ledger_rows(stage_id, team_id)
    assert rows, "an accepted artifact pays even with a below-floor rubric (floors are payout floors)"
    ticket_points = _ticket_base_points()
    code_review = {r["award_unit_id"]: r for r in rows if r["component"] == "code_review"}
    evidence = {r["award_unit_id"]: r for r in rows if r["component"] == "evidence_report"}
    assert set(code_review) == set(_manifest_ticket_ids()), "every ticket unit is claimed and paid"
    for unit, row in code_review.items():
        assert abs(row["points"] - ticket_points[unit] * 0.3 * 0.5) < 0.01, (unit, row)
    for unit, row in evidence.items():
        assert abs(row["points"] - ticket_points[unit] * 0.2 * 0.6) < 0.01, (unit, row)
    with app_session() as s:
        state = s.execute(
            text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:s AS uuid)"),
            {"s": submission_id},
        ).one()
        ss_total = float(
            s.execute(
                text("SELECT total_points FROM app.submission_scores WHERE submission_id = CAST(:s AS uuid)"),
                {"s": submission_id},
            ).scalar_one()
        )
    ledger_total = round(sum(r["points"] for r in rows), 2)
    assert state == ("decided", "SCORED"), state
    assert ledger_total > 0
    assert abs(ss_total - ledger_total) < 0.01, (ss_total, ledger_total)


def test_accept_floors_each_axis_independently_when_one_is_above_and_one_below(client):
    """PDF-MAJ-3 (1b): the floors apply PER AXIS. An above-floor review
    quality wins as-is while a below-floor evidence axis still pays at its
    0.6 floor. (The audit's 'no award unless BOTH axes clear' reading was
    checked against app/evaluator.py and app/scoring.py first: the real
    semantics are max(axis, floor) per axis, and this test encodes those.)"""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    # review quality = 0.7 * 0.4 + 0.7 * 0.6 = 0.7 (above the 0.5 floor);
    # evidence 0.55 is below the 0.6 floor
    mixed_rubric = {
        "functionality": 1.0,
        "root_cause": 0.7,
        "code_quality": 0.7,
        "testing": 1.0,
        "evidence": 0.55,
    }
    _decide_open_item(client, submission_id, "accept_full", mixed_rubric)

    stage_id = _level_stage_id(3)
    team_id = _team_id_for(TEAM1[0])
    rows = _ledger_rows(stage_id, team_id)
    assert rows
    ticket_points = _ticket_base_points()
    code_review = {r["award_unit_id"]: r for r in rows if r["component"] == "code_review"}
    evidence = {r["award_unit_id"]: r for r in rows if r["component"] == "evidence_report"}
    assert set(code_review) == set(_manifest_ticket_ids())
    for unit, row in code_review.items():
        assert abs(row["points"] - ticket_points[unit] * 0.3 * 0.7) < 0.01, (
            unit,
            row,
            "above-floor review quality must win as-is, not be floored",
        )
    for unit, row in evidence.items():
        assert abs(row["points"] - ticket_points[unit] * 0.2 * 0.6) < 0.01, (
            unit,
            row,
            "below-floor evidence must pay at the 0.6 floor",
        )


def test_duplicate_ticket_in_one_payload_rejected_with_the_duplicate_named(client):
    """PDF-MAJ-3 (1c): one ticket appearing twice in a single tickets payload
    is a router pre-validation 422 that NAMES the duplicate (one row per
    ticket is the contract) - nothing recorded, nothing enqueued. The
    adjacent test_admin_event_operations case covers CONCURRENT duplicate
    requests; this pins the within-payload boundary."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(
        oc,
        submission_id,
        [
            {"ticket_id": "P1-01", "tests_passed": 1, "tests_total": 2},
            {"ticket_id": "P1-01", "tests_passed": 2, "tests_total": 2},
        ],
    )
    assert r.status_code == 422, r.text
    details = r.json()["error"]["details"]["tickets"]
    assert details["duplicate"] == ["P1-01"]
    with app_session() as s:
        rows = int(
            s.execute(
                text("SELECT count(*) FROM app.level_ticket_results WHERE submission_id = CAST(:s AS uuid)"),
                {"s": submission_id},
            ).scalar_one()
        )
        jobs = int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.jobs WHERE kind = 'apply_level_test_results' "
                    "AND payload ->> 'submission_id' = :s"
                ),
                {"s": submission_id},
            ).scalar_one()
        )
    assert rows == 0, "a duplicate-naming rejection must record nothing"
    assert jobs == 0, "a duplicate-naming rejection must enqueue nothing"


def test_ticket_tests_passed_above_total_rejected_with_the_ticket_named(client):
    """PDF-MAJ-3 (1d): a per-ticket payload with tests_passed > tests_total
    is a 422 naming the offending ticket - never a negative-fraction payment."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-01", "tests_passed": 3, "tests_total": 2}])
    assert r.status_code == 422, r.text
    details = r.json()["error"]["details"]["tickets"]
    assert details["ticket_id"] == "P1-01"
    assert "cannot exceed" in details["message"]
    with app_session() as s:
        rows = int(
            s.execute(
                text("SELECT count(*) FROM app.level_ticket_results WHERE submission_id = CAST(:s AS uuid)"),
                {"s": submission_id},
            ).scalar_one()
        )
    assert rows == 0


def test_ticket_tests_total_over_storage_bound_rejected(client):
    """PDF-MAJ-3 (1e): the per-ticket tests_total carries a storage-scale
    upper bound (TicketResultIn Field le=10_000); exceeding it must 422 as a
    request validation error naming the field."""
    pc = _team_at_level(client, 3)
    submission_id = _submit_artifact(client, pc, 3)
    oc = _stepped_up_organizer(client)
    r = _record_tickets(oc, submission_id, [{"ticket_id": "P1-01", "tests_passed": 1, "tests_total": 10_001}])
    assert r.status_code == 422, r.text
    error = r.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert any("tests_total" in e.get("loc", []) for e in error["details"]["errors"]), error["details"]
    with app_session() as s:
        rows = int(
            s.execute(
                text("SELECT count(*) FROM app.level_ticket_results WHERE submission_id = CAST(:s AS uuid)"),
                {"s": submission_id},
            ).scalar_one()
        )
    assert rows == 0
