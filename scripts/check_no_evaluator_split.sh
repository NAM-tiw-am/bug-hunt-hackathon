#!/usr/bin/env bash
# REM-002 Wave 4 guard: EVALUATOR_SPLIT is dead. The variable was the pre-split
# acknowledgment that let the COMBINED app boot in production while holding the
# GT credential; the combined app (backend/app/main.py) was deleted in Wave 4,
# the participant app now REJECTS the variable outright (fail-closed startup),
# and no runtime manifest may set or reference it again.
#
# This script fails when the string EVALUATOR_SPLIT appears in a RUNTIME
# MANIFEST or SHIPPED CODE PATH:
#   - docker-compose.yml, Dockerfile, deploy/ (systemd units)
#   - scripts/ (*.sh, *.py runtime/launch scripts — NOT *.md docs)
#   - backend/ shipped code: backend/app/**/*.py and backend top-level modules
#     (worker.py, evaluator_worker.py, seed.py)
# except the precise allowlist below (files whose reference IS the enforcement
# or a documented historical/descriptive mention). The string may legitimately
# appear in DOCUMENTATION (*.md — plans, runbooks, review records) and git
# history; those are not scanned.
#
# backend/tests/** is not "shipped code" (never in a runtime container), but
# test files that reference the variable are allowlisted explicitly anyway so
# the guard stays honest about every occurrence in the repo tree.
#
# NOT scanned here: .github/workflows/ (agent E owns ci.yml and wires this
# guard into CI), frontend/** (covered by the participant artifact scan),
# challenge-app*/ and organizer/ (not platform runtime manifests).
#
# Usage:
#   scripts/check_no_evaluator_split.sh                  # grep guard only
#   scripts/check_no_evaluator_split.sh --compose-check  # + docker-compose.yml
#                                                       #   YAML assertions
# Exit status: 0 = clean, 1 = violation (message on stderr).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-}"
# Fail closed on unknown arguments (review R-5): a typo like --compose-checks
# used to degrade silently to the grep-only mode and exit 0.
case "$MODE" in
  ""|--compose-check) ;;
  *)
    echo "usage: $0 [--compose-check]" >&2
    echo "unknown argument: $MODE" >&2
    exit 2
    ;;
esac

fail() {
  echo "FAIL: $*" >&2
  echo "     (REM-002: EVALUATOR_SPLIT is retired; see docs/implementation/REM-002/WAVE_PLAN.md section 8 amendment 8)" >&2
  exit 1
}

# --- REM-002 split-stack presence probe -------------------------------------------
# This guard ships in the isolation-test-suites slice (slice 5), which lands
# BEFORE the backend process split it polices (slice 4). On a pre-split tree
# the guarded manifests legitimately still carry the retired shapes: the
# compose sets EVALUATOR_SPLIT on the combined api/worker, the worker
# entrypoint is the combined worker.py, and the Dockerfile defaults to
# app.main. There is nothing to police until the split lands, so probe
# docker-compose.yml for the split stack (a staff-api service running
# app.staff_app) and DEFER loudly with exit 0 instead of failing; every
# assertion below stays active the moment the split merges into main and this
# branch is updated with it.
if ! grep -qE '^  staff-api:' "$REPO_ROOT/docker-compose.yml" 2>/dev/null \
   || ! grep -q 'app\.staff_app:app' "$REPO_ROOT/docker-compose.yml" 2>/dev/null; then
  echo "DEFERRED: docker-compose.yml does not define the REM-002 split stack (no staff-api"
  echo "          service / app.staff_app entrypoint). The pre-split manifests still carry"
  echo "          EVALUATOR_SPLIT and the combined entrypoints by design; this guard"
  echo "          activates when the backend process split (slice 4) merges into main and"
  echo "          this branch is updated with it. Nothing was asserted in this run."
  exit 0
fi

# --- allowlist -------------------------------------------------------------------
# Files where the string may appear, with the reason. Shipped-code entries are
# additionally bounded by an EXACT occurrence count, so a NEW reference (not
# just a file) forces a conscious allowlist update in this script.
#   backend/app/config.py  : the participant fail-closed forbid list must NAME
#                            the variable to reject it (1 live reference),
#                            plus two deletion-history docstring/comment
#                            mentions (the Settings field-deletion note and
#                            the validate_production_config docstring). The
#                            orphaned combined gate
#                            (validate_combined_app_production_config) was
#                            removed in the Wave 5 legacy cleanup; its
#                            3 references are gone — the count dropped 7 -> 3
#                            in that PR and must never rise again.
#   scripts/verify_split.py : the REM-002 evidence tool DELEGATES this guard
#                            (check [e]) and must NAME the variable to
#                            describe what it verifies — 3 descriptive
#                            mentions (docstring, check docstring, PASS
#                            evidence), never a config read. Bounded by count.
#   backend/seed.py        : the gt_process_split readiness item's DESCRIPTION
#                            text ("boots without the EVALUATOR_SPLIT
#                            acknowledgment") — descriptive, never a config read.
#   backend/tests/*        : the forbidden-env fail-closed tests and the
#                            retired-acknowledgment sentinel tests
#                            (test_config.py), the pytest env scrub
#                            (conftest.py), the isolation and gt-isolation
#                            references. Tests evolve freely.
ALLOWED_FILES="backend/app/config.py backend/seed.py scripts/verify_split.py backend/tests/conftest.py backend/tests/test_config.py backend/tests/test_process_isolation.py backend/tests/test_gt_isolation.py"
ALLOWED_COUNT_BACKEND_APP_CONFIG=3
ALLOWED_COUNT_BACKEND_SEED=1
ALLOWED_COUNT_SCRIPTS_VERIFY_SPLIT=3

count_occurrences() {
  # grep exits 1 on no-match; tolerate it (pipefail would otherwise abort).
  { grep -o "EVALUATOR_SPLIT" "$1" 2>/dev/null || true; } | wc -l | tr -d ' '
}

# --- 1. grep guard: runtime manifests + shipped code -----------------------------
violations=0

scan_file() {
  local file="$1"
  local rel="${file#"$REPO_ROOT"/}"
  local n
  n="$(count_occurrences "$file")"
  [ "$n" -eq 0 ] && return 0
  case " $ALLOWED_FILES " in
    *" $rel "*)
      # Allowlisted file: bound the shipped-code ones by exact count.
      case "$rel" in
        backend/app/config.py)
          if [ "$n" -ne "$ALLOWED_COUNT_BACKEND_APP_CONFIG" ]; then
            echo "FAIL: $rel has $n EVALUATOR_SPLIT occurrences (allowlist expects exactly $ALLOWED_COUNT_BACKEND_APP_CONFIG)." >&2
            echo "      A new reference to the retired variable was added to shipped config code;" >&2
            echo "      remove it or consciously update this script's allowlist." >&2
            violations=$((violations + 1))
          fi
          ;;
        backend/seed.py)
          if [ "$n" -ne "$ALLOWED_COUNT_BACKEND_SEED" ]; then
            echo "FAIL: $rel has $n EVALUATOR_SPLIT occurrences (allowlist expects exactly $ALLOWED_COUNT_BACKEND_SEED)." >&2
            violations=$((violations + 1))
          fi
          ;;
        scripts/verify_split.py)
          if [ "$n" -ne "$ALLOWED_COUNT_SCRIPTS_VERIFY_SPLIT" ]; then
            echo "FAIL: $rel has $n EVALUATOR_SPLIT occurrences (allowlist expects exactly $ALLOWED_COUNT_SCRIPTS_VERIFY_SPLIT)." >&2
            violations=$((violations + 1))
          fi
          ;;
      esac
      ;;
    *)
      echo "FAIL: EVALUATOR_SPLIT appears in $rel ($n occurrence(s))." >&2
      violations=$((violations + 1))
      ;;
  esac
}

# Top-level runtime manifests.
for manifest in docker-compose.yml Dockerfile scripts/run_dev.sh; do
  [ -f "$REPO_ROOT/$manifest" ] && scan_file "$REPO_ROOT/$manifest"
done

# Everything under deploy/ (systemd units and any future drop-in manifests);
# markdown documentation is exempt.
while IFS= read -r -d '' file; do
  scan_file "$file"
done < <(find "$REPO_ROOT/deploy" -type f ! -name '*.md' -print0 2>/dev/null)

# Runtime scripts (shell + python) under scripts/ (RECURSIVE — REM-002 review
# L-7: -maxdepth 1 let future scripts under scripts/tests/ and
# scripts/architecture/ escape the guard), minus this guard itself and
# markdown docs.
while IFS= read -r -d '' file; do
  [ "$file" = "$REPO_ROOT/scripts/check_no_evaluator_split.sh" ] && continue
  scan_file "$file"
done < <(find "$REPO_ROOT/scripts" -type f \( -name '*.sh' -o -name '*.py' \) -print0 2>/dev/null)

# Shipped backend code: the app package and top-level modules (entrypoints,
# seed). Tests are covered by the allowlist above.
while IFS= read -r -d '' file; do
  scan_file "$file"
done < <(find "$REPO_ROOT/backend" -maxdepth 1 -type f -name '*.py' -print0 2>/dev/null)
while IFS= read -r -d '' file; do
  scan_file "$file"
done < <(find "$REPO_ROOT/backend/app" -type f -name '*.py' -print0 2>/dev/null)

if [ "$violations" -ne 0 ]; then
  fail "$violations runtime manifest / shipped-code reference(s) to EVALUATOR_SPLIT (details above)"
fi
echo "OK: no EVALUATOR_SPLIT in runtime manifests or shipped code paths (allowlisted enforcement references verified by count)."

# --- 2. compose structural assertions (docker not required) ----------------------
if [ "$MODE" = "--compose-check" ]; then
  python3 - "$REPO_ROOT" <<'PYEOF'
import re
import sys

import yaml

repo = sys.argv[1]
errors = []


def check(condition, message):
    if not condition:
        errors.append(message)


compose = yaml.safe_load(open(f"{repo}/docker-compose.yml", encoding="utf-8"))
services = compose.get("services", {})

API_ENV_ALLOWED = {
    "DATABASE_URL_APP",
    "ENVIRONMENT",
    "PROFILE",
    "FRONTEND_ORIGIN",
    "JWT_SECRET",
    "VERIFICATION_SECRET",
    # STAFF_PORTAL_URL: the user-facing portal link rendered by the login
    # handoff (mirrors the systemd participant unit); a browser destination,
    # not a process path or credential.
    "STAFF_PORTAL_URL",
}
# PR-71 review F2/D-005: the staff portal signs with its OWN root
# (JWT_SECRET_STAFF) and every process that writes audit/receipt material
# carries VERIFICATION_SECRET. The staff service deliberately has NO plain
# JWT_SECRET (the participant signing root) — the whole point of the
# per-portal key separation is that the two API planes cannot verify each
# other's tokens.
STAFF_ENV_ALLOWED = {
    "DATABASE_URL_APP",
    "ENVIRONMENT",
    "PROFILE",
    "FRONTEND_ORIGIN",
    "JWT_SECRET_STAFF",
    "VERIFICATION_SECRET",
    "DATABASE_URL_GT",
}
# Decision D-005, executed (PR-71 review): the evaluator's keyed outputs
# (receipt codes, flag hashes, audit-chain links, execution receipts) derive
# from the VERIFICATION chain, so the worker carries VERIFICATION_SECRET and
# MUST NOT carry JWT_SECRET at all — the JWT root is API-plane business and
# keeping it in the worker env would preserve the exact cross-plane key
# exposure D-005 records. FRONTEND_ORIGIN stays forbidden (the evaluator has
# no HTTP surface).
WORKER_ENV_ALLOWED = {"DATABASE_URL_APP", "DATABASE_URL_GT", "ENVIRONMENT", "VERIFICATION_SECRET"}


def dsn_role(raw):
    """Role name from a (possibly ${VAR:-default} interpolated) DSN string."""
    match = re.match(r"[a-z+]+://([^:/@]+)", raw or "")
    return match.group(1) if match else ""


# --- api: participant app, reduced env, loopback-only published port -----------
api = services.get("api")
check(api is not None, "compose: no 'api' service")
if api:
    env = dict(api.get("environment", {}) or {})
    extra = sorted(set(env) - API_ENV_ALLOWED)
    check(not extra, f"compose api: env carries non-participant variables: {extra}")
    for forbidden in ("DATABASE_URL_GT", "EVALUATOR_SPLIT", "DATABASE_URL_ADMIN"):
        check(forbidden not in env, f"compose api: forbidden variable {forbidden} in env (participant app must fail closed on it — never set it)")
    check(dsn_role(env.get("DATABASE_URL_APP", "")) == "app_api", f"compose api: DATABASE_URL_APP role must be app_api (got {dsn_role(env.get('DATABASE_URL_APP', ''))!r})")
    entrypoint = api.get("entrypoint")
    if entrypoint is not None:
        joined = " ".join(entrypoint)
        check("app.participant_app:app" in joined, "compose api: entrypoint override does not target app.participant_app:app")
    for published in api.get("ports", []) or []:
        check(str(published).startswith("127.0.0.1:"), f"compose api: published port {published} must bind loopback only")
    # PR-71 review finding 5: the participant container probes READINESS
    # (/readyz: schema + jobs + feature_flags), not just liveness (/health),
    # so a half-migrated schema cannot look "healthy" while failing requests.
    api_healthcheck = " ".join(api.get("healthcheck", {}).get("test", []) or [])
    check("/readyz" in api_healthcheck, "compose api: healthcheck must probe /readyz (readiness, not liveness)")

# --- staff-api: own credentials, NO published port, /readyz healthcheck --------
staff = services.get("staff-api")
check(staff is not None, "compose: no 'staff-api' service")
if staff:
    entrypoint = " ".join(staff.get("entrypoint", []) or [])
    check("app.staff_app:app" in entrypoint, f"compose staff-api: entrypoint must run app.staff_app:app (got {entrypoint!r})")
    check("ports" not in staff, "compose staff-api: must NOT publish any port (internal compose network only; the admin-origin gateway is the sole route in)")
    env = dict(staff.get("environment", {}) or {})
    extra = sorted(set(env) - STAFF_ENV_ALLOWED)
    check(not extra, f"compose staff-api: env carries unexpected variables: {extra}")
    check(dsn_role(env.get("DATABASE_URL_APP", "")) == "admin_api", f"compose staff-api: DATABASE_URL_APP role must be admin_api (got {dsn_role(env.get('DATABASE_URL_APP', ''))!r})")
    check(dsn_role(env.get("DATABASE_URL_GT", "")) == "gt_author", f"compose staff-api: DATABASE_URL_GT role must be gt_author (got {dsn_role(env.get('DATABASE_URL_GT', ''))!r})")
    healthcheck = " ".join(staff.get("healthcheck", {}).get("test", []) or [])
    check("/readyz" in healthcheck, "compose staff-api: healthcheck must probe /readyz")
    staff_cors = str(env.get("FRONTEND_ORIGIN", ""))
    check(staff_cors.startswith("${STAFF_FRONTEND_ORIGIN:?"), "compose staff-api: FRONTEND_ORIGIN must use the required-variable form ${STAFF_FRONTEND_ORIGIN:?...} (REM-002 review L-3: no silent fallback to the participant origin)")
    # PR-71 review F2: the staff service signs with JWT_SECRET_STAFF and must
    # never carry the PARTICIPANT root; required-variable form, no literals.
    check("JWT_SECRET" not in env, "compose staff-api: must NOT carry JWT_SECRET (the participant signing root; staff signs with JWT_SECRET_STAFF — PR-71 review F2)")
    check(str(env.get("JWT_SECRET_STAFF", "")).startswith("${JWT_SECRET_STAFF:?"), "compose staff-api: JWT_SECRET_STAFF must use the required-variable form ${JWT_SECRET_STAFF:?...} (no literal or dev-default secret in the manifest)")
    check(str(env.get("VERIFICATION_SECRET", "")).startswith("${VERIFICATION_SECRET:?"), "compose staff-api: VERIFICATION_SECRET must use the required-variable form ${VERIFICATION_SECRET:?...}")

# --- worker: the REAL evaluator entrypoint on its pinned identities ------------
worker = services.get("worker")
check(worker is not None, "compose: no 'worker' service")
if worker:
    entrypoint = worker.get("entrypoint", [])
    check(list(entrypoint) == ["python", "evaluator_worker.py"], f"compose worker: entrypoint must be ['python', 'evaluator_worker.py'] (got {entrypoint!r})")
    env = dict(worker.get("environment", {}) or {})
    extra = sorted(set(env) - WORKER_ENV_ALLOWED)
    check(not extra, f"compose worker: env carries unexpected variables: {extra}")
    # Decision D-005, executed (PR-71 review): the worker's keyed outputs
    # derive from VERIFICATION_SECRET, not the JWT root — JWT_SECRET is
    # FORBIDDEN here now (it was required pre-split; keeping it would defeat
    # the point of the split).
    check("JWT_SECRET" not in env, "compose worker: JWT_SECRET must NOT be set (decision D-005: the worker's receipt/flag/audit key families derive from VERIFICATION_SECRET; the JWT root is API-plane business)")
    check(
        str(env.get("VERIFICATION_SECRET", "")).startswith("${VERIFICATION_SECRET:?"),
        "compose worker: VERIFICATION_SECRET must use the required-variable form ${VERIFICATION_SECRET:?...} (no literal or dev-default secret in the manifest)",
    )
    check("FRONTEND_ORIGIN" not in env, "compose worker: the evaluator has no HTTP surface (no FRONTEND_ORIGIN)")
    check(dsn_role(env.get("DATABASE_URL_APP", "")) == "evaluator_app", f"compose worker: DATABASE_URL_APP role must be evaluator_app (got {dsn_role(env.get('DATABASE_URL_APP', ''))!r})")
    check(dsn_role(env.get("DATABASE_URL_GT", "")) == "gt_reader", f"compose worker: DATABASE_URL_GT role must be gt_reader (got {dsn_role(env.get('DATABASE_URL_GT', ''))!r})")

# --- db-init: bootstrap re-syncs every runtime role password -------------------
dbinit = services.get("db-init")
check(dbinit is not None, "compose: no 'db-init' service")
if dbinit:
    env = dict(dbinit.get("environment", {}) or {})
    for password_var in (
        "APP_API_PASSWORD",
        "ADMIN_API_PASSWORD",
        "EVALUATOR_APP_PASSWORD",
        "GT_READER_PASSWORD",
        "GT_AUTHOR_PASSWORD",
    ):
        check(password_var in env, f"compose db-init: {password_var} missing (ci_bootstrap_db.sh re-syncs the role password from it)")
    bootstrap = " ".join(dbinit.get("entrypoint", []) or [])
    check("ci_bootstrap_db.sh" in bootstrap, "compose db-init: must run scripts/ci_bootstrap_db.sh (the role creator)")

# --- the db owner password is fail-closed (REM-002 review M-18) -----------------
postgres = services.get("postgres")
if postgres:
    pg_env = dict(postgres.get("environment", {}) or {})
    pw = str(pg_env.get("POSTGRES_PASSWORD", ""))
    check(pw.startswith("${POSTGRES_PASSWORD:?"), "compose postgres: POSTGRES_PASSWORD must use the required-variable form ${POSTGRES_PASSWORD:?...} (pgadmin owns the schemas; no dev-default owner credential)")

# --- nothing anywhere sets the retired acknowledgment ---------------------------
for name, service in services.items():
    env = dict(service.get("environment", {}) or {})
    check("EVALUATOR_SPLIT" not in env, f"compose {name}: EVALUATOR_SPLIT set in environment — retired in Wave 4")

# --- Dockerfile default process is the participant app --------------------------
dockerfile = open(f"{repo}/Dockerfile", encoding="utf-8").read()
entrypoint_line = next((line for line in dockerfile.splitlines() if line.startswith("ENTRYPOINT")), "")
check("app.participant_app:app" in entrypoint_line, f"Dockerfile: ENTRYPOINT must default to app.participant_app:app (got {entrypoint_line!r})")
check("app.main" not in dockerfile, "Dockerfile: references app.main — the combined shim was deleted in Wave 4")

if errors:
    print("FAIL: docker-compose.yml/Dockerfile split-model assertions failed:", file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    sys.exit(1)
print("OK: docker-compose.yml + Dockerfile match the REM-002 Wave 4 process/credential model "
      "(api=participant/app_api with no GT env; staff-api=staff/admin_api+gt_author with no published port; "
      "worker=evaluator_worker.py on evaluator_app+gt_reader; db-init syncs all runtime role passwords).")
PYEOF
fi
