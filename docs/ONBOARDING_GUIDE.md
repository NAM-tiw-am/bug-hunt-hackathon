# Onboarding guide

Status: CURRENT. How a new team member (or agent) gets productive in under an hour. Commands assume the repo root `/home/z/my-project/bug-hunt-hackathon/`.

## Prerequisites

Python 3.12+, Node 22+, Git, and a local PostgreSQL 16 or 17. The scripts auto-detect binaries: `../tools/pg17/bin` if present, else `initdb`/`psql` on PATH, else the newest `/usr/lib/postgresql/*/bin` (override with `PG_BIN`). The dev cluster listens on 127.0.0.1:5434 (override `PGPORT`; keep `backend/.env` and `backend/tests` in sync). No other services: the queue is Postgres-backed (ADR-003), no Redis, no runner VM.

## 8-step local setup

```bash
# 1. clone and read the rules first
git clone <repo> bug-hunt-hackathon && cd bug-hunt-hackathon
cat AGENTS.md README.md

# 2. database, roles, schemas (creates app_api / admin_api / evaluator_app / gt_reader / gt_author + frozen legacy gt_admin / scheduler; app+gt+audit schemas)
DB=bughunt scripts/dev_db.sh

# 3. migrations (plain forward-only SQL, tracked in app.schema_migrations)
DB=bughunt PGUSER=pgadmin scripts/migrate.sh

# 4. Python dependencies (venv recommended; system Python may be externally managed)
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt && cd ..

# 5. seed the Fall Back preset (dev-only credentials printed at the end)
cd backend && .venv/bin/python seed.py --reset && cd ..

# 6. run the three runtime processes (one script; ports, identities and logs per run_dev.sh)
scripts/run_dev.sh          # participant API :8100 (app_api, GT-free); staff/admin API :8101
                            # (admin_api + gt_author); evaluator_worker.py (evaluator_app + gt_reader); logs in logs/
# equivalent manual starts, from backend/:
#   env -u DATABASE_URL_GT -u DATABASE_URL_ADMIN .venv/bin/python -m uvicorn app.participant_app:app --port 8100 &
#   DATABASE_URL_APP=postgresql+psycopg://admin_api:admin_api_dev@127.0.0.1:5434/bughunt \
#     DATABASE_URL_GT=postgresql+psycopg://gt_author:gt_author_dev@127.0.0.1:5434/bughunt \
#     .venv/bin/python -m uvicorn app.staff_app:app --port 8101 &
#   DATABASE_URL_APP=postgresql+psycopg://evaluator_app:evaluator_app_dev@127.0.0.1:5434/bughunt \
#     DATABASE_URL_GT=postgresql+psycopg://gt_reader:gt_reader_dev@127.0.0.1:5434/bughunt \
#     .venv/bin/python evaluator_worker.py &

# 7. run the frontend (TWO consoles on the split stack)
cd frontend && npm ci
npm run dev        # participant console: Vite on http://localhost:5173 (staff /v1 families proxied to :8101, rest to :8100)
npm run dev:staff  # staff/admin console: Vite on http://localhost:5174 (ALL /v1 proxied to the staff API on :8101) - run in a second terminal; the admin/review console lives ONLY in this artifact

# 8. prove the stack: backend tests + E2E journey (split stack)
cd backend && .venv/bin/python -m pytest tests/ -q
.venv/bin/python ../scripts/e2e_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101
```

Login with a seeded organizer account to reach admin views; seeded participant accounts exercise the participant loop.

## Where to read first

1. `README.md` (layout, quick start), 2. `AGENTS.md` (engineering invariants 1-9, trust rules), 3. `docs/SYSTEM_ARCHITECTURE.md`, 4. `docs/API_REFERENCE.md`, then `docs/SOURCE_OF_TRUTH_AND_TRACEABILITY.md` for how sources rank. Read `docs/GROUND_TRUTH_ISOLATION.md` before touching gt-adjacent code.

## How to run the quality gates

- Backend: `cd backend && python -m pytest tests/ -q` (auth, authorization, gt isolation + grant matrix, process/adversarial isolation, idempotency, matching, scoring). The no-DB subset runs anywhere: `PGPORT=5499 python -m pytest tests/test_matching.py tests/test_config.py tests/test_argon2_bound.py tests/test_virtual_paths.py tests/test_flag_hygiene.py tests/test_storage_adapter.py tests/test_rate_limit_eviction.py tests/test_evaluator_matching.py tests/test_auth_security_primitives.py tests/test_process_isolation.py tests/test_adversarial_isolation.py -q`.
- Split evidence: `python3 scripts/verify_split.py` re-proves the process/credential split (env purity, import graph, routes, manifests, participant artifact; DB grant matrix when a PostgreSQL is reachable) and writes `docs/implementation/REM-002/EVIDENCE.md`.
- E2E: `python scripts/e2e_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101` (across organizer, participant, reviewer, release, flags, audit, with staff-family 404 probes on the participant base).
- Frontend: `cd frontend && npm run build` builds BOTH artifacts; `scripts/check_participant_bundle.sh` scans the participant one (CI also greps for TODO/Lorem/XXX).
- CI parity: `.github/workflows/ci.yml` has twelve logical jobs (secret scan, backend quality, the backend test matrix guard, eight backend test shards, the backend coverage gate, process isolation, backend e2e on the split stack, frontend quality with the participant artifact scan, option-b tests, challenge parity, source hygiene, container smoke). Check the exact commit's run on GitHub — this branch's run is UNVERIFIED until observed (L-15). `.github/workflows/codeql.yml` is a separate advisory scan that is never a required check; its first GitHub run is also UNVERIFIED.

## How to make a safe change

- Migrations: append a new ordered SQL file to `backend/migrations/`, forward-only, expand/contract; never edit an applied file; no destructive change without a forward fix (AGENTS.md invariant 8).
- Ledger: `app` score ledger is append-only. Corrections are reversal/adjustment entries referencing the original; never UPDATE/DELETE rows (invariant 3).
- Ground truth: participant-facing code must never touch the `gt` schema; the `app_api` role enforces this at the DB level, and the participant process fails closed on any GT env/module/route. The GT session (`app/db_gt.py`) may be imported only by the allowlisted modules (evaluator paths, `admin_gt.py`, staff/evaluator wiring, seed) — enforced by `tests/test_process_isolation.py::test_gt_session_import_allowlist` (invariant 2).
- Submissions: reserve idempotency key first, lock the stage row, read `clock_timestamp()` once, validate in order, commit in one transaction (invariant 5).
- Errors: use the envelope in `backend/app/errors.py` with a stable catalog code; never leak stack traces or account existence (invariant 7).
- Time/state/truth: the server owns eligibility, deadlines, verdicts and scores; identity from the token, never the body (invariant 1).

## Seed reset workflow

`cd backend && python seed.py --reset` rebuilds the demo event (Fall Back preset: 6 Dec 2026, 180 min, teams 4-5, schedule 15/10/30/35/60/25/5, 10 teams x 5 participants) and prints dev credentials. Use it between test runs; never run seed against anything resembling production (L-20).

## Common pitfalls

- Port conflicts: if another PostgreSQL cluster already serves 127.0.0.1:5434 (a container, another checkout), `scripts/dev_db.sh` says so and you pick a free port with `PGPORT=`; mirror that port in `backend/.env` and `backend/tests/conftest.py` (`PGPORT` env is honored).
- Foreign PYTHONPATH: if your shell sources something like ROS, its `PYTHONPATH` entries rank ahead of the venv and can shadow pinned deps (pytest may even auto-load foreign plugins). Run project Python commands as `env -u PYTHONPATH .venv/bin/python ...` or unset `PYTHONPATH` first; `scripts/run_dev.sh` already strips it.
- Binaries: if `scripts/dev_db.sh` reports no `initdb`/`pg_ctl` found, no supported install was detected; set `PG_BIN` to a PostgreSQL `bin` directory.
- Roles: `app_api` cannot read `gt` by design. If a query fails with permission denied, you are in the wrong session, not hitting a bug.
- Rate limiter restarts: limits are in-process and reset when the API restarts (L-05); do not tune limits from a single restart test.
- Stage lifecycle: a stage must go sealed->armed->started through the admin API. Direct state edits cause validation-order failures in submissions.
- Hidden feedback: participant endpoints must not leak verdicts pre-release; if your feature seems to show scores early, it violates invariant 6.
- Refresh tokens rotate on use; a duplicated request right after rotation can trip reuse detection within the 10 s grace window (`refresh_reuse_grace_s`).

## Where each kind of task goes

| Task | Location |
| --- | --- |
| New participant endpoint | `backend/app/routers/<area>.py` + mount in `app/participant_app.py::PARTICIPANT_ROUTERS` (requires updating the committed route inventory in `tests/test_process_isolation.py` in the same PR) |
| New staff/admin endpoint | staff router (`admin*.py`, `review.py`, ...) + mount in `app/staff_app.py::STAFF_ROUTERS` (staff route inventory update in the same PR) |
| New async work | job handler in `backend/app/jobs.py` registry + logic in `backend/app/evaluator.py`; must be idempotent |
| Schema change | new file in `backend/migrations/` + models in `backend/app/models_app.py` (role grants live in `scripts/dev_db.sh`/`ci_bootstrap_db.sh`, never migrations) |
| Frontend page | participant surfaces: `frontend/src/pages/participant/` (imported by `ParticipantApp.tsx` only); staff/reviewer surfaces: `pages/admin|review/` (imported by `StaffApp.tsx` only — the participant artifact scan fails CI on any leak) |
| Docs | this `docs/` directory; follow existing Status headers and honesty markers |
| Scoring rules | `backend/app/scoring.py`; weights live in event config, not code (ADR-006) |
