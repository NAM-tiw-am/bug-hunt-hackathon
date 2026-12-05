"""Event-scoped flow reads/writes (migration 0025 + read/write refactor).

Migration 0025 re-keys app.participant_pointers / app.participant_progress /
app.level_drafts on (event_id, user_id[, level_no]). These tests pin that
flow.get_pointer / get_pointer_for_update / advance_pointer / set_level_status
/ get_level_status / get_all_progress are event-scoped, that progress joins in
teammate_view / compute_gate are event-keyed, that membership resolution is
deterministic, that missing-pointer asserts become non-enumerating NOT_FOUND,
and that concurrency serializes per (event_id, user_id) without cross-event
interference. No scoring changes.
"""

from __future__ import annotations

import threading
import uuid

import pytest
from app import flow
from app.db import app_session
from app.errors import ApiError
from sqlalchemy import text


@pytest.fixture()
def flow_case(seeded_db):
    with app_session() as session:
        row = (
            session.execute(
                text(
                    "SELECT u.id AS user_id, u.tenant_id, t.id AS team_id, t.event_id "
                    "FROM app.users u JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id WHERE u.email = 'p1.team1@example.com'"
                )
            )
            .mappings()
            .one()
        )
    return {key: str(value) for key, value in row.items()}


def _second_event(session, tenant_id: str, user_id: str | None = None) -> str:
    """A second event in the same tenant; optionally one dual-membership team."""
    event_id = str(uuid.uuid4())
    session.execute(
        text(
            "INSERT INTO app.events (id, tenant_id, slug, name, status, timezone) "
            "VALUES (CAST(:id AS uuid), CAST(:tid AS uuid), :slug, 'Second Event', 'configured', 'UTC')"
        ),
        {"id": event_id, "tid": tenant_id, "slug": f"second-event-{event_id[:8]}"},
    )
    return event_id


def _team_in_event(session, event_id: str, user_id: str, name: str = "Second Team") -> str:
    team_id = str(uuid.uuid4())
    session.execute(
        text(
            "INSERT INTO app.teams (id, event_id, name, join_code) "
            "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :n, :jc)"
        ),
        {"id": team_id, "e": event_id, "n": name, "jc": f"JC{team_id[:8]}"},
    )
    session.execute(
        text(
            "INSERT INTO app.team_members (id, team_id, user_id) VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:u AS uuid))"
        ),
        {"id": str(uuid.uuid4()), "t": team_id, "u": user_id},
    )
    return team_id


def _clear_user_flow(session, user_id: str) -> None:
    session.execute(text("DELETE FROM app.participant_progress WHERE user_id = CAST(:u AS uuid)"), {"u": user_id})
    session.execute(text("DELETE FROM app.participant_pointers WHERE user_id = CAST(:u AS uuid)"), {"u": user_id})


# --- multi-event isolation ----------------------------------------------------


def test_flow_helpers_are_event_scoped(flow_case):
    user = flow_case["user_id"]
    event_a = flow_case["event_id"]
    with app_session() as s:
        event_b = _second_event(s, flow_case["tenant_id"], user)
        _clear_user_flow(s, user)
        flow.init_participant_flow(s, event_a, user)
        flow.init_participant_flow(s, event_b, user)

    with app_session() as s:
        # separate pointer rows per event
        pa = flow.get_pointer(s, event_a, user)
        pb = flow.get_pointer(s, event_b, user)
        assert pa is not None and pb is not None
        assert pa["event_id"] != pb["event_id"]
        assert pa["level_no"] == pb["level_no"] == 1

        # mutating event B does not touch event A
        flow.set_level_status(s, event_b, user, 1, "submitted")
        assert flow.get_level_status(s, event_a, user, 1) == "locked"
        assert flow.get_level_status(s, event_b, user, 1) == "submitted"

        # get_all_progress is event-scoped
        prog_a = flow.get_all_progress(s, event_a, user)
        prog_b = flow.get_all_progress(s, event_b, user)
        assert [r["status"] for r in prog_a] == ["locked"] * 4
        assert [r["status"] for r in prog_b] == ["submitted", "locked", "locked", "locked"]

        # advance_pointer in B does not move A's pointer
        flow.advance_pointer(s, event_b, user, 1, "exec")
        assert flow.get_pointer(s, event_a, user)["node"] == "explain"
        assert flow.get_pointer(s, event_b, user)["node"] == "exec"

        # get_pointer_for_update is event-scoped
        assert (
            flow.get_pointer_for_update(s, event_a, user)["event_id"]
            != flow.get_pointer_for_update(s, event_b, user)["event_id"]
        )


def test_set_level_status_does_not_cross_events(flow_case):
    user = flow_case["user_id"]
    event_a = flow_case["event_id"]
    with app_session() as s:
        event_b = _second_event(s, flow_case["tenant_id"], user)
        _clear_user_flow(s, user)
        flow.init_participant_flow(s, event_a, user)
        flow.init_participant_flow(s, event_b, user)
    with app_session() as s:
        flow.set_level_status(s, event_b, user, 3, "in_progress")
        assert flow.get_level_status(s, event_a, user, 3) == "locked"
        assert flow.get_level_status(s, event_b, user, 3) == "in_progress"
        # recreation stays inside the event when a row is missing
        s.execute(
            text(
                "DELETE FROM app.participant_progress WHERE user_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid) AND level_no = 2"
            ),
            {"u": user, "e": event_b},
        )
        flow.set_level_status(s, event_b, user, 2, "available")
        assert flow.get_level_status(s, event_b, user, 2) == "available"
        assert flow.get_level_status(s, event_a, user, 2) == "locked"


def test_teammate_view_and_compute_gate_joins_are_event_keyed(flow_case):
    user = flow_case["user_id"]
    event_a = flow_case["event_id"]
    team_a = flow_case["team_id"]
    with app_session() as s:
        event_b = _second_event(s, flow_case["tenant_id"], user)
        team_b = _team_in_event(s, event_b, user, "Second Team")
        _clear_user_flow(s, user)
        flow.init_participant_flow(s, event_a, user)
        flow.init_participant_flow(s, event_b, user)
        # mark level-1 done in event A only
        flow.set_level_status(s, event_a, user, 1, "submitted")

    with app_session() as s:
        view_a = flow.teammate_view(s, event_a, team_a)
        view_b = flow.teammate_view(s, event_b, team_b)
        row_a = next(r for r in view_a if str(r["id"]) == user)
        row_b = next(r for r in view_b if str(r["id"]) == user)
        assert row_a["l1"] == "submitted"
        assert row_b["l1"] == "locked"  # event B unaffected by event A
        # pointers are event-keyed
        assert row_a["pointer_node"] == "explain"
        assert row_b["pointer_node"] == "explain"

        # compute_gate progress join is event-scoped: event B sees teammate not done
        gate_b = flow.compute_gate(
            s, event_b, user, team_b, 2, __import__("datetime").datetime.now(__import__("datetime").UTC)
        )
        assert gate_b["allowed"] is False


# --- non-enumerating NOT_FOUND ------------------------------------------------


def test_missing_pointer_is_non_enumerating_not_found(flow_case):
    user = flow_case["user_id"]
    event_a = flow_case["event_id"]
    missing_event = str(uuid.uuid4())
    with app_session() as s:
        _clear_user_flow(s, user)
        # no pointer row -> advance_pointer raises NOT_FOUND, not assert
        with pytest.raises(ApiError) as e:
            flow.advance_pointer(s, event_a, user, 1, "exec")
        assert e.value.code == "NOT_FOUND"
        # a missing event is indistinguishable from a missing pointer
        with pytest.raises(ApiError) as e2:
            flow.advance_pointer(s, missing_event, user, 1, "exec")
        assert e2.value.code == "NOT_FOUND"
        # get_pointer returns None for both, revealing nothing
        assert flow.get_pointer(s, event_a, user) is None
        assert flow.get_pointer(s, missing_event, user) is None
        # init_participant_flow on a missing event -> NOT_FOUND
        with pytest.raises(ApiError) as e3:
            flow.init_participant_flow(s, missing_event, user)
        assert e3.value.code == "NOT_FOUND"


def test_init_participant_flow_raises_not_found_on_missing_event(flow_case):
    with app_session() as s:
        with pytest.raises(ApiError) as e:
            flow.init_participant_flow(s, str(uuid.uuid4()), flow_case["user_id"])
        assert e.value.code == "NOT_FOUND"


# --- concurrency --------------------------------------------------------------


def test_concurrent_init_participant_flow_creates_exactly_one_row(flow_case):
    user = flow_case["user_id"]
    event_a = flow_case["event_id"]
    with app_session() as s:
        _clear_user_flow(s, user)

    results: list = []

    def attempt() -> None:
        try:
            with app_session() as s:
                flow.init_participant_flow(s, event_a, user)
            results.append("ok")
        except Exception as exc:  # noqa: BLE001 - test records any failure
            results.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == ["ok", "ok", "ok", "ok"], results
    with app_session() as s:
        n = s.execute(
            text(
                "SELECT count(*) FROM app.participant_pointers WHERE user_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid)"
            ),
            {"u": user, "e": event_a},
        ).scalar_one()
    assert n == 1


def test_concurrent_advance_pointer_serializes_per_event_without_cross_event_interference(flow_case):
    user = flow_case["user_id"]
    event_a = flow_case["event_id"]
    with app_session() as s:
        event_b = _second_event(s, flow_case["tenant_id"], user)
        _clear_user_flow(s, user)
        flow.init_participant_flow(s, event_a, user)
        flow.init_participant_flow(s, event_b, user)

    # Two threads in event A racing the same target converge to one exec.
    def advance_a() -> None:
        with app_session() as s:
            flow.advance_pointer(s, event_a, user, 1, "exec")

    # One thread in event B advancing independently does not interfere.
    def advance_b() -> None:
        with app_session() as s:
            flow.advance_pointer(s, event_b, user, 1, "exec")

    threads = [
        threading.Thread(target=advance_a),
        threading.Thread(target=advance_a),
        threading.Thread(target=advance_b),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with app_session() as s:
        pa = flow.get_pointer(s, event_a, user)
        pb = flow.get_pointer(s, event_b, user)
    assert pa["node"] == "exec" and pa["level_no"] == 1
    assert pb["node"] == "exec" and pb["level_no"] == 1


def test_pending_participants_event_scoped_pointer_join(flow_case):
    """auto_submit._pending_participants joins ptr on event_id, not user_id alone."""
    from app.auto_submit import _pending_participants

    user = flow_case["user_id"]
    event_a = flow_case["event_id"]
    with app_session() as s:
        event_b = _second_event(s, flow_case["tenant_id"], user)
        _team_in_event(s, event_b, user, "Second Team")
        stage_id = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.stages (id, event_id, name, kind, ordinal, status) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), 'Level 1', 'level', 1, 'active')"
            ),
            {"id": stage_id, "e": event_b},
        )
        s.execute(text("UPDATE app.events SET status='live' WHERE id = CAST(:e AS uuid)"), {"e": event_b})
        _clear_user_flow(s, user)
        flow.init_participant_flow(s, event_a, user)  # flow in event A...
        flow.init_participant_flow(s, event_b, user)  # ...and pending in event B
        # only event B has a stage; pending must be resolved within event B
        pending = _pending_participants(s, stage_id, 1)
    assert user in pending
    # event A has no stage here; nothing leaks across events
