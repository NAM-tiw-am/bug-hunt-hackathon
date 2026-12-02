#!/usr/bin/env bash
# Bootstrap a CI PostgreSQL service container for the Bug Hunt CTF platform.
#
# Creates the database (if missing), the three schemas and the
# least-privilege roles (app_api, gt_admin, scheduler) with the same grants
# scripts/dev_db.sh applies locally. This is the single source of truth shared
# by the backend test shards and the e2e job in .github/workflows/ci.yml, so
# the grant block no longer lives in three places.
#
# The CI service container is already up and trusts pgadmin (POSTGRES_USER=
# pgadmin, POSTGRES_HOST_AUTH_METHOD=trust), so no password is used.
#
# The script is idempotent and password-parameterized so the compose db-init
# service can re-run it against a kept data volume: re-running creates only
# the missing objects and re-syncs the three role passwords from
# APP_API_PASSWORD / GT_ADMIN_PASSWORD / SCHEDULER_PASSWORD. The defaults
# below are the historical dev-only passwords; CI and the local test suite
# rely on them staying exactly these values.
#
# Usage:
#   PGPORT=5433 CI_DB=bughunt_test scripts/ci_bootstrap_db.sh
#   PGPORT=5433 CI_DB=bughunt     scripts/ci_bootstrap_db.sh
set -euo pipefail

PGPORT="${PGPORT:-5433}"
PGHOST="${PGHOST:-127.0.0.1}"
PGUSER="${PGUSER:-pgadmin}"
DB="${CI_DB:-${DB:-bughunt_test}}"
APP_API_PASSWORD="${APP_API_PASSWORD:-app_api_dev}"
GT_ADMIN_PASSWORD="${GT_ADMIN_PASSWORD:-gt_admin_dev}"
SCHEDULER_PASSWORD="${SCHEDULER_PASSWORD:-scheduler_dev}"

PSQL="psql -w -h $PGHOST -p $PGPORT -U $PGUSER"

# The database name is interpolated as a psql variable and rendered with
# %I (quoted identifier), never spliced into the SQL string, matching how
# the role passwords below are handled.
$PSQL -d postgres -v ON_ERROR_STOP=1 -v db="$DB" -f - <<'SQL'
SELECT EXISTS(SELECT 1 FROM pg_database WHERE datname = :'db') AS db_exists \gset
\if :db_exists
\else
SELECT format('CREATE DATABASE %I', :'db') AS create_db \gexec
\endif
SQL

$PSQL -d "$DB" -v ON_ERROR_STOP=1 \
  -v app_api_password="$APP_API_PASSWORD" \
  -v gt_admin_password="$GT_ADMIN_PASSWORD" \
  -v scheduler_password="$SCHEDULER_PASSWORD" \
  -f - <<'SQL'
CREATE SCHEMA IF NOT EXISTS app; CREATE SCHEMA IF NOT EXISTS gt; CREATE SCHEMA IF NOT EXISTS audit;
SELECT format('CREATE ROLE app_api LOGIN PASSWORD %L', :'app_api_password') AS create_role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_api') \gexec
SELECT format('CREATE ROLE gt_admin LOGIN PASSWORD %L', :'gt_admin_password') AS create_role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gt_admin') \gexec
SELECT format('CREATE ROLE scheduler LOGIN PASSWORD %L', :'scheduler_password') AS create_role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scheduler') \gexec
ALTER ROLE app_api PASSWORD :'app_api_password';
ALTER ROLE gt_admin PASSWORD :'gt_admin_password';
ALTER ROLE scheduler PASSWORD :'scheduler_password';
GRANT USAGE ON SCHEMA app TO app_api, gt_admin, scheduler;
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
SQL

echo "CI database $DB bootstrapped on $PGHOST:$PGPORT (roles: app_api, gt_admin, scheduler)"
