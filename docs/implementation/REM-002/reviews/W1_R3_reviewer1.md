# W1 Review Round 3 — Reviewer 1 (security verification, fresh context) — fix commit `0682ceb`

- **Task ID:** W1-R3-a. Sole job: verify the 3 MAJOR findings from round 2 (W1-R2-a) are genuinely closed by `0682ceb`, confirm the fix commit introduced nothing new, and issue a verdict.
- **Scope:** Wave 1 = `a59f59e`, `0f36b9a`, `0682ceb` on `fix/rem-002-process-isolation` (base `80c7ddd`). Fix commit under review: `0682ceb` (9 files: `backend/app/config.py`, `backend/app/staff_app.py`, `backend/worker.py`, `backend/tests/test_process_isolation.py`, `frontend/vite.config.ts`, 4 docs).
- **Method:** code read with file:line evidence + 16 fresh subprocess/in-process probes under `/home/z/probes/` (no PostgreSQL, no docker, no pip, no code modification, no git operations beyond read-only `show`/`log`). FastAPI **0.165.0** (the lazy-`include_router` version the blind spot was found on).

---

## MAJOR-1 — Shim lost the production dev-GT-DSN sentinel → **CLOSED**

**Fix as claimed:** validation moved INSIDE `init_staff_gt_engine` so every GT-holding boot path goes through it.

**Code evidence:**
- `backend/app/staff_app.py:67-97` — `init_staff_gt_engine()` now runs `validate_gt_dsn_for_production(url, process_name=application_name)` at :89 and raises `RuntimeError("Refusing to start with an insecure GT configuration: …")` at :93-95 **before** `init_gt_engine` (:96). No early return bypasses it: the only early exit (:87-88, empty URL) is the "no GT access" case.
- `backend/app/main.py:130-133` — the shim lifespan initializes the GT engine **only** via `from .staff_app import init_staff_gt_engine` + `init_staff_gt_engine(application_name="bughunt-api")`, i.e. through the validating helper. No other GT wiring exists in `main.py`.
- `backend/app/config.py:421-441` — `validate_gt_dsn_for_production` checks both the exact dev sentinel (`_DEV_ONLY_GT_URL_SENTINEL`, :326, :434) and the `gt_admin_dev` role password on **any** host/port (:436-440, `_DEV_DB_ROLE_PASSWORDS` :322), production-only (:432-433).

**Probe (executed, `/home/z/probes/w1r3_major1_shim.py`, full `app.main` lifespan via `TestClient` in fresh subprocesses, valid production config: `ENVIRONMENT=production`, `PROFILE=d1-free-vm`, prod JWT/app-DSN/origin):**

| case | result |
|---|---|
| dev GT sentinel (127.0.0.1:5434) + `EVALUATOR_SPLIT=1` | **REFUSED** — `RuntimeError: … insecure GT configuration: bughunt-api: database_url_gt is still the dev-only default…` raised from `main.py:132` → `staff_app.py:93` (exactly the R2 probe that previously **BOOTED**) |
| dev credential on another host (`gt_admin_dev@postgres:5432`, the docker-compose shape) + ack | **REFUSED** (dev role password check) |
| real production GT DSN + ack | **BOOTS** (`SHIM-BOOTED`; `gt engine initialized … application_name=bughunt-api`), no config/GT refusal — engines are lazy so no DB contact needed |
| real GT DSN, **no** ack | refused by the shim's own `EVALUATOR_SPLIT` gate (`main.py:111`, `config.py:397-418`) — legacy semantics preserved (binding amendment 3 intact) |

**Regression test:** `test_combined_shim_refuses_dev_gt_credential_in_production` (`test_process_isolation.py:501-523`) drives the real helper under a production-monkeypatched settings object and asserts `RuntimeError("…insecure GT configuration")`; passes. Not vacuous (removing the :89-95 block fails it), and my subprocess probe additionally exercises the **full shim lifespan chain**, closing the gap between unit pin and entrypoint.

**Verdict: CLOSED.** Both the staff app and the combined shim refuse production boots on the dev-only GT credential; the pre-split sentinel semantics are restored on the deployed entrypoint.

---

## MAJOR-2 — Mount-inside-include_router blind spot → **CLOSED**

**Fix as claimed:** `iter_nonstandard_route_objects` strict type-allowlist replacing `iter_app_mounts`.

**Code evidence:**
- `backend/app/config.py:561-596` — `iter_nonstandard_route_objects` unwraps lazy include containers (`effective_candidates`, :581-584) **and** `original_route` wrappers (:585-587), then allows **only** `starlette.routing.Route`, `fastapi.routing.APIRoute`, `starlette.routing.WebSocketRoute` (:576). Anything else — `Mount` (top-level or nested inside an included router), `Host`, bare `Router`, opaque ASGI callable — is reported by type + path (:588-590) and recursed into (:591-593). Fail-closed by construction: unknown future wrapper types are flagged, never silently skipped.
- Wired into `validate_participant_startup` at `config.py:622-623` ("non-standard route object on participant app…"), which the participant lifespan runs in **every** environment.
- No stale references: `iter_app_mounts` survives only in the archived R2 review docs / WAVE_LOG history (grep clean in code).

**Probe (executed, `/home/z/probes/w1r3_major2_mount.py`, FastAPI 0.165.0):**

| case | result |
|---|---|
| **R2 worst case**: opaque ASGI callable mounted at `/gt-leak` inside an `APIRouter`, included with `prefix="/v1"` | flagged: `non-standard route object … Mount(/gt-leak)`. The vector is REAL, not a strawman — `GET /v1/gt-leak` → **200 "LEAKED"** through `TestClient(outer)`, so the detection is load-bearing, and the smuggled route is simultaneously invisible to `iter_route_signatures` (no signatures) — the type check is the only layer that catches it, and it does |
| FastAPI sub-app with `/admin/events` mounted inside an included router | flagged: `Mount(/gt-leak)` |
| real privileged `app.routers.admin` mounted inside an included router (R2 probe p4 shape) | flagged |
| `Host(host="evil.example", app=sub)` appended to `app.router.routes` (R2 MINOR-2) | flagged: `Host(<no path>)` |
| bare `starlette.routing.Router()` appended (R2 MINOR-2) | flagged: `Router(<no path>)` |
| **real participant app** (`app.participant_app.app`) | **zero anomalies**; 78 route signatures resolved (anti-vacuity: the walker is not returning empty) |
| real staff app + combined shim | **zero anomalies** both (no false-positive regression on the real apps, WS route included) |

**Regression tests (`test_process_isolation.py:463-498`):** case (a) direct mount, case (b) **mount inside an included router** (`smuggler.mount("/gt-leak", admin.router)` + `include_router(prefix="/v1")`), case (c) bare Router, plus the real-participant-app zero-anomaly assertion — all present, all pass. Substantive, not vacuous: my probe reproduces case (b) and additionally proves the smuggled surface is served, so the assertions guard a real evasion path.

**Residual (NOTE, not a finding):** `iter_route_signatures` (`config.py:517-558`) still composes mount sub-paths **without** the include prefix (probe `/home/z/probes/w1r3_prefix_check.py`: scanned `/admin/admin/events` while served path is `/v1/admin/admin/events`) — the second half of R2's evidence. This is now inert: any `Mount` is blanket-flagged by the type allowlist regardless of path composition, so the prefix checks no longer need to see through mounts. Cosmetic imprecision only; no evasion path remains.

**Verdict: CLOSED.**

---

## MAJOR-3 — Evaluator worker never validates its GT DSN → **CLOSED**

**Code evidence:**
- `backend/worker.py:238-250` — `main()` reads `get_evaluator_settings().database_url_gt`, fails fast when empty (:239-243), then **`validate_gt_dsn_for_production(gt_url, process_name="bughunt-evaluator")` at :247** with `raise SystemExit("Refusing to start the evaluator worker with an insecure GT configuration: …")` at :248-249 — strictly **before** `init_gt_engine(gt_url, "bughunt-evaluator")` at :250. Import at :35. The documented evaluator entrypoint `evaluator_worker.py:19-22` is a thin alias of `worker.main`, so the check covers both spellings.
- Message content is names-only (no credential values echoed) — consistent with the leak-hygiene rule.

**Probe (executed, `/home/z/probes/w1r3_major3_worker.py`, fresh subprocesses, `init_gt_engine` replaced by a spy):**

| case | result |
|---|---|
| production + dev sentinel DSN | `SystemExit: Refusing to start the evaluator worker with an insecure GT configuration: bughunt-evaluator: …`; **`INIT_CALLS: []`** — refusal provably happens before any engine init / loop / DB work |
| production + `gt_admin_dev` on another host | refused (role-password check) |
| production + no GT URL | pre-existing fail-fast preserved ("DATABASE_URL_GT is not configured…") |
| development + dev sentinel DSN | validation is a no-op; `init_gt_engine` called with label `bughunt-evaluator`; only subsequent failure is the expected DB unavailability (host doesn't resolve), not a config refusal |

**Regression test:** `test_evaluator_worker_validates_gt_dsn` (`test_process_isolation.py:526-540`) monkeypatches `worker.get_evaluator_settings` with the dev DSN under production and asserts `SystemExit("…insecure GT configuration")`; passes. Not vacuous — with the :247-249 block removed, `main()` proceeds into the job loop and the test cannot pass (it would hang on the DB-less loop, i.e. fail in CI). (Nano-note: the failure mode for a future regression is a hang/timeout rather than a clean assertion; my subprocess probe complements it with the `INIT_CALLS: []` ordering proof.)

**Verdict: CLOSED.**

---

## Also-checked items

1. **staff_app.py consolidation — no behavioral hole.** The dead module-level `lifespan` (unused: the module `app = create_staff_app()` at `staff_app.py:148` runs the factory's internal `staff_lifespan`, and nothing imported the module-level one — grep clean) and the duplicated inline validation blocks were removed; the single validating helper serves both lifespans and the shim. Probes (`/home/z/probes/w1r3_staffapp.py`, `w1r3_staffapp_inject.py`):
   - module-level staff app, dev, **no GT URL** → boots, logs "no GT URL configured…", GT routes fail at call time (documented guard) — no regression;
   - module-level staff app, production, **env** dev GT DSN → refused by `init_staff_gt_engine` via the internal lifespan (`staff_app.py:113` → `:93`);
   - production, real GT DSN → boots with `gt engine initialized … bughunt-staff-api`;
   - production, dev **app-DB** credential → still refused by `validate_production_config` inside the internal lifespan (`staff_app.py:107-111`) — the shared production gate was not lost in the consolidation;
   - production, **constructor-injected** dev GT DSN (`create_staff_app(StaffSettings(database_url_gt=…dev…))`) → refused inside the helper (the removed inline block's coverage is preserved; empty-string injection still means "no GT" via `staff_app.py:86-88`).
2. **Test run:** `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py -q` → **61 passed** (31 + 30 collected; matches the commit message). Includes all five new/updated regression tests.
3. **Nothing new introduced by `0682ceb`** (full diff read):
   - `config.py`: `is_forbidden_participant_env` extraction is a pure refactor (identical token-boundary logic, diff-verified; `test_forbidden_env_scan_uses_token_boundaries` passes); `iter_nonstandard_route_objects` is the MAJOR-2 fix; no other logic touched.
   - `worker.py`: +6 lines, exactly the MAJOR-3 fix.
   - `vite.config.ts:15-17` (R2 MINOR-1): regex key `'^/v1/execution/jobs/[^/]+/cancel$'` matches the concrete staff-only route (`execution_admin.py:70`, `POST /v1/execution/jobs/{job_id}/cancel`, organizer-only); spread order puts it before the `/v1` catch-all (`vite.config.ts:29`, documented "Order matters") — correct per Vite's `^`-key regex semantics. Static verification only (no npm run).
   - tests: env scrub unified on the public predicate (`test_process_isolation.py:49-59`) — closes R2 MINOR-3 (no drift between test scrubbing and the real rule); production-boot regression test now uses `_subprocess_env()` (:439).
   - docs only otherwise (OPERATIONS.md wording, WAVE_LOG, archived R2 reviews). No production code beyond the three modules above.
   - **No new findings.** Two nano-notes, neither a defect: (a) `docker-compose.yml:76-79` comment still names `validate_production_config` as the refusing function — for the GT credential the refusal now comes from `validate_gt_dsn_for_production` inside `init_staff_gt_engine` (the guarantee the comment promises is restored and probe-verified; the mechanism name is imprecise); (b) theoretical unbounded recursion in the walkers on a self-mounting cyclic app (pre-existing pattern in `iter_route_signatures`, requires pathological deliberate construction, no code path does it).

---

## Verdict

| # | R2 finding | Status |
|---|---|---|
| MAJOR-1 | shim lost production dev-GT-DSN sentinel | **CLOSED** (code + 4-case subprocess probe + regression test) |
| MAJOR-2 | Mount-inside-include_router blind spot | **CLOSED** (strict type allowlist + 7-case probe incl. the exact R2 worst case, proven non-vacuous; real apps zero anomalies) |
| MAJOR-3 | evaluator worker never validates GT DSN | **CLOSED** (code + 4-case probe proving refusal before init + regression test) |

All three majors verified closed with executed evidence; the consolidation opened no behavioral hole; the required suites pass (61/61); the fix commit introduced no new issues.

**Overall: SATISFIED.**
