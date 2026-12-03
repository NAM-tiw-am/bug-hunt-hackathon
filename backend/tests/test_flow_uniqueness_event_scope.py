"""Regression tests for migration 0025: event-scoped flow uniqueness keys.

The 0003 keys (participant_pointers UNIQUE (user_id), participant_progress
UNIQUE (user_id, level_no), level_drafts UNIQUE (author_id, level_no)) made a
second event in the same database collide with the first event's flow rows:
app.team_members only enforces UNIQUE (team_id, user_id), so one account can
hold memberships in two events, and the second event's init inserts silently
no-opped against the first event's rows (or 500'd outright). Migration 0025
replaces the keys with (event_id, user/author, level_no) equivalents. These
tests guard the constraint set itself, the cross-event independence it buys,
the same-event uniqueness it keeps, the migration's re-runnability and
duplicate guard, and the draft upsert path that names the key.
"""

from __future__ import annotations

import threading
import uuid as uuid_lib
from pathlib import Path

import psycopg
import pytest
from conftest import PGPORT, TEST_DB
from sqlalchemy import text

PGADMIN_DSN = f"host=127.0.0.1 port={PGPORT} dbname={TEST_DB} user=pgadmin"

MIGRATION_SQL = (
    Path(__file__).resolve().parent.parent / "migrations" / "0025_event_scoped_flow_uniqueness.sql"
).read_text()

# 0003 constraint names that must be gone after migration 0025.
OLD_CONSTRAINTS = (
    "participant_pointers_user_id_key",
    "participant_progress_user_id_level_no_key",
    "level_drafts_author_id_level_no_key",
)

# 0025 constraint names that must exist, keyed by their table.
NEW_CONSTRAINTS = {
    "app.participant_pointers": "ux_participant_pointers_event_user",
    "app.participant_progress": "ux_participant_progress_event_user_level",
    "app.level_drafts": "ux_level_drafts_event_author_level",
}


def _seed_ids() -> dict:
    """The seeded event, its tenant and one seeded participant (Team Lambda lead)."""
    with psycopg.connect(PGADMIN_DSN) as conn:
        row = conn.execute(
            "SELECT (SELECT id FROM app.events ORDER BY created_at LIMIT 1) AS event_id, "
            "(SELECT tenant_id FROM app.events ORDER BY created_at LIMIT 1) AS tenant_id, "
            "(SELECT id FROM app.users WHERE email = 'p1.team1@example.com') AS user_id"
        ).fetchone()
        assert row is not None and all(v is not None for v in row), "seed data missing"
        return {"event_id": str(row[0]), "tenant_id": str(row[1]), "user_id": str(row[2])}


def _second_event(conn, tenant_id: str) -> str:
    """A second event in the same tenant (minimal row; defaults cover the rest)."""
    event_id = str(uuid_lib.uuid4())
    conn.execute(
        "INSERT INTO app.events (id, tenant_id, slug, name, status, timezone) "
        "VALUES (%s, %s, %s, 'Second Event (uniqueness regression test)', 'configured', 'Asia/Kolkata')",
        (event_id, tenant_id, f"second-event-{uuid_lib.uuid4().hex[:8]}"),
    )
    return event_id


def _clear_user_flow_rows(conn, user_id: str) -> None:
    """Remove the seed-initialized flow rows of one user for a clean slate.

    The seed runs init_participant_flow for every participant, so the seeded
    event already holds pointer/progress rows for the test user.
    """
    conn.execute("DELETE FROM app.level_drafts WHERE author_id = %s", (user_id,))
    conn.execute("DELETE FROM app.participant_progress WHERE user_id = %s", (user_id,))
    conn.execute("DELETE FROM app.participant_pointers WHERE user_id = %s", (user_id,))


def _insert_flow_rows(conn, event_id: str, user_id: str) -> None:
    """One pointer, one progress and one draft row for (event, user), level 1."""
    conn.execute(
        "INSERT INTO app.participant_pointers (id, user_id, event_id, level_no, node) "
        "VALUES (%s, %s, %s, 1, 'explain')",
        (str(uuid_lib.uuid4()), user_id, event_id),
    )
    conn.execute(
        "INSERT INTO app.participant_progress (id, user_id, event_id, level_no, status) "
        "VALUES (%s, %s, %s, 1, 'available')",
        (str(uuid_lib.uuid4()), user_id, event_id),
    )
    conn.execute(
        "INSERT INTO app.level_drafts (id, author_id, event_id, level_no, payload, version) "
        'VALUES (%s, %s, %s, 1, \'{"flags":["evt"]}\'::jsonb, 1)',
        (str(uuid_lib.uuid4()), user_id, event_id),
    )


def test_migration_0025_replaced_the_0003_uniqueness_keys(seeded_db):
    """The constraint set itself: old per-user keys gone, event-scoped keys present."""
    with psycopg.connect(PGADMIN_DSN) as conn:
        for conname in OLD_CONSTRAINTS:
            cur = conn.execute(
                "SELECT count(*) FROM pg_constraint WHERE conname = %s "
                "AND conrelid IN ('app.participant_pointers'::regclass, "
                "'app.participant_progress'::regclass, 'app.level_drafts'::regclass)",
                (conname,),
            )
            assert cur.fetchone()[0] == 0, f"stale 0003 constraint still present: {conname}"
        for table, conname in NEW_CONSTRAINTS.items():
            cur = conn.execute(
                "SELECT count(*) FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass",
                (conname, table),
            )
            assert cur.fetchone()[0] == 1, f"missing event-scoped constraint {conname} on {table}"
        # the replacement index keeps user-only pointer lookups (flow.get_pointer,
        # the FOR UPDATE lock paths) indexed after UNIQUE (user_id) disappeared
        cur = conn.execute("SELECT count(*) FROM pg_indexes WHERE indexname = 'ix_app_participant_pointers_user_id'")
        assert cur.fetchone()[0] == 1


def test_same_user_holds_independent_flow_rows_in_two_events(seeded_db):
    """The regression proper: one user, two events, both rows commit.

    Under the 0003 keys the second event's pointer/progress/draft inserts hit
    the per-user unique keys (or were silently swallowed by ON CONFLICT DO
    NOTHING), so the second event could not hold flow state for the same user.
    """
    ids = _seed_ids()
    with psycopg.connect(PGADMIN_DSN) as conn:
        _clear_user_flow_rows(conn, ids["user_id"])
        event_b = _second_event(conn, ids["tenant_id"])
        _insert_flow_rows(conn, ids["event_id"], ids["user_id"])
        _insert_flow_rows(conn, event_b, ids["user_id"])
        conn.commit()

        for table, id_col in (
            ("app.participant_pointers", "user_id"),
            ("app.participant_progress", "user_id"),
            ("app.level_drafts", "author_id"),
        ):
            rows = conn.execute(
                f"SELECT DISTINCT event_id::text FROM {table} WHERE {id_col} = %s AND level_no = 1",
                (ids["user_id"],),
            ).fetchall()
            assert {r[0] for r in rows} == {ids["event_id"], event_b}, (
                f"{table}: flow rows are not independent per event"
            )


def test_same_event_duplicates_are_still_rejected(seeded_db):
    """The new keys still enforce uniqueness inside one event, by constraint name."""
    ids = _seed_ids()
    cases = [
        (
            NEW_CONSTRAINTS["app.participant_pointers"],
            "INSERT INTO app.participant_pointers (id, user_id, event_id, level_no, node) "
            "VALUES (%s, %s, %s, 1, 'explain')",
        ),
        (
            NEW_CONSTRAINTS["app.participant_progress"],
            "INSERT INTO app.participant_progress (id, user_id, event_id, level_no, status) "
            "VALUES (%s, %s, %s, 1, 'locked')",
        ),
        (
            NEW_CONSTRAINTS["app.level_drafts"],
            "INSERT INTO app.level_drafts (id, author_id, event_id, level_no, payload) "
            "VALUES (%s, %s, %s, 1, '{}'::jsonb)",
        ),
    ]
    for conname, insert_sql in cases:
        with psycopg.connect(PGADMIN_DSN) as conn:
            _clear_user_flow_rows(conn, ids["user_id"])
            conn.commit()
            conn.execute(insert_sql, (str(uuid_lib.uuid4()), ids["user_id"], ids["event_id"]))
            with pytest.raises(psycopg.errors.UniqueViolation) as excinfo:
                conn.execute(insert_sql, (str(uuid_lib.uuid4()), ids["user_id"], ids["event_id"]))
            assert excinfo.value.diag.constraint_name == conname, (
                f"duplicate rejected by {excinfo.value.diag.constraint_name}, expected {conname}"
            )
            conn.rollback()


def test_migration_0025_is_rerunnable(seeded_db):
    """Re-running the file after it applied is a no-op, not an error.

    migrate.sh skips tracked files, but the guards (IF EXISTS drops,
    pg_constraint-guarded adds, IF NOT EXISTS index) must also hold on their
    own, e.g. for out-of-band replay tooling. Rolled back so nothing persists.
    """
    with psycopg.connect(PGADMIN_DSN) as conn:
        with conn.transaction():
            conn.execute(MIGRATION_SQL)
            conn.execute(MIGRATION_SQL)


def test_migration_0025_guard_refuses_to_run_over_duplicates(seeded_db):
    """The duplicate pre-check must fail loudly instead of hiding bad data
    (the 0004/0005 convention). Rolled back so the schema is left untouched."""
    ids = _seed_ids()
    with psycopg.connect(PGADMIN_DSN) as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            with conn.transaction():
                conn.execute("ALTER TABLE app.level_drafts DROP CONSTRAINT ux_level_drafts_event_author_level")
                conn.execute(
                    "INSERT INTO app.level_drafts (id, author_id, event_id, level_no, payload) "
                    "VALUES (%s, %s, %s, 1, '{}'::jsonb)",
                    (str(uuid_lib.uuid4()), ids["user_id"], ids["event_id"]),
                )
                conn.execute(
                    "INSERT INTO app.level_drafts (id, author_id, event_id, level_no, payload) "
                    "VALUES (%s, %s, %s, 1, '{}'::jsonb)",
                    (str(uuid_lib.uuid4()), ids["user_id"], ids["event_id"]),
                )
                conn.execute(MIGRATION_SQL)
        cur = conn.execute("SELECT count(*) FROM pg_constraint WHERE conname = 'ux_level_drafts_event_author_level'")
        assert cur.fetchone()[0] == 1, "rolled-back guard left the constraint dropped"
        cur = conn.execute("SELECT count(*) FROM app.level_drafts WHERE author_id = %s", (ids["user_id"],))
        assert cur.fetchone()[0] == 0, "rolled-back guard left duplicate rows behind"


def test_concurrent_first_draft_saves_commit_exactly_one_row(client):
    """The database arbitrates a concurrent first save: winners commit, the
    losers get the event-scoped unique violation, and exactly one row remains.

    This is the DB-level half of the REM-053 race contract: without the
    constraint, racing inserts could double-create the draft; under the old
    0003 key the same race also fired for a different event's row.
    """
    ids = _seed_ids()
    # Start from a clean slate: the seed creates no draft rows today, but this
    # test's contract (exactly one winner among its own 4 racing inserts) must
    # not depend on that staying true.
    with psycopg.connect(PGADMIN_DSN) as conn:
        _clear_user_flow_rows(conn, ids["user_id"])
        conn.commit()
    results: list = []

    def attempt() -> None:
        try:
            with psycopg.connect(PGADMIN_DSN) as conn:
                conn.execute(
                    "INSERT INTO app.level_drafts (id, author_id, event_id, level_no, payload, version) "
                    "VALUES (%s, %s, %s, 1, '{}'::jsonb, 1)",
                    (str(uuid_lib.uuid4()), ids["user_id"], ids["event_id"]),
                )
            results.append("ok")
        except psycopg.errors.UniqueViolation as exc:
            results.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 4
    oks = [r for r in results if r == "ok"]
    losers = [r for r in results if r != "ok"]
    assert len(oks) >= 1
    for exc in losers:
        assert exc.diag.constraint_name == NEW_CONSTRAINTS["app.level_drafts"], (
            f"loser rejected by {exc.diag.constraint_name}, expected the event-scoped key"
        )
    with psycopg.connect(PGADMIN_DSN) as conn:
        cur = conn.execute(
            "SELECT count(*) FROM app.level_drafts WHERE author_id = %s AND event_id = %s AND level_no = 1",
            (ids["user_id"], ids["event_id"]),
        )
        assert cur.fetchone()[0] == 1


def test_draft_upsert_survives_the_event_scoped_key_via_the_api(client):
    """The API upsert path matches the new key: two saves converge, one row.

    If the ON CONFLICT target in put_level_draft drifts from migration 0025's
    key, every first draft save 500s with 'no unique or exclusion constraint
    matching the ON CONFLICT specification'. This test fails on exactly that.
    """
    ids = _seed_ids()
    from flow_helpers import TEAM1, enter_workspace, flow_client, go_live, lock_repo

    go_live(client)
    pc = flow_client(client, TEAM1[0])

    lock_repo(pc).raise_for_status()
    enter_workspace(pc, 1).raise_for_status()

    r1 = pc.put("/v1/levels/1/draft", json={"payload": {"flags": ["A1"]}})
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"version": 1}

    # the fall-through path: the row exists, the save bumps the version
    r2 = pc.put("/v1/levels/1/draft", json={"payload": {"flags": ["A1", "A2"]}, "version": 1})
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"version": 2}

    from app.db import app_session

    with app_session() as s:
        rows = s.execute(
            text("SELECT version FROM app.level_drafts WHERE author_id = CAST(:u AS uuid) AND level_no = 1"),
            {"u": ids["user_id"]},
        ).all()
        assert len(rows) == 1 and int(rows[0][0]) == 2
