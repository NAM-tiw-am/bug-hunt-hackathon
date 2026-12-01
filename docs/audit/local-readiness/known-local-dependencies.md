# Known Local Dependencies (Agent 6)

Dependency map for a full local run, with availability status in this sandbox (checked 2026-12-01; nothing was started — the orchestrator owns execution).

| Dependency | Version / location | Status | Used by | Notes |
| --- | --- | --- | --- | --- |
| PostgreSQL binaries | 17.4.0 at `/tmp/my-project/tools/pg17/postgresql-17.4.0-x86_64-unknown-linux-gnu/bin` (`initdb`, `pg_ctl`, `psql`, `pg_isready`, `pg_dump` present) | Available | dev_db.sh, migrate.sh, parity harness (none needed) | Auto-detection looks at `$REPO/../tools/pg17/bin`; repo is at `/tmp/work/bug-hunt-hackathon`, so export `PG_BIN` explicitly or place a `tools/pg17` symlink beside the repo. |
| Dev cluster data dir | `/tmp/my-project/tools/pgdata` (PG_VERSION exists; `../tools/pgdata` relative to repo) | Pre-initialized | dev_db.sh | Reused as-is when present; stale `postmaster.pid` is auto-repaired; empty runtime subdirs recreated after initdb. |
| Python | 3.12.16 (system) | Available | backend, scripts | README asks 3.12+; venv at `backend/.venv`. |
| Backend wheels | `backend/requirements.txt` (fastapi 0.165.0, uvicorn[standard] 0.44.0, sqlalchemy>=2.0.44, psycopg[binary]>=3.2.10, argon2-cffi, pyjwt, pydantic-settings, httpx, brotli) + `requirements-dev.txt` (ruff 0.17.6, bandit, pip-audit, pytest-cov 7.1.0, pytest-timeout) | Needs install | API, worker, seed, tests | Runtime deps only for a plain local run; dev extras only for CI-parity quality gates. |
| Node.js | 24.22.3 (`node --version`) | Available | frontend dev/build, challenge-app | README/CI say Node 22+; no `engines` field enforces it; 24 works for Vite 8 / React 19 / oxlint. |
| Frontend packages | `frontend/package.json` + lockfile (`npm ci`) | Needs install | Vite dev server (5173), build, lint (oxlint), node --test | `npm ci` (CI + ONBOARDING) preferred over `npm install` (README quick-start). |
| challenge-app packages | `challenge-app/package.json` (`node server.js`) | Needs install (optional) | Marina on 4173 | Self-contained SQLite; optional for the platform E2E. |
| PostgreSQL service container | `postgres:17-alpine` (CI only) | N/A locally | CI test shards + e2e | Local equivalent is the dev_db.sh cluster; CI uses trust auth + `POSTGRES_USER=pgadmin` on host port 5433. |
| Redis / message broker | — | Not needed | — | Queue is Postgres-backed (`app.jobs`, SKIP LOCKED + leases; ADR-003). |
| Docker / systemd | — | Absent in sandbox | D1 profile only | D1 artifacts (compose, systemd, cloudflared) not built yet per DEPLOYMENT_RUNBOOK; background processes must be nohup'd + pid-tracked. |
| Internet access | pip/npm registries | Required at install time | venv + npm ci | Nothing at runtime; AI/email/runner switches default off (`RUNNER_ENABLED`, `AI_ASSESSMENT_ENABLED`, `TELEMETRY_ENABLED` false). |

Ports to keep free locally: 5434 (PostgreSQL dev), 8100 (API), 5173 (Vite), optionally 4173 (Marina) and 5433 (only if replicating the CI container layout). Secrets: dev-only by design (role passwords `app_api_dev` / `gt_admin_dev` / `scheduler_dev`, JWT dev sentinel); `backend/.env` optional because `backend/app/config.py` defaults match the dev cluster exactly, and production boots fail closed on any of these sentinels (`validate_production_config`).
