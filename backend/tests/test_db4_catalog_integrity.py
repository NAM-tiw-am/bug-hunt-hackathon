"""DB-4 catalog integrity (PLAN.md section 7 tests 1 and 1b; SPEC.md section 9.1; MIGRATION_RUNBOOK.md section 3).

Real PostgreSQL only: every statement in this module runs against the live
catalog of the shared test database (or the probe's own throwaway database) —
there is no SQLite path anywhere. The module is PG-gated: when no PostgreSQL
answers on 127.0.0.1:$PGPORT the whole module skips with an explicit reason;
CI, which provisions PostgreSQL and applies the full chain before pytest
starts, is the executor of record.

FAIL-ON-PRE-FIX contract: these tests are written for the POST-0030 world
(0030_db4_constraint_hardening.sql in the applied chain). On a pre-0030 chain the
catalog-presence, invalid-insert-matrix and bootstrap-listing tests FAIL —
deliberately, never skip — so the first run that can go green is the
orchestrator's post-integration run; a green suite before 0030 would be
meaningless evidence (PLAN section 7). Two exceptions that legitimately pass
under both chains: the NULL-worker/NULL-lease validity test (nullability holds
either way) and the self-contained upgrade probe (it builds its own throwaway
database from the tree, so 0030 is always in ITS chain; observed pre-integration
result on the 29-migration PR-side chain: 9 failed / 2 passed).

The five hardening objects, whose exact names are shared with the migration
(single source of truth, MIGRATION_RUNBOOK.md section 5):

* fk_gt_revisions_challenge_version           (gt.gt_revisions -> app.challenge_versions, RESTRICT)
* uq_gt_revisions_challenge_version_revision_no (UNIQUE per challenge version)
* fk_execution_leases_worker                  (app.execution_leases.worker_id -> app.execution_workers)
* fk_execution_results_lease                 (app.execution_results.lease_id -> app.execution_leases)
* ix_app_review_items_active_queue           (partial reviewer-queue index)

plus the dropped redundant single-column index
gt.ix_gt_gt_revisions_challenge_version_id (subsumed by the unique's leading
column). The probe additionally proves scripts/migrate.sh fails closed over
dirty pre-DB-4 data and forward-applies 0030 after repair.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import tempfile
import uuid

import psycopg
import pytest
from conftest import ADMIN_URL, PGPORT, REPO_ROOT

# Same DSNs as conftest (PGPORT-aware), in plain libpq form for psycopg.
ADMIN_DSN = ADMIN_URL.replace("+psycopg", "")
SERVER_DSN = f"postgresql://pgadmin@127.0.0.1:{PGPORT}/postgres"

MIGDIR = REPO_ROOT / "backend" / "migrations"
PROBE_DB = "bughunt_upgrade_probe"
PROBE_DSN = f"postgresql://pgadmin@127.0.0.1:{PGPORT}/{PROBE_DB}"
# PLAN section 7 test 1b lexical cutoff: every migration file whose name sorts
# before "0030_" belongs to the pre-DB-4 chain (robust to future files
# sorting before this cutoff and before the hardening files 0030/0031/0032).
# On the merged chain the pre-DB-4 tip is origin/main's 0029_level_ticket_results.
DB4_CUTOFF = "0030_"
DB4_MIGRATION = "0030_db4_constraint_hardening.sql"
MIGRATE_LOCK_KEY = "8675309"  # scripts/migrate.sh session advisory lock

# Exact catalog definitions, rendered by PostgreSQL's pg_get_constraintdef /
# pg_indexes. The four constraint definitions stay exact-string pins (they have
# been byte-identical on the local disposable PG 16.2 cluster and CI's
# postgres:17); the queue index is asserted on normalized components instead of
# one exact indexdef string — the PG-version-robustness fold of 2026-12-04 (see
# QUEUE_INDEX_KEY / QUEUE_INDEX_PREDICATES below; MIGRATION_RUNBOOK section 5's
# operational checks are the same objects).
EXPECTED_CONSTRAINTS = {
    "fk_gt_revisions_challenge_version": (
        "gt",
        "gt_revisions",
        "FOREIGN KEY (challenge_version_id) REFERENCES app.challenge_versions(id) ON DELETE RESTRICT",
    ),
    "uq_gt_revisions_challenge_version_revision_no": (
        "gt",
        "gt_revisions",
        "UNIQUE (challenge_version_id, revision_no)",
    ),
    "fk_execution_leases_worker": (
        "app",
        "execution_leases",
        "FOREIGN KEY (worker_id) REFERENCES app.execution_workers(worker_id) ON DELETE RESTRICT",
    ),
    "fk_execution_results_lease": (
        "app",
        "execution_results",
        "FOREIGN KEY (lease_id) REFERENCES app.execution_leases(lease_id) ON DELETE RESTRICT",
    ),
}
# Queue-index assertion components (robustness fold, 2026-12-04): the raw
# pg_indexes.indexdef string is PG-version fragile — pg_get_indexdef's
# parenthesization and ::character varying/::text cast rendering drift between
# major versions — so the assertion checks normalized components instead of one
# exact string: btree method, the exact key column list, and the partial
# predicate matching the queue SQL (review.py:88 status IN ('open','claimed'))
# after whitespace/quote/cast normalization. It still fails on a dropped index,
# a changed key, a changed or widened predicate, a non-btree method or a
# duplicated definition (MIGRATION_RUNBOOK section 5).
QUEUE_INDEX_KEY = "(priority, created_at, id)"
# Compact predicate forms accepted after _compact_predicate normalization. The
# migration writes `WHERE status IN ('open','claimed')`; pg_get_indexdef
# renders that as the `= ANY (ARRAY['open'::varchar, 'claimed'::varchar]::text[])`
# form (PG 16 and 17 both). Derivation for PG 16/17's rendering
# `WHERE ((status)::text = ANY ((ARRAY['open'::character varying,
# 'claimed'::character varying])::text[]))`: strip casts/quotes, lowercase,
# collapse whitespace, then drop ALL parens and spaces ->
# `status=anyarray[open,claimed]`; a hypothetical literal IN rendering gives
# `statusinarray[open,claimed]`. Any other predicate (narrower, wider, wrong
# column, absent) compacts to a different string and fails.
QUEUE_INDEX_PREDICATES = (
    "status=anyarray[open,claimed]",
    "statusinarray[open,claimed]",
)
DROPPED_GT_INDEX = ("gt", "ix_gt_gt_revisions_challenge_version_id")


def _pg_reachable() -> bool:
    """Is a PostgreSQL answering on the conftest host/port at all?"""
    try:
        with psycopg.connect(SERVER_DSN, connect_timeout=3):
            return True
    except (psycopg.OperationalError, psycopg.InterfaceError):
        return False


if not _pg_reachable():
    pytest.skip(
        f"DB-4 catalog integrity tests require a reachable PostgreSQL at 127.0.0.1:{PGPORT}; "
        "CI is the executor of record (PLAN section 7)",
        allow_module_level=True,
    )


# --- fixtures: one admin connection for the module, rolled back per test ---


@pytest.fixture(scope="module")
def _pg(_test_db):
    """One pgadmin connection shared by the whole module; every test's
    mutations are undone by _pg_rollback so the shared test database stays
    pristine regardless of collection order."""
    with psycopg.connect(ADMIN_DSN) as conn:
        yield conn


@pytest.fixture(autouse=True)
def _pg_rollback(_pg):
    """Invalid-insert matrix discipline: rollback after every test, including
    tests whose asserted FK/unique violation left the transaction aborted."""
    yield
    _pg.rollback()


# --- catalog helpers (shared with the probe's step g) -------------------------


def _assert_constraint(cur, conname: str) -> None:
    schema, table, definition = EXPECTED_CONSTRAINTS[conname]
    cur.execute(
        "SELECT ns.nspname, cl.relname, pg_get_constraintdef(con.oid) "
        "FROM pg_constraint con "
        "JOIN pg_class cl ON cl.oid = con.conrelid "
        "JOIN pg_namespace ns ON ns.oid = cl.relnamespace "
        "WHERE con.conname = %s",
        (conname,),
    )
    row = cur.fetchone()
    assert row is not None, (
        f"{conname} is missing from the catalog: this database's migration chain does not yet "
        f"include {DB4_MIGRATION} (fail-on-pre-fix by design, PLAN section 7)"
    )
    assert (row[0], row[1]) == (schema, table), f"{conname} lives on {row[0]}.{row[1]}, expected {schema}.{table}"
    assert row[2] == definition, f"{conname} definition drifted: {row[2]!r} != {definition!r}"


def _normalize_indexdef(indexdef: str) -> str:
    """Whitespace/case-normalized indexdef with PG's cast and quote noise
    stripped (::character varying/::text[]/::text, quote characters) — stable
    across PostgreSQL major versions' pg_get_indexdef rendering. ::text[] must
    be stripped before ::text so the array-cast residue [] cannot survive."""
    normalized = " ".join(indexdef.split()).lower()
    for noise in ("::character varying", "::text[]", "::text", "'", '"'):
        normalized = normalized.replace(noise, "")
    return normalized


def _compact_predicate(indexdef: str) -> str:
    """The WHERE clause of an indexdef, further compacted (all whitespace and
    parentheses removed) so parenthesization drift between PG major versions
    cannot break the comparison; compared against QUEUE_INDEX_PREDICATES."""
    _, _, predicate = _normalize_indexdef(indexdef).partition(" where ")
    assert predicate, f"partial index expected: no WHERE clause in {indexdef!r}"
    return predicate.replace(" ", "").replace("(", "").replace(")", "")


def _assert_queue_index(cur) -> None:
    cur.execute(
        "SELECT schemaname, tablename, indexdef FROM pg_indexes WHERE indexname = 'ix_app_review_items_active_queue'"
    )
    row = cur.fetchone()
    assert row is not None, (
        "ix_app_review_items_active_queue is missing from the catalog: this database's migration "
        f"chain does not yet include {DB4_MIGRATION} (fail-on-pre-fix by design, PLAN section 7)"
    )
    assert (row[0], row[1]) == ("app", "review_items"), f"index sits on {row[0]}.{row[1]}"
    normalized = _normalize_indexdef(row[2])
    assert "using btree" in normalized, f"queue index must be a btree index, got: {row[2]!r}"
    assert QUEUE_INDEX_KEY in normalized, f"queue index key columns drifted: {row[2]!r}"
    assert _compact_predicate(row[2]) in QUEUE_INDEX_PREDICATES, (
        f"queue index predicate drifted from status IN ('open','claimed'): {row[2]!r}"
    )
    # SPEC section 9.1: exists AND is not a duplicate of an existing index —
    # compared on the normalized form, so rendering drift cannot mask a copy.
    cur.execute("SELECT indexdef FROM pg_indexes WHERE schemaname = 'app' AND tablename = 'review_items'")
    siblings = [_normalize_indexdef(sibling[0]) for sibling in cur.fetchall()]
    assert siblings.count(normalized) == 1, "the queue index must exist exactly once, not duplicated"


def _assert_dropped_index(cur) -> None:
    cur.execute(
        "SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname = %s",
        DROPPED_GT_INDEX,
    )
    assert cur.fetchone()[0] == 0, (
        f"{DROPPED_GT_INDEX[0]}.{DROPPED_GT_INDEX[1]} must be gone: the new unique's leading "
        "column subsumes it (PLAN section 5, finding F6)"
    )


def _assert_db4_catalog(cur) -> None:
    """All five 0030 objects with exact definitions (MIGRATION_RUNBOOK section 5)."""
    for conname in EXPECTED_CONSTRAINTS:
        _assert_constraint(cur, conname)
    _assert_queue_index(cur)
    _assert_dropped_index(cur)


# --- 1. catalog presence + exact definitions (fail-on-pre-fix) -----------------


def test_catalog_db4_constraints_present_with_exact_definitions(_pg):
    """The four 0030 constraints exist with exact columns, referents and ON
    DELETE RESTRICT actions, on the tables they harden (SPEC section 9.1)."""
    with _pg.cursor() as cur:
        for conname in EXPECTED_CONSTRAINTS:
            _assert_constraint(cur, conname)


def test_catalog_review_queue_partial_index_exact_definition(_pg):
    """The partial reviewer-queue index exists with the exact key and WHERE
    predicate that the queue SQL filters on, and is not duplicated."""
    with _pg.cursor() as cur:
        _assert_queue_index(cur)


def test_catalog_redundant_gt_revisions_index_is_dropped(_pg):
    """ix_gt_gt_revisions_challenge_version_id is gone (subsumed by the new
    unique constraint's leading column; SPEC section 6.3 no-write-amplification)."""
    with _pg.cursor() as cur:
        _assert_dropped_index(cur)


# --- 2. invalid-insert matrix (rolled back per test; RUNBOOK section 3.3) ------


def _insert_matrix_parents(cur) -> dict[str, uuid.UUID]:
    """Minimal FK-valid parents (tenant -> event -> challenge_version, plus one
    execution job in that event) for the matrix rows to hang off. Everything
    stays inside the caller's transaction and disappears on rollback."""
    marker = uuid.uuid4().hex[:12]
    cur.execute(
        "INSERT INTO app.tenants (id, name, slug) VALUES (%s, 'DB-4 matrix tenant', %s) RETURNING id",
        (uuid.uuid4(), f"db4-matrix-tenant-{marker}"),
    )
    tenant = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO app.events (id, tenant_id, slug, name, status, timezone) "
        "VALUES (%s, %s, %s, 'DB-4 matrix event', 'draft', 'UTC') RETURNING id",
        (uuid.uuid4(), tenant, f"db4-matrix-event-{marker}"),
    )
    event = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO app.challenge_versions (id, event_id, slug, title) "
        "VALUES (%s, %s, %s, 'DB-4 matrix challenge') RETURNING id",
        (uuid.uuid4(), event, f"db4-matrix-cv-{marker}"),
    )
    challenge_version = cur.fetchone()[0]
    cur.execute(
        "INSERT INTO app.execution_jobs (job_id, event_id, task_type, priority_class) "
        "VALUES (%s, %s, 'official_deterministic', 'P0_CORE') RETURNING job_id",
        (uuid.uuid4(), event),
    )
    job = cur.fetchone()[0]
    return {
        "event": event,
        "challenge_version": challenge_version,
        "job": job,
    }


def test_invalid_insert_matrix_orphan_gt_revision_rejected(_pg):
    """A gt_revisions row whose challenge_version_id points nowhere must raise
    the FK violation (the orphan shape 0030's preflight refuses to harden)."""
    with _pg.cursor() as cur:
        _insert_matrix_parents(cur)
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as excinfo:
            cur.execute(
                "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) "
                "VALUES (%s, %s, 7, 'db4 matrix orphan', '{}'::jsonb)",
                (uuid.uuid4(), uuid.uuid4()),
            )
        assert excinfo.value.diag.constraint_name == "fk_gt_revisions_challenge_version"


def test_invalid_insert_matrix_duplicate_gt_revision_rejected(_pg):
    """Two gt_revisions rows sharing (challenge_version_id, revision_no) must
    raise the unique violation (one revision number per challenge version)."""
    with _pg.cursor() as cur:
        parents = _insert_matrix_parents(cur)
        version = parents["challenge_version"]
        cur.execute(
            "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) "
            "VALUES (%s, %s, 1, 'db4 matrix duplicate', '{}'::jsonb)",
            (uuid.uuid4(), version),
        )
        with pytest.raises(psycopg.errors.UniqueViolation) as excinfo:
            cur.execute(
                "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) "
                "VALUES (%s, %s, 1, 'db4 matrix duplicate', '{}'::jsonb)",
                (uuid.uuid4(), version),
            )
        assert excinfo.value.diag.constraint_name == "uq_gt_revisions_challenge_version_revision_no"


def test_invalid_insert_matrix_lease_with_unknown_worker_rejected(_pg):
    """An execution_leases row whose worker_id names no execution_workers row
    must raise the FK violation (worker_id is enforced only when present)."""
    with _pg.cursor() as cur:
        parents = _insert_matrix_parents(cur)
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as excinfo:
            cur.execute(
                "INSERT INTO app.execution_leases "
                "(lease_id, job_id, attempt_number, nonce, worker_id, state, lease_expires_at) "
                "VALUES (%s, %s, 1, 'db4 matrix', 'db4-matrix-unknown-worker', 'active', "
                "now() + interval '1 hour')",
                (uuid.uuid4(), parents["job"]),
            )
        assert excinfo.value.diag.constraint_name == "fk_execution_leases_worker"


def test_invalid_insert_matrix_result_with_unknown_lease_rejected(_pg):
    """An execution_results row whose lease_id names no execution_leases row
    must raise the FK violation (stale results must reference real leases)."""
    with _pg.cursor() as cur:
        parents = _insert_matrix_parents(cur)
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as excinfo:
            cur.execute(
                "INSERT INTO app.execution_results (result_id, job_id, attempt_number, lease_id) "
                "VALUES (%s, %s, 1, %s)",
                (uuid.uuid4(), parents["job"], uuid.uuid4()),
            )
        assert excinfo.value.diag.constraint_name == "fk_execution_results_lease"


def test_invalid_insert_matrix_null_worker_and_null_lease_rows_stay_valid(_pg):
    """Nullability is preserved: leases with worker_id NULL and results with
    lease_id NULL remain insertable (the lifecycle contract allows unassigned
    leases and unleased results; 0030 hardens references, not nullability)."""
    with _pg.cursor() as cur:
        parents = _insert_matrix_parents(cur)
        cur.execute(
            "INSERT INTO app.execution_leases "
            "(lease_id, job_id, attempt_number, nonce, worker_id, state, lease_expires_at) "
            "VALUES (%s, %s, 1, 'db4 matrix', NULL, 'active', now() + interval '1 hour')",
            (uuid.uuid4(), parents["job"]),
        )
        cur.execute(
            "SELECT count(*) FROM app.execution_leases WHERE job_id = %s AND worker_id IS NULL", (parents["job"],)
        )
        assert cur.fetchone()[0] == 1
        cur.execute(
            "INSERT INTO app.execution_results (result_id, job_id, attempt_number, lease_id) VALUES (%s, %s, 1, NULL)",
            (uuid.uuid4(), parents["job"]),
        )
        cur.execute(
            "SELECT count(*) FROM app.execution_results WHERE job_id = %s AND lease_id IS NULL", (parents["job"],)
        )
        assert cur.fetchone()[0] == 1


def test_invalid_insert_matrix_referenced_worker_delete_is_blocked(_pg):
    """ON DELETE RESTRICT proof: deleting an execution_workers row that a live
    lease references raises the FK violation and the worker survives it."""
    with _pg.cursor() as cur:
        parents = _insert_matrix_parents(cur)
        worker = f"db4-matrix-worker-{uuid.uuid4().hex[:12]}"
        cur.execute("INSERT INTO app.execution_workers (worker_id, vm_role) VALUES (%s, 'fallback')", (worker,))
        cur.execute(
            "INSERT INTO app.execution_leases "
            "(lease_id, job_id, attempt_number, nonce, worker_id, state, lease_expires_at) "
            "VALUES (%s, %s, 2, 'db4 matrix', %s, 'active', now() + interval '1 hour')",
            (uuid.uuid4(), parents["job"], worker),
        )
        # A savepoint so the asserted violation does not abort the outer
        # transaction before the survival check.
        cur.execute("SAVEPOINT db4_matrix_delete")
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as excinfo:
            cur.execute("DELETE FROM app.execution_workers WHERE worker_id = %s", (worker,))
        assert excinfo.value.diag.constraint_name == "fk_execution_leases_worker"
        cur.execute("ROLLBACK TO SAVEPOINT db4_matrix_delete")
        cur.execute("SELECT count(*) FROM app.execution_workers WHERE worker_id = %s", (worker,))
        assert cur.fetchone()[0] == 1, "RESTRICT must leave the referenced worker in place"


def test_invalid_insert_matrix_referenced_parent_deletes_are_blocked(_pg):
    """F-030: ON DELETE RESTRICT behavioral proof for the remaining 0030 FKs
    (with the worker leg re-proven in the same combined shape): deleting the
    REFERENCED parent row raises the FK violation and the parent survives it.

    * fk_gt_revisions_challenge_version: DELETE the app.challenge_versions row
      a gt.gt_revisions row references.
    * fk_execution_leases_worker: DELETE the execution_workers row an
      execution_leases row references.
    * fk_execution_results_lease: DELETE the execution_leases row an
      execution_results row references.
    """
    with _pg.cursor() as cur:
        parents = _insert_matrix_parents(cur)

        # leg 1: gt.gt_revisions -> app.challenge_versions
        cur.execute(
            "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) "
            "VALUES (%s, %s, 3, 'db4 matrix delete-block', '{}'::jsonb)",
            (uuid.uuid4(), parents["challenge_version"]),
        )
        cur.execute("SAVEPOINT db4_delete_version")
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as excinfo:
            cur.execute("DELETE FROM app.challenge_versions WHERE id = %s", (parents["challenge_version"],))
        assert excinfo.value.diag.constraint_name == "fk_gt_revisions_challenge_version"
        cur.execute("ROLLBACK TO SAVEPOINT db4_delete_version")
        cur.execute("SELECT count(*) FROM app.challenge_versions WHERE id = %s", (parents["challenge_version"],))
        assert cur.fetchone()[0] == 1, "RESTRICT must leave the referenced challenge version in place"

        # leg 2: app.execution_leases -> app.execution_workers
        worker = f"db4-matrix-worker-{uuid.uuid4().hex[:12]}"
        cur.execute("INSERT INTO app.execution_workers (worker_id, vm_role) VALUES (%s, 'fallback')", (worker,))
        cur.execute(
            "INSERT INTO app.execution_leases "
            "(lease_id, job_id, attempt_number, nonce, worker_id, state, lease_expires_at) "
            "VALUES (%s, %s, 3, 'db4 matrix', %s, 'active', now() + interval '1 hour')",
            (uuid.uuid4(), parents["job"], worker),
        )
        cur.execute("SAVEPOINT db4_delete_worker")
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as excinfo:
            cur.execute("DELETE FROM app.execution_workers WHERE worker_id = %s", (worker,))
        assert excinfo.value.diag.constraint_name == "fk_execution_leases_worker"
        cur.execute("ROLLBACK TO SAVEPOINT db4_delete_worker")
        cur.execute("SELECT count(*) FROM app.execution_workers WHERE worker_id = %s", (worker,))
        assert cur.fetchone()[0] == 1, "RESTRICT must leave the referenced worker in place"

        # leg 3: app.execution_results -> app.execution_leases (its own job:
        # uq_execution_leases_one_active permits only ONE active lease per job)
        cur.execute(
            "INSERT INTO app.execution_jobs (job_id, event_id, task_type, priority_class) "
            "VALUES (%s, %s, 'official_deterministic', 'P0_CORE') RETURNING job_id",
            (uuid.uuid4(), parents["event"]),
        )
        second_job = cur.fetchone()[0]
        lease = uuid.uuid4()
        cur.execute(
            "INSERT INTO app.execution_leases "
            "(lease_id, job_id, attempt_number, nonce, worker_id, state, lease_expires_at) "
            "VALUES (%s, %s, 1, 'db4 matrix', NULL, 'active', now() + interval '1 hour')",
            (lease, second_job),
        )
        cur.execute(
            "INSERT INTO app.execution_results (result_id, job_id, attempt_number, lease_id) VALUES (%s, %s, 1, %s)",
            (uuid.uuid4(), second_job, lease),
        )
        cur.execute("SAVEPOINT db4_delete_lease")
        with pytest.raises(psycopg.errors.ForeignKeyViolation) as excinfo:
            cur.execute("DELETE FROM app.execution_leases WHERE lease_id = %s", (lease,))
        assert excinfo.value.diag.constraint_name == "fk_execution_results_lease"
        cur.execute("ROLLBACK TO SAVEPOINT db4_delete_lease")
        cur.execute("SELECT count(*) FROM app.execution_leases WHERE lease_id = %s", (lease,))
        assert cur.fetchone()[0] == 1, "RESTRICT must leave the referenced lease in place"


# --- 3. migration-chain bootstrap proof ----------------------------------------


def test_schema_migrations_bootstrap_matches_migration_files(_pg):
    """The live chain on the test database equals the full backend/migrations
    tree exactly: every file applied, no gaps, no stale extras; the filename
    PRIMARY KEY makes duplicates structurally impossible, so the count match
    is the continuity proof (PLAN section 7 test 1, SPEC section 9.1)."""
    files = sorted(path.name for path in MIGDIR.glob("*.sql"))
    assert files, "backend/migrations must contain the migration files"
    with _pg.cursor() as cur:
        cur.execute("SELECT filename FROM app.schema_migrations ORDER BY filename")
        applied = [row[0] for row in cur.fetchall()]
    assert len(applied) == len(files), f"chain/files count mismatch: {len(applied)} applied vs {len(files)} files"
    assert applied == files, (
        f"applied set diverges from the tree: missing={set(files) - set(applied)} extra={set(applied) - set(files)}"
    )


# --- 4. pre-DB-4 upgrade probe (PLAN section 7 test 1b; RUNBOOK section 3.2) ---


def _migration_files() -> list[pathlib.Path]:
    return sorted(MIGDIR.glob("*.sql"))


def _psql_env(db: str) -> dict[str, str]:
    """conftest's _test_db bootstrap shape: DB/PGUSER/PGHOST/PGPORT/PGPASSWORD."""
    return {
        **os.environ,
        "DB": db,
        "PGUSER": "pgadmin",
        "PGHOST": "127.0.0.1",
        "PGPORT": str(PGPORT),
        "PGPASSWORD": "",
    }


def _psql_binary() -> str:
    """Same binary discovery as scripts/migrate.sh: PG_BIN, then the repo's
    ../tools/pg17/bin, then psql on PATH, then the newest system install."""
    pg_bin = os.environ.get("PG_BIN")
    if not pg_bin:
        portable = REPO_ROOT.parent / "tools" / "pg17" / "bin"
        if (portable / "psql").is_file():
            pg_bin = str(portable)
        elif shutil.which("psql"):
            pg_bin = str(pathlib.Path(shutil.which("psql")).parent)
        else:
            system = sorted(pathlib.Path("/usr/lib/postgresql").glob("*/bin"))
            pg_bin = str(system[-1]) if system else ""
    psql = pathlib.Path(pg_bin) / "psql"
    assert psql.is_file(), "no psql found; install PostgreSQL or set PG_BIN=/path/to/postgres/bin"
    return str(psql)


def _run_psql(db: str, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [_psql_binary(), "-w", "-d", db, "-v", "ON_ERROR_STOP=1", "-q", *args],
        env=_psql_env(db),
        capture_output=True,
        text=True,
    )


def _run_migrate_sh() -> subprocess.CompletedProcess:
    """Full-dir scripts/migrate.sh against the probe database, exactly like
    conftest's session bootstrap (bash + DB-scoped env)."""
    return subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "migrate.sh")],
        env=_psql_env(PROBE_DB),
        capture_output=True,
        text=True,
    )


def _drop_probe_db() -> None:
    with psycopg.connect(SERVER_DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {PROBE_DB} WITH (FORCE)")


def _create_probe_db() -> None:
    with psycopg.connect(SERVER_DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE {PROBE_DB}")


def _apply_cutoff_chain() -> list[str]:
    """Apply every migration lexically before the DB-4 hardening file to the probe database
    with the exact per-file semantics of scripts/migrate.sh (session advisory
    lock, schema_migrations filename-PK skip, one BEGIN/COMMIT per file) —
    the copied-subset loop of PLAN section 7 test 1b."""
    cutoff = [path for path in _migration_files() if path.name < DB4_CUTOFF]
    assert cutoff, "no pre-DB-4 migration files found under backend/migrations"
    # migrate.sh's self-bootstrap preamble, replicated statement for statement.
    bootstrap = _run_psql(
        PROBE_DB,
        ["-c", "CREATE SCHEMA IF NOT EXISTS app; CREATE SCHEMA IF NOT EXISTS gt; CREATE SCHEMA IF NOT EXISTS audit"],
    )
    assert bootstrap.returncode == 0, bootstrap.stderr
    registry = _run_psql(
        PROBE_DB,
        [
            "-c",
            "CREATE TABLE IF NOT EXISTS app.schema_migrations "
            "(filename TEXT PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())",
        ],
    )
    assert registry.returncode == 0, registry.stderr
    lines = [f"SELECT pg_advisory_lock({MIGRATE_LOCK_KEY});"]
    for path in cutoff:
        name = path.name
        lines += [
            f"SELECT EXISTS(SELECT 1 FROM app.schema_migrations WHERE filename='{name}') AS applied \\gset",
            "\\if :applied",
            f"\\echo skipping {name}",
            "\\else",
            f"\\echo applying {name}",
            "BEGIN;",
            path.read_text(),
            f"INSERT INTO app.schema_migrations (filename) VALUES ('{name}');",
            "COMMIT;",
            "\\endif",
        ]
    lines.append(f"SELECT pg_advisory_unlock({MIGRATE_LOCK_KEY});")
    fd, script = tempfile.mkstemp(suffix=".sql")
    try:
        with os.fdopen(fd, "w") as tmp:
            tmp.write("\n".join(lines) + "\n")
        proc = _run_psql(PROBE_DB, ["-f", script])
        assert proc.returncode == 0, f"pre-DB-4 cutoff chain failed to apply: {proc.stderr}"
    finally:
        os.unlink(script)
    return [path.name for path in cutoff]


def _probe_filenames() -> list[str]:
    with psycopg.connect(PROBE_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT filename FROM app.schema_migrations ORDER BY filename")
            return [row[0] for row in cur.fetchall()]


def _seed_dirty_probe_rows() -> None:
    """The two 0030 preflight blockers: one orphan challenge_version_id row and
    one duplicate (challenge_version_id, revision_no) pair. The pair's shared
    version id also points nowhere, so the orphan check — which fires first —
    counts all three rows in its diagnostic."""
    with psycopg.connect(PROBE_DSN) as conn:
        with conn.cursor() as cur:
            dup_version = uuid.uuid4()
            cur.execute(
                "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) "
                "VALUES (gen_random_uuid(), gen_random_uuid(), 1, 'db4-probe-orphan', '{}'::jsonb)"
            )
            cur.execute(
                "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) "
                "VALUES (gen_random_uuid(), %s, 1, 'db4-probe-duplicate', '{}'::jsonb), "
                "(gen_random_uuid(), %s, 1, 'db4-probe-duplicate', '{}'::jsonb)",
                (dup_version, dup_version),
            )
        conn.commit()


def _repair_dirty_probe_rows() -> int:
    with psycopg.connect(PROBE_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM gt.gt_revisions WHERE reason LIKE 'db4-probe-%'")
            deleted = cur.rowcount
        conn.commit()
    return deleted


@pytest.mark.timeout(300)
def test_pre_db4_upgrade_probe_fails_closed_then_applies_0030(_test_db):
    """PLAN section 7 test 1b: upgrade a representative pre-DB-4 database to
    0030 and prove the fail-closed contract end to end.

    Runner privileges: this test creates and drops its own throwaway database
    (bughunt_upgrade_probe) and runs scripts/migrate.sh as the pgadmin owner
    role — the same privileges the CI workflow's "Apply migrations" step uses
    (PGUSER: pgadmin). It never touches the shared test database's data; the
    cluster-level roles the migrations grant to are created by the CI
    bootstrap (or the local _test_db bootstrap) beforehand.

    Lifecycle: throwaway DB -> apply the chain only up to the lexical cutoff
    (< the hardening file) with migrate.sh's per-file transactional semantics -> assert
    schema_migrations continuity -> seed one orphan + one duplicate pair ->
    full-dir migrate.sh MUST fail closed on 0030's preflight with the RAISE
    diagnostic in stderr -> repair the rows -> re-run migrate.sh applies 0030
    -> the five DB-4 objects exist on the probe DB itself -> drop it (finally).
    """
    try:
        _drop_probe_db()
        _create_probe_db()
        cutoff = _apply_cutoff_chain()
        assert DB4_MIGRATION not in cutoff
        assert _probe_filenames() == cutoff, "probe continuity: every cutoff file applied exactly once"
        _seed_dirty_probe_rows()
        failed = _run_migrate_sh()
        assert failed.returncode != 0, "migrate.sh must fail closed over dirty pre-DB-4 rows"
        assert "applying " + DB4_MIGRATION in failed.stderr, "the hardening file itself was the failing file"
        assert "orphan challenge_version_id row(s) in gt.gt_revisions" in failed.stderr, (
            f"0030's fail-closed preflight diagnostic missing from stderr: {failed.stderr}"
        )
        assert _repair_dirty_probe_rows() == 3
        repaired = _run_migrate_sh()
        assert repaired.returncode == 0, f"migrate.sh must succeed after repair: {repaired.stderr}"
        applied = _probe_filenames()
        assert DB4_MIGRATION in applied, "the 0030 hardening file must be applied by the re-run"
        assert applied == [path.name for path in _migration_files()], "probe chain must equal the full tree"
        with psycopg.connect(PROBE_DSN) as conn:
            with conn.cursor() as cur:
                _assert_db4_catalog(cur)
    finally:
        _drop_probe_db()


@pytest.mark.timeout(300)
def test_pre_db4_upgrade_probe_renormalizes_drifted_app_api_grants(_test_db):
    """F-015: the full-chain upgrade path re-normalizes a drifted app_api grant
    surface back to the DML quartet on app.level_ticket_results.

    Runner privileges: same as the fail-closed probe above (own throwaway
    bughunt_upgrade_probe database, migrate.sh as the pgadmin owner role,
    cluster-level roles pre-created by the bootstrap).

    Lifecycle (merged chain): throwaway DB -> apply the pre-DB-4 cutoff chain,
    which on this tree runs through origin/main's 0029_level_ticket_results.sql
    and therefore already includes both 0024_app_api_grant_normalize and the
    level-ticket migration itself (the drifted-upgrade-database shape: the
    table exists, recorded, with its normalized-era grants) -> drift the grants
    the way the original GRANT-ALL era file left them: ALL PRIVILEGES on
    app.level_ticket_results to app_api, plus ALL on every table in schema app
    -> prove the drift holds (app_api CAN TRUNCATE the table) -> run the
    full-chain migrate.sh, which applies 0030_db4_constraint_hardening whose
    REVOKE TRUNCATE, REFERENCES, TRIGGER must strip the excess even though the
    level-ticket migration never re-runs here -> app_api's effective
    privileges on the table are DML-only by has_table_privilege -> drop it
    (finally).

    0024 is the fresh-chain normalizer (test_seed_reset_safety pins the end
    state on the shared test database); this probe pins the upgrade-path
    half of the pair: 0030's belt-and-braces REVOKE firing over a real drift.
    """
    table = "app.level_ticket_results"
    try:
        _drop_probe_db()
        _create_probe_db()
        cutoff = _apply_cutoff_chain()
        assert "0024_app_api_grant_normalize.sql" in cutoff, "the cutoff chain must include the grant normalizer"
        assert "0029_level_ticket_results.sql" in cutoff, (
            "the cutoff chain must already include the level-ticket migration (merged-chain tip)"
        )

        drift = _run_psql(
            PROBE_DB,
            ["-c", f"GRANT ALL PRIVILEGES ON {table} TO app_api"],
        )
        assert drift.returncode == 0, drift.stderr
        schema_wide = _run_psql(
            PROBE_DB,
            ["-c", "GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA app TO app_api"],
        )
        assert schema_wide.returncode == 0, schema_wide.stderr

        # the drift must actually hold before the upgrade, or the assertions
        # below would pass vacuously
        with psycopg.connect(PROBE_DSN) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT has_table_privilege('app_api', %s, 'TRUNCATE')", (table,))
                assert cur.fetchone()[0] is True, "the drift precondition did not take hold"

        upgraded = _run_migrate_sh()
        assert upgraded.returncode == 0, f"migrate.sh must succeed over the drifted database: {upgraded.stderr}"
        applied = _probe_filenames()
        assert DB4_MIGRATION in applied, "the 0030 hardening file (with the REVOKE) must be applied by the run"
        assert applied == [path.name for path in _migration_files()], "probe chain must equal the full tree"

        with psycopg.connect(PROBE_DSN) as conn:
            with conn.cursor() as cur:
                for dml in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    cur.execute("SELECT has_table_privilege('app_api', %s, %s)", (table, dml))
                    assert cur.fetchone()[0] is True, f"app_api lost the DML privilege {dml}"
                for excess in ("TRUNCATE", "REFERENCES", "TRIGGER"):
                    cur.execute("SELECT has_table_privilege('app_api', %s, %s)", (table, excess))
                    assert cur.fetchone()[0] is False, (
                        f"app_api still holds the non-DML privilege {excess} after the full chain: "
                        "0030's REVOKE did not re-normalize the drifted grants"
                    )
    finally:
        _drop_probe_db()
