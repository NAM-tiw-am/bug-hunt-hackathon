# Bug Hunt CTF: Fall Back platform

The event platform for **Fall Back**, a full-stack software debugging challenge
run by the Software Development Club at VIT Bhopal University (proposed date
6 December 2026). Teams receive a small full-stack application with planted
defects, reproduce the failures, trace root causes, repair the app, and report
everything through this platform. Verified CTF flags add capped bonus points.

Everything in this repository is a v1 one-shot build: the platform runs
locally today. A load-test script is included, but the 50-participant rehearsal
has not been executed, so the platform is not yet load-verified at that cap
(see `docs/LOAD_TEST_REPORT.md`). The repository documents its own limits
honestly.

## Repository layout

| Path | What it is |
| --- | --- |
| `backend/` | FastAPI API (participant/staff), durable PostgreSQL job queue, worker, seed |
| `backend/tests/` | PostgreSQL-backed integration and regression tests (idempotency, IDOR, account lifecycle, ground-truth isolation, scoring, publication and review workflows) |
| `backend/migrations/` | Ordered SQL migrations applied by `scripts/migrate.sh` |
| `frontend/` | React 19 + Vite + TypeScript + Tailwind 4 ("Case File" design system); TWO SPA artifacts on the split stack — the participant console and the staff/admin console (`npm run dev` on :5173 / `npm run dev:staff` on :5174; `npm run build` emits `dist/participant` and `dist/staff`) |
| `challenge-app/` | "Marina", the Node/Express challenge app (clean source; `scripts/build_marina_challenge.py` generates an injected variant in `challenge-app-injected/` with 22 planted award units + FLAG-1 + 8 side quests) |
| `challenge-app-option-b/` | "Marina", the clean nginx + FastAPI + SQLite source with the same frontend; its `PARTICIPANT_FILES.json` drives seeding and no defects or flags are planted yet |
| `docs/` | The full documentation set (27+ documents, see below) |
| `scripts/` | Dev bootstrap, migrations, seed reset, E2E journey, load test |
| `.github/workflows/` | CI: required checks (secret scan, backend quality, the backend test matrix guard, eight PostgreSQL-backed test shards + coverage gate, process isolation, backend E2E on the split stack, frontend quality incl. both artifact scans, option-b tests, challenge parity, source hygiene, container smoke) plus an advisory CodeQL scan that is feedback only and never blocks a merge |
| `.opencode/skills/` | Project-local OpenCode skills: eight-lens code review suite and `be-ambitious` |

## Quick start (D0 local profile)

Requirements: Python 3.12+, Node 22+, a local PostgreSQL 16 or 17. The scripts
auto-detect binaries: `../tools/pg17/bin` if present, else `initdb`/`psql` on
PATH, else the newest `/usr/lib/postgresql/*/bin`; override with `PG_BIN`. The
dev cluster listens on 127.0.0.1:5434 (override `PGPORT`, and keep
`backend/.env` and `backend/tests` in sync).

**No password is needed anywhere in setup.** The dev cluster is initialized
with trust auth, so `pgadmin` has no password and localhost connections are
never password-checked (see `.env` for the role passwords used by the app
itself: `app_api_dev`, `admin_api_dev`, `evaluator_app_dev`, `gt_reader_dev`,
`gt_author_dev`, plus frozen legacy roles). If `psql` ever
prompts for a password, a different PostgreSQL cluster is listening on that
port; `scripts/dev_db.sh` detects this and tells you to pick another one
(`PGPORT=5435`).

```bash
# 1. database, roles, schemas (roles: app_api, admin_api, evaluator_app,
#    gt_reader, gt_author + frozen legacy gt_admin/scheduler)
DB=bughunt scripts/dev_db.sh

# 2. migrations (plain versioned SQL, tracked in app.schema_migrations)
DB=bughunt PGUSER=pgadmin scripts/migrate.sh

# 3. Python dependencies (a venv is recommended; system Python may be managed)
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt

# 4. seed demo data (dev-only credentials, printed at the end)
cd backend && .venv/bin/python seed.py --reset

# 5. the three runtime processes (REM-002 process split; run_dev.sh does this
#    for you). Re-runs the DB and migrate steps idempotently (seed skipped via
#    --no-seed), then starts the participant API on :8100 (app_api), the
#    staff/admin API on :8101 (admin_api + gt_author) and the evaluator
#    (evaluator_app + gt_reader). It REFUSES to start if a port it needs is
#    already in use, so a stale server can never silently keep serving an old
#    build. Run from the repo root.
scripts/run_dev.sh --no-seed   # --no-seed: step 4 already seeded

# 6. frontend (separate terminal). npm run dev serves the PARTICIPANT
#    console on :5173 (participant /v1 and /health proxied to :8100, staff
#    route families to :8101 — the single-origin rehearsal shape);
#    npm run dev:staff serves the admin/reviewer console on :5174 (ALL /v1
#    proxied to the staff API on :8101) in a second terminal.
cd frontend && npm ci && npm run dev
```

If the site loads but looks like an **older build** (missing pages, 404s, the
coding arena absent, or slightly different colors): a **stale API server is
still bound to :8100** (or **:8101** for the staff/admin origin).
`scripts/run_dev.sh` refuses to start in that case and prints the offending
listener (with its PID when the process is yours). Stop it (`kill <pid>`),
re-run the script, then hard-refresh the browser (Ctrl/Cmd+Shift+R). The
frontend is a current Vite dev server, so old colors are a browser cache, not
a code problem.

Verification: `scripts/e2e_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101`
runs the legacy v1 journey as split-stack checks (participant journey on the
public base, staff journey on the staff base, staff routes proven absent from
the participant surface). `scripts/four_level_journey.py` walks the four-level
flow standalone with per-ticket L3/L4 scoring assertions (`--staff-base`
selects the staff origin there too). Each script prints its own checks-passed
summary (the check count grows with the seeded roster and each wave's
coverage — trust the script summary, not a fixed number here). Use the CI run
for the exact candidate commit as the source of truth for both E2E and
PostgreSQL-backed pytest pass/fail results. Collection is not execution.

Demo accounts (dev only, password `Dev-only!Passw0rd!`): `organizer@`,
`reviewer1@`, `p1.team1@` ... `example.com`. The Marina challenge app runs
with `cd challenge-app && npm install && npm start` (port 4173).
Compare the Node and FastAPI Marina variants with `python3 scripts/check_challenge_parity.py`, which replays one fixed scenario against both apps on separate loopback ports with temporary databases.

## Supervised deployment (Docker Compose or systemd)

`scripts/run_dev.sh` stays the local-dev convenience. For a deployment where a
crashed process must come back on its own, run the three services as separate
supervised processes: `docker compose up --build` (`api` on `app_api` with no
GT credential in its environment, `staff-api` on `admin_api` + `gt_author` on
the internal network only, `worker` running `evaluator_worker.py` on
`evaluator_app` + `gt_reader`, all with `restart: unless-stopped`, API
healthchecks, and a one-shot db-init for roles plus migrations) or the systemd
units in `deploy/systemd/` (`bughunt-api`, `bughunt-staff-api`,
`bughunt-worker`, each with its own env file; `Restart=on-failure`, hardened).
Both paths are documented in `docs/DEPLOYMENT_RUNBOOK.md` section 6. The images
have not been built or run in CI, so this deployment path is structurally
validated only (runtime unverified).

## The 60-second security model

- PostgreSQL is the only durable state; three schemas separate trust domains:
  `app` (domain data), `gt` (ground truth, reachable only by the narrowly
  scoped `gt_reader` (evaluator, SELECT-only) and `gt_author` (staff API)
  roles — never by the participant API's `app_api` role, and the participant
  process holds no GT credential at all), `audit` (append-only hash chain).
- Process isolation (REM-002): the participant API (`app.participant_app`)
  runs GT-free by construction — no GT env var, import, engine or route — and
  fails closed at startup if any GT-flavored variable reaches it. Staff/admin
  + GT authoring live in a separate `app.staff_app` process; the evaluator
  runs `evaluator_worker.py` on read-only GT access.
- The server owns time, truth and verdicts. Verdicts are hidden until release.
- Submissions are idempotent (same key replays the original receipt even after
  the deadline; different payload under the same key is a 409).
- Scores live in an append-only ledger; corrections are reversal entries.
- One award per (stage, team, bug), enforced by a database constraint.

## Documentation map

Start here: `docs/ONBOARDING_GUIDE.md`, `docs/SYSTEM_ARCHITECTURE.md`,
`docs/DEPLOYMENT_RUNBOOK.md`. Event delivery: `docs/EVENT_OPERATIONS_PLAYBOOK.md`,
`docs/COMPETITION_RULES.md`, `docs/SCORING_MODEL.md`, the handbooks, the
privacy notice and terms. Engineering: `docs/API_REFERENCE.md`,
`docs/DATA_MODEL.md`, `docs/SECURITY_ARCHITECTURE.md`,
`docs/GROUND_TRUTH_ISOLATION.md`, `docs/TESTING_STRATEGY.md`,
`docs/PERFORMANCE_AND_CAPACITY.md`, `docs/ARCHITECTURE_V3_6.md` (v3.6 workspace
service, submission fence, execution control plane and evidence harnesses),
`docs/BEYOND_SPEC.md` (what the v3.6 build implements beyond the strict spec).
Traceability:
`docs/SOURCE_OF_TRUTH_AND_TRACEABILITY.md`,
`docs/AUTONOMOUS_DECISION_LOG.md`, `docs/ONE_SHOT_ACCEPTANCE_CRITERIA.md`,
`docs/KNOWNS_LIMITATIONS_AND_FOLLOWUPS.md`. Design:
`docs/FRONTEND_DESIGN_DIRECTION.md`. AI tooling:
`docs/AI_TOOLING_RESEARCH_AND_DECISION.md`. Admin-console capability gaps
(the console now wires every operator action to the real API; the remaining
rows are requirements, not implemented features):
`docs/ADMIN_CONSOLE_GAPS_SPEC.md`.

## Status and limits (honest)

- Working: auth with rotation + reuse detection, RBAC, events/stages lifecycle
  with readiness gate, challenge publishing, idempotent submissions, hidden
  feedback, deterministic matching, reviewer queue, scoring ledger, CTF flag
  verification with caps, leaderboard snapshots, disputes, audit chain, CSV
  exports, the E2E journeys (legacy v1 loop plus the four-level flow with
  per-ticket L3/L4 scoring assertions), PostgreSQL-backed pytest suite, and frontend build (see exact-head CI for current results).
- Deliberately not in v1: participant code execution (no isolated runner;
  ADR-010 fallback), AI scoring (disabled by default, DEC-13), email delivery
  (accounts are admin-registered; participants claim an initial password on first sign-in, staff passwords are admin-assigned, and resets are admin-only), SSE (5 s polling),
  MFA (step-up is password re-entry; WebAuthn documented as the production
  path). The 50-user capacity claim stays provisional until the load-test
  rehearsal passes (`scripts/load_test.py`,
  `docs/LOAD_TEST_REPORT.md`).


## Release-safety remediation

The stage evaluation and publication barrier, participant result visibility rules, worker/review serialization, and their regression evidence are tracked in [the remediation register](docs/remediation/README.md). The work does not itself declare the event READY; tenant/event authorization, GT/admin process isolation, and production rehearsal evidence remain separate blockers.
