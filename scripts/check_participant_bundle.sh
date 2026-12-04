#!/usr/bin/env bash
# Participant artifact scan (REM-002 Wave 4; spec §4.8 "Frontend artifacts
# are split" + §9 "Frontend artifact scan"; WAVE_PLAN W4-E; PLAN_REVIEW M4).
#
# The PUBLIC participant artifact (frontend/dist/participant, built by
# `vite build` from index.html → src/main.tsx → src/ParticipantApp.tsx) must
# not contain admin/reviewer route modules, screens, source maps or
# GT-authoring strings. This script scans the EMITTED BYTES (not the source
# import graph — a green typecheck proves nothing about what rollup emitted)
# and fails CI when a staff marker is found.
#
# Run AFTER `npm run build` in frontend/ (which builds both artifacts:
# dist/participant and dist/staff). CI: .github/workflows/ci.yml
# frontend-quality job.
#
# Always-fatal markers (fixed-string, case-sensitive):
#   pages/admin, pages/review   staff page module paths
#   AdminShell                  staff console shell component
#   GroundTruth, ground-truth   GT-authoring surfaces and strings
#   /v1/review                  reviewer API route family
#   "/review", '/review', `/review`   SPA route literal, every JS quoting
#                                   style (see H-2 note in MARKERS below)
#   "/admin", '/admin', `/admin`     same, for the admin console path
#   staff-main, StaffApp        the staff entry/module references
#   admin.html                  the staff HTML entry
#   sourceMappingURL            inline/linked source maps (belt+braces; the
#                               *.map file check below is the primary gate)
#   *.map files                 participant build must ship sourcemap:false
#
# CONDITIONAL marker — /v1/admin:
#   Fails UNLESS the emitting file is listed in V1_ADMIN_ALLOWLIST below.
#   ALLOWLIST POLICY: a shared library (src/lib, src/components) that
#   legitimately calls a staff endpoint must either (preferred) move that
#   call into staff-only code, or be listed here with (a) the built file's
#   COMPLETE dist-root-relative path (e.g. assets/shared-abc.js — matched by
#   exact string equality against the path from the dist root; NEVER a bare
#   basename, which would also cover an unrelated file with the same name in
#   another directory), (b) the source module that produces it, and (c) a
#   justification naming the review/decision that accepted it. NEVER weaken
#   this by deleting the marker. An allowlisted entry must be re-justified
#   whenever the hashed path changes.
#
# CURRENT ALLOWLIST: EMPTY — at Wave 4 the participant bundle greps clean
# for /v1/admin (verified 2026-12-04: zero matches in dist/participant).
V1_ADMIN_ALLOWLIST=()

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_PARTICIPANT="$REPO_ROOT/frontend/dist/participant"

MARKERS=(
  "pages/admin"
  "pages/review"
  "AdminShell"
  "GroundTruth"
  "ground-truth"
  "/v1/review"
  # PR final R3 (reviewer 4 F-7) + REM-002 comprehensive review H-2: SPA route
  # markers — the staff console paths moved to the staff-only import graph
  # (src/staff/paths.ts), so the route literals must never appear in the
  # public participant bytes. ALL THREE JS string-quoting styles are banned:
  # rollup emits route literals as BACKTICK template literals (a double-quoted
  # marker can never match them — the R3 `"/review"`/`"/admin"` markers were
  # vacuous against real bundles, proven by building and grepping dist/staff),
  # and minifiers may re-quote to single or double. The delimiters anchor the
  # string LITERAL (what a route constant compiles to) and keep these markers
  # disjoint from the allowlist-gated unquoted /v1/admin API path marker.
  '"/review"'
  "'/review'"
  '`/review`'
  '"/admin"'
  "'/admin'"
  '`/admin`'
  "staff-main"
  "StaffApp"
  "admin.html"
  "sourceMappingURL"
  # REM-002 review-audit round 1 (marker-completeness): the staff route
  # families are BIGGER than /v1/admin + /v1/review. vite.config.ts's
  # staffProxy pins the full staff family list, and every one of these
  # literals must be absent from the public participant bytes: a shared
  # hook or component that starts calling a staff endpoint must fail this
  # scan, not ship invisibly. Verified against the real artifacts: zero
  # matches in dist/participant, present-or-meaningful in dist/staff.
  # /v1/auth/step-up is staff-console step-up (organizer/admin elevation);
  # if participant step-up ever becomes a real product surface, revisit
  # this marker through the same allowlist-governance process as /v1/admin.
  "/v1/ops"
  "/v1/testing"
  "/v1/auth/register"
  "/v1/auth/step-up"
  "/v1/execution/jobs/"
  "official-run-signature"
)

# check_dist_freshness <dist_dir> — REM-002 review L-14: the scan certifies
# BUILT bytes; a stale artifact certifies nothing (a source edit followed by
# a scan of the OLD dist passes green and proves nothing about the new code).
# Fails loudly when any build input (frontend/src, the entry HTMLs, the vite
# configs) is newer than the newest file in the artifact. NOT part of
# scan_dist: the self-test exercises scan_dist against fixture trees that
# are (correctly) newer than everything in the repo.
check_dist_freshness() {
  local dist="$1"
  local newest_dist_file
  newest_dist_file="$(find "$dist" -type f -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 1 | cut -d' ' -f2-)"
  if [ -z "$newest_dist_file" ]; then
    return 0  # scan_dist reports the missing/empty build below
  fi
  local stale_input
  # Review-audit round 1: vite also copies frontend/public/ verbatim into
  # the artifact, and the package/lockfile/tsconfigs select what gets built
  # (dependencies, path aliases, which configs exist at all) - a stale scan
  # of any of those certifies the wrong bytes.
  stale_input="$(find \
    "$REPO_ROOT/frontend/src" \
    "$REPO_ROOT/frontend/public" \
    "$REPO_ROOT/frontend/index.html" \
    "$REPO_ROOT/frontend/admin.html" \
    "$REPO_ROOT/frontend/vite.config.ts" \
    "$REPO_ROOT/frontend/vite.config.staff.ts" \
    "$REPO_ROOT/frontend/package.json" \
    "$REPO_ROOT/frontend/package-lock.json" \
    "$REPO_ROOT/frontend/tsconfig.json" \
    "$REPO_ROOT/frontend/tsconfig.app.json" \
    "$REPO_ROOT/frontend/tsconfig.node.json" \
    -type f -newer "$newest_dist_file" -print -quit 2>/dev/null || true)"
  if [ -n "$stale_input" ]; then
    echo "FAIL: the built participant artifact is STALE — ${stale_input#$REPO_ROOT/} is newer than the newest dist file." >&2
    echo "       Rebuild first (npm run build in frontend/); scanning a stale artifact proves nothing." >&2
    return 1
  fi
  echo "  FRESH  artifact is newer than every build input"
  return 0
}

# scan_dist <dist_dir> — prints a per-marker report; returns nonzero when any
# violation is found. Kept as a function so --self-test can exercise it
# against fixture trees.
scan_dist() {
  local dist="$1"
  local status=0

  if [ ! -d "$dist" ]; then
    echo "participant artifact scan: $dist does not exist — run the participant build first (npm run build in frontend/)" >&2
    return 1
  fi
  if ! find "$dist" -name '*.js' -print -quit | grep -q .; then
    echo "participant artifact scan: no JavaScript emitted in $dist — the build is wired wrong (expected dist/participant/assets/*.js)" >&2
    return 1
  fi

  # Source maps: no *.map files may ship in the participant artifact, and no
  # inline/linked sourceMappingURL comment may survive either.
  local map_files
  map_files="$(find "$dist" -name '*.map' -print)"
  if [ -n "$map_files" ]; then
    echo "FAIL: source maps present in the participant artifact (build.sourcemap must be false):" >&2
    # Review-audit round 1: read line-by-line instead of the unquoted
    # $map_files expansion, which word-split on any path containing spaces.
    while IFS= read -r map_file; do
      [ -n "$map_file" ] || continue
      printf '  %s\n' "$map_file" >&2
    done <<< "$map_files"
    status=1
  else
    echo "  CLEAN  *.map files (none)"
  fi

  local marker hit found
  for marker in "${MARKERS[@]}"; do
    # Null-delimited iteration (review R-10): the old unquoted $hits
    # word-splitting broke on any path containing whitespace. The loop runs
    # in THIS shell (process substitution, no pipe subshell) so status
    # survives.
    found=0
    while IFS= read -rd '' hit; do
      if [ "$found" = 0 ]; then
        echo "FAIL: participant artifact contains staff marker '$marker':" >&2
        found=1
      fi
      echo "  $hit" >&2
    done < <(grep -rlaFZ -- "$marker" "$dist" || true)
    if [ "$found" = 1 ]; then
      status=1
    else
      echo "  CLEAN  $marker"
    fi
  done

  # /v1/admin — fatal unless the emitting file is explicitly allowlisted
  # above (see policy in the header).
  hits="$(grep -rlaFZ -- "/v1/admin" "$dist" | tr '\0' '\n' || true)"
  if [ -z "$hits" ]; then
    echo "  CLEAN  /v1/admin (no allowlist entries needed)"
  else
    local file rel entry allowed
    while IFS= read -r file; do
      [ -n "$file" ] || continue
      allowed=0
      # PR #134 stack review (P3): entries are COMPLETE dist-root-relative
      # paths, matched by exact string equality (no globs, no suffixes — the
      # review R-10 no-suffix-glob discipline is kept, now on the whole
      # path). The previous BASENAME match (${file##*/}) let a bare
      # "shared-abc.js" entry also cover an unrelated file with the same
      # basename in ANY directory (assets/evil/shared-abc.js), so an
      # allowlisted name could hide a real leak behind a directory the entry
      # never mentioned.
      rel="${file#"$dist"/}"
      for entry in "${V1_ADMIN_ALLOWLIST[@]}"; do
        if [ "$rel" = "$entry" ]; then
          allowed=1
        fi
      done
      if [ "$allowed" = 1 ]; then
        echo "  ALLOWLISTED  /v1/admin in ${file#"$dist"/} (see V1_ADMIN_ALLOWLIST in this script)"
      else
        echo "FAIL: participant artifact contains '/v1/admin' in ${file#"$dist"/} — move the call into staff-only code or justify+allowlist it in this script's header" >&2
        status=1
      fi
    done <<<"$hits"
  fi

  return "$status"
}

# run_self_test — proves the scanner itself detects each violation class
# against fixture trees before trusting it as a CI gate.
run_self_test() {
  local tmp
  tmp="$(mktemp -d)"
  local failures=0

  check_case() {
    local name="$1" expect="$2"
    if [ "$expect" = pass ]; then
      if scan_dist "$tmp/case" >/dev/null 2>&1; then
        echo "  self-test OK   (expected pass): $name"
      else
        echo "  self-test FAIL (expected pass, got fail): $name" >&2
        failures=$((failures + 1))
      fi
    else
      if scan_dist "$tmp/case" >/dev/null 2>&1; then
        echo "  self-test FAIL (expected fail, got pass): $name" >&2
        failures=$((failures + 1))
      else
        echo "  self-test OK   (expected fail): $name"
      fi
    fi
  }

  local clean="$tmp/clean"
  mkdir -p "$clean/assets"
  echo '<html><script src="/assets/index-x.js"></script>' >"$clean/index.html"
  echo 'console.log("participant console only")' >"$clean/assets/index-x.js"

  new_case() {
    rm -rf "$tmp/case"
    cp -r "$clean" "$tmp/case"
  }

  new_case
  check_case "clean artifact" pass

  local marker
  # PR #134 stack review (P2): iterate the MARKERS ARRAY ITSELF — the
  # hand-copied subset this loop used before had already drifted (it skipped
  # pages/review, admin.html and every round-1 staff-family addition), so a
  # marker could be silently undetectable-by-self-test the moment it was
  # added to MARKERS. sourceMappingURL is the one exclusion: it has its own
  # dedicated cases below (the emitted .map file and the inline reference).
  # Each remaining marker gets a fail-expected fixture written the same way
  # the old loop wrote it (var x="<marker>"): the quote-delimited route
  # markers ('"/review"' etc.) are byte-substring matches of that fixture
  # exactly as they are of a real bundle, and none of the round-1 additions
  # needs special quoting (all plain literals, no embedded quotes, backticks
  # or $). The bundler-style backtick and lookalike cases below stay as the
  # explicit quoting-style checks for /review and /admin.
  for marker in "${MARKERS[@]}"; do
    if [ "$marker" = "sourceMappingURL" ]; then
      continue
    fi
    new_case
    echo "var x=\"$marker\"" >>"$tmp/case/assets/index-x.js"
    check_case "marker: $marker" fail
  done

  # H-2 regression: emit a route literal the way the bundler actually does
  # (a bare backtick template literal, NOT wrapped in extra quotes) and
  # prove the scan catches it. The R3 markers could not.
  new_case
  printf 'var r={to:`/review`,label:"Review queue"};var a={to:`/admin`};\n' >>"$tmp/case/assets/index-x.js"
  check_case "bundler-style backtick route literals (/review, /admin)" fail

  # H-2 precision: a longer participant-safe path that CONTAINS the letters
  # of a staff route but is not the route literal must stay clean (the quote
  # delimiters are what anchor the marker, not a bare substring).
  new_case
  printf 'var p="/app/results-review-center";var q="/app/admin-free-zone";\n' >>"$tmp/case/assets/index-x.js"
  check_case "lookalike participant paths stay clean" pass

  new_case
  echo '{"version":3}' >"$tmp/case/assets/index-x.js.map"
  check_case "emitted .map file" fail

  new_case
  echo '//# sourceMappingURL=index-x.js.map' >>"$tmp/case/assets/index-x.js"
  check_case "sourceMappingURL reference" fail

  new_case
  echo 'var admin = "/v1/admin/events"' >>"$tmp/case/assets/shared-abc.js"
  # PR #134 stack review (P3): the allowlist contract is COMPLETE
  # dist-root-relative paths, matched exactly — so exercise exactly that.
  V1_ADMIN_ALLOWLIST=("assets/shared-abc.js")
  check_case "allowlisted /v1/admin in assets/shared-abc.js (relative path)" pass
  V1_ADMIN_ALLOWLIST=("assets/other.js")
  check_case "non-allowlisted relative path still fails" fail
  # Bare basenames are no longer part of the contract: an entry that is only
  # the filename must NOT cover assets/shared-abc.js.
  V1_ADMIN_ALLOWLIST=("shared-abc.js")
  check_case "bare-basename entry no longer matches (relative-path contract)" fail
  # Collision case: an entry covers exactly ONE file — the same basename
  # under another directory stays a violation.
  V1_ADMIN_ALLOWLIST=("assets/shared-abc.js")
  mkdir -p "$tmp/case/assets/evil"
  echo 'var admin = "/v1/admin/events"' >>"$tmp/case/assets/evil/shared-abc.js"
  check_case "same-basename file in another dir NOT covered by the entry" fail
  V1_ADMIN_ALLOWLIST=()

  rm -rf "$tmp/case"
  mkdir -p "$tmp/case"
  check_case "empty dist dir (no JS emitted)" fail

  # L-14: the staleness guard itself — a fresh fixture passes, a dist older
  # than a build input fails loudly.
  local fresh_tmp
  fresh_tmp="$(mktemp -d)"
  mkdir -p "$fresh_tmp/dist/assets" "$fresh_tmp/frontend/src"
  echo "x" >"$fresh_tmp/dist/assets/index-x.js"
  echo "x" >"$fresh_tmp/frontend/src/App.tsx"
  echo "x" >"$fresh_tmp/frontend/index.html"
  echo "x" >"$fresh_tmp/frontend/admin.html"
  echo "x" >"$fresh_tmp/frontend/vite.config.ts"
  echo "x" >"$fresh_tmp/frontend/vite.config.staff.ts"
  # Deterministic ordering (files created in the same shell command can share
  # a timestamp): force the artifact old, then rebuild-new for the pass case.
  touch -d "2000-01-01 00:00:00" "$fresh_tmp/dist/assets/index-x.js"
  if REPO_ROOT="$fresh_tmp" check_dist_freshness "$fresh_tmp/dist" >/dev/null 2>&1; then
    echo "  self-test FAIL (expected fail): stale artifact (newer src) accepted" >&2
    failures=$((failures + 1))
  else
    echo "  self-test OK   (expected fail): stale artifact (newer src) rejected"
  fi
  touch "$fresh_tmp/dist/assets/index-x.js"
  if REPO_ROOT="$fresh_tmp" check_dist_freshness "$fresh_tmp/dist" >/dev/null 2>&1; then
    echo "  self-test OK   (expected pass): rebuilt artifact accepted"
  else
    echo "  self-test FAIL (expected pass, got fail): fresh artifact rejected" >&2
    failures=$((failures + 1))
  fi
  rm -rf "$fresh_tmp"

  rm -rf "$tmp"
  if [ "$failures" -ne 0 ]; then
    echo "participant artifact scan self-test: $failures case(s) FAILED" >&2
    return 1
  fi
  echo "participant artifact scan self-test: all cases passed"
}

case "${1:-}" in
  --self-test)
    run_self_test
    ;;
  "")
    echo "participant artifact scan: $DIST_PARTICIPANT"
    check_dist_freshness "$DIST_PARTICIPANT" || exit 1
    scan_dist "$DIST_PARTICIPANT"
    ;;
  --dist)
    # Explicit target (review R-10): ad-hoc/negative testing against a
    # prepared tree; the freshness check is repo-root based and skipped.
    if [ -z "${2:-}" ]; then
      echo "usage: $0 --dist <dir>" >&2
      exit 2
    fi
    echo "participant artifact scan: $2"
    scan_dist "$2"
    ;;
  *)
    echo "usage: $0 [--self-test | --dist <dir>]" >&2
    exit 2
    ;;
esac
