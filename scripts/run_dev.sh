#!/usr/bin/env bash
# Start the full local development stack (D0 profile):
#   1. PostgreSQL (auto-detected binaries) + roles/schemas
#   2. Migrations
#   3. Seed (dev-only demo data; pass --no-seed to skip)
#   4. API server (port RUN_DEV_PORT, default 8100) and the evaluator/GT worker.
#      REM-002: the API process holds NO gt credential (the gt engine is lazy
#      and only the worker/seed materialize it). The worker is the evaluator/GT
#      process; evaluator_worker.py is an alias entry point for the same loop.
#
# Usage: scripts/run_dev.sh [--no-seed] [--reset-seed]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Prefer the backend venv when it exists (backend/.venv), else python3.
if [ -z "${PYTHON:-}" ]; then
  if [ -x "$REPO_ROOT/backend/.venv/bin/python" ]; then
    PYTHON="$REPO_ROOT/backend/.venv/bin/python"
  else
    PYTHON="python3"
  fi
fi

# Single source of truth for the API port (PR #115 review follow-up): the
# uvicorn launch below binds it and wait_for_api probes
# http://127.0.0.1:$RUN_DEV_PORT/health. Keeping the pair on one variable
# stops the bind and the probe from drifting apart. Default 8100; override
# with RUN_DEV_PORT=... (resolved at call time like the RUN_DEV_HEALTH_*
# knobs, so tests and callers can retune it without re-sourcing).
RUN_DEV_PORT="${RUN_DEV_PORT:-8100}"

# ---------------------------------------------------------------------------
# wait_for_api: bounded /health retry for the tail of this script (AUD-034).
# The old `sleep 2; curl ... | head -c 400` had no retry, printed a 503 or
# degraded body verbatim and still exited 0 (head succeeded on whatever curl
# emitted), so a dead or degraded API looked like a working stack. Kept as a
# standalone function and reachable through the RUN_DEV_LIB=1 lib-mode guard
# below so scripts/tests/test_run_dev_health.sh can source this file and
# exercise the retry/JSON-verification logic with a stubbed curl, without
# booting the dev stack.
wait_for_api() {
  # Knobs resolve at call time so tests (and callers) can retune them
  # between invocations without re-sourcing this file.
  local attempts="${RUN_DEV_HEALTH_ATTEMPTS:-30}"
  local interval="${RUN_DEV_HEALTH_INTERVAL:-1}"
  # Probe target follows the shared RUN_DEV_PORT knob (the same variable the
  # uvicorn launch below binds), never a second hardcoded 8100.
  local port="${RUN_DEV_PORT:-8100}"
  # Startup grace before the first probe: uvicorn needs a moment to bind the
  # port even in the happy path (the old script's unconditional sleep 2). It
  # is deliberately NOT counted against the attempt budget.
  local grace="${RUN_DEV_HEALTH_GRACE:-2}"
  local attempt=1
  local body=""
  sleep "$grace"
  while [ "$attempt" -le "$attempts" ]; do
    # Reset the capture at the start of every attempt: the failure print
    # below must report the LAST attempt's body (empty when curl itself
    # failed), never a body left over from an earlier attempt.
    body=""
    # curl -f makes HTTP >=400 fail the attempt (a 503 degraded reply is NOT
    # a success); 2>/dev/null keeps connection errors quiet because the
    # captured body below is what gets verified. The verifier exits non-zero
    # on any parse problem or non-"ok" status, so an empty or non-JSON body
    # (proxy error page) is a failed attempt, never a crash or false success.
    if body="$(curl -fsS --max-time 2 "http://127.0.0.1:${port}/health" 2>/dev/null)" \
       && printf '%s' "$body" | "$PYTHON" -c '
import json, sys
try:
    payload = json.load(sys.stdin)
except Exception:
    sys.exit(1)  # non-JSON body: failed attempt, not a crash
sys.exit(0 if isinstance(payload, dict) and payload.get("status") == "ok" else 1)
'; then
      printf '%s\n' "$body"
      return 0
    fi
    attempt=$((attempt + 1))
    # No trailing sleep after the final attempt: the failure path stays at
    # exactly `attempts` probes, which the logic test asserts.
    if [ "$attempt" -le "$attempts" ]; then
      sleep "$interval"
    fi
  done
  # Cap the last-body echo to its first line / 200 chars (PR #115 review
  # F-5): a proxy error page can be a full HTML document and the raw dump
  # was noise in the terminal. Parameter expansions, not pipes, so the
  # failure path itself cannot trip pipefail/SIGPIPE. The real evidence
  # lives in the log files pointed to below.
  local last_body="${body%%$'\n'*}"
  last_body="${last_body%%$'\r'*}"
  last_body="${last_body:0:200}"
  {
    echo "ERROR: API did not become healthy after $attempts attempts (last body: ${last_body:-<empty>})."
    echo "       Inspect $REPO_ROOT/logs/api.log and $REPO_ROOT/logs/worker.log, or retry with a bigger budget:"
    echo "       RUN_DEV_HEALTH_ATTEMPTS=120 RUN_DEV_HEALTH_INTERVAL=2 scripts/run_dev.sh"
  } >&2
  return 1
}

# port_in_use PORT: succeeds (exit 0) when something is already LISTENing on the
# TCP port. run_dev.sh uses it to refuse to start a second API against a stale
# one: without this guard a uvicorn launched on an already-bound port fails to
# bind and exits, but the OLD server keeps answering /health, so wait_for_api
# sees "ok" and the script falsely reports success while the stale build is the
# one actually serving (the "site looks like an old version" failure).
port_in_use() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltn 2>/dev/null | grep -Eq "[:.]${port}([^0-9]|\$)"
  elif command -v lsof >/dev/null 2>&1; then
    lsof -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1
  else
    (exec 3<>"/dev/tcp/127.0.0.1/${port}") 2>/dev/null && { exec 3>&-; return 0; }
    return 1
  fi
}

# Lib mode (tests source this file to reuse wait_for_api without starting a
# stack): stop after the definitions, before dev_db.sh/migrate/seed/nohup.
if [ "${RUN_DEV_LIB:-0}" = "1" ]; then
  return 0 2>/dev/null || exit 0
fi

# Fail fast if a stale server already holds the API port (see port_in_use).
if port_in_use "$RUN_DEV_PORT"; then
  {
    echo "ERROR: TCP port $RUN_DEV_PORT is already in use, so a stale API server is almost certainly still running."
    echo "       Starting a second uvicorn would fail to bind and leave the OLD server answering /health,"
    echo "       which is exactly the 'site looks like an old version' failure this guard prevents."
    if command -v ss >/dev/null 2>&1; then
      echo "       Current listener(s) on :$RUN_DEV_PORT:"
      ss -ltnp 2>/dev/null | grep -E "[:.]${RUN_DEV_PORT}([^0-9]|\$)" || true
    fi
    echo "       Stop the stale process first (e.g. 'kill <pid>' above), then re-run, or pick another port:"
    echo "         RUN_DEV_PORT=8101 scripts/run_dev.sh"
  } >&2
  exit 1
fi

bash "$REPO_ROOT/scripts/dev_db.sh"
DB=bughunt PGUSER="${PGUSER:-pgadmin}" PGPASSWORD="${PGPASSWORD:-}" "$REPO_ROOT/scripts/migrate.sh"

SEED_ARGS=""
for a in "$@"; do
  [ "$a" = "--no-seed" ] && SEED_ARGS="skip"
  [ "$a" = "--reset-seed" ] && SEED_ARGS="--reset"
done
# Strip PYTHONPATH: foreign entries (e.g. a sourced ROS install) rank ahead of
# venv site-packages and can shadow the pinned dependencies.
if [ "${SEED_ARGS:-}" != "skip" ]; then
  (cd "$REPO_ROOT/backend" && env -u PYTHONPATH "$PYTHON" seed.py $SEED_ARGS)
fi

mkdir -p "$REPO_ROOT/logs"
(cd "$REPO_ROOT/backend" && nohup env -u PYTHONPATH "$PYTHON" -m uvicorn app.main:app --host 127.0.0.1 --port "$RUN_DEV_PORT" > "$REPO_ROOT/logs/api.log" 2>&1 &)
(cd "$REPO_ROOT/backend" && nohup env -u PYTHONPATH "$PYTHON" worker.py > "$REPO_ROOT/logs/worker.log" 2>&1 &)

# AUD-034: fail honestly — do not claim success unless /health reports
# status "ok"; a timeout or degraded API exits non-zero with log pointers.
wait_for_api || exit 1
echo "API: http://127.0.0.1:${RUN_DEV_PORT}  (logs: logs/api.log, logs/worker.log)"
echo "Evaluator/GT process: worker.py (evaluator_worker.py alias) - holds the gt credential"
