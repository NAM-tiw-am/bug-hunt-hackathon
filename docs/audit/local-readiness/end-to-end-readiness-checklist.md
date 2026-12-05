# End-to-End Readiness Checklist (Agent 6)

Concrete checklist for a full local run from clean checkout to results published (E2E journey green). Commands assume repo root `/tmp/work/bug-hunt-hackathon`. Environment available in this sandbox: PG17 binaries at `/tmp/my-project/tools/pg17/postgresql-17.4.0-x86_64-unknown-linux-gnu/bin`, Node 24, Python 3.12, no systemd (background processes must be nohup'd and tracked by pid).

## 0. Prerequisites (one-time)

- [ ] PostgreSQL binaries reachable: `PG_BIN=/tmp/my-project/tools/pg17/postgresql-17.4.0-x86_64-unknown-linux-gnu/bin` (auto-detected alternative `../tools/pg17/bin` relative to the repo — here the repo sits at `/tmp/work/bug-hunt-hackathon`, so export `PG_BIN` explicitly or symlink `tools/pg17` beside the repo).
- [ ] `node --version` >= 22 (sandbox: 24.22.3), `python3 --version` 3.12 (sandbox: 3.12.16).
- [ ] Free port 5434 (else pick `PGPORT` and mirror it everywhere: env `PGPORT`, DB URLs, tests).
- [ ] No `PYTHONPATH` pollution (or plan to `env -u PYTHONPATH` for every Python command).

## 1. Database up

- [ ] `export PG_BIN=/tmp/my-project/tools/pg17/postgresql-17.4.0-x86_64-unknown-linux-gnu/bin`
- [ ] `bash scripts/dev_db.sh` → expect: `Database bughunt ready on 127.0.0.1:5434 (roles: app_api, gt_admin, scheduler)`; first run initdb's into `../tools/pgdata` and writes `../tools/pg.log`.
- [ ] Failure modes: "no PostgreSQL binaries found" → set PG_BIN; "served by a cluster this script cannot access" → foreign cluster on 5434, rerun with `PGPORT=5435` (then mirror the port in backend/.env and tests).

## 2. Migrations

- [ ] `DB=bughunt PGUSER=pgadmin bash scripts/migrate.sh` → expect `migrations applied: 19` on a clean DB (0001–0019, no 0016 by design; self-bootstraps schemas + `app.schema_migrations`).

## 3. Backend venv + seed

- [ ] `cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt` (requirements-dev only if you also want ruff/pytest-cov parity with CI).
- [ ] `cd backend && env -u PYTHONPATH .venv/bin/python seed.py --reset` → expect dev credentials printed (password `Dev-only!Passw0rd!`; accounts organizer@, reviewer1@, p1.team1@… example.com).

## 4. API + worker

- [ ] `bash scripts/run_dev.sh --reset-seed` (shortcut: repeats steps 1-3 then nohups API + worker into `logs/api.log`, `logs/worker.log`), or manually:
  - `cd backend && env -u PYTHONPATH .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8100 &`
  - `cd backend && env -u PYTHONPATH .venv/bin/python worker.py &`
- [ ] Health: `curl http://127.0.0.1:8100/health` → `"database_app": "up", "database_gt": "up"`.
- [ ] Readiness: `curl http://127.0.0.1:8100/readyz` → `"status": "ready"` (proves migrations incl. 0014 feature_flags exist).
- [ ] Optional worker proof: `curl 'http://127.0.0.1:8100/health?detail=full' -H "Authorization: Bearer <organizer token>"` → `scheduler_leader_lock: held`.

## 5. Frontend

- [ ] `cd frontend && npm ci && npm run dev` → Vite on http://localhost:5173 (strictPort; proxies /v1 and /health to 8100).
- [ ] Production build parity (CI gate): `npm run build` (tsc -b && vite build) must succeed.

## 6. Verify E2E (the "results published" run)

- [ ] `env -u PYTHONPATH python3 scripts/e2e_journey.py` → expect the script's `N/N checks passed` summary, exit 0 (the count is loop-driven; quote the run log, not a static number — audit F-032). The journey itself drives the event to released results (stage end → evaluate → release), leaderboard visible, audit chain intact, CSV export, dispute filed and resolved, plus the four-level flow (repo lock, level gates, L1-L4 submissions, artifacts).

- [ ] Optional: backend pytest `cd backend && env -u PYTHONPATH .venv/bin/python -m pytest tests/ -q` (conftest bootstraps `bughunt_test` on the same cluster; do NOT set `TEST_DB=bughunt`).

## 7. Optional extras

- [ ] Marina challenge app: `cd challenge-app && npm ci && npm start` → http://localhost:4173 (SQLite, self-contained).
- [ ] A/B parity: `python3 scripts/check_challenge_parity.py` (spins both Marina variants on separate loopback ports with temp SQLite DBs).
- [ ] Load test (dev scale): `python3 scripts/load_test.py --base http://127.0.0.1:8100 --users 60` → prints p50/p95/p99; NOTE: it does NOT write `docs/LOAD_TEST_REPORT.md`; paste results by hand.

## 8. Teardown

- [ ] Stop API/worker (kill the nohup'd pids; worker drains on SIGTERM, REM-070), then `pg_ctl -D ../tools/pgdata stop` (or leave the cluster running between runs — dev_db.sh is idempotent).

## Known local dependencies

See `known-local-dependencies.md` (same directory) for the availability map (PG17 binaries path, Node 24, Python 3.12, no systemd).
