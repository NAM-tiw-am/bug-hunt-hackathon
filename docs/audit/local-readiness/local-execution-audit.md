# Local Execution Audit (Agent 6)

Status: describes the actual local execution path as read from the repo (README quick-start, scripts, backend code, CI recipe). No processes were started by this audit; the orchestrator owns execution. Date: 2026-12-01.

## 1. Processes and what starts them

| Process | Started by | Command (cwd `backend/`) | Port / socket |
| --- | --- | --- | --- |
| PostgreSQL 16/17 (dev cluster) | `scripts/dev_db.sh` (also called by `scripts/run_dev.sh` step 1, and by `backend/tests/conftest.py` when not `CI_PREPARED_DB=1`) | `initdb -D ../tools/pgdata -U pgadmin --auth=trust` then `pg_ctl -D ... -o "-p 5434 -k /tmp -c listen_addresses=127.0.0.1" start` | 127.0.0.1:5434 (env `PGPORT`; log `../tools/pg.log`; unix socket dir `/tmp`) |
| Migrator (short-lived) | `scripts/migrate.sh` | `psql -w -d bughunt -f backend/migrations/*.sql` as `PGUSER=pgadmin` | — |
| Seeder (short-lived) | manual `python seed.py --reset`, or `scripts/run_dev.sh` | `env -u PYTHONPATH backend/.venv/bin/python seed.py --reset` | — |
| Participant API (FastAPI/uvicorn) | `scripts/run_dev.sh` (nohup) or manual | `python -m uvicorn app.participant_app:app --host 127.0.0.1 --port 8100` (GT env fail-closed removed) | 127.0.0.1:8100; logs `logs/api.log` |
| Staff/admin API (FastAPI/uvicorn) | `scripts/run_dev.sh` (nohup) or manual | `python -m uvicorn app.staff_app:app --host 127.0.0.1 --port 8101` | 127.0.0.1:8101; logs `logs/staff-api.log` |
| Evaluator worker (durable jobs + deadline scan) | `scripts/run_dev.sh` (nohup) or manual | `python evaluator_worker.py` (NOT the legacy `worker.py` - the split-stack entrypoint, identity-pinned evaluator_app + gt_reader) | none (polls app.jobs every 2 s); logs `logs/worker.log` |
| Frontend (Vite dev server) | manual only | `npm run dev` in `frontend/` | 5173 (strictPort), proxies `/v1` + `/health` to 8100 |
| Marina challenge app (participant target, optional) | manual only | `cd challenge-app && npm ci && npm start` | 4173 (`config/default.js` port; env `MARINA_PORT`/`MARINA_HOST`) |

Startup order that actually works (REM-002 split stack): dev_db.sh (PG up + roles + schemas) → migrate.sh (schemas exist; self-bootstraps `app.schema_migrations`) → venv deps → `seed.py --reset` → participant API (8100) + staff API (8101) + evaluator_worker.py → frontend `npm run dev`. `scripts/run_dev.sh [--no-seed|--reset-seed]` chains steps 1-4 (DB, migrate, seed, all three processes nohup-detached, health curl) but never the frontend.

## 2. Background workers

A real worker exists: `backend/worker.py` (one trusted process, D1 profile). It claims jobs from `app.jobs` with `FOR UPDATE SKIP LOCKED` + leases, runs handlers outside the claim transaction, retries with backoff, dead-letters after max attempts, polls every 2 s (`POLL_INTERVAL_S`), runs a singleton auto-submit deadline scan every 10 s guarded by a session advisory lock (`AUTO_SUBMIT_LEADER_LOCK_KEY`, REM-021 leader election), and drains on SIGTERM/SIGINT (REM-070). The API does NOT start the worker; both must be launched separately (run_dev.sh does both). Evaluator handlers are registered via imports (`app.evaluator`, `app.evaluator_level`, `app.artifacts`, `app.workspace_submissions`).

Process startup (REM-002 split stack, per process): `app.participant_app.py` boots the app-schema engine only and FAILS CLOSED if any GT-flavored env variable reaches it; `app.staff_app.py` boots the admin_api + gt_author engines (gt initialized explicitly at startup); `evaluator_worker.py` boots evaluator_app + gt_reader (read-only GT inside job handlers) and refuses to boot on any other role pair. `validate_production_config()` runs the fail-closed production check (production only; dev boots on dev defaults). `/health` probes the process's own DB engines; `/readyz` additionally requires `app.schema_migrations`, `app.jobs`, `app.feature_flags` to exist (i.e. migrations 0014+ applied).

## 3. Required environment variables (dev)

None are required: `backend/app/config.py` ships dev defaults matching the dev cluster exactly (DB URLs `app_api:app_api_dev@127.0.0.1:5434/bughunt`, `gt_admin:gt_admin_dev@...`, JWT dev secret, `frontend_origin=http://localhost:5173`). A `backend/.env` file is optional (pydantic-settings reads it; `extra="ignore"`). `backend/.env.example` documents the full template (`PROFILE`, `ENVIRONMENT`, `DATABASE_URL_APP`, `DATABASE_URL_GT`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `JWT_SECRET`, `JWT_ALGORITHM`, `ACCESS_TOKEN_TTL_S`, `REFRESH_TOKEN_TTL_S`, `COOKIE_DOMAIN`, `MAX_SESSIONS_PER_USER`, `PASSWORD_MIN_LENGTH`, `MAX_BODY_BYTES`, `SUBMISSION_MAX_DESC_CHARS`, `MAX_CONCURRENT_REQUESTS_PER_USER`, `RUNNER_ENABLED`, `AI_ASSESSMENT_ENABLED`, `TELEMETRY_ENABLED`, `LOG_LEVEL`, `FRONTEND_ORIGIN`).

Env vars the scripts use: `DB` (database name, default `bughunt`), `PGPORT` (5434), `PGHOST`, `PGUSER` (pgadmin), `PGPASSWORD`, `PGDATA` (default `$REPO_ROOT/../tools/pgdata`), `PG_BIN` (override binary dir), `PYTHON` (run_dev.sh; prefers `backend/.venv/bin/python`). Tests: `TEST_DB`, `PGPORT`, `CI_PREPARED_DB`, `JWT_SECRET` (set by conftest itself).

Roles created by dev_db.sh / ci_bootstrap_db.sh: `app_api` (password `app_api_dev`), `gt_admin` (`gt_admin_dev`), `scheduler` (`scheduler_dev`) — known dev-only passwords; `pgadmin` superuser has no password (trust auth).

## 4. External service dependencies

None beyond PostgreSQL. No Redis, no runner VM, no email, no Docker locally (CI uses a `postgres:17-alpine` service container, trust auth, `POSTGRES_USER=pgadmin`). The Marina challenge app is a standalone Node/Express + SQLite app (its own port 4173, sqlite file, `npm ci`). Parity harness `scripts/check_challenge_parity.py` spins both Marina variants on separate loopback ports with temporary SQLite DBs. Optional external: `HIDDEN_TEST_RUNNER_PATH` executable (unset by default).

## 5. What the README quick-start actually does, step by step

1. `DB=bughunt scripts/dev_db.sh` — locates PG binaries (PG_BIN → `../tools/pg17/bin` → PATH → `/usr/lib/postgresql/*/bin`), initdb trust auth into `../tools/pgdata` if absent (repairing stale pid file and empty runtime dirs), `pg_ctl start` on 127.0.0.1:5434 with socket dir `/tmp`, connectivity guard (psql -w as pgadmin; a foreign cluster aborts with a pointer to `PGPORT=5435`), creates DB `bughunt` + schemas app/gt/audit + roles + grants (same grant block as ci_bootstrap_db.sh).
2. `DB=bughunt PGUSER=pgadmin scripts/migrate.sh` — same binary discovery, self-bootstraps schemas + `app.schema_migrations`, applies `backend/migrations/*.sql` in filename order (35 files on the delivered tree: 0001-0035, numbering has the duplicated `0005` pair and no `0016` by design; count re-derived per audit F-032, DB-4 completion migrations 0033-0035 recorded in MIGRATION_RUNBOOK §2 items 9-11), idempotent via the tracking table.

3. venv: `cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` (fastapi 0.165.0, uvicorn[standard] 0.44.0, sqlalchemy, psycopg[binary], argon2-cffi, pyjwt, pydantic-settings, httpx, brotli...).
4. Seed: `python scripts/build_marina_challenge.py --flags-only` (once per checkout; generates the untracked packaging-time flag manifests) then `cd backend && .venv/bin/python seed.py --reset` which applies the Fall Back event preset (6 Dec 2026), staff + 9 participants in 2 teams, two challenge versions (papyrus from `challenge-app/` via PARTICIPANT_FILES.json, marina from `challenge-app-option-b/`), GT from `organizer/gt-manifest.json` + FLAG-1 and sidequest flags from the untracked manifests `organizer/flag-1-plaintext.json` and `organizer/sidequest-plaintext.json` (never committed); prints dev credentials (password `Dev-only!Passw0rd!`).
5. APIs + evaluator + frontend: participant API 8100 and staff API 8101 (background), evaluator_worker.py (background), `npm ci && npm run dev` (5173, proxying /v1 to 8100).

Verification: `scripts/e2e_journey.py` (historical evidence, labeled as such: the four-level journey work ran 127/127 checks on branch `v3.6-orchestration`, commit `1479736`, and the previous journey on main was a 46-check run - that 46 is the number the old CI job name used to hardcode; current check counts are deliberately not hardcoded anywhere: each journey prints its own `N/N checks passed` summary at runtime and CI green equals the live-stack gate, not a number in a name. Condition-based job drain and real non-empty L1/L2 findings plus discriminating per-ticket L3/L4 scoring content. Expects running API+worker+seeded DB; organizer lifecycle → participant submissions with idempotency/cooldown → reviewer queue → flags → release → results/leaderboard/audit chain/CSV export → dispute → four-level scoring reconciliation). Demo accounts `organizer@`, `reviewer1@`, `p1.team1@`.. `example.com`. Marina optional on 4173. The CI job display name is now capability-based: `Backend e2e journey (live stack)` (renamed from the hardcoded 46-checks name, 2026-12-04; the required-check string in branch protection was flipped to the new name via the API the same day - the granular `required_status_checks/contexts` endpoints accepted the add/remove where the full-protection PATCH/PUT shapes return 404). `README.md` already carries the script-summary wording; live count expectations are gone from CI and the readiness docs, while dated frozen audit records elsewhere (for example `docs/audit/qa/testing-audit.md`) keep their pinned counts as history.


## 6. CI recipe (reference for a headless local run)

`.github/workflows/ci.yml` `backend-e2e` job is the canonical "clean environment" recipe: postgres:17-alpine service (trust, pgadmin, host port 5433) → `bash scripts/ci_bootstrap_db.sh` (`CI_DB=bughunt`, `PGPORT=5433`; creates DB, schemas, roles, grants) → `bash scripts/migrate.sh` with `DB=bughunt PGUSER=pgadmin` → `cd backend && python seed.py --reset` → start uvicorn 8100 + worker.py in background → poll `/health` up to 30 s → `python scripts/e2e_journey.py` with `DATABASE_URL_APP`/`DATABASE_URL_GT` env overrides pointing at 127.0.0.1:5433. Test shards use `CI_DB=bughunt_test`, `CI_PREPARED_DB=1` so conftest skips re-bootstrapping. Frontend CI: node 22, `npm ci`, `npm audit`, `npm run lint` (oxlint), `npm test` (node --test), `npm run build` (tsc -b && vite build).
