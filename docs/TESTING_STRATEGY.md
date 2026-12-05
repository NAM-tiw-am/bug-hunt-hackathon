Status: describes the implementation as of 2026-12-05 (REM-002 Waves 1-5 included); exact-commit CI result remains pending for this branch

# Testing Strategy

The pyramid as actually implemented:

- A pytest integration-heavy suite against real PostgreSQL.
- Pure-function unit tests for the deterministic matcher and scoring math.
- Structural process-isolation tests (no database): participant fail-closed startup, import graph, route registries, allowlists (tests/test_process_isolation.py) plus the Wave 5 adversarial file (tests/test_adversarial_isolation.py: the evidence tool, compose/systemd manifests, the journey's 404 contract, the derived readiness item).
- Per-role PostgreSQL grant-matrix tests (tests/test_db_role_grants.py): app_api gt-denied, gt_reader SELECT-only, gt_author write matrix — asserted against the real roles, not mocks.
- End-to-end journey scripts against the RUNNING SPLIT STACK (participant API + staff API + evaluator): the legacy v1 loop and the four-level flow (`scripts/e2e_journey.py --staff-base` carries both sections and asserts the split; `scripts/four_level_journey.py` walks the four-level flow standalone with per-ticket L3/L4 scoring assertions, also split-stack aware).
- Frontend type-check, build (two artifacts), lint, the lib-level `node --test` suites, the zero-dependency `renderToString` render-test harness under `frontend/tests/render/` (real pages/components through the app's `api()` with a mocked `fetch`: loading, error/retry, role and empty states; no jsdom or Testing Library by repo decision), server-rendered security regression tests, and a participant-artifact scan for staff markers.
- The gt-isolation tests that assert the database boundary itself.

The required workflow is `.github/workflows/ci.yml`. The advisory CodeQL workflow at `.github/workflows/codeql.yml` publishes code scanning feedback and is not a required check.

## 1. Backend pytest suite

Layout: `backend/tests/`, driven by `pytest.ini` (`testpaths = tests`, 120 s timeout).

`conftest.py` behavior:

- Sets `DATABASE_URL_APP/GT/ADMIN` to the isolated `bughunt_test` database BEFORE importing the app (`ADMIN` is the privileged owner connection the seed reset's TRUNCATEs run on; F-D-06/07).
- Creates and migrates that database once per session via `dev_db.sh` + `migrate.sh`.
- Reseeds before every test (order independence).
- Clears the in-process rate-limit bucket between tests.
- Serves the app through Starlette's `TestClient` (no sockets).
- `worker_drain()` runs pending jobs synchronously so evaluation paths are tested without the worker process.
- `scripts/tests/test_drain_logic.py` pins the drain logic of both journey scripts (bounded polling of `GET /v1/admin/system/health` until queued==0 and running==0, timeout diagnostics with dead-letter dump, dead-at-quiet guard) with stubbed HTTP and no live stack. CI runs it directly as `python scripts/tests/test_drain_logic.py` from the repo root in the backend-e2e job (`.github/workflows/ci.yml`, right after the four-level journey); run it the same way locally.

Behavioral coverage:

| Scope | What it proves |
| --- | --- |
| Authentication and security primitives | Generic login failures, token claims and rejection, password hashing, session and refresh lifecycle, admin-managed staff registration and first-password claims, role boundaries, rules acceptance, step-up, CSRF, and rate limits |
| Admin event and challenge operations | Event schedules and readiness, config revisions, stage controls, admin-managed teams and participant registration, challenge upload/freeze/publish, ground-truth authoring, announcements, time adjustments, live ops, audit, exports, disputes, adjustments, and health |
| Admin four-level operations | Repository lock and options, progress views, manual auto-submit, and idempotent level bootstrap |
| Participant delivery and responses | Assignment ownership, safe file content/search, public event/rules allowlists, server time and state, leaderboard visibility, team-scoped results, submission masking, and disputes |
| Reviewer workflow | Queue ordering, claim ownership and expiry, detail projection, decision validation, persisted review jobs, and audit effects |
| Evaluator and scoring | Flag caps, unique claims, ledger immutability, review/test-result scoring for every claimed unit, release-time defaults and penalties, feedback visibility, and points |
| Matching integrity | Single- and multi-location decisions, alias/category boundaries, duplicate awards, distinct location coverage, and conservative handling of missing candidates |
| Worker and deadline flow | Queue leasing and retries, dead letters, auto-submit idempotency, progression, rollback, and gate boundaries |
| Storage and HTTP safety | Content-addressed artifacts, ZIP path/type validation, database session atomicity, health/cache/security headers, CORS, and error envelopes |
| Core v1 regressions | Existing authorization, idempotency, ground-truth isolation, matching, scoring, root, and four-level flow suites |

Run:

```bash
bash scripts/dev_db.sh     # once; conftest creates bughunt_test itself
cd backend && python -m pytest -v
```

Passing status must be taken from the CI run for the exact commit, not inferred from this inventory.

The latest local verification used statement and branch coverage. The measured result and any intentionally untested declarations or process-only paths are recorded in the PR, not treated as a quality score by themselves.

## 2. Deterministic matcher tests

`test_matching.py` pins the decision table that scoring depends on:

- Candidate selection is same-file within +-10 lines.
- Auto-accept full requires L >= 0.9 AND C >= 0.6 AND A >= 0.2.
- Auto-accept partial requires L >= 0.9 AND C = 0 (routed to review confirmation).
- Structural rejections run first (span over cap, missing file, thin unmatched).

Because `matching.decide` is a pure function of (report, candidates, rule set, claimed units), these tests replay deterministically.

- Any rule change must update them.
- Recorded feature values in ledger notes keep real decisions replayable (DAT-05).

## 3. E2E journey (`scripts/e2e_journey.py`)

Runs against the live SPLIT stack (`bash scripts/run_dev.sh` first; participant API on 8100, staff API on 8101, evaluator draining). One participant-team-organizer-reviewer journey exercising the P0 paths. With `--staff-base` differing from `--base` (the CI and production shape), the journey additionally asserts the split contract: every staff route family 404s on the PARTICIPANT base (`/v1/admin`, `/v1/review`, `/v1/ops`, `/v1/testing` samples and the staff-owned `POST /v1/execution/jobs/{id}/cancel`), the participant `/health?detail=full` carries no staff worker/queue signals, and organizer/reviewer logins + step-ups run against the STAFF origin only.

- Health probes real (both databases up).
- Organizer lifecycle: event ready (readiness gate) -> live; stage seal -> arm -> start.
- Participant login, team, rules acceptance, round state, server time.
- Assignment visible with >= 11 files, instructions present, file content readable.
- Path traversal -> 400; `ORGANIZER_ANSWER_KEY.md` -> 404.
- Submission 202 with receipt; idempotent retry returns the same submission.
- Same key different payload -> 409; file cooldown -> 429 `SUBMISSION_COOLDOWN`.
- Second file accepted; IDOR 404.
- Evaluation pipeline runs (worker); participant sees only `received` before release (verdict oracle, INT-01).
- Reviewer queue -> claim -> auditable decision.
- Organizer step-up then records functional test results (ADR-019 path).
- CTF flags: wrong flag accepted but later rejected; correct flag verified as `ctf_bonus` after release; status hidden until release.
- End -> evaluate -> release; participant results with component breakdown and positive total.
- Leaderboard visible after release; audit chain intact; CSV export.
- Dispute filed, seen, resolved.

Run:

```bash
# run_dev.sh starts the split stack: participant :8100 + staff :8101. The
# journey needs BOTH bases (REM-002 review M-15: without --staff-base the
# first organizer admin call hits the participant origin's 404 envelope).
bash scripts/run_dev.sh && python scripts/e2e_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101
# For a remote stack, pass --base/--staff-base explicitly.
```

- Exit code 0 required; prints the checks-passed summary when green.
- Note: the "reviewer records auditable decision" check and its "auto-matched" fallback are mutually exclusive by branch, so the executed total does not change.

## 4. Frontend verification

Automated:

- `npm run lint` (oxlint, config in `.oxlintrc.json`).
- `npm test` (Node's built-in test runner). This is the full frontend suite:
  the lib-level suites (auth broadcast, guards, persistence, diff, workspace
  sync/lease/conflict) plus the zero-dependency render harness in
  `tests/render/`, which loads the real components through Vite SSR and
  asserts their rendered states with `react-dom/server`'s `renderToString`
  (providers, route guards, LevelWorkspace, the real Participants/Operations
  pages; loading, error/retry, role and empty states) against a mocked fetch.
  The submission-payload security regression (hostile markup is escaped)
  lives in this suite as well.
- `npm run build` (runs `tsc -b && vite build` for BOTH REM-002 artifacts: `dist/participant` and `dist/staff`).
- `scripts/check_participant_bundle.sh`: greps the EMITTED participant bytes for staff markers (admin/review page modules, AdminShell, GT-authoring strings, `/v1/admin`, `/v1/review`, staff entry references, source maps). Fails CI on any hit; self-tested against fixture trees.
- These are targeted rendering/boundary regression tests, not a full browser/component E2E suite.

Safety greps that must stay clean:

- No `dangerouslySetInnerHTML` anywhere in `frontend/src`.
- Submission payloads are rendered as React text children by `SubmissionPayload`; the SSR regression test verifies that markup-looking text is escaped.

Manual matrix (pre-event):

- Chromium and Firefox, latest two versions each (FE-05).
- Login/refresh across page reload; rules gate.
- Workspace draft autosave + version-conflict recovery (FE-01).
- Submission with Idempotency-Key; cooldown messaging.
- Results/leaderboard after release.
- Reviewer queue on a small viewport.
- Keyboard operability and contrast per the WCAG 2.2 AA target (HUM-03).
- IST (Asia/Kolkata) time rendering everywhere.
- 375 px width without horizontal overflow.

## 5. Ground-truth isolation tests

All four verification layers (see `GROUND_TRUTH_ISOLATION.md` and `docs/implementation/REM-002/`):

- Process isolation (no DB): tests/test_process_isolation.py — participant fail-closed startup on every forbidden env name, import-graph and route-registry boundaries, gt import allowlist, committed route inventories; tests/test_adversarial_isolation.py — the verify_split evidence tool, compose/systemd manifest assertions, the journey's 404 contract, the derived readiness item.
- Grant matrix (PostgreSQL): tests/test_db_role_grants.py — the real roles' behavior: `app_api` gt-denied; `gt_reader` SELECT-only on exactly the four evaluator tables (denied writes/CREATE/hidden tests/app schema); `gt_author` INSERT/UPDATE on the five authoring tables (denied DELETE/TRUNCATE/CREATE/app schema).
- Behavioral probes inside pytest: tests/test_gt_isolation.py.
- The answer-key-not-served assertion in the e2e journey.

Re-run the role tests against PRODUCTION after any database grant change — `scripts/verify_split.py` bundles them for deployment use (check [g]); this is the `gt_isolation` readiness item, and the `gt_process_split` item additionally requires the full verify_split report with zero FAIL and zero SKIP.

## 6. CI wiring

See `CI_CD_PIPELINE.md`. The committed workflow has twelve logical jobs: secret scan, backend quality, the matrix guard, eight backend test shards, the backend coverage gate, process isolation, backend e2e on the split stack, frontend quality, option-b tests, challenge parity, source hygiene and container smoke. Contract:

- `secret-scan`: gitleaks over the full pull-request commit range.
- `backend-quality`: Ruff lint/format, Bandit and pip-audit.
- `backend-test-matrix-guard`: fails in seconds when the shard matrix and `backend/tests` disagree in either direction (a file no shard runs, or a shard entry with no matching file). Required check in its own right.
- `backend-test-shards`: eight pytest runners, each with its own PostgreSQL 17 service container and migrations (conftest is service-compatible: it calls `dev_db.sh`/`migrate.sh`, which need `psql` on PATH and `PGPORT=5433`); a REM-081 guard step fails the check when any `backend/tests/test_*.py` file is not referenced by the workflow.
- `backend-tests`: combines the eight shard coverage artifacts and enforces the 80% combined branch and statement gate (4 points below the 84% combined total measured locally with `--cov=app --cov-branch`); this keeps the original backend tests check name.
- `process-isolation`: test_process_isolation.py (+ the Wave 5 adversarial file) with NO database, then `scripts/check_no_evaluator_split.sh --compose-check` (retired-acknowledgment guard + compose/Dockerfile structural assertions).
- `backend-e2e`: seeded PostgreSQL 17 and the THREE-process split stack (participant :8100 / staff :8101 / evaluator), then the journeys with `--staff-base`.
- `frontend-quality`: npm audit, lint, rendering tests, both production builds and the participant artifact scan on Node 22.
- `option-b-tests` / `challenge-parity`: challenge-content gates.
- `source-hygiene`: frontend em-dash and platform placeholder gates.
- `container-smoke`: compose build + `up --wait` on dev-placeholder secrets, then `/health` (`database_app: up`) and a structured 401 login probe through the `app_api` role.
- Check the exact pull-request head commit on GitHub; the successful upstream `main` run is not evidence that this branch passes. Record the branch's successful run as readiness evidence only after it completes (OPS-02: never let the live event be the first full run).

## 7. Pre-event test gate list

All of these must be green before the event goes live. They map to the seeded `app.readiness_items`, which mechanically block the live transition while unchecked:

1. `load_test_50`: 50-user full-path load test passes the D1 thresholds (PERFORMANCE_AND_CAPACITY.md; report in `docs/LOAD_TEST_REPORT.md`, currently UNRUN).
2. `gt_isolation`: role tests + answer-key check green against the production database.
3. `gt_process_split` (evidence-derived, REM-002): `python3 scripts/verify_split.py` run in the DEPLOYMENT environment with every check PASS and the DB role-matrix check not SKIPped; the generated `docs/implementation/REM-002/EVIDENCE.md` is attached before the item may be checked.
4. `backup_restore`: dump + restore rehearsal completed with measured RPO/RTO recorded in BACKUP_AND_RECOVERY.md Section 5 (currently UNRUN).
5. `pen_test`: security review completed; high/critical closed (SECURITY_ARCHITECTURE.md Section 11 lists what is not yet covered).
6. `challenge_audit`: two independent reviewers certified the challenge for unplanned defects (INT-02 pre-flight).
7. `dry_run`: full dry run with real users on the venue network (OPS-02).
8. `rules_published`: rules, privacy notice and consent flows published and frozen.
9. `runbooks`: event-day runbook rehearsed; roles assigned.

Per-suite gates for every code change:

- pytest suite.
- e2e journey (legacy and four-level scripts).
- frontend build clean.
- frontend `npm test` suite green (lib-level + renderToString harness).
- oxlint clean.


## Publication-barrier and review regression coverage

The result-publication changes add PostgreSQL-backed tests for the release API and worker barrier, queued and dead scoring work (the barrier SQL also counts running jobs), unresolved submissions, required open review items, step-up enforcement, participant results and leaderboard visibility, legacy per-submission feedback flags without the stage publication marker (submission surfaces plus the leaderboard, results and team-score endpoints), signed penalty arithmetic, late-mutation refusals after publication, dead-job recovery through the requeue endpoint, and independent second review. The E2E journey exercises organizer Evaluate, blocker-free explicit Release, post-publication participant reads, disputes, and the public leaderboard refresh.

Use the CI result for the exact candidate commit for authoritative counts and outcomes. The current workflow uses eight PostgreSQL-backed backend test shards followed by a combined coverage gate; do not infer success from test collection or from only one shard.
