#!/usr/bin/env bash
# Logic verification for scripts/run_dev.sh wait_for_api (AUD-034, no live stack).
#
# Run directly: bash scripts/tests/test_run_dev_health.sh
# Not collected by pytest (mirrors scripts/tests/test_drain_logic.py, which
# ci.yml's backend-e2e job executes directly).
#
# Sources scripts/run_dev.sh with RUN_DEV_LIB=1 (lib mode returns right after
# the function definitions, before dev_db.sh/migrate/seed/nohup, so nothing
# in the stack is started) and stubs curl with a tiny bash script placed
# first on PATH: it writes a canned body to stdout, exits a chosen code
# (0 = HTTP 200, 7 = connection refused, 22 = curl -f HTTP >=400) and logs
# every invocation so the test can assert exact probe counts.
# RUN_DEV_HEALTH_ATTEMPTS / RUN_DEV_HEALTH_INTERVAL / RUN_DEV_HEALTH_GRACE
# are set tiny so the whole run stays well under 10 seconds.
#
# Cases: immediate ok; retry-then-ok (exact probe count proves retrying);
# bounded exhaustion (exit 1 after exactly N attempts, error names the log
# pointers); degraded-JSON / HTTP-503 / non-JSON rejection (the JSON status
# field is verified, not just curl's exit code); caller semantics (returns 0
# on success, `wait_for_api || exit 1` callers exit 1 on failure);
# RUN_DEV_PORT override (the probe URL follows the knob); failure-print
# truncation (the last body is capped to its first line, 200 chars).
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DEV="$SCRIPT_DIR/../run_dev.sh"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

STUB_LOG="$WORK/curl_calls.log"
STUB_ARGS_LOG="$WORK/curl_args.log"
STUB_COUNT="$WORK/curl_count"
: > "$STUB_LOG"
: > "$STUB_ARGS_LOG"
echo 0 > "$STUB_COUNT"

# curl test double. Behavior is driven by env vars so each case reprograms
# it without rewriting the file:
#   CURL_STUB_BODY       canned stdout payload (the "/health" body)
#   CURL_STUB_EXIT       exit code on the normal path
#   CURL_STUB_FAIL_FIRST first N invocations exit CURL_STUB_FAIL_EXIT instead
#   CURL_STUB_FAIL_EXIT  exit code used during the fail-first window
# Every invocation appends its sequence number to $CURL_STUB_LOG, its full
# argument list to $CURL_STUB_ARGS_LOG (so asserts can check the probe URL),
# and bumps the $CURL_STUB_COUNT tally for exact invocation-count asserts.
cat > "$WORK/curl" <<'STUB'
#!/usr/bin/env bash
n="$(($(cat "$CURL_STUB_COUNT" 2>/dev/null || echo 0) + 1))"
printf '%s\n' "$n" > "$CURL_STUB_COUNT"
printf '%s\n' "$n" >> "$CURL_STUB_LOG"
printf '%s\n' "$*" >> "$CURL_STUB_ARGS_LOG"
if [ "$n" -le "${CURL_STUB_FAIL_FIRST:-0}" ]; then
  exit "${CURL_STUB_FAIL_EXIT:-7}"
fi
printf '%s' "${CURL_STUB_BODY:-}"
exit "${CURL_STUB_EXIT:-0}"
STUB
chmod +x "$WORK/curl"
export PATH="$WORK:$PATH"

export CURL_STUB_LOG="$STUB_LOG"
export CURL_STUB_ARGS_LOG="$STUB_ARGS_LOG"
export CURL_STUB_COUNT="$STUB_COUNT"
# Tiny knobs: bounded loops stay fast, the startup grace is skipped.
export RUN_DEV_HEALTH_INTERVAL="0.05"
export RUN_DEV_HEALTH_GRACE="0"

# Lib mode: define the functions, skip dev_db.sh/migrate/seed/nohup.
export RUN_DEV_LIB=1
# shellcheck disable=SC1091
source "$RUN_DEV"
unset RUN_DEV_LIB
# run_dev.sh imposes `set -euo pipefail` on sourcing; keep -u but drop -e so
# the explicit asserts below control failure reporting (failing case name).
set +e

if [ "$(type -t wait_for_api)" != "function" ]; then
  echo "FAIL [source]: wait_for_api not defined after sourcing run_dev.sh in lib mode" >&2
  exit 1
fi

fail() {
  # fail <case> <detail>: report the failing case by name, exit non-zero.
  echo "FAIL [$1]: $2" >&2
  exit 1
}

reset_stub() {
  rm -f "$STUB_COUNT"
  : > "$STUB_LOG"
  : > "$STUB_ARGS_LOG"
}

stub_calls() {
  cat "$STUB_COUNT" 2>/dev/null || echo 0
}

assert_rc() {
  # assert_rc <case> <expected> <actual>
  [ "$2" = "$3" ] || fail "$1" "expected wait_for_api exit $2, got $3"
}

assert_calls() {
  # assert_calls <case> <expected>
  local got
  got="$(stub_calls)"
  [ "$got" = "$2" ] || fail "$1" "expected curl stub invoked $2 time(s), got $got"
}

assert_out_contains() {
  # assert_out_contains <case> <haystack> <needle>
  case "$2" in
    *"$3"*) ;;
    *) fail "$1" "output does not contain '$3'; got: $2" ;;
  esac
}

OK_BODY='{"status":"ok","database_app":"up"}'

# Case 1: healthy immediately -> exit 0, body printed, exactly one probe.
export CURL_STUB_EXIT=0
export CURL_STUB_BODY="$OK_BODY"
export CURL_STUB_FAIL_FIRST=0
export CURL_STUB_FAIL_EXIT=7
export RUN_DEV_HEALTH_ATTEMPTS=6
reset_stub
out="$(wait_for_api)"; rc=$?
assert_rc "case1_healthy_immediate" 0 "$rc"
assert_out_contains "case1_healthy_immediate" "$out" '"status":"ok"'
assert_calls "case1_healthy_immediate" 1
echo "case1 ok: healthy immediately -> exit 0, body printed, exactly 1 probe"

# Case 2: first 2 attempts connection-refused (exit 7), then ok -> exit 0
# after exactly 3 probes (retried, and stopped at the first success).
export CURL_STUB_FAIL_FIRST=2
export CURL_STUB_FAIL_EXIT=7
export CURL_STUB_EXIT=0
export CURL_STUB_BODY="$OK_BODY"
export RUN_DEV_HEALTH_ATTEMPTS=6
reset_stub
out="$(wait_for_api)"; rc=$?
assert_rc "case2_retry_then_ok" 0 "$rc"
assert_out_contains "case2_retry_then_ok" "$out" '"status":"ok"'
assert_calls "case2_retry_then_ok" 3
echo "case2 ok: 2 refusals then ok -> exit 0 after exactly 3 probes (retry proven)"

# Case 3: always connection-refused -> exit 1 after exactly the bounded
# attempt count, and the stderr error names the log pointers + the knob.
export CURL_STUB_FAIL_FIRST=0
export CURL_STUB_EXIT=7
export CURL_STUB_BODY=''
export RUN_DEV_HEALTH_ATTEMPTS=4
reset_stub
out="$(wait_for_api 2>"$WORK/case3.err")"; rc=$?
assert_rc "case3_bounded_exhaustion" 1 "$rc"
assert_calls "case3_bounded_exhaustion" 4
err="$(cat "$WORK/case3.err")"
assert_out_contains "case3_bounded_exhaustion" "$err" "did not become healthy after 4 attempts"
assert_out_contains "case3_bounded_exhaustion" "$err" "logs/api.log"
assert_out_contains "case3_bounded_exhaustion" "$err" "logs/worker.log"
echo "case3 ok: always refused -> exit 1 after exactly 4 probes, error points at the logs"

# Case 4: non-ok outcomes must fail even though they look like output.
export RUN_DEV_HEALTH_ATTEMPTS=3
# 4a: HTTP 200 whose JSON says degraded -> never a success.
export CURL_STUB_EXIT=0
export CURL_STUB_BODY='{"status":"degraded","database_app":"up"}'
reset_stub
wait_for_api >/dev/null 2>&1; rc=$?
assert_rc "case4a_degraded_json_rejected" 1 "$rc"
assert_calls "case4a_degraded_json_rejected" 3
# 4b: HTTP 503 -> curl -f exits 22 with no body -> failed attempt.
export CURL_STUB_EXIT=22
export CURL_STUB_BODY=''
reset_stub
wait_for_api >/dev/null 2>&1; rc=$?
assert_rc "case4b_http_503_rejected" 1 "$rc"
assert_calls "case4b_http_503_rejected" 3
# 4c: HTTP 200 with a non-JSON body (proxy error page) -> also rejected:
# the JSON status field is verified, not just curl's exit code.
export CURL_STUB_EXIT=0
export CURL_STUB_BODY='<html>502 Bad Gateway</html>'
reset_stub
wait_for_api >/dev/null 2>&1; rc=$?
assert_rc "case4c_non_json_body_rejected" 1 "$rc"
assert_calls "case4c_non_json_body_rejected" 3
# 4d: the failure print caps the last body to its first line / 200 chars -
# a 500-char body must not leak past the cap into the error line.
export RUN_DEV_HEALTH_ATTEMPTS=2
export CURL_STUB_EXIT=0
export CURL_STUB_BODY="$(printf 'X%.0s' {1..500})"
reset_stub
out="$(wait_for_api 2>"$WORK/case4d.err")"; rc=$?
assert_rc "case4d_body_print_truncated" 1 "$rc"
assert_calls "case4d_body_print_truncated" 2
err="$(cat "$WORK/case4d.err")"
if printf '%s' "$err" | grep -q 'X\{201\}'; then
  fail "case4d_body_print_truncated" "failure print leaked more than 200 chars of the body"
fi
printf '%s' "$err" | grep -q 'X\{200\}' || fail "case4d_body_print_truncated" "error line does not contain the capped 200-char body"
echo "case4 ok: degraded JSON, HTTP 503, non-JSON and over-long bodies all fail honestly (exit 1, last-body print capped)"

# Case 5: caller semantics, proven in subshells so the test survives either
# outcome: on success wait_for_api returns 0 (does not exit the sourcing
# shell); on failure a caller using the script's `wait_for_api || exit 1`
# pattern exits 1.
reset_stub
export CURL_STUB_EXIT=0
export CURL_STUB_BODY="$OK_BODY"
export CURL_STUB_FAIL_FIRST=0
( wait_for_api >/dev/null 2>&1 ); rc=$?
assert_rc "case5a_success_returns_to_caller" 0 "$rc"
echo "case5a ok: success -> wait_for_api returns 0 to the sourcing shell (still alive)"
export CURL_STUB_EXIT=7
caller_shim() { wait_for_api >/dev/null 2>&1 || exit 1; }
( caller_shim ); rc=$?
assert_rc "case5b_failure_exits_caller_1" 1 "$rc"
echo "case5b ok: failure -> a caller using 'wait_for_api || exit 1' exits 1"

# Case 6: RUN_DEV_PORT override -> the probe URL follows the knob. The stub
# logs its argument list, so the URL itself is asserted, not just the count.
reset_stub
export CURL_STUB_EXIT=0
export CURL_STUB_BODY="$OK_BODY"
export CURL_STUB_FAIL_FIRST=0
export RUN_DEV_PORT=8199
out="$(wait_for_api)"; rc=$?
assert_rc "case6_port_override" 0 "$rc"
assert_out_contains "case6_port_override" "$out" '"status":"ok"'
stub_url="$(head -n 1 "$STUB_ARGS_LOG")"
assert_out_contains "case6_port_override" "$stub_url" "http://127.0.0.1:8199/health"
unset RUN_DEV_PORT
echo "case6 ok: RUN_DEV_PORT=8199 -> probe targets http://127.0.0.1:8199/health"

echo "all cases passed"
