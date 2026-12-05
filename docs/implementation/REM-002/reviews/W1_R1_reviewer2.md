# W1 Review Round 1 — Reviewer 2 (implementation/test/deployment)

- **Task ID:** W1-R1-b (independent fresh-context reviewer)
- **Wave under review:** Wave 1, commit `a59f59e` on `fix/rem-002-process-isolation`, diff vs base `80c7ddd` (main)
- **Governing spec:** `docs/implementation/REM-002/SPEC.md` (§6 boundary, §9 tests, §13 DoD); plan: `WAVE_PLAN.md` Wave 1 + §8 amendments
- **Scope:** implementation / test / deployment correctness. Every finding verified against source or by execution; file:line cited.
- **Verdict: NOT SATISFIED** — 3 majors must be fixed before the wave can be declared done. All verbatim-move and suite-integrity claims verified TRUE; the defects are in the new factories' production gating, the composite test client's documented-but-broken lifespan, and a dropped production sentinel check on the GT DSN.

---

## 1. Verbatim-move verification — VERIFIED CLEAN

Method: extracted every `@router.<method>("path")` handler (decorator + full body, AST-located) from `git show 80c7ddd:<path>` and byte-compared against the split files.

| Split | Old → New | Handlers | Byte-identical | Route sets |
|---|---|---|---|---|
| workspace | `routers/workspace.py` → `workspace.py` + `workspace_admin.py` | 22 = 12 + 10 | 22/22 | exact match, no missing/extra |
| execution | `routers/execution.py` → `execution.py` + `execution_admin.py` | 19 = 7 + 12 | 19/19 | exact match |
| malpractice | `routers/admin_malpractice.py` → `admin_malpractice.py` + `malpractice_events.py` | 8 = 7 + 1 | 8/8 | exact match |
| level helpers | `routers/levels.py` → `app/level_domain.py` | CATEGORIES, MAX_LOCATIONS, FlagLocation/FlagIn, file_exists, validate_flag, compute_diff_from_draft, stage_computed_diff | identical modulo agreed `_x`→`x` renames | callers (`levels.py:43`, `auto_submit.py:30`) import the public names |

- No semantic drift: route paths, methods, status codes, auth dependencies (`require_organizer`, `get_principal`, `step_up_verified`), response shapes, queries, error mappings all unchanged (byte-compare, 0 mismatches).
- `_uuid` is duplicated identically in `execution.py:49` and `execution_admin.py:56` (acceptable for a verbatim move; note for Wave 2+ dedup).
- `malpractice_events.py` (participant-mounted) is the participant telemetry ingest `POST /malpractice/events` — participant-role-gated (`malpractice_events.py:38-40`), documented as plan-review B2 / DECISIONS.md item 3. Participant routers reference no staff modules (grep clean; full participant import graph in a fresh interpreter contains no `gt`/`admin`/`review`/`evaluator`-flavored module).
- Hidden-test runner scrub: `levels.py:1589-1595` `_build_runner_env()` allowlist (PATH/LANG/TZ/HOME) + `env=` at `levels.py:1667`. Correct; tested by `test_process_isolation.py:280-305`.

## 2. main.py shim equivalence — VERIFIED EQUIVALENT (one intentional delta)

- Middleware: `configure_http_stack` (http_stack.py:275-427) is byte-identical to old main.py's stack (request-context → BodySize → CORS → BodyLimit innermost; `app.add_middleware` order preserved; `@app.middleware("http")` body compared equal programmatically). Exception handlers (ApiError, DataError, RequestValidationError envelope, logged-unhandled-500) identical.
- Endpoints: `/health` (incl. staff-only `?detail=full` branch, bearer re-parse, advisory-lock check), `/v1/ops/flags` (require_staff), `/readyz`, `/` — all moved verbatim into `add_*_endpoint` helpers; only dedent + `staff_detail` early-return (`http_stack.py:451-452`), logic equal (diffed).
- Router order: shim `ALL_ROUTERS` (main.py:80-100) preserves the old combined order with split routers mounted adjacent to their origin modules; verified **union(participant, staff) signatures == combined shim signatures** (158 = 78 + 102 − 22 shared auth/leaderboard/me/infra routes), empirically and via `test_composite_apps_cover_the_combined_shim_routes`.
- Lifespan: old startup/shutdown had no jobs/threads/cleanup — nothing lost. Two deltas: (a) shim eagerly initializes the GT engine at startup when `DATABASE_URL_GT` is set (main.py:129-132) instead of lazily — same URL, no behavioral difference; (b) REM-002 warning text reworded (cosmetic).
- Old main.py's duplicated `_BodyTooLarge` (Exception at old L119 shadowed by BaseException at old L168) collapsed to the single BaseException class in http_stack.py:79 — matches the old *effective* (last-binding) behavior; tests importing `_BodyTooLarge`/`BodySizeLimitMiddleware`/`data_error_handler`/`create_app` from `app.main` all covered by the shim re-exports (main.py:40-53).

## 3. Findings

### MAJOR-1 — The participant app can NEVER boot in production (contradictory gates)

`participant_app.py:75-79` runs `validate_production_config()` before `validate_participant_startup()`. In production, `config.py:389-393` appends a violation unless `EVALUATOR_SPLIT` ∈ {1,true,yes,on}; but `config.py:407-451` (FORBIDDEN_PARTICIPANT_ENV_EXACT + `_forbidden_env_violations`) rejects `EVALUATOR_SPLIT` outright. Verified by execution:

- `ENVIRONMENT=production`, no EVALUATOR_SPLIT → violation "REM-002: …acknowledge it with EVALUATOR_SPLIT=1" → refuses to boot.
- `ENVIRONMENT=production`, `EVALUATOR_SPLIT=1` → "forbidden environment variable present: EVALUATOR_SPLIT" → refuses to boot.

So a *correctly configured* production participant process fails closed forever; Wave 4's entrypoint switch will trip on this. The staff app (`staff_app.py:94-98,122-126`) also inherits the legacy acknowledgment gate, which contradicts SPEC §13 ("EVALUATOR_SPLIT=1 cannot be used to certify readiness") the moment the new factories are the production entrypoints.
**Fix:** move the EVALUATOR_SPLIT production check out of shared `validate_production_config()` into the transitional shim's lifespan only (main.py), keeping participant/staff factories on the legacy-free production checks.

### MAJOR-2 — Composite gateway client's lifespan raises RuntimeError; docstring claims the opposite

`conftest.py:193-205` `_composite_lifespan` enters **participant_app.lifespan**, which calls `validate_participant_startup(app)`; in the pytest process `sys.modules` contains `app.routers.admin`, `app.db_gt`, etc. (imported via staff_app), so entering the composite **always** raises `RuntimeError("Refusing to start the participant app with GT/privileged access present: …")`. Verified by execution (`with TestClient(_GatewayDispatch(...))` → RuntimeError). The docstring at `conftest.py:168-170` claims "entering a TestClient on this app behaves like bringing up both backend services" — false. No current test enters the composite lifespan (`client` yields a non-context TestClient, conftest.py:218-225; only `staff_client` and `test_error_http.py` enter contexts), so the suite passes today — but this is a landmine for Wave 2's planned `staff_client`/composite migrations and a false statement in the wave's own harness.
**Fix:** in `_composite_lifespan`, run only the staff lifespan (the participant app's checks are proven in subprocesses), or add a flag to skip `validate_participant_startup` when composed; correct the docstring.

### MAJOR-3 — Production dev-sentinel validation for the GT DSN was silently dropped

Old `config.py` (base) validated `database_url_gt` against the dev-default sentinel (old L320) and the `gt_admin_dev` credential on any host (old L331, `_DEV_DB_URL_FIELDS = ("database_url_app","database_url_gt")`). New `config.py:311-322` validates **only** `database_url_app`; `config_staff.py` / `config_evaluator.py` perform no sentinel/credential validation of `database_url_gt`. A production staff API (or the Wave 4 staff service) configured with the dev GT URL/credential now boots silently where the combined app refused — a regression of a fail-closed control on exactly the credential this program exists to protect.
**Fix:** apply the sentinel + dev-credential check to `StaffSettings.database_url_gt` / `EvaluatorSettings.database_url_gt` (e.g. in `get_staff_settings`/lifespan, message names the rule, never the value).

### MINOR-1 — `"GT" in upper` env rule is over-broad (can brick a legit production boot)

`config.py:450` rejects any env var whose upper-cased name contains the substring "GT" — this catches legitimate variables such as libpq's `PGTZ`, `PGTARGETSESSIONATTRS`, or generic `TARGET`. Fail-closed direction (safe), but a correctly configured participant deployment with such a variable cannot boot, with an error naming an innocent variable. Same filter is duplicated in `test_process_isolation.py:54` and `test_gt_isolation.py` (`_run_isolated`).
**Fix:** exact names + boundary patterns (`GT_*`, `*_GT`, `*_GT_*`, `DATABASE_URL_GT*`) instead of a raw substring, or a small safe-list.

### MINOR-2 — e2e journey default invocation no longer works against the new run_dev.sh stack

`run_dev.sh:43-46` now serves the **participant-only** app on :8100 (staff on :8101), but `e2e_journey.py:353` defaults `STAFF_BASE = BASE`; a plain `python scripts/e2e_journey.py` after `run_dev.sh` sends organizer steps (`/v1/admin/events` etc.) to the participant app → 404 → KeyError on `.json()["events"]`. Only `--staff-base http://127.0.0.1:8101` works, and `run_dev.sh`'s output (lines 70-75) never says so. The wave claim "run_dev/e2e/CI wired" is 2/3 (CI e2e via the shim is correctly unaffected).
**Fix:** print the e2e command with `--staff-base` in run_dev.sh (or auto-detect a live staff origin), and note it in README/runbook dev sections.

### MINOR-3 — Dev frontend regression not called out

`frontend/vite.config.ts:27` proxies all `/v1` to :8100. Under the new run_dev stack every admin/reviewer SPA screen 404s in dev (staff routes live on :8101; no proxy/gateway until Wave 4). Not mentioned in WAVE_LOG's "run_dev … wired" claim.
**Fix (Wave 1 scope):** document the limitation in run_dev.sh output/README; real fix is Wave 4's gateway/artifact split.

### MINOR-4 — User-facing docs made false by Wave 1 but not updated (Wave 4/5 to fix; flagged per instructions)

- `docs/GROUND_TRUTH_ISOLATION.md:29,50` — describes the lazy `_get_gt_engine()`/`gt_session` in `app/db.py`; that code no longer exists (moved to `db_gt.init_gt_engine`, explicit-only).
- `docs/SECURITY_ARCHITECTURE.md:112` — references `gt_credential_required=False` in config.py; the field is deleted.
- `backend/evaluator_worker.py:2-6` — docstring still claims it is "the ONLY process (besides the dev seed) that materializes the gt engine"; the staff app and the transitional shim now also do (pre-existing overstatement, now wider).
- `README.md:60-76`, `docs/DEPLOYMENT_RUNBOOK.md:33` — still instruct `uvicorn app.main:app`; transitionally true (shim retained by design until Wave 4), but unqualified.

### NOTE-1 — Behavior changes that are intentional and improvements (recorded for honesty)

- `worker.py:234-241`: worker now refuses to start without `DATABASE_URL_GT` (old code lazily built the engine from a dev-default URL and would have silently connected to the dev cluster). Fail-fast is correct per WAVE_PLAN §3.1; `evaluator_worker.py` (thin wrapper over `worker.main`) remains functional.
- `staff_app.py:9-15,99-105`: staff app without a GT URL constructs and serves non-GT routes; GT routes raise `RuntimeError` at call time. Documented, fail-closed.
- `seed.py:461-479`: GT/admin URL resolution = explicit param > env > derivation from the app URL (same cluster, dev seed credentials). Preserves bare `python seed.py` behavior; reset/seed dev-target guards now take the explicit `app_url` (correct).

### NOTE-2 — Test-quality assessment of `test_process_isolation.py` (23 tests)

- All 23 substantive; subprocesses get a GT-scrubbed env constructed per test (no leakage, no order dependence — verified by the passing run and by reading `_subprocess_env`).
- Anti-vacuity: `iter_route_signatures` resolves FastAPI 0.165 lazy `_IncludedRouter` includes (verified `effective_candidates` exists in the installed fastapi.routing; walker at `config.py:455-488`), and `test_participant_router_registry_excludes_privileged_paths` asserts the walker resolved a non-empty set.
- Gateway dispatch (conftest `_GatewayDispatch._staff_handles`, conftest.py:177-184): verified **80/80** staff-only routes (including UUID path params) FULL-match the staff app and dispatch to it; WS scope `/v1/workspaces/{id}/notify` dispatches to the participant app; `/health?detail=full` lands on the staff app (old combined behavior preserved); OPTIONS preflights are answered by the participant CORS stack. Trailing-slash requests to staff paths now 404 on the participant app instead of 307-redirecting (Starlette redirect happens per-app after dispatch) — no test uses trailing slashes; behavior difference is acceptable.
- Honest limit: the AST allowlist walker (`test_gt_session_import_allowlist`, test_process_isolation.py:311-353) catches `import app.db_gt`, `from app.db_gt import …`, `from app import db_gt` and bare `gt_session` name/attribute references, but NOT dynamic imports (`importlib.import_module("app.db_gt")`, `__import__`, `exec`/`eval`) or request-time lazy imports. The subprocess `sys.modules` snapshot is the runtime backstop for startup-time dynamic imports only. Recommend documenting this limit in the test docstring (Wave 5's adversarial pass can add a `sys.modules` tripwire inside `db_gt` itself).

### NOTE-3 — Claims reproduced locally

- `python3 -m pytest tests/test_process_isolation.py -q` → **23 passed** (15.8s, no DB).
- `PGPORT=5499 pytest <no-DB subset>` → **136 passed** (4.96s).
- `CI_PREPARED_DB=1 pytest tests/ --collect-only -q` → **886 collected**, no import errors.
- `py_compile` of all changed app/seed/worker files → clean.
- Route sets: participant 78 / staff 102 / shim 158 signatures; union == shim; 0 privileged paths on the participant app; 0 GT symbols in `db.py`/`Settings`.
- "34 staff-path test files": 36 files reference `/v1/(admin|review|ops|testing)` paths; minus conftest/flow_helpers/test_process_isolation themselves ≈ 33 — claim plausible.

### NOTE-4 — CI (ci.yml)

- `process-isolation` job (ci.yml:270-305): mirrors the shared venv cache (identical key/steps as shards), no DB service, 10-min job timeout, `--timeout=120`; conftest's module-scope manifest bootstrap covers the missing explicit flag-manifest step (it runs `build_marina_challenge.py --flags-only` on demand). Shard guard satisfied: `test_process_isolation.py` appears at ci.yml:303 so the "every test file listed" grep passes.
- `backend-e2e` job unchanged: starts `app.main:app` (shim) and runs `e2e_journey.py` with default single origin — correct against the shim (route-set equality proven above). `Dockerfile:35`, `docker-compose.yml` (api service still gets `DATABASE_URL_GT` + `EVALUATOR_SPLIT=1`), `deploy/systemd/bughunt-api.service:13` still target the combined app — intentional transitional state per WAVE_PLAN Wave 4; consistent with the shim's docstring.

## 4. Required fixes before Wave 1 can be declared done

1. MAJOR-1: decouple the EVALUATOR_SPLIT production gate from the participant/staff factories (shim-only).
2. MAJOR-2: make the composite lifespan actually runnable (staff-only lifespan) or remove it; fix the conftest docstring.
3. MAJOR-3: restore dev-sentinel/dev-credential validation for the GT DSN in the staff/evaluator settings.
4. MINOR-1/2/3: env-pattern narrowness; run_dev/e2e `--staff-base` hint; dev-frontend limitation documented.
5. MINOR-4: stale-doc list above acknowledged in WAVE_LOG (fix scheduled Wave 4/5).

## Files inspected

`backend/app/{main,participant_app,staff_app,http_stack,db,db_gt,config,config_staff,config_evaluator,level_domain}.py`; `backend/app/routers/{workspace,workspace_admin,execution,execution_admin,admin_malpractice,malpractice_events,levels,admin}.py`; `backend/{seed,worker,evaluator_worker,auto_submit}.py` (+ `evaluator.py`, `evaluator_level.py` import hunks); `backend/tests/{conftest,test_process_isolation,test_config,test_gt_isolation,test_storage_sessions,test_scoring,test_admin_challenge_scoring,test_evaluator_handlers,test_review_second_review,test_error_http,test_body_size_limit*,test_workspace_service}.py` (fixtures/imports); `.github/workflows/ci.yml`; `scripts/{run_dev.sh,e2e_journey.py}`; `Dockerfile`, `docker-compose.yml`, `deploy/systemd/bughunt-api.service`, `frontend/vite.config.ts`; docs: SPEC.md, WAVE_PLAN.md, WAVE_LOG.md, STATUS.md, DECISIONS.md, GROUND_TRUTH_ISOLATION.md, SECURITY_ARCHITECTURE.md, DEPLOYMENT_RUNBOOK.md, README.md. Base versions compared via `git show 80c7ddd:<path>` for main.py, db.py, config.py, conftest.py, workspace.py, execution.py, admin_malpractice.py, levels.py.

**Commands run (results):**
- `git diff 80c7ddd..a59f59e --stat` / per-file diffs — reviewed all 45 files.
- AST byte-compare of moved handlers (probe script): workspace 22/22, execution 19/19, malpractice 8/8 identical; module-symbol diff: no old-only symbols, no new logic.
- `python3 -m pytest tests/test_process_isolation.py -q` → 23 passed.
- `PGPORT=5499 python3 -m pytest tests/test_matching.py tests/test_config.py tests/test_argon2_bound.py tests/test_virtual_paths.py tests/test_flag_hygiene.py tests/test_storage_adapter.py tests/test_rate_limit_eviction.py tests/test_evaluator_matching.py tests/test_auth_security_primitives.py -q` → 136 passed.
- `CI_PREPARED_DB=1 python3 -m pytest tests/ --collect-only -q` → 886 collected.
- Probes (fresh interpreters): participant import graph clean; route-set equality (78/102/158); gateway dispatch 80/80 staff-only routes + WS + trailing-slash; composite lifespan → RuntimeError; production-boot contradiction both directions; `validate_participant_startup` with staff modules loaded → 7 violations; FastAPI 0.165 `_IncludedRouter.matches`/`effective_candidates` semantics; `py_compile` all changed files.
