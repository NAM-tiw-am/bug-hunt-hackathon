#!/usr/bin/env bash
# Bootstrap a CI PostgreSQL service container for the Bug Hunt CTF platform.
#
# Creates the database, the three schemas (app, gt, audit) and the
# least-privilege roles (app_api, gt_admin, scheduler) with the same grants
# scripts/dev_db.sh applies locally. This is the single source of truth shared
# by the backend test shards and the e2e job in .github/workflows/ci.yml, so
# the grant block no longer lives in three places.
#
# The CI service container is already up and trusts pgadmin (POSTGRES_USER=
# pgadmin, POSTGRES_HOST_AUTH_METHOD=trust), so no password is used.
#
# Usage:
#   PGPORT=5433 CI_DB=bughunt_test scripts/ci_bootstrap_db.sh
#   PGPORT=5433 CI_DB=bughunt     scripts/ci_bootstrap_db.sh
set -euo pipefail

PGPORT="${PGPORT:-5433}"
PGHOST="${PGHOST:-127.0.0.1}"
PGUSER="${PGUSER:-pgadmin}"
DB="${CI_DB:-${DB:-bughunt_test}}"

PSQL="psql -w -h $PGHOST -p $PGPORT -U $PGUSER -d postgres -v ON_ERROR_STOP=1"

$PSQL -c "CREATE DATABASE $DB"
$PSQL -d "$DB" -f - <<'SQL'
CREATE SCHEMA app; CREATE SCHEMA gt; CREATE SCHEMA audit;
CREATE ROLE app_api LOGIN PASSWORD 'app_api_dev';
CREATE ROLE gt_admin LOGIN PASSWORD 'gt_admin_dev';
CREATE ROLE scheduler LOGIN PASSWORD 'scheduler_dev';
GRANT USAGE ON SCHEMA app TO app_api, gt_admin, scheduler;
GRANT CREATE ON SCHEMA app TO gt_admin;
ALTER ROLE app_api SET search_path = app;
ALTER ROLE gt_admin SET search_path = app, gt;
ALTER ROLE scheduler SET search_path = app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA app TO app_api, gt_admin, scheduler;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA app TO app_api, gt_admin, scheduler;
GRANT USAGE ON SCHEMA gt TO gt_admin;
GRANT CREATE ON SCHEMA gt TO gt_admin;
GRANT SELECT ON ALL TABLES IN SCHEMA gt TO gt_admin;
GRANT INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA gt TO gt_admin;
GRANT USAGE ON SCHEMA audit TO app_api, gt_admin;
GRANT INSERT, SELECT ON ALL TABLES IN SCHEMA audit TO app_api, gt_admin;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA audit TO app_api, gt_admin;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT ALL ON TABLES TO app_api, gt_admin, scheduler;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT ALL ON SEQUENCES TO app_api, gt_admin, scheduler;
ALTER DEFAULT PRIVILEGES IN SCHEMA gt GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO gt_admin;
ALTER DEFAULT PRIVILEGES IN SCHEMA audit GRANT INSERT, SELECT ON TABLES TO app_api, gt_admin;
ALTER DEFAULT PRIVILEGES IN SCHEMA audit GRANT USAGE, SELECT ON SEQUENCES TO app_api, gt_admin;
SQL

echo "CI database $DB bootstrapped on $PGHOST:$PGPORT (roles: app_api, gt_admin, scheduler)"