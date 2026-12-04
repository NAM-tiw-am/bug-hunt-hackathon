# W1 Review 2, round 2 — Implementation/Test/Deployment (fresh context) — Wave 1, commit `0f36b9a`

Reviewer: Code-review agent 2, round 2 (Task W1-R2-b). Independent review; no prior review seen before verdict formed. Round-1 reviews (W1_R1_reviewer1/2.md) were read only *after* my own analysis, to cross-check fix completeness.
Scope: `git diff 80c7ddd..0f36b9a` (51 files, +4864/−1661; round-2 fix commit `0f36b9a` = 13 files) against SPEC.md §6/§9/§13, WAVE_PLAN amendments, WAVE_LOG claims.
Claim under review: *"Wave 1 makes the participant app structurally GT-free; round-1 majors fixed (EVALUATOR_SPLIT shim-only, Mount-aware route scan, staff-only composite lifespan, GT DSN sentinel for isolated processes) with regression tests."*

**Verdict: SATISFIED — no BLOCKER, no MAJOR. 4 MINOR (1 deferred-scope, 3 hygiene/tracking) + 6 NOTEs. The isolation boundary, router moves, test harness and deployment surface are correct and evidence-backed; all four round-1 majors are genuinely fixed with real regression tests.**

---

## 1. Verbatim router moves — VERIFIED EQUIVALENT (AST byte-compare, baseline `git show 80c7ddd:…`)

Method: parsed old/new files with `ast`, compared every route's (method, path, status_code, dependencies) and full handler/class source segments.

| Split | Old routes | Moved | Kept | Signature drift | Body drift |
|---|---|---|---|---|---|
| workspace → workspace_admin | 22 | 10 (all `/admin/workspaces*`, all `/testing/*`) | 12 | 0 | 0 |
| execution → execution_admin | 19 | 12 (cancel, `/admin/execution/*`, `/testing/*`) | 7 | 0 | 0 |
| admin_malpractice → malpractice_events | 8 | 1 (`POST /v1/malpractice/events` ingest) | 7 | 0 | 0 |
| levels → level_domain | 4 helpers + 2 DTOs + 2 consts | all (renamed public) | router calls renamed fns | 0 | 0 (verbatim modulo `_`→public rename) |

- Every moved handler is byte-identical (decorators, `Depends(require_organizer)` etc., status codes, SQL, error codes). New-module imports exactly match what the moved bodies need (e.g. `execution_admin.py:22-28` re-imports `settings/control/judging/practice/exec_health/fault_injection_allowed/db_now`; participant `execution.py:22-28` drops them).
- `workspace_admin.py:35` imports `_member` from the participant `workspace` module — staff→participant import direction, no cycle, allowed.
- Only *new* logic in the whole router surface: `levels.py:1589-1596` `_build_runner_env()` allowlist + `env=_build_runner_env()` on the hidden-test runner `subprocess.run` (`levels.py:1667`) — the intended REM-002 §5.1 scrub.
- All `/v1/testing/*` routes (incl. the three `get_principal` dev-gated ones) are staff-owned — this *supersedes* plan-review B1 item 3 per DECISIONS D-002 #2 (recorded, deliberate); the shim still serves them, so no deployment behavior change.

## 2. main.py shim — VERIFIED EQUIVALENT to 80c7ddd combined app

- Router tuple (`main.py:80-100`) = old 14-router list with the 4 new split modules inserted adjacent to their origins; live route-set probe: **shim 158 == participant 78 ∪ staff 102** exactly (22 shared: auth/`me`/leaderboard/health/docs), 0 missing, 0 extra.
- Middleware pipeline identical to old `main.py:331-353` (add BodyLimit → CORS → BodySize → `@app.middleware` request-context; innermost/outermost order preserved) via `http_stack.configure_http_stack` — no copy-paste drift (single source shared by all 3 factories).
- `/health` (`staff_detail=True`), `/v1/ops/flags`, `/readyz`, `/` bodies byte-equivalent to old inline versions (old `main.py:477-627` vs `http_stack.py:417-554`).
- Lifespan: shim calls `validate_combined_app_production_config` (`main.py:111`) which = `validate_production_config` + the EVALUATOR_SPLIT env read (`config.py:415-435`, truthy set `1/true/yes/on` ≈ old pydantic-bool). GT wiring via `init_staff_gt_engine(application_name="bughunt-api")` from env `DATABASE_URL_GT` — same env name compose/systemd already set. **Isolated factories do NOT call the combined gate** (participant_app.py:75, staff_app.py:94/127 use `validate_production_config`) — round-1 MAJOR-1 fix confirmed, with subprocess regression test (`test_participant_app_boots_in_production_config`) and source-shape test (`test_evaluator_split_acknowledgment_is_shim_only`).
- Re-exports (`main.py:40-53`) keep `from app.main import BodySizeLimitMiddleware/create_app/data_error_handler/...` tests working.

## 3. conftest.py — composite gateway client CORRECT

- Dispatch (`conftest.py:178-192`): FULL route match against the **staff app's actual route table** — self-maintaining, no hardcoded prefixes. Verified against installed FastAPI 0.165: `_IncludedRouter` exists and `matches()` delegates (probes: `GET /v1/admin/events`→staff, `POST /v1/malpractice/events`→participant, WS notify→participant, OPTIONS staff-path→participant CORS (identical stacks, preflight OK), `GET /v1/me`→staff — correct, `/v1/me` is genuinely registered on both apps from the auth router).
- Composite lifespan (`conftest.py:194-209`) enters **only the staff lifespan** (round-1 MAJOR-2b fix) and is documented; the participant checks are covered by subprocess tests instead. The `client` fixture doesn't enter any lifespan (as before — old lifespan had no dev side effects; GT init is covered by `_gt_engine`).
- `_gt_engine` (session, `conftest.py:118-130`): explicit `db_gt.init_gt_engine(GT_URL, "bughunt-test")` — no ambient env. `seeded_db` seeds with explicit `app_url/gt_url/admin_url` (`conftest.py:142`); pytest env pops `DATABASE_URL_GT/DATABASE_URL_ADMIN/EVALUATOR_SPLIT` (`conftest.py:61-62`).
- `participant_app_client` (participant app only, staff 404-by-construction) and `staff_client` (constructor-injected GT URL via `get_staff_settings(database_url_gt=GT_URL)`, never env) are correctly built.
- No test became vacuous: staff-path test files keep hitting real handlers through the dispatch; `worker_drain` works because handlers use `db_gt.gt_session` initialized in-process.

## 4. test_process_isolation.py (29) + test_config.py (30) — REGRESSION QUALITY GOOD

- Subprocess tests construct a fresh GT-scrubbed env per test (`_subprocess_env`); each forbidden-env case (9 parametrized incl. `MY_GT_FLAG`, lowercase `gt_reader_token`) asserts nonzero exit, `BOOTED` absent, variable NAME in output, canary VALUE absent — would fail if the check were removed or weakened.
- Production-boot subprocess test covers the round-1 deadlock for real (full lifespan, ENVIRONMENT=production, no GT vars → boots).
- Route registry test uses the lazy-include-resolving walker (`config.iter_route_signatures`, `effective_candidates` for FastAPI ≥0.165) and asserts non-empty resolution (anti-vacuous); independent `test_staff_paths_404_on_participant_app` hardcodes paths; `test_composite_apps_cover_the_combined_shim_routes` (union == shim) is the structural net catching any participant-app route addition.
- Mount regression (`test_route_scan_detects_mounted_subapplication`): `iter_route_signatures` recurses mounts with composed prefixes and `iter_app_mounts`+`validate_participant_startup` reject ANY mount (round-1 MAJOR-2a fix confirmed).
- Env token-boundary test (GROUND_TRUTH_* caught; TARGET/PGTZ/PGTARGETSESSIONATTRS innocent) and `app.evaluator*` prefix module test confirm the round-1 MINOR-3/4/5 fixes.
- No order dependence: subprocesses isolated; in-process tests read import-time route tables; monkeypatch env restored in `finally`.

## 5. Deployment surface — CORRECT

- **run_dev.sh**: 3 processes; participant launched with `env -u DATABASE_URL_GT -u DATABASE_URL_ADMIN -u EVALUATOR_SPLIT` (env scrub, :8100); staff :8101 and worker get `DATABASE_URL_GT="${DATABASE_URL_GT:-<dev default>}"` (fallback URL) — worker's new fail-fast requirement satisfied; prints the split-stack e2e command.
- **vite.config.ts**: `{...staffProxy, ...participantProxy}` is CORRECT — Vite's proxy middleware iterates keys in **insertion order, first match wins** (not longest-prefix), so `/v1/admin|/v1/review|/v1/ops|/v1/testing` must precede `/v1`; they do, in both `server` and `preview`.
- **e2e_journey.py**: `--staff-base` defaults to `--base` (backward compat, single-origin shim/gateway unaffected — verified all 35 staff-route call sites use `STAFF_BASE`, only the two intentional 404 probes use `BASE`); split mode asserts participant base 404s `/v1/admin/events` + `/v1/review/queue`.
- **ci.yml**: new `process-isolation` job (no DB service, dummy URLs, `--timeout=120`, pytest-timeout pinned in both requirements files); shard guard satisfied — the guard greps ci.yml for every `backend/tests/test_*.py` and `test_process_isolation.py` appears in the new job's pytest line.
- **Dockerfile/compose/systemd**: unchanged (no diff hunks) and still consistent — `COPY backend /app/backend` includes all new modules; compose api still gets `DATABASE_URL_GT`+`EVALUATOR_SPLIT=1` which the shim consumes exactly as before; worker service has `DATABASE_URL_GT`; systemd units target `app.main:app`/`worker.py` (shim retained until Wave 4 per plan; verified nothing in the wave breaks them).

## 6. worker.py / seed.py / evaluator*.py — semantics preserved

- `worker.main()` (worker.py:234-245): fail-fast `SystemExit` naming `DATABASE_URL_GT` + explicit `init_gt_engine(gt_url, "bughunt-evaluator")` before the loop (old: lazy engine on a dev-default URL — intentional improvement, documented); loop/handler semantics untouched; `evaluator_worker.py` is an honest documented alias.
- `seed.py`: `main(reset, app_url, gt_url, admin_url)`; URL resolution explicit > env > derivation from app URL with dev seed credentials (`_derive_url`, seed.py:475-486) — bare `python seed.py` keeps working; `_admin_session(url)` re-creates the privileged engine if the URL changes; dev reset/seed guards now take the effective app_url. Reset/audit semantics unchanged.
- `evaluator.py`/`evaluator_level.py`/`admin.py`/`auto_submit.py`: mechanical `gt_session` import switch to `db_gt`; `auto_submit` now imports `level_domain` (kills the worker→router dependency, AUD-017) with identical call sites.

## FINDINGS

### MINOR-1 — Evaluator worker still accepts the dev GT credential in production (round-1 MAJOR-3 scope incomplete).
`worker.main()` (backend/worker.py:234-245) checks only that `DATABASE_URL_GT` is non-empty; `validate_gt_dsn_for_production` (config.py:423-441) is wired into both staff lifespans (staff_app.py:102,133) but NOT into the worker. A production evaluator boots on `gt_admin:gt_admin_dev`. Not a regression (the baseline worker never validated production config either — verified via `git show 80c7ddd:backend/worker.py`), and Wave 3 owns the real evaluator process, but round-1 MAJOR-3 explicitly named `EvaluatorSettings` too. Fix: one `validate_gt_dsn_for_production(gt_url, process_name="evaluator")` call in `main()` — or record the explicit deferral in WAVE_LOG.

### MINOR-2 — WAVE_LOG.md is stale after round 1 + round-2 fixes (spec §13 honesty).
`docs/implementation/REM-002/WAVE_LOG.md:16` still says "Review cycles: pending" and line 27 "ROUND 1 PENDING" although both round-1 reviews exist in `reviews/` and fix commit `0f36b9a` landed. Also the commit message claims "no-DB subset 164 passed"; actual count for the STATUS.md list + test_process_isolation.py is **165** (136 + 29; reproduced). Update the wave log with the round-1 outcome, the round-2 fix record and corrected counts.

### MINOR-3 — Dead code + wrong docstring in staff_app.py.
Module-level `lifespan` (staff_app.py:87-117) is referenced nowhere (verified by repo-wide search); the module-level `app = create_staff_app()` runs the factory's `staff_lifespan` (staff_app.py:125-156). Behavior is equivalent (staff_settings=None falls back to `get_staff_settings()`), but the docstring "what ``app.staff_app:app`` runs" is inaccurate and the duplicate is a drift hazard (e.g. a future fix applied to only one copy). Delete the unused function or make the module app use it.

### MINOR-4 — CI still never exercises the real split stack (round-1 MINOR-7, deferred without a tracking note).
`backend-e2e` (ci.yml:369-376) starts only the shim (`app.main:app`) and runs `e2e_journey.py` without `--staff-base`, so the new participant-404 assertions and the 3-process run_dev.sh layout are dev-only. Defensible until the Wave 4 gateway, but nothing in WAVE_LOG/STATUS records the deferral. Add the split-stack e2e step in Wave 4 at the latest.

### NOTE-5 — Stale operator docs (round-1 reviewer-2 MINOR-4 remainder).
`README.md:60` and `docs/DEPLOYMENT_RUNBOOK.md:33` still instruct `uvicorn app.main:app` without the transitional-shim qualification. GROUND_TRUTH_ISOLATION.md and SECURITY_ARCHITECTURE.md were surgically corrected; these two were not (scheduled Wave 4/5 — record it).

### NOTE-6 — Test env filters inconsistent with the production token rule.
`_subprocess_env` (test_process_isolation.py:54) and `_run_isolated` (test_gt_isolation.py) use the bare substring `"GT" not in k.upper()`, which also strips innocent names (TARGET, PGTZ) from *child* envs — harmless for test outcomes but drifts from `config._forbidden_env_violations`' token-boundary logic. `test_participant_app_boots_in_production_config` (test_process_isolation.py:439) filters only the 6 exact names from the parent env; a parent shell exporting e.g. `GT_URL` would make that test fail spuriously. Robustness only.

### NOTE-7 — Round-1 NOTE-10/11 hardening unchanged (worker-side podman/git child envs inherit full process env; hidden-test runner inherits stdin/cwd). Wave 3 scope; no participant-reachable leak introduced by this wave.

### NOTE-8 — FORBIDDEN_PARTICIPANT_MODULES (config.py:452-463) omits `app.config_staff`/`app.config_evaluator`/`app.staff_app`/`app.main`. Importing staff_app or main in the participant process is still caught transitively (both pull `app.db_gt` into sys.modules → flagged), and config_* alone are inert Settings classes — defense-in-depth only.

### NOTE-9 — OPERATIONS.md §"Health checks" describes a future `gt_credential_configured: false` field; the implemented probe reports `database_gt: "owned-by-evaluator"` (db.py:115, matched by e2e_journey.py:363). Naming drift in a W4-target doc.

### NOTE-10 — `staff_client`'s intended `application_name="bughunt-staff-api"` silently loses to the session-scoped `"bughunt-test"` engine (`init_gt_engine` first-wins, db_gt.py:46-48). Cosmetic (pg_stat_activity label in tests only).

## Round-1 fix verification matrix

| Round-1 finding | Fixed? | Evidence |
|---|---|---|
| MAJOR-1 (both) EVALUATOR_SPLIT deadlock | YES | config.py:415-435 shim-only gate; participant_app.py:75; tests test_process_isolation.py:398-442, test_config.py:160-184 |
| MAJOR-2a Mount blindness | YES | config.py:462-525 (mount recursion + iter_app_mounts + any-mount violation); test :463-478 |
| MAJOR-2b composite lifespan | YES | conftest.py:194-209 staff-only lifespan, documented |
| MAJOR-3 GT DSN sentinel | PARTIAL | staff lifespans yes (staff_app.py:102,133 + test :526-542); evaluator worker no → MINOR-1 |
| MINOR-3/4 env patterns | YES | config.py:484-500 token boundaries + test :481-506 |
| MINOR-5 evaluator prefix | YES | config.py:502-510 + test :509-523 |
| MINOR-6 conftest docstring | YES | conftest.py:159-172 rewritten |
| MINOR-7 CI split-stack e2e | NO (deferred, untracked) | MINOR-4 |
| R2 MINOR-2/3 (e2e hint, vite proxy) | YES | run_dev.sh:63-64; vite.config.ts staffProxy |
| R2 MINOR-4 (stale docs) | PARTIAL | NOTE-5 |

## Files inspected

Full read: `backend/app/{config,config_staff,config_evaluator,db,db_gt,http_stack,participant_app,staff_app,main,level_domain}.py`, `backend/app/routers/{workspace,workspace_admin,execution,execution_admin,admin_malpractice,malpractice_events,levels}.py`, `backend/{worker,evaluator_worker,seed}.py`, `backend/tests/{conftest,test_process_isolation,test_config,test_gt_isolation}.py`, `scripts/{run_dev.sh,e2e_journey.py}`, `frontend/vite.config.ts`, `.github/workflows/ci.yml`, `Dockerfile`, `docker-compose.yml`, `deploy/systemd/*`, `docs/implementation/REM-002/{SPEC,WAVE_LOG,STATUS,DECISIONS,OPERATIONS,PLAN_REVIEW}.md`, round-1 reviews. Baseline compared via `git show 80c7ddd:…` (main.py, db.py, config.py, conftest.py, workspace.py, execution.py, admin_malpractice.py, levels.py, worker.py). Greps: `app.main:app|participant_app|staff_app` over Dockerfile/compose/deploy/scripts/.github; `DATABASE_URL_GT|EVALUATOR_SPLIT` over deployment surface; staff-route usage sweep of e2e_journey.py.

## Commands run and results (no PostgreSQL/docker/pip; probes under /tmp)

- `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py -q` → **59 passed** (29 + 30)
- `PGPORT=5499 python3 -m pytest tests/test_matching.py tests/test_argon2_bound.py tests/test_virtual_paths.py tests/test_flag_hygiene.py tests/test_storage_adapter.py tests/test_rate_limit_eviction.py tests/test_evaluator_matching.py tests/test_auth_security_primitives.py -q` → **106 passed**
- `CI_PREPARED_DB=1 python3 -m pytest tests/ --collect-only -q` → **892 collected**, no import errors
- `PGPORT=5499 pytest <STATUS.md no-DB list + test_process_isolation.py>` → **165 passed**
- `python3 -m compileall app/ worker.py evaluator_worker.py seed.py` → clean
- AST byte-compare probes (router splits) → 0 signature/body drifts (table §1)
- Live route-set probe: participant 78 / staff 102 / shim 158; union == shim; 0 forbidden-prefix routes on participant; `validate_participant_startup` in a staff-loaded process → 7 module violations (expected)
- Gateway dispatch probes (WS/OPTIONS/wrong-method/staff/participant paths) → correct targets, no crash on websocket scopes
- FastAPI 0.165.0 / starlette 1.10.0 confirmed; `_IncludedRouter` + `effective_candidates` present

**Bottom line:** every wave-1 claim I could execute reproduces; the four round-1 majors are truly fixed with real regression tests; the remaining findings are hygiene/tracking (wave log, dead code, deferred worker sentinel, missing split-stack CI e2e) and none weaken the participant GT-free boundary. Wave 1 is implementation-correct from where I stand; fix the 4 minors (or record explicit deferrals) in the wrap-up commit.
