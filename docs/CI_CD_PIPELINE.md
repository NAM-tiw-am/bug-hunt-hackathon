Status: sharded backend test workflow on 2026-11-28; upstream `main` run [#95](https://github.com/architgore050/bug-hunt-hackathon/actions/runs/46141529709) was green on the previous six-job workflow at `05796da64df844e8156dea4ad2b740397dd4e4b8`. This branch's run is pending. Advisory CodeQL workflow added on 2026-11-30; it has no GitHub run evidence yet.

# CI/CD Pipeline

Ownership note: the CI workflow is owned by the orchestrator track. This document describes the required workflow at `.github/workflows/ci.yml` and the advisory CodeQL workflow at `.github/workflows/codeql.yml`.

Deployment reality (verified 2026-11-28 from the repository only):

- The workflow file exists and defines eight logical jobs. Eight of them are the separate runner jobs expanded from the `backend-test-shards` matrix, so fifteen runners appear on a GitHub Actions run. The `backend-test-matrix-guard` job was split out of the coverage job on 2026-12-04 so registration drift fails in seconds; it is a required check in its own right.
- Upstream `main` run [#95](https://github.com/architgore050/bug-hunt-hackathon/actions/runs/46141529709) completed successfully on commit `05796da64df844e8156dea4ad2b740397dd4e4b8` across the previous six-job workflow. That is not evidence that the sharded workflow or this branch is green; the exact commit's run must be checked.
- The job list below matches the committed file. A remote run is not implied by the job definitions.

## 1. Workflow contract: `.github/workflows/ci.yml`

Triggers:

- `push` to `main` only.
- `pull_request` to `main` only.
- `contents: read` permission.
- Concurrency group per workflow and ref; `cancel-in-progress` is true for pull requests only.

### Job 1: secret-scan

Runs `gitleaks/gitleaks-action` with `fetch-depth: 0` so PR commits are available to the scanner. It uses the automatically provided `GITHUB_TOKEN`; no repository secret is configured.

### Job 2: backend-quality

Runs `ruff check .`, `ruff format --check .`, `bandit -q -r backend/app -ll` and `pip-audit` on Python 3.12 with both runtime and dev requirements installed. Dependencies come from a backend virtualenv cached under `backend/.venv` and keyed on `backend/requirements*.txt`; the same cache is restored by the test shards and the e2e job, so the install runs once per requirements change instead of once per job.

### Job 2b: backend-test-matrix-guard (required check)

Runs in seconds, independent of the shards, and is a required check in its own right (`Backend test matrix guard`). It fails fast when the shard matrix and `backend/tests` disagree in either direction: a `test_*.py` file that no shard runs (REM-081), or a shard entry with no matching file (which would otherwise make pytest fail with "file not found"). Moving the guard out of the coverage job means a registration mistake is reported immediately instead of after the whole matrix has run, and the `Backend tests (pytest + coverage)` check now reflects only the coverage gate.

### Job 3: backend-test-shards (eight matrix runners)

Purpose: run the pytest suite against a real PostgreSQL 17, because the suite's isolation and idempotency guarantees are database-enforced (unique constraints, role grants, SKIP LOCKED claims). The suite reseeds the database before every test, so it cannot share one database across parallel processes. The matrix gives each file group its own PostgreSQL service and its own `bughunt_test` database. `fail-fast` is off, so one failing shard does not hide the others.

Each runner:

1. Checks out, sets up Python 3.12, and restores the cached backend virtualenv (`backend/.venv`, keyed on `backend/requirements*.txt`, shared with the quality and e2e jobs); the install step runs only on a cache miss.
2. Starts a PostgreSQL 17 service container on `127.0.0.1:5433` with trust auth and a health check.
3. Creates `bughunt_test`, the three schemas and the `app_api` / `gt_admin` / `scheduler` roles plus grants via the shared `scripts/ci_bootstrap_db.sh` (single source of truth with the e2e job).
4. Applies `backend/migrations/` in order with `scripts/migrate.sh` once. The session fixture in `tests/conftest.py` skips its own `dev_db.sh` + `migrate.sh` bootstrap when `CI_PREPARED_DB=1` (set by this job), so migrations are no longer applied twice per runner.
5. Runs `python -m pytest <shard paths> -q --cov=app --cov-branch --timeout=120` from `backend/`. `COVERAGE_FILE` is `coverage.<group>` so each runner writes its own data file, uploaded as a `coverage.<group>` artifact.
   - `tests/conftest.py` sets a test-only `JWT_SECRET` and dev role passwords for the throwaway database, so no repository secrets are needed for these runners.
   - The shard paths are literals in the workflow `include` list and cover every `backend/tests/test_*.py` file at least once. Coverage is not exclusive: `tests/test_malpractice.py` and `tests/test_virtual_paths.py` each run in two shards (a pre-existing duplicate from the Bug 6 shard split), so those two files execute twice per run. Adding a test file requires adding it to a shard.

### Job 4: backend-tests (coverage gate, required check)

This job keeps the original `Backend tests (pytest + coverage)` check name so branch protection does not need a new entry for every shard. It runs even when a shard fails (`if: !cancelled()`) and fails immediately when any shard result is `failure` or `cancelled`. Otherwise it downloads the eight coverage artifacts, runs `coverage combine` and enforces `coverage report --fail-under=80` on the combined data. The gate is 4 points below the 84% combined total measured by a local full-suite `--cov=app --cov-branch` run over the same tests. A per-shard threshold would be wrong here because each group covers only part of `app`.

### Job 5: backend-e2e

Like Job 4, this job's name is a frozen branch-protection required check: `Backend e2e journey (live stack)` on `main`, matched by exact string (see the `NOTE` above the job in `.github/workflows/ci.yml`). The name was renamed from a hardcoded-count name to this capability-based label on 2026-12-04 because hardcoded counts drift. The branch-protection required-check string was flipped to the new name via the API the same day: the granular `required_status_checks/contexts` endpoints accepted the add/remove, while the full-protection PATCH/PUT shapes still return 404 on this repo. The name must stay stable; dynamic check counts belong in step names or script summaries, never in the job name.

PostgreSQL 17 service on port 5433, the shared `scripts/ci_bootstrap_db.sh` for roles and schemas and `scripts/migrate.sh` for migrations as in the shard runners (same cached virtualenv), `python seed.py --reset`, API on `127.0.0.1:8100` and `worker.py`, a health wait loop, then `python scripts/e2e_journey.py`, then a `python seed.py --reset` re-seed step and `python scripts/four_level_journey.py` (each journey is contracted to run against the freshly seeded demo dataset; the legacy journey leaves the event live with levels submitted, so the four-level journey would otherwise start from a dirty database). Both scripts exit nonzero when a check fails. Two stubbed regression steps close the job after the four-level journey, `python scripts/tests/test_drain_logic.py` and then `bash scripts/tests/test_run_dev_health.sh`; neither needs a live stack. The job is active, not a future item.

### Job 6: frontend-quality

Node 22: `npm ci`, `npm audit --audit-level=high`, `npm run lint`, `npm test` and `npm run build` (`tsc -b && vite build`) in `frontend/`.

### Job 7: source-hygiene

Greps for em dashes in frontend source and for TODO/Lorem/XXX in platform code. The placeholder ban deliberately excludes the challenge-app, which is participant-facing challenge material rather than platform code.

### E2E journey gate

The e2e journey needs the API, worker and a seeded database; Job 5 provides them. Treat its checks as a required gate before event readiness (the script prints the checks-passed summary; the count grows with each wave's coverage, so trust the summary, not a fixed number here). It exercises the legacy v1 journey plus the four-level flow (repo lock, level gates, L1-L4 submissions, artifacts, publication). `scripts/four_level_journey.py` walks the same four-level flow standalone with per-ticket L3/L4 scoring assertions and runs as the final journey step of Job 5, after the re-seed described above (only the two stubbed regression tests follow it: `scripts/tests/test_drain_logic.py` and `scripts/tests/test_run_dev_health.sh`).

### Advisory CodeQL workflow: `.github/workflows/codeql.yml`

CodeQL lives in a separate workflow so it can never block a merge. It runs on pushes and pull requests to `main` and on a weekly Monday schedule. A three-entry matrix analyzes `actions`, `javascript-typescript` and `python` with `build-mode: none`. The `Analyze (...)` job requests `security-events: write` to publish results as code scanning alerts in the repository Security tab, and sets `continue-on-error: true`: a scan failure appears as a failed step in the Actions UI and produces alerts, but the workflow stays green. It is intentionally not in the required check list in Section 4. Anyone who wants the feedback reads the Security tab; nobody has to act on it before merging. GitHub downgrades the token on pull requests from forks, so those runs may execute without uploading alerts; the scan still remains non-blocking.

Actions are pinned to full commit SHAs with version comments, matching `ci.yml`: `actions/checkout` v7.0.1 and `github/codeql-action` v4.39.5 (v4 is the latest major release; v3 is deprecated in December 2026). UNVERIFIED: this workflow has not run on GitHub yet. Its non-blocking behavior and alert upload must be observed on the first Actions run before treating any of it as evidence.

## 2. Secrets needed

- No repository secrets are required by the eight required jobs or the advisory CodeQL workflow. The secret scan and CodeQL read the automatically provided `GITHUB_TOKEN`; backend test shards use the conftest-provided test secret and dev role credentials scoped to their own throwaway service database; frontend jobs need nothing.
- If deployment automation is added later (image build/push, Pages deploy, SSH to the VM), introduce exactly the tokens those steps need (`GH_TOKEN`/deploy key, Cloudflare API token, registry credentials) as GitHub Actions secrets, least-privilege, and never echo them.
- Secret hygiene (SEC-04 area): no production JWT secret in CI; the production `JWT_SECRET` lives only in the VM env file.

## 3. What CI deliberately does NOT do (yet)

- No deployment job: deploys are manual per `DEPLOYMENT_RUNBOOK.md` until a compose-based pipeline is proven on the real VM.
- No arm64 image builds or image scanning (the committed Dockerfile has no image build or arm64 test in CI yet; the D1 guide requires arm64-tested images before event day).
- No load rehearsal and no external penetration test: both are readiness gates that a workflow cannot satisfy.
- Branch protection is a GitHub repository setting, not a workflow step; its status must be checked on GitHub and cannot be inferred from this file.

## 4. Mandatory first-run verification (OPS-02)

The first real CI run MUST be verified on GitHub, not assumed from the committed workflow:

1. `.github/workflows/ci.yml` is committed; on any change to it, observe the next Actions run on the exact commit.
2. Open the Actions tab; all eight logical jobs must be green on the actual runner (Ubuntu-latest). Confirm that fifteen runner jobs appear: eight shard runners plus secret scan, backend quality, matrix guard, coverage gate, e2e, frontend quality and source hygiene.
   - Common first-run failures to expect and fix: service-container health timing, Node/Python version mismatches, linter strictness differences, missing `psql` in the backend jobs, coverage artifacts not uploaded or not combining.
3. Record the green run URL and date in the readiness evidence alongside `runbooks`.
   - The master docs' rule applies: the live event must never be the first full run of any pipeline.
4. Branch protection: once green, require all eight logical jobs (secret scan, backend quality, the matrix guard, the eight backend test shards, the backend coverage gate, backend e2e, frontend quality and source hygiene) before merging to main, so the event branch cannot regress silently. The sharded runners are separate check names; the coverage gate keeps the original backend tests check name. Do not add the three advisory `CodeQL (advisory) / Analyze (...)` checks to the required list.

## 5. Release flow (manual, documented)

- CI green -> tag/branch -> deploy per `DEPLOYMENT_RUNBOOK.md` Section 2 (compose pull/up on the VM, migrate.sh as owner, health + role tests + e2e journey against the deployment, THEN go live).
- Immutable artifacts: pin image digests once images exist; never `latest` (master guide requirement).
- Change freeze during active rounds (OPS-03): CI may keep running, but deploys during a round are forbidden except emergency kill-switch env changes.
