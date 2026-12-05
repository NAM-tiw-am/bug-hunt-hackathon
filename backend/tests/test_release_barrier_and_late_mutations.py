"""Release-barrier review arms, publication-marker gating, and post-publication refusals.

Covers the barrier arms beyond pending scoring jobs (open review items and
needs_review submissions), the legacy released-with-NULL-marker state on the
participant score surfaces, dead-job recovery through the requeue endpoint,
and the late-mutation refusals that protect the published ledger.
"""

from __future__ import annotations

import uuid

from conftest import STAFF_PW, login, participant_client, worker_drain
from sqlalchemy import text


def _insert_review_fixture(stage_id: str, *, status: str, with_item: bool = True, kind: str = "bug_report") -> dict:
    """Insert a bug_report/level_report submission (and optionally an open review item) for the stage."""
    from app.db import app_session

    with app_session() as s:
        context = (
            s.execute(
                text(
                    "SELECT u.id AS author_id, tm.team_id, t.event_id, e.tenant_id, cv.id AS challenge_version_id "
                    "FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.stages st ON st.id = CAST(:stage AS uuid) AND st.event_id = t.event_id "
                    "JOIN app.challenge_versions cv ON cv.event_id = t.event_id "
                    "WHERE u.email = 'p1.team1@example.com' LIMIT 1"
                ),
                {"stage": stage_id},
            )
            .mappings()
            .one()
        )
        submission_id = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, "
                "kind, idempotency_key, payload, payload_hash, status, receipt_code, title, flag_code, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), "
                "CAST(:stage AS uuid), CAST(:challenge AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), "
                ":kind, :key, '{}'::jsonb, :hash, :status, :receipt, 'Barrier fixture', "
                "'FLAG-TEST-XYZ', now())"
            ),
            {
                "id": submission_id,
                "tenant": str(context["tenant_id"]),
                "event": str(context["event_id"]),
                "stage": stage_id,
                "challenge": str(context["challenge_version_id"]),
                "team": str(context["team_id"]),
                "author": str(context["author_id"]),
                "kind": kind,
                "key": f"barrier-{uuid.uuid4().hex[:12]}",
                "hash": "a" * 64,
                "status": status,
                "receipt": uuid.uuid4().hex[:16].upper(),
            },
        )
        item_id = None
        if with_item:
            item_id = str(uuid.uuid4())
            s.execute(
                text(
                    "INSERT INTO app.review_items (id, submission_id, status, priority, reason) "
                    "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), 'open', 5, 'manual_review')"
                ),
                {"id": item_id, "submission": submission_id},
            )
    return {
        "submission_id": submission_id,
        "item_id": item_id,
        "challenge_version_id": str(context["challenge_version_id"]),
        "team_id": str(context["team_id"]),
    }


def _set_stage(stage_id: str, *, status: str, published: bool) -> None:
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


def test_release_blocked_by_open_review_work_until_resolved(client):
    """Open review items and needs_review submissions block release until resolved."""
    from app.evaluator import release_feedback
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    stage_id = pc._stage_id
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    step_up = organizer.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert step_up.status_code == 200, step_up.text

    fixture = _insert_review_fixture(stage_id, status="needs_review", with_item=True)
    _set_stage(stage_id, status="released", published=False)

    # Defense in depth: the worker repeats the barrier under the stage lock.
    try:
        release_feedback({"stage_id": stage_id, "publish": True})
    except RuntimeError as exc:
        assert "unfinished work" in str(exc)
    else:
        raise AssertionError("release worker published with open review work")

    blocked = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    # REM-006: open review work trips the finalize/release preflight first,
    # so the response is the 409 RELEASE_BLOCKED envelope, not the older 422
    # structured-blockers payload (which still covers pending scoring jobs).
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "RELEASE_BLOCKED"
    assert any("open review" in b for b in blocked.json()["error"]["details"]["blockers"])

    # The unpublished released stage stays workable: a reviewer can clear the
    # backlog that blocks publication (legacy recovery path).
    reviewer_token = login(client, "reviewer1@example.com", STAFF_PW)["access_token"]
    reviewer = TestClient(client.app)
    reviewer.headers.update({"Authorization": f"Bearer {reviewer_token}"})
    claimed = reviewer.post(f"/v1/review/items/{fixture['item_id']}/claim")
    assert claimed.status_code == 200, claimed.text
    decision = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/decision",
        json={"decision": "accept_full", "rubric": {}, "notes": "Resolved to unblock release."},
    )
    assert decision.status_code == 200, decision.text

    worker_drain()  # the enqueued apply_review_outcome job must finish first

    accepted = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["release_pending"] is True

    worker_drain()

    from app.db import app_session

    with app_session() as s:
        marker = s.execute(
            text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid)"),
            {"s": stage_id},
        ).scalar_one()
    assert marker is not None


def test_dead_job_blocks_release_until_requeued(client):
    """A dead-lettered job blocks release; the step-up requeue endpoint is the recovery path."""
    from app.db import app_session
    from app.jobs import enqueue
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    stage_id = pc._stage_id
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})

    _set_stage(stage_id, status="released", published=False)
    with app_session() as s:
        job_id = enqueue(s, "release_feedback", {"stage_id": stage_id, "publish": False})
        s.execute(text("UPDATE app.jobs SET status='dead' WHERE id = CAST(:id AS uuid)"), {"id": job_id})

    # Recovery is a sensitive organizer action: it needs a fresh step-up too.
    forbidden = organizer.post(f"/v1/admin/jobs/{job_id}/requeue")
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"

    step_up = organizer.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert step_up.status_code == 200, step_up.text

    missing = organizer.post(f"/v1/admin/jobs/{uuid.uuid4()!s}/requeue")
    assert missing.status_code == 404

    blocked = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["error"]["details"]["release_blocked"]["pending_scoring_jobs"] == 1

    requeued = organizer.post(f"/v1/admin/jobs/{job_id}/requeue")
    assert requeued.status_code == 200, requeued.text
    assert requeued.json() == {"ok": True, "kind": "release_feedback"}

    # The job is queued now, not dead: a second requeue must be refused.
    not_dead = organizer.post(f"/v1/admin/jobs/{job_id}/requeue")
    assert not_dead.status_code == 422
    assert "not dead" in not_dead.json()["error"]["details"]["job_id"]

    worker_drain()

    accepted = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["release_pending"] is True

    worker_drain()

    with app_session() as s:
        marker = s.execute(
            text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid)"),
            {"s": stage_id},
        ).scalar_one()
        audit = s.execute(
            text("SELECT count(*) FROM audit.entries WHERE action = 'job.requeued' AND entity_id = :j"),
            {"j": job_id},
        ).scalar_one()
    assert marker is not None
    assert audit == 1


def test_dead_job_states_agree_between_participant_card_and_release_barrier(client):
    """DB-3: the participant card and the organizer console agree about a dead job.

    The consistent terminal-state rule: a dead job is not active evaluation
    work, so the participant score card never reports "evaluating" because of
    it (the /v1/team/score evaluations query counts only queued/running jobs,
    levels.py), while the organizer release barrier still counts the same job
    as unfinished work (fail-closed, queued/running/dead, jobs.py
    stage_release_blockers). The step-up requeue endpoint is the recovery
    path: requeued work is active again, so the barrier keeps blocking while
    the unpublished card stays not_released, and the published card settles
    on "complete" once the job finishes. The final phase also pins both arms
    of the evaluations rule on a published stage: a queued late job reads
    "evaluating", the same job once dead reads "complete" (the original
    dead-job symptom the AUD-020 closure removed).

    The whole flow runs on the participant's LEVEL 1 stage: /v1/team/score
    derives its per-level rows from kind='level' stages only, so a fixture on
    the event's main stage would never reach the card.
    """
    from app.db import app_session
    from app.jobs import enqueue
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    step_up = organizer.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert step_up.status_code == 200, step_up.text

    with app_session() as s:
        level_stage_id = str(
            s.execute(
                text(
                    "SELECT st.id FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.stages st ON st.event_id = t.event_id "
                    "WHERE u.email = 'p1.team1@example.com' AND st.kind = 'level' AND st.ordinal = 1 LIMIT 1"
                )
            ).scalar_one()
        )
        # A no-deadline level stage owes no auto-submit work (the
        # pending-participants arm of the barrier requires ends_at), so
        # publication can proceed once the scoring job itself is finished.
        s.execute(text("UPDATE app.stages SET ends_at = NULL WHERE id = CAST(:s AS uuid)"), {"s": level_stage_id})

    def _level_row() -> dict:
        board = pc.get("/v1/team/score")
        assert board.status_code == 200, board.text
        return next(row for row in board.json()["levels"] if row["level_no"] == 1)

    def _release():
        return organizer.post(
            f"/v1/admin/stages/{level_stage_id}/release", json={"action": "release", "reason": "Publish"}
        )

    # A received (not needs_review/in_review) submission with no review item,
    # so the ONLY unfinished work is the (dead) scoring job itself.
    fixture = _insert_review_fixture(level_stage_id, status="received", with_item=False)
    _set_stage(level_stage_id, status="released", published=False)
    with app_session() as s:
        job_id = enqueue(s, "apply_level_test_results", {"submission_id": fixture["submission_id"]})
        s.execute(text("UPDATE app.jobs SET status='dead' WHERE id = CAST(:id AS uuid)"), {"id": job_id})

    # Dead + unpublished: the card does not fake progress, and the organizer
    # sees the same job as a release blocker. Neither console claims results
    # are ready.
    assert _level_row()["evaluation_status"] == "not_released"
    blocked = _release()
    assert blocked.status_code == 422, blocked.text
    blockers = blocked.json()["error"]["details"]["release_blocked"]
    assert blockers["pending_scoring_jobs"] == 1, blockers
    assert blockers["unresolved_submissions"] == 0, blockers
    assert blockers["open_review_items"] == 0, blockers

    # Requeued (queued again, still unpublished): the work is active now, and
    # the barrier keeps blocking on it (at-least-once delivery stays
    # fail-closed in every non-terminal state).
    requeued = organizer.post(f"/v1/admin/jobs/{job_id}/requeue")
    assert requeued.status_code == 200, requeued.text
    assert requeued.json() == {"ok": True, "kind": "apply_level_test_results"}, requeued.text
    assert _level_row()["evaluation_status"] == "not_released"
    still_blocked = _release()
    assert still_blocked.status_code == 422, still_blocked.text
    assert still_blocked.json()["error"]["details"]["release_blocked"]["pending_scoring_jobs"] == 1

    # Drained and published through the normal flow: the card completes; it
    # is not stuck on "evaluating" by the job that used to be dead.
    worker_drain()
    accepted = _release()
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["release_pending"] is True
    worker_drain()
    assert _level_row()["evaluation_status"] == "complete"

    # A late requeue on an already-published stage (reachable: the requeue
    # endpoint only checks status='dead'; the requeued run then no-ops
    # through the post-publication handler guards). This pins the
    # evaluations rule on both arms: a queued job IS active work, so the
    # published card reads "evaluating"; a dead job is not, so the card
    # reads "complete" again.
    with app_session() as s:
        late_job = enqueue(s, "apply_level_test_results", {"submission_id": fixture["submission_id"]})
    assert _level_row()["evaluation_status"] == "evaluating"
    with app_session() as s:
        s.execute(text("UPDATE app.jobs SET status='dead' WHERE id = CAST(:id AS uuid)"), {"id": late_job})
    assert _level_row()["evaluation_status"] == "complete"

    # The docstring's remaining claim, now exercised (review follow-up): a
    # dead job REQUEUED on the published stage (the endpoint only checks
    # status='dead') drains through the publication-marker gate --
    # results_published_at IS NOT NULL returns before any kind or state work
    # -- and lands as done without touching the published card or ledger.
    requeued_late = organizer.post(f"/v1/admin/jobs/{late_job}/requeue")
    assert requeued_late.status_code == 200, requeued_late.text
    assert requeued_late.json() == {"ok": True, "kind": "apply_level_test_results"}, requeued_late.text
    assert _level_row()["evaluation_status"] == "evaluating"
    worker_drain()
    with app_session() as s:
        late_status = s.execute(
            text("SELECT status FROM app.jobs WHERE id = CAST(:id AS uuid)"), {"id": late_job}
        ).scalar_one()
    assert late_status == "done", late_status
    assert _level_row()["evaluation_status"] == "complete"


def test_auto_accept_confirm_work_agrees_between_card_and_barrier(client):
    """Review F3b/F3c: work publish was designed NOT to block on -- an open
    review item and a queued create_review_item job, both with reason
    auto_accept_confirm -- neither trips the release barrier nor sticks the
    participant card on "evaluating". The card's arms used to count both (no
    kind filter on jobs, no reason filter on items), an asymmetry that held
    only because publish auto-decides those items in the publication
    transaction."""
    from app.db import app_session
    from app.jobs import enqueue
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    with app_session() as s:
        level_stage_id = str(
            s.execute(
                text(
                    "SELECT st.id FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.stages st ON st.event_id = t.event_id "
                    "WHERE u.email = 'p1.team1@example.com' AND st.kind = 'level' AND st.ordinal = 1 LIMIT 1"
                )
            ).scalar_one()
        )
        # No deadline: the barrier's pending-auto-submit arm stays out of the
        # picture so the aac arms are the only thing under test.
        s.execute(text("UPDATE app.stages SET ends_at = NULL WHERE id = CAST(:s AS uuid)"), {"s": level_stage_id})

    _set_stage(level_stage_id, status="released", published=False)
    fixture = _insert_review_fixture(level_stage_id, status="received", with_item=False)
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.review_items (id, submission_id, status, priority, reason) "
                "VALUES (CAST(:id AS uuid), CAST(:sub AS uuid), 'open', 5, 'auto_accept_confirm')"
            ),
            {"id": str(uuid.uuid4()), "sub": fixture["submission_id"]},
        )
        enqueue(s, "create_review_item", {"submission_id": fixture["submission_id"], "reason": "auto_accept_confirm"})

    # Barrier side: auto-accept bookkeeping is not release work (pre-fix the
    # queued aac job here answered 422 with pending_scoring_jobs=1).
    accepted = organizer.post(
        f"/v1/admin/stages/{level_stage_id}/release", json={"action": "release", "reason": "Publish"}
    )
    assert accepted.status_code == 200, accepted.text
    worker_drain()

    # Card side: the published card reads complete, not "evaluating" -- the
    # aac review item (auto-decided at publish) and the queued aac
    # create_review_item job (no-ops at the post-publication gate) are not
    # in-flight evaluation work.
    board = pc.get("/v1/team/score")
    assert board.status_code == 200, board.text
    row = next(row for row in board.json()["levels"] if row["level_no"] == 1)
    assert row["evaluation_status"] == "complete", row


def test_submission_job_kind_list_is_the_shared_card_and_barrier_contract():
    """Review F3a: the card's job arm and stage_release_blockers must use the
    SAME kind list (app.jobs.SUBMISSION_JOB_KINDS). Pinning the membership
    forces a conscious reconciliation when an evaluation kind is renamed or a
    new submission_id-bearing kind appears -- such a kind missing from the
    list would silently break the card/barrier agreement the DB-3 test pins."""
    from app.jobs import SUBMISSION_JOB_KINDS

    assert set(SUBMISSION_JOB_KINDS) == {
        "evaluate_submission",
        "evaluate_level_submission",
        "verify_flag",
        "apply_review_outcome",
        "apply_test_results",
        "apply_level_test_results",
    }


def test_requeue_resets_attempts_lease_and_error_fields(client):
    """The requeue endpoint's attempts=0 reset was untested suite-wide (the
    DB-3 report's 'Intentionally left out' list). A realistic dead-letter --
    attempts exhausted by lease expiry, lease fields and last_error set --
    comes back as a clean queued job: attempts 0, lease and error fields
    cleared, run_after reset so the worker picks it up immediately."""
    from app.db import app_session
    from app.jobs import enqueue
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    fixture = _insert_review_fixture(pc._stage_id, status="received", with_item=False)
    with app_session() as s:
        job_id = enqueue(s, "apply_level_test_results", {"submission_id": fixture["submission_id"]})
        # Shape the row exactly like the lease sweep leaves a wedged job
        # (attempts at the dead-letter threshold, stale lease, error text).
        s.execute(
            text(
                "UPDATE app.jobs SET status='dead', attempts=max_attempts, lease_until=now(), "
                "lease_owner='wedge', last_error='lease expired' WHERE id = CAST(:id AS uuid)"
            ),
            {"id": job_id},
        )

    requeued = organizer.post(f"/v1/admin/jobs/{job_id}/requeue")
    assert requeued.status_code == 200, requeued.text
    assert requeued.json() == {"ok": True, "kind": "apply_level_test_results"}, requeued.text

    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT status, attempts, (lease_until IS NULL) AS lease_cleared, "
                    "(lease_owner IS NULL) AS owner_cleared, (last_error IS NULL) AS error_cleared, "
                    "run_after <= now() AS runnable FROM app.jobs WHERE id = CAST(:id AS uuid)"
                ),
                {"id": job_id},
            )
            .mappings()
            .one()
        )
    assert row["status"] == "queued", row
    assert row["attempts"] == 0, row
    assert row["lease_cleared"] and row["owner_cleared"] and row["error_cleared"], row
    assert row["runnable"], row


def test_running_job_blocks_release_and_shows_on_card(client):
    """The barrier's running arm was untested suite-wide (the DB-3 report's
    'Intentionally left out' list). A leased (running, unexpired) evaluation
    job is active work: the release barrier blocks with pending_scoring_jobs=1
    while the unpublished card stays not_released; once the lease expires, the
    DB-3 lease sweep requeues it (attempts+1) and it still blocks until the
    work actually finishes."""
    from app.db import app_session
    from app.jobs import enqueue, requeue_expired_leases
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    with app_session() as s:
        level_stage_id = str(
            s.execute(
                text(
                    "SELECT st.id FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.stages st ON st.event_id = t.event_id "
                    "WHERE u.email = 'p1.team1@example.com' AND st.kind = 'level' AND st.ordinal = 1 LIMIT 1"
                )
            ).scalar_one()
        )
        s.execute(text("UPDATE app.stages SET ends_at = NULL WHERE id = CAST(:s AS uuid)"), {"s": level_stage_id})

    _set_stage(level_stage_id, status="released", published=False)
    fixture = _insert_review_fixture(level_stage_id, status="received", with_item=False)
    with app_session() as s:
        job_id = enqueue(s, "apply_level_test_results", {"submission_id": fixture["submission_id"]})
        s.execute(
            text(
                "UPDATE app.jobs SET status='running', lease_until = now() + interval '10 minutes', "
                "lease_owner='probe' WHERE id = CAST(:id AS uuid)"
            ),
            {"id": job_id},
        )

    def _release():
        return organizer.post(
            f"/v1/admin/stages/{level_stage_id}/release", json={"action": "release", "reason": "Publish"}
        )

    blocked = _release()
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["error"]["details"]["release_blocked"]["pending_scoring_jobs"] == 1, blocked.text
    board = pc.get("/v1/team/score")
    assert board.status_code == 200, board.text
    row = next(item for item in board.json()["levels"] if item["level_no"] == 1)
    assert row["evaluation_status"] == "not_released", row

    # Expire the lease: the sweep requeues the wedged job (DB-3 lease-wedge
    # half, attempts+1) and the barrier keeps blocking on the now-queued work.
    with app_session() as s:
        s.execute(
            text("UPDATE app.jobs SET lease_until = now() - interval '1 second' WHERE id = CAST(:id AS uuid)"),
            {"id": job_id},
        )
    with app_session() as session:
        swept = requeue_expired_leases(session)
    assert swept == 1, swept
    still_blocked = _release()
    assert still_blocked.status_code == 422, still_blocked.text

    worker_drain()
    accepted = _release()
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["release_pending"] is True


def test_score_surfaces_stay_hidden_in_legacy_released_state(client):
    """Leaderboard, results, and team score stay hidden for released stages with a NULL marker."""
    from app.db import app_session
    from app.evaluator import release_feedback

    pc = participant_client(client, "p1.team1@example.com")
    with app_session() as s:
        level_stage_id = str(
            s.execute(
                text(
                    "SELECT st.id FROM app.stages st "
                    "JOIN app.teams t ON t.event_id = st.event_id "
                    "JOIN app.team_members tm ON tm.team_id = t.id "
                    "JOIN app.users u ON u.id = tm.user_id "
                    "WHERE u.email = 'p1.team1@example.com' AND st.kind = 'level' AND st.ordinal = 1 LIMIT 1"
                )
            ).scalar_one()
        )

    _set_stage(level_stage_id, status="released", published=False)
    # The release barrier counts participants the auto-submit scanner still
    # owes a submission for a level stage with a deadline. This test exercises
    # the visibility flip, so clear the deadline: a no-deadline level stage
    # owes no auto-submit work and publication can proceed directly.
    with app_session() as s:
        s.execute(
            text("UPDATE app.stages SET ends_at = NULL WHERE id = CAST(:s AS uuid)"),
            {"s": level_stage_id},
        )

    board = pc.get(f"/v1/leaderboard/{level_stage_id}")
    assert board.status_code == 200, board.text
    assert board.json()["visible"] is False

    results = pc.get(f"/v1/results/{level_stage_id}")
    # REM-009: pre-publication reads of /v1/results are a hard 409, not a
    # soft 200 with released=false (consistent with test_results_release).
    assert results.status_code == 409, results.text
    assert results.json()["error"]["code"] == "RELEASE_BLOCKED"

    team_score = pc.get("/v1/team/score")
    assert team_score.status_code == 200, team_score.text
    level = next(row for row in team_score.json()["levels"] if row["level_no"] == 1)
    assert level["evaluation_status"] == "not_released"
    assert level["components"] == {}
    # REM-009: point-bearing fields are null (not zero) before publication.
    assert level["score"] is None

    # A real publication run flips every surface at once.
    release_feedback({"stage_id": level_stage_id, "publish": True})
    worker_drain()

    board = pc.get(f"/v1/leaderboard/{level_stage_id}")
    assert board.status_code == 200
    assert board.json()["visible"] is True

    results = pc.get(f"/v1/results/{level_stage_id}")
    assert results.status_code == 200
    assert results.json()["released"] is True

    team_score = pc.get("/v1/team/score")
    assert team_score.status_code == 200
    level = next(row for row in team_score.json()["levels"] if row["level_no"] == 1)
    assert level["evaluation_status"] != "not_released"


def test_late_mutations_refused_after_publication(client):
    """Claims, decisions, test results, and scoring handlers refuse to touch a published stage."""
    from app.db import app_session
    from app.evaluator import (
        apply_review_outcome,
        apply_test_results,
        create_review_item,
        evaluate_submission,
        release_feedback,
        verify_flag,
    )
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    stage_id = pc._stage_id
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    step_up = organizer.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert step_up.status_code == 200, step_up.text

    _set_stage(stage_id, status="released", published=False)
    release_feedback({"stage_id": stage_id, "publish": True})

    fixture = _insert_review_fixture(stage_id, status="needs_review", with_item=True)
    second = _insert_review_fixture(stage_id, status="needs_review", with_item=False)

    reviewer_token = login(client, "reviewer1@example.com", STAFF_PW)["access_token"]
    reviewer = TestClient(client.app)
    reviewer.headers.update({"Authorization": f"Bearer {reviewer_token}"})

    claim = reviewer.post(f"/v1/review/items/{fixture['item_id']}/claim")
    assert claim.status_code == 422, claim.text
    assert claim.json()["error"]["details"]["claim"] == "Results have already been published for this stage."

    decision = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/decision",
        json={"decision": "accept_full", "rubric": {}},
    )
    assert decision.status_code == 422, decision.text
    assert decision.json()["error"]["details"]["decision"] == "Results have already been published for this stage."

    test_results = organizer.post(
        f"/v1/admin/challenges/{fixture['challenge_version_id']}/ground-truth/test-results",
        json={"submission_id": fixture["submission_id"], "tests_passed": 1, "tests_total": 2},
    )
    assert test_results.status_code == 422, test_results.text
    assert "after publication" in test_results.json()["error"]["details"]["tests"]

    # Worker handlers no-op after publication: no verdict flips, no ledger rows,
    # no new review items, no enqueued jobs. Both evaluate handlers share the
    # marker gate (ADR-021), so a post-publication replay can neither score
    # the bug_report nor start level evaluation.
    level_fixture = _insert_review_fixture(stage_id, status="received", with_item=False, kind="level_report")
    review_id = str(uuid.uuid4())
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.reviews (id, submission_id, reviewer_id, decision, rubric, quality, notes) "
                "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), "
                "(SELECT id FROM app.users WHERE email = 'reviewer1@example.com'), "
                "'accept_full', '{}'::jsonb, 1.0, 'late attempt')"
            ),
            {"id": review_id, "sid": fixture["submission_id"]},
        )
        jobs_before = s.execute(text("SELECT count(*) FROM app.jobs")).scalar_one()

    from app.evaluator_level import evaluate_level_submission

    evaluate_submission({"submission_id": fixture["submission_id"]})
    evaluate_level_submission({"submission_id": level_fixture["submission_id"]})
    verify_flag({"submission_id": fixture["submission_id"]})
    apply_review_outcome({"submission_id": fixture["submission_id"], "review_id": review_id, "decision": "accept_full"})
    apply_test_results({"submission_id": fixture["submission_id"], "tests_passed": 1, "tests_total": 2})
    create_review_item({"submission_id": second["submission_id"], "reason": "manual_review", "priority": 5})

    with app_session() as s:
        submission_status = s.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:id AS uuid)"),
            {"id": fixture["submission_id"]},
        ).scalar_one()
        level_state = s.execute(
            text("SELECT status, evaluation_state FROM app.submissions WHERE id = CAST(:id AS uuid)"),
            {"id": level_fixture["submission_id"]},
        ).one()
        ledger = s.execute(
            text("SELECT count(*) FROM app.score_ledger_entries WHERE stage_id = CAST(:s AS uuid)"),
            {"s": stage_id},
        ).scalar_one()
        items_for_second = s.execute(
            text("SELECT count(*) FROM app.review_items WHERE submission_id = CAST(:sid AS uuid)"),
            {"sid": second["submission_id"]},
        ).scalar_one()
        jobs_after = s.execute(text("SELECT count(*) FROM app.jobs")).scalar_one()
    assert submission_status == "needs_review"
    assert level_state[0] == "received"
    assert level_state[1] == "RECEIVED"  # unchanged: the gate blocks the EVALUATING flip
    assert ledger == 0
    assert items_for_second == 0
    assert jobs_after == jobs_before


def test_release_blocked_by_pending_auto_submit_until_scanner_drains(client):
    """Level stages owe their in-flight participants an auto-submission; publication waits for it."""
    from app import auto_submit
    from app.db import app_session
    from fastapi.testclient import TestClient

    token = login(client, "organizer@example.com", STAFF_PW)["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    step_up = organizer.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert step_up.status_code == 200, step_up.text

    with app_session() as s:
        context = (
            s.execute(
                text(
                    "SELECT e.id AS event_id FROM app.events e "
                    "JOIN app.stages st ON st.event_id = e.id AND st.kind = 'level' AND st.ordinal = 1 "
                    "LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
        event_id = str(context["event_id"])
        stage_id = str(
            s.execute(
                text("SELECT id FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal = 1"),
                {"e": event_id},
            ).scalar_one()
        )
        # A live event with an ended level stage whose deadline passed: the
        # scanner owes every still-inside participant an auto-submission.
        s.execute(text("UPDATE app.events SET status = 'live' WHERE id = CAST(:e AS uuid)"), {"e": event_id})
        s.execute(
            text(
                "UPDATE app.stages SET status = 'ended', results_published_at = NULL, "
                "ends_at = now() - interval '1 hour', ended_at = now() - interval '1 hour' "
                "WHERE id = CAST(:s AS uuid)"
            ),
            {"s": stage_id},
        )
        expected_pending = int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.participant_progress pp "
                    "JOIN app.participant_pointers ptr ON ptr.user_id = pp.user_id AND ptr.event_id = pp.event_id "
                    "WHERE pp.event_id = CAST(:e AS uuid) AND pp.level_no = 1 "
                    "AND pp.status IN ('locked', 'available', 'in_progress') "
                    "AND ptr.level_no = 1 AND ptr.node IN ('explain', 'exec') "
                    "AND EXISTS (SELECT 1 FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                    "            WHERE tm.user_id = pp.user_id AND t.event_id = pp.event_id)"
                ),
                {"e": event_id},
            ).scalar_one()
        )
    assert expected_pending >= 1

    blocked = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    assert blocked.status_code == 422, blocked.text
    blocker_details = blocked.json()["error"]["details"]["release_blocked"]
    assert blocker_details["pending_scoring_jobs"] == 0
    assert blocker_details["unresolved_submissions"] == 0
    assert blocker_details["open_review_items"] == 0
    assert blocker_details["pending_auto_submit_participants"] == expected_pending

    # The scanner drains the debt (no repo was locked, so the levels are
    # recorded as missed rather than fabricated submissions) and publication
    # can proceed.
    assert auto_submit.scan_and_submit() >= 1

    accepted = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["release_pending"] is True

    worker_drain()

    with app_session() as s:
        marker = s.execute(
            text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid)"),
            {"s": stage_id},
        ).scalar_one()
        missed = int(
            s.execute(
                text(
                    "SELECT count(*) FROM app.participant_progress "
                    "WHERE event_id = CAST(:e AS uuid) AND level_no = 1 AND status = 'missed'"
                ),
                {"e": event_id},
            ).scalar_one()
        )
    assert marker is not None
    assert missed == expected_pending


def test_dead_level_ticket_convergence_job_blocks_release_until_requeued(client):
    """PDF-MIN-23: apply_level_test_results is a release blocker too.

    The barrier query in app.jobs.stage_release_blockers counts
    queued/running/dead apply_level_test_results jobs for the stage's
    submissions; this test pins that arm end to end with a real dead-lettered
    convergence job (the same dead-letter convention the release_feedback
    barrier test above uses): release is refused with the pending-jobs
    reason, the step-up requeue endpoint is the recovery path, and once the
    requeued job is drained the publication proceeds."""
    from app.db import app_session
    from app.jobs import enqueue
    from fastapi.testclient import TestClient

    pc = participant_client(client, "p1.team1@example.com")
    stage_id = pc._stage_id
    token = login(client, "organizer@example.com")["access_token"]
    organizer = TestClient(client.app)
    organizer.headers.update({"Authorization": f"Bearer {token}"})
    step_up = organizer.post("/v1/auth/step-up", json={"password": STAFF_PW})
    assert step_up.status_code == 200, step_up.text

    # A received (not needs_review/in_review) submission with no review item,
    # so the ONLY release blocker is the dead convergence job itself.
    fixture = _insert_review_fixture(stage_id, status="received", with_item=False)
    _set_stage(stage_id, status="released", published=False)
    with app_session() as s:
        job_id = enqueue(s, "apply_level_test_results", {"submission_id": fixture["submission_id"]})
        s.execute(text("UPDATE app.jobs SET status='dead' WHERE id = CAST(:id AS uuid)"), {"id": job_id})

    blocked = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    assert blocked.status_code == 422, blocked.text
    blockers = blocked.json()["error"]["details"]["release_blocked"]
    assert blockers["pending_scoring_jobs"] == 1, blockers
    assert blockers["unresolved_submissions"] == 0, blockers
    assert blockers["open_review_items"] == 0, blockers

    # Recovery path: the dead convergence job is requeued through the
    # step-up endpoint (kind surfaced in the response), drained to done,
    # and only then does publication proceed.
    requeued = organizer.post(f"/v1/admin/jobs/{job_id}/requeue")
    assert requeued.status_code == 200, requeued.text
    assert requeued.json() == {"ok": True, "kind": "apply_level_test_results"}

    worker_drain()  # the requeued convergence job must finish

    accepted = organizer.post(
        f"/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "Publish results"}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["release_pending"] is True

    worker_drain()

    with app_session() as s:
        marker = s.execute(
            text("SELECT results_published_at FROM app.stages WHERE id = CAST(:s AS uuid)"),
            {"s": stage_id},
        ).scalar_one()
        job_status = s.execute(
            text("SELECT status FROM app.jobs WHERE id = CAST(:j AS uuid)"),
            {"j": job_id},
        ).scalar_one()
    assert marker is not None
    assert job_status == "done"
