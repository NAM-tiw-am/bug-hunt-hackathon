"""Seed/reset and grant safety: F-D-06/07 (DB-5).

The behaviors guarded here, each enforced by PostgreSQL itself or by seed.py:

- the app_api runtime role holds DML only on schema app: no TRUNCATE (which
  would bypass the append-only row-level guards, since row triggers do not
  fire for TRUNCATE), no REFERENCES, no TRIGGER. Grants live in
  scripts/dev_db.sh and its CI mirror scripts/ci_bootstrap_db.sh.
- the audit chain is append-only for every runtime role (INSERT/SELECT only),
  so seed.py --reset clears audit.entries on the privileged owner connection
  instead.
- the score ledger rejects UPDATE/DELETE (0002 row trigger) and TRUNCATE
  (0023 statement trigger) even for privileged roles; the only bypass
  (session_replication_role = replica) is a superuser-only parameter.
- seed.py refuses production-looking targets for both seeding and --reset,
  and --reset runs its TRUNCATEs on the privileged connection, clearing
  audit.entries and restarting its seq counter.

Role-level tests connect with the REAL credentials (no test shortcuts), the
same pattern as tests/test_gt_isolation.py. Every test that touches the
database takes ``_test_db`` so the session bootstrap (scripts/dev_db.sh with
the tightened grant block) always precedes them, regardless of collection
order.
"""

from __future__ import annotations

import psycopg
import pytest
from conftest import ADMIN_URL, APP_URL, GT_URL, PGPORT, TEST_DB

# Same DSNs as conftest (PGPORT-aware), in plain libpq form for psycopg.
APP_DSN = APP_URL.replace("+psycopg", "")
GT_DSN = GT_URL.replace("+psycopg", "")
ADMIN_DSN = ADMIN_URL.replace("+psycopg", "")
# REM-002 Wave 3: conftest's GT_URL is the gt_author authoring identity now,
# but the truncate-guard probe below is explicitly about the FROZEN legacy
# gt_admin role (it still holds the TRUNCATE grant for scheduler-family
# compatibility until the Wave 5 revocation), so it connects as gt_admin.
GT_ADMIN_DSN = f"postgresql://gt_admin:gt_admin_dev@127.0.0.1:{PGPORT}/{TEST_DB}"

APP_API_DML = ("SELECT", "INSERT", "UPDATE", "DELETE")

# PR #71 review finding 2 (P1): the authorization-sensitive tables where the
# participant runtime role (app_api) is deliberately NARROWER than the general
# DML quartet. The narrowing lives in scripts/dev_db.sh + scripts/
# ci_bootstrap_db.sh (REVOKE after the general grant, re-runnable) and is
# asserted behaviorally in tests/test_db_role_grants.py; this file keeps the
# catalog view. app.users UPDATE survives only on the password_hash column
# (a column-level grant is invisible to role_table_grants by design).
APP_API_NARROWED_TABLE_PRIVS = {
    "users": {"SELECT"},
    "sessions": {"SELECT", "INSERT", "UPDATE"},
    "refresh_tokens": {"SELECT", "INSERT", "UPDATE"},
    "feature_flags": {"SELECT"},
    "schema_migrations": {"SELECT"},
}


# --- grants: the runtime role holds DML only (F-D-06/07) ----------------------


def test_app_api_grants_are_dml_only_on_every_app_table(_test_db):
    """No TRUNCATE/REFERENCES/TRIGGER anywhere in schema app for app_api, and
    every app table carries the DML quartet so normal operation works — except
    the authorization-sensitive tables narrowed by PR #71 review finding 2:
    app.users backs authorization (a participant-process role flip must die at
    the privilege layer, not only at the JWT layer), sessions/refresh_tokens
    are never DELETEd by the participant code, and runtime flags plus the
    migration ledger are read-only for the runtime role."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'app' AND table_type = 'BASE TABLE'"
        )
        table_count = cur.fetchone()[0]
        assert table_count > 0
        cur.execute(
            "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = 'app_api' AND table_schema = 'app'"
        )
        grants: dict[str, set[str]] = {}
        for table, priv in cur.fetchall():
            grants.setdefault(table, set()).add(priv)
        # every app table appears (a table without any grant would be missing)
        assert len(grants) == table_count
        quartet = set(APP_API_DML)
        for table, privs in grants.items():
            expected = APP_API_NARROWED_TABLE_PRIVS.get(table, quartet)
            assert privs == expected, (table, sorted(privs), sorted(expected))


def test_app_api_holds_no_sequence_grants_beyond_usage_select_update(_test_db):
    """ALL on sequences means exactly USAGE/SELECT/UPDATE; the app schema has no
    sequences today, so the grant set must be empty rather than ALL-flavored."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM information_schema.sequences WHERE sequence_schema = 'app'")
        seq_count = cur.fetchone()[0]
        cur.execute(
            "SELECT DISTINCT privilege_type FROM information_schema.role_usage_grants "
            "WHERE grantee = 'app_api' AND object_schema = 'app'"
        )
        granted = {row[0] for row in cur.fetchall()}
        allowed = {"USAGE", "SELECT", "UPDATE"}
        assert granted <= allowed
        if seq_count > 0:
            assert granted == allowed


@pytest.mark.parametrize(
    "table",
    ["score_ledger_entries", "workspace_receipts", "workspace_revisions", "execution_jobs"],
)
def test_app_role_cannot_truncate_append_only_tables(table, _test_db):
    """TRUNCATE would bypass the row-level append-only guards (row triggers do
    not fire for TRUNCATE), so app_api must not hold it on any protected table."""
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(f"TRUNCATE app.{table}")


def test_app_role_cannot_truncate_any_app_table(_test_db):
    """Whole-schema sweep: every table in schema app refuses TRUNCATE for the
    runtime role, so the guarantee cannot regress on one table alone."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'app' AND table_type = 'BASE TABLE' ORDER BY table_name"
        )
        tables = [row[0] for row in cur.fetchall()]
    assert len(tables) > 0
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        for table in tables:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute(f"TRUNCATE app.{table}")
            conn.rollback()  # the failed statement aborted the transaction


def test_app_role_cannot_delete_audit_entries(_test_db):
    """The audit chain is append-only for runtime roles: INSERT/SELECT only."""
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("DELETE FROM audit.entries")


# --- ledger guards: row-level (0002) and statement-level (0023) ---------------


def _insert_ledger_row(cur) -> str:
    """Insert one minimal ledger row as app_api (INSERT is a granted privilege)."""
    cur.execute(
        "INSERT INTO app.score_ledger_entries "
        "(id, tenant_id, event_id, stage_id, team_id, component, kind, points, reason_code) "
        "SELECT gen_random_uuid(), e.tenant_id, e.id, s.id, t.id, 'manual', 'award', 5, 'MANUAL' "
        "FROM app.events e JOIN app.stages s ON s.event_id = e.id "
        "JOIN app.teams t ON t.event_id = e.id LIMIT 1 RETURNING id::text"
    )
    return cur.fetchone()[0]


def test_ledger_row_level_trigger_still_rejects_update_and_delete(seeded_db):
    """0002: even with UPDATE/DELETE granted, the row trigger rejects mutations;
    corrections must be reversal entries, never in-place edits."""
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        entry_id = _insert_ledger_row(cur)
        conn.commit()
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            cur.execute("UPDATE app.score_ledger_entries SET points = 0 WHERE id = %s", (entry_id,))
        conn.rollback()  # the failed statement aborted the transaction
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            cur.execute("DELETE FROM app.score_ledger_entries WHERE id = %s", (entry_id,))
        conn.rollback()


def test_truncate_guard_blocks_privileged_non_superuser_roles(_test_db):
    """0023: gt_admin still holds the TRUNCATE grant (kept for scheduler-family
    compatibility), but the statement-level trigger rejects the statement - and
    the bypass parameter is superuser-only, so the role cannot escape it."""
    with psycopg.connect(GT_ADMIN_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SET session_replication_role = replica")
        conn.rollback()  # the failed SET aborted the transaction
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            cur.execute("TRUNCATE app.score_ledger_entries")


def test_truncate_guard_blocks_even_the_table_owner(_test_db):
    """0023 holds for pgadmin too: a superuser must use the explicit, documented
    bypass (as the privileged reset does) rather than silently wiping the ledger."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            cur.execute("TRUNCATE app.score_ledger_entries")


def test_privileged_bypass_truncates_ledger_and_is_transaction_scoped(seeded_db):
    """The one documented bypass works for the owner and does not outlive its
    transaction: SET LOCAL reverts at commit, so afterwards the guard blocks
    again."""
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        _insert_ledger_row(cur)
        conn.commit()
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL session_replication_role = replica")
        cur.execute("TRUNCATE app.score_ledger_entries RESTART IDENTITY")
        cur.execute("SELECT count(*) FROM app.score_ledger_entries")
        assert cur.fetchone()[0] == 0
        conn.commit()  # SET LOCAL reverts here
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
            cur.execute("TRUNCATE app.score_ledger_entries")
    # leave a fully re-provisioned database for the tests that follow
    from seed import main as seed_main

    seed_main(reset=True)


# --- seed reset: privileged connection, audit cleanup, guards ------------------


def test_seed_reset_clears_audit_entries_and_restarts_seq(seeded_db):
    """F-D-06/07 (DB-5): --reset clears the append-only audit.entries (never
    cleared before, so stale rows could break audit_verify) and restarts
    entries_seq (a standalone sequence, reset explicitly)."""
    from app.audit import audit_write
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        audit_write(
            s,
            actor_id=None,
            actor_role="system",
            action="test.pre_reset",
            entity_type="test",
            entity_id=None,
            request_id="test",
            details=None,
        )
    from seed import main as seed_main

    seed_main(reset=True)
    with app_session() as s:
        rows = s.execute(
            text("SELECT count(*), min(seq), max(seq), string_agg(DISTINCT action, ',') FROM audit.entries")
        ).one()
        assert rows[0] == 1
        assert rows[1] == 1 and rows[2] == 1
        assert rows[3] == "seed.completed"
        from app.audit import audit_verify

        assert audit_verify(s)["intact"] is True


def test_seed_reset_runs_truncates_on_privileged_connection(seeded_db):
    """The reset must succeed with TRUNCATE stripped from app_api: it proves the
    TRUNCATEs run on the owner connection and the ledger guard bypass is wired
    (a run on the runtime role would fail with InsufficientPrivilege)."""
    from app.db import app_session
    from seed import main as seed_main
    from sqlalchemy import text

    seed_main(reset=True)
    with app_session() as s:
        assert s.execute(text("SELECT count(*) FROM app.score_ledger_entries")).scalar_one() == 0
        assert s.execute(text("SELECT count(*) FROM app.events")).scalar_one() == 1
        assert s.execute(text("SELECT count(*) FROM app.workspace_receipts")).scalar_one() == 0


# --- target guards: refuse production-looking targets --------------------------


def _set_seed_target(monkeypatch, db_name: str, environment: str = "development") -> None:
    from seed import settings as seed_settings

    monkeypatch.setattr(
        seed_settings,
        "database_url_app",
        f"postgresql+psycopg://app_api:pw@127.0.0.1:5434/{db_name}",
    )
    monkeypatch.setattr(seed_settings, "environment", environment)


@pytest.mark.parametrize("db_name", ["bughunt", "bughunt_test", "bughunt_dev", "scratch_pad", "anything_test"])
def test_dev_looking_names_are_allowed(monkeypatch, db_name):
    import seed

    _set_seed_target(monkeypatch, db_name)
    monkeypatch.delenv("ALLOW_DEV_RESET", raising=False)
    monkeypatch.delenv("ALLOW_DEV_SEED", raising=False)
    assert seed._is_dev_reset_target() is True
    assert seed._is_dev_seed_target() is True


def test_prod_looking_db_name_is_refused_without_override(monkeypatch):
    import seed

    _set_seed_target(monkeypatch, "bughunt_prod")
    monkeypatch.delenv("ALLOW_DEV_RESET", raising=False)
    monkeypatch.delenv("ALLOW_DEV_SEED", raising=False)
    assert seed._is_dev_reset_target() is False
    assert seed._is_dev_seed_target() is False
    with pytest.raises(SystemExit, match="refusing to reset"):
        seed.main(reset=True)
    with pytest.raises(SystemExit, match="refusing to seed"):
        seed.main(reset=False)


def test_allow_dev_reset_allows_odd_name_for_reset_and_seed(monkeypatch):
    import seed

    _set_seed_target(monkeypatch, "bughunt_prod")
    monkeypatch.setenv("ALLOW_DEV_RESET", "1")
    monkeypatch.delenv("ALLOW_DEV_SEED", raising=False)
    # a reset implies a seed (it re-seeds after clearing), so one flag suffices
    assert seed._is_dev_reset_target() is True
    assert seed._is_dev_seed_target() is True


def test_allow_dev_seed_allows_seed_but_not_reset(monkeypatch):
    import seed

    _set_seed_target(monkeypatch, "bughunt_prod")
    monkeypatch.setenv("ALLOW_DEV_SEED", "1")
    monkeypatch.delenv("ALLOW_DEV_RESET", raising=False)
    assert seed._is_dev_reset_target() is False
    assert seed._is_dev_seed_target() is True
    with pytest.raises(SystemExit, match="refusing to reset"):
        seed.main(reset=True)


def test_production_environment_is_a_hard_stop(monkeypatch):
    """A production ENVIRONMENT cannot be overridden by the ALLOW_DEV_* flags:
    demo credentials must never reach a real deployment."""
    import seed

    _set_seed_target(monkeypatch, "bughunt", environment="production")
    monkeypatch.setenv("ALLOW_DEV_RESET", "1")
    monkeypatch.setenv("ALLOW_DEV_SEED", "1")
    assert seed._is_dev_reset_target() is False
    assert seed._is_dev_seed_target() is False
    with pytest.raises(SystemExit, match="refusing to reset"):
        seed.main(reset=True)
    with pytest.raises(SystemExit, match="refusing to seed"):
        seed.main(reset=False)
