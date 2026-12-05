# REM-002 Waves 2+3 — Review 1, Reviewer 1 (security/architecture, fresh context)

- **Task ID:** W23-R1-a
- **Reviewer:** Code-review agent 1 (independent security/architecture review, no prior context)
- **Waves under review:** Wave 2 = commit `71bbf93` (GT authoring extracted), Wave 3 = commit `bb7c1cb` (least-privilege DB identities + real evaluator process)
- **Governing spec:** `docs/implementation/REM-002/SPEC.md` (§4 invariants 4/5/6, §5.3, §5.4, §7, §9); target matrix `docs/implementation/REM-002/DB_ROLE_MATRIX.md`
- **Date:** 2026-12-05 (review round 1)
- **Verdicts:** **Wave 2: SATISFIED. Wave 3: NOT SATISFIED** (1 blocker, 2 majors)

---

## Wave 2 — GT authoring extracted from the mixed admin router (71bbf93)

### Verbatim-ness (priority 1) — VERIFIED, no semantic drift

AST comparison of `git show 71bbf93^:backend/app/routers/admin.py` (3220 lines) against the post-commit tree (probe `ast_cmp_w2.py`, results below):

| Moved def | New home | AST-identical (incl. decorators, deps, status codes) |
|---|---|---|
| `BugLocationIn`, `BugAliasIn`, `BugIn` | `routers/admin_gt.py` | ✅ |
| `add_bug` (POST …/ground-truth/bugs, 201) | `routers/admin_gt.py` | ✅ |
| `FlagIn`, `FlagPatchIn` | `routers/admin_gt.py` | ✅ |
| `list_ground_truth_flags` (GET …/ground-truth/flags) | `routers/admin_gt.py` | ✅ |
| `add_flag` (POST …/ground-truth/flags, 201) | `routers/admin_gt.py` | ✅ |
| `update_ground_truth_flag` (PATCH …/flags/{flag_id}) | `routers/admin_gt.py` | ✅ |
| `_editable_challenge_lock`, `_compute_anchor_hash` | `app/gt_authoring.py` | ✅ |

- All 67 remaining defs in `admin.py`: AST-identical, 0 lost, 0 added. Module-level diff = docstring + comments + removed imports `contextlib.contextmanager` and `..db_gt.gt_session` only (probe `ast_module_level.py`). `hashlib` import retained and still used (admin.py:405, 582, 1589, 1653, 2344).
- Step-up auth (`Depends(step_up_verified)`), tenant scope (`require_challenge_in_tenant`), freeze rules (`GROUND_TRUTH_LOCKED`), status codes, `ApiError` envelopes, and `audit_write(gts, …)` calls are inside the compared ASTs — all preserved.
- `record_test_results` correctly stays in `admin.py`: it never touches the gt schema (validates on the app session and enqueues `apply_test_results`, admin.py:1763–1846).

### Boundary checks — VERIFIED

- `admin.py` is GT-free: no `gt_session`/`db_gt`/`gt_authoring` references outside comments (grep; only lines 12–13, 1733–1734 are doc comments).
- `admin_gt` importers are exactly `{app/staff_app.py, app/main.py}` (+ `test_process_isolation.py`): repo-wide grep confirms; enforced by `test_gt_authoring_isolated_from_participant_and_admin_modules` (test_process_isolation.py:413–449), which also asserts admin.py must not re-import it.
- Participant import graph: my independent AST BFS from `app/participant_app.py` reaches **37 modules** and **none** of `app/routers/admin_gt.py`, `app/gt_authoring.py`, `app/db_gt.py`, `app/config_evaluator.py` — matches the commit claim exactly.
- Two-session boundary doc vs code: `gt_authoring.py:79–89` holds `SELECT … FOR UPDATE` on `app.challenge_versions` on an **app** session across the `yield` (lock held during the GT write, released at session close); GT writes commit independently on the gt session (`db_gt.py:66–84`, commit-on-exit); GT audit rows are written on the GT session (admin_gt.py:157–167, 259–269, 339–349). The "serialized, NOT atomic" framing matches spec §5.4. No silent widening.
- Composite integrity: `test_composite_apps_cover_the_combined_shim_routes` (participant ∪ staff == shim) passes — no route drift.

### Wave 2 findings

- **W2-1 (NOTE)** — Transitional shim retains GT capability: `main.py:93` mounts `admin_gt` in the combined shim, and production wiring still gives that process `DATABASE_URL_GT` + `EVALUATOR_SPLIT=1` (docker-compose.yml:80–86; systemd `bughunt-api.service`). This is the lead-approved Wave 4 deviation, tracked in the commit message — not a Wave 2 defect, but the participant-surface risk lives until Wave 4 lands.
- **W2-2 (MINOR)** — Stale security docstring inside the moved code: `admin_gt.py:74` still says "Writes ground truth via the **gt_admin** role only (DAT-03)". After Wave 3 the credential is `gt_author` (the module docstring at admin_gt.py:19–20 says so — the two now disagree). Update the inner docstring when touching the file again.
- **W2-3 (NOTE)** — Commit message says admin.py went "3220→2882" lines; actual is 2883. Trivial.

**Wave 2 verdict: SATISFIED.** The move is verbatim, the boundary is real, the tests enforce it, and the only follow-ups are documentation nits.

---

## Wave 3 — Least-privilege DB identities + real evaluator process (bb7c1cb)

### Privilege derivation (priority 2) — one BLOCKER

Method: extracted every `INSERT/UPDATE/DELETE` on `app.*`/`gt.*`/`audit.*` from every function reachable from the worker entrypoints (`worker.run_loop`, the leader scans, all `@jobs.handler` handlers) via an AST call-graph probe (`func_reach.py`, 204 reachable functions), then diffed against the shipped grants. Verified the ambiguous cases by hand (callers, route ownership).

**Every granted operation with its code justification (grant → evidence):**

| Grant | Justification (worker-reachable code) |
|---|---|
| INSERT+UPDATE `submissions` | auto_submit.py:268 (INSERT), evaluator.py:944-area/UPDATE statuses, evaluator_level.py, workspace_submissions.py:562-area, artifacts.py:396 |
| INSERT+UPDATE `review_items` | evaluator.py:264 (INSERT), :review state UPDATEs; evaluator_level.py:136 |
| INSERT+UPDATE `submission_scores` | scoring.py:341 (INSERT) + UPDATE |
| INSERT+UPDATE `jobs` | jobs.py:173/216 (claim FOR UPDATE SKIP LOCKED, lease UPDATE), enqueue INSERT |
| INSERT+UPDATE `outbox_events` | workspace_submissions.py INSERT; evaluator.py:1021 (SELECT … FOR UPDATE + UPDATE delivered) |
| INSERT+UPDATE `participant_pointers`, `participant_progress` | flow.py advance/set_level_status (INSERT/UPDATE), FOR UPDATE at flow.py:81, workspace_submissions.py:496–502 |
| INSERT+UPDATE `artifact_manifests` | artifacts.py INSERT + UPDATE |
| INSERT+UPDATE `execution_jobs`, `execution_leases`, `execution_capacity_state` | execution/control.py (dispatch/sweep/requeue/heartbeat-free paths; FOR UPDATE locks at :536, :721, :736, :817, :959, :1011, :1120, :1318) |
| INSERT-only `score_ledger_entries`, `award_claims` (INSERT), `submission_flag_results`, `leaderboard_snapshots`, `artifact_objects`, `artifact_materializations`, `execution_results`, `execution_provenance`, `execution_job_events`, `execution_output_index`, `judging_passes`, `judging_verdicts` | scoring.py:341-area, evaluator_level.py:252/317, scoring `save_snapshot`, artifacts.py, execution/control.py:881/912, execution/practice.py, execution/judging.py:184/379 |
| UPDATE-only `stages`, `teams` | lock-only: `SELECT … FOR UPDATE/FOR SHARE` at evaluator.py:147/303/312/394/641/720, scoring.py:370 (FOR UPDATE requires UPDATE privilege) — data never mutated by worker |
| UPDATE-only `workspace_state` | workspace_submissions.py (fence transitions) |
| UPDATE-only `advisory_jobs`, `advisory_budget` | execution/advisory.py `scan_advisory` (state UPDATEs, `_check_budget`/`_bump_budget`/`_record_provider_outcome` are UPDATE-only; the INSERTs live in `enqueue_advisory_job`/`register_provider`, which have **no** worker path) |
| DELETE-only `award_claims` | exactly one traced statement: evaluator.py:517 (REM-011 claim release on review rejection, `apply_review_outcome`) |
| Sequences USAGE/SELECT (no UPDATE) | audit `nextval`; worker never `setval`s — verified |
| audit INSERT/SELECT + entries_seq | `audit_write` on app sessions (auto_submit.py:309, etc.) |

Correctly **withheld** (verified not worker-reachable): `challenge_commands` + `execution_sessions` INSERT (HTTP routes only — `routers/execution.py:141`), `toolchain_profiles` + `execution_workers` (`execution_admin.py:134/151/182` staff-only), `workspace_*`/`drafts`/`level_drafts`/`users`/etc. (participant routes, app_api).

#### W3-B1 (BLOCKER) — Missing grant: evaluator_app cannot INSERT into `app.submission_artifacts`; L3/L4 deadline auto-submit breaks and stalls the whole leader cycle

- **Code that needs it:** worker.py:156 → `auto_submit.scan_and_submit()` → `_auto_submit_one` → `_auto_payload_for` levels 3–4 branch (auto_submit.py:154–157) → `level_domain.stage_computed_diff` → `INSERT INTO app.submission_artifacts …` (**level_domain.py:147–152**). All four levels use the `explain`→`exec` pointer model (flow.py:19–52), so a pending L3/L4 participant with a saved draft and a locked repo (the normal case at deadline) hits this INSERT.
- **Grant that's missing:** evaluator_app gets **UPDATE only** on `app.submission_artifacts` (scripts/ci_bootstrap_db.sh:193–196; scripts/dev_db.sh:251–254). Default privileges carry only SELECT for evaluator_app (ci_bootstrap_db.sh:232), so nothing else supplies it.
- **Matrix is wrong:** DB_ROLE_MATRIX.md line 31 claims "UPDATE only (no worker INSERT path …)" for `submission_artifacts` — false; `stage_computed_diff` is also called from routers/levels.py:1391 (participant route, app_api — that one is fine), but the auto-submit call at auto_submit.py:157 is in the worker.
- **Impact at Wave 4 cutover (when compose/systemd switch to evaluator_worker):** `InsufficientPrivilege` inside the auto-submit scan. Unlike the scans below it, worker.py:156 is **not** wrapped in try/except — the exception aborts the *entire* leader cycle every pass (`scan_and_submit_fenced`, `scan_materializations`, `scan_unjudged_artifacts`, `scan_and_cleanup`, `backfill_git_commits`, `execution_cycle`, `scan_advisory` are all skipped, worker.py:163–240) and repeats each cycle while the participant stays pending. Deadline auto-submit, fenced submits, artifact materialization and execution dispatch all go down together.
- **Why CI is green anyway (test-honesty gap, see W3-M2):** the shards run all worker tests as `app_api` (conftest.py:46), and `test_db_role_grants.py:302–307` asserts the *incorrect* matrix exactly (`insert_tables == EVALUATOR_INSERT_SET` locks the defect in as expected behavior).
- **Fix:** add `app.submission_artifacts` to the INSERT+UPDATE list in BOTH bootstrap scripts, DB_ROLE_MATRIX.md line 26/31, and `EVALUATOR_INSERT_UPDATE` in test_db_role_grants.py (same PR, per the matrix's own change rule); ideally add one integration probe that runs a worker leader scan under the evaluator_app DSN.

### gt_reader / gt_author minimality (priority 3) — VERIFIED, exact

- **gt_reader = exactly 4 SELECT tables, no extras, none missing:** evaluator GT reads are `gt_bugs` (evaluator.py:51, 437, 665, 805, 945), `gt_aliases` (evaluator.py:53), `gt_locations` (evaluator.py:56), `gt_flags` (evaluator.py:291); evaluator_level.py:65–70 (gt_bugs/gt_aliases/gt_locations). No read of `gt_test_cases`/`gt_revisions` anywhere in evaluator code — correctly invisible to the reader. No default privileges for gt_reader (deliberate, tested at test_db_role_grants.py:186–198).
- **gt_author = exactly 5 tables + audit, matches the writers:** admin_gt.py INSERTs `gt_bugs`/`gt_locations`/`gt_aliases`/`gt_flags` (113, 137, 153, 242) and UPDATEs `gt_flags` (334); no admin GT endpoint writes `gt_revisions` (UPDATE-on-revisions question is moot today); seed.py writes `gt_revisions` (982, 998) + the same four tables (1124–1187); `audit_write` on the GT session needs audit INSERT/SELECT + seq (granted). Challenge-version locking and tenant checks run on the **app** session (admin_api) — correctly no app grant for gt_author. Seed `--reset` gt DELETEs correctly moved to the owner connection (seed.py:618–629), so gt_author needs no DELETE.

### Default privileges (priority 4)

- Registered by the bootstrap/migration owner and consistent: both scripts create roles → run `migrate.sh` **as the same `PGUSER`** → grant block + `ALTER DEFAULT PRIVILEGES` (no `FOR ROLE`, i.e. current role = the migration owner). CI/compose/conftest are pgadmin throughout (`PGUSER=pgadmin`, migrate.sh:9), so the matrix's "granted by the migration owner, pgadmin" holds where it matters; `test_default_privileges_mirror_the_explicit_grants` even pins `defacluserid = current_user` (test_db_role_grants.py:540).
- **W3-m2 (MINOR)** — gt_author silently gains S/I/U on **future** gt tables (`ALTER DEFAULT PRIVILEGES IN SCHEMA gt … TO gt_author`, ci_bootstrap_db.sh:234): any table a later migration adds to `gt` becomes author-writable without a matrix change — asymmetric with gt_reader's explicit-allowlist philosophy. Documented in the matrix (line 45), so it's a conscious trade-off, but it is a silent-expansion channel; a future `gt_hidden_*` table would be author-writable by default.
- **W3-n1 (NOTE)** — Availability edge: if an operator ever applies migrations as a *different* role than the bootstrap user, new tables get **no** grants for the new roles (evaluator loses SELECT, admin_api loses DML, gt_author loses S/I/U). Fail-closed, availability-only, worth one line in OPERATIONS.md.
- evaluator_app's defaults (SELECT + seq USAGE/SELECT only) mean a future write-set table correctly **breaks** until the explicit list is extended — the right direction.

### Evaluator entrypoint security (priority 5)

- `init_app_engine` rebind (db.py:75–101) is sound in the current tree: no worker-reachable module binds `app_engine` by value (only `routers/admin.py:34`, which the worker never imports — verified by BFS from worker.py/evaluator_worker.py); `worker.py:116` reads `db.app_engine` at call time so the leader lock connects as evaluator_app; idempotent first-wins; no threads exist before `main()` so no race/partial-state window.
- `worker.py` legacy behavior unchanged: import-time app_api default + env GT DSN + `run_loop` extraction is semantics-preserving (signal handlers, REM-021 advisory leader lock, REM-070 drain all inside `run_loop`).
- **W3-M1 (MAJOR)** — Evaluator can boot with the wrong app identity silently: `evaluator_worker.py:48–54` fails fast only when `DATABASE_URL_APP` is *missing*; a present-but-wrong DSN (e.g. the participant service's `app_api` URL copied into the worker env — exactly the misconfiguration Wave 3 exists to prevent) boots fine with full app DML. The GT side gets `validate_gt_dsn_for_production` (line 63; config.py:421–441), but there is **no app-side equivalent** (no dev-sentinel check, no role-name check; `EvaluatorSettings` has no environment field), and no test pins the app role. Only signal is a log line (evaluator_worker.py:74–78). Recommend an app-DSN production check (refuse `*_dev` credentials, and ideally assert `db.app_engine.url.username == "evaluator_app"`), mirroring the GT contract.
- **W3-n2 (NOTE)** — Nothing deploys `evaluator_worker.py` yet (compose entrypoint `worker.py` with app_api+gt_admin, docker-compose.yml:122–134; systemd `bughunt-worker.service:15`; run_dev.sh:55). Per plan (Wave 4 wiring) — but it also means W3-B1 is latent and will surface as a scoring outage exactly at cutover.

### Test honesty (priority 6)

- Skip pattern is correct: module-level `pytest.skip(allow_module_level=True)` after a real 3s connect attempt (test_db_role_grants.py:100–113); in CI the `flow-and-workers` shard runs the file with the postgres:17 service, `CI_PREPARED_DB=1`, and `ci_bootstrap_db.sh` (ci.yml:120–200) — so it genuinely executes there; the shard-guard step even requires every test file to be listed. Denials assert `psycopg.errors.InsufficientPrivilege` (correct class) and the matrix tests use exact set-equality against `information_schema`/`pg_default_acl`, not approximations. `bash -n` clean on both scripts.
- **W3-M2 (MAJOR)** — The matrix tests prove the *grants*, not the *derivation*: no test executes any worker code path under the `evaluator_app` identity (conftest APP_URL is app_api), and `test_evaluator_app_write_set_is_exactly_the_traced_set` hard-codes the wrong `EVALUATOR_INSERT_UPDATE` set — so W3-B1 is not just uncaught, it is **asserted as correct**. The wave plan itself promised "evaluator e2e + test_worker_jobs.py/test_idempotency.py must pass on the new DSNs" (WAVE_PLAN risk table) — that evidence was not delivered. Fix alongside W3-B1: one leader-cycle probe (or an auto-submit fixture) run on an evaluator_app DSN.

### No secrets (priority 7) — VERIFIED

Diff-wide scan: only `*_dev` defaults (`admin_api_dev`, `evaluator_app_dev`, `gt_reader_dev`, `gt_author_dev`, …), psql-variable placeholders (`%L`, `:'var'`) and env-var *names*. No host, no production credential, no DSN beyond the dev sentinels.

### Minor / notes (Wave 3, continued)

- **W3-m1 (MINOR)** — Small over-privilege: INSERT on `app.execution_sessions` is granted (INSERT+UPDATE list) but no worker-reachable INSERT exists — sessions are admitted only via the HTTP route (`practice.admit_session` ← routers/execution.py:141, app_api). Split it to UPDATE-only or document the retained INSERT.
- **W3-m3 (MINOR)** — Doc drift: `admin_gt.py:74` still says writes go "via the gt_admin role only"; the module docstring (admin_gt.py:19–20) says gt_author. They now contradict each other.
- **W3-m4 (NOTE)** — DB_ROLE_MATRIX.md line 37 justifies withholding `advisory_provider_registry` as "staff routes via admin_api", but `advisory.register_provider` currently has no production caller at all (tests only). Harmless (admin_api has full DML if a route is added) but the justification text is inaccurate; also means the advisory queue has no production on-ramp yet.
- **W3-n3 (NOTE)** — The two Wave-3 grant blocks are byte-identical between `scripts/dev_db.sh` and `scripts/ci_bootstrap_db.sh` (verified by marker-extracted diff; only the final `echo` differs), as the matrix claims.

---

## Required next actions (blocking Wave 3 sign-off)

1. **W3-B1:** grant INSERT (+ keep UPDATE) on `app.submission_artifacts` to `evaluator_app` in `scripts/dev_db.sh` + `scripts/ci_bootstrap_db.sh` + `DB_ROLE_MATRIX.md` + `test_db_role_grants.py` (one PR, per the matrix change rule).
2. **W3-M2:** add at least one worker-path probe under the evaluator_app DSN (auto-submit leader scan is the highest-value one — it would have caught B1).
3. **W3-M1:** add the app-side DSN fail-fast (dev-sentinel/production check, ideally role-name pinning) to `evaluator_worker.py` + a `test_config` case.
4. W3-m1/m2/m3, W2-2: tighten the execution_sessions grant or document it; consider an explicit allowlist comment for gt_author default privileges; fix the two stale docstrings.

---

## Files inspected

- Wave 2: `git show 71bbf93` (full), `git show 71bbf93^:backend/app/routers/admin.py` (extracted to /tmp), `backend/app/routers/admin_gt.py`, `backend/app/gt_authoring.py`, `backend/app/routers/admin.py` (imports, record_test_results, route inventory), `backend/app/main.py`, `backend/app/staff_app.py`, `backend/app/db_gt.py`, `backend/tests/test_process_isolation.py`
- Wave 3: `git show bb7c1cb` (full), `scripts/dev_db.sh`, `scripts/ci_bootstrap_db.sh`, `scripts/migrate.sh`, `backend/evaluator_worker.py`, `backend/worker.py`, `backend/app/db.py`, `backend/app/config_evaluator.py`, `backend/app/config.py` (validate_gt_dsn_for_production), `backend/seed.py` (identity/reset), `backend/tests/conftest.py`, `backend/tests/test_db_role_grants.py`, `backend/tests/test_gt_isolation.py`, `backend/tests/test_seed_reset_safety.py` (diff), `backend/app/evaluator.py`, `backend/app/evaluator_level.py`, `backend/app/scoring.py`, `backend/app/auto_submit.py`, `backend/app/level_domain.py`, `backend/app/flow.py`, `backend/app/artifacts.py`, `backend/app/artifact_lifecycle.py`, `backend/app/workspace_submissions.py`, `backend/app/jobs.py`, `backend/app/feature_flags.py`, `backend/app/execution/{control,practice,judging,advisory}.py`, `backend/app/routers/{execution,execution_admin,levels}.py` (call-site ownership), `backend/migrations/0001_init.sql` (gt tables), `.github/workflows/ci.yml`, `docker-compose.yml`, `deploy/systemd/bughunt-worker.service`, `scripts/run_dev.sh`, `docs/implementation/REM-002/{SPEC.md,DB_ROLE_MATRIX.md,WAVE_PLAN.md}`

## Probes run

1. `ast_cmp_w2.py` — AST equality of the 11 moved defs + 67 remaining defs old-vs-new admin.py → all identical, 0 lost/changed/added.
2. `ast_module_level.py` — module-level statement/import diff of admin.py → docstring/comments + two import removals only.
3. `trace_sql.py` + `worker_graph_writes.py` — SQL write/lock inventory over worker-reachable modules (module level).
4. `func_reach.py` — function-level call-graph reachability (204 functions) from `run_loop`/leader scans/all `@jobs.handler` seeds, write-set diff vs grants → the single `submission_artifacts` INSERT mismatch; everything else covered.
5. Manual caller verification for every "granted but suspicious" table (`sign_official_run`, `record_toolchain_profile`, `record_worker_heartbeat`, `register_challenge_command`, `queue_practice_command`, `register_provider`, `enqueue_advisory_job`, `set_flag`) → all HTTP/test-only, none worker-reachable.
6. Participant-app import-graph BFS (37 modules, no GT module reached) — independent of the shipped test.
7. Worker→routers BFS (no path from worker.py to any router, confirming no stale `app_engine` by-value binding in the worker).
8. Grant-block byte-diff between dev_db.sh and ci_bootstrap_db.sh → identical (echo line excepted).
9. `bash -n scripts/dev_db.sh && bash -n scripts/ci_bootstrap_db.sh` → clean.
10. Secrets scan of `git show bb7c1cb` → only `*_dev` defaults and variable placeholders.
11. `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_db_role_grants.py -q` → **62 passed, 1 skipped** (grant module skips: no PostgreSQL in this sandbox, as expected; CI runs it on the PG service).
