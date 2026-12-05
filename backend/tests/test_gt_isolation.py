"""Ground-truth isolation: the app_api runtime role must not read gt (AT-08, DAT-03).

Connects with the REAL per-role credentials (no test shortcuts) and asserts the
permission boundaries enforced by PostgreSQL itself (REM-002 Wave 3 matrix,
docs/implementation/REM-002/DB_ROLE_MATRIX.md):

- app_api (participant API): NO gt access at all.
- gt_author (staff authoring + in-process test GT identity): can read/write the
  five authoring tables, cannot DELETE/TRUNCATE/CREATE, cannot see
  gt_test_cases, cannot touch app tables.
- gt_reader (evaluator GT reads): SELECT only, only on the four evaluator
  tables; every write path and the hidden-test/revision tables are denied.
- gt_admin (legacy, frozen until the Wave 5 revocation): still provable.

The full per-role matrix (evaluator_app, admin_api, sequences, default
privileges) lives in tests/test_db_role_grants.py. The lazy-engine tests that
used to live here are superseded by the structural process-isolation tests in
tests/test_process_isolation.py (Wave 1): the gt engine is no longer lazily
constructible at all — it only exists behind app.db_gt.init_gt_engine in the
staff/evaluator/seed processes.
"""

from __future__ import annotations

import os
import sys

import psycopg
import pytest
from conftest import APP_URL, GT_URL, PGPORT, TEST_DB, participant_client

# Same DSNs as conftest (PGPORT-aware), in plain libpq form for psycopg.
APP_DSN = APP_URL.replace("+psycopg", "")
GT_DSN = GT_URL.replace("+psycopg", "")  # gt_author since Wave 3

# REM-002 Wave 3 role DSNs (local to this file: conftest only owns the app/gt/
# admin test-process identities; the probe roles are matrix concerns).
_GT_READER_DSN = f"postgresql://gt_reader:gt_reader_dev@127.0.0.1:{PGPORT}/{TEST_DB}"
_GT_ADMIN_DSN = f"postgresql://gt_admin:gt_admin_dev@127.0.0.1:{PGPORT}/{TEST_DB}"


def test_app_role_cannot_read_gt_bugs():
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT * FROM gt.gt_bugs")
            cur.fetchall()


def test_app_role_cannot_read_gt_flags():
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT code_hash FROM gt.gt_flags")
            cur.fetchall()


def test_app_role_cannot_write_gt():
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(
                "INSERT INTO gt.gt_aliases (id, bug_id, keyword, weight) VALUES (gen_random_uuid(), gen_random_uuid(), 'x', 1)"
            )


# --- gt_author: the staff authoring identity (Wave 3) ------------------------


@pytest.mark.parametrize(
    "table",
    ["gt_bugs", "gt_locations", "gt_aliases", "gt_flags", "gt_revisions"],
)
def test_gt_author_can_read_authoring_tables(_test_db, table):
    with psycopg.connect(GT_DSN) as conn, conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM gt.{table}")
        assert cur.fetchone()[0] >= 0  # permission granted; row count irrelevant


def test_gt_author_can_insert_and_rollback(_test_db):
    """The authoring INSERT path works under the gt_author identity (writes
    are rolled back: these probes prove the grants, not mutate the fixture).
    gt_bugs/gt_locations/gt_aliases mirror the add_bug handler's writes,
    gt_flags the add_flag handler, gt_revisions the seed's revision row."""
    with psycopg.connect(GT_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO gt.gt_bugs (id, challenge_version_id, code, title, severity, category, "
            "points, root_cause_group, explanation) "
            "SELECT gen_random_uuid(), challenge_version_id, 'PROBE-INSERT', 'probe', 'low', 'probe', 1, 'probe', 'probe' "
            "FROM gt.gt_bugs LIMIT 1"
        )
        cur.execute(
            "INSERT INTO gt.gt_locations (id, bug_id, file_path, line_start, line_end, is_primary) "
            "SELECT gen_random_uuid(), id, 'probe.js', 1, 2, false FROM gt.gt_bugs LIMIT 1"
        )
        cur.execute(
            "INSERT INTO gt.gt_aliases (id, bug_id, keyword, weight) "
            "SELECT gen_random_uuid(), id, 'probe', 1 FROM gt.gt_bugs LIMIT 1"
        )
        cur.execute(
            "INSERT INTO gt.gt_flags (id, challenge_version_id, flag_key, code_hash, points, max_awards) "
            "SELECT gen_random_uuid(), challenge_version_id, 'PROBE-FLAG', 'probe-hash', 1, 1 "
            "FROM gt.gt_flags LIMIT 1"
        )
        cur.execute(
            "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) "
            "SELECT gen_random_uuid(), challenge_version_id, 99, 'probe', '{}'::jsonb "
            "FROM gt.gt_bugs LIMIT 1"
        )
        conn.rollback()


def test_gt_author_can_update_authoring_rows(_test_db):
    with psycopg.connect(GT_DSN) as conn, conn.cursor() as cur:
        cur.execute("UPDATE gt.gt_bugs SET title = title WHERE false")
        assert cur.rowcount == 0
        conn.rollback()


@pytest.mark.parametrize(
    "table",
    ["gt_bugs", "gt_locations", "gt_aliases", "gt_flags", "gt_revisions"],
)
def test_gt_author_cannot_delete(_test_db, table):
    with psycopg.connect(GT_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(f"DELETE FROM gt.{table} WHERE false")


@pytest.mark.parametrize("stmt", ["TRUNCATE gt.gt_bugs", "CREATE TABLE gt.probe (id int)"])
def test_gt_author_cannot_truncate_or_create(_test_db, stmt):
    with psycopg.connect(GT_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


def test_gt_author_cannot_see_gt_test_cases(_test_db):
    with psycopg.connect(GT_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM gt.gt_test_cases")


def test_gt_author_has_no_app_privileges(_test_db):
    with psycopg.connect(GT_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM app.users")


# --- gt_reader: the evaluator's read-only GT identity (Wave 3) ---------------


@pytest.mark.parametrize("table", ["gt_bugs", "gt_aliases", "gt_locations", "gt_flags"])
def test_gt_reader_can_select_evaluator_tables(_test_db, table):
    with psycopg.connect(_GT_READER_DSN) as conn, conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM gt.{table}")
        assert cur.fetchone()[0] >= 0


@pytest.mark.parametrize(
    "write_sql",
    [
        "UPDATE gt.gt_bugs SET title = title WHERE false",
        "DELETE FROM gt.gt_bugs WHERE false",
        "INSERT INTO gt.gt_bugs (id, challenge_version_id, code, title, severity, category, points, root_cause_group, explanation) "
        "SELECT gen_random_uuid(), challenge_version_id, code, title, severity, category, points, root_cause_group, explanation "
        "FROM gt.gt_bugs WHERE false",
    ],
)
def test_gt_reader_cannot_write(_test_db, write_sql):
    # The connection context manager wraps the whole block in a transaction;
    # after the expected InsufficientPrivilege the connection is aborted, so
    # the old conn.rollback() line inside the raises-block was unreachable.
    with psycopg.connect(_GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(write_sql)


@pytest.mark.parametrize("table", ["gt_test_cases", "gt_revisions"])
def test_gt_reader_cannot_see_hidden_test_or_revision_tables(_test_db, table):
    with psycopg.connect(_GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(f"SELECT count(*) FROM gt.{table}")


@pytest.mark.parametrize("stmt", ["TRUNCATE gt.gt_bugs", "CREATE TABLE gt.probe (id int)"])
def test_gt_reader_cannot_truncate_or_create(_test_db, stmt):
    with psycopg.connect(_GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


def test_gt_reader_has_no_app_privileges(_test_db):
    with psycopg.connect(_GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM app.submissions")


# --- legacy gt_admin (frozen, revoked in Wave 5) -------------------------------


def test_gt_admin_role_can_read_gt(seeded_db):
    """The frozen legacy role still exists and can read gt (rollback safety
    until the Wave 5 revocation after every deployment migrated)."""
    with psycopg.connect(_GT_ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM gt.gt_bugs")
        assert cur.fetchone()[0] >= 10


def test_platform_never_serves_answer_key(client):
    pc = participant_client(client, "p1.team1@example.com")
    r = pc.get("/v1/assignments")
    files = r.json()["assignments"][0]["files"]
    names = [f["path"] for f in files]
    assert "ORGANIZER_ANSWER_KEY.md" not in names
    assert all(not n.startswith("ORGANIZER") for n in names)


def test_prerelease_submission_status_masked(client):
    pc = participant_client(client, "p1.team1@example.com")
    st = pc.get("/v1/state").json()
    stage_id = st["round"]["id"]
    cv_id = pc.get("/v1/assignments").json()["assignments"][0]["challenge_id"]
    # REM-002 Wave 3: the GT DSN is now gt_author (no app privileges at all),
    # so the direct submission inserts use the app DSN — app_api holds exactly
    # the INSERT this setup needs; the probe is about masking, not privileges.
    with psycopg.connect(APP_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, "
            "author_id, kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at, feedback_released) "
            "SELECT gen_random_uuid(), u.tenant_id, t.event_id, CAST(%s AS uuid), CAST(%s AS uuid), tm.team_id, "
            "u.id, 'bug_report', 'mask-test-1', '{}'::jsonb, 'h1', 'rejected_auto', 'RCPT-1', 'mask-test', now(), false "
            "FROM app.users u "
            "JOIN app.team_members tm ON tm.user_id = u.id "
            "JOIN app.teams t ON t.id = tm.team_id "
            "WHERE u.email = 'p1.team1@example.com'",
            (stage_id, cv_id),
        )
        cur.execute(
            "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, "
            "author_id, kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at, feedback_released) "
            "SELECT gen_random_uuid(), u.tenant_id, t.event_id, CAST(%s AS uuid), CAST(%s AS uuid), tm.team_id, "
            "u.id, 'bug_report', 'mask-test-2', '{}'::jsonb, 'h2', 'duplicate', 'RCPT-2', 'mask-test', now(), false "
            "FROM app.users u "
            "JOIN app.team_members tm ON tm.user_id = u.id "
            "JOIN app.teams t ON t.id = tm.team_id "
            "WHERE u.email = 'p1.team1@example.com'",
            (stage_id, cv_id),
        )
        conn.commit()
    subs = pc.get("/v1/submissions").json()["submissions"]
    by_receipt = {s["receipt_code"]: s for s in subs}
    assert by_receipt["RCPT-1"]["status"] == "received"
    assert by_receipt["RCPT-2"]["status"] == "received"


def _run_isolated(code: str):
    """Run a snippet in a fresh interpreter (no test-order gt materialization)."""
    import subprocess

    # REM-002: the snippet imports the participant app, so the child env must
    # be GT-free exactly like a real participant process (fail-closed startup
    # would otherwise reject the boot for reasons unrelated to the assertion).
    # REM-002 review L-11: the scrub uses the PRODUCTION token-boundary
    # matcher (config.is_forbidden_participant_env) instead of the old blunt
    # "GT" substring filter, so the child keeps innocent variables (PGTZ,
    # TARGET, ...) and the rule can never drift from the real startup check.
    from app.config import is_forbidden_participant_env
    from conftest import BACKEND

    env = {k: v for k, v in os.environ.items() if not is_forbidden_participant_env(k)}
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
    )


def test_participant_app_import_excludes_gt_module():
    """REM-002 Wave 1: importing the participant app never loads app.db_gt."""
    code = (
        "import sys; import app.participant_app; "
        "assert 'app.db_gt' not in sys.modules, 'participant process imported app.db_gt'; "
        "print('ok')"
    )
    result = _run_isolated(code)
    assert result.returncode == 0, result.stderr


def test_health_probe_reports_gt_ownership_without_gt_module():
    """REM-002 Wave 1: the participant health probe reports gt ownership and
    never materializes gt access (the engine no longer exists in this process
    model at all — app.db_gt must not even be imported)."""
    code = (
        "import sys; from app.db import health_probe; p = health_probe(); "
        "assert 'app.db_gt' not in sys.modules, 'health probe imported the gt module'; "
        "assert p['database_gt'] == 'owned-by-evaluator', p; "
        "print('ok')"
    )
    result = _run_isolated(code)
    assert result.returncode == 0, result.stderr


def test_database_timeouts_are_applied_to_connections():
    """F-D-03: statement/lock/idle timeouts must reach the server."""
    from app.db import app_engine
    from sqlalchemy import text

    with app_engine.connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar_one() == "30s"
        assert conn.execute(text("SHOW lock_timeout")).scalar_one() == "10s"
        assert conn.execute(text("SHOW idle_in_transaction_session_timeout")).scalar_one() in ("60s", "1min")
