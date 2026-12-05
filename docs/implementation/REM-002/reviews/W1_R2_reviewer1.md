# W1 Review Round 2 — Reviewer 1 (security/architecture, fresh context) — Wave 1, commits `a59f59e` + `0f36b9a`

- **Task ID:** W1-R2-a. Independent round-2 review; no prior review consulted before forming findings (R1 reports read only afterwards, to cross-check that the fix commit addressed them — see §5).
- **Scope:** `git diff 80c7ddd..0f36b9a` (51 files, +4864/−1661). Governing spec: `docs/implementation/REM-002/SPEC.md` §4 (invariants), §5.1, §6, §13; binding `WAVE_PLAN.md` §8 amendments.
- **Claim under review:** *"The participant API process is structurally GT-free (no GT env var tolerated, no GT-capable import, no privileged route or mounted sub-app, fail-closed startup in every environment, bootable in production); staff app holds GT by design with production DSN validation; combined shim preserves legacy semantics until Wave 4."*

**Verdict: NOT SATISFIED — 3 MAJOR findings.** The core participant-isolation claim **holds and is now genuinely strong** (every structural and runtime probe I ran confirms it, including the round-1 fixes). The three majors are (1) a production fail-closed **regression on the combined shim** — today's real production entrypoint — which also falsifies the "combined shim preserves legacy semantics" clause, (2) a **blind spot in the just-shipped mount-scan fix** (mounts reached through lazy `include_router` containers), and (3) the **GT-DSN validator not wired into the evaluator worker** boot path despite the code's own docstring claiming it. None is a participant GT leak today; all three are enforcement-layer defects that must be fixed before the wave is declared done.

---

## 1. What I verified as HOLDING (evidence-backed)

1. **Participant import graph is GT-free.** Subprocess probe (fresh interpreter, clean env): importing `app.participant_app` + `create_participant_app()` loads none of `FORBIDDEN_PARTICIPANT_MODULES` and no `app.routers.admin*` / `app.evaluator*` prefixed module (`config.py:466-477, 588-601`); the participant routers' own imports (`routers/*.py` import blocks) reference only app-schema modules (`db`, `level_domain`, `jobs`, `audit`, `security`, `tenancy`, `execution` package = app-schema only, `feature_flags`). The repo-wide AST allowlist test (`test_process_isolation.py:311-353`) pins `db_gt`/`gt_session` references to 10 allowlisted files.
2. **No GT env var tolerated — matcher sound on 20 probed edge cases** (probe p1): exact names (`DATABASE_URL_GT`, `DATABASE_URL_ADMIN`, `EVALUATOR_SPLIT`, `GT_*_PASSWORD`), lowercase `gt_url`, `GT`, `GT__URL`, `A_GT_B`, `MY_GT_FLAG`, `SECRET_FOR_GT`, `GROUND_TRUTH_DB`, `my_ground_truth`, trailing-space `DATABASE_URL_GT ` → all flagged; innocents `PGTARGETSESSIONATTRS`, `TARGET`, `PGTZ`, `LANG`, `JWT_SECRET`, `DATABASE_URL_APP` → not flagged (`config.py:493-509`). `XGT`/`GTURL`/`G_T` are (deliberately, per the fix's false-positive rationale) not flagged — see NOTE-1.
3. **Fail-closed in every environment, bootable in production** (probe p2, subprocesses): participant boots in a fully valid production config (prod JWT, `d1-free-vm`, prod app DSN, deployed origin, zero GT vars) — PASS; participant + `EVALUATOR_SPLIT=1` in production → REFUSED; participant in *dev* + `GROUND_TRUTH_DB` → REFUSED (`participant_app.py:84-90` runs `validate_participant_startup` unconditionally; W1-R1 MAJOR-1 deadlock is gone).
4. **No privileged route, no top-level mount.** Real participant app: 78 route signatures (WS `/workspaces/{workspace_id}/notify` included), 0 mounts, 0 `FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES` hits, 0 `FORBIDDEN_PARTICIPANT_ROUTES` hits, `validate_participant_startup(pa.app)` → [] (probe p7). The lazy-include walker resolves FastAPI 0.165 `_IncludedRouter` containers for real: 18 top-level route objects → 78 signatures, 11 lazy containers resolved (not vacuous). Direct `app.mount()` of a FastAPI sub-app, a bare `APIRouter`, an opaque ASGI callable, and **nested mounts** are all detected as mount violations and their composed paths reported (probe p3).
5. **EVALUATOR_SPLIT scoping is airtight.** `validate_combined_app_production_config` is called from exactly one place — `main.py:111` (the shim); participant (`participant_app.py:75`) and staff (`staff_app.py:94,127`) call `validate_production_config` (no acknowledgment); the participant additionally rejects the variable's presence. Pinned by `test_process_isolation.py:445-461` and `test_config.py:171-197`. Staff prod boot (valid GT DSN, no `EVALUATOR_SPLIT`) → PASS; staff prod boot with dev GT DSN → REFUSED (probe p2).
6. **`db.py` GT-free; `db_gt.py` opt-in only.** `db.py` has no GT symbol; `db_gt.gt_session()`/`get_gt_engine()` raise `RuntimeError` without explicit `init_gt_engine` (`db_gt.py:59-84`); init is first-wins idempotent (test `test_gt_engine_init_is_idempotent_per_process`).
7. **No runtime route mutation exists**: `include_router` only inside the three factories; no `add_api_route`/`add_route`/`mount` anywhere in `backend/app` (grep). The startup snapshot therefore covers every route that can exist today.
8. **Combined-shim routing semantics preserved**: `union(participant, staff) == shim` route signatures (78 + 102 − 22 shared = 158, probe p7; pinned by `test_composite_apps_cover_the_combined_shim_routes`). Shim keeps `/health?detail=full`, `/v1/ops/flags`, `/readyz`, `/` (`main.py:153-156`).
9. **Tests are substantive, not vacuous**: subprocess exit-code assertions with canary values + name-only leak assertions (`test_process_isolation.py:186-198`), anti-vacuity `assert signatures` (line 126), 404-by-construction staff-path assertions (lines 136-152), env-scrub contract for the hidden-test runner (lines 280-305). 29 + 30 = **59 passed** locally; no-DB subset **136 passed**; the fix commit's claimed counts reproduce.
10. **Deployment/CI wiring for the split is dev-real**: `run_dev.sh:43-56` launches participant (GT vars `env -u`-stripped), staff :8101, worker, and prints the `--staff-base` e2e command; `e2e_journey.py` gained `--staff-base` with participant-base 404 assertions; CI `process-isolation` job runs the isolation file with no DB service (`ci.yml:275-303`).
11. **Round-1 fixes landed as claimed**: MAJOR-1 (EVALUATOR_SPLIT moved to shim-only gate + participant production-boot regression test), MAJOR-2a (mount recursion + regression test — but see my MAJOR-2), MAJOR-2b (composite lifespan runs staff-only, `conftest.py:194-209`), MAJOR-3 (GT DSN validator + staff wiring + regression test — but see my MAJOR-1/MAJOR-3), minors (token-boundary matcher, `app.evaluator*` prefix, vite proxy, run_dev hint, honest evaluator_worker docstring, surgical doc fixes in `GROUND_TRUTH_ISOLATION.md`/`SECURITY_ARCHITECTURE.md` — all verified present and accurate).

---

## 2. FINDINGS

### MAJOR-1 — Production dev-GT-DSN sentinel check silently dropped from the combined shim (today's production entrypoint); violates binding amendment 3 and falsifies the "shim preserves legacy semantics" claim

- **Evidence (current):** `main.py:111` gates the shim with `validate_combined_app_production_config()`, which is `validate_production_config()` + the `EVALUATOR_SPLIT` acknowledgment (`config.py:397-418`) — and `validate_production_config` now checks **only** `database_url_app` (`_DEV_DB_URL_FIELDS = ("database_url_app",)`, `config.py:323`). The shim then initializes the GT engine from the environment **without any DSN validation**: `main.py:130-133` → `staff_app.init_staff_gt_engine` (`staff_app.py:67-84`, no validation) → `db_gt.init_gt_engine`. `validate_gt_dsn_for_production` (`config.py:421-441`) is called only from the two staff lifespans (`staff_app.py:102,133`).
- **Evidence (base, `git show 80c7ddd`):** base `_DEV_ONLY_SENTINELS` included `database_url_gt` (base `config.py:320`) and `_DEV_DB_URL_FIELDS = ("database_url_app", "database_url_gt")` (base `config.py:331`), and base `main.py:298` called `validate_production_config()` in the lifespan — so a production boot of the combined app with the dev GT URL or `gt_admin_dev` credential on any host was **refused** at base.
- **Probe (p6, executed):** `ENVIRONMENT=production` + valid prod config + `EVALUATOR_SPLIT=1` + `DATABASE_URL_GT=postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt` → the shim **boots** (`SHIM-BOOTED-WITH-DEV-GT-DSN-IN-PRODUCTION`). At base this exact boot raised.
- **Why it matters:** `Dockerfile:35`, `deploy/systemd/bughunt-api.service:13` and the compose `api` service still run `app.main:app` with `DATABASE_URL_GT: postgresql+psycopg://gt_admin:${GT_ADMIN_PASSWORD:-gt_admin_dev}@...` (`docker-compose.yml:81`). The compose comment (lines 77-80) still promises *"with the dev defaults left in place any production boot is refused by validate_production_config (the dev role password is a refusal trigger), so a forgotten override fails closed"* — now **false for the GT credential**: a forgotten `GT_ADMIN_PASSWORD` in production boots silently on `gt_admin_dev`. This is (a) a regression of exactly the fail-closed control W1-R1-b MAJOR-3 was about, on the *deployed* entrypoint, and (b) a violation of binding `WAVE_PLAN.md` §8 amendment 3: *"The shim must not introduce new production behavior either way."*
- **Fix (one line + test):** in `main.py`'s lifespan, run `validate_gt_dsn_for_production(get_staff_settings().database_url_gt, process_name="combined-shim")` before `init_staff_gt_engine` and raise on violations (or validate inside `init_staff_gt_engine`). Add a regression test: shim production boot with the dev GT DSN must refuse.

### MAJOR-2 — Mount-scan fix is incomplete: a Mount reached through a lazy `include_router` container is invisible to `iter_app_mounts`, and its paths lose the include prefix in `iter_route_signatures` — the fail-closed route check can be fully evaded via the participant app's own registration mechanism

- **Evidence:** `iter_app_mounts` (`config.py:556-576`) handles `effective_candidates` by walking the resolved candidates but never unwraps `original_route`, so a `Mount` inside an `_IncludedRouter` (its `_EffectiveRouteContext` wrapper has neither `.routes` nor a mount `.path`) is never flagged. `iter_route_signatures` (`config.py:512-553`) does reach the Mount via `original_route` but composes the **Mount's own path without the include prefix** — the served path differs from the scanned path.
- **Probe (p4/p5, executed on FastAPI 0.165.0):**
  - `rr = APIRouter(); rr.mount("/admin", admin.router); outer.include_router(rr, prefix="/v1")` → `iter_app_mounts(outer)` = **[]**, and the scanned admin paths are `/admin/admin/events` (no `/v1`), so `any(path.startswith("/v1/admin"))` is **False** — the prefix check is evadable while the app actually serves `/v1/admin/...` (verified: `GET /v1/admin/admin/...` routes; the mount IS live at the `/v1`-prefixed path, confirmed via a mounted sub-app returning 200 at `/v1/internal/...`).
  - Worst case (p5): `rr.mount("/gt-leak", opaque_asgi_app); outer.include_router(rr, prefix="/v1")` → `validate_participant_startup` returns **zero violations in a clean process**, `iter_app_mounts` = [], no `/v1/`-prefixed signatures — while `GET /v1/gt-leak` → **200** serving the opaque app's payload. This variant also evades the compensating `test_composite_apps_cover_the_combined_shim_routes` (an opaque mount adds no signatures, so nothing is "extra").
- **Why it matters:** SPEC §4.3 requires fail-closed startup "if privileged admin/GT routes are **mounted**". `include_router` is the *only* registration mechanism the participant app uses (`participant_app.py:110-111`), so "a mount smuggled inside any included router" is the realistic drift path for this guard, not the top-level `app.mount()` the regression test covers (`test_process_isolation.py:463-478` mounts directly on the app — that case works, the include case is untested and broken). Not a BLOCKER: no current code mounts anything (`grep` clean), the frozen `PARTICIPANT_ROUTERS` list and AST allowlist are additional layers, and exploitation requires a code change.
- **Fix:** in both walkers, unwrap `effective_candidates()` contexts via `original_route` before the mount test, and compose the include prefix into mount paths (or — simpler and stricter — treat *any* route object that is not `APIRoute`/`WebSocketRoute`/known-container as a violation, which also closes MINOR-2). Add regression tests: privileged sub-app mounted (a) inside an included router at `/admin`, (b) as an opaque ASGI app inside an included router — both must produce violations.

### MAJOR-3 — `validate_gt_dsn_for_production` is not wired into the evaluator worker boot path, contradicting its own docstring and the W1-R1-b MAJOR-3 fix recommendation ("staff/**evaluator** settings")

- **Evidence:** `worker.py:232-243` — `worker.main()` (the real evaluator entry; `evaluator_worker.py:19-22` is its alias and the documented evaluator entrypoint) reads `get_evaluator_settings().database_url_gt`, fails fast when empty, and calls `init_gt_engine(gt_url, "bughunt-evaluator")` — **no `validate_gt_dsn_for_production`, no `validate_production_config` anywhere in `worker.py`**. Yet `validate_gt_dsn_for_production`'s docstring says the check exists *"so the staff/evaluator processes keep refusing production boots on the dev-only GT credential"* (`config.py:424-429`), and the fix commit's own message says the check was "restored **for the isolated processes**".
- **Probe (executed):** production env + `DATABASE_URL_GT=postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt` → `worker.get_evaluator_settings().database_url_gt` is the dev sentinel; `validate_gt_dsn_for_production(gt_url, "evaluator")` **would flag it**, but `'validate_gt_dsn_for_production' in open('worker.py').read()` → **False**.
- **Severity calibration (honest):** not a regression — the base worker had no production validation either, and post-Wave-1 the worker at least refuses to boot with *no* URL (fail-fast, `worker.py:238-242`). Practical exploitability is low (a dev DSN cannot authenticate to a real production DB; jobs would fail loudly). Rated MAJOR because the evaluator is the process this program exists to constrain with a read-only GT identity, SPEC §13 requires production fail-closed for the split processes, Wave 3 builds the real evaluator on exactly this wiring, and the code's own documentation asserts coverage it does not have.
- **Fix:** in `worker.main()`, before `init_gt_engine`: `violations = validate_gt_dsn_for_production(gt_url, process_name="evaluator"); if violations: raise SystemExit(...)`. Add a no-DB regression test (constructor/monkeypatched settings, production env) mirroring `test_staff_app_refuses_dev_gt_credential_in_production`.

### MINOR-1 — vite dev proxy misses the staff-only `/v1/execution` family (staff route 404s in dev)

`frontend/vite.config.ts:11-15` proxies `/v1/admin`, `/v1/review`, `/v1/ops`, `/v1/testing` to :8101, but `POST /v1/execution/jobs/{job_id}/cancel` (`execution_admin.py:70`) is a **staff-only** route (it is literally in `FORBIDDEN_PARTICIPANT_ROUTES`, `config.py:487-490`) whose family stays on the participant proxy → 404 from the admin console in the run_dev.sh split stack. Dev-only; same class as W1-R1-b MINOR-3 but a concrete unlisted route. Fix: add `/v1/execution/jobs` (or route cancel under `/v1/admin/execution/...`) to `staffProxy`, or list the exception in the vite comment.

### MINOR-2 — Route scan blind to `Host` routes and bare `Router` objects appended to `app.router.routes`

Probe (p3): appending `Host(host="evil.example", app=staff_subapp)` or a bare `starlette.routing.Router` with privileged routes to `app.router.routes` yields **zero violations** and is invisible to both walkers (`Host`/`Router` have `.routes` but no `.path`; `iter_route_signatures` `continue`s on `path is None`, `config.py:536-537`; `iter_app_mounts` requires `.path`, `config.py:571`). No code path does this today (grep clean) and it requires deliberate manipulation — hardening gap in the same class as MAJOR-2. Fix: strict route-type allowlist (reject anything that is not `APIRoute`/`WebSocketRoute`/handled container), which closes this and simplifies MAJOR-2's fix.

### MINOR-3 — Production-boot regression test inherits a GT-token-dirty environment

`test_process_isolation.py:433-441` builds the subprocess env by scrubbing only `FORBIDDEN_PARTICIPANT_ENV_EXACT`, unlike `_subprocess_env()` (line 54) which also strips `"GT" not in k.upper()` / `GT_` prefixes. A developer shell exporting e.g. `GROUND_TRUTH_DB` or `MY_GT_FLAG` makes `test_participant_app_boots_in_production_config` fail with a confusing participant-startup traceback instead of the intended assertion. Test-robustness only. Fix: reuse `_subprocess_env()` + the production overrides.

### NOTE-1 — Env-matcher comment overstates the rule

`config.py:451-453` says exact names "*plus any future GT-flavored spelling (`*GT*` case-insensitive / `GT_` prefix)*"; the implementation is token-boundary matching, which deliberately does **not** flag `XGT`, `GTURL`, `G_T` (probe p1). Behavior is the right trade-off; the comment should describe token semantics so a future maintainer doesn't "fix" it into either direction blind.

### NOTE-2 — Startup checks are a snapshot (known, accepted)

Post-startup lazy imports (request-time `from app.db_gt import ...`) and post-startup route additions are outside the runtime checks by design; the CI AST allowlist covers static imports only (same limit as W1-R1-a NOTE-12). Keep the allowlist wired into every CI path that builds the backend; a `sys.modules` tripwire inside `db_gt` remains a good Wave 5 hardening.

### NOTE-3 — Duplicated staff lifespan bodies (drift risk when MAJOR-1/3 fixes land)

`staff_app.py:87-117` (module `lifespan`) and `staff_app.py:125-156` (`create_staff_app`'s inner `staff_lifespan`) are near-identical copies of the same validation+init sequence. Only one runs per instance (no double-validation), but the MAJOR-1/MAJOR-3 fixes will touch this logic — extract a shared helper first or the copies will diverge.

### NOTE-4 — `.env`-file GT values bypass the env scan (inert; unchanged from R1 NOTE-9)

pydantic `env_file=".env"` (`config.py:36`, `config_staff.py:29`) is invisible to the `os.environ` scan. Inert for the participant process (no Settings field consumes a GT URL; `db_gt` requires explicit init), but a stray `DATABASE_URL_GT` in `backend/.env` silently arms the staff process while participant checks stay green.

### NOTE-5 — Production posture is unchanged-to-weakened until Wave 4 (with MAJOR-1 it is strictly weakened)

Production entrypoints are still the combined shim (`Dockerfile:35`, systemd `bughunt-api.service:13`, compose `api`) with `DATABASE_URL_GT` + `EVALUATOR_SPLIT=1`. That is the documented transitional state (amendment 3), but combined with MAJOR-1 the net production effect of Wave 1 so far is a *removed* control on the deployed path; the participant entrypoint exists and is bootable in production (verified) but nothing deploys it yet. Wave 4 remains the payoff point.

---

## 3. Claim-by-claim verdict

| Claim component | Verdict | Evidence |
|---|---|---|
| No GT env var tolerated | **TRUE** | `config.py:493-509` + probe p1 (20 cases); dev+`GROUND_TRUTH_DB` refuses |
| No GT-capable import | **TRUE** | probes p1/p7; AST allowlist test; import-block review of all 11 participant routers |
| No privileged route | **TRUE** | 78 sigs, 0 hits (probe p7); 404-by-construction test |
| No mounted sub-app | **TRUE for the shipped app / FALSE for the guard** | 0 mounts today; but MAJOR-2: the guard is blind to mounts inside lazy includes (evades with zero violations) |
| Fail-closed startup in every environment | **TRUE** | `participant_app.py:84-90` unconditional; probes p2 |
| Bootable in production | **TRUE** | probe p2 (subprocess, valid prod config); regression test lines 398-442 |
| Staff app holds GT by design with production DSN validation | **TRUE** | `staff_app.py:102-106,133-140`; dev DSN refused in production (probe p2) |
| Combined shim preserves legacy semantics until Wave 4 | **FALSE (partial)** | Routing semantics preserved (158-route equality), EVALUATOR_SPLIT gate preserved — but the production dev-GT-DSN sentinel check was dropped (MAJOR-1), violating amendment 3's "no new production behavior either way" and the compose file's own fail-closed comment |

## 4. Docs honesty check

- The fix commit's message is accurate about what it wired ("wired into both staff app lifespans") but its phrase "restored for the isolated processes" reads as covering the evaluator too — it does not (MAJOR-3).
- `config.py:424-429` docstring ("staff/evaluator processes keep refusing production boots") is **false** for the evaluator until MAJOR-3 is fixed.
- `docker-compose.yml:77-80` fail-closed comment is **false** for the GT credential until MAJOR-1 is fixed.
- `GROUND_TRUTH_ISOLATION.md` / `SECURITY_ARCHITECTURE.md` surgical corrections are accurate and honestly scoped ("full rewrite in Wave 5").
- `WAVE_LOG.md` round-1 fix record matches the code (all six round-1 items landed); its "Review cycles: pending" is now stale but that is bookkeeping.

## 5. Cross-check against round-1 findings (read after forming my own)

All three R1 MAJORs were addressed in substance (verified in §1.11). My MAJOR-2 is the *residual* of R1-a MAJOR-2 (the fix closed top-level mounts, not include-path mounts); my MAJOR-1/MAJOR-3 are the *residual* of R1-b MAJOR-3 (the fix covered the staff lifespans, not the shim's own boot path or the evaluator worker). No R1 minor was left unaddressed except those explicitly deferred (docs rewrites → Wave 5, worker child-env hardening → Wave 3).

## 6. Required fixes before Wave 1 round 2 can pass

1. **MAJOR-1:** validate the GT DSN on the shim's production boot path (one line in `main.py` lifespan or inside `init_staff_gt_engine`) + regression test.
2. **MAJOR-2:** fix both walkers for mounts inside lazy includes (unwrap `original_route`; compose the include prefix) or switch to a strict route-type allowlist; regression tests for the include-path and opaque-ASGI variants.
3. **MAJOR-3:** call `validate_gt_dsn_for_production` in `worker.main()` + regression test; correct the `config.py` docstring.
4. MINOR-1/2/3 and NOTE-1 as convenient (MINOR-2 folds into the MAJOR-2 fix).

---

## Files inspected

Full read (current tree): `backend/app/config.py` (609 lines), `participant_app.py`, `staff_app.py`, `db.py`, `db_gt.py`, `main.py`, `http_stack.py` (555 lines), `config_staff.py`, `config_evaluator.py`, `worker.py`, `evaluator_worker.py`, `tests/test_process_isolation.py` (542 lines), `tests/test_config.py`, `tests/conftest.py`; import blocks of all 11 participant routers + `execution/` package + `jobs.py`, `level_domain.py`, `testing_faults.py`; `frontend/vite.config.ts`, `scripts/run_dev.sh`, `scripts/e2e_journey.py` (staff-base wiring), `docker-compose.yml` (api/worker env blocks), `Dockerfile`, `deploy/systemd/bughunt-api.service`, `.github/workflows/ci.yml` (process-isolation + e2e jobs), `docs/implementation/REM-002/{SPEC,WAVE_PLAN §8,STATUS,WAVE_LOG,DECISIONS}.md`, `docs/GROUND_TRUTH_ISOLATION.md` + `docs/SECURITY_ARCHITECTURE.md` (wave diffs), `reviews/W1_R1_reviewer{1,2}.md` (post-hoc cross-check). Base comparison via `git show 80c7ddd:<path>`: `config.py` (sentinels/fields), `main.py` (lifespan), `worker.py` (main), `tests/test_gt_isolation.py`.

## Tests and probes run (no PostgreSQL/docker/pip, per instructions)

- `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py -q` → **59 passed** (17.4s).
- No-DB subset per STATUS.md:33 (`test_matching test_config test_argon2_bound test_virtual_paths test_flag_hygiene test_storage_adapter test_rate_limit_eviction test_evaluator_matching test_auth_security_primitives`, `PGPORT=5499`) → **136 passed**.
- Probes (under `/home/z/probes/`):
  - `p1_env_matcher.py` — 20-case forbidden-env token-boundary matrix.
  - `p2_prod_boot.py` — subprocess production boots: participant (clean / +EVALUATOR_SPLIT), staff (valid DSN / no DSN / dev DSN), participant dev + `GROUND_TRUTH_DB`.
  - `p3_route_scan.py` — participant app signature/mount reality check; direct/nested/router/opaque mounts; mount-inside-included-router; `Host` and bare-`Router` append blind spots.
  - `p4_debug_lazy_mount.py` — FastAPI 0.165 lazy-include internals: served path (`/v1/internal/...` → 200) vs scanned path (`/internal/...`, no prefix); `iter_app_mounts` = [].
  - `p5_bypass_proof.py` — full bypass proof: privileged router mounted inside an included router (scan clean, route live) and opaque-ASGI mount (`GET /v1/gt-leak` → 200 with zero violations).
  - `p6_shim_gt_regression.py` (+ follow-up) — shim production boot with dev GT DSN (BOOTS = regression); worker would-be-flagged-but-never-called check.
  - `p7_final_assertions.py` — consolidated participant/staff/shim route-set assertions (78/102/158, union equality, 0 violations).
