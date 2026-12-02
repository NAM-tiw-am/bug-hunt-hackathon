#!/usr/bin/env bash
# Apply pending SQL migrations in order. Tracked in app.schema_migrations.
# Usage: scripts/migrate.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PGPORT="${PGPORT:-5434}"
PGHOST="${PGHOST:-127.0.0.1}"
PGUSER="${PGUSER:-pgadmin}"   # migrations run as the database owner (DDL); runtime roles never migrate
PGPASSWORD="${PGPASSWORD:-}"
# Same binary discovery as scripts/dev_db.sh: PG_BIN, then ../tools/pg17/bin,
# then initdb on PATH, then the newest /usr/lib/postgresql/*/bin.
if [ -z "${PG_BIN:-}" ]; then
  if [ -x "$REPO_ROOT/../tools/pg17/bin/psql" ]; then
    PG_BIN="$REPO_ROOT/../tools/pg17/bin"
  elif command -v psql >/dev/null 2>&1; then
    PG_BIN="$(dirname "$(command -v psql)")"
  else
    PG_BIN="$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -n 1)"
  fi
fi
if [ -z "$PG_BIN" ] || [ ! -x "$PG_BIN/psql" ]; then
  echo "ERROR: no psql found. Install PostgreSQL or set PG_BIN=/path/to/postgres/bin." >&2
  exit 1
fi
export PATH="$PG_BIN:$PATH"
export PGHOST PGPORT PGUSER PGPASSWORD

DB="${DB:-bughunt}"
MIGDIR="$REPO_ROOT/backend/migrations"

run_sql() { psql -w -d "$DB" -v ON_ERROR_STOP=1 -q "$@"; }

# Self-bootstrap the schemas (the same set dev_db.sh and the CI pre-step
# create): without this, migrate.sh alone against a bare database dies on the
# first statement because the app/gt/audit schemas only exist via those
# bootstrap paths (finding F-C-26).
run_sql -c "CREATE SCHEMA IF NOT EXISTS app; CREATE SCHEMA IF NOT EXISTS gt; CREATE SCHEMA IF NOT EXISTS audit" >/dev/null

run_sql -c "CREATE TABLE IF NOT EXISTS app.schema_migrations (filename TEXT PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())" >/dev/null

# F-D-08: apply every pending migration in ONE psql session so that
#   * a session-level advisory lock serializes concurrent migrate.sh runs, and
#   * each migration and its schema_migrations row commit in one transaction.
# A failure aborts the session (ON_ERROR_STOP), rolls the open transaction back
# and releases the lock on disconnect. Files that already manage their own
# transaction (BEGIN/COMMIT) still apply atomically; the outer COMMIT is then a
# harmless no-op for them.
LOCK_KEY="${MIGRATE_LOCK_KEY:-8675309}"
SCRIPT="$(mktemp)"
{
  echo "SELECT pg_advisory_lock($LOCK_KEY);"
  for f in "$MIGDIR"/*.sql; do
    name="$(basename "$f")"
    printf '%s\n' "SELECT EXISTS(SELECT 1 FROM app.schema_migrations WHERE filename='$name') AS applied \\gset"
    printf '%s\n' '\if :applied'
    printf '%s\n' "\\echo skipping $name"
    printf '%s\n' '\else'
    printf '%s\n' "\\echo applying $name"
    printf '%s\n' 'BEGIN;'
    cat "$f"
    printf '%s\n' "INSERT INTO app.schema_migrations (filename) VALUES ('$name');"
    printf '%s\n' 'COMMIT;'
    printf '%s\n' '\endif'
  done
  echo "SELECT pg_advisory_unlock($LOCK_KEY);"
} >"$SCRIPT"

OUT="$(mktemp)"
if ! psql -w -d "$DB" -v ON_ERROR_STOP=1 -q -f "$SCRIPT" >"$OUT" 2>&1; then
  # A failed migration must fail the run (and the open transaction/lock are
  # released by the disconnect); surface the psql output for diagnosis.
  cat "$OUT" >&2
  rm -f "$OUT" "$SCRIPT"
  exit 1
fi
cat "$OUT"
applied=$(grep -c '^applying' "$OUT" || true)
rm -f "$OUT" "$SCRIPT"
echo "migrations applied: $applied"
