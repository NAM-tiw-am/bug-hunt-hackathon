"""Per-role PostgreSQL grant matrix tests (REM-002 Wave 3).

Asserts the SHIPPED grant SQL from scripts/dev_db.sh + scripts/ci_bootstrap_db.sh
(byte-identical blocks; the single source of truth, never the migrations) against
docs/implementation/REM-002/DB_ROLE_MATRIX.md, with REAL psycopg connections per
role — no test shortcuts, the privilege boundary is enforced by PostgreSQL itself
(spec section 9, "Runtime migration tests inspect grants and default privileges;
unit tests alone are insufficient").

Roles under test (W3 identities):

- ``app_api``         participant API: the general DML quartet on schema app,
                   narrowed on the authorization-sensitive tables (PR #71
                   review finding 2, P1: users is UPDATE-password_hash-only,
                   sessions/refresh_tokens lose DELETE, feature_flags and
                   schema_migrations are SELECT-only). Probes below.
- ``admin_api``    staff API app side: full DML quartet on app (the mirror of
                   the pre-narrowing app_api grant; the staff process
                   legitimately manages roles, password resets and session
                   revocation) + audit writer, NO gt privileges at all.
- ``evaluator_app`` evaluator worker app side: SELECT on every app table;
                   INSERT/UPDATE exactly on the traced worker write set
                   (handlers + job queue + leader cycle); DELETE exactly on
                   app.award_claims (REM-011 reversal); audit writer.
- ``gt_reader``    evaluator GT side: SELECT on gt_bugs/gt_aliases/gt_locations/
                   gt_flags ONLY; everything else denied.
- ``gt_author``    staff GT authoring: SELECT/INSERT/UPDATE on the five authoring
                   tables; DELETE/TRUNCATE/CREATE denied; no app access; audit writer.

These tests require a prepared PostgreSQL (the CI shards' service containers,
or the local scripts/dev_db.sh cluster). Without a reachable database the whole
module SKIPS cleanly so DB-less sandboxes stay green — in CI the bootstrap step
always provides the database, so a skip there would itself be a red flag worth
investigating.

The app_api quartet-on-every-table matrix (with the same narrowed exception
set) stays asserted by tests/test_seed_reset_safety.py; the app_api/gt
denials and the gt_author/gt_reader behavioral probes also live in
tests/test_gt_isolation.py (the two files are kept consistent).
"""

from __future__ import annotations

import psycopg
import pytest
from conftest import ADMIN_URL, PGPORT, TEST_DB

# --- DSNs (PGPORT-aware, plain libpq form; same conventions as conftest) ------

ADMIN_DSN = ADMIN_URL.replace("+psycopg", "")
ADMIN_API_DSN = f"postgresql://admin_api:admin_api_dev@127.0.0.1:{PGPORT}/{TEST_DB}"
EVALUATOR_APP_DSN = f"postgresql://evaluator_app:evaluator_app_dev@127.0.0.1:{PGPORT}/{TEST_DB}"
GT_READER_DSN = f"postgresql://gt_reader:gt_reader_dev@127.0.0.1:{PGPORT}/{TEST_DB}"
GT_AUTHOR_DSN = f"postgresql://gt_author:gt_author_dev@127.0.0.1:{PGPORT}/{TEST_DB}"

# --- the shipped evaluator_app write set (mirrors the grant block exactly) ----
# INSERT+UPDATE: mutable worker state (queue, submissions, artifacts, execution).
EVALUATOR_INSERT_UPDATE = {
    "submissions",
    "review_items",
    "submission_scores",
    "jobs",
    "outbox_events",
    "participant_pointers",
    "participant_progress",
    "artifact_manifests",
    "execution_jobs",
    "execution_leases",
    "execution_capacity_state",
    "submission_artifacts",
}
# INSERT-only: append-only tables (row triggers or design forbid UPDATE; the
# evaluator only appends - corrections are reversal rows).
EVALUATOR_INSERT_ONLY = {
    "score_ledger_entries",
    "award_claims",
    "submission_flag_results",
    "leaderboard_snapshots",
    "artifact_objects",
    "artifact_materializations",
    "execution_results",
    "execution_provenance",
    "execution_job_events",
    "execution_output_index",
    "judging_passes",
    "judging_verdicts",
}
# UPDATE-only: no worker INSERT path exists for these (participant/staff
# routes own the inserts); stages/teams need UPDATE for the SELECT ... FOR
# UPDATE row locks. submission_artifacts is INSERT+UPDATE (W23-R1-a B1 /
# W23-R1-b M1): the L3/L4 auto-submit leader path INSERTs it
# (worker.py:156 -> auto_submit.py:157 -> level_submissions.py — the shared
# domain module extracted in REM-002 Wave 1, unified with PR #67's
# app.level_submissions naming at the #71/#67 merge).
# execution_sessions: UPDATE only (W23-R2-a B1 — destroy_sessions_for_
# workspace in the leader cycle); INSERT stays denied (HTTP-route admissions,
# canary-probed below).
EVALUATOR_UPDATE_ONLY = {
    "workspace_state",
    "stages",
    "teams",
    "advisory_jobs",
    "advisory_budget",
    "execution_sessions",
}
# DELETE: exactly one traced statement - the REM-011 award-claim release.
EVALUATOR_DELETE_ONLY = {"award_claims"}

EVALUATOR_INSERT_SET = EVALUATOR_INSERT_UPDATE | EVALUATOR_INSERT_ONLY
EVALUATOR_UPDATE_SET = EVALUATOR_INSERT_UPDATE | EVALUATOR_UPDATE_ONLY

GT_READER_TABLES = {"gt_bugs", "gt_aliases", "gt_locations", "gt_flags"}
GT_AUTHOR_TABLES = {"gt_bugs", "gt_locations", "gt_aliases", "gt_flags", "gt_revisions"}

# --- app_api: the narrowed authorization surface (PR #71 finding 2, P1) --------
# The PUBLIC participant API process runs as app_api, so the general DML
# quartet it holds on schema app must be narrowed on the tables backing
# authorization. Map: table -> the table-level privilege set app_api must
# hold after the bootstrap narrowing (information_schema.role_table_grants
# shows table-level grants only; the users column grant is asserted separately
# via column_privileges and the behavioral probes below).
APP_API_DSN = f"postgresql://app_api:app_api_dev@127.0.0.1:{PGPORT}/{TEST_DB}"
APP_API_NARROWED_TABLE_PRIVILEGES = {
    # UPDATE survives ONLY on the password_hash column (first-password claim,
    # routers/auth.py login); role/token_version/email/name/tenant_id/... stay
    # unwritable, so the SQL-injection role flip of PR #71 finding 2 dies at
    # the privilege layer instead of relying on the JWT checks alone.
    "users": {"SELECT"},
    # Login/refresh/logout/eviction/step-up INSERT/UPDATE sessions; revocation
    # is UPDATE revoked_at, the participant code never DELETEs a session.
    "sessions": {"SELECT", "INSERT", "UPDATE"},
    # Rotation and family revocation INSERT/UPDATE refresh_tokens; retiring a
    # token is UPDATE status, rotation never deletes.
    "refresh_tokens": {"SELECT", "INSERT", "UPDATE"},
    # Runtime flags are admin-plane writes (routers/admin.py ops flags); the
    # participant process only reads them per request (app/feature_flags.py).
    "feature_flags": {"SELECT"},
    # scripts/migrate.sh (pgadmin) is the sole writer; the runtime only probes
    # the table in readyz (http_stack.py).
    "schema_migrations": {"SELECT"},
}


def _database_available() -> bool:
    try:
        with psycopg.connect(ADMIN_DSN, connect_timeout=3):
            return True
    except Exception:  # noqa: BLE001 - any failure means "no DB here": skip
        return False


if not _database_available():
    pytest.skip(
        "no PostgreSQL reachable for the REM-002 grant matrix (CI runs this file on the "
        "backend-test-shards service containers; locally run scripts/dev_db.sh first)",
        allow_module_level=True,
    )


def _rem002_roles_present() -> bool:
    """The Wave 3 runtime identities (admin_api, evaluator_app, gt_reader,
    gt_author) exist only after the REM-002 bootstrap lands: slice 4 rewrites
    scripts/dev_db.sh + scripts/ci_bootstrap_db.sh to create them. On a
    database bootstrapped by the pre-split scripts the grants this file pins
    are not installed, so the whole matrix defers rather than failing."""
    try:
        with psycopg.connect(ADMIN_DSN, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)",
                (["admin_api", "evaluator_app", "gt_reader", "gt_author"],),
            )
            return cur.fetchone()[0] == 4
    except Exception:  # noqa: BLE001 - probe only; unprobeable means "not present"
        return False


if not _rem002_roles_present():
    pytest.skip(
        "requires the REM-002 Wave 3 database roles (admin_api / evaluator_app / gt_reader / "
        "gt_author), created by slice 4's dev_db.sh + ci_bootstrap_db.sh bootstrap; activates "
        "when that slice merges into main and this branch is updated",
        allow_module_level=True,
    )


def _grants(cur, role: str, schema: str) -> dict[str, set[str]]:
    """table_name -> granted privilege types, straight from the catalog."""
    cur.execute(
        "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
        "WHERE grantee = %s AND table_schema = %s",
        (role, schema),
    )
    out: dict[str, set[str]] = {}
    for table, priv in cur.fetchall():
        out.setdefault(table, set()).add(priv)
    return out


# --- gt_reader: SELECT-only on exactly the four evaluator tables --------------


@pytest.mark.parametrize("table", sorted(GT_READER_TABLES))
def test_gt_reader_can_select_the_four_evaluator_tables(_test_db, table):
    with psycopg.connect(GT_READER_DSN) as conn, conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM gt.{table}")
        assert cur.fetchone()[0] >= 0


@pytest.mark.parametrize(
    "stmt",
    [
        "UPDATE gt.gt_bugs SET title = title WHERE false",
        "DELETE FROM gt.gt_bugs WHERE false",
        "INSERT INTO gt.gt_bugs (id) SELECT id FROM gt.gt_bugs WHERE false",
        "TRUNCATE gt.gt_bugs",
        "CREATE TABLE gt.grant_probe (id int)",
    ],
)
def test_gt_reader_cannot_write_create_or_truncate(_test_db, stmt):
    with psycopg.connect(GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


@pytest.mark.parametrize("table", ["gt_test_cases", "gt_revisions"])
def test_gt_reader_cannot_see_hidden_tests_or_revisions(_test_db, table):
    with psycopg.connect(GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(f"SELECT count(*) FROM gt.{table}")


def test_gt_reader_has_no_app_schema_access(_test_db):
    with psycopg.connect(GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM app.submissions")


def test_gt_reader_has_no_audit_grants(_test_db):
    """The evaluator never audit-writes on a GT session (WAVE0_RECON section 3:
    every evaluator audit_write happens on an app session), so the reader gets
    nothing on the audit schema."""
    with psycopg.connect(GT_READER_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM audit.entries")
        # The refused statement poisons the open transaction (psycopg3 runs
        # everything in one unless told otherwise); roll it back so the
        # follow-up privilege probe is not InFailedSqlTransaction.
        conn.rollback()
        assert not cur.execute("SELECT has_schema_privilege('audit', 'USAGE')").fetchone()[0]


def test_gt_reader_grant_matrix_is_exactly_four_tables(_test_db):
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        grants = _grants(cur, "gt_reader", "gt")
        assert set(grants) == GT_READER_TABLES
        for table, privs in grants.items():
            assert privs == {"SELECT"}, (table, privs)


def test_gt_reader_gets_no_default_privileges(_test_db):
    """Deliberate Wave 3 decision: future gt tables must NOT become
    evaluator-readable automatically (a schema-wide default would have exposed
    gt_test_cases when it was added); the four-table allowlist is extended
    explicitly instead."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM pg_default_acl d "
            "JOIN LATERAL aclexplode(d.defaclacl) a ON true "
            "JOIN pg_roles r ON r.oid = a.grantee "
            "WHERE r.rolname = 'gt_reader'"
        )
        assert cur.fetchone()[0] == 0


# --- gt_author: the staff authoring identity ----------------------------------


@pytest.mark.parametrize("table", sorted(GT_AUTHOR_TABLES))
def test_gt_author_can_insert_and_update(_test_db, table):
    """I/U on the five authoring tables (rollback: prove the grant, keep data)."""
    with psycopg.connect(GT_AUTHOR_DSN) as conn, conn.cursor() as cur:
        cur.execute(f"INSERT INTO gt.{table} SELECT * FROM gt.{table} WHERE false")
        assert cur.rowcount == 0
        cur.execute("SELECT count(*) FROM gt.gt_bugs")
        bug_rows = cur.fetchone()[0]
        if table == "gt_bugs" and bug_rows:
            cur.execute("UPDATE gt.gt_bugs SET title = title WHERE false")
            assert cur.rowcount == 0
        conn.rollback()


@pytest.mark.parametrize(
    "stmt",
    [
        "DELETE FROM gt.gt_bugs WHERE false",
        "TRUNCATE gt.gt_bugs",
        "CREATE TABLE gt.grant_probe (id int)",
    ],
)
def test_gt_author_cannot_delete_truncate_or_create(_test_db, stmt):
    with psycopg.connect(GT_AUTHOR_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


@pytest.mark.parametrize("table", ["users", "submissions", "stages", "jobs"])
def test_gt_author_has_no_app_table_access(_test_db, table):
    with psycopg.connect(GT_AUTHOR_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(f"SELECT count(*) FROM app.{table}")


def test_gt_author_cannot_see_gt_test_cases(_test_db):
    with psycopg.connect(GT_AUTHOR_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM gt.gt_test_cases")


def test_gt_author_can_audit_write_and_rollback(_test_db):
    """GT handlers audit_write on the GT session (audit.py), so gt_author needs
    INSERT+SELECT on audit.entries + USAGE/SELECT on the seq (prev-hash read,
    WAVE_PLAN section 8 amendment 4)."""
    with psycopg.connect(GT_AUTHOR_DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT hash FROM audit.entries ORDER BY seq DESC LIMIT 1")
        cur.fetchone()
        cur.execute(
            "INSERT INTO audit.entries (id, event_scope, seq, actor_role, action, entity_type, "
            "request_id, prev_hash, hash) VALUES (gen_random_uuid(), 'grant-probe', "
            "nextval('audit.entries_seq'), 'probe', 'probe', 'probe', 'probe', 'GENESIS', 'probe')"
        )
        conn.rollback()


def test_gt_author_grant_matrix_is_exactly_five_tables(_test_db):
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        grants = _grants(cur, "gt_author", "gt")
        assert set(grants) == GT_AUTHOR_TABLES
        for table, privs in grants.items():
            assert privs == {"SELECT", "INSERT", "UPDATE"}, (table, privs)


# --- evaluator_app: the worker's app-side identity ----------------------------


def test_evaluator_app_can_select_every_app_table(_test_db):
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'app' AND table_type = 'BASE TABLE'"
        )
        table_count = cur.fetchone()[0]
        assert table_count > 0
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(DISTINCT table_name) FROM information_schema.role_table_grants "
            "WHERE grantee = 'evaluator_app' AND table_schema = 'app' AND privilege_type = 'SELECT'"
        )
        assert cur.fetchone()[0] == table_count


def test_evaluator_app_write_set_is_exactly_the_traced_set(_test_db):
    """The heart of spec section 4.6 (least-privilege app access, derived not
    invented): SELECT everywhere, INSERT/UPDATE exactly on the traced write set,
    DELETE exactly on award_claims, and never TRUNCATE/REFERENCES/TRIGGER."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        grants = _grants(cur, "evaluator_app", "app")
        assert grants, "evaluator_app has no app grants at all"
        insert_tables = {t for t, p in grants.items() if "INSERT" in p}
        update_tables = {t for t, p in grants.items() if "UPDATE" in p}
        delete_tables = {t for t, p in grants.items() if "DELETE" in p}
        select_tables = {t for t, p in grants.items() if "SELECT" in p}
        over_privileges = {
            t: p - {"SELECT", "INSERT", "UPDATE", "DELETE"}
            for t, p in grants.items()
            if p - {"SELECT", "INSERT", "UPDATE", "DELETE"}
        }
        assert insert_tables == EVALUATOR_INSERT_SET, (
            f"INSERT drift: missing={EVALUATOR_INSERT_SET - insert_tables} extra={insert_tables - EVALUATOR_INSERT_SET}"
        )
        assert update_tables == EVALUATOR_UPDATE_SET, (
            f"UPDATE drift: missing={EVALUATOR_UPDATE_SET - update_tables} extra={update_tables - EVALUATOR_UPDATE_SET}"
        )
        assert delete_tables == EVALUATOR_DELETE_ONLY
        assert select_tables == set(grants)  # SELECT on every granted table
        assert not over_privileges, over_privileges


@pytest.mark.parametrize("table", sorted(EVALUATOR_INSERT_SET))
def test_evaluator_app_can_insert_into_write_set(_test_db, table):
    """Behavioral INSERT probe per write-set table (zero rows, rolled back):
    PostgreSQL checks the privilege even when the SELECT feeds no rows."""
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        cur.execute(f"INSERT INTO app.{table} SELECT * FROM app.{table} WHERE false")
        assert cur.rowcount == 0
        conn.rollback()


@pytest.mark.parametrize("table", sorted(EVALUATOR_UPDATE_SET))
def test_evaluator_app_can_update_write_set(_test_db, table):
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        # First column of the table (column names differ across the write set);
        # the self-assignment touches nothing (WHERE false) but requires the
        # UPDATE privilege at plan time.
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'app' AND table_name = %s ORDER BY ordinal_position LIMIT 1",
            (table,),
        )
        column = cur.fetchone()[0]
        cur.execute(f'UPDATE app.{table} SET "{column}" = "{column}" WHERE false')
        assert cur.rowcount == 0
        conn.rollback()


def test_evaluator_app_can_delete_only_award_claims(_test_db):
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM app.award_claims WHERE false")
        assert cur.rowcount == 0
        conn.rollback()


def test_evaluator_app_can_row_lock_stages_and_teams(_test_db):
    """The claim/flag paths serialize on SELECT ... FOR UPDATE of the team and
    stage rows (evaluator.py verify_flag, scoring.py claim paths), which
    requires the UPDATE privilege without mutating any data."""
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM app.teams WHERE false FOR UPDATE")
        cur.execute("SELECT id FROM app.stages WHERE false FOR UPDATE")
        conn.rollback()


@pytest.mark.parametrize(
    "stmt",
    [
        # canary over-privilege probe (DB_ROLE_MATRIX): a compromised evaluator
        # must not be able to rewrite accounts.
        "UPDATE app.users SET name = name WHERE false",
        # append-only: corrections are reversal entries, never edits.
        "UPDATE app.score_ledger_entries SET points = points WHERE false",
        "DELETE FROM app.submissions WHERE false",
        "DELETE FROM app.jobs WHERE false",
        # no schema mutations, no bypass of the append-only guards.
        "TRUNCATE app.jobs",
        "CREATE TABLE app.grant_probe (id int)",
    ],
)
def test_evaluator_app_cannot_escape_the_write_set(_test_db, stmt):
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


def test_evaluator_app_has_no_gt_schema_access_at_all(_test_db):
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT count(*) FROM gt.gt_bugs")
        # Same transaction-abort discipline as the gt_reader audit probe: the
        # refused statement must not leak InFailedSqlTransaction into the
        # follow-up schema-privilege check.
        conn.rollback()
        assert not cur.execute("SELECT has_schema_privilege('gt', 'USAGE')").fetchone()[0]


def test_new_app_roles_have_schema_usage(_test_db):
    """W23-R1-b B1: admin_api and evaluator_app MUST hold USAGE on schema app
    (without it every app-table statement fails; the Wave 3 first cut missed
    it and every behavioral probe would have failed in CI)."""
    for dsn in (ADMIN_API_DSN, EVALUATOR_APP_DSN):
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            assert cur.execute("SELECT has_schema_privilege('app', 'USAGE')").fetchone()[0], dsn


def test_evaluator_app_cannot_insert_execution_sessions(_test_db):
    """W23-R1-a m1 canary: execution_sessions is admitted via the HTTP route
    only (routers/execution.py) — the evaluator must NOT be able to INSERT it."""
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("INSERT INTO app.execution_sessions SELECT * FROM app.execution_sessions WHERE false")


def test_evaluator_app_can_audit_write_and_rollback(_test_db):
    """Worker audit paths (judging/auto-submit/fenced submits) write on the app
    session; the prev-hash read + insert + nextval must all be permitted."""
    with psycopg.connect(EVALUATOR_APP_DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT hash FROM audit.entries ORDER BY seq DESC LIMIT 1")
        cur.fetchone()
        cur.execute(
            "INSERT INTO audit.entries (id, event_scope, seq, actor_role, action, entity_type, "
            "request_id, prev_hash, hash) VALUES (gen_random_uuid(), 'grant-probe', "
            "nextval('audit.entries_seq'), 'probe', 'probe', 'probe', 'probe', 'GENESIS', 'probe')"
        )
        conn.rollback()


# --- app_api: the participant runtime's narrowed authorization surface --------


@pytest.mark.parametrize(
    "stmt",
    [
        # The PR #71 finding 2 escalation itself: every role/token flip on
        # app.users through the participant credential must fail at the
        # privilege layer (42501), independent of the JWT-side defenses.
        "UPDATE app.users SET role = 'admin' WHERE false",
        "UPDATE app.users SET token_version = token_version + 1 WHERE false",
        "UPDATE app.users SET email = 'escalate@example.com' WHERE false",
        "UPDATE app.users SET name = name WHERE false",
        "INSERT INTO app.users (id) SELECT id FROM app.users WHERE false",
        "DELETE FROM app.users WHERE false",
    ],
)
def test_app_api_cannot_escalate_through_users_writes(_test_db, stmt):
    with psycopg.connect(APP_API_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


def test_app_api_first_claim_and_row_lock_surface_still_work(_test_db):
    """The two legitimate app.users write paths of the participant process
    (routers/auth.py): the first-password claim UPDATEs password_hash only,
    and login/refresh serialize with SELECT ... FOR UPDATE on the users row —
    PostgreSQL permits FOR UPDATE when UPDATE is held on at least one column,
    which is exactly the column-level grant shape the bootstrap installs."""
    with psycopg.connect(APP_API_DSN) as conn, conn.cursor() as cur:
        cur.execute("UPDATE app.users SET password_hash = 'probe' WHERE false")
        assert cur.rowcount == 0
        cur.execute("SELECT id FROM app.users WHERE false FOR UPDATE")
        assert cur.rowcount == 0
        conn.rollback()


def test_app_api_users_privileges_are_select_plus_password_hash_column(_test_db):
    """Catalog view of the narrowing: app.users carries only SELECT at the
    table level for app_api, and the sole column-level grant is UPDATE on
    password_hash (the column-privilege probe is what makes an accidental
    table-level UPDATE re-grant visible)."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        grants = _grants(cur, "app_api", "app")
        assert grants["users"] == {"SELECT"}
        cur.execute(
            "SELECT column_name FROM information_schema.column_privileges "
            "WHERE grantee = 'app_api' AND table_schema = 'app' AND table_name = 'users' "
            "AND privilege_type = 'UPDATE'"
        )
        assert {row[0] for row in cur.fetchall()} == {"password_hash"}


def test_app_api_refresh_rotation_never_deletes(_test_db):
    """Token rotation and family revocation (routers/auth.py refresh/logout/
    eviction) INSERT/UPDATE app.refresh_tokens; retirement is UPDATE status,
    so DELETE stays revoked even though the general grant includes it."""
    with psycopg.connect(APP_API_DSN) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO app.refresh_tokens SELECT * FROM app.refresh_tokens WHERE false")
        assert cur.rowcount == 0
        cur.execute("UPDATE app.refresh_tokens SET status = 'revoked' WHERE false")
        assert cur.rowcount == 0
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("DELETE FROM app.refresh_tokens WHERE false")


def test_app_api_session_lifecycle_keeps_insert_update_denies_delete(_test_db):
    """Login INSERTs a session row; refresh/logout/eviction/step-up UPDATE it
    (revoked_at, last_seen_at, step_up_at); the participant code never DELETEs
    a session, so that privilege stays revoked."""
    with psycopg.connect(APP_API_DSN) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO app.sessions SELECT * FROM app.sessions WHERE false")
        assert cur.rowcount == 0
        cur.execute("UPDATE app.sessions SET last_seen_at = now() WHERE false")
        assert cur.rowcount == 0
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("DELETE FROM app.sessions WHERE false")


@pytest.mark.parametrize(
    "stmt",
    [
        "UPDATE app.feature_flags SET enabled = enabled WHERE false",
        "INSERT INTO app.feature_flags (name) SELECT name FROM app.feature_flags WHERE false",
        "DELETE FROM app.feature_flags WHERE false",
        "UPDATE app.schema_migrations SET filename = filename WHERE false",
        "INSERT INTO app.schema_migrations (filename) SELECT filename FROM app.schema_migrations WHERE false",
        "DELETE FROM app.schema_migrations WHERE false",
    ],
)
def test_app_api_cannot_write_runtime_flag_or_migration_tables(_test_db, stmt):
    """app.feature_flags is admin-plane (routers/admin.py; the runtime reads it
    via app/feature_flags.py) and app.schema_migrations belongs to
    scripts/migrate.sh; the runtime only probes it in readyz (http_stack.py)."""
    with psycopg.connect(APP_API_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


def test_app_api_narrowed_table_matrix(_test_db):
    """The narrowed set straight from the catalog, both directions: the five
    authorization-sensitive tables carry exactly the narrowed privilege sets,
    and every OTHER app table keeps the full DML quartet (so the narrowing
    cannot silently widen into the general runtime surface either)."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        grants = _grants(cur, "app_api", "app")
    quartet = {"SELECT", "INSERT", "UPDATE", "DELETE"}
    assert grants, "app_api has no app grants at all"
    for table, expected in APP_API_NARROWED_TABLE_PRIVILEGES.items():
        assert grants[table] == expected, (table, grants[table])
    rest = {t: p for t, p in grants.items() if t not in APP_API_NARROWED_TABLE_PRIVILEGES}
    assert rest, "the general app surface disappeared"
    for table, privs in rest.items():
        assert privs == quartet, (table, privs)


# --- admin_api: the staff API app-side identity --------------------------------


@pytest.mark.parametrize(
    "stmt",
    [
        "SELECT count(*) FROM app.users",
        "INSERT INTO app.announcements SELECT * FROM app.announcements WHERE false",
        "UPDATE app.stages SET status = status WHERE false",
        "DELETE FROM app.announcements WHERE false",
    ],
)
def test_admin_api_has_app_dml(_test_db, stmt):
    """The staff API mirrors app_api's DML quartet on the app schema."""
    with psycopg.connect(ADMIN_API_DSN) as conn, conn.cursor() as cur:
        cur.execute(stmt)
        conn.rollback()


def test_admin_api_has_sequence_usage_and_audit_writes(_test_db):
    """REM-002 review M-13: the admin_api mirror is asserted beyond table DML —
    sequence USAGE/SELECT (every staff INSERT with a serial id nextval's) and
    the audit-writer grants (prev-hash SELECT + INSERT + entries_seq nextval),
    both previously untested for the staff identity."""
    with psycopg.connect(ADMIN_API_DSN) as conn, conn.cursor() as cur:
        # Sequence usage: the documented grant shape is USAGE+SELECT on ALL
        # sequences in the app schema. pg_class is used for enumeration
        # (information_schema hides sequences the role cannot see, which
        # would make a missing grant invisible instead of failing).
        cur.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'app' AND c.relkind = 'S'"
        )
        sequences = [row[0] for row in cur.fetchall()]
        # The app schema carries NO sequences today (UUIDv7 PKs everywhere);
        # the enumeration guards FUTURE migrations that add one — the moment
        # a sequence appears, this asserts the bootstrap's ALL-SEQUENCES
        # grant actually covered it. The live staff write path's sequence is
        # audit.entries_seq (asserted by the nextval below).
        for seq in sequences:
            assert cur.execute(f"SELECT has_sequence_privilege('admin_api', 'app.{seq}', 'USAGE')").fetchone()[0], (
                f"admin_api lacks USAGE on app.{seq}"
            )
        cur.execute("SELECT has_sequence_privilege('admin_api', 'audit.entries_seq', 'USAGE')")
        assert cur.fetchone()[0], "admin_api lacks USAGE on audit.entries_seq (the staff audit write path)"
        cur.execute("SELECT nextval('audit.entries_seq')")
        cur.fetchone()
        cur.execute(
            "INSERT INTO audit.entries (id, event_scope, seq, actor_role, action, entity_type, "
            "request_id, prev_hash, hash) VALUES (gen_random_uuid(), 'grant-probe', "
            "nextval('audit.entries_seq'), 'probe', 'probe', 'probe', 'probe', 'GENESIS', 'probe')"
        )
        conn.rollback()


def test_admin_api_bound_engine_serves_staff_read_path(_test_db, seeded_db):
    """REM-002 review M-13: a representative STAFF handler query (the live
    control-room view's table set) executed on an engine bound to the
    admin_api DSN — the pytest process's shared engine runs as app_api, so
    without this the staff SQL surface was never exercised as the identity
    that serves it in production."""
    import sqlalchemy as sa

    engine = sa.create_engine(
        EVALUATOR_APP_DSN.replace("evaluator_app:evaluator_app_dev", "admin_api:admin_api_dev").replace(
            "postgresql://", "postgresql+psycopg://"
        ),
        connect_args={"connect_timeout": 5, "application_name": "bughunt-staff-api-grant-test"},
    )
    try:
        with engine.connect() as conn:
            # The live-ops control room reads these families; every staff
            # surface starts from them.
            for table in ("app.events", "app.stages", "app.teams", "app.users", "app.jobs"):
                conn.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1"))
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "stmt",
    [
        "SELECT count(*) FROM gt.gt_bugs",
        "INSERT INTO gt.gt_bugs (id) SELECT id FROM gt.gt_bugs WHERE false",
        "TRUNCATE gt.gt_bugs",
    ],
)
def test_admin_api_has_no_gt_access(_test_db, stmt):
    """The staff API reaches gt ONLY through its separate gt_author session; the
    app-side identity must not even see the gt schema."""
    with psycopg.connect(ADMIN_API_DSN) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(stmt)


def test_admin_api_can_audit_write_and_rollback(_test_db):
    with psycopg.connect(ADMIN_API_DSN) as conn, conn.cursor() as cur:
        cur.execute("SELECT hash FROM audit.entries ORDER BY seq DESC LIMIT 1")
        cur.fetchone()
        cur.execute(
            "INSERT INTO audit.entries (id, event_scope, seq, actor_role, action, entity_type, "
            "request_id, prev_hash, hash) VALUES (gen_random_uuid(), 'grant-probe', "
            "nextval('audit.entries_seq'), 'probe', 'probe', 'probe', 'probe', 'GENESIS', 'probe')"
        )
        conn.rollback()


def test_admin_api_control_still_manages_users_in_rolled_back_tx(_test_db):
    """Control group for the PR #71 narrowing: the STAFF process (admin_api)
    keeps the full app.users surface — role management, token_version bumps,
    account creation and removal are its legitimate job (routers/admin.py,
    auth.staff_router) — proven inside a transaction that is rolled back."""
    with psycopg.connect(ADMIN_API_DSN) as conn, conn.cursor() as cur:
        cur.execute("UPDATE app.users SET role = 'admin' WHERE false")
        assert cur.rowcount == 0
        cur.execute("UPDATE app.users SET token_version = token_version + 1 WHERE false")
        assert cur.rowcount == 0
        cur.execute("INSERT INTO app.users (id) SELECT id FROM app.users WHERE false")
        assert cur.rowcount == 0
        cur.execute("DELETE FROM app.users WHERE false")
        assert cur.rowcount == 0
        conn.rollback()


def test_admin_api_dml_matrix_is_full_quartet_and_superset_of_app_api(_test_db):
    """PR #71 finding 2 made the two runtime identities deliberately
    asymmetric: admin_api keeps the full DML quartet on every app table while
    app_api is narrowed on the authorization-sensitive set. Pinning BOTH sides
    keeps a future widening of app_api (or narrowing of admin_api) visible
    against the other."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        admin_grants = _grants(cur, "admin_api", "app")
        app_grants = _grants(cur, "app_api", "app")
    quartet = {"SELECT", "INSERT", "UPDATE", "DELETE"}
    assert admin_grants and app_grants
    assert set(admin_grants) == set(app_grants)
    for table in admin_grants:
        assert admin_grants[table] == quartet, table
        assert app_grants[table] == APP_API_NARROWED_TABLE_PRIVILEGES.get(table, quartet), table


# --- schema-level, sequences, default privileges --------------------------------


@pytest.mark.parametrize(
    "role,schema",
    [
        ("admin_api", "app"),
        ("evaluator_app", "app"),
        ("gt_reader", "gt"),
        ("gt_author", "gt"),
        ("gt_author", "audit"),
        ("admin_api", "audit"),
        ("evaluator_app", "audit"),
    ],
)
def test_roles_have_usage_exactly_where_expected(_test_db, role, schema):
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        assert cur.execute("SELECT has_schema_privilege(%s, %s, 'USAGE')", (role, schema)).fetchone()[0]


@pytest.mark.parametrize(
    "role,schema",
    [
        ("admin_api", "gt"),
        ("evaluator_app", "gt"),
        ("gt_reader", "app"),
        ("gt_reader", "audit"),
        ("gt_author", "app"),
    ],
)
def test_roles_have_no_usage_where_unexpected(_test_db, role, schema):
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        assert not cur.execute("SELECT has_schema_privilege(%s, %s, 'USAGE')", (role, schema)).fetchone()[0]


@pytest.mark.parametrize("role", ["admin_api", "evaluator_app", "gt_reader", "gt_author"])
@pytest.mark.parametrize("schema", ["app", "gt", "audit"])
def test_no_new_role_can_create_in_any_schema(_test_db, role, schema):
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        assert not cur.execute("SELECT has_schema_privilege(%s, %s, 'CREATE')", (role, schema)).fetchone()[0]


@pytest.mark.parametrize(
    "role,allowed",
    [
        ("app_api", True),  # existing writer (regression guard)
        ("admin_api", True),
        ("evaluator_app", True),
        ("gt_author", True),
        ("gt_reader", False),
    ],
)
def test_audit_sequence_grants(_test_db, role, allowed):
    """audit_write draws seq values via nextval, so every writing role needs
    USAGE/SELECT on audit.entries_seq; the reader never audits on a GT session."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        usage = cur.execute("SELECT has_sequence_privilege(%s, 'audit.entries_seq', 'USAGE')", (role,)).fetchone()[0]
        select_ = cur.execute("SELECT has_sequence_privilege(%s, 'audit.entries_seq', 'SELECT')", (role,)).fetchone()[0]
        assert usage is allowed and select_ is allowed


def test_evaluator_app_never_holds_update_on_app_sequences(_test_db):
    """The worker never setvals an app sequence; USAGE/SELECT is the ceiling."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT privilege_type FROM information_schema.role_usage_grants "
            "WHERE grantee = 'evaluator_app' AND object_schema = 'app'"
        )
        granted = {row[0] for row in cur.fetchall()}
        assert granted <= {"USAGE", "SELECT"}


def _default_privileges(cur) -> set[tuple[str, str, str, str]]:
    """(grantee, schema, object type, privilege) rows from pg_default_acl for
    the Wave 3 roles, granted by the migration owner (pgadmin)."""
    cur.execute(
        "SELECT r.rolname, n.nspname, d.defaclobjtype, a.privilege_type "
        "FROM pg_default_acl d "
        "JOIN LATERAL aclexplode(d.defaclacl) a ON true "
        "JOIN pg_roles r ON r.oid = a.grantee "
        "JOIN pg_namespace n ON n.oid = d.defaclnamespace "
        "WHERE r.rolname IN ('admin_api', 'evaluator_app', 'gt_reader', 'gt_author') "
        # defaclrole replaced defacluserid in the PG16 catalogs (the CI
        # service container is postgres:17); same meaning: the role that ran
        # the ALTER DEFAULT PRIVILEGES.
        "AND pg_get_userbyid(d.defaclrole) = current_user"
    )
    return {(row[0], row[1], row[2], row[3]) for row in cur.fetchall()}


def test_default_privileges_mirror_the_explicit_grants(_test_db):
    """Future tables (created by migrations as pgadmin) inherit the same class
    of privileges; gt_reader deliberately inherits NOTHING (see its test above)."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        actual = _default_privileges(cur)
    expected = set()
    for objtype in ("r",):  # tables (relations)
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            expected.add(("admin_api", "app", objtype, priv))
        expected.add(("evaluator_app", "app", objtype, "SELECT"))
        # gt_author gets NO default privileges in gt (W23-R2 B2): future gt
        # tables require an explicit grant review; the REVOKE in the scripts
        # also cleans stale ACLs on kept dev volumes.
        for role in ("admin_api", "evaluator_app", "gt_author"):
            for priv in ("INSERT", "SELECT"):
                expected.add((role, "audit", objtype, priv))
    for objtype in ("S",):  # sequences
        for priv in ("USAGE", "SELECT", "UPDATE"):
            expected.add(("admin_api", "app", objtype, priv))
        for priv in ("USAGE", "SELECT"):
            expected.add(("evaluator_app", "app", objtype, priv))
        for role in ("admin_api", "evaluator_app", "gt_author"):
            for priv in ("USAGE", "SELECT"):
                expected.add((role, "audit", objtype, priv))
    assert actual == expected, f"default-privilege drift: missing={expected - actual} extra={actual - expected}"


# --- role configuration: search_path (unqualified-name safety) -----------------


@pytest.mark.parametrize(
    "role,expected",
    [
        ("admin_api", "app"),
        ("evaluator_app", "app"),
        ("gt_reader", "gt"),
        ("gt_author", "gt, audit"),
    ],
)
def test_role_search_path_configuration(_test_db, role, expected):
    """The roles' search_path mirrors the existing convention (gt_admin =
    'app, gt': the schemas the role uses, most-used first), so an unqualified
    name can never silently resolve into a foreign schema. Whitespace is
    normalized: PostgreSQL stores the value as written."""
    with psycopg.connect(ADMIN_DSN) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT s.setconfig FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
            "WHERE r.rolname = %s AND s.setdatabase = 0",
            (role,),
        )
        rows = cur.fetchall()
    assert rows, f"{role} has no role-level configuration"
    settings = dict(entry.split("=", 1) for setting in rows[0][0] for entry in [setting] if "=" in entry)
    assert "search_path" in settings, settings
    assert settings["search_path"].replace(" ", "") == expected.replace(" ", ""), settings
