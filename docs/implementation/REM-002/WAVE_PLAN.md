# REM-002 / AUD-038 — Implementation Wave Plan

**Document type:** Execution plan derived from `docs/implementation/REM-002/SPEC.md` (governing contract).
**Base SHA at planning time:** `80c7ddd` (`main`). Re-verify before each wave; record the wave's base SHA in its PR.
**Executor model:** parallel code agents A–E (see §3) + lead orchestrator. Every wave = one PR, independently mergeable and green in CI.

---

## 0. Verified baseline (facts the waves are built on; re-check at wave start)

All verified at `80c7ddd`:

1. `backend/app/main.py` — one `create_app()` mounts **all** routers under `/v1`: `public, auth, state, challenges, levels, submissions, leaderboard, announcements, review, admin, admin_levels, workspace, admin_malpractice, execution`, plus inline `/v1/ops/flags` (staff), `/health?detail=full` (staff), `/readyz`, `/`. Module-level `from .routers import (admin, …)` imports the full graph before any registration check (spec §6 anti-pattern).
2. GT import graph into the API process is narrow and known: `app.routers.admin` is the **only** router importing `gt_session` (line 32; used at lines 1810, 1892, 1939, 2013, 2056 for `gt_bugs`/`gt_locations`/`gt_aliases`/`gt_flags` writes). `app.evaluator`/`app.evaluator_level` are imported **only** by `backend/worker.py` and tests. `app/execution/*`, `app/artifacts.py`, `app/auto_submit.py`, `app/workspace_submissions.py` do **not** touch GT. `app/models_gt.py` is imported by nothing (evaluator uses raw SQL) — it is dead weight to move behind the boundary, not a live edge.
3. `backend/app/db.py` — `app_engine` (app_api) eager; `_gt_engine` lazy via `_get_gt_engine()`/`gt_session()` reading `settings.database_url_gt`. Lazy ≠ isolation (spec §4.2): the URL and the callable are present in the API process.
4. `backend/app/config.py` — single `Settings` with `database_url_app|gt|admin`, `gt_credential_required`, `evaluator_split_acknowledged` (env `EVALUATOR_SPLIT`). `validate_production_config()` **requires** `EVALUATOR_SPLIT=1` in production (the interim waiver). Module-level `settings = get_settings()`.
5. `backend/worker.py` is the real job loop (leases via `app.jobs`, leader advisory lock, drain). `backend/evaluator_worker.py` is a 19-line wrapper around `worker.main()` — same process class, same env; **not** a credential boundary (spec §3.5 confirmed).
6. Evaluator GT reads (trace for `gt_reader` grants): `gt.gt_bugs` (+ subqueries `gt.gt_aliases`, `gt.gt_locations`), `gt.gt_flags` (id, flag_key, points, max_awards, code_hash, challenge_version_id) — `backend/app/evaluator.py` lines 44–55, 284–290, 433, 662, 800, 825, 944; `backend/app/evaluator_level.py` lines 54–60, 184. No GT writes anywhere in evaluator code.
7. Roles/grants live in `scripts/dev_db.sh` and `scripts/ci_bootstrap_db.sh` (compose `db-init` re-runs the latter): `app_api` (DML app, INSERT/SELECT audit), `gt_admin` (**ALL on app** + USAGE/CREATE/full DML on gt), `scheduler` (**ALL on app, used by nothing at runtime** — the worker connects as `app_api`; vestigial over-grant). `app_api` has zero grants on `gt` (incl. default privileges) — already asserted by `backend/tests/test_gt_isolation.py`.
8. `docker-compose.yml`: `api` **and** `worker` both get `DATABASE_URL_APP` + `DATABASE_URL_GT` + `EVALUATOR_SPLIT: "1"`. `deploy/systemd/bughunt-api.service` and `bughunt-worker.service` share `EnvironmentFile=/etc/bughunt/bughunt.env`. `Dockerfile` is one image, ENTRYPOINT uvicorn `app.main:app`; compose overrides entrypoints for non-API services.
9. `backend/app/routers/levels.py` line 1742: `POST /v1/levels/{level_no}/tests/run` is **participant-reachable** (`get_principal` + `require_rules_accepted` + gate) and spawns `subprocess.run([runner, …])` **without an env argument** — the child inherits the full API env (today incl. `DATABASE_URL_GT`). `app/execution/executors.py` already models an env **allowlist** (line 59).
10. Mixed routers: `workspace.py` (8 organizer-only routes: `revoke_access`, `compact_workspace`, `admin_workspaces`, `arm_fault`, 4 testing routes), `execution.py` (14 organizer routes + participant practice surface), `leaderboard.py` line 53 (staff branch inside a participant route). `auto_submit.py` imports helpers (`MAX_LOCATIONS`, `FlagIn`, `_compute_diff_from_draft`, `_stage_computed_diff`, `_validate_flag`) from `app.routers.levels` — worker→router dependency that must become a shared non-router module.
11. `backend/app/routers/admin.py` (3219 lines) mixes safe admin ops with GT authoring; `_editable_challenge_lock` (line 1909) holds `FOR UPDATE` on `app.challenge_versions` in an **app** session while GT writes go through a separate `gt_session` — two independent transactions; keep this pattern explicitly (spec §5.4), do not pretend it is atomic.
12. Frontend: single Vite SPA. `frontend/src/App.tsx` statically imports participant + `pages/review/*` + `pages/admin/*` (incl. `GroundTruthBugs.tsx`, `GroundTruthFlags.tsx`) into one bundle; `vite.config.ts` builds one entry; CI (`frontend-quality` job) builds once, no artifact scan. Deployment = Cloudflare DNS/TLS/Tunnel + Pages (`docs/DEPLOYMENT_RUNBOOK.md`).
13. Tests: `backend/tests/conftest.py` sets `DATABASE_URL_APP/GT/ADMIN` env **in-process**, `client` fixture = combined `app.main` app; 34 test files hit `/v1/admin|/v1/review|/v1/ops` paths through it. CI runs test shards (matrix), e2e (`scripts/e2e_journey.py`, single origin `http://127.0.0.1:8100` for both participant and organizer journeys), frontend quality. A CI guard requires every backend test file to be listed in a shard.
14. Seed: `backend/seed.py` writes GT via `gt_session`, resets via `DATABASE_URL_ADMIN` (pgadmin), inserts the `gt_process_split` readiness **checkbox** (self-attested — must become evidence-backed, spec §4.10).

**Baseline contradictions vs spec / dishonest claims to fix (tracked in Waves 4–5):**
- `docker-compose.yml` comment "REM-002: the API process holds NO gt credential" — false (env block passes `DATABASE_URL_GT`).
- `evaluator_worker.py` docstring "the ONLY process that materializes the gt engine" — false (worker.py is the real entrypoint everywhere; admin.py in the API process materializes `gt_session` on GT-authoring calls).
- `docs/GROUND_TRUTH_ISOLATION.md` §1 "the process holds no credentials that can read gt" and §2 lazy-engine claims — overstated; must be rewritten to the final implementation (spec §3.10).
- `docs/DEPLOYMENT_RUNBOOK.md` line 86 ("a split process pair is the hardening follow-up") and line 132 (EVALUATOR_SPLIT acknowledgment as go-live mechanism) — superseded by this program.
- `.github/workflows/ci.yml` trigger is literally `branches: ain]` (corrupted `[main]`?) — pre-existing repo anomaly; fix opportunistically in Wave 4 CI work (confirm intended trigger with owner).
- `scheduler` role: granted ALL on `app`, used by no process.

---

## 1. Wave breakdown

Each wave lands on `main` green (all shards + e2e + frontend). Waves 1–4 change code; production cutover (§5) happens only after Wave 4 is verified in staging, per spec §10.

### Wave 0 — Baseline lock-in and safety net (no production code change)

**Goal:** Freeze the facts, inventory the deployment, add the failing-closed test scaffolding skeleton, batch the owner questions.

Tasks:
1. Lead: record base SHA; create `docs/implementation/REM-002/DECISIONS.md` and `DB_ROLE_MATRIX.md` (initial draft from §0 facts 6–7).
2. Lead: inventory deployment topology + secrets (which envs run compose vs systemd, where `/etc/bughunt/bughunt.env` lives, whether any live/staging host exists). Never print secret values.
3. Lead: send the spec §12 owner packet (see §7) — do not block Waves 0–2 on answers.
4. Agent E: add CI job skeleton `process-isolation` (initially green, `exit 0` placeholder) so later waves only fill it in.
5. Agent C: draft the SQL trace of evaluator app-side writes (`evaluator.py`, `evaluator_level.py`, `artifacts.py`, `auto_submit.py`, `workspace_submissions.py`, `scoring.add_ledger_entry`) → tables/columns list into `DB_ROLE_MATRIX.md`.

Files: `docs/implementation/REM-002/{DECISIONS.md,DB_ROLE_MATRIX.md}`, `.github/workflows/ci.yml`.
Tests: none new (skeleton only).
**Done when:** decision log + role-matrix draft merged; owner packet sent; inventory recorded.

### Wave 1 — Participant app structurally GT-free

**Goal:** A participant application factory exists that cannot import, configure, or register anything GT/privileged, fails closed at startup, and all existing behavior still passes via the new factories.

Tasks (Agent A unless noted):
1. **Split `db.py`** (lead-coordinated, single edit): keep `app_engine`, `app_session()`, `db_now`, `uuid7`, `short_code`, `health_probe`, `requeue_owned_leases` in `backend/app/db.py` (app-only, no GT reference). Move GT access to new `backend/app/db_gt.py`: `init_gt_engine(url: str, application_name: str)`, `get_gt_engine()`, `gt_session()` — `gt_session()` raises `RuntimeError("gt engine not initialized for this process")` unless `init_gt_engine` was called by the process entrypoint. Adapt `backend/app/routers/admin.py`, `backend/app/evaluator.py`, `backend/app/evaluator_level.py`, `backend/seed.py` to the new accessor (mechanical; no behavior change). `_make_engine` gains an `application_name` param (`bughunt-participant-api` / `bughunt-staff-api` / `bughunt-evaluator` / `bughunt-seed`) for `pg_stat_activity` evidence.
2. **Split settings** (lead-coordinated): `backend/app/config.py` keeps only participant-safe fields (`database_url_app` and everything except GT/admin URLs, `gt_credential_required`, `evaluator_split_acknowledged`); add `validate_participant_startup()` (see §4.4). New `backend/app/config_staff.py` (`StaffSettings`: adds `database_url_gt` → gt_author DSN) and `backend/app/config_evaluator.py` (`EvaluatorSettings`: adds `database_url_gt` → gt_reader DSN). Seed reads explicit params/env (§4.3). `EVALUATOR_SPLIT` and `gt_credential_required` are deleted from the shared object; the legacy combined shim (task 4) may not resurrect them.
3. **App factories**: new `backend/app/participant_app.py` (`create_participant_app()`) mounting only: `public, auth, state, challenges, levels, submissions, leaderboard, announcements, workspace, execution` + `/health` (public probe), `/readyz`, `/`. New `backend/app/staff_app.py` (`create_staff_app()`) mounting: `auth, leaderboard, review, admin, admin_levels, admin_malpractice, workspace_admin, execution_admin, ops/flags, /health?detail=full` (own `/readyz`). Shared middleware stack (body limits, CORS, security headers, error envelope) moves to `backend/app/http_stack.py` imported by both factories — no copy-paste drift.
4. **Mixed-router split** (A owns participant halves, B owns new staff halves verbatim-move):
   - `backend/app/routers/workspace.py` → participant routes stay; organizer routes move verbatim (same paths, deps, handlers) to `backend/app/routers/workspace_admin.py`.
   - `backend/app/routers/execution.py` → participant practice surface stays; organizer + testing routes move to `backend/app/routers/execution_admin.py`.
   - `leaderboard.py`: keep in participant app as-is (staff branch resolves via JWT role; no GT).
   - Extract shared level domain helpers from `routers/levels.py` into `backend/app/level_domain.py` (`MAX_LOCATIONS`, `FlagIn`, `_compute_diff_from_draft`, `_stage_computed_diff`, `_validate_flag`); `routers/levels.py` and `app/auto_submit.py` import from there (kills the worker→router import).
5. **Legacy shim**: `backend/app/main.py` becomes a thin deprecated module assembling participant+staff routers for the *transitional* dev/CI entrypoints that still say `app.main:app` (compose/systemd switch in Wave 4). It must carry a loud docstring: "TRANSITIONAL combined app — NOT a production entrypoint — removed in Wave 4", and `validate_production_config()` must make it refuse to boot with `ENVIRONMENT=production`.
6. **Fail-closed startup** in `participant_app.py` lifespan (§4.4): forbidden env names, forbidden `sys.modules` entries, route-registry scan.
7. **Hidden-test runner env scrub** (`routers/levels.py`): pass `env=` allowlist (`PATH`, `LANG`, `TZ`, `HOME`) to `subprocess.run`; participant children never inherit DB URLs or JWT secrets.
8. **Tests** (new `backend/tests/test_process_isolation.py`):
   - `test_participant_import_graph_excludes_gt_modules` — subprocess: import `app.participant_app`, create app, snapshot `sys.modules`; assert absence of `app.db_gt`, `app.routers.admin*`, `app.evaluator*`, `app.models_gt`.
   - `test_participant_router_registry_excludes_privileged_paths` — walk `app.routes`; no path starts with `/v1/admin`, `/v1/review`, `/v1/ops`.
   - `test_participant_settings_have_no_gt_fields` — `Settings` model fields contain none of `database_url_gt`, `database_url_admin`, `gt_credential_required`, `evaluator_split_acknowledged`.
   - `test_participant_startup_forbidden_env_fails_closed` — subprocess with `DATABASE_URL_GT=…` set → `create_participant_app()` lifespan raises (nonzero exit), in every environment.
   - `test_participant_startup_rejects_evaluator_split_env` — `EVALUATOR_SPLIT=1` present → fail.
   - `test_gt_engine_unavailable_in_participant_process` — in participant subprocess, `from app import db_gt; db_gt.gt_session()` raises `RuntimeError` (no URL was injected).
   - `test_staff_paths_404_on_participant_app` — `/v1/admin/…`, `/v1/review/…`, `/v1/ops/flags` return 404 (not 401/403/redirect) on the participant app.
   - `test_hidden_test_runner_env_is_scrubbed` — monkeypatched runner script asserts its env contains no `DATABASE_URL*`/`JWT_SECRET`.
9. **conftest strategy** (lead-coordinated, `backend/tests/conftest.py`): stop setting `DATABASE_URL_GT`/`DATABASE_URL_ADMIN` in `os.environ` for the pytest process. New fixtures: `participant_client` (participant app), `staff_client` (staff app; `StaffSettings` built with explicit `database_url_gt=GT_URL` constructor injection, never env). Keep the existing `client` fixture as a **gateway-simulating composite ASGI client** that routes `/v1/admin*`, `/v1/review*`, `/v1/ops*`, `/health?detail=full` to the staff app and everything else to the participant app — this mirrors the production gateway and keeps all 34 staff-path test files passing unchanged in Wave 1. `seeded_db` calls `seed.main(reset=True, app_url=…, gt_url=…, admin_url=…)` with explicit params (seed signature gains optional URL overrides; env remains the default for operator use).
10. Update `scripts/run_dev.sh`: start `uvicorn app.participant_app:app :8100` + `uvicorn app.staff_app:app :8101` + `worker.py`; participant process launched with GT vars stripped (`env -u DATABASE_URL_GT -u DATABASE_URL_ADMIN`).

Files touched: `backend/app/{db.py,db_gt.py,config.py,config_staff.py,config_evaluator.py,participant_app.py,staff_app.py,http_stack.py,main.py,level_domain.py}`, `backend/app/routers/{admin.py,workspace.py,workspace_admin.py,execution.py,execution_admin.py,levels.py,auto_submit… }` (import fixes in `backend/app/auto_submit.py`), `backend/seed.py` (URL params + `db_gt`), `backend/worker.py` (import `db_gt` init via `config_evaluator`), `backend/evaluator_worker.py` (real entrypoint, see Wave 3), `backend/tests/conftest.py`, `backend/tests/test_process_isolation.py`, `scripts/run_dev.sh`.
Tests to run: full backend suite + new isolation tests; e2e journey (now against the composite dev gateway).
**Done when:** participant app passes all isolation tests; full suite green with both factories; lazy-engine claim tests in `test_gt_isolation.py` replaced by the structural tests (delete `test_participant_api_import_does_not_construct_gt_engine`/`test_health_probe_does_not_construct_gt_engine` — superseded).

### Wave 2 — Staff/admin API and GT authoring separation

**Goal:** GT authoring lives only in the staff app, behind its own narrowly scoped identity; participant app's privileged-route absence is enforced by tests, not convention.

Tasks (Agent B):
1. Split `backend/app/routers/admin.py`: GT-authoring handlers move verbatim to `backend/app/routers/admin_gt.py` (`POST /v1/admin/challenges/{id}/ground-truth/bugs`, `GET|POST /v1/admin/challenges/{id}/ground-truth/flags`, `PATCH /v1/admin/challenges/{id}/ground-truth/flags/{flag_id}`, plus any other `gt_session` caller found at execution time — trace lines 1810/1892/1939/2013/2056). `_editable_challenge_lock` moves to `backend/app/gt_authoring.py` together with the endpoints. Safe admin endpoints stay in `admin.py`. Both mounted only in `staff_app.py`.
2. Staff app lifespan: `init_gt_engine(staff_settings.database_url_gt, "bughunt-staff-api")`; staff `/readyz` reports gt-author engine health; participant `/health` keeps `database_gt: "owned-by-evaluator"` semantics → change to `"not-held-by-this-process"`.
3. Preserve server-side controls exactly: `require_organizer`/`step_up_verified`, tenant scope (`tenancy.require_challenge_in_tenant`), freeze rules (`GROUND_TRUTH_LOCKED` unless draft/reviewed), audit writes, `gt_revisions` semantics. Route paths and response envelopes unchanged (admin UI must not need redesign, spec §5.2).
4. Document the two-session authoring transaction (lock on app session → GT write on gt session) in `backend/app/gt_authoring.py` docstring and `docs/GROUND_TRUTH_ISOLATION.md` (final text lands Wave 5; stub now).
5. Tests: extend `test_process_isolation.py` — `test_staff_app_is_only_gt_route_mount`, `test_gt_routes_require_step_up_and_organizer` (port existing assertions from `test_admin_challenge_scoring.py` etc., now against `staff_client`); `test_participant_cannot_reach_gt_authoring` (404 on participant app, 401/403+409-semantics preserved on staff app). Migrate the GT-related admin tests to `staff_client` explicitly (they currently ride the composite `client`).

Files: `backend/app/routers/{admin.py,admin_gt.py}`, `backend/app/gt_authoring.py`, `backend/app/staff_app.py`, `backend/app/participant_app.py` (registry test constants), `backend/tests/{test_process_isolation.py,test_admin_challenge_scoring.py,test_admin_setup_scoring.py,…}`.
**Done when:** no `gt_session` import outside `{db_gt.py, admin_gt.py, evaluator.py, evaluator_level.py, seed.py, worker-side}` (enforced by AST test `test_gt_session_import_allowlist`); staff GT authoring e2e green; participant isolation tests still green.

### Wave 3 — Evaluator and DB least-privilege identities

**Goal:** Real evaluator process boundary + concrete PostgreSQL role matrix, proven by grant tests.

Tasks (Agent C; grant scripts lead-coordinated):
1. **Roles** (added to `scripts/dev_db.sh` + `scripts/ci_bootstrap_db.sh`, additive/idempotent, backward compatible):
   - `participant_api`… **decision: reuse `app_api` for the participant API** (its grants already match; renaming is churn with no privilege delta). 
   - `admin_api` (staff app, app-side): mirror of `app_api` DML on `app` + audit INSERT/SELECT + sequences (admin operations span events, stages, teams, users, challenges, challenge_files, announcements, disputes, submissions rescore, ledger adjustments, readiness).
   - `evaluator_app` (worker app-side): SELECT on all `app` tables; INSERT/UPDATE restricted to the traced write set (submissions, score ledger, award claims, review items, jobs, execution tables, artifacts/workspace fence tables — exact list from `DB_ROLE_MATRIX.md`); audit INSERT/SELECT; `USAGE` on all `app` sequences. Derived, not invented (spec §4.6).
   - `gt_reader` (worker GT-side): `USAGE` on schema `gt` + `SELECT` on `gt_bugs, gt_aliases, gt_locations, gt_flags` **only** (trace §0.6). Nothing on `gt_test_cases`/`gt_revisions`; no INSERT/UPDATE/DELETE/TRUNCATE/CREATE; no `CREATE` on schema.
   - `gt_author` (staff GT-side): `USAGE` on `gt` + SELECT/INSERT/UPDATE on `gt_bugs, gt_locations, gt_aliases, gt_flags, gt_revisions` (revisions per spec §5.4 "revision operations"); no DELETE/TRUNCATE/CREATE/schema ownership.
   - `gt_admin`, `scheduler`: untouched this wave (still created/granted for the not-yet-migrated deployments); revoked in Wave 5.
   - Default privileges + sequence grants mirrored for every new role (spec §7).
2. **Evaluator entrypoint**: `backend/evaluator_worker.py` becomes a real process: own `main()` that builds `EvaluatorSettings` (app URL = `evaluator_app`, GT URL = `gt_reader`), calls `init_gt_engine(...)`, then runs the unchanged job loop imported from `worker.py` (extract `worker.run_loop(settings, engines)` so `worker.py` remains the legacy combined entrypoint until Wave 4 deletes it). Job-queue semantics untouched: `app.jobs` claim/lease/retry/dead-letter, idempotency guards, leader advisory lock, drain behavior all preserved (spec §5.3).
3. **Seed** (operator workflow, spec §5.5): seed uses explicit privileged URLs (applying `gt_author` for GT writes; `DATABASE_URL_ADMIN`/pgadmin only for `--reset` TRUNCATE behind the dev-target guard, unchanged); documented as dev/CI-only; never passed to runtime containers.
4. **Grant integration tests** (`backend/tests/test_db_role_grants.py`, real psycopg connections, per spec §9):
   - `test_app_api_cannot_access_gt_schema` (already in `test_gt_isolation.py`; keep both files consistent)
   - `test_gt_reader_select_only_matrix` — SELECT ok on the 4 tables; SELECT denied on `gt_test_cases`/`gt_revisions`; INSERT/UPDATE/DELETE/TRUNCATE/CREATE denied; `has_schema_privilege('gt','CREATE')` false.
   - `test_gt_author_write_matrix` — intended writes succeed; DELETE/TRUNCATE/CREATE denied; no privileges on `app` via this role.
   - `test_evaluator_app_grant_matrix` — traced write set succeeds; a canary over-privilege probe (e.g. `UPDATE app.users`) fails.
   - `test_admin_api_has_no_gt_access`, `test_default_privileges_and_sequences_matrix` — `information_schema.role_table_grants` + `has_sequence_privilege` assertions for future tables.
   - `test_evaluator_end_to_end_with_gt_reader` — run `tests/test_evaluator_handlers.py` + `test_evaluator_matching.py` scenarios with engines bound to `evaluator_app`/`gt_reader` DSNs.
5. Compose/CI databases get the new roles via the shared bootstrap (no migration file; roles are bootstrap-level, migrations stay DDL-only as today).

Files: `scripts/{dev_db.sh,ci_bootstrap_db.sh}`, `backend/evaluator_worker.py`, `backend/worker.py`, `backend/seed.py`, `backend/app/{config_evaluator.py,db_gt.py}` (application_name), `backend/tests/{test_db_role_grants.py,test_gt_isolation.py}`, `docs/implementation/REM-002/DB_ROLE_MATRIX.md` (final).
**Done when:** grant tests pass against a real PG (CI service container); evaluator e2e green on new identities; `DB_ROLE_MATRIX.md` matches the shipped SQL exactly.

### Wave 4 — Frontend artifact split + deployment wiring

**Goal:** Two frontend artifacts, all entrypoints (compose/systemd/scripts/CI) on the new process model, `EVALUATOR_SPLIT` dead, participant service GT-free in manifests.

Tasks:
- **Agent D (deployment, lead-coordinated shared files):**
  1. `docker-compose.yml`: `api` → `uvicorn app.participant_app:app`, env = `DATABASE_URL_APP` (app_api) + `JWT_SECRET` + `FRONTEND_ORIGIN` + `ENVIRONMENT`/`PROFILE` only — **no `DATABASE_URL_GT`, no `EVALUATOR_SPLIT`**; new `staff-api` service → `uvicorn app.staff_app:app`, env adds `DATABASE_URL_APP` (admin_api) + `DATABASE_URL_GT` (gt_author), bound to the internal compose network, **no published port**; `worker` → `entrypoint: ["python","evaluator_worker.py"]`, env = `DATABASE_URL_APP` (evaluator_app) + `DATABASE_URL_GT` (gt_reader); `db-init` passes the new role passwords (`ADMIN_API_PASSWORD`, `EVALUATOR_APP_PASSWORD`, `GT_READER_PASSWORD`, `GT_AUTHOR_PASSWORD`).
  2. `deploy/systemd/`: `bughunt-api.service` → participant app; new `bughunt-staff-api.service` (port 8101, `ProtectSystem=strict`, same hardening); `bughunt-worker.service` → `evaluator_worker.py` with its **own** `EnvironmentFile=/etc/bughunt/bughunt-worker.env`; `/etc/bughunt/bughunt.env` reduced to participant vars. Document in `docs/DEPLOYMENT_RUNBOOK.md`.
  3. Delete `backend/app/main.py` (the transitional shim) and the composite `client` fixture's dependence on it (composite stays as pure test gateway); switch `scripts/run_dev.sh` fully; `scripts/e2e_journey.py` gains `--staff-base` and asserts staff paths 404 on the participant base; `Dockerfile` ENTRYPOINT stays uvicorn `app.participant_app:app` (services override).
  4. Gateway: document (runbook + `docs/SECURITY_ARCHITECTURE.md`) the route map: public origin → participant API for `/v1` except `/v1/admin*`, `/v1/review*`, `/v1/ops*`; admin origin (Cloudflare Access, owner decision Q1) → staff API. Participant API has no address/route/credential to reach the staff API (separate compose network alias; systemd: staff bound to 127.0.0.1 behind the admin-origin tunnel only). Never trust forwarded identity headers without the trusted-proxy contract (spec §6).
  5. `validate_production_config()` final form: production participant boot fails on any forbidden env name (already Wave 1) — Wave 4 removes the last production references to `EVALUATOR_SPLIT` from runbook/docs/compose; a grep CI step (`scripts/check_no_evaluator_split.sh` or part of artifact scan) fails if `EVALUATOR_SPLIT` appears in any runtime manifest.
- **Agent E (frontend/CI):**
  1. Split entries: `frontend/src/ParticipantApp.tsx` (public + participant pages only) and `frontend/src/StaffApp.tsx` (admin + review pages; `AdminShell`, `RequireRole` staff-side). Shared libs stay in `src/lib`, `src/components`. Build: `vite.config.ts` → participant build (`index.html`, outDir `dist/participant`), new `vite.config.staff.ts` (`admin.html` + `src/staff-main.tsx`, outDir `dist/staff`). `package.json` scripts: `build` = both. No lazy chunks of staff code from the participant entry.
  2. CI `frontend-quality`: build both artifacts; new step **participant artifact scan** (`scripts/check_participant_bundle.sh`): fail if `dist/participant/**` contains `pages/admin`, `pages/review`, `AdminShell`, `GroundTruth`, `ground-truth`, `/v1/admin`, `/v1/review`, or source maps referencing them (also disable sourcemaps for participant build).
  3. CI: `process-isolation` job finalized — runs `test_process_isolation.py` + `test_db_role_grants.py` + compose-config assertion (parse `docker compose config` output: `api` env has no `DATABASE_URL_GT`; `staff-api` has no published ports) + artifact scan. Add e2e with three processes and `--staff-base`.
  4. Update the shard matrix listing for any new/renamed test files (CI guard requires it).

Files: `docker-compose.yml`, `deploy/systemd/*`, `Dockerfile` (comment/entrypoint), `scripts/{run_dev.sh,e2e_journey.py,check_participant_bundle.sh}`, `frontend/{vite.config.ts,vite.config.staff.ts,package.json,index.html,admin.html,src/App.tsx→ParticipantApp.tsx/StaffApp.tsx,src/participant-main.tsx,src/staff-main.tsx}`, `.github/workflows/ci.yml`, delete `backend/app/main.py`, `docs/{DEPLOYMENT_RUNBOOK.md,SECURITY_ARCHITECTURE.md}` (route map).
**Done when:** `docker compose config` shows the split envs; CI green incl. artifact scan; no `EVALUATOR_SPLIT` anywhere in runtime manifests; participant artifact provably free of admin/reviewer surfaces.

### Wave 5 — Adversarial verification, evidence, docs, legacy revocation

**Goal:** Spec §9 process/runtime tests, honest docs, revoke legacy grants, close REM-002.

Tasks (Agents C+D+E split by file, lead coordinates):
1. Adversarial tests (`backend/tests/test_adversarial_isolation.py`, mostly subprocess/compose-based):
   - `test_participant_app_boots_in_clean_env` (no GT URL anywhere, full startup + `/readyz` 200).
   - `test_forbidden_gt_env_injection_fails_closed` (all forbidden names, one per subprocess).
   - `test_gt_engine_instantiation_blocked_in_participant_process` (import + init attempt fails).
   - `test_participant_service_cannot_reach_staff_service` (compose network: DNS/connect denied).
   - `test_staff_and_evaluator_use_distinct_db_identities` (`pg_stat_activity` `application_name`/`usename` assertions during a live e2e run).
   - Replay of participant journey over the *participant origin only*: sign-in → state → drafts → upload/submit → evaluator result → released results (reuse `scripts/e2e_journey.py` participant half + `scripts/four_level_journey.py`).
2. Readiness evidence: `seed.py` `gt_process_split` item becomes **derived** — a `scripts/verify_split.py` (runs env/router/import/grant/artifact checks, emits `docs/implementation/REM-002/EVIDENCE.md`-style report consumed by the readiness endpoint logic) replaces the operator checkbox; the item cannot be marked ready when the runtime check fails (spec §8).
3. Revoke legacy: remove `gt_admin` + `scheduler` creation/grants from `scripts/dev_db.sh` + `scripts/ci_bootstrap_db.sh` **only after** no manifest references them; add rotation runbook section (pgadmin ALTER ROLE … / drop after credential rotation) in `docs/DEPLOYMENT_RUNBOOK.md`. Keep the roles droppable-but-not-dropped until owner sign-off (spec §5.4).
4. Docs rewrite (honest, replaces lazy-engine claims): `docs/GROUND_TRUTH_ISOLATION.md`, `docs/SECURITY_ARCHITECTURE.md` §13 (close the open critical item), `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` item 9, `docs/DEPLOYMENT_RUNBOOK.md` (cutover + rollback + maintenance window), `TODO.md` line 34, `AGENTS.md` if it references the combined app.
5. Two independent fresh-context review agents × ≥2 review/fix cycles per wave (spec §13); decision log finalized.

**Done when:** Definition of Done (spec §13) fully mapped green in the acceptance matrix (§4.6 below) with test names + evidence artifacts.

---

## 2→3. File ownership matrix and interface contracts

### Ownership per wave (one file, one owner per wave; shared = lead-coordinated)

| File / area | W0 | W1 | W2 | W3 | W4 | W5 |
|---|---|---|---|---|---|---|
| `backend/app/participant_app.py`, `http_stack.py` | – | **A** | A | – | A (post-delete fixups) | – |
| `backend/app/staff_app.py` | – | A (skeleton) | **B** | – | – | – |
| `backend/app/main.py` (shim → deleted) | – | **Lead** | Lead | – | **Lead** (delete) | – |
| `backend/app/db.py`, `db_gt.py` | – | **Lead** (split) | B (imports) | C (app_name) | – | – |
| `backend/app/config.py`, `config_staff.py`, `config_evaluator.py` | – | **Lead** | B | C | – | – |
| `backend/app/routers/{public,auth,state,challenges,levels,submissions,leaderboard,announcements,workspace,execution}.py` | – | **A** | – | – | – | – |
| `backend/app/routers/{admin.py,admin_levels.py,admin_malpractice.py,review.py}` | – | – (verbatim mounts) | **B** | – | – | – |
| `backend/app/routers/{workspace_admin,execution_admin,admin_gt}.py` (new) | – | A creates empty + B fills (W1) / B owns (W2) | **B** | – | – | – |
| `backend/app/{evaluator,evaluator_level,matching,scoring,models_gt}.py` | – | A (import fix only) | – | **C** | – | – |
| `backend/worker.py`, `backend/evaluator_worker.py` | – | A (loop extraction) | – | **C** | D (manifests) | – |
| `backend/seed.py` | – | A (URL params) | – | **C** | – | C (readiness) |
| `scripts/{dev_db.sh,ci_bootstrap_db.sh}` (grant block) | C (draft) | – | – | **Lead+C** | – | **Lead+C** (revoke) |
| `docker-compose.yml`, `Dockerfile`, `deploy/systemd/*` | Lead (inventory) | – | – | – | **D** | D |
| `scripts/{run_dev.sh,e2e_journey.py,verify_split.py,check_participant_bundle.sh}` | – | A (run_dev) | – | – | **D/E** | D |
| `frontend/**` (split), `vite.config*.ts`, `package.json` | – | – | – | – | **E** | E |
| `.github/workflows/ci.yml` | E | E (job add) | E | E | **E** | E |
| `backend/tests/conftest.py` | – | **Lead** | B (staff fixtures use) | C (DSN fixtures) | D (composite final) | – |
| `backend/tests/test_process_isolation.py` | – | **A** | B extends | C extends | E runs in job | C/D/E extend |
| `backend/tests/test_db_role_grants.py` | – | – | – | **C** | – | C |
| `backend/tests/test_adversarial_isolation.py` | – | – | – | – | – | **C** |
| 34 staff-path test files | – | – (composite client keeps green) | **B** (migrate to `staff_client`) | – | – | – |
| `docs/**` (GT isolation, security arch, runbook, TODO) | Lead | – | stub | – | D | **Lead** |

### Interface contracts (freeze before Wave 1 parallel work starts)

1. **`app/db.py` exports (A's participant graph may import; B/C also use):** `app_engine: Engine`, `app_session() -> ContextManager[Session]`, `db_now(session)`, `uuid7()`, `short_code(n)`, `health_probe() -> dict`, `requeue_owned_leases(session, worker_id) -> int`. **No GT symbol may ever reappear in `db.py`.**
2. **`app/db_gt.py` exports (importable only by `admin_gt.py`, `evaluator.py`, `evaluator_level.py`, `seed.py`, `evaluator_worker.py`, `staff_app.py` lifespan — enforced by `test_gt_session_import_allowlist`):** `init_gt_engine(url: str, application_name: str) -> None` (idempotent per process), `get_gt_engine() -> Engine`, `gt_session() -> ContextManager[Session]` (raises `RuntimeError` if uninitialized). Signatures identical to today's call sites so `admin.py`/`evaluator.py` edits are import-line-only.
3. **Settings:** `app.config.settings` (participant-safe only), `cors_origins()`, `validate_production_config() -> list[str]` (now includes forbidden-env scan), `validate_participant_startup(app)`. `app.config_staff.staff_settings` adds `database_url_gt`; `app.config_evaluator.evaluator_settings` adds `database_url_gt`. Participant modules may import **only** `app.config`. B and C never mutate shared settings; they build their own `BaseSettings` subclass reading their own env names (default env names: `DATABASE_URL_GT` for both staff and evaluator processes — the process boundary, not the env name, separates them; the participant process forbids the name entirely).
4. **Router ownership:** participant app's mount list is frozen in Wave 1 as `PARTICIPANT_ROUTERS` (tuple in `participant_app.py`); staff app's as `STAFF_ROUTERS` (in `staff_app.py`). B adds routers only to `STAFF_ROUTERS`; adding anything to `PARTICIPANT_ROUTERS` requires lead review + `test_participant_router_registry_excludes_privileged_paths` update in the same PR.
5. **Level domain:** the shared level-submission contract lives in a non-router domain module; `routers/levels.py` and `auto_submit.py` import from it; neither imports the other. (Wave 1 created it as `app/level_domain.py` with public names; the #71/#67 merge unified it with PR #67's identical extraction `app/level_submissions.py` — one module, the historical underscore names — so `app.level_submissions` owns `MAX_LOCATIONS`, `FlagIn`, `_compute_diff_from_draft`, `_stage_computed_diff`, `_validate_flag` today.)
6. **Seed:** `seed.main(reset: bool = False, *, app_url: str | None = None, gt_url: str | None = None, admin_url: str | None = None)` — params override env; conftest uses params; operators use env.
7. **Frontend:** staff code may import from `src/lib`, `src/components` shared tree; participant build entry must not import `src/pages/admin/**`, `src/pages/review/**`, `src/admin/**` (enforced by build + CI scan). API base stays relative (`/v1`); the origin's gateway does routing.

---

## 4. Architecture decisions (encoded)

1. **Two app factories + transitional shim, then deletion** (Wave 1 → Wave 4): `app/participant_app.py` + `app/staff_app.py`, shared pipeline in `app/http_stack.py` (single source for body limits, CORS, security headers, error envelope, request-id). No filtering-by-role import lists: each factory imports only its routers (spec §6).
2. **Route stability:** both apps keep the `/v1` prefix and existing paths verbatim. Gateway route families: `^/v1/(admin|review|ops)` + `/health?detail=full` → staff origin; everything else → participant origin. Participant app 404s staff paths by construction (never 401/redirect/proxy — spec §4.3). Auth (`/v1/auth/*`) and `/v1/leaderboard` are mounted in **both** apps (staff log in and refresh on their own origin; no cross-origin cookies).
3. **Process-specific settings:** three `BaseSettings` objects (participant / staff / evaluator). GT URLs exist only in staff+ evaluator settings. No shared object loads GT config (spec §6). `EVALUATOR_SPLIT`, `gt_credential_required` deleted (Wave 1); no dev bypass mode exists at all — dev runs two processes via `scripts/run_dev.sh`.
4. **Startup fail-closed (participant app, all environments, raise — not log):**
   - Forbidden env names (exact scan of `os.environ` at lifespan start): `DATABASE_URL_GT`, `DATABASE_URL_ADMIN`, `EVALUATOR_SPLIT`, `GT_ADMIN_PASSWORD`, `GT_READER_PASSWORD`, `GT_AUTHOR_PASSWORD` (plus any future `*_GT_*` naming — pattern check).
   - Forbidden loaded modules: after app creation, assert none of `app.db_gt`, `app.routers.admin*`, `app.evaluator`, `app.evaluator_level`, `app.models_gt` in `sys.modules`.
   - Router registry scan: no route path matching `^/v1/(admin|review|ops)` or `?detail=full` health branch.
   - Violation → `RuntimeError` with the violation names (never values) → uvicorn exits nonzero. Tests inject each forbidden var in a subprocess and assert nonzero exit.
5. **Privileged-import detection:** AST test walking the import graph from `participant_app.py` (recursive `ast.parse` of local `app.*` modules, resolving `from ..db_gt import …` etc.), plus the runtime `sys.modules` snapshot test, plus `test_gt_session_import_allowlist` (repo-wide grep-level AST scan: only the six allowed modules may import `db_gt`/name `gt_session`). Three layers: static graph, runtime snapshot, allowlist.
6. **DB role matrix** (concrete proposal; final = `DB_ROLE_MATRIX.md` after Wave 3 trace):

   | Runtime process | Login role (app schema) | Login role (gt schema) | Key denials |
   |---|---|---|---|
   | Participant API (`participant_app:app`) | `app_api` (unchanged grants: DML app, INSERT/SELECT audit, seq USAGE/SELECT/UPDATE) | **none** | any gt privilege; env forbids GT URLs |
   | Staff API (`staff_app:app`) | `admin_api` (new; mirrors app_api DML) | `gt_author` (SELECT/INSERT/UPDATE on `gt_bugs, gt_locations, gt_aliases, gt_flags, gt_revisions`) | DELETE/TRUNCATE/CREATE; `gt_test_cases`; evaluator writer access |
   | Evaluator (`evaluator_worker.py`) | `evaluator_app` (new; SELECT all app + INSERT/UPDATE traced write set + jobs UPDATE + audit INSERT) | `gt_reader` (SELECT on `gt_bugs, gt_aliases, gt_locations, gt_flags`) | any GT write/CREATE; `gt_test_cases`, `gt_revisions`; app over-privileges |
   | Seed/migrate (operator step only) | pgadmin / explicit seed URLs (`gt_author` for GT) | same | long-lived creds never in runtime containers |

   `gt_admin` + `scheduler`: frozen (still created) through Wave 4, revoked/retired in Wave 5 after owner sign-off. Grants live in `scripts/ci_bootstrap_db.sh` (+`dev_db.sh`), never in migrations (current model preserved).
7. **Frontend split mechanics:** two Vite builds from two configs (`dist/participant`, `dist/staff`), two HTML entries, participant sourcemaps off, CI scan on the emitted artifact (grep for `pages/admin|pages/review|AdminShell|GroundTruth|ground-truth|/v1/admin|/v1/review`). No reliance on lazy chunks (spec §4.8). Deployment: participant artifact on the public origin (Cloudflare Pages as today), staff artifact on the admin origin (owner decision Q1/Q3).
8. **EVALUATOR_SPLIT retirement:** Wave 1 removes the field; Wave 4 removes the last manifest/doc references; CI grep-guard keeps it dead. Production readiness is proven by `scripts/verify_split.py` evidence, not an operator checkbox.
9. **Hidden-test runner:** stays a participant route (feature-flagged, gate-checked) but with a scrubbed env allowlist; if the owner later wants it out of the participant process entirely, it becomes an evaluator job (out of scope; recorded in decision log).

---

## 5. Rollout / cutover order and rollback (spec §10)

Ordered for a single-instance production (maintenance window; no zero-downtime claims):

1. **Prepare (backward compatible):** deploy Wave 3's role additions (re-run bootstrap script as pgadmin; idempotent) + migrations as usual. *Rollback:* none needed (additive).
2. **Move evaluator:** switch worker env to `evaluator_app`/`gt_reader` (new `bughunt-worker.env`), restart, verify job drain + e2e evaluator journey. *Rollback:* repoint worker env to previous URLs (app_api/gt_admin) — no participant impact; **never** touch participant env.
3. **Move staff authoring:** start `bughunt-staff-api.service` (admin_api + gt_author), verify staff GT authoring + step-up + freeze rules. *Rollback:* stop staff service; staff UI temporarily unavailable; participant journey unaffected.
4. **Switch gateway/routes + frontend origins:** public origin routes only participant API; admin origin (Cloudflare Access) routes staff API; publish split frontend artifacts. *Rollback:* revert gateway routes to previous upstreams (which after steps 2–3 are the *isolated* services) — not to the combined process.
5. **Remove GT env from participant service:** redeploy `bughunt-api.service` with the reduced env file; startup fail-closed active. *Rollback:* code-level rollback to the previous **isolated** revision (Wave 4 tag); re-adding `DATABASE_URL_GT` to the participant unit is prohibited by the runbook and refused by startup validation. A rollback never restores GT credentials to the participant process (spec §10.8).
6. **Verify:** run `scripts/verify_split.py` + participant/staff/evaluator journeys against the integrated deployment; record evidence.
7. **Revoke legacy:** rotate then drop `gt_admin`/`scheduler` grants (owner sign-off); update runbook with rotation steps.

---

## 6. Risks and dependencies (with mitigations)

| Risk | Impact | Mitigation |
|---|---|---|
| conftest env pollution: participant app must fail on `DATABASE_URL_GT`, but the pytest process sets it | Wave 1 blocked | conftest stops setting GT env vars; `staff_client` injects URLs via constructor; seed via params (contract §3.6) |
| 34 test files + mixed journey tests depend on the combined `client` | Wave 1/2 merge risk | Composite gateway-simulating `client` fixture keeps them green in Wave 1; explicit `staff_client` migration is Wave 2 (B), mechanical |
| Cookie/CORS/CSRF across two origins (staff login/refresh on admin origin) | Staff auth breaks | Keep `/v1/auth` in both apps; each origin uses relative paths + same-origin gateway proxy (same pattern as today's Vite proxy); `FRONTEND_ORIGIN` per app; document exact cookie/CORS/proxy-header behavior (spec §6); never trust forwarded identity headers |
| Job-queue semantics drift when evaluator changes identity/entrypoint | Scoring outage, lost leases | Wave 3 changes only engine wiring; `app/jobs.py` untouched; drain/lease/advisory-lock code paths reused verbatim via extracted `run_loop`; evaluator e2e + `test_worker_jobs.py`/`test_idempotency.py` must pass on the new DSNs |
| Existing environments lack the new roles | Boot failures at cutover | Step 1 of rollout is additive bootstrap re-run; runbook documents the exact psql/script invocation; services keep old URLs until their step |
| Seed flows (in-process in tests, subprocess in CI e2e) | Test breakage | Explicit-URL seed signature (contract §3.6); CI e2e seeds via subprocess with env |
| CI databases: shards need new roles/passwords; shard guard requires new test files listed | CI red | Extend `ci_bootstrap_db.sh` (shared source of truth); update matrix in the same PR as any new test file |
| `e2e_journey.py` single-origin assumption | e2e false-green on isolation | `--staff-base` param + explicit 404 assertions on participant base (Wave 4) |
| Frontend double build time / shared-chunk drift | CI slowness, accidental imports | Two configs are cheap (~2× build); scan gate on emitted bytes, not source graph |
| Hidden-test runner operators rely on inherited env | Runner breakage | Documented env allowlist; `PATH`/`HOME`/`LANG`/`TZ` preserved; runner contract note in runbook |
| `gt_admin` retirement breaks an untracked script | Cutover incident | Repo-wide grep + keep roles created-but-ungranted for one release; owner sign-off gate (Wave 5) |
| ci.yml trigger corruption (`branches: ain]`) | CI may not fire on expected refs | Confirm intended trigger with owner in Wave 0 packet; fix in Wave 4 CI PR |

Dependencies: Waves strictly ordered 0→1→2→3→4→5 (2 and 3 may partially parallelize after 1 merges — B and C own disjoint files except `db_gt.py`/`config_*.py` signatures frozen in Wave 1). Owner answers (§7) gate only: hostname/proxy choice (Wave 4 gateway wiring), role naming (Wave 3, default above), frontend split approval (Wave 4, default = split), production cutover date (post-Wave 4).

---

## 7. Open owner decisions (spec §12) with recommended defaults

| # | Question | Recommended default (implemented unless overridden) |
|---|---|---|
| 1 | Admin host / identity proxy | Distinct admin hostname behind Cloudflare Access (repo already uses Cloudflare DNS/Tunnel/Pages); if unavailable before D1, smallest equivalent = admin origin served only via a second tunnel route with Access, staff API bound to 127.0.0.1. Document as deployment prerequisite; gateway route map lands regardless. |
| 2 | Staff + GT authoring in one process or a third | One staff/admin API process; GT-authoring endpoints live there but use the separately scoped `gt_author` credential (spec's own recommendation). Split further only if threat model demands. |
| 3 | Frontend delivery | Yes to separate participant and staff build artifacts/entries (Wave 4); no lazy chunks on the participant origin. |
| 4 | Existing deployment migration | Inventory first (Wave 0); planned maintenance-window cutover following §5; never silently keep the old bypass. |
| 5 | Role naming / retirement | New `admin_api`, `evaluator_app`, `gt_reader`, `gt_author`; reuse `app_api` for the participant API (grants already minimal); retire `gt_admin` + unused `scheduler` in Wave 5 after migration + rotation. |

Additional decisions logged for owner visibility: hidden-test runner stays participant-side with scrubbed env (§4.9); `app_api` not renamed (churn without privilege change); leaderboard staff branch stays on the participant app.

---

## 8. Amendments after plan review (W0-c, 2026-12-03) — BINDING

Incorporates PLAN_REVIEW.md findings. Where this section conflicts with earlier text, THIS SECTION WINS.

1. **Staff route table, not prefix families (fixes B1):** Staff-app ownership is defined by an explicit staff route table, not `^/v1/(admin|review|ops)`. Staff app additionally owns: `POST /v1/execution/jobs/{job_id}/cancel` (execution.py:241), all `/v1/testing/*` routes (workspace.py:340,358,367,563,600,618,634; execution.py:377,439). The composite test client must dispatch by matching the request path against the STAFF APP's actual registered route table (self-maintaining, no drift), not a hardcoded prefix list.
2. **Malpractice ingest stays participant-side (fixes B2):** `POST /v1/malpractice/events` (admin_malpractice.py:121) moves to new `routers/malpractice_events.py`, mounted ONLY in the participant app. The 7 admin incident routes stay in `admin_malpractice.py`, mounted ONLY in the staff app.
3. **No production deploy cliff (fixes B3):** the transitional `app.main` shim PRESERVES today's production gate semantics (EVALUATOR_SPLIT acknowledgment still required, as at baseline) until Wave 4 deletes the shim. The shim must not introduce new production behavior either way. The new fail-closed checks apply to `participant_app` only, from Wave 1.
4. **Audit-schema grants (fixes M4):** every writing role gets `INSERT` on `audit.entries` + `USAGE/SELECT` (writers) / `UPDATE` where traced on `audit.entries_seq`; `gt_author` and `admin_api` and `evaluator_app` grant matrices MUST include audit schema (GT handlers audit_write on the GT session: admin.py:1858/1980/2060, audit.py:74-76).
5. **Evaluator app-side trace extended (fixes M5):** `evaluator_app` write set derived from worker leader cycle too (worker.py:134-227): execution_jobs/leases/results/capacity/advisory_*, artifact_lifecycle tables, workspace fence tables. The evaluator process binds `app_engine` via explicit init (no import-time settings coupling).
6. **Wave 1 owns these test/conftest fixes (fixes M6):** the 6 files importing `gt_session` from `app.db` (test_storage_sessions.py:8, test_scoring.py:163/543/989, test_admin_challenge_scoring.py:268/494, test_evaluator_handlers.py:12, test_review_second_review.py:42) switch to `app.db_gt`; conftest stops setting GT env vars (constructor injection for staff settings; seed via explicit URL params; in-process GT init fixture for worker_drain); test_config.py sentinel assertions updated. Agent A owns all test-file edits in Wave 1; agent B touches no test files.
7. **Frontend shared chrome (fixes M7, Wave 4):** admin/reviewer NAV leaves `src/components/chrome.tsx`; participant chrome gets participant-only nav; staff vite dev proxy targets 8101; participant sourcemaps off.
8. **Rollout window rule (fixes M8):** from rollout step 4 the public origin must REJECT (not route) staff route families; global rollback rule: no rollback step may restore a GT credential/env to the participant process — applies to ALL steps, not only step 5.
9. **Loopback reachability (fixes M9):** systemd single-host deployment leaves staff on 127.0.0.1:8101 reachable from the participant process on the same VM; recorded as owner decision (firewall/namespace hardening or accept residual risk with Cloudflare Access in front). Compose network test lands Wave 5; systemd isolation documented in OPERATIONS.md.
10. **Verification pulled into Wave 1 (fixes M10):** CI `process-isolation` job is real from Wave 1 (runs test_process_isolation.py, no DB needed); run_dev.sh port split and e2e `--staff-base` land in Wave 1; composite client remains as an explicit test-gateway fixture only.
11. **CI trigger is NOT corrupted (fixes M11):** bytes are `branches: [main]` / `[main, sidequests-wip]` (verified `od -c` + YAML parse); the earlier "ain]" reading was a rendering artifact. No trigger fix task.
12. **Minor fixes folded in:** `/v1/auth` mounted in both apps is accepted (same handlers, same server-side auth); dishonest comments in docker-compose.yml/evaluator_worker.py/run_dev.sh rewritten when their lies are fixed (Waves 3-4); gt_admin DSN used by test_gt_isolation allowed-probes switches to the roles under test in Wave 3; hidden-test runner env allowlist contract documented (PATH/LANG/TZ/HOME only); gt_author rotation decision logged in DECISIONS.md.
