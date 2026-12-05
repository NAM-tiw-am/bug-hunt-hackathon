"""DB-4 multi-event participant-state isolation (PLAN §7 test 2 — key-gated).

One user, two events, one tenant: participant state (pointer, per-level
progress, drafts) must be fully independent per event. The assertions exercise
the event-scoped production queries directly — flow.get_pointer /
get_all_progress / get_level_status / set_level_status / advance_pointer /
teammate_view / compute_gate, the auto-submit deadline path
(auto_submit._auto_submit_one, whose event authority is the stage row), and
the participant API routes for the event the interim D-2 membership resolution
selects.

KEY GATE: the two-event row shape (two pointer rows per user etc.) is only
legal under the 0025 event-scoped unique keys; under the old user-global keys
the second row cannot exist and every mutation is user-global. The module is
skipped unless all three of Archit's constraints are present.

SQL-LEVEL FIXTURES: the participant API still cannot express two events for
one user (membership resolution is one event per request; an explicit
active-event selection contract is the planned upgrade, pending owner Q3).
Event B — same tenant, 'configured' with a newer created_at, its own four
level stages and a team whose sole member is the multi-membership user — is
therefore created via app_session SQL, and its participant rows via the
production flow.init_participant_flow call with B's event id. Because event A
(the seeded event, driven live) is live and B is configured, the D-2 ordering
deterministically resolves the user to event A, so the API legs (draft save,
manual submit, recovery, repo lock) drive event A while B's rows stand as the
isolation control. This file is authored in Wave 2 and activates with the
0025 keys (Wave 5); the draft-save leg additionally assumes the Wave-5
conflict-target flip to ON CONFLICT (event_id, author_id, level_no).
"""

from __future__ import annotations

import json
import re
import uuid
from contextlib import contextmanager as _admin_contextmanager

import pytest
from app import auto_submit, flow
from app.db import app_session, db_now
from conftest import ADMIN_URL, login
from fastapi.testclient import TestClient
from flow_helpers import (
    enter_workspace,
    flow_client,
    go_live,
    lock_repo,
    open_level_window,
    organizer_client,
    submit_empty,
)
from sqlalchemy import create_engine as _admin_create_engine
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker as _admin_sessionmaker

MULTI_EMAIL = "p1.team1@example.com"
FOREIGN_PW = "DB4-Foreign-Tenant-Pw-12!"

# Fixture identity: main's PR #74 review fix revoked INSERT on app.users from
# the app_api runtime role, so account-provisioning fixtures below run on the
# privileged admin engine (the same identity seed.py uses for provisioning).
# admin_session mirrors app.db.app_session's commit-on-exit semantics.
_admin_engine_obj = _admin_create_engine(ADMIN_URL)
_AdminSessionMaker = _admin_sessionmaker(bind=_admin_engine_obj, expire_on_commit=False)


@_admin_contextmanager
def admin_session():
    s = _AdminSessionMaker()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def _event_scoped_keys_present() -> bool:
    """The three 0025 event-scoped unique keys exist in this database.

    F-029: each conname is qualified with its table (conrelid), so a
    same-named constraint on any other relation can never satisfy the gate.
    """
    try:
        with app_session() as s:
            present = s.execute(
                text(
                    "SELECT count(*) = 3 FROM pg_constraint WHERE ("
                    "conname = 'ux_participant_pointers_event_user' "
                    "AND conrelid = 'app.participant_pointers'::regclass) OR ("
                    "conname = 'ux_participant_progress_event_user_level' "
                    "AND conrelid = 'app.participant_progress'::regclass) OR ("
                    "conname = 'ux_level_drafts_event_author_level' "
                    "AND conrelid = 'app.level_drafts'::regclass)"
                )
            ).scalar_one()
    except SQLAlchemyError:
        # No reachable test database at collection time (the per-test fixtures
        # own DB bootstrapping); skip honestly instead of failing collection.
        return False
    return bool(present)


if not _event_scoped_keys_present():
    pytest.skip(
        "multi-event isolation tests require Archit's 0025 event-scoped keys "
        "(upstream PR #93); not present on this branch",
        allow_module_level=True,
    )


def _scalar(stmt: str, params: dict):
    with app_session() as s:
        return s.execute(text(stmt), params).scalar_one()


def _rows(stmt: str, params: dict) -> list[dict]:
    with app_session() as s:
        return [dict(r) for r in s.execute(text(stmt), params).mappings().all()]


def _draft_row(event_id: str, user_id: str, level_no: int) -> dict | None:
    rows = _rows(
        "SELECT payload, version FROM app.level_drafts "
        "WHERE author_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid) AND level_no = :l",
        {"u": user_id, "e": event_id, "l": level_no},
    )
    return rows[0] if rows else None


def _pointer_position(event_id: str, user_id: str) -> tuple[int, str] | None:
    with app_session() as s:
        ptr = flow.get_pointer(s, event_id, user_id)
    return (int(ptr["level_no"]), str(ptr["node"])) if ptr else None


def _level_status(event_id: str, user_id: str, level_no: int) -> str | None:
    with app_session() as s:
        return flow.get_level_status(s, event_id, user_id, level_no)


def _insert_draft(event_id: str, user_id: str, level_no: int, payload: dict) -> None:
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.level_drafts (id, author_id, event_id, level_no, payload, version) "
                "VALUES (CAST(:id AS uuid), CAST(:u AS uuid), CAST(:e AS uuid), :l, CAST(:p AS jsonb), 1)"
            ),
            {"id": str(uuid.uuid4()), "u": user_id, "e": event_id, "l": level_no, "p": json.dumps(payload)},
        )


_STAGE_COLUMNS = frozenset({"status", "starts_at", "ends_at", "ended_at", "results_published_at"})
# Values are SQL *expressions* by design (deadline shifts need now()), so they
# cannot be bound parameters. Instead of interpolating arbitrary strings, each
# value must match this strict grammar: a NULL, a single-quoted word literal,
# or a now()-based interval shift. Anything else is rejected before it can
# reach the SQL text, keeping the helper injection-proof by construction.
_STAGE_EXPR = re.compile(
    r"^NULL$|^'[A-Za-z_][A-Za-z0-9_]*'$"
    r"|^now\(\)\s*[+-]\s*interval\s*'[^']*'$"
)


def _set_stage(event_id: str, ordinal: int, **columns: str) -> None:
    if not columns:
        raise ValueError("_set_stage requires at least one column")
    unknown = set(columns) - _STAGE_COLUMNS
    if unknown:
        raise ValueError(f"unknown stage columns: {sorted(unknown)}")
    assignments = ", ".join(f"{name} = {value.strip()}" for name, value in columns.items())
    for name, value in columns.items():
        if not _STAGE_EXPR.match(value.strip()):
            raise ValueError(f"unsupported expression for {name}: {value!r}")
    with app_session() as s:
        s.execute(
            text(
                f"UPDATE app.stages SET {assignments} "
                f"WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal = :n"
            ),
            {"e": event_id, "n": ordinal},
        )


@pytest.fixture()
def world(client):
    """One tenant, one user, two events; returns the context dict.

    Event A is the seeded event (driven live by go_live BEFORE event B exists,
    because the admin helpers pick the newest event). Event B is SQL-inserted
    in the same tenant: 'configured' with a newer created_at, four level
    stages (L1/L2 active with open windows), a team whose sole member is the
    multi-membership user, and participant rows created through the production
    flow.init_participant_flow for event B.
    """
    event_a = go_live(client)
    event_b = str(uuid.uuid4())
    team_b = str(uuid.uuid4())
    slug = f"db4-isolation-{uuid.uuid4().hex[:12]}"
    with app_session() as s:
        tenant_id = str(
            s.execute(text("SELECT tenant_id FROM app.events WHERE id = CAST(:e AS uuid)"), {"e": event_a}).scalar_one()
        )
        multi_id = str(s.execute(text("SELECT id FROM app.users WHERE email = :m"), {"m": MULTI_EMAIL}).scalar_one())
        team_a = str(
            s.execute(
                text(
                    "SELECT t.id FROM app.teams t JOIN app.team_members tm ON tm.team_id = t.id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "WHERE tm.user_id = CAST(:u AS uuid) AND e.id = CAST(:e AS uuid)"
                ),
                {"u": multi_id, "e": event_a},
            ).scalar_one()
        )
        s.execute(
            text(
                "INSERT INTO app.events (id, tenant_id, slug, name, status, timezone, duration_minutes, "
                "rules_version, config, created_at) VALUES (CAST(:id AS uuid), CAST(:t AS uuid), :slug, "
                "'DB-4 Isolation Event B', 'configured', 'UTC', 120, 1, CAST(:cfg AS jsonb), "
                "now() + interval '1 minute')"
            ),
            {"id": event_b, "t": tenant_id, "slug": slug, "cfg": json.dumps({})},
        )
        for ordinal in (1, 2, 3, 4):
            status, window = (
                ("active", "now() - interval '1 hour', now() + interval '2 hours'")
                if ordinal <= 2
                else ("draft", "NULL, NULL")
            )
            s.execute(
                text(
                    "INSERT INTO app.stages (id, event_id, name, kind, ordinal, status, starts_at, ends_at, config) "
                    f"VALUES (CAST(:id AS uuid), CAST(:e AS uuid), :name, 'level', :ordinal, '{status}', "
                    f"{window}, CAST(:cfg AS jsonb))"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "e": event_b,
                    "name": f"Level {ordinal}",
                    "ordinal": ordinal,
                    "cfg": json.dumps({}),
                },
            )
        s.execute(
            text(
                "INSERT INTO app.teams (id, event_id, name, join_code) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), 'Team DB-4 B', :code)"
            ),
            {"id": team_b, "e": event_b, "code": uuid.uuid4().hex[:10]},
        )
        s.execute(
            text(
                "INSERT INTO app.team_members (id, team_id, user_id, is_lead) "
                "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:u AS uuid), true)"
            ),
            {"id": str(uuid.uuid4()), "t": team_b, "u": multi_id},
        )
        # B's participant rows through the production insert path (legal only
        # under the 0025 event-scoped keys — the reason this module is gated).
        flow.init_participant_flow(s, event_b, multi_id)

    with app_session() as s:
        b_progress = flow.get_all_progress(s, event_b, multi_id)
    assert [row["level_no"] for row in b_progress] == [1, 2, 3, 4]
    assert all(row["status"] == "locked" for row in b_progress)
    return {
        "event_a": event_a,
        "event_b": event_b,
        "tenant_id": tenant_id,
        "multi_id": multi_id,
        "team_a": team_a,
        "team_b": team_b,
    }


def test_pointer_and_progress_mutations_are_event_scoped(world):
    """A pointer/progress mutation in A leaves B's rows byte-identical."""
    ctx = world
    assert _pointer_position(ctx["event_b"], ctx["multi_id"]) == (1, "explain")

    with app_session() as s:
        flow.advance_pointer(s, ctx["event_a"], ctx["multi_id"], 1, "exec")
        flow.set_level_status(s, ctx["event_a"], ctx["multi_id"], 1, "in_progress")

    assert _pointer_position(ctx["event_a"], ctx["multi_id"]) == (1, "exec")
    assert _pointer_position(ctx["event_b"], ctx["multi_id"]) == (1, "explain")
    assert _level_status(ctx["event_a"], ctx["multi_id"], 1) == "in_progress"
    assert _level_status(ctx["event_b"], ctx["multi_id"], 1) == "locked"

    with app_session() as s:
        progress_a = flow.get_all_progress(s, ctx["event_a"], ctx["multi_id"])
        progress_b = flow.get_all_progress(s, ctx["event_b"], ctx["multi_id"])
        roster_b = flow.teammate_view(s, ctx["event_b"], ctx["team_b"])

    assert [row["status"] for row in progress_a] == ["in_progress", "locked", "locked", "locked"]
    assert [row["status"] for row in progress_b] == ["locked", "locked", "locked", "locked"]
    # teammate_view reads ONLY event B's rows: the user's A-progress (in_progress)
    # must not leak into B's roster view.
    mine = next(row for row in roster_b if str(row["id"]) == ctx["multi_id"])
    assert mine["l1"] == "locked"
    assert (mine["pointer_level"], mine["pointer_node"]) == (1, "explain")


def test_gate_reads_are_event_scoped(world, client):
    """Gates read their own event's repo choice, stage and team progress."""
    ctx = world
    pc = flow_client(client, MULTI_EMAIL)
    # A's repo lock only unlocks A's level-1 gate; B's team has no choice row.
    lock_repo(pc).raise_for_status()
    open_level_window(2)

    with app_session() as s:
        now = db_now(s)
        gate_a1 = flow.compute_gate(s, ctx["event_a"], ctx["multi_id"], ctx["team_a"], 1, now)
        gate_b1 = flow.compute_gate(s, ctx["event_b"], ctx["multi_id"], ctx["team_b"], 1, now)
        gate_a2 = flow.compute_gate(s, ctx["event_a"], ctx["multi_id"], ctx["team_a"], 2, now)
        gate_b2 = flow.compute_gate(s, ctx["event_b"], ctx["multi_id"], ctx["team_b"], 2, now)

    assert gate_a1["allowed"] is True
    assert gate_b1["allowed"] is False
    assert "team lead" in gate_b1["reason"].lower()

    # The level-2 team gate waits on each event's own progress rows: A waits on
    # all four Team 1 members (all locked in A), B waits only on the user
    # (locked in B). A cross-event join would conflate the two lists.
    assert gate_a2["allowed"] is False
    assert len(gate_a2["waiting_on"]) == 4
    assert gate_b2["allowed"] is False
    assert len(gate_b2["waiting_on"]) == 1


def test_drafts_are_independent_content_and_version_per_event(world, client):
    """A draft save in A never touches B's draft row (content + version)."""
    ctx = world
    pc = flow_client(client, MULTI_EMAIL)
    payload_b = {"flags": [{"title": "Isolation event B draft flag", "description": "stays untouched"}]}
    _insert_draft(ctx["event_b"], ctx["multi_id"], 1, payload_b)

    first = pc.put("/v1/levels/1/draft", json={"payload": {"flags": [{"title": "Isolation event A draft flag"}]}})
    assert first.status_code == 200, first.text
    assert first.json()["version"] == 1
    second = pc.put(
        "/v1/levels/1/draft",
        json={"payload": {"flags": [{"title": "Isolation event A draft flag, revised"}]}, "version": 1},
    )
    assert second.status_code == 200, second.text
    assert second.json()["version"] == 2

    draft_a = _draft_row(ctx["event_a"], ctx["multi_id"], 1)
    draft_b = _draft_row(ctx["event_b"], ctx["multi_id"], 1)
    assert draft_a is not None and draft_a["version"] == 2
    assert draft_a["payload"]["flags"][0]["title"] == "Isolation event A draft flag, revised"
    assert draft_b is not None and draft_b["version"] == 1
    assert draft_b["payload"]["flags"][0]["title"] == "Isolation event B draft flag"

    # the read endpoint serves event A's draft (the D-2 resolution picks A)
    served = pc.get("/v1/levels/1/draft")
    assert served.status_code == 200, served.text
    assert served.json()["version"] == 2


def test_manual_submit_in_event_a_leaves_event_b_untouched(world, client):
    """A manual submit in A advances only A's rows; B's draft/pointer/status stay put."""
    ctx = world
    pc = flow_client(client, MULTI_EMAIL)
    payload_b = {"flags": [{"title": "Isolation event B draft flag", "description": "stays untouched"}]}
    _insert_draft(ctx["event_b"], ctx["multi_id"], 1, payload_b)
    with app_session() as s:
        flow.advance_pointer(s, ctx["event_b"], ctx["multi_id"], 1, "exec")
        flow.set_level_status(s, ctx["event_b"], ctx["multi_id"], 1, "in_progress")

    lock_repo(pc).raise_for_status()
    enter_workspace(pc, 1).raise_for_status()
    submitted = submit_empty(pc, 1)
    assert submitted.status_code == 202, submitted.text

    assert _pointer_position(ctx["event_a"], ctx["multi_id"]) == (2, "explain")
    assert _level_status(ctx["event_a"], ctx["multi_id"], 1) == "submitted"
    assert _level_status(ctx["event_a"], ctx["multi_id"], 2) == "locked"

    assert _pointer_position(ctx["event_b"], ctx["multi_id"]) == (1, "exec")
    assert _level_status(ctx["event_b"], ctx["multi_id"], 1) == "in_progress"
    assert _level_status(ctx["event_b"], ctx["multi_id"], 2) == "locked"
    draft_b = _draft_row(ctx["event_b"], ctx["multi_id"], 1)
    assert draft_b is not None and draft_b["version"] == 1
    assert draft_b["payload"]["flags"][0]["title"] == "Isolation event B draft flag"
    assert (
        _scalar(
            "SELECT count(*) FROM app.submissions WHERE author_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid)",
            {"u": ctx["multi_id"], "e": ctx["event_b"]},
        )
        == 0
    )


def test_auto_submit_in_event_a_leaves_event_b_untouched(world, client):
    """The deadline auto-submit (stage-owned event authority) consumes A's draft
    only and leaves B's draft/pointer/status untouched."""
    ctx = world
    pc = flow_client(client, MULTI_EMAIL)
    lock_repo(pc).raise_for_status()
    payload_a = {
        "flags": [
            {
                "title": "Deadline report for the wrong row",
                "category": "logic",
                "description": "The handler uses the account identifier where the note identifier is required.",
                "evidence": "The request changed a different note than the one named in the URL.",
                "locations": [{"file_path": "http/routes/notes.js", "line_start": 40, "line_end": 42}],
            }
        ]
    }
    payload_b = {"flags": [{"title": "Isolation event B draft flag", "description": "stays untouched"}]}
    _insert_draft(ctx["event_a"], ctx["multi_id"], 1, payload_a)
    _insert_draft(ctx["event_b"], ctx["multi_id"], 1, payload_b)
    with app_session() as s:
        flow.set_level_status(s, ctx["event_b"], ctx["multi_id"], 1, "in_progress")
    _set_stage(
        ctx["event_a"],
        1,
        status="'ended'",
        ends_at="now() - interval '1 hour'",
        ended_at="now() - interval '1 hour'",
        results_published_at="NULL",
    )

    # ended_at is part of _auto_submit_one's stage contract since the F-001
    # per-user-window fix (it feeds the early-close-aware effective deadline);
    # the handcrafted dict must carry it like _expired_levels' rows do.
    stage_a = _rows(
        "SELECT id, event_id, ordinal, ends_at, ended_at, grace_seconds, config, status FROM app.stages "
        "WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal = 1",
        {"e": ctx["event_a"]},
    )[0]
    member_a = {
        "team_id": ctx["team_a"],
        "event_id": ctx["event_a"],
        "tenant_id": ctx["tenant_id"],
    }
    submission_id = auto_submit._auto_submit_one(member_a, ctx["multi_id"], 1, stage_a)

    assert submission_id not in (None, "missed")
    # A's draft was the one consumed
    assert (
        _scalar(
            "SELECT payload -> 'flags' -> 0 ->> 'title' FROM app.submissions WHERE id = CAST(:s AS uuid)",
            {"s": submission_id},
        )
        == "Deadline report for the wrong row"
    )
    assert _pointer_position(ctx["event_a"], ctx["multi_id"]) == (2, "explain")
    assert _level_status(ctx["event_a"], ctx["multi_id"], 1) == "auto_submitted"
    assert _level_status(ctx["event_a"], ctx["multi_id"], 2) == "locked"

    assert _pointer_position(ctx["event_b"], ctx["multi_id"]) == (1, "explain")
    assert _level_status(ctx["event_b"], ctx["multi_id"], 1) == "in_progress"
    draft_b = _draft_row(ctx["event_b"], ctx["multi_id"], 1)
    assert draft_b is not None and draft_b["version"] == 1
    assert draft_b["payload"]["flags"][0]["title"] == "Isolation event B draft flag"
    assert (
        _scalar(
            "SELECT count(*) FROM app.submissions WHERE author_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid)",
            {"u": ctx["multi_id"], "e": ctx["event_b"]},
        )
        == 0
    )


def test_idempotency_key_replay_is_event_scoped(world, client):
    """0033: a client idempotency key reused across TWO events must never
    replay the other event's receipt — each event gets its own submission —
    while the same key within ONE event still replays that event's receipt
    (the contract 0001 provided, now per event). Pins PR-75 review F-5:
    the replay lookups and the unique key are (event_id, author_id,
    idempotency_key)."""
    ctx = world
    pc = flow_client(client, MULTI_EMAIL)
    key = f"idem-cross-{uuid.uuid4().hex[:12]}"

    # Event A is the live event (B is 'configured'): the participant
    # surfaces resolve to A.
    lock_repo(pc).raise_for_status()
    enter_workspace(pc, 1).raise_for_status()
    first = submit_empty(pc, 1, key)
    assert first.status_code == 202, first.text
    rows = _rows(
        "SELECT id, event_id, receipt_code FROM app.submissions "
        "WHERE author_id = CAST(:u AS uuid) AND idempotency_key = :k",
        {"u": ctx["multi_id"], "k": key},
    )
    assert len(rows) == 1 and str(rows[0]["event_id"]) == ctx["event_a"]

    # Flip the live event: B goes live, A drops to draft. The participant
    # surfaces now resolve to B.
    with app_session() as s:
        s.execute(text("UPDATE app.events SET status = 'draft' WHERE id = CAST(:e AS uuid)"), {"e": ctx["event_a"]})
        s.execute(text("UPDATE app.events SET status = 'live' WHERE id = CAST(:e AS uuid)"), {"e": ctx["event_b"]})
        flow.advance_pointer(s, ctx["event_b"], ctx["multi_id"], 1, "exec")
        flow.set_level_status(s, ctx["event_b"], ctx["multi_id"], 1, "in_progress")

    # B's submit path gates on REPO_NOT_LOCKED, and world() creates no
    # challenge version or repo option for B (only A, the seeded event, has
    # them) — provision a published version + option so the lead can lock.
    with app_session() as s:
        cv_b = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.challenge_versions (id, event_id, slug, title, version, status, published_at) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), :slug, 'DB-4 Idem Event B challenge', 1, 'published', now())"
            ),
            {"i": cv_b, "e": ctx["event_b"], "slug": f"db4-idem-{uuid.uuid4().hex[:8]}"},
        )
        s.execute(
            text(
                "INSERT INTO app.repo_options (id, event_id, option_key, label, description, challenge_version_id) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'A', 'DB-4 Idem option A', '', CAST(:cv AS uuid))"
            ),
            {"i": str(uuid.uuid4()), "e": ctx["event_b"], "cv": cv_b},
        )

    lock_repo(pc).raise_for_status()
    second = submit_empty(pc, 1, key)
    assert second.status_code == 202, second.text
    assert second.json().get("replay") is not True, "a cross-event key reuse must NOT replay event A's receipt"

    rows = _rows(
        "SELECT id, event_id, receipt_code FROM app.submissions "
        "WHERE author_id = CAST(:u AS uuid) AND idempotency_key = :k",
        {"u": ctx["multi_id"], "k": key},
    )
    assert len(rows) == 2, "each event must hold its own submission for the key"
    by_event = {str(r["event_id"]): r for r in rows}
    assert set(by_event) == {ctx["event_a"], ctx["event_b"]}
    assert by_event[ctx["event_a"]]["id"] != by_event[ctx["event_b"]]["id"]

    # Same key, same event: still a replay of THAT event's receipt.
    replay = submit_empty(pc, 1, key)
    assert replay.status_code == 202, replay.text
    body = replay.json()
    assert body.get("replay") is True
    assert body["receipt_code"] == by_event[ctx["event_b"]]["receipt_code"]
    rows = _rows(
        "SELECT count(*) AS n FROM app.submissions WHERE author_id = CAST(:u AS uuid) AND idempotency_key = :k",
        {"u": ctx["multi_id"], "k": key},
    )
    assert rows[0]["n"] == 2, "the same-event replay must not create a third row"


def test_recovery_in_event_a_leaves_event_b_pointer_unchanged(world, client):
    """Recovering a missed level in A resets only A's pointer/status."""
    ctx = world
    pc = flow_client(client, MULTI_EMAIL)
    with app_session() as s:
        flow.advance_pointer(s, ctx["event_a"], ctx["multi_id"], 1, "exec")
        flow.advance_pointer(s, ctx["event_b"], ctx["multi_id"], 1, "exec")
        flow.set_level_status(s, ctx["event_a"], ctx["multi_id"], 1, "missed")
        flow.set_level_status(s, ctx["event_b"], ctx["multi_id"], 1, "missed")

    recovered = pc.post("/v1/levels/1/recover")
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["status"] == "available"

    assert _pointer_position(ctx["event_a"], ctx["multi_id"]) == (1, "explain")
    assert _level_status(ctx["event_a"], ctx["multi_id"], 1) == "available"
    # B's pointer stays where the fixture left it; a user-global pointer
    # UPDATE would have dragged B back to (1, explain) and flipped B's status.
    assert _pointer_position(ctx["event_b"], ctx["multi_id"]) == (1, "exec")
    assert _level_status(ctx["event_b"], ctx["multi_id"], 1) == "missed"


def _foreign_tenant_world() -> dict:
    """Tenant B: a live event with one active level stage, a team whose sole
    member is a passworded participant, plus a passworded staff user with NO
    team membership (the foreign requester of the non-enumerating leg).

    SQL-level fixture per the module's convention: the participant API cannot
    express a second tenant, so tenant B's rows are inserted directly.
    """
    from app import security

    tenant_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    stage_id = str(uuid.uuid4())
    team_id = str(uuid.uuid4())
    participant_id = str(uuid.uuid4())
    staff_id = str(uuid.uuid4())
    participant_email = f"db4-foreign-{uuid.uuid4().hex[:10]}@example.com"
    staff_email = f"db4-foreign-staff-{uuid.uuid4().hex[:10]}@example.com"
    with admin_session() as s:
        s.execute(
            text("INSERT INTO app.tenants (id, name, slug) VALUES (CAST(:i AS uuid), :n, :slug)"),
            {"i": tenant_id, "n": "DB-4 foreign tenant", "slug": f"db4-foreign-{uuid.uuid4().hex[:10]}"},
        )
        s.execute(
            text(
                "INSERT INTO app.events (id, tenant_id, slug, name, status, timezone, config) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :slug, 'DB-4 Foreign Event', 'live', 'UTC', CAST(:cfg AS jsonb))"
            ),
            {"i": event_id, "t": tenant_id, "slug": f"db4-foreign-ev-{uuid.uuid4().hex[:10]}", "cfg": json.dumps({})},
        )
        s.execute(
            text(
                "INSERT INTO app.stages (id, event_id, name, kind, ordinal, status, starts_at, ends_at, config) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'DB-4 Foreign Level 1', 'level', 1, 'active', "
                "now() - interval '1 hour', now() + interval '2 hours', CAST(:cfg AS jsonb))"
            ),
            {"i": stage_id, "e": event_id, "cfg": json.dumps({})},
        )
        s.execute(
            text(
                "INSERT INTO app.teams (id, event_id, name, join_code) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'DB-4 Foreign Team', :c)"
            ),
            {"i": team_id, "e": event_id, "c": uuid.uuid4().hex[:10]},
        )
        s.execute(
            text(
                "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :e, 'DB-4 Foreign Participant', 'participant', :p)"
            ),
            {"i": participant_id, "t": tenant_id, "e": participant_email, "p": security.hash_password(FOREIGN_PW)},
        )
        s.execute(
            text(
                "INSERT INTO app.team_members (id, team_id, user_id, is_lead) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), CAST(:u AS uuid), true)"
            ),
            {"i": str(uuid.uuid4()), "t": team_id, "u": participant_id},
        )
        s.execute(
            text(
                "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :e, 'DB-4 Foreign Staff', 'reviewer', :p)"
            ),
            {"i": staff_id, "t": tenant_id, "e": staff_email, "p": security.hash_password(FOREIGN_PW)},
        )
    return {
        "tenant_id": tenant_id,
        "event_id": event_id,
        "stage_id": stage_id,
        "team_id": team_id,
        "participant_id": participant_id,
        "participant_email": participant_email,
        "staff_id": staff_id,
        "staff_email": staff_email,
    }


def _level_stage_ids(event_id: str) -> list[str]:
    return [
        str(row["id"])
        for row in _rows(
            "SELECT id FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind = 'level' ORDER BY ordinal",
            {"e": event_id},
        )
    ]


def test_foreign_tenant_requester_is_non_enumerating_on_db4_routes(world, client):
    """F-009: the DB-4 participant routes are tenant-scoped and non-enumerating.

    Leg 1: a participant from tenant B (with a live event and team of their own
    in tenant B) requests /v1/levels, /v1/progress and the level-1 draft GET/PUT;
    every route resolves the event from the CALLER's tenant and serves ONLY
    tenant B's own event, so no tenant-A identifier (stage id, roster, state)
    appears anywhere in the responses, and the draft row materializes only
    under tenant B's event.

    Leg 2: a tenant-B requester with NO team membership is byte-identical to an
    unknown user (the seeded reviewer, also membership-less) on the same four
    routes: same status, same code, message and details (401
    AUTH_SESSION_REVOKED since main's PR-71 F4 portal-membership gate fires
    before the route-level membership check; pre-merge this leg saw 403). The
    per-request request_id is the only field that differs by design. A foreign
    tenant holding a live event is therefore indistinguishable from a tenant
    holding nothing: nothing enumerates tenant A's event either way.

    Leg 3 (adversarial, review hardening): the foreign participant is ALSO
    hand-inserted into tenant-A's team (the cross-tenant membership no API
    path can produce, the exact F-026 shape) while their own tenant-B event
    is demoted to 'ready'. The tenant predicate in levels.py _member must
    still resolve inside the caller's tenant: without the predicate the
    live-DESC ordering would pick tenant-A's LIVE event and serve its
    stages - the mutation this leg exists to catch.
    """
    ctx = world
    foreign = _foreign_tenant_world()

    token = login(client, foreign["participant_email"], FOREIGN_PW)["access_token"]
    pc = TestClient(client.app)
    pc.headers.update({"Authorization": f"Bearer {token}"})
    if not pc.get("/v1/me").json().get("rules_accepted"):
        pc.post("/v1/me/acceptances", json={}).raise_for_status()

    a_stages = _level_stage_ids(ctx["event_a"])
    assert len(a_stages) == 4

    levels = pc.get("/v1/levels")
    assert levels.status_code == 200, levels.text
    assert [lvl["stage_id"] for lvl in levels.json()["levels"]] == [foreign["stage_id"]], (
        "the caller's own tenant event is the only event the routes may serve"
    )
    for stage_id in a_stages:
        assert stage_id not in levels.text, "a tenant-A stage id leaked into the response"

    progress = pc.get("/v1/progress")
    assert progress.status_code == 200, progress.text
    body = progress.json()
    assert [t["name"] for t in body["teammates"]] == ["DB-4 Foreign Participant"], (
        "the roster is tenant B's own one-member team, never tenant A's roster"
    )
    assert body["pointer"] == {"level_no": 1, "node": "explain"}
    for stage_id in a_stages:
        assert stage_id not in progress.text, "a tenant-A stage id leaked into the response"

    draft_get = pc.get("/v1/levels/1/draft")
    assert draft_get.status_code == 200, draft_get.text
    assert draft_get.json()["version"] == 0
    draft_put = pc.put("/v1/levels/1/draft", json={"payload": {"flags": []}})
    assert draft_put.status_code == 200, draft_put.text
    assert draft_put.json() == {"version": 1}
    assert (
        _scalar(
            "SELECT count(*) FROM app.level_drafts WHERE author_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid)",
            {"u": foreign["participant_id"], "e": foreign["event_id"]},
        )
        == 1
    )
    assert (
        _scalar(
            "SELECT count(*) FROM app.level_drafts WHERE author_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid)",
            {"u": foreign["participant_id"], "e": ctx["event_a"]},
        )
        == 0
    ), "no draft row may materialize under tenant A's event for the foreign participant"

    # Leg 3 (adversarial, review hardening): cross-tenant membership + own
    # event demoted to 'ready'. The tenant predicate keeps resolution (and
    # every served id) inside the caller's tenant; dropping the predicate
    # makes the LIVE tenant-A event win the live-DESC ordering and leak.
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.team_members (id, team_id, user_id, is_lead) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), CAST(:u AS uuid), false)"
            ),
            {"i": str(uuid.uuid4()), "t": ctx["team_a"], "u": foreign["participant_id"]},
        )
        s.execute(
            text("UPDATE app.events SET status = 'ready' WHERE id = CAST(:e AS uuid)"), {"e": foreign["event_id"]}
        )
    adversarial = pc.get("/v1/levels")
    assert adversarial.status_code == 200, adversarial.text
    assert [lvl["stage_id"] for lvl in adversarial.json()["levels"]] == [foreign["stage_id"]], (
        "the tenant predicate must keep resolution inside the caller's tenant even when a "
        "hand-inserted cross-tenant membership points at a live foreign event"
    )
    for stage_id in a_stages:
        assert stage_id not in adversarial.text, "a tenant-A stage id leaked via the cross-tenant membership"

    # the byte-identical leg: a foreign-tenant requester with no membership
    # looks exactly like an unknown user on the same routes
    fc = TestClient(client.app)
    fc.headers.update({"Authorization": f"Bearer {login(client, foreign['staff_email'], FOREIGN_PW)['access_token']}"})
    uc = TestClient(client.app)
    uc.headers.update({"Authorization": f"Bearer {login(client, 'reviewer1@example.com')['access_token']}"})

    routes = (
        ("GET", "/v1/levels", None),
        ("GET", "/v1/progress", None),
        ("GET", "/v1/levels/1/draft", None),
        ("PUT", "/v1/levels/1/draft", {"payload": {"flags": []}}),
    )
    # PR-71 review finding 4 (landed on main via PR #74): conftest's login
    # routes staff-role logins to the STAFF app, and the participant app's
    # get_principal now enforces token audience + role-portal membership, so a
    # staff token on the participant origin is refused with 401
    # AUTH_SESSION_REVOKED before the membership check could answer 403. The
    # non-enumeration property this leg pins is unchanged: foreign-tenant
    # staff and the seeded reviewer stay byte-identical.
    for method, path, payload in routes:
        r_foreign = fc.request(method, path, json=payload)
        r_unknown = uc.request(method, path, json=payload)
        assert r_foreign.status_code == r_unknown.status_code == 401, (path, r_foreign.text, r_unknown.text)
        f_err, u_err = r_foreign.json()["error"], r_unknown.json()["error"]
        assert f_err["code"] == u_err["code"] == "AUTH_SESSION_REVOKED", (path, f_err, u_err)
        for field in ("message", "details"):
            assert f_err[field] == u_err[field], (path, field)


def test_d2_member_resolution_prefers_the_newer_live_event(world, client):
    """F-013 (DECISIONS D-2): a user holding team memberships in TWO live
    events of one tenant deterministically resolves to the NEWER live event.

    This pins the levels.py _member site (the tenant-wide D-2 ordering
    ORDER BY (e.status = 'live') DESC, e.created_at DESC ...) through the API:
    with both events live and event B strictly newer by created_at, GET
    /v1/levels serves only B's stage ids and GET /v1/progress serves only
    B's roster, never the older live event's. The sibling site
    (auto_submit.scan_and_submit) scopes its member query to the stage's own
    event (t.event_id = the stage's event), so its ORDER BY is a same-event
    tie-break there; the tenant-wide resolution this test exercises is the
    _member site.
    """
    ctx = world
    # event B goes live: both events live, B strictly newer by created_at
    with app_session() as s:
        s.execute(text("UPDATE app.events SET status = 'live' WHERE id = CAST(:e AS uuid)"), {"e": ctx["event_b"]})

    a_stages = _level_stage_ids(ctx["event_a"])
    b_stages = _level_stage_ids(ctx["event_b"])
    assert len(a_stages) == 4 and len(b_stages) == 4

    pc = flow_client(client, MULTI_EMAIL)
    levels = pc.get("/v1/levels")
    assert levels.status_code == 200, levels.text
    assert [lvl["stage_id"] for lvl in levels.json()["levels"]] == b_stages, (
        "the D-2 resolution must serve the NEWER live event's stages"
    )
    for stage_id in a_stages:
        assert stage_id not in levels.text, "the older live event's stage leaked into the response"

    progress = pc.get("/v1/progress")
    assert progress.status_code == 200, progress.text
    body = progress.json()
    assert len(body["teammates"]) == 1, "B's one-member roster must be served, not A's four-member roster"
    assert body["pointer"] == {"level_no": 1, "node": "explain"}
    assert [lvl["level_no"] for lvl in body["levels"]] == [1, 2, 3, 4]


def test_deadline_auto_scan_fences_the_non_live_events_workspace(world):
    """PR #72 fix (R2-2): the workspace deadline auto-scan scopes the lead's
    membership resolution to the workspace's OWN event.

    Pre-fix behavior: scan_and_submit_fenced passed only the tenant to the
    fence, whose _member_context resolved tenant-wide D-2 (live-first). For a
    lead whose newest LIVE membership is in another event of the same tenant
    (the older event already closed), resolution picked the live event, the
    ws_pre mapping check failed, and the fence raised NOT_FOUND on every scan
    cycle forever — the older event's workspace was never fenced and the
    deadline promise for that path was broken.

    This test builds exactly that world: event A live (the seeded event), a
    second closed event B with a past-deadline open Level-3 workspace whose
    team lead holds memberships in BOTH events. The scan must fence B's
    workspace (exactly one submission, status advanced, the level marked
    auto_submitted), never the live event A's rows.
    """
    from app.workspace_submissions import scan_and_submit_fenced

    ctx = world
    workspace_id = str(uuid.uuid4())
    with app_session() as s:
        # a real challenge version for team B's repo choice
        cv = s.execute(text("SELECT id FROM app.challenge_versions LIMIT 1")).scalar_one()
        # event B: closed (the scan considers live|closed), newer created_at
        s.execute(
            text("UPDATE app.events SET status = 'closed' WHERE id = CAST(:e AS uuid)"),
            {"e": ctx["event_b"]},
        )
        # B's Level 3 stage: active with a past end (deadline passed)
        _set_stage(
            ctx["event_b"],
            3,
            status="'active'",
            starts_at="now() - interval '2 hours'",
            ends_at="now() - interval '1 minute'",
        )
        # team B's repo choice (the fence requires one: REPO_NOT_LOCKED)
        s.execute(
            text(
                "INSERT INTO app.team_repo_choices (id, event_id, team_id, option_key, challenge_version_id) "
                "VALUES (CAST(:id AS uuid), CAST(:e AS uuid), CAST(:t AS uuid), 'A', CAST(:cv AS uuid))"
            ),
            {"id": str(uuid.uuid4()), "e": ctx["event_b"], "t": ctx["team_b"], "cv": str(cv)},
        )
        # B's open Level 3 workspace with a past deadline
        s.execute(
            text(
                "INSERT INTO app.workspace_state (workspace_id, event_id, team_id, level_no, status, deadline) "
                "VALUES (CAST(:w AS uuid), CAST(:e AS uuid), CAST(:t AS uuid), 3, 'open', "
                "now() - interval '1 minute')"
            ),
            {"w": workspace_id, "e": ctx["event_b"], "t": ctx["team_b"]},
        )

    fenced = scan_and_submit_fenced()
    assert fenced == 1, (
        "the deadline auto-scan must fence the closed event's workspace; 0 means the "
        "D-2 live-first resolution picked the OTHER event and the fence failed NOT_FOUND forever"
    )

    with app_session() as s:
        ws = (
            s.execute(
                text("SELECT status, write_epoch FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
                {"w": workspace_id},
            )
            .mappings()
            .one()
        )
        assert ws["status"] == "materializing", "the fenced workspace must have advanced"
        assert int(ws["write_epoch"]) == 2
        sub = (
            s.execute(
                text(
                    "SELECT author_id, kind, trigger_kind, event_id, workspace_id FROM app.submissions "
                    "WHERE workspace_id = CAST(:w AS uuid)"
                ),
                {"w": workspace_id},
            )
            .mappings()
            .one()
        )
        assert str(sub["author_id"]) == ctx["multi_id"], "team B's lead authors the fence submission"
        assert sub["kind"] == "level_artifact" and sub["trigger_kind"] == "auto"
        assert str(sub["event_id"]) == ctx["event_b"], "the submission must be event-scoped to B"
        # the level outcome is recorded for B's member (pointer stays put: the
        # member is on Level 1; _close_team_level records without moving it)
        status_b = flow.get_level_status(s, ctx["event_b"], ctx["multi_id"], 3)
        assert status_b == "auto_submitted", f"expected auto_submitted, got {status_b}"
        # event A's rows stay untouched by B's fence: A's L3 stays locked
        # (never auto_submitted), and A's pointer still sits at Level 1
        status_a = flow.get_level_status(s, ctx["event_a"], ctx["multi_id"], 3)
        assert status_a == "locked", f"A's Level 3 must stay locked, got {status_a}"
        assert _pointer_position(ctx["event_a"], ctx["multi_id"]) == (1, "explain")

    # idempotent: the next scan finds the final submission and skips
    assert scan_and_submit_fenced() == 0
    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": workspace_id},
        ).scalar_one()
        assert n == 1, "exactly one final submission tree for the fenced workspace"


def test_draft_save_with_stale_version_maps_to_412_conflict(world, client):
    """F-012: a stale body.version on the same-event draft save is the
    deterministic 412 DRAFT_VERSION_CONFLICT, and the save with the correct
    version succeeds and returns version+1.

    One client, sequential saves: the two-tab serialization story pinned on
    its own (the server-side version compare under the FOR UPDATE lock in
    levels.py put_level_draft).
    """
    ctx = world
    pc = flow_client(client, MULTI_EMAIL)

    first = pc.put("/v1/levels/1/draft", json={"payload": {"flags": [{"title": "Two-tab draft flag"}]}})
    assert first.status_code == 200, first.text
    assert first.json() == {"version": 1}

    for stale_version in (0, 99):
        stale = pc.put(
            "/v1/levels/1/draft",
            json={
                "payload": {"flags": [{"title": "Two-tab draft flag, stale tab"}]},
                "version": stale_version,
            },
        )
        assert stale.status_code == 412, stale.text
        assert stale.json()["error"]["code"] == "DRAFT_VERSION_CONFLICT", stale.text

    fresh = pc.put(
        "/v1/levels/1/draft",
        json={"payload": {"flags": [{"title": "Two-tab draft flag, winning tab"}]}, "version": 1},
    )
    assert fresh.status_code == 200, fresh.text
    assert fresh.json() == {"version": 2}

    draft_a = _draft_row(ctx["event_a"], ctx["multi_id"], 1)
    assert draft_a is not None and draft_a["version"] == 2
    assert draft_a["payload"]["flags"][0]["title"] == "Two-tab draft flag, winning tab"


# --- review round 3 (2026-12-05) --------------------------------------------


def _report_body(**over):
    body = {
        "kind": "bug_report",
        "file_path": "http/routes/notes.js",
        "line_start": 44,
        "line_end": 46,
        "category": "data_handling",
        "title": "Delete uses author id as note id",
        "description": "The delete route passes note.author_id into a query that matches by note id, so the wrong note disappears.",
        "evidence": "DELETE /api/notes/2 removed note 1 for user id 1.",
    }
    body.update(over)
    return body


def _provision_classic_round_for_b(ctx) -> None:
    """Give event B a submittable classic round: a 'main' stage (active,
    open window), a published challenge version, one challenge file and a
    team_b assignment — the minimum POST /v1/submissions needs."""
    with app_session() as s:
        stage_b = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.stages (id, event_id, name, kind, ordinal, status, starts_at, ends_at, config) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'DB-4 B Main Challenge', 'main', 1, 'active', "
                "now() - interval '1 hour', now() + interval '2 hours', CAST(:c AS jsonb))"
            ),
            {"i": stage_b, "e": ctx["event_b"], "c": json.dumps({})},
        )
        cv_b = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.challenge_versions (id, event_id, slug, title, version, status, published_at) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), :slug, 'DB-4 B classic challenge', 1, 'published', now())"
            ),
            {"i": cv_b, "e": ctx["event_b"], "slug": f"db4-classic-{uuid.uuid4().hex[:8]}"},
        )
        s.execute(
            text(
                "INSERT INTO app.challenge_files (id, challenge_version_id, path, lang, content, sha256, size_bytes, line_count) "
                "VALUES (CAST(:i AS uuid), CAST(:cv AS uuid), 'http/routes/notes.js', 'js', "
                "'module.exports = {};', :sha, 21, 1)"
            ),
            {"i": str(uuid.uuid4()), "cv": cv_b, "sha": "0" * 64},
        )
        s.execute(
            text(
                "INSERT INTO app.assignments (id, event_id, stage_id, challenge_version_id, team_id) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), CAST(:st AS uuid), CAST(:cv AS uuid), CAST(:t AS uuid))"
            ),
            {"i": str(uuid.uuid4()), "e": ctx["event_b"], "st": stage_b, "cv": cv_b, "t": ctx["team_b"]},
        )


def test_general_submissions_route_idempotency_is_event_scoped(world, client):
    """Review round 3 (M1): the GENERAL POST /v1/submissions route honors the
    0033 event-scoped idempotency contract — a client key reused across two
    events yields ONE submission per event with each event's own receipt
    (never the other event's receipt, never a cross-event
    IDEMPOTENCY_CONFLICT), and the same key within one event still replays
    that event's receipt.

    The pre-fix lookup matched (author_id, idempotency_key) only: event B's
    request found event A's row first — with a same payload it replayed A's
    receipt as the answer to B's request; with a different payload it raised
    a bogus IDEMPOTENCY_CONFLICT. Both cross-event outcomes were wrong."""
    ctx = world
    # Advance event A's seeded main (classic) stage to active through the
    # admin controls (seal -> arm -> start), exactly like conftest's
    # participant_client does for the single-event suites: the general
    # submissions route serves the classic round, which is still 'draft'
    # after go_live().
    oc = organizer_client(client)
    with app_session() as s:
        main_stage = str(
            s.execute(
                text("SELECT id FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind = 'main'"),
                {"e": ctx["event_a"]},
            ).scalar_one()
        )
    for action in ("seal", "arm", "start"):
        oc.post(
            f"/v1/admin/stages/{main_stage}/control", json={"action": action, "reason": "test setup"}
        ).raise_for_status()

    pc = flow_client(client, MULTI_EMAIL)
    key = f"gen-idem-{uuid.uuid4().hex[:12]}"

    # Default resolution: A is the live event; A's classic round is now active.
    r_a = pc.post("/v1/submissions", json=_report_body(), headers={"Idempotency-Key": key})
    assert r_a.status_code == 202, r_a.text
    receipt_a = r_a.json()
    assert receipt_a["replay"] is not True

    # Flip the live event to B and give B a submittable classic round.
    with app_session() as s:
        s.execute(text("UPDATE app.events SET status = 'draft' WHERE id = CAST(:e AS uuid)"), {"e": ctx["event_a"]})
        s.execute(text("UPDATE app.events SET status = 'live' WHERE id = CAST(:e AS uuid)"), {"e": ctx["event_b"]})
    _provision_classic_round_for_b(ctx)

    # Same key, DIFFERENT payload (from A's), as B's FIRST submission: the
    # per-event key namespace is free in B, so B must receive its OWN fresh
    # submission — the pre-fix code found A's row first and answered this
    # with a bogus IDEMPOTENCY_CONFLICT born in another event.
    r_b = pc.post(
        "/v1/submissions",
        json=_report_body(title="A different report entirely"),
        headers={"Idempotency-Key": key},
    )
    assert r_b.status_code == 202, r_b.text
    receipt_b = r_b.json()
    assert receipt_b["replay"] is not True, "a cross-event key reuse must NOT replay event A's receipt"
    assert receipt_b["submission_id"] != receipt_a["submission_id"]
    assert receipt_b["receipt_code"] != receipt_a["receipt_code"]

    # Same key, A's ORIGINAL payload, in event B: now a REAL within-B
    # conflict (B's own row holds a different payload) — the conflict is
    # B's own business, never A's.
    r_conflict = pc.post("/v1/submissions", json=_report_body(), headers={"Idempotency-Key": key})
    assert r_conflict.status_code == 409, r_conflict.text
    assert r_conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Each event holds exactly its own row; A's row was never re-returned.
    rows = _rows(
        "SELECT event_id, receipt_code FROM app.submissions "
        "WHERE author_id = CAST(:u AS uuid) AND idempotency_key = :k",
        {"u": ctx["multi_id"], "k": key},
    )
    by_event = {str(r["event_id"]): r for r in rows}
    assert set(by_event) == {ctx["event_a"], ctx["event_b"]}
    assert by_event[ctx["event_a"]]["receipt_code"] == receipt_a["receipt_code"]
    assert by_event[ctx["event_b"]]["receipt_code"] == receipt_b["receipt_code"]

    # Same key, same event (B), same payload as B's own: still a replay of
    # THAT event's receipt.
    r_replay = pc.post(
        "/v1/submissions",
        json=_report_body(title="A different report entirely"),
        headers={"Idempotency-Key": key},
    )
    assert r_replay.status_code == 202, r_replay.text
    body = r_replay.json()
    assert body["replay"] is True
    assert body["receipt_code"] == by_event[ctx["event_b"]]["receipt_code"]


def test_explicit_active_event_selection_routes_participant_surfaces(world, client):
    """Review round 3 (M3): a multi-event account can EXPLICITLY select which
    event the API serves, with server-side membership + tenant validation.

    GET /v1/me/events lists both memberships with the active flag;
    POST /v1/me/events/{id}/activate routes /v1/me and /v1/levels to the
    selected event even when the deterministic fallback would pick the other
    live event; clearing the selection restores the fallback. Activating an
    event the caller has no membership in is refused."""
    ctx = world
    # Both events live, B strictly newer: the D-2 fallback serves B.
    with app_session() as s:
        s.execute(text("UPDATE app.events SET status = 'live' WHERE id = CAST(:e AS uuid)"), {"e": ctx["event_b"]})
    a_stages = _level_stage_ids(ctx["event_a"])
    b_stages = _level_stage_ids(ctx["event_b"])

    pc = flow_client(client, MULTI_EMAIL)

    listing = pc.get("/v1/me/events")
    assert listing.status_code == 200, listing.text
    events = listing.json()
    assert {e["event_id"] for e in events} == {ctx["event_a"], ctx["event_b"]}
    assert all(e["is_active"] is False for e in events), "no selection exists yet"
    assert {e["event_id"]: e["team_id"] for e in events}[ctx["event_a"]] == ctx["team_a"]

    # Fallback first: /v1/levels serves B (live + newer).
    assert [lvl["stage_id"] for lvl in pc.get("/v1/levels").json()["levels"]] == b_stages

    # Explicit selection: A wins even though B is live and newer.
    act = pc.post(f"/v1/me/events/{ctx['event_a']}/activate")
    assert act.status_code == 200, act.text
    assert act.json()["event_id"] == ctx["event_a"]

    listed = {e["event_id"]: e for e in pc.get("/v1/me/events").json()}
    assert listed[ctx["event_a"]]["is_active"] is True
    assert listed[ctx["event_b"]]["is_active"] is False

    me = pc.get("/v1/me").json()
    assert me["team"]["event_id"] == ctx["event_a"], "the explicit selection must override the live-first fallback"
    assert [lvl["stage_id"] for lvl in pc.get("/v1/levels").json()["levels"]] == a_stages

    # Selecting an event without a membership is refused, selection unchanged.
    bogus = pc.post(f"/v1/me/events/{uuid.uuid4()}/activate")
    assert bogus.status_code == 403, bogus.text
    assert pc.get("/v1/me").json()["team"]["event_id"] == ctx["event_a"]

    # Clearing restores the deterministic fallback (B, live + newer).
    cleared = pc.post("/v1/me/events/active/clear")
    assert cleared.status_code == 200, cleared.text
    assert [lvl["stage_id"] for lvl in pc.get("/v1/levels").json()["levels"]] == b_stages
    assert all(e["is_active"] is False for e in pc.get("/v1/me/events").json())

    # The selection is per user, server-side state (not a request parameter):
    # re-activating A then reading progress through the API follows A.
    pc.post(f"/v1/me/events/{ctx['event_a']}/activate").raise_for_status()
    progress = pc.get("/v1/progress").json()
    assert progress["teammates"], "A's roster (the seeded team) is served under the explicit selection"


def test_admin_repo_override_scopes_the_level_unlock_to_its_event(world, client):
    """Review round 3 (m3): an admin repo-lock override in event A unlocks
    ONLY event A's participant progress. The bulk participant-progress UPDATE
    keys on the team + event; a user holding memberships in events A and B
    must keep B's level locked when A is overridden."""
    ctx = world
    # Both levels start locked for the multi user in both events (the world
    # fixture asserts this on creation; assert here for the test's own contract).
    assert _level_status(ctx["event_a"], ctx["multi_id"], 1) == "locked"
    assert _level_status(ctx["event_b"], ctx["multi_id"], 1) == "locked"

    oc = organizer_client(client)
    r = oc.post(
        f"/v1/admin/teams/{ctx['team_a']}/repo-lock",
        json={"option_key": "A", "reason": "review round 3 m3: unlock event A only"},
    )
    assert r.status_code == 200, r.text

    # Event A unlocked; event B untouched.
    assert _level_status(ctx["event_a"], ctx["multi_id"], 1) == "available", "A's L1 must unlock"
    assert _level_status(ctx["event_b"], ctx["multi_id"], 1) == "locked", "B's L1 must stay locked"
