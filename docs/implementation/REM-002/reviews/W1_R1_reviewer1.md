# W1 Review 1 — Security/Architecture (fresh context) — Wave 1, commit `a59f59e`

Reviewer: Code-review agent 1 (Task W1-R1-a). Independent review; no prior review seen.
Scope: `git diff 80c7ddd..a59f59e` (45 files, +4313/−1632) against SPEC.md §4/§5.1/§6/§13 and WAVE_PLAN §8 amendments.
Claim under review: *"The participant API process is now structurally GT-free: no GT env var tolerated, no GT-capable import, no privileged route registration; enforced fail-closed at startup in every environment; existing behavior preserved via participant/staff factories + transitional combined shim."*

**Verdict: NOT SATISFIED — 2 MAJOR findings must be fixed before merge/round 2. The core isolation boundary itself is solid (verified structurally and at runtime); both findings are defects in the enforcement/rollout layer, not leaks.**

---

## What was verified as HOLDING (evidence-backed)

1. **Participant import graph is GT-free, including deferred imports.** Fresh-interpreter probe: importing `app.participant_app` loads 40 `app.*` modules, none forbidden; an AST scan of *all* loaded modules (module-scope AND function-level imports, `ast.walk`) finds 0 import edges to `db_gt`/`config_staff`/`config_evaluator`/`models_gt`/`staff_app`/`main`/`admin*`/`review`/`workspace_admin`/`execution_admin`/`evaluator*`. The only local imports in participant routers are `config`, `feature_flags`, and `subprocess` (levels.py:1016-1605).
2. **Env fail-closed works in non-production**: exact names, lowercase (`database_url_gt` caught via `upper()`), and `*GT*`/`GT_` patterns all refuse startup with name-only messages (config.py:446-452; probes 1-3). It runs in the participant lifespan unconditionally (participant_app.py:84) — no dev bypass.
3. **Route registry**: `union(participant, staff) == combined shim` exactly (158 = 78 + 102 − 22 shared); 0 staff-only paths on the participant app; every one of the 80 staff-only routes is covered by the prefix scan + the explicit cancel tuple; WS routes visible; the lazy-include walker (`effective_candidates`, FastAPI 0.165 `_IncludedRouter`) is real, not vacuous (config.py:455-488; probes).
4. **Router splits are verbatim**: AST-hash comparison baseline↔new per route handler (decorators included): workspace 22/22 identical, execution 19/19, admin_malpractice 8/8 (7 stay + ingest moved), levels 21/21 with only (a) helper renames into `level_domain.py` (bodies byte-identical modulo rename/indent) and (b) the new `env=_build_runner_env()` scrub. `health`/`ops_flags`/`readyz` moved to http_stack.py byte-identical.
5. **`level_domain.py`** touches only app-schema tables (`app.challenge_files`, `app.level_drafts`, `app.submission_artifacts`); flag validation is structural, no GT reads.
6. **`db.py` / `Settings` are GT-free** (field-set test + full read; `health_probe` was already GT-free at baseline). `db_gt.py` has no ambient URL: engine only via explicit `init_gt_engine`, idempotent, first-wins; `gt_session()` raises without init (verified by tests 204-247).
7. **Shared modules carry no GT capability**: `http_stack.py`, `deps.py`, `errors.py`, `audit.py`, `tenancy.py` — no GT imports (module or lazy); the staff-only branches in http_stack (health `?detail=full`, `/v1/ops/flags`) lazy-import app-schema-only code and are simply not registered on the participant app (participant_app.py:109-116).
8. **The transitional shim adds no new bypass**: `EVALUATOR_SPLIT` gate moved verbatim into `validate_production_config` (env read, truthy set `1/true/yes/on` ≈ old pydantic-bool parsing); GT wiring reads the same env var `DATABASE_URL_GT` as baseline's lazy engine did; a production-only warning log was added (main.py:110-133). Compose/Dockerfile/systemd untouched (amendment 3 honored).
9. **conftest composite client is faithful**: dispatch = FULL match against the staff app's actual route table (conftest.py:177-191); verified `_IncludedRouter.matches` delegates to the original router in the installed FastAPI 0.165, so include_router-mounted staff routes do match. Pytest env GT vars popped (conftest.py:61-62); seed via explicit URLs; staff GT via constructor injection.
10. **Hidden-test runner scrub**: `_build_runner_env` = strict allowlist {PATH, LANG, TZ, HOME} replacement env (not a merge), fixed argv, `capture_output`, `timeout` (levels.py:1589-1596, 1662-1668); tested with poisoned env (test_process_isolation.py:280-305). No other participant-reachable subprocess exists: `executors.py` (podman/dev double) and `artifacts._run_git` are invoked only from the worker-side dispatch cycle, not from any participant route.
11. **Tests**: `tests/test_process_isolation.py` 23 passed; documented no-DB subset (STATUS.md list + isolation file) 159 passed. WAVE_LOG claims reproduced.

---

## FINDINGS

### MAJOR-1 — The participant app can NEVER boot in production (EVALUATOR_SPLIT deadlock). Must fix before Wave 4; recommend fixing in this wave.

- **Evidence:** `backend/app/config.py:381-393` — `validate_production_config()` appends a violation when `ENVIRONMENT=production` and `EVALUATOR_SPLIT` is not truthy. `backend/app/participant_app.py:75-79` — the participant lifespan calls `validate_production_config()` first and raises on any violation. `backend/app/config.py:407-414` + `450-452` — `validate_participant_startup` refuses the *presence* of `EVALUATOR_SPLIT` in every environment.
- **Proof (probe, realistic prod config: prod JWT, d1-free-vm profile, prod DB URL, real CORS origin):**
  - `ENVIRONMENT=production`, no `EVALUATOR_SPLIT` → REFUSED: "…complete the evaluator split … or acknowledge it with EVALUATOR_SPLIT=1."
  - `ENVIRONMENT=production`, `EVALUATOR_SPLIT=1` → REFUSED: "forbidden environment variable present: EVALUATOR_SPLIT".
  - Staff app and combined shim boot fine with `EVALUATOR_SPLIT=1`.
- **Why it matters:** the two requirements are mutually exclusive, so `app.participant_app:app` — the surface this whole program exists to make the public origin — is un-deployable in production until code changes. Operationally this *inverts* the incentive: the only production-bootable HTTP surfaces remain the GT-holding combined shim (and the staff app), i.e. the insecure path keeps working while the secure one cannot ship. It also contradicts SPEC §9 ("participant app can boot without [GT variables]" / "Start participant app in a clean environment … assert full app startup") and WAVE_PLAN Wave-4 task 5, which assumes "production participant boot fails on any forbidden env name" (i.e. otherwise boots). The staff app inheriting the legacy acknowledgment gate is semantically odd too (it boots, but the "waiver" is meaningless for it).
- **No test covers it** — nothing boots the participant app with `ENVIRONMENT=production` (test_process_isolation.py:76-80 boots the inherited env; CI runs development).
- **Fix:** parameterize the acknowledgment check, e.g. `validate_production_config(*, evaluator_split_ack_required: bool = True)`; participant lifespan passes `False`; shim (and optionally staff) keep `True`. Add a test: participant app boots in a fully-valid production env with zero GT vars, and still refuses each forbidden var in production.

### MAJOR-2 — The fail-closed route scan is blind to `Mount` (spec §4.3 says "fail closed … if privileged … routes are **mounted**").

- **Evidence:** `backend/app/config.py:470-488` — `_walk` skips any route object without `.methods` and never descends into children: a starlette `Mount` contributes **nothing** to `iter_route_signatures`, and `validate_participant_startup` does not reject `Mount` objects. Probe: `app.mount("/internal", sub)` where `sub` serves `GET /v1/admin/events` → `iter_route_signatures` reports nothing under `/internal`, `validate_participant_startup` returns **no violation**. The shared test `test_participant_router_registry_excludes_privileged_paths` (test_process_isolation.py:116-133) uses the same walker, so it shares the blind spot.
- **Why it matters:** spec §4.3's wording is literally about mounting. `app.mount()` is the standard FastAPI way to attach a sub-application; a future refactor ("mount the staff app / docs app behind a prefix") would silently defeat the runtime guard *and* its test while the frozen import list stays green. Late-added `include_router` calls ARE caught (verified), so Mount is the one realistic registration path that isn't.
- **Fix:** in `iter_route_signatures`, handle `starlette.routing.Mount` explicitly — recurse into `mount.routes` (and record the mount path prefix), or simpler and stricter: make `validate_participant_startup` fail on ANY `Mount` present on the participant app (none is legitimate today).

### MINOR-3 — Env scan misses `GROUND_TRUTH`-style spellings.

- **Evidence:** config.py:450 matches exact names, `"GT" in upper`, or `GT_` prefix. Probe: `GROUND_TRUTH_DB=secret` → participant app **boots**. `GROUND_TRUTH` contains no adjacent "GT".
- **Why it matters:** spec §4.1 forbids GT credentials "or equivalent secret"; a GT DSN under a `GROUND_TRUTH_*`/`TRUTH_DB` name would be tolerated by the scan. Inert today (nothing in the participant graph reads such a name — verified), so this is defense-in-depth, not a live leak.
- **Fix:** add patterns (`GROUND_TRUTH`, `_TRUTH_`, `GTDB`) or document the deliberate naming decision in SPEC/OPERATIONS.

### MINOR-4 — Env scan false-positives on innocent names containing "GT" (availability).

- **Evidence:** probe: `PGTARGETSESSIONATTRS=primary` → startup REFUSED ("forbidden environment variable present: PGTARGETSESSIONATTRS"). Any legit libpq/systemd var containing "GT" as a substring will brick the participant boot with a confusing message.
- **Why it matters:** fail-closed direction, so safe — but it is an operational landmine for the Wave 4 cutover and will cost an incident window. 
- **Fix:** keep the rule but make the error message state the pattern ("name contains 'GT' — if this is an innocent variable, rename it") and document it in OPERATIONS.md.

### MINOR-5 — Runtime module-scan pattern narrower than documented (and than the admin-prefix pattern).

- **Evidence:** config.py:507 pattern-matches only `app.routers.admin*`; `app.evaluator` / `app.evaluator_level` are exact-name only (config.py:419-430). ARCHITECTURE.md ("Startup fail-closed") claims forbidden modules `app.routers.admin*, app.evaluator*`. A future `app/evaluator_extra.py` loaded in the participant process would not be flagged at runtime (the CI AST allowlist, test_process_isolation.py:311-353, would still catch a `db_gt` import).
- **Fix:** add `module_name.startswith("app.evaluator")` to the suffix loop (and align the doc), or weaken the doc claim to the exact list.

### MINOR-6 — conftest composite client: dormant lifespan code + misleading docstring.

- **Evidence:** conftest.py:159-205 `_GatewayDispatch._composite_lifespan` exists "so entering a TestClient on this app behaves like bringing up both backend services", but the `client` fixture (conftest.py:217-225) yields `TestClient(_gateway_app)` **without** entering it, so lifespans never run in the composite path (verified: starlette TestClient runs lifespan only via context-manager entry). If any future test does `with TestClient(client.app)`, the participant lifespan's module check will scan the *shared pytest process* — which imports `app.routers.admin`/`app.evaluator` via `staff_client`/`worker_drain` (order-dependent) — and crash with "privileged module loaded", a confusing failure unrelated to the test.
- **Fix:** drop the composite lifespan (dispatch doesn't need it) or make it enter only the staff lifespan, with a comment explaining why the participant checks are deliberately not run in-process (the module docstring already explains this — the class docstring contradicts it).

### MINOR-7 — CI never exercises the split stack end-to-end.

- **Evidence:** ci.yml backend-e2e job starts `uvicorn app.main:app` (the combined shim) and runs `python scripts/e2e_journey.py` with no `--staff-base` (ci.yml:374-385), so the new "participant base 404s /v1/admin, /v1/review" assertions (e2e_journey.py, only active when `--staff-base != --base`) and the 3-process run_dev.sh layout are never validated in CI. Only the DB-shard tests exercise the split apps (via the composite client simulation).
- **Why it matters:** the production gateway behavior being simulated (staff route table dispatch) is only integration-tested through a test fixture; the real two-process layout is dev-only.
- **Fix:** add a CI step (or extend backend-e2e) that launches participant+staff+worker as in run_dev.sh and runs `e2e_journey.py --staff-base http://127.0.0.1:8101`.

### NOTE-8 — Composite client dispatches wrong-method staff requests to the participant app.

`Match.FULL` only (conftest.py:177-184): `DELETE /v1/admin/events` (path matches, method doesn't → PARTIAL) goes to the participant app → 404, where a prefix-routing production gateway would return the staff app's 405. Both deny; no capability difference. Consider treating path-match+method-mismatch as staff-handled if 405 parity ever matters.

### NOTE-9 — `.env` file GT values bypass the env scan.

pydantic-settings `env_file=".env"` (config.py:35, config_staff.py:29) is invisible to the `os.environ` scan (config.py:448). Inert in the participant process (no Settings field consumes it, `db_gt` never imported, `init_gt_engine` requires an explicit URL) — but a stray `DATABASE_URL_GT` in `backend/.env` silently arms the *staff* process while the participant scan stays green. Document; optionally also scan the dotenv values the loaded settings object saw.

### NOTE-10 — Worker-side children inherit the full process env (pre-existing, unchanged).

`PodmanProfile.run_attempt` (execution/executors.py:292-298) and `artifacts._run_git` (artifacts.py:161-171) spawn without `env=`. Neither is participant-reachable (dispatch cycle runs in the worker; verified no participant route calls `control`/`executors`), and post-split the participant process holds no GT env — but during the transitional period the combined app/worker pass `DATABASE_URL_GT` inside the podman/git child's host-side env (container env itself is minimal by podman defaults). Defense-in-depth for Wave 3: give these children an explicit minimal env like `_build_runner_env`.

### NOTE-11 — Hidden-test runner residuals.

`subprocess.run` inherits stdin and the backend/ cwd (levels.py:1662-1668) — consider `stdin=subprocess.DEVNULL`. Runner `stdout` (last 4000 chars) is returned to the participant (levels.py:1677-1686); the runner is an operator-configured isolated runner per ADR-010/REM-043 — the operator contract should re-state "runner stdout must not embed GT test names/expected values", since it is participant-visible.

### NOTE-12 — Post-startup lazy imports are outside the runtime module check by design.

The sys.modules check runs once at lifespan; a handler-local `from ..db_gt import gt_session` executing after startup would not be caught at runtime. Mitigated by the repo-wide AST allowlist test (test_process_isolation.py:311-353), which catches any `db_gt`/`gt_session` reference outside the allowlist at CI time. Acceptable; keep that test wired into every CI path that builds the backend.

---

## Docs honesty check

WAVE_LOG Wave 1 claims were reproduced: 23 isolation tests pass; no-DB subset 159 passes (their 136 + isolation 23); `union(participant, staff) == combined`; 0 privileged paths; 0 GT symbols in db.py/Settings; conftest changes as described. Two doc/code mismatches found: ARCHITECTURE.md's `app.evaluator*` pattern (MINOR-5) and the conftest class docstring (MINOR-6). The shim/`participant_app` docstrings are accurate about their mechanics; note `main.py`'s "production entrypoints switch to app.participant_app:app … in Wave 4" is currently unachievable because of MAJOR-1.

## Recommended round-1 fixes (ordered)

1. MAJOR-1: parameterize the EVALUATOR_SPLIT acknowledgment; add a production-boot test for the participant app (clean env must BOOT; each forbidden var must REFUSE).
2. MAJOR-2: handle/reject `Mount` in `iter_route_signatures`/`validate_participant_startup` + a regression test that mounts a privileged sub-app and asserts refusal.
3. MINOR-3/4/5: widen env patterns (GROUND_TRUTH), improve the pattern-violation message, add the `app.evaluator*` prefix pattern.
4. MINOR-6/7: fix the conftest docstring/dormant lifespan; add a CI split-stack e2e step.

---

## Files inspected

Full read: `backend/app/participant_app.py`, `config.py`, `db.py`, `db_gt.py`, `http_stack.py` (all 555 lines), `staff_app.py`, `main.py`, `config_staff.py`, `config_evaluator.py`, `level_domain.py`, `worker.py`, `evaluator_worker.py`, `routers/malpractice_events.py`, `routers/levels.py` (runs/hidden-tests sections), `execution/executors.py` (subprocess sections), `tests/conftest.py`, `tests/test_process_isolation.py`.
Diff/baseline-compared against `80c7ddd`: `routers/workspace.py`+`workspace_admin.py`, `routers/execution.py`+`execution_admin.py`, `routers/admin_malpractice.py`+`malpractice_events.py`, `routers/levels.py`, `auto_submit.py`, `evaluator.py`, `evaluator_level.py`, `routers/admin.py`, `seed.py`, `db.py`, `main.py` (health/ops/readyz), `tests/test_config.py`, `tests/test_gt_isolation.py`, `.github/workflows/ci.yml`, `scripts/run_dev.sh`, `scripts/e2e_journey.py`.
Grep/AST sweeps: all `backend/app/**` for `db_gt`/GT/env/subprocess edges (module-scope and deferred); participant graph (40 modules) AST import-edge scan.
Docs: SPEC.md, WAVE_PLAN.md (§8 amendments), WAVE_LOG.md, STATUS.md, ARCHITECTURE.md, DECISIONS.md (amendment references).

## Tests run (no PostgreSQL available, per instructions)

- `python3 -m pytest tests/test_process_isolation.py -q` → **23 passed**
- `python3 -m pytest tests/test_process_isolation.py tests/test_config.py -q` → **53 passed**
- `PGPORT=5499 pytest <STATUS.md no-DB list> tests/test_process_isolation.py -q` → **159 passed**
- Probes (throwaway, under `/home/z/probes/`): participant lifespan matrix (dev clean/GT/lowercase/GROUND_TRUTH_DB/PGTARGET…/prod clean/prod EVALUATOR_SPLIT/staff prod/combined prod); route-set union/partition vs combined; staff-only-route scan-coverage; Mount + late-include attack probes; WS-route visibility; `_IncludedRouter.matches` delegation; participant import-graph + deferred-import AST scan.

**Bottom line:** the structural isolation claim is genuine — no GT credential, module, or route can reach the participant process through any path I could construct or find in the code. The two MAJORs are enforcement defects: the participant app is un-bootable in production (which endangers the whole rollout by keeping the GT-holding shim as the only working production surface), and the route guard cannot see mounted sub-apps. Both are small, localized fixes in `config.py`/`participant_app.py`.
