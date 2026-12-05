Status: sharded backend test workflow described as of 2026-12-05 (REM-002 Waves 1-5 added the process-isolation and split-stack e2e jobs and the frontend artifact scan). Upstream `main` run [#95](https://github.com/architgore050/bug-hunt-hackathon/actions/runs/46141529709) was green on the previous six-job workflow at `05796da64df844e8156dea4ad2b740397dd4e4b8`; runs for the current job set must be checked on the exact commit. Advisory CodeQL workflow added on 2026-11-30; it has no GitHub run evidence yet.

# CI/CD Pipeline

Ownership note: the CI workflow is owned by the orchestrator track. This document describes the required workflow at `.github/workflows/ci.yml` and the advisory CodeQL workflow at `.github/workflows/codeql.yml`.

Deployment reality (verified from the repository only):

- The workflow file defines TWELVE logical jobs (secret scan, backend quality, the `backend-test-matrix-guard`, the eight-member `backend-test-shards` matrix, the `backend-tests` coverage gate, process isolation, split-stack backend e2e, frontend quality, option-b tests, challenge parity, source hygiene, container smoke). Eleven of those are separate runner jobs expanded from the matrix, so nineteen runners appear on a GitHub Actions run. The `backend-test-matrix-guard` job was split out of the coverage job on 2026-12-04 so registration drift fails in seconds; it is a required check in its own right.
- Upstream `main` run [#95](https://github.com/architgore050/bug-hunt-hackathon/actions/runs/46141529709) completed successfully on commit `05796da64df844e8156dea4ad2b740397dd4e4b8` across the previous six-job workflow. That is not evidence that the sharded workflow or this branch is green; the exact commit's run must be checked.
- The job list below matches the committed file. A remote run is not implied by the job definitions.

## 1. Workflow contract: `.github/workflows/ci.yml`

Triggers:

- `push` to `main` and `sidequests-wip`.
- `pull_request` against ANY base branch — every PR in the repository runs the full suite. (2026-12-05: the `branches: [main]` filter was removed after the PR #72 split's stacked slices — bases `pr72/*` — ran zero Actions CI; the same un-filtered trigger is distributed on every slice branch so each PR's merge ref carries it.)
- `contents: read` permission.
- Concurrency group per workflow and ref; `cancel-in-progress` is true for pull requests only.

### Job 1: secret-scan

Runs `gitleaks/gitleaks-action` with `fetch-depth: 0` so PR commits are available to the scanner. It uses the automatically provided `GITHUB_TOKEN`; no repository secret is configured.

### Job 2: backend-quality

Runs `ruff check .`, `ruff format --check .`, `bandit -q -r backend/app -ll` and `pip-audit` on Python 3.12 with both runtime and dev requirements installed. Dependencies come from a backend virtualenv cached under `backend/.venv` and keyed on `backend/requirements*.txt`; the same cache is restored by the test shards, the process-isolation job and the e2e job, so the install runs once per requirements change instead of once per job.

### Job 2b: backend-test-matrix-guard (required check)

Runs in seconds, independent of the shards, and is a required check in its own right (`Backend test matrix guard`). It fails fast when the shard matrix and `backend/tests` disagree in either direction: a `test_*.py` file that no shard runs (REM-081), or a shard entry with no matching file (which would otherwise make pytest fail with "file not found"). Moving the guard out of the coverage job means a registration mistake is reported immediately instead of after the whole matrix has run, and the `Backend tests (pytest + coverage)` check now reflects only the coverage gate.

### Job 3: backend-test-shards (eight matrix runners)

Purpose: run the pytest suite against a real PostgreSQL 17, because the suite's isolation and idempotency guarantees are database-enforced (unique constraints, role grants, SKIP LOCKED claims). The suite reseeds the database before every test, so it cannot share one database across parallel processes. The matrix gives each file group its own PostgreSQL service and its own `bughunt_test` database. `fail-fast` is off, so one failing shard does not hide the others. A guard step fails the required check when any `backend/tests/test_*.py` file is not referenced by the matrix (REM-081).

Each runner:

1. Checks out, sets up Python 3.12, and restores the cached backend virtualenv (`backend/.venv`, keyed on `backend/requirements*.txt`, shared with the quality and e2e jobs); the install step runs only on a cache miss.
2. Starts a PostgreSQL 17 service container on `127.0.0.1:5433` with trust auth and a health check.
3. Creates `bughunt_test`, the three schemas and the REM-002 role set (`app_api`, `admin_api`, `evaluator_app`, `gt_reader`, `gt_author`, plus frozen legacy `gt_admin`/`scheduler`) via the shared `scripts/ci_bootstrap_db.sh` (single source of truth with the e2e job and compose db-init).
4. Applies `backend/migrations/` in order with `scripts/migrate.sh` once. The session fixture in `tests/conftest.py` skips its own `dev_db.sh` + `migrate.sh` bootstrap when `CI_PREPARED_DB=1` (set by this job), so migrations are no longer applied twice per runner.
5. Runs `python -m pytest <shard paths> -q --cov=app --cov-branch --timeout=120` from `backend/`. `COVERAGE_FILE` is `coverage.<group>` so each runner writes its own data file, uploaded as a `coverage.<group>` artifact.
   - `tests/conftest.py` sets a test-only `JWT_SECRET` and dev role passwords for the throwaway database, so no repository secrets are needed for these runners.
   - The shard paths are literals in the workflow `include` list and cover every `backend/tests/test_*.py` file at least once; the REM-081 guard enforces that. Adding a test file requires adding it to a shard (or the process-isolation job) in the same PR.

### Job 4: backend-tests (coverage gate, required check)

This job keeps the original `Backend tests (pytest + coverage)` check name so branch protection does not need a new entry for every shard. It runs even when a shard fails (`if: !cancelled()`) and fails immediately when any shard result is `failure` or `cancelled`. Otherwise it downloads the eight coverage artifacts, runs `coverage combine` and enforces `coverage report --fail-under=80` on the combined data.

### Job 5: process-isolation (REM-002, no database)

Runs `python -m pytest tests/test_process_isolation.py` (plus the Wave 5 adversarial file wired since Wave 5) with NO postgres service: the structural participant/GT process-isolation tests (fail-closed startup in subprocesses, import graph, route inventories, allowlists, compose/systemd manifest assertions) need no database. The job also runs `bash scripts/check_no_evaluator_split.sh --compose-check` — the retired-acknowledgment grep guard plus YAML/Dockerfile structural assertions of the split stack (api = participant app with no GT env; staff-api with no published port; worker = evaluator_worker.py on evaluator_app+gt_reader) — and `python3 ../scripts/verify_split.py --no-write` (the deploy-time readiness evidence tool in check-only mode; the certifying run with zero FAIL / zero SKIP must come from the deployment environment).

### Job 6: backend-e2e (split stack)

Like Job 4, this job's name is a frozen branch-protection required check: `Backend e2e journey (live stack)` on `main`, matched by exact string (see the `NOTE` above the job in `.github/workflows/ci.yml`). The name was renamed from a hardcoded-count name to this capability-based label on 2026-12-04 because hardcoded counts drift. The branch-protection required-check string was flipped to the new name via the API the same day: the granular `required_status_checks/contexts` endpoints accepted the add/remove, while the full-protection PATCH/PUT shapes still return 404 on this repo. The name must stay stable; dynamic check counts belong in step names or script summaries, never in the job name.

PostgreSQL 17 service on port 5433, the shared `scripts/ci_bootstrap_db.sh` for roles and schemas and `scripts/migrate.sh` for migrations as in the shard runners (same cached virtualenv), `python seed.py --reset`, then the THREE-process stack mirroring production: participant API on `127.0.0.1:8100` (app_api, GT/admin env stripped), staff API on `:8101` (admin_api + gt_author), evaluator `evaluator_worker.py` (evaluator_app + gt_reader). A health wait loop on both origins, then `python scripts/e2e_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101`: the journey routes organizer/admin/reviewer steps to the staff origin and asserts every staff route family 404s on the participant base. The script exits nonzero when a check fails. The journey is then followed by a `python seed.py --reset` re-seed step on the privileged admin connection (API and worker stay up) and `python scripts/four_level_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101` — each journey is contracted to run against the freshly seeded demo dataset, because the legacy journey leaves the event live with levels submitted and the four-level journey would otherwise start from a dirty database and trip 422/409 against the leftover state. Both scripts exit nonzero when a check fails. On failure the job also tails the last 100 log lines of the participant API, the staff API and the evaluator worker (PDF-NIT-35: a hung or failing journey used to leave no server-side diagnostics; with the REM-002 split stack each process keeps its own log, so all three are dumped). Two stubbed regression steps close the job after the journeys, `python scripts/tests/test_drain_logic.py` and then `bash scripts/tests/test_run_dev_health.sh`; neither needs a live stack. The job is active, not a future item.

### Job 7: frontend-quality

Node 22: `npm ci`, `npm audit --audit-level=high`, `npm run lint`, `npm test` and `npm run build` in `frontend/` — the build produces BOTH REM-002 artifacts (`dist/participant` from `index.html` and `dist/staff` from `admin.html`), then `scripts/check_participant_bundle.sh` greps the emitted participant bytes for staff markers (admin/review pages, AdminShell, GT-authoring strings, `/v1/admin`, `/v1/review`, staff entry references, source maps) and fails on any hit. The job then installs the backend Python requirements next to the build and runs `python3 scripts/check_staff_graph_routes.py` (REM-002 comprehensive review H-3): the scanner imports the REAL staff app and asserts every `/v1/` path literal in the BUILT staff artifact is a route the staff app actually serves, so a staff page calling a participant-only or non-existent endpoint fails CI instead of 404ing at runtime.

### Job 8: option-b-tests

Runs the Option B (FastAPI) challenge test suite on Python 3.12: `pip install -r challenge-app-option-b/requirements.txt`, then `python -m pytest -q` from `challenge-app-option-b/`.

### Job 9: challenge-parity

One fixed HTTP scenario replayed against Option A (Node) and Option B (FastAPI) on separate loopback ports with separate temporary databases. Node 22 + Python 3.12; installs the Option B dependencies (`pip install -r challenge-app-option-b/requirements.txt`) and the Option A dependencies (`npm ci --prefix challenge-app`), then runs `scripts/check_challenge_parity.py`.

### Job 10: source-hygiene

Greps for em dashes in frontend source and for TODO/Lorem/XXX in platform code. The placeholder ban deliberately excludes the challenge-app, which is participant-facing challenge material rather than platform code.

### Job 11: container-smoke

Builds the compose images and boots the FULL stack (`docker compose build`, then `docker compose up --wait --wait-timeout 300`) on dev-placeholder overrides (`POSTGRES_PASSWORD`, `APP_API_PASSWORD`, `GT_ADMIN_PASSWORD`, `SCHEDULER_PASSWORD`, `JWT_SECRET`, `JWT_SECRET_STAFF`, `VERIFICATION_SECRET`, `STAFF_FRONTEND_ORIGIN` — the compose file marks the last four required via `${VAR:?}` interpolation on the split services, so the job must provide dev-marked values or every compose subcommand aborts) with `smoke-...` values — documented dev placeholders, and production boots with dev secrets are refused by `validate_production_config` (REM-025), so they cannot authenticate anything real). After `--wait` reports the db-init job done and the API healthy, the job asserts `/health` reports `status: ok` with `database_app: up`, then proves a database-backed read through the `app_api` role: a wrong-credential login on the unseeded smoke database must return the structured 401 `AUTH_INVALID_CREDENTIALS` envelope (a 500 here means bootstrap or grant failure — exactly the failure `/health` cannot see). On failure it dumps `docker compose logs`; teardown is `docker compose down -v`. This is the only CI job that exercises the image/compose path end-to-end, so Dockerfile or compose regressions fail here rather than at deploy time.


### E2E journey gate

The e2e journeys need the split stack (participant API on :8100, staff API on :8101, evaluator worker) and a seeded database; the backend-e2e job (Job 6) provides them. Treat their checks as a required gate before event readiness (each script prints its own checks-passed summary; the count grows with each wave's coverage, so trust the summary, not a fixed number here). `scripts/e2e_journey.py --staff-base` exercises the legacy v1 journey plus the four-level flow (repo lock, level gates, L1-L4 submissions, artifacts, publication) and asserts the split (staff routes 404 on the participant base). `scripts/four_level_journey.py` walks the same four-level flow standalone with per-ticket L3/L4 scoring assertions, also against the split stack (`--staff-base`), in the same CI job — it runs after the re-seed step described in Job 6, so each journey starts from the freshly seeded demo dataset (only the two stubbed regression tests follow it: `scripts/tests/test_drain_logic.py` and `scripts/tests/test_run_dev_health.sh`).

### Advisory CodeQL workflow: `.github/workflows/codeql.yml`

CodeQL lives in a separate workflow so it can never block a merge. It runs on pushes and pull requests to `main` and on a weekly Monday schedule. A three-entry matrix analyzes `actions`, `javascript-typescript` and `python` with `build-mode: none`. The `Analyze (...)` job requests `security-events: write` to publish results as code scanning alerts in the repository Security tab, and sets `continue-on-error: true`: a scan failure appears as a failed step in the Actions UI and produces alerts, but the workflow stays green. It is intentionally not in the required check list in Section 4. Anyone who wants the feedback reads the Security tab; nobody has to act on it before merging. GitHub downgrades the token on pull requests from forks, so those runs may execute without uploading alerts; the scan still remains non-blocking.

Actions are pinned to full commit SHAs with version comments, matching `ci.yml`: `actions/checkout` v7.0.1 and `github/codeql-action` v4.39.5 (v4 is the latest major release; v3 is deprecated in December 2026). UNVERIFIED: this workflow has not run on GitHub yet. Its non-blocking behavior and alert upload must be observed on the first Actions run before treating any of it as evidence.

## 2. Secrets needed

- No repository secrets are required by the required jobs or the advisory CodeQL workflow. The secret scan and CodeQL read the automatically provided `GITHUB_TOKEN`; backend test shards use the conftest-provided test secret and dev role credentials scoped to their own throwaway service database; frontend jobs need nothing.
- The Pages deploy uses the repository secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` (least-privilege, never echoed). If backend image push / SSH automation is added later, introduce exactly the tokens those steps need as GitHub Actions secrets under the same rules.
- Secret hygiene (SEC-04 area): no production JWT secret in CI; the production `JWT_SECRET` lives only in the VM env file.

## 3. What CI deliberately does NOT do (yet)

- Frontend CD is manual-only by owner decision: `deploy-pages.yml` publishes the
  participant SPA to Cloudflare Pages (project `bughunt-frontend`) only when an
  operator runs it via `workflow_dispatch` from `main` — the workflow refuses
  any other ref, so an unreviewed branch can never reach production. Every
  merge/push stays CI-only (the `frontend-quality` job already builds and
  scans both artifacts on every pull request). Backend deploys remain manual
  per `DEPLOYMENT_RUNBOOK.md` until a compose-based pipeline is proven on the
  real VM.
- No arm64 image builds or image scanning (the committed Dockerfile has no image build or arm64 test in CI yet; the D1 guide requires arm64-tested images before event day).
- No load rehearsal and no external penetration test: both are readiness gates that a workflow cannot satisfy.
- Branch protection is a GitHub repository setting, not a workflow step; its status must be checked on GitHub and cannot be inferred from this file.

## 4. Mandatory first-run verification (OPS-02)

The first real CI run MUST be verified on GitHub, not assumed from the committed workflow:

1. `.github/workflows/ci.yml` is committed; on any change to it, observe the next Actions run on the exact commit.
2. Open the Actions tab; all twelve logical jobs must be green on the actual runner (Ubuntu-latest). Confirm that nineteen runner jobs appear: eight shard runners plus secret scan, backend quality, matrix guard, coverage gate, process isolation, split-stack e2e, frontend quality, option-b tests, challenge parity, source hygiene and container smoke.
   - Common first-run failures to expect and fix: service-container health timing, Node/Python version mismatches, linter strictness differences, missing `psql` in the backend jobs, coverage artifacts not uploaded or not combining.
3. Record the green run URL and date in the readiness evidence alongside `runbooks`.
   - The master docs' rule applies: the live event must never be the first full run of any pipeline.
4. Branch protection: once green, require all twelve logical jobs (secret scan, backend quality, the matrix guard, the eight backend test shards, the backend coverage gate, process isolation, backend e2e, frontend quality, option-b tests, challenge parity, source hygiene and container smoke) before merging to main, so the event branch cannot regress silently. The sharded runners are separate check names; the coverage gate keeps the original backend tests check name. Do not add the three advisory `CodeQL (advisory) / Analyze (...)` checks to the required list.

## 5. Release flow (manual, documented)

- CI green -> tag/branch -> deploy per `DEPLOYMENT_RUNBOOK.md` Section 2 (compose pull/up on the VM, migrate.sh as owner, health + role tests + e2e journey against the deployment, `python3 scripts/verify_split.py` with the deployment database for the REM-002 evidence report, THEN go live).
- Immutable artifacts: pin image digests once images exist; never `latest` (master guide requirement).
- Change freeze during active rounds (OPS-03): CI may keep running, but deploys during a round are forbidden except emergency kill-switch env changes.
