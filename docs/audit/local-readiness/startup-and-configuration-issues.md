# Startup and Configuration Issues (Agent 6)

Read-only audit of mismatches between README / ONBOARDING_GUIDE / DEPLOYMENT_RUNBOOK, the scripts, and code defaults. Date: 2026-12-01.

## Confirmed mismatches

1. **README quick-start omits `PGUSER`/`PGPASSWORD` consistency and the venv for steps 1-2 while requiring it for step 4.** Minor, but step 2 (`DB=bughunt PGUSER=pgadmin scripts/migrate.sh`) documents `PGUSER` while `run_dev.sh` passes both `PGUSER` and empty `PGPASSWORD`; a user who exported `PGPASSWORD` for another cluster gets surprising behavior. Low impact (trust auth).
2. **README says "Node 22+"** while the sandbox/CI actually run Node 24 (`node-version: '22'` in CI vs node 24 locally). `frontend/package.json` has no `engines` field, so Node version is advisory only; Vite 8 / React 19 work on both. Not a blocker; document the tested floor.
3. **`scripts/load_test.py` docstring claims it appends to `docs/LOAD_TEST_REPORT.md`** ("Results print to stdout and append to docs/LOAD_TEST_REPORT.md data section") but the code only prints to stdout — there is no file write anywhere in the script. Stale claim; the report must be updated by hand.
4. **`run_dev.sh` does not start the frontend** (correct per its header: "API server and the durable job worker"), but README step 5 lists the frontend command with `npm install` while ONBOARDING_GUIDE step 7 uses `npm ci`. Inconsistent install command (npm ci is reproducible from the lockfile; npm install can drift). Pick one in docs.
5. **Migration numbering gap:** `backend/migrations/` has 19 files with no `0016` (…0015 → 0017_workspace_tables → 0018 → 0019). Harmless — `migrate.sh` applies in filename order and tracks by name — but reviewers regularly flag the gap as a missing migration; a one-line comment in the migrations dir would prevent confusion.
6. **Duplicate-ish 0005 filenames:** `0005_ground_truth_flag_keys.sql` and `0005_ledger_award_unique.sql` share the ordinal 0005. Ordering is alphabetical so it is deterministic, but the convention elsewhere is one ordinal per migration; another confusion source.
7. **Port collision risk on 5434 is handled, but the remedy is manual:** dev_db.sh aborts on a foreign cluster and suggests `PGPORT=5435`, but the user must then mirror the port in `backend/.env` (or env) AND `backend/tests` (conftest honors `PGPORT`) — stated only in README/ONBOARDING pitfalls, not in the script's error output (the script does say "use the same PGPORT in backend/.env and backend/tests" — good; the .env may not exist yet since it is optional, so the failure mode is silent: code defaults still point at 5434).
8. **`run_dev.sh` health check is a single `sleep 2` + one curl** with no retry loop (CI's e2e job retries 30x). On a cold first boot (engine creation, Argon2 warmup) the API may not be up in 2 s and the script still exits 0 because `curl ... | head` is the last command's pipeline; a failed curl does not fail the script (`set -e` does not apply to the pipeline's head exit status → exit code comes from `head`, which succeeds on empty input). Silent false success.

## Error-prone spots (verified in code)

- **Working-directory sensitivity:** uvicorn must run from `backend/` (`python -m uvicorn app.main:app`) because `SettingsConfigDict(env_file=".env")` resolves `.env` relative to cwd; run_dev.sh cds correctly, README step 5 shows the cd, but a user running from repo root with `backend/.venv/bin/python -m uvicorn` misses the `.env` silently.
- **`PYTHONPATH` shadowing:** run_dev.sh strips `PYTHONPATH` (documented pitfall: ROS setups shadow pinned deps); manual commands in README do not strip it.
- **Seed reset is destructive:** `seed.py --reset` clears rows; ONBOARDING documents it, README step 4 uses it — fine for dev, but `run_dev.sh --reset-seed` maps to `--reset`, easy to trigger accidentally.
- **conftest bootstraps its own DB:** locally (no `CI_PREPARED_DB`) pytest runs dev_db.sh + migrate.sh against `TEST_DB=bughunt_test` on the same cluster — safe, but a user who set `TEST_DB=bughunt` would have tests reseed the dev database (nothing guards it).
- **Trailing empty-dirs repair in dev_db.sh:** recreating `pg_notify`/`pg_wal/...` subdirs after initdb is a workaround for environment restores; it silently masks an incomplete data directory rather than failing loudly.
- **`/readyz` requires migration 0014:** an API started against a pre-0014 schema looks "up" on `/health` but is not ready; run_dev.sh only curls `/health`, so a half-migrated DB passes the script.

## Missing prerequisites / gaps

- No `engines` field in `frontend/package.json` (Node floor is documentation-only).
- No Dockerfile/compose/systemd artifacts (stated honestly in DEPLOYMENT_RUNBOOK D1 section); local run is script-only.
- No health retry in run_dev.sh (see #8 above); no frontend startup orchestration anywhere.
- `docs/LOAD_TEST_REPORT.md` data section requires manual pasting (see #3 above).
- CI pins `pip>=26.2.0` and `pytest-cov==7.1.0` for the coverage gate; local pytest runs lack coverage wiring unless requirements-dev.txt is installed (it is, in CI; the README quick-start installs only requirements.txt, so a local `--cov` run differs from CI).

## What is NOT a problem (checked)

- Port defaults agree everywhere: PG 5434 (dev_db.sh, config.py, conftest default, .env.example), API 8100 (README, run_dev.sh, vite.config.ts proxy, e2e_journey.py default base, load_test.py default), frontend 5173 (vite strictPort, config.py frontend_origin default, .env.example).
- Role names/passwords agree between dev_db.sh, ci_bootstrap_db.sh, config.py defaults, conftest URLs, and CI env.
- `migrate.sh` self-bootstraps schemas, so it works against a bare database even without dev_db.sh (F-C-26 fix confirmed in code).
- e2e_journey.py flags the seeded FLAG-1 code (generated at packaging time into the untracked organizer manifest; the literal value was redacted here, see AUD-041 and docs/PACKAGING_FLAG_GENERATION.md) and demo emails match the seed (seed.py header + organizer/ manifests).
- CI's e2e env (`DATABASE_URL_APP`/`_GT` at 127.0.0.1:5433) correctly overrides code defaults for the service-container port.
