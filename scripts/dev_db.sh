#!/usr/bin/env bash
# Bootstrap the local development database for the Bug Hunt CTF platform (D0 profile).
#
# Creates the `bughunt` database with three schemas and least-privilege roles:
#   app   - participant/admin domain data (roles: app_api, admin_api, evaluator_app)
#   gt    - ground truth (answer key, flags, hidden tests; roles: gt_admin legacy,
#           gt_reader read-only for the evaluator, gt_author for staff authoring)
#   audit - append-only audit entries (insert-only for app roles)
#
# The ground-truth isolation test (tests/test_gt_isolation.py) connects as app_api
# and asserts that reading gt fails with a real permission error; the full
# per-role matrix is asserted by tests/test_db_role_grants.py (REM-002 Wave 3).
#
# Order matters (REM-002 Wave 3): roles and default privileges are created
# FIRST, then scripts/migrate.sh is applied (idempotent, tracked), then the
# grant block runs so the per-table grants (gt_reader's four tables, gt_author's
# five, evaluator_app's traced write set) apply to the tables the migrations
# actually created. A later explicit migrate.sh invocation (conftest,
# scripts/run_dev.sh, CI, compose db-init) is a tracked no-op.
#
# Usage: scripts/dev_db.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PGDATA="${PGDATA:-$REPO_ROOT/../tools/pgdata}"
PGPORT="${PGPORT:-5434}"
PGUSER="pgadmin"

# Locate PostgreSQL binaries. Preference order:
#   1. PG_BIN if set explicitly
#   2. portable cluster at ../tools/pg17/bin (if present)
#   3. initdb already on PATH
#   4. newest system install under /usr/lib/postgresql/*/bin
if [ -z "${PG_BIN:-}" ]; then
  if [ -x "$REPO_ROOT/../tools/pg17/bin/initdb" ]; then
    PG_BIN="$REPO_ROOT/../tools/pg17/bin"
  elif command -v initdb >/dev/null 2>&1; then
    PG_BIN="$(dirname "$(command -v initdb)")"
  else
    PG_BIN="$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -n 1 || true)"
  fi
fi
if [ -z "$PG_BIN" ] || [ ! -x "$PG_BIN/initdb" ] || [ ! -x "$PG_BIN/pg_ctl" ]; then
  echo "ERROR: no PostgreSQL binaries found (need initdb and pg_ctl)." >&2
  echo "       Install PostgreSQL or set PG_BIN=/path/to/postgres/bin." >&2
  exit 1
fi
export PATH="$PG_BIN:$PATH"

# Start PostgreSQL if it is not already running.
if ! pg_isready -h 127.0.0.1 -p "$PGPORT" >/dev/null 2>&1; then
  mkdir -p "$PGDATA"
  # A recycled environment can leave a stale pid file behind; drop it only
  # when the recorded process is genuinely gone.
  if [ -f "$PGDATA/postmaster.pid" ]; then
    pid=$(head -1 "$PGDATA/postmaster.pid")
    if ! ps -p "$pid" -o comm= 2>/dev/null | grep -q postgres; then
      rm -f "$PGDATA/postmaster.pid"
    fi
  fi
  # The data directory must be owner-only or the server refuses to start.
  chmod 700 "$PGDATA"
  if [ ! -s "$PGDATA/PG_VERSION" ]; then
    initdb -D "$PGDATA" -U "$PGUSER" --auth=trust -E UTF8 >/dev/null
  fi
  # Empty runtime directories do not survive some environment restores.
  # Must run AFTER initdb: initdb refuses a non-empty data directory.
  for d in pg_notify pg_tblspc pg_replslot pg_twophase pg_stat pg_stat_tmp \
           pg_commit_ts pg_dynshmem pg_snapshots pg_subtrans pg_xact \
           pg_wal/archive_status pg_wal/summaries \
           pg_logical/snapshots pg_logical/mappings \
           pg_multixact/members pg_multixact/offsets; do
    mkdir -p "$PGDATA/$d"
  done
  pg_ctl -D "$PGDATA" -l "$REPO_ROOT/../tools/pg.log" \
    -o "-p $PGPORT -k /tmp -c listen_addresses=127.0.0.1" start
  sleep 1
fi

# Connectivity guard. psql -w never prompts for a password: this platform's
# dev cluster uses trust auth, so pgadmin needs NO password at all. If the
# port answers but pgadmin cannot connect without a password, the port belongs
# to a foreign cluster (a system service, a container, another checkout): do
# not touch it, fail with a pointer to a free port. If pgadmin CAN connect
# (our own cluster, or a CI service container configured with trust auth and
# POSTGRES_USER=pgadmin), we use it as-is.
if ! psql -w -h 127.0.0.1 -p "$PGPORT" -U "$PGUSER" -d postgres -tAc "SELECT 1" >/dev/null 2>&1; then
  echo "ERROR: 127.0.0.1:$PGPORT is served by a PostgreSQL cluster this script cannot access as '$PGUSER' without a password." >&2
  echo "       This platform's dev cluster uses trust auth: pgadmin has no password." >&2
  echo "       Pick a free port instead, e.g.: PGPORT=5435 DB=\${DB:-bughunt} $0" >&2
  echo "       (remember to use the same PGPORT in backend/.env and backend/tests)" >&2
  exit 1
fi

TARGET_DB="${DB:-bughunt}"
PSQL="psql -w -h 127.0.0.1 -p $PGPORT -U $PGUSER -d postgres -v ON_ERROR_STOP=1"

if ! $PSQL -tAc "SELECT 1 FROM pg_database WHERE datname='$TARGET_DB'" | grep -q 1; then
  $PSQL -c "CREATE DATABASE $TARGET_DB"
fi

# REM-002 Wave 3: the new least-privilege roles are password-parameterized the
# same way scripts/ci_bootstrap_db.sh parameterizes the legacy ones, so a
# shared environment can sync real credentials into the dev cluster too.
ADMIN_API_PASSWORD="${ADMIN_API_PASSWORD:-admin_api_dev}"
EVALUATOR_APP_PASSWORD="${EVALUATOR_APP_PASSWORD:-evaluator_app_dev}"
GT_READER_PASSWORD="${GT_READER_PASSWORD:-gt_reader_dev}"
GT_AUTHOR_PASSWORD="${GT_AUTHOR_PASSWORD:-gt_author_dev}"

# Roles + schemas first (idempotent). Grants run after the migrations below.
$PSQL -d "$TARGET_DB" \
  -v admin_api_password="$ADMIN_API_PASSWORD" \
  -v evaluator_app_password="$EVALUATOR_APP_PASSWORD" \
  -v gt_reader_password="$GT_READER_PASSWORD" \
  -v gt_author_password="$GT_AUTHOR_PASSWORD" \
  -f - <<'SQL'
CREATE SCHEMA IF NOT EXISTS app;
CREATE SCHEMA IF NOT EXISTS gt;
CREATE SCHEMA IF NOT EXISTS audit;

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='app_api') THEN
    CREATE ROLE app_api LOGIN PASSWORD 'app_api_dev';
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='gt_admin') THEN
    CREATE ROLE gt_admin LOGIN PASSWORD 'gt_admin_dev';
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='scheduler') THEN
    CREATE ROLE scheduler LOGIN PASSWORD 'scheduler_dev';
  END IF;
END $$;

-- REM-002 Wave 3 least-privilege identities (same creation pattern as
-- scripts/ci_bootstrap_db.sh: psql variables, never spliced SQL strings).
SELECT format('CREATE ROLE admin_api LOGIN PASSWORD %L', :'admin_api_password') AS create_role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'admin_api') \gexec
SELECT format('CREATE ROLE evaluator_app LOGIN PASSWORD %L', :'evaluator_app_password') AS create_role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'evaluator_app') \gexec
SELECT format('CREATE ROLE gt_reader LOGIN PASSWORD %L', :'gt_reader_password') AS create_role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gt_reader') \gexec
SELECT format('CREATE ROLE gt_author LOGIN PASSWORD %L', :'gt_author_password') AS create_role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gt_author') \gexec
ALTER ROLE admin_api PASSWORD :'admin_api_password';
ALTER ROLE evaluator_app PASSWORD :'evaluator_app_password';
ALTER ROLE gt_reader PASSWORD :'gt_reader_password';
ALTER ROLE gt_author PASSWORD :'gt_author_password';

ALTER ROLE admin_api SET search_path = app;
ALTER ROLE evaluator_app SET search_path = app;
ALTER ROLE gt_reader SET search_path = gt;
ALTER ROLE gt_author SET search_path = gt, audit;
SQL

# Apply migrations between role creation and the grant block: the per-table
# grants below target tables that only the migrations create (gt.gt_bugs etc.
# do not exist in a fresh database at role-creation time). migrate.sh is
# tracked and idempotent, so re-running this script (or the later explicit
# migrate.sh invocations in conftest/run_dev.sh/CI/compose) is a no-op.
DB="$TARGET_DB" PGHOST=127.0.0.1 PGPORT="$PGPORT" PGUSER="$PGUSER" PGPASSWORD="${PGPASSWORD:-}" \
  bash "$REPO_ROOT/scripts/migrate.sh"

$PSQL -d "$TARGET_DB" <<'SQL'
GRANT USAGE ON SCHEMA app TO app_api, gt_admin, scheduler, admin_api, evaluator_app;
GRANT CREATE ON SCHEMA app TO gt_admin;
ALTER ROLE app_api SET search_path = app;
ALTER ROLE gt_admin SET search_path = app, gt;
ALTER ROLE scheduler SET search_path = app;

-- F-D-06/07 (DB-5): app_api must not hold TRUNCATE. Row-level triggers do not
-- fire for TRUNCATE, so a TRUNCATE grant would let the runtime role bypass the
-- append-only guards (score ledger 0002, workspace 0017, artifacts 0019) and
-- empty the tables. Grant explicit DML instead of ALL (which also drops
-- REFERENCES and TRIGGER); gt_admin and scheduler keep their existing grants.
-- The REVOKE makes this re-runnable: it strips the previously granted ALL from
-- existing databases before the narrowed grant re-adds DML only.
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA app FROM app_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO app_api;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA app FROM app_api;
-- Sequences accept only USAGE/SELECT/UPDATE (INSERT/DELETE are invalid
-- privilege types for sequences, and ALL means exactly these three).
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA app TO app_api;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA app TO gt_admin, scheduler;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA app TO gt_admin, scheduler;
GRANT USAGE ON SCHEMA gt TO gt_admin;
GRANT CREATE ON SCHEMA gt TO gt_admin;
GRANT SELECT ON ALL TABLES IN SCHEMA gt TO gt_admin;
GRANT INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA gt TO gt_admin;

GRANT USAGE ON SCHEMA audit TO app_api, gt_admin;
GRANT INSERT, SELECT ON ALL TABLES IN SCHEMA audit TO app_api, gt_admin;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA audit TO app_api, gt_admin;

-- F-D-06/07 (DB-5): mirror the narrowed app_api grants for future tables.
-- REVOKE first so re-running on a database bootstrapped by the old script
-- removes the stale GRANT ALL default instead of merging with it.
ALTER DEFAULT PRIVILEGES IN SCHEMA app REVOKE ALL ON TABLES FROM app_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA app REVOKE ALL ON SEQUENCES FROM app_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO app_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT ALL ON TABLES TO gt_admin, scheduler;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT ALL ON SEQUENCES TO gt_admin, scheduler;
ALTER DEFAULT PRIVILEGES IN SCHEMA gt GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO gt_admin;
ALTER DEFAULT PRIVILEGES IN SCHEMA audit GRANT INSERT, SELECT ON TABLES TO app_api, gt_admin;
ALTER DEFAULT PRIVILEGES IN SCHEMA audit GRANT USAGE, SELECT ON SEQUENCES TO app_api, gt_admin;

-- ===========================================================================
-- REM-002 Wave 3: least-privilege identities for the split processes.
-- This block is kept byte-identical between scripts/dev_db.sh and
-- scripts/ci_bootstrap_db.sh
-- (the two scripts are the single source of truth for grants, never the
-- migrations). Legacy app_api/gt_admin/scheduler grants above are untouched
-- (frozen until the Wave 5 revocation) except the app_api authorization
-- narrowing added by PR #71 review finding 2 (P1), directly below.
--
-- app_api authorization-surface narrowing (PR #71 review finding 2, P1): the
-- PUBLIC participant API process runs as app_api, and the DML quartet granted
-- above includes app.users, the table backing authorization. SQL execution
-- through the participant service could flip app.users.role to a staff role
-- without touching token_version and escalate. The narrowing runs AFTER the
-- general grant (order matters) and is REVOKE-first so re-running converges
-- instead of accumulating. The participant write surface this encodes was
-- verified against the code (the routers mounted in backend/app/
-- participant_app.py plus the modules they import, auth.router included):
--   app.users             UPDATE password_hash only, the first-password claim
--                         (routers/auth.py login). The INSERT INTO app.users
--                         in the same file rides auth.staff_router, mounted
--                         only by app.staff_app, so it is admin_api's surface.
--   app.sessions          SELECT/INSERT/UPDATE (login, refresh, logout,
--                         eviction, step-up); never DELETE, revocation is
--                         UPDATE revoked_at.
--   app.refresh_tokens    SELECT/INSERT/UPDATE (rotation and family
--                         revocation); never DELETE, retiring a token is
--                         UPDATE status.
--   app.feature_flags     SELECT only: runtime flags are read per request
--                         (app/feature_flags.py); writes are admin-plane
--                         (routers/admin.py), so no participant path exists.
--   app.schema_migrations SELECT only: scripts/migrate.sh (pgadmin) is the
--                         sole writer; the runtime only probes it (readyz).
-- Migration 0024 re-grants the full quartet while migrations run on a fresh
-- database; the end state still converges because both bootstrap scripts run
-- this grant block AFTER scripts/migrate.sh.
REVOKE INSERT, UPDATE, DELETE ON TABLE app.users FROM app_api;
-- Column-level UPDATE: role, token_version, email, name, tenant_id and every
-- other column stay unwritable. SELECT ... FOR UPDATE row locks (auth login
-- and refresh serialize on the users row, routers/auth.py:91/154) still work
-- because PostgreSQL permits FOR UPDATE with UPDATE privilege on at least one
-- column; pinned by the PR #71 escalation regressions in
-- backend/tests/test_db_role_grants.py.
GRANT UPDATE (password_hash) ON TABLE app.users TO app_api;
REVOKE DELETE ON TABLE app.refresh_tokens FROM app_api;
REVOKE DELETE ON TABLE app.sessions FROM app_api;
REVOKE INSERT, UPDATE, DELETE ON TABLE app.feature_flags FROM app_api;
REVOKE INSERT, UPDATE, DELETE ON TABLE app.schema_migrations FROM app_api;
-- Default privileges for app_api stay schema-wide (Postgres cannot scope them
-- per table), so future migration-created tables still receive the quartet
-- the runtime needs. Consequence: a NEW authorization-sensitive table is
-- writable by app_api from creation until this block re-runs; re-running this
-- script (idempotent) is the fix, and extending the list above is part of the
-- migration review, together with docs/implementation/REM-002/DB_ROLE_MATRIX.md.
--
-- admin_api (staff/admin API, app side): full DML quartet on app (the staff
-- process legitimately manages roles, password resets and session revocation;
-- app_api above is the narrowed participant variant, not a mirror anymore) +
-- audit writer. No gt privileges: the staff API reaches gt only through a
-- separate gt_author session.
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA app FROM admin_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO admin_api;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA app FROM admin_api;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA app TO admin_api;

-- evaluator_app (evaluator worker, app side): SELECT on every app table;
-- INSERT/UPDATE restricted to the worker's traced write set (job handlers
-- evaluate_submission/evaluate_level_submission/verify_flag/apply_review_
-- outcome/apply_test_results/release_feedback/refresh_leaderboard/dispatch_
-- outbox/create_review_item + jobs.py queue + the leader cycle: auto-submit,
-- fenced workspace submits, flow pointers/progress, artifact materialization/
-- lifecycle/git backfill, execution control/practice/judging/advisory).
-- Derived from the shipped SQL, not invented (spec section 4.6); a migration
-- that adds a write-set table must extend the explicit list here.
-- UPDATE on app.stages/app.teams exists for the row locks
-- (SELECT ... FOR UPDATE) in the flag/claim paths, not for data mutation.
-- DELETE exists exactly once in the trace: the REM-011 award-claim release
-- on review rejection (evaluator.py). Append-only tables
-- (score_ledger_entries, judging_passes, execution_results, ...) get INSERT
-- only - corrections are reversal rows, never in-place edits.
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA app FROM evaluator_app;
GRANT SELECT ON ALL TABLES IN SCHEMA app TO evaluator_app;
GRANT INSERT, UPDATE ON TABLE
  app.submissions, app.review_items, app.submission_scores, app.jobs,
  app.outbox_events, app.participant_pointers, app.participant_progress,
  app.artifact_manifests, app.execution_jobs, app.execution_leases,
  app.execution_capacity_state, app.submission_artifacts
  TO evaluator_app;
-- execution_sessions: UPDATE only (W23-R2-a B1). The worker leader cycle
-- SELECT ... FOR UPDATE + UPDATEs rows via destroy_sessions_for_workspace
-- (execution/practice.py:225/234) through the fenced-submit and
-- materialization chains; INSERT stays denied — sessions are admitted via
-- the HTTP route only (routers/execution.py) — canary-probed in the tests.
GRANT INSERT ON TABLE
  app.score_ledger_entries, app.award_claims, app.submission_flag_results,
  app.leaderboard_snapshots, app.artifact_objects, app.artifact_materializations,
  app.execution_results, app.execution_provenance, app.execution_job_events,
  app.execution_output_index, app.judging_passes, app.judging_verdicts
  TO evaluator_app;
GRANT UPDATE ON TABLE
  app.workspace_state, app.submission_artifacts, app.stages, app.teams,
  app.advisory_jobs, app.advisory_budget, app.execution_sessions
  TO evaluator_app;
GRANT DELETE ON TABLE app.award_claims TO evaluator_app;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA app FROM evaluator_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA app TO evaluator_app;

-- gt_reader (evaluator worker, GT side): SELECT only, and only on the four
-- tables the evaluator actually reads (matching candidates + flag hashes +
-- scoring points). gt_test_cases and gt_revisions stay invisible; the
-- evaluator never writes, creates or truncates anything in gt.
GRANT USAGE ON SCHEMA gt TO gt_reader;
GRANT SELECT ON TABLE gt.gt_bugs, gt.gt_aliases, gt.gt_locations, gt.gt_flags TO gt_reader;

-- gt_author (staff GT authoring + operator seed GT writes): SELECT/INSERT/
-- UPDATE on the five authoring tables. No DELETE/TRUNCATE/CREATE, no
-- gt_test_cases, no app privileges (challenge-version locking and audit
-- reads happen on the staff app session; gt_revisions is written by seed).
GRANT USAGE ON SCHEMA gt TO gt_author;
GRANT SELECT, INSERT, UPDATE ON TABLE
  gt.gt_bugs, gt.gt_locations, gt.gt_aliases, gt.gt_flags, gt.gt_revisions
  TO gt_author;

-- Audit writers (WAVE_PLAN section 8 amendment 4): every writing role gets
-- INSERT+SELECT on audit.entries (audit_write reads the previous chain hash
-- before inserting, audit.py) and USAGE/SELECT on audit.entries_seq.
GRANT USAGE ON SCHEMA audit TO admin_api, evaluator_app, gt_author;
GRANT INSERT, SELECT ON ALL TABLES IN SCHEMA audit TO admin_api, evaluator_app, gt_author;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA audit TO admin_api, evaluator_app, gt_author;

-- Default privileges mirror the explicit grants for objects created later by
-- the migration owner (pgadmin). gt_reader is the deliberate exception: new
-- gt tables must NOT become evaluator-readable by default (the allowlist is
-- exactly four named tables; a schema-wide default would have exposed
-- gt_test_cases when it was added). Extend gt_reader's explicit grant
-- consciously instead.
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO admin_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO admin_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT ON TABLES TO evaluator_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT USAGE, SELECT ON SEQUENCES TO evaluator_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA gt REVOKE ALL ON TABLES FROM gt_author;
-- W23-R1-a MINOR m2: gt_author deliberately gets NO default privileges on
-- future gt tables (unlike gt_admin's legacy auto-grant): a new gt table must
-- go through an explicit grant review, so the authoring surface cannot
-- silently expand.
ALTER DEFAULT PRIVILEGES IN SCHEMA audit GRANT INSERT, SELECT ON TABLES TO admin_api, evaluator_app, gt_author;
ALTER DEFAULT PRIVILEGES IN SCHEMA audit GRANT USAGE, SELECT ON SEQUENCES TO admin_api, evaluator_app, gt_author;
SQL

echo "Database $TARGET_DB ready on 127.0.0.1:$PGPORT (roles: app_api, admin_api, evaluator_app, gt_reader, gt_author, gt_admin, scheduler)"
