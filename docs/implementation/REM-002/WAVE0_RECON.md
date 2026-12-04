# REM-002 / AUD-038 — Wave 0 Reconnaissance Report

**Task:** W0-a (general recon) · **Repo:** `/home/z/my-project/work/bug-hunt-hackathon`
**Base SHA (main HEAD at recon time):** `80c7ddddf037509356b400c6feae8fc5709150fb`
**Method:** read-only inspection + two safe local executions (no DB, no network): a no-DB pytest subset and a fresh-interpreter import-graph/route-registry probe. No files outside this report were modified.

---

## 1. Route map

App assembly: `backend/app/main.py::create_app()` (main.py:317-597); module-level `app = create_app()` at main.py:600. Uvicorn target `app.main:app` (Dockerfile ENTRYPOINT, run_dev.sh:39, systemd bughunt-api.service:13).

**Router import block:** main.py:26-41 imports all 14 routers eagerly (`from .routers import admin, admin_levels, admin_malpractice, announcements, auth, challenges, execution, leaderboard, levels, public, review, state, submissions, workspace`). Python imports run before any registration logic; there is **no conditional include** — every router is imported and mounted in every environment.

**Include order (main.py:474-492), all with `prefix="/v1"`:**

| # | Router file | Prefix | Classification | Route count (OpenAPI paths) | Notes |
|---|---|---|---|---|---|
| 1 | `routers/public.py` | /v1 | PARTICIPANT (anon) | 2 | `GET /public/event` (:15), `GET /public/rules` (:50) |
| 2 | `routers/auth.py` | /v1 | PARTICIPANT | 9 | login/register/refresh/logout/step-up/me/sessions/acceptances (:65-690). `POST /auth/step-up` is used by staff |
| 3 | `routers/state.py` | /v1 | PARTICIPANT | 3 | `GET /time` :26, `/state` :70, `/config` :136 |
| 4 | `routers/challenges.py` | /v1 | PARTICIPANT | 3 | `/assignments` :89, files content :134, search :174 |
| 5 | `routers/levels.py` | /v1 | PARTICIPANT | 19 | levels/gates/content/workspace/drafts/recover, team, progress, repo, uploads, submit (:1310), runs (:1695/:1720), **`POST /levels/{n}/tests/run` :1742 (spawns subprocess)** |
| 6 | `routers/submissions.py` | /v1 | PARTICIPANT | 6 | submit/list/detail/dispute/drafts (:123-584) |
| 7 | `routers/leaderboard.py` | /v1 | PARTICIPANT | 2 | `GET /leaderboard/{stage_id}` :43, `GET /results/{stage_id}` :127 |
| 8 | `routers/announcements.py` | /v1 | PARTICIPANT | 1 | `GET /announcements` :61 |
| 9 | `routers/review.py` | /v1 | REVIEWER (require_staff) | 4 | queue :49, claim :138, item :207, decision :288 |
| 10 | `routers/admin.py` | /v1 | STAFF-ADMIN + **GT-AUTHORING** | 43 | 43 admin routes incl. **4 GT routes** (below) |
| 11 | `routers/admin_levels.py` | /v1 | STAFF-ADMIN | 5 | repo-lock :40, repo-options :133, progress :177, auto-submit :218, bootstrap :235 |
| 12 | `routers/workspace.py` | /v1 | MIXED | 17 | participant workspace/lease/changes/submit/join/ws (:110-664) + organizer admin revoke/compact/list (:261-299) + `/testing/*` organizer+dev-only (:340-664) |
| 13 | `routers/admin_malpractice.py` | /v1 | MIXED | 8 | participant telemetry ingest `POST /malpractice/events` :121 (participant-only check :123) + 7 admin incident routes (:251-496) |
| 14 | `routers/execution.py` | /v1 | MIXED | 21 | participant practice sessions/lease/commands/practice/cancel (:87-199) + organizer `/admin/execution/*` (:254-452) + `/testing/*` (:377, :439) |

Non-router endpoints on the same app: `GET /health` (main.py:494; staff-only `?detail=full`), `GET /v1/ops/flags` (main.py:545, require_staff), `GET /readyz` (main.py:552), `GET /` (main.py:591).

**Empirical registry (fresh interpreter, `app.openapi()`): 138 paths total — 59 under `/v1/admin`, 9 under `/v1/testing`, 8 `/v1/execution`, 4 `/v1/review`, 11 `/v1/workspaces`.** The GT-authoring routes registered in the *participant* API process:

| GT route | admin.py line | Handler | Auth |
|---|---|---|---|
| `POST /v1/admin/challenges/{id}/ground-truth/bugs` | 1773 | `add_bug` — INSERT gt.gt_bugs/gt_locations/gt_aliases | `step_up_verified` (organizer/admin + 5-min re-auth) |
| `GET /v1/admin/challenges/{id}/ground-truth/flags` | 1887 | `list_ground_truth_flags` — SELECT gt.gt_flags | `step_up_verified` |
| `POST /v1/admin/challenges/{id}/ground-truth/flags` | 1928 | `add_flag` — SELECT+INSERT gt.gt_flags | `step_up_verified` |
| `PATCH /v1/admin/challenges/{id}/ground-truth/flags/{flag_id}` | 1996 | `update_ground_truth_flag` — SELECT FOR UPDATE + UPDATE gt.gt_flags | `step_up_verified` |
| `POST /v1/admin/challenges/{id}/ground-truth/test-results` | 2082 | app-schema only (enqueues `apply_test_results`) | `step_up_verified` |

Other staff/admin routes of note in admin.py: event lifecycle (:195-381), stages (:572-812), teams/participants (:995-1383), challenge files/freeze/publish (:1536-1676), rescore (:2204), readiness get/put (:2453/:2475 — operator-attested checkboxes), audit viewer (:2508-2517), exports (:2599), disputes (:2717-2845), adjustments (:2947), `GET /admin/system/health` (:3002), ops flags (:3080), integrity scan (:3115).

**Conclusion:** the current factory is a single combined participant+staff+GT app on one port. No route filtering, no per-role app factory exists anywhere in the repo.

---

## 2. Import / dependency graph

Chain: `app.main` → `.config` (settings) + `.routers.*` → `..db` / `..jobs` / `..scoring` / `..tenancy` / `..audit` / `..deps` / `..flow` / `..storage` / `..artifact_lifecycle` / `..execution.*`.

**(a) Does importing the participant app load GT config at import time? YES.**
- `backend/app/config.py:306` — `settings = get_settings()` executes at module import; `Settings.database_url_gt` (config.py:44) therefore exists in the API process memory with either the env value (compose sets it) or the dev default `postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt` (the dev GT credential string itself is compiled into the code default).
- `backend/app/db.py:34` — `from .config import settings`; db.py is imported by every router.
- Verified empirically: fresh interpreter with `DATABASE_URL_GT=postgresql+psycopg://gt_admin:SECRET@...` → after `import app.main`, `db.settings.database_url_gt` contains the GT URL. The **GT URL/credential is process-level state in the API process today** even though the engine is lazy.
- The **engine** is NOT built: `backend/app/db.py:70-78` — `_gt_engine = None`, built lazily by `_get_gt_engine()`; `gt_session()` (db.py:97-115) materializes the sessionmaker on first call. Regression-tested by `tests/test_gt_isolation.py:107-129`.

**(b) Where is `gt_session()` defined and who imports it?**
- Definition: `backend/app/db.py:97-115` (contextmanager; commits on exit). Engine accessor `_get_gt_engine` db.py:74-78.
- Direct importers:
  - `backend/app/routers/admin.py:32` — `from ..db import app_engine, app_session, gt_session, health_probe, uuid7` → **the participant API process imports the GT session factory** (via main.py:27 `admin`).
  - `backend/app/evaluator.py:22` — used at :139, :284, :433, :662, :800, :825.
  - `backend/app/evaluator_level.py:31` — used at :184.
  - `backend/seed.py:73` — used at :607, :900, plus `_seed_ground_truth(gt_session_, ...)` :1034-1108.
  - Tests: test_storage_sessions.py:8, test_scoring.py:163/543/989, test_review_second_review.py:42, test_admin_challenge_scoring.py:268/494, test_evaluator_handlers.py:12.
- **Transitive from `app.main`: only `routers/admin.py`.** Verified empirically: after `import app.main`, `sys.modules` does **not** contain `app.evaluator`, `app.evaluator_level`, `app.matching`, or `app.models_gt` — the evaluator handler stack is worker-only (worker.py:23-31 imports them). `app/security.py:12` documents "the GT credential lives in db.py (gt_engine); this module never imports it".
- `worker.py` imports `app.{artifact_lifecycle, artifacts, auto_submit, evaluator, evaluator_level, jobs, workspace_submissions}` (worker.py:23-31) → the worker process imports both GT-capable evaluator modules and all app modules.

**(c) Interim REM-002 guards present today:**

| Guard | Location | Nature |
|---|---|---|
| `gt_credential_required: bool = True` setting | config.py:90 | documented marker only; nothing reads it besides comments |
| `evaluator_split_acknowledged` (`EVALUATOR_SPLIT` env alias) | config.py:94 | production boot waiver |
| `validate_production_config` REM-002 violation | config.py:390-400 | production startup **fails closed unless `EVALUATOR_SPLIT=1`** (via main.py lifespan :298-302) |
| Lifespan REM-002 log.warning on every production boot | main.py:303-311 | log-only |
| Lazy GT engine | db.py:66-78, 97-115 | engine lazy, URL still loaded |
| `health_probe` reports `database_gt: "owned-by-evaluator"` | db.py:142-155 | cosmetic ownership statement |
| `gt_process_split` seeded readiness item | seed.py:673-678; admin.py:2453/2475 | operator-attested checkbox blocking `ready` transition; label says "boots without the EVALUATOR_SPLIT acknowledgment" |
| Lazy-engine regression tests | tests/test_gt_isolation.py:107-129 | assert `_gt_engine is None` after `create_app()`/`health_probe()` |

There is **no route filtering, no participant-only app factory, and no startup rejection of GT variables** — `EVALUATOR_SPLIT=1` acknowledges and thereby *permits* the merged process in production (docker-compose.yml:86 sets it unconditionally).

---

## 3. GT SQL map

All `gt_session()` call sites and their SQL:

| Call site | SQL | Tables |
|---|---|---|
| admin.py:1810-1868 (`add_bug`) | INSERT ×3 + `audit_write` on the GT session | `gt.gt_bugs`, `gt.gt_locations`, `gt.gt_aliases`, `audit.entries` |
| admin.py:1892-1904 (`list_ground_truth_flags`) | SELECT (metadata only, no hashes) | `gt.gt_flags` |
| admin.py:1939-1990 (`add_flag`) | SELECT (dup check) + INSERT (code_hash only, HMAC) + `audit_write` | `gt.gt_flags`, `audit.entries` |
| admin.py:2013-2059 (`update_ground_truth_flag`) | SELECT FOR UPDATE + UPDATE + `audit_write` | `gt.gt_flags`, `audit.entries` |
| evaluator.py:44-84 `_candidates_for_version` (called from :139) | SELECT with LEFT JOIN aggregation | `gt.gt_bugs`, `gt.gt_aliases`, `gt.gt_locations` |
| evaluator.py:284-297 (`verify_flag`) | SELECT by `code_hash = ANY(:hs)` | `gt.gt_flags` |
| evaluator.py:433-437 (`apply_review_outcome`) | SELECT points | `gt.gt_bugs` |
| evaluator.py:662-667 (`apply_test_results`) | SELECT points | `gt.gt_bugs` |
| evaluator.py:800-812 (`refresh_leaderboard`) | SELECT batch points | `gt.gt_bugs` |
| evaluator.py:825-827 → `_stage_max_points` :933-944 | SELECT COALESCE(SUM(points),0) | `gt.gt_flags` (and gt.gt_bugs per :944) |
| evaluator_level.py:54-75 `_candidates_for_version` (from :184) | SELECT with LEFT JOIN, `level` filter | `gt.gt_bugs`, `gt.gt_aliases`, `gt.gt_locations` |
| seed.py:607-616 (`--reset`) | DELETE ×6 | all six `gt.*` tables |
| seed.py:900+, 1034-1108 | SELECT/INSERT seed data | `gt.gt_bugs`, `gt.gt_locations`, `gt.gt_aliases`, `gt.gt_flags`, `gt.gt_revisions` |

All evaluator GT usage is **read-only (SELECT)**. All GT writes are in `routers/admin.py` (4 endpoints) and `seed.py`. GT schema tables: `gt_bugs, gt_locations, gt_aliases, gt_flags, gt_test_cases, gt_revisions` (docs/GROUND_TRUTH_ISOLATION.md:22; migrations 0001/0005/0010).

**App-schema tables the evaluator handlers write (via `app_session`, i.e. today as `app_api` in the worker):** `app.submissions` (status/matched_bug_code/feedback_released — evaluator.py:190-230, 319-350, 853-924), `app.review_items` (create/transitions — evaluator.py:238+, review outcomes), `app.award_claims` (claim_award_unit — evaluator.py:156-163, scoring.py), `app.score_ledger` (`add_ledger_entry` — scoring.py), `app.leaderboard_snapshots` (refresh_leaderboard, evaluator.py:952-1013; models_app.py), `app.jobs` (enqueue/claim/lease — jobs.py), `app.execution_jobs`/`app.judging_verdicts` (v3.6 execution), audit.entries (insert). This is the evaluator's required app-side write matrix for the new role design (spec §7).

**Two-session transaction boundary (spec §5.4 concern) already exists:** `admin.py:1908-1925 _editable_challenge_lock` holds `app.challenge_versions ... FOR UPDATE` on an **app session**, while the GT writes commit on a **separate gt session** — not atomic across schemas (documented at admin.py:1930-1934 for the flag TOCTOU fix; the lock serializes but the two transactions still commit independently).

---

## 4. Evaluator / worker

**`backend/worker.py`** (288 lines) — the durable job loop:
- Entry `main()` (:230-263); signal drain REM-070 (:51-54, 266-284); scheduler leader advisory lock REM-021 (:77-131) on a dedicated AUTOCOMMIT app connection.
- Imports ALL handler modules incl. `evaluator`, `evaluator_level` (:27-28) — registers: `evaluate_submission, create_review_item, verify_flag, apply_review_outcome, apply_test_results, release_feedback, refresh_leaderboard, dispatch_outbox, evaluate_level_submission` (+ auto_submit/artifacts/workspace handlers; worker.py:233 logs the registry).
- Jobs claimed via `app.jobs.drain(max_jobs=20)` (:252) using **app_session (app_api role)**; each evaluator handler then opens **gt_session (gt_admin role)** internally for GT reads. So the worker today holds **both credentials and both engines**.
- Leader cycle also runs: auto-submit scan, fenced workspace submits, artifact materialization/backfill/cleanup, git backfill, execution dispatch cycle, advisory scan (:134-227).

**`backend/evaluator_worker.py`** (19 lines) — a pure alias: `from worker import main` (:16). **No distinct environment, role, or code path.** Wiring status:
- docker-compose.yml:122 — worker service entrypoint is `["python", "worker.py"]` (NOT evaluator_worker.py).
- deploy/systemd/bughunt-worker.service:15 — `ExecStart=... worker.py`.
- scripts/run_dev.sh:40 — `worker.py`; echo at :45 calls evaluator_worker.py an "alias".
- CI e2e (.github/workflows/ci.yml, "Start API and worker") — `python worker.py`.
**Conclusion: `evaluator_worker.py` is dead wiring — never started by any deployment path.** Spec §3 fact 5 confirmed.

---

## 5. Deployment matrix

| Process | Definition | Env it receives | DB identity/DSN | Notes |
|---|---|---|---|---|
| compose `postgres` | docker-compose.yml:13-35 | POSTGRES_USER=pgadmin, POSTGRES_PASSWORD | owner | pinned digest 17.6 |
| compose `db-init` (one-shot) | docker-compose.yml:38-68 | PGHOST/PGUSER/PGPASSWORD, CI_DB=bughunt, APP_API_PASSWORD, GT_ADMIN_PASSWORD, SCHEDULER_PASSWORD | pgadmin | runs `scripts/ci_bootstrap_db.sh` + `scripts/migrate.sh` |
| compose `api` | docker-compose.yml:70-113 | **DATABASE_URL_APP**, **DATABASE_URL_GT** (:81), ENVIRONMENT, PROFILE, FRONTEND_ORIGIN, JWT_SECRET, **EVALUATOR_SPLIT="1"** (:86) | app_api **+ gt_admin URL in env** | uvicorn on 127.0.0.1:8100; shared `artifacts` volume |
| compose `worker` | docker-compose.yml:115-149 | **DATABASE_URL_APP**, **DATABASE_URL_GT** (:129), ..., EVALUATOR_SPLIT="1" (:134) | app_api + gt_admin | `python worker.py` |
| systemd `bughunt-api.service` | deploy/systemd/bughunt-api.service | `EnvironmentFile=/etc/bughunt/bughunt.env` (**shared file**, :12) | per env file | runbook documents the env file to contain DATABASE_URL_APP/GT/ADMIN + EVALUATOR_SPLIT=1 (docs/DEPLOYMENT_RUNBOOK.md:63-65, :132) |
| systemd `bughunt-worker.service` | deploy/systemd/bughunt-worker.service | **same** `/etc/bughunt/bughunt.env` (:12) | same | `worker.py` |
| dev: `scripts/run_dev.sh` | run_dev.sh:39-40 | inherits shell env (no scrubbing) + config defaults | app_api + gt_admin (defaults) | starts uvicorn + worker.py |
| CI e2e job | .github/workflows/ci.yml (`backend-e2e`) | DATABASE_URL_APP, **DATABASE_URL_GT**, DATABASE_URL_ADMIN, CI_DB=bughunt | app_api + gt_admin | starts uvicorn + worker.py with the same step env |
| CI test shards | ci.yml (`backend-test-shards`) | CI_DB=bughunt_test, PGPORT=5433, CI_PREPARED_DB=1; conftest sets APP/GT/ADMIN URLs | all three roles | 8 shards, `pytest <files> -q --cov` |
| Dockerfile | Dockerfile | ENTRYPOINT uvicorn `app.main:app` for ALL services; other processes override entrypoint | — | shared image `bughunt-backend:dev` |

**Role creation/grants (single source of truth ×2 — scripts/dev_db.sh:93-152 and scripts/ci_bootstrap_db.sh:46-100, identical grant block):**

| Role | app schema | gt schema | audit schema | Notes |
|---|---|---|---|---|
| `app_api` | USAGE; SELECT/INSERT/UPDATE/DELETE on all tables; USAGE/SELECT/UPDATE on sequences; **no TRUNCATE/TRIGGER/CREATE** (F-D-06/07 REVOKE+regrant, dev_db.sh:123-128) | **nothing** | INSERT, SELECT; seq USAGE/SELECT | search_path=app |
| `gt_admin` | USAGE + **CREATE**; **ALL PRIVILEGES on all tables & sequences** (incl. TRUNCATE/TRIGGER) | USAGE + CREATE; SELECT/INSERT/UPDATE/DELETE | INSERT, SELECT | search_path=app,gt. **Over-privileged for an evaluator reader** — this is the role the worker AND the API's GT endpoints use |
| `scheduler` | USAGE; ALL on tables & sequences | nothing | — | **dormant — no consumer anywhere** (runbook :263 "dormant role (no compose consumer)") |
| `pgadmin` | owner (migrations, seed --reset via DATABASE_URL_ADMIN, config.py:53) | owner | owner | trust auth in dev |

Default privileges mirror the same split (dev_db.sh:143-151). Migration 0024 (`0024_app_api_grant_normalize.sql`) re-normalizes app_api grants post-migrations. No `gt_reader`, `gt_author`, `participant_api`, `admin_api`, or `evaluator_app` roles exist. No grants test beyond test_gt_isolation.py's five role probes (app_api denied, gt_admin allowed) — no default-privilege/sequence assertions.

---

## 6. Frontend

- **Single SPA**, Vite + React 19 + react-router 7: `frontend/index.html` → `src/main.tsx` → `src/App.tsx`. Build = `tsc -b && vite build` (package.json scripts).
- **`App.tsx:1-42` statically imports participant, reviewer AND admin screens** (ReviewQueue/ReviewItem :24-25; 12 admin pages :26-39 incl. `AdminChallenges`, plus `AdminShell` :28; GroundTruthBugs.tsx/GroundTruthFlags.tsx exist under `src/pages/admin/`). **No `React.lazy`, no dynamic `import()`, no `manualChunks`** in `frontend/vite.config.ts` (only react+tailwind plugins and a dev proxy `/v1`→127.0.0.1:8100) → the emitted production artifact is one bundle containing admin/reviewer code. "ground-truth" API path strings appear in 5 frontend files (`src/pages/admin/GroundTruthFlags.tsx`, `GroundTruthBugs.tsx`, `Challenges.tsx`, `src/components/chrome.tsx`, `src/components/StepUp.tsx`).
- Route guards are `RequireRole` React components (App.tsx:87, 154, 175) — UX only; spec correctly notes this is not a boundary.
- `frontend/src/arena/` is a demo-only prototype gated by `VITE_ARENA_DEMO` (fails closed; App.tsx:76-81, arena/config.ts). Not a second build.
- `organizer/` = restricted challenge authoring material (gt-manifest.json, answer-key.md, hidden_tests/, sidequest flags) — **never shipped to participants; leakage-linted by scripts/build_marina_challenge.py** (AGENTS.md:20-27). Not a deployment component.
- `challenge-app/` ("Option A", Node/`node:sqlite`, codename Papyrus) and `challenge-app-option-b/` ("Option B", nginx+FastAPI+SQLite, codename Marina) are **the bug-hunt target application** (the code participants debug), ingested by `backend/seed.py` via `challenge-app/PARTICIPANT_FILES.json`. They are challenge content, not platform deployment; Option B has its own pytest suite + parity harness in CI.
- **No separate admin build/entry exists; no artifact scan in CI** (frontend-quality job only lints/tests/builds). Spec §3 fact 8 confirmed.

---

## 7. Test inventory

60 test files under `backend/tests/` (pytest.ini: testpaths=tests, timeout=120). All backend tests import `conftest.py`, which sets `DATABASE_URL_APP/GT/ADMIN` env (conftest.py:33-35), generates untracked flag manifests (:40-68), and bootstraps a real PostgreSQL (`dev_db.sh`+`migrate.sh`, :71-90) unless `CI_PREPARED_DB=1`. The `client` fixture reseeds per test (:93-121).

Coverage groups (file → focus):
- **Auth/security:** test_auth, test_auth_http_lifecycle, test_auth_security_primitives, test_auth_session_ownership (REM-078), test_argon2_bound, test_security_dependencies, test_authorization (IDOR), test_uuid_boundaries, test_per_family_rekey (F-A-02 key rotation), test_rate_limit_eviction.
- **Participant surface:** test_participant_challenges/public_state/submission_responses/leaderboard_results/review_announcements, test_error_http, test_hidden_test_route, test_virtual_paths, test_body_size_limit(s), test_root.
- **Flow/levels/workspace:** test_flow_gates/repo_lock/submissions/uploads/auto_submit, test_submission_fence, test_workspace_service, test_worker_flow, test_worker_auto_submit, test_idempotency, test_architecture_harnesses.
- **Admin/GT:** test_admin_event_operations, test_admin_5_1_p0, test_admin_5_1_followups, **test_admin_challenge_scoring (drives the 4 GT endpoints + verifies gt.gt_* rows + audit, :268-390)**, test_admin_levels, test_admin_setup_scoring, test_admin_scoring_operations, test_admin_managed_accounts, test_feature_flags, test_malpractice, test_review_followups, test_review_second_review.
- **Evaluator/scoring:** test_evaluator_handlers (synthetic GT), test_evaluator_matching, test_matching, test_scoring, test_results_release, test_release_barrier_and_late_mutations (publication barrier), test_worker_jobs (durable queue), test_storage_sessions/adapter.
- **v3.6 execution/artifacts:** test_execution_judging/practice/queue, test_artifacts_pipeline, test_artifact_quota_cleanup, test_advisory_governance, test_v36_fixes.
- **Grants/seed safety:** test_gt_isolation.py (5 role probes + 2 lazy-engine tests + answer-key-not-served + status masking + timeouts), test_seed_reset_safety.py (F-D-06/07 reset guards), test_flag_hygiene.py (AUD-041).

**Which need PostgreSQL:** every file that uses `seeded_db`/`client`/`_test_db` fixtures — 51 of 60 (verified by grep). **No-DB (pure unit) files (9):** test_argon2_bound, test_auth_security_primitives, test_config, test_evaluator_matching, test_flag_hygiene, test_matching, test_rate_limit_eviction, test_storage_adapter, test_virtual_paths.

**Documented commands:** AGENTS.md:108 "`cd backend && pytest` must pass in full"; CI shards run `python -m pytest <files> -q --cov=app --cov-branch --timeout=120` on PG 17 service containers; full suite reseeds per test → cannot parallelize in one DB.

**Local execution evidence (this sandbox, no PostgreSQL available — no psql/pg binaries):**
- Installed runtime deps: `python3 -m pip install -r backend/requirements.txt` (~1 min; note: it upgrades starlette to 1.10 in the shared venv, which conflicts with a preinstalled gradio/pyopenssl — cosmetic here).
- Ran: `cd backend && PGPORT=5499 python3 -m pytest tests/test_matching.py tests/test_config.py tests/test_argon2_bound.py tests/test_virtual_paths.py tests/test_flag_hygiene.py tests/test_storage_adapter.py tests/test_rate_limit_eviction.py tests/test_evaluator_matching.py tests/test_auth_security_primitives.py -q`
- **Result: 132 passed, 2 warnings, 4.95s.** (PGPORT set to an unused port to prove nothing connects; the no-DB files never touch a DB.)
- Full suite **cannot run here**: requires PostgreSQL on 127.0.0.1:5434 (dev cluster via `scripts/dev_db.sh`, PG binaries required) or a CI service container.

---

## 8. History (interim REM-002 controls)

`git log --all --grep="REM-002"` / `-S` probes on main-line history (no branches checked out):

| Commit | Date | What it introduced |
|---|---|---|
| `8a86aeb` | 2026-11-28 | "REM-002 hardening": config.py `EVALUATOR_SPLIT` gate + `validate_production_config` violation; main.py production warning; db.py/evaluator_level changes; SECURITY_ARCHITECTURE §13; KNOWN_GAPS item 9 |
| `af297bb` (+merge `20f480c`) | 2026-12-01 | `gt_process_split` going-live readiness item (seed.py), runbook + SECURITY_ARCHITECTURE updates |
| `67d4633` | 2026-12-02 | **Lazy GT engine** (db.py `_get_gt_engine`), health_probe gt ownership, `test_gt_isolation.py` lazy-engine tests, GROUND_TRUTH_ISOLATION.md update |
| `9969e43` | 2026-12-02 | `backend/evaluator_worker.py` alias entry point + run_dev.sh worker echo |
| `43125fc`, `7e9ceb5`, `54dd1bc`, `c482556`, `4c50873` | 2026-12 | compose/systemd deployment artifacts; role password parameterization; production dev-password refusal |
| `d7f5fa1`/`68f5ca1`/`b48c2ed` | earlier | app_api TRUNCATE strip + grant regression tests (F-D-06/07) |
| `b49ccba` | latest | docs(todo): assign REM-002 process isolation to Devansh |

The two "split-looking" commits (67d4633, 9969e43) are exactly the lazy-engine + alias-wrapper interim measures the spec warns about — neither created a second process boundary.

---

## 9. Baseline facts (spec §3) — verdicts

| # | Spec fact | Verdict | Evidence |
|---|---|---|---|
| 1 | main.py assembles participant + review/admin/levels/malpractice/execution routers; not participant-only | **CONFIRMED** | main.py:26-41, 474-492; 138 OpenAPI paths incl. 59 admin |
| 2 | admin.py mixes admin + GT; imports gt_session; inspect indirect imports | **CONFIRMED** | admin.py:32 (import), :1810/:1892/:1939/:2013 (uses). Indirect: only evaluator/seed paths (worker-side), NOT reachable from main.py (verified via sys.modules) |
| 3 | db.py has app engine + GT accessor; GT engine may be lazy; lazy ≠ isolation if URL loaded / gt_session callable | **CONFIRMED (lazy, and not isolation)** | db.py:65 (app eager), :70-78 (lazy GT), :97-115 (gt_session); URL loaded at import (config.py:306, :44) — verified in-process |
| 4 | config.py has GT credential config + EVALUATOR_SPLIT acknowledgment gate; interim waiver only | **CONFIRMED** | config.py:44, 90-94, 390-400; compose sets EVALUATOR_SPLIT=1 (docker-compose.yml:86) |
| 5 | worker.py owns job loop + evaluator handlers; evaluator_worker.py exists but confirm deployment wiring | **CONFIRMED (not wired)** | worker.py:23-31; evaluator_worker.py:16 is `from worker import main`; compose/systemd/run_dev/CI all start `worker.py` |
| 6 | Compose historically gives DATABASE_URL_GT to API and worker, EVALUATOR_SPLIT=1 | **CONFIRMED (current)** | docker-compose.yml:81+86 (api), :129+134 (worker) |
| 7 | admin.py GT routes use gt_admin; gt_admin has broader app privileges than an evaluator needs | **CONFIRMED** | dev_db.sh:110-134 / ci_bootstrap_db.sh:61-84: gt_admin gets CREATE + **ALL** on app schema and full DML+CREATE on gt |
| 8 | App.tsx historically imports participant+reviewer+admin into one SPA build | **CONFIRMED (current)** | App.tsx:1-42 static imports; no lazy/chunks; GT strings in 5 src files |
| 9 | seed.py has gt_process_split readiness item; checkbox can't prove deployment config | **CONFIRMED** | seed.py:673-678; settable via POST /v1/admin/events/{id}/readiness/{key} (admin.py:2475) — operator-attested |
| 10 | GROUND_TRUTH_ISOLATION.md mixes stale claims with newer lazy-engine text | **CONFIRMED** | Line 11 still claims "the process holds no credentials that can read gt" (false for the API process pre-split); line 29 correctly describes the lazy engine; line 50 "only admin.py uses it" is accurate for routers |

Additional verified facts that refine the spec: the API import graph does **not** load the evaluator modules (spec §2 quote from the findings JSON said "db.py constructs gt_engine at import time" — that is now stale, engine is lazy); the participant-reachable subprocess `/v1/levels/{n}/tests/run` (levels.py:1742-1810) inherits the API process env verbatim; flag HMAC key material derives from JWT_SECRET at key version 0 (config.py:61-74, security.py:371-383) so the participant process also holds the flag-hash key.

---

## 10. Threat model summary — concrete leak paths today

1. **GT credential in API env:** compose/systemd/CI give the API process `DATABASE_URL_GT` (docker-compose.yml:81) — any file-read/RCE primitive in a participant-reachable handler exfiltrates the gt_admin DSN.
2. **GT URL in process memory even without the env var:** the dev default embeds the gt_admin credential string (config.py:44) and `settings` is materialized at import (config.py:306) — `settings.database_url_gt` is readable from any code running in the process.
3. **Callable GT factory in-process:** `gt_session` is imported into the API process via routers/admin.py:32 — code exec in the process can open a live GT connection without touching env vars.
4. **GT routes on the public listener:** the 4 GT-authoring routes are mounted in the same app/port as participant routes; only role + step-up (password re-entry, deps.py:299-321) protect them — no network/hostname separation, no identity proxy in the repo.
5. **EVALUATOR_SPLIT=1 is a waiver, not a control:** production boots pre-split by setting one env var (config.py:396-400; compose sets it), so "production-validated" deployments can legally run merged.
6. **Operator-attested readiness:** `gt_process_split` is a human checkbox (seed.py:674-678; admin.py:2475) — no deploy-time or runtime verification backs it.
7. **Participant-triggered subprocess with inherited env:** `POST /v1/levels/{n}/tests/run` (levels.py:1742) runs `subprocess.run([runner, ...])` with the full API environment (no env scrubbing, levels.py:1805-1810) and echoes runner stdout/stderr back to the participant (up to 4000/2000 chars, :1819-1828) — a configured runner + GT env = credential disclosure channel; the runner itself is operator-opt-in (`hidden_test_runner_path`, default empty).
8. **Evaluator identity is over-privileged:** the worker's GT identity is `gt_admin`, which holds CREATE + ALL (incl. TRUNCATE/TRIGGER) on the **app** schema (dev_db.sh:111, 129-130) — an evaluator compromise can truncate/destroy app data and bypass append-only ledger triggers; also full DML+CREATE on gt (an evaluator never needs GT writes).
9. **Shared env file for both systemd units:** `/etc/bughunt/bughunt.env` (both unit files :12) — no mechanism exists to give the API a GT-free environment without splitting the file; any future "remove GT from API" edit must change deployment layout, not just one unit.
10. **Single SPA artifact:** admin/reviewer screens and GT-authoring strings ship to every participant browser (App.tsx:1-42; "ground-truth" in 5 files) — attack-surface recon and step-up/auth-flow code disclosure; no CI artifact scan exists.
11. **Same-origin admin + participant UI:** one origin serves both consoles; a participant-origin XSS can drive organizer-session requests (CORS is exact-origin but the SPA itself is the same origin); server-side roles/step-up remain the real control but the spec requires hostname/proxy separation.
12. **Flag HMAC key = JWT_SECRET (v0):** the API must hold JWT_SECRET, which at key-version 0 is also the flag-hash key (security.py:371-383; config.py:61-74) — an in-process attacker can offline-verify/brute-force flag hashes even with GT access removed.
13. **Dormant scheduler role:** broad app grants (ALL on app tables/sequences) with no consumer (dev_db.sh:129-130; runbook :263) — unused credential to retire or narrow.
14. **Dev/CI topology replicates the merged pattern:** run_dev.sh and the CI e2e job start API+worker with the same env incl. DATABASE_URL_GT — no environment anywhere exercises a split, so the split would be untested by existing pipelines (new process tests per spec §9 required).
15. **Two-session GT transactions:** GT writes pair an app-schema row lock (admin.py:1908-1925) with a separate GT transaction (admin.py:1810, 1939, 2013) — the boundary is serialized but not atomic; the staff-API design must keep this explicit (spec §5.4).

---

## Open items for the orchestrator (next actions)

1. Ask owner packet questions (spec §12) — admin hostname/Cloudflare availability, single admin process vs third GT service, frontend split approval, live-deployment inventory, role naming.
2. Design the process/role matrix from §3/§5/§7 tables here: participant app (app_api only, no GT env), staff/admin app (+ gt_author), evaluator worker (evaluator app role + gt_reader SELECT-only), migration/seed (pgadmin/gt seed role).
3. Split `routers/admin.py` GT handlers (lines 1773-2073) out of the participant factory; keep `_editable_challenge_lock` semantics documented (two-session boundary).
4. Scrub env for the hidden-test runner child (levels.py:1805) regardless of the split.
5. Add the spec §9 static/import-boundary/router-registry/frontend-artifact tests; extend test_gt_isolation.py with default-privilege + sequence + gt_reader/gt_author grant probes.
6. Update docs/GROUND_TRUTH_ISOLATION.md line 11 ("process holds no credentials that can read gt") and SECURITY_ARCHITECTURE §13 line 110 ("db.py constructs gt_engine ... in that same process" — now lazy) once the real split lands.
