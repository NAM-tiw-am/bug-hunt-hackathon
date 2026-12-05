# REM-002 Wave 2+3 — Review round 1, Reviewer 2 (implementation/test/deployment)

- **Task ID:** W23-R1-b · fresh context, independent of any prior review
- **Commits:** Wave 2 = `71bbf93` (GT authoring extraction) · Wave 3 = `bb7c1cb` (DB roles + real evaluator process)
- **Spec:** `docs/implementation/REM-002/SPEC.md` §5.3/§5.4/§7/§9/§10 · matrix: `DB_ROLE_MATRIX.md`
- **Verdict: Wave 2 — SATISFIED. Wave 3 — NOT SATISFIED** (2 CI-breaking blockers, 2 majors; all fixes are small and local)

---

## Wave 2 (71bbf93) — GT authoring extraction — SATISFIED

### W2-1. Verbatim moves — VERIFIED IDENTICAL (AST)

AST-compared every top-level def of `71bbf93^:backend/app/routers/admin.py` against the Wave 2 files:

| Symbol | New home | `ast.dump` identical? |
|---|---|---|
| `BugLocationIn`, `BugAliasIn`, `BugIn`, `FlagIn`, `FlagPatchIn` | `routers/admin_gt.py` | yes (5/5) |
| `add_bug`, `list_ground_truth_flags`, `add_flag`, `update_ground_truth_flag` | `routers/admin_gt.py` | yes (4/4, incl. decorators/paths/`step_up_verified` deps/status codes) |
| `_compute_anchor_hash`, `_editable_challenge_lock` | `gt_authoring.py` | yes (2/2) |

- 11 moved, **0 lost**, all 67 defs remaining in `admin.py` AST-identical to the parent. Module-level delta in `admin.py` = docstring only + removal of the two now-unused imports (`contextlib.contextmanager`, `db_gt.gt_session`) — verified no remaining references.
- `admin.py` is genuinely GT-free: zero `gt.`-schema SQL (only prose comments), zero `db_gt`/`models_gt` imports. `record_test_results` (admin.py:1746) and `rescore_submission` (admin.py:1883) stay and only touch the app schema (they enqueue `apply_test_results` / `evaluate_submission` jobs) — correct per the commit note.

### W2-2. Route-set equality — VERIFIED

- Old `admin.py`: 41 unique (method, path) routes == new `admin.py` (37) + `admin_gt.py` (4); **no overlap** between the two sets, so mounting `admin_gt` after `admin` cannot change matching.
- At HEAD (both waves), instantiated all three apps and compared `config.iter_route_signatures`: participant 78 + staff 102 == shim 158; the 4 GT-authoring routes are on staff and shim, **absent** from participant; `POST /v1/admin/challenges/{id}/ground-truth/test-results` on staff+shim (stays in `admin.py`). Matches the "158" evidence in the commit message.
- `main.py` shim keeps `admin_gt` in `ALL_ROUTERS` — the documented lead-approved deviation until Wave 4 (WAVE_PLAN §3 task 5).

### W2-3. Tests — nothing silently weakened

- No test imports any moved symbol. The only `from app.routers.admin import …` in tests are `_require_reason` (test_review_followups.py:697) and `upload_files` (test_admin_challenge_scoring.py:745) — both stayed. GT endpoints are exercised via HTTP paths through the gateway/staff clients, so they transparently hit the moved router.
- `test_process_isolation.py` allowlist swap (admin.py out; admin_gt.py + gt_authoring.py in) is coherent and the NEW test `test_gt_authoring_isolated_from_participant_and_admin_modules` makes the boundary *stronger*: `admin_gt` importers must be exactly `{staff_app.py, main.py}` and the participant import graph must not reach `admin_gt`/`gt_authoring`. Passed in this review's run.
- Nano-note (no action): `gt_authoring.py` is added to the db_gt allowlist although it does not import `db_gt` today (the file's own comment says so). Harmless future-proofing.

### W2-4. Boundary documentation

`gt_authoring.py` documents the two-session boundary (app-session `FOR UPDATE` + separate gt-session write — serialized, NOT atomic, spec §5.4), freeze rules, tenant scoping and GT-session audit semantics; `admin_gt.py` module docstring documents paths/deps/status codes preserved. Good.

**Wave 2 verdict: SATISFIED** — no blocking, major or minor findings.

---

## Wave 3 (bb7c1cb) — DB roles + evaluator process — NOT SATISFIED

### W3-B1. BLOCKER — `GRANT USAGE ON SCHEMA app` missing for `admin_api` and `evaluator_app` (scripts vs matrix vs tests)

The Wave 3 grant block (byte-identical in `scripts/dev_db.sh:206-295` and `scripts/ci_bootstrap_db.sh:148-237`) grants per-table privileges on schema `app` to the two new app-side roles but never grants **schema USAGE**:

- Only `GRANT USAGE ON SCHEMA app TO app_api, gt_admin, scheduler;` exists (dev_db.sh:163, ci_bootstrap_db.sh:108). A repo-wide grep confirms no other `USAGE ON SCHEMA app` grant anywhere (migrations grant nothing of the kind; 0001 has no GRANTs at all).
- In PostgreSQL, table privileges are unusable without USAGE on the containing schema: every `app.*` statement as `admin_api`/`evaluator_app` fails with `permission denied for schema app` (SQLSTATE 42501). `ALTER ROLE … SET search_path` does not confer USAGE.

This contradicts the shipped artifacts themselves:

- `DB_ROLE_MATRIX.md:12-13` lists "USAGE" in the app-schema cell for `admin_api` and `evaluator_app` and claims the matrix "matches the shipped grant SQL byte-for-byte" — it does not for these two cells.
- `backend/tests/test_db_role_grants.py` (added to the `flow-and-workers` CI shard, ci.yml:132) asserts the missing grant and the unusable privileges:
  - `test_roles_have_usage_exactly_where_expected` (lines 461-475): `has_schema_privilege('admin_api','app','USAGE')` and `('evaluator_app','app','USAGE')` → false → **assertion fails**;
  - `test_admin_api_has_app_dml` (402-415, 4 cases), `test_evaluator_app_can_insert_into_write_set` (313-320, 12), `test_evaluator_app_can_update_write_set` (323-337, 18), `test_evaluator_app_can_delete_only_award_claims` (340-344), `test_evaluator_app_can_row_lock_stages_and_teams` (347-354) — all success-path probes raise `InsufficientPrivilege` → **~38 failing test cases** in the shard → CI red.
- It also makes `evaluator_worker.py` non-functional against a bootstrapped database (every app query denied), i.e. the wave's headline deliverable cannot run.

Why it slipped: the implementation sandbox has no PostgreSQL (STATUS.md "Environment notes"); the commit evidence itself says "grant tests skip locally (1 skipped)". The failures only materialize on the CI service containers, where the file now runs.

**Fix (one line, both scripts, byte-identical):** add `GRANT USAGE ON SCHEMA app TO admin_api, evaluator_app;` to the Wave 3 block (the doc's "Key denials" columns still hold: USAGE≠CREATE, and gt/audit denials are separate grants). No matrix/test changes needed — the matrix and tests already describe the intended end state.

### W3-B2. BLOCKER — stale test reads an app table through the GT session (now `gt_author`)

`backend/tests/test_scoring.py:554-555` (`test_scoring_pipeline_schema_grants_and_tables`):

```python
with gt_session() as gts:
    assert gts.execute(text("SELECT count(*) FROM app.submission_flag_results")).scalar_one() == 0
```

- Pre-Wave 3 the in-process GT engine was `gt_admin` (old conftest GT_URL), which held USAGE+ALL on schema app, so this passed. Wave 3 switched `GT_URL` to `gt_author` (conftest.py:47-56), which has **no app access at all** — exactly what `test_gt_isolation.py::test_gt_author_has_no_app_privileges` now asserts. This line therefore raises `permission denied for schema app` and the test errors.
- `tests/test_scoring.py` was **not touched** by `bb7c1cb` and is in the `flow-and-workers` CI shard → CI red, independently of W3-B1 (it fails even after USAGE is fixed, since the GT session legitimately must not read app tables anymore).

**Fix:** replace the gt_session assertion with `app_session` (or drop it and assert the denial — the intent "pipeline tables empty after seed" is already covered by the app_session block directly above).

### W3-M1. MAJOR — evaluator_app write set misses `INSERT` on `app.submission_artifacts` (matrix derivation error)

- `app/auto_submit.py:157` calls `stage_computed_diff` → `INSERT INTO app.submission_artifacts` (`app/level_domain.py:149`). `auto_submit.scan_and_submit()` runs **in the worker leader cycle** (`worker.py:156`) — the level 3/4 deadline path (`auto_submit.py:144-166`: `compute_diff_from_draft` → `stage_computed_diff`) INSERTs the diff artifact in the worker process.
- The grant block gives evaluator_app **UPDATE only** on `submission_artifacts` (dev_db.sh:251-254 / ci_bootstrap_db.sh:193-196), and `DB_ROLE_MATRIX.md:31` claims "UPDATE only (no worker INSERT path exists; participant/staff routes own the inserts)" — that claim is false for this path. `test_db_role_grants.py` (`EVALUATOR_UPDATE_ONLY`, lines 82-89) encodes the wrong set, so the tests will "prove" a grant matrix under which the real evaluator worker crashes on the first non-empty level-3/4 auto-submit (`permission denied for table submission_artifacts`).
- Rest of the trace spot-checked and correct: `DELETE FROM app.award_claims` (evaluator.py:517) ✔; `toolchain_profiles` / `challenge_commands` / `advisory_provider_registry` / `execution_workers` writes are API-process-only (execution_admin.py:134/157/182, execution.py:85) ✔; the advisory leader scan writes only `advisory_jobs`/`advisory_budget` ✔; `run_and_record`→`submit_result`/`_route_accepted`/`record_practice_completion` write only granted tables ✔.

**Fix:** move `submission_artifacts` into the INSERT+UPDATE list in both scripts + matrix + `EVALUATOR_INSERT_UPDATE`/`EVALUATOR_UPDATE_ONLY` in the test (single coordinated change, as the matrix header requires). Latent today (evaluator_worker is not wired into any deployment until Wave 4) but it is a shipped-data error in the "derived, not invented" write set.

### W3-M2. MAJOR — production dev-credential sentinels not extended; app DSN not validated in evaluator_worker

- `app/config.py:322` `_DEV_DB_ROLE_PASSWORDS = {"app_api_dev", "gt_admin_dev"}` — the four new dev passwords (`admin_api_dev`, `evaluator_app_dev`, `gt_reader_dev`, `gt_author_dev`) are unknown to `validate_gt_dsn_for_production`. In production, `DATABASE_URL_GT=…gt_reader:gt_reader_dev@…` (evaluator) or `…gt_author:gt_author_dev@…` (staff, once Wave 4 wires it) passes validation — precisely the class of boot Wave 1 refused (W1-R2-a MAJOR-3 precedent).
- `evaluator_worker.py` validates only the GT DSN; the app DSN (`evaluator_app:evaluator_app_dev`) is never checked, despite the module docstring and the commit message claiming "Both DSNs are validated for production (dev-only credential sentinels)".
- **Fix:** extend the sentinel set with the four new `*_dev` passwords and validate the app DSN in `evaluator_worker.main` (mirroring `validate_gt_dsn_for_production`), plus a regression test in `test_process_isolation.py`/`test_config.py`.

### W3-Min-1. MINOR — `init_app_engine` does not dispose the replaced engine

`app/db.py:99-101` rebinds `app_engine`/`AppSession` without `old_engine.dispose()`. Harmless today (SQLAlchemy engines connect lazily and the evaluator rebinds before any connection), but a pre-rebind connection (e.g. an early health probe) would strand a pool. One-line hardening.

### W3-Min-2. MINOR — compose db-init syncs only the legacy role passwords

`docker-compose.yml:58-60` passes `APP_API_PASSWORD`/`GT_ADMIN_PASSWORD`/`SCHEDULER_PASSWORD`; the four new roles always get `*_dev` defaults from the script. The comment "re-syncs the role passwords … on every boot" is now incomplete for 4 of 7 roles. Wave 4 wiring per WAVE_PLAN task list — flag only, no action in W3.

### W3-Min-3. MINOR (cosmetic) — unreachable rollback in a Wave 3 probe

`tests/test_gt_isolation.py::test_gt_reader_cannot_write`: `conn.rollback()` sits inside the `pytest.raises` block after the raising `cur.execute`, so it never runs. Harmless (aborted transaction discarded at close); move it out for clarity, as `test_db_role_grants.py` does.

### W3-verified-good (explicitly checked, no finding)

1. **`worker.run_loop` extraction is byte-identical.** Extracted the loop body (signal handlers → `log.info` → lease recovery → while-loop → `_on_shutdown`) from parent `main()` and from `run_loop()`: identical, 34/34 lines. Signal handlers are installed inside `run_loop` (worker.py:253-254), so both `worker.main()` and `evaluator_worker.main()` get them; advisory-lock connection lifecycle, `jobs.drain(max_jobs=20)` batching, `_shutdown.wait(POLL_INTERVAL_S)` interruptible sleep, REM-070 shutdown drain and exception handling all unchanged. Only semantic delta: `_try_acquire_leader_lock` reads `db.app_engine` at call time (worker.py:116) — required for the evaluator rebind, provably identical behavior for the legacy path (nobody rebinds there). No loop-local state was hoisted; no test references `worker.main`/loop internals.
2. **`worker.main` legacy wiring preserved**: same env GT URL lookup, same `validate_gt_dsn_for_production`, same `init_gt_engine`; app side stays on the import-time default (app_api) until Wave 4 — matches DB_ROLE_MATRIX "Legacy combined worker" row.
3. **`db.init_app_engine` is surgical**: import-time default engine construction untouched (db.py:71-73) so tests/legacy worker are unaffected; rebind idempotent via `_app_engine_explicit`; sessionmaker rebound; `app_session()`/`health_probe` read module globals at call time. Only `app/routers/admin.py:34` binds `app_engine` at import time, and it is not in the evaluator's import graph (grep-verified).
4. **`evaluator_worker.py` shape**: fails fast naming `DATABASE_URL_APP`/`DATABASE_URL_GT` (values never logged), validates the GT DSN, rebinds the app engine before importing `worker` (a bad credential fails at boot, not per job), logs both identities, then runs the shared loop. Clean.
5. **Ordering claim holds everywhere**: roles → `migrate.sh` → grant block in both scripts (dev_db.sh:111-160-162; ci_bootstrap_db.sh:62-105-107); CI workflow steps (bootstrap then no-op "Apply migrations"); compose db-init entrypoint (`ci_bootstrap_db.sh && migrate.sh`); conftest local bootstrap (`dev_db.sh` then `migrate.sh`, no-op). The new order actually makes the app_api narrowing hold without relying on migration 0024, and no migration grants/revokes anything for the new roles (0024 scopes app_api only; 0003/0009/0015/0017/0019 GRANT only to app_api/gt_admin/scheduler). Re-runs are safe: CREATE ROLE guarded (`\gexec WHERE NOT EXISTS`), `ALTER ROLE PASSWORD` re-sync, REVOKE-then-GRANT, default-privilege ALTERs merge.
6. **Grant blocks identical across scripts**: `diff` of the Wave 3 sections → identical; whole grant section identical modulo the psql invocation line (dev carries `ON_ERROR_STOP` inside its `$PSQL` definition, ci on the command). `bash -n` clean on both.
7. **Item-5 seed/`--reset` trace (the flagged CI-breaker) — properly handled.** The gt DELETEs moved from the gt session to the privileged owner transaction (seed.py:622-629, children-before-parents); the seed's gt session now only INSERTs (`gt_bugs`/`gt_locations`/`gt_aliases`/`gt_flags` at seed.py:1122-1198, `gt_revisions` at 980-1010) — exactly within gt_author's grants. `test_seed_reset_safety.py:40` repoints the truncate-guard probe to an explicit `gt_admin` DSN (correct: that probe is about the frozen legacy role). In-process test GT usage across the suite is SELECT/INSERT-only on the five authoring tables (grep-verified); the one exception is W3-B2 above.
8. **`test_gt_isolation.py` probes coherent**: gt_author matrix (read/insert/update/rollback, DELETE/TRUNCATE/CREATE denials, no app access, no `gt_test_cases`), gt_reader four-table allowlist + denials, legacy gt_admin still readable (rollback safety), and the prerelease-masking test correctly repointed from the GT DSN to the app DSN for its direct submission inserts. Skip pattern note: `test_db_role_grants.py` module-skips without PG (documented), while `test_gt_isolation.py`/`test_seed_reset_safety.py` have no skip and error DB-less — a deliberate difference, benign.
9. **CI/deployment consistency**: e2e job still boots the shim + legacy `worker.py` with `app_api`/`gt_admin` — both exist post-bootstrap, no new-role references → e2e unaffected by Wave 3. `run_dev.sh`/compose/systemd still run `worker.py` + `gt_admin` (staff default DSN too) — Wave 4 wiring per WAVE_PLAN §"Wave 4"; spec §5.3's "real deployment entry point" therefore lands in Wave 4 (the matrix's "real entrypoint since W3" refers to the module, not any deployment). The pre-existing `on: pull_request: branches: ain]` oddity predates both commits (verified at `71bbf93^`) and is recorded in WAVE_PLAN §0 — out of scope.

---

## Required fixes before Wave 3 can be accepted

1. (B1) `GRANT USAGE ON SCHEMA app TO admin_api, evaluator_app;` in both scripts' Wave 3 block.
2. (B2) Fix `tests/test_scoring.py:554-555` (no app-table read via the gt_author session).
3. (M1) Add `app.submission_artifacts` to evaluator_app's INSERT+UPDATE grant set (scripts + matrix + `test_db_role_grants.py` constants, same PR per the matrix header).
4. (M2) Extend `_DEV_DB_ROLE_PASSWORDS` with the four new dev passwords and validate the evaluator's app DSN for production.
5. Re-run the full suite against a real PostgreSQL (CI or local `dev_db.sh`) — the sandbox-only evidence ("grant tests skip locally") is exactly what hid B1/B2.

---

## Files inspected

Wave 2: `git show 71bbf93` (main.py, staff_app.py, admin.py, admin_gt.py, gt_authoring.py, test_process_isolation.py) + parent `71bbf93^:backend/app/routers/admin.py` (AST-diffed). Wave 3: `scripts/dev_db.sh`, `scripts/ci_bootstrap_db.sh` (+ parents), `scripts/migrate.sh`, `scripts/run_dev.sh`, `.github/workflows/ci.yml` (+ parent), `backend/app/db.py`, `backend/app/db_gt.py`, `backend/app/config.py`, `backend/app/config_evaluator.py`, `backend/worker.py`, `backend/evaluator_worker.py`, `backend/seed.py`, `backend/tests/conftest.py`, `backend/tests/test_db_role_grants.py`, `backend/tests/test_gt_isolation.py`, `backend/tests/test_seed_reset_safety.py`, `backend/tests/test_scoring.py`, `backend/tests/test_evaluator_handlers.py`, `backend/tests/test_admin_challenge_scoring.py`, `backend/tests/test_review_second_review.py`, `backend/tests/test_storage_sessions.py`, `backend/app/routers/admin.py` (HEAD), `backend/app/routers/admin_gt.py` (HEAD), `backend/app/gt_authoring.py` (HEAD), `backend/app/auto_submit.py`, `backend/app/level_domain.py`, `backend/app/evaluator.py`, `backend/app/execution/{control,practice,advisory,health}.py`, `backend/app/workspace_submissions.py`, `backend/app/flow.py`, `backend/app/jobs.py`, `backend/app/scoring.py`, `backend/migrations/0001/0003/0009/0014/0015/0017/0019/0024` (GRANT scan), `docker-compose.yml`, `deploy/systemd/bughunt-worker.service`, `docs/implementation/REM-002/{SPEC.md,DB_ROLE_MATRIX.md,WAVE_PLAN.md,STATUS.md,WAVE_LOG.md}`.

## Commands and results

| Command | Result |
|---|---|
| `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_db_role_grants.py -q` | **62 passed, 1 skipped** (grants module skips: no PG in sandbox) |
| `CI_PREPARED_DB=1 python3 -m pytest tests/ --collect-only -q` | **923 tests collected** (matches commit evidence) |
| `bash -n scripts/dev_db.sh scripts/ci_bootstrap_db.sh` | clean |
| `diff <(Wave3 block of dev_db.sh) <(Wave3 block of ci_bootstrap_db.sh)` | **identical** (whole grant section identical modulo psql invocation line) |
| AST compare moved symbols vs `71bbf93^:backend/app/routers/admin.py` | 11 moved identical, 67 remaining identical, 0 lost |
| Route-set probe (apps instantiated; `config.iter_route_signatures`) | participant 78 + staff 102 == shim 158; GT-4 on staff+shim, absent on participant |
| Loop-body extraction diff (`main()` parent vs `run_loop()` HEAD) | byte-identical (34/34 lines) |
| `grep -rn "USAGE ON SCHEMA"` repo-wide | no `USAGE ON SCHEMA app` grant for admin_api/evaluator_app anywhere |
| `ruff check` on all Wave 3 python files | all checks passed |
| hygiene grep `TODO\|Lorem\|XXX` on changed files | none |

*No code changes were made; no git state was modified. This report is the only file created.*
