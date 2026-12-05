# PR final review round 3 — Reviewer 3 (test quality & CI integrity) — 2026-12-03

Fresh-context adversarial review, territory: test quality and CI workflow integrity.
Diff base 841bb18...af87d85. All 17 changed test files + full ci.yml mapped
command-by-command.

## Findings

[F-1] MAJOR — config.py:584-625 walker + test_process_isolation.py:564 pinned artifact:
iter_route_signatures drops the include_router prefix for WebSocketRoute under the pinned
fastapi==0.165.0 (same root cause as reviewer 2 F-3; the startup prefix scan is blind to
privileged WS paths and the pinned manifest entry is not the served path). -> FIXED
(shared with reviewer 2 F-3).

[F-2] MAJOR — .github/workflows/ci.yml: at review time STATUS.md/WAVE_LOG recorded that
GitHub Actions had created no run for any branch since 2026-12-01T21:28Z, so every REM-002
CI change (process-isolation job, shard placement, split-stack e2e, artifact scan step,
gitleaks ignores) had zero executions on a real runner; validation was a local
embedded-PG replication. -> RESOLVED BY EVENT: Actions was restored on 2026-12-03; the
full suite (21 checks incl. all REM-002 jobs) ran green on af87d85 (runs 47078273245 /
47078273462). STATUS.md updated to record this.

[F-3] MINOR — conftest.py:242-284: the client fixture never enters the TestClient
context, so _composite_lifespan is unreachable dead code and the "staff lifespan runs"
comment is false — NEITHER lifespan runs in-process; the W1-R1-b MAJOR-2 "fix" was
vacuous. -> FIXED: dead composite lifespan replaced with a documented no-lifespan
responder; comments corrected (no lifespan in-process; subprocess tests + CI job own boot
coverage).

[F-4] MINOR — conftest.py:288-312: participant_app_client and staff_client are dead
fixtures (zero test-file usages); via the gateway dispatch rule every dual-mount request
in the suite is served by the STAFF app, so the participant app's own auth/leaderboard/me/
results handlers had zero functional coverage. -> FIXED: new
backend/tests/test_participant_surface.py wires participant_app_client (login -> me ->
sessions -> refresh on the participant factory; staff families + relocated routes 404 by
construction); staff_client repaired for the new DSN pin (admin_api test credential).

[F-5] MINOR — config_staff.py:6-8 docstring claims the participant import ban is
"enforced by the participant startup checks and the import-graph tests" — app.config_staff
/ app.config_evaluator appear in NONE of the three enforcement layers. -> FIXED: both
modules added to FORBIDDEN_PARTICIPANT_MODULES and the subprocess import-graph
forbidden_exact set.

[F-6] NIT — test_adversarial_isolation.py:350-363: test_this_file_is_referenced_by_ci
only acts when the ci.yml reference is ABSENT (skip) — with the reference present the
body is empty and passes vacuously. -> FIXED: converted to a hard assert.

[F-7] NIT — .gitleaks.toml: the commit message said "No scanning scope is loosened" but
the added prod-secret literal in the global regexes list allowlists that literal in ANY
file. -> FIXED: the literal moved to a separate path-scoped allowlists entry
(condition=AND, anchored to ^backend/tests/); verified a copy of the fixture line outside
backend/tests/ is still flagged, and the PR-range scan stays clean.

[F-8] NIT — test_process_isolation.py:390-410: _module_file maps dotted names only to
module files; a package refactor of a privileged module (dir/__init__.py) would silently
stop the import-graph walker. -> FIXED: package __init__.py resolution added.

## CI job map (integrity assessment at review time)

- secret-scan (gitleaks, SHA-pinned): SOUND; two new ignores commit-bound and justified.
- backend-test-shards (8 groups, PG17 service): SOUND; no shard narrowed, no test removed,
  no continue-on-error; test_db_role_grants.py correctly placed in a DB shard.
- backend-tests aggregator + REM-081 guard: SOUND; guard grep substring weakness
  pre-existing.
- process-isolation (NEW): SOUND design; verify_split DB/artifact checks SKIP by design
  (exit 0) with the real evidence in the DB shard.
- backend-e2e split-stack: SOUND and materially improved vs main (per-process
  identity-pinned DSNs; e2e_journey probes staff 404s on the participant base).
- frontend-quality: SOUND; artifact scan step real (self-tested per violation class).

## Verified clean

- No weakened assertions vs main across all 17 test-file diffs (import-source moves,
  justified identity switches, new stronger tests).
- Subprocess fail-closed tests real (returncode, BOOTED absence, error names the
  variable, canary never echoed).
- Route manifests pinned at exact-set equality; no participant route silently dropped by
  the split (old-combined-app vs union comparison).
- DB grant tests match the shipped grant SQL; conftest hygiene (GT env popped, explicit
  URLs, idempotent engine init); no cross-shard import breakage.

TERRITORY VERDICT: 8 findings (2 MAJOR, 4 MINOR, 2 NIT).
