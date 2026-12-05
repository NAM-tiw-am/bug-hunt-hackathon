# REM-002 Waves 2+3 — Review 3, Reviewer 2 (implementation/test/CI, fresh context)

- **Task ID:** W23-R3-b
- **Reviewer:** Code-review agent 2, round 3 (implementation / test / CI coherence; no prior context)
- **Under review:** Wave 3 = `bb7c1cb` → `959bae0` → `1806eee` (HEAD), verifying the round-2 blockers/majors are closed in `1806eee`, then CI coherence end to end. Base reference `80c7ddd` (pre-program) and `71bbf93` (Wave 2, worker split-off point).
- **Governing spec:** `docs/implementation/REM-002/SPEC.md` §4.6/§5.3/§7/§9; matrix `docs/implementation/REM-002/DB_ROLE_MATRIX.md`
- **Method:** ran every required command locally; name-by-name programmatic diff of the shipped GRANT SQL vs the test sets (both directions, `/tmp/w23r3/grant_diff.py`); guard-step simulation over all 67 test files; verbatim-extraction proof of `run_loop` vs `git show 71bbf93:backend/worker.py`; read the full diffs of all three commits. No PG/docker/pip/git mutations (git read-only); probes under `/tmp/w23r3/`.
- **Local evidence:** `cd backend && python3 -m ruff check .` → **All checks passed**; `python3 -m ruff format --check .` → **133 files already formatted**; repo-root run (what the `backend-quality` job actually executes) → **All checks passed / 405 files already formatted**. `pytest tests/test_process_isolation.py -q` → **35 passed** (incl. the 3 new pinning regressions). `pytest tests/test_config.py -q` → **30 passed**. `pytest --collect-only -q` → **926 collected** (923 at `959bae0` + 3 pinning tests). `pytest tests/test_db_role_grants.py -q` → **1 skipped** (module-level skip, no PG in sandbox). `bash -n scripts/dev_db.sh scripts/ci_bootstrap_db.sh` → clean. `compileall` over app/worker/evaluator_worker/seed/tests → clean.

---

## 1. ruff — CLEAN (round-2 F2 closed)

Both gates green at `1806eee`:

- `backend/`: `ruff check .` exit 0; `ruff format --check .` exit 0 ("133 files already formatted").
- Repo root (the `backend-quality` job runs `ruff check .` / `ruff format --check .` without a working-directory, so scripts/ is included): exit 0, "405 files already formatted".
- Explicit per-file re-run over every file the program touched — `app/config.py`, `app/config_evaluator.py`, `app/db.py`, `app/routers/admin_gt.py`, `app/staff_app.py`, `evaluator_worker.py`, `worker.py`, `seed.py`, `tests/conftest.py`, `tests/test_db_role_grants.py`, `tests/test_gt_isolation.py`, `tests/test_process_isolation.py`, `tests/test_scoring.py`, `tests/test_seed_reset_safety.py` — **14/14 pass both check and format**.
- The round-2 format failures are individually resolved in the `1806eee` diff: `config.py:325` `_DEV_DB_ROLE_PASSWORDS` reflowed to a multi-line set (and `scheduler_dev` added), `evaluator_worker.py` pinning `SystemExit` reflowed, `staff_app.py:93/97` `raise RuntimeError(...)` unwrapped, `test_process_isolation.py` I001 import order + C416 (`{k: v for ...}` → `dict(base)`) fixed. Source-hygiene greps (TODO/Lorem/XXX over platform code, em-dash over frontend) → clean.

**Verdict: CLOSED.** `backend-quality` (ruff check + format) goes green.

## 2. Grant-test internal consistency — EXACT (round-2 B2/F1 closed)

Programmatic parse of the shipped evaluator_app GRANT statements in `scripts/dev_db.sh` (the Wave-3 block is **byte-identical** in `scripts/ci_bootstrap_db.sh` — re-verified by block diff) vs the test sets in `backend/tests/test_db_role_grants.py`, both directions:

| Set | dev_db.sh (effective) | test set | Diff |
|---|---|---|---|
| INSERT+UPDATE (12) | submissions, review_items, submission_scores, jobs, outbox_events, participant_pointers, participant_progress, artifact_manifests, execution_jobs, execution_leases, execution_capacity_state, submission_artifacts | `EVALUATOR_INSERT_UPDATE` (12) | **exact match** |
| INSERT-only (12) | score_ledger_entries, award_claims, submission_flag_results, leaderboard_snapshots, artifact_objects, artifact_materializations, execution_results, execution_provenance, execution_job_events, execution_output_index, judging_passes, judging_verdicts | `EVALUATOR_INSERT_ONLY` (12) | **exact match** |
| UPDATE-only | workspace_state, submission_artifacts, stages, teams, advisory_jobs, advisory_budget, execution_sessions (7 statements) | `EVALUATOR_UPDATE_ONLY` (6) | script-only: `submission_artifacts` — **deliberate normalization**, not drift: the SQL grants it UPDATE twice (once in the INSERT,UPDATE list, once in the UPDATE list); the test models the deduplicated privilege in `EVALUATOR_INSERT_UPDATE` with an explicit comment (test lines 80–87). Union check below proves equivalence. |
| DELETE-only | award_claims | `EVALUATOR_DELETE_ONLY` | **exact match** |
| gt_reader | gt_bugs, gt_aliases, gt_locations, gt_flags | `GT_READER_TABLES` | **exact match** |
| gt_author | gt_bugs, gt_locations, gt_aliases, gt_flags, gt_revisions | `GT_AUTHOR_TABLES` | **exact match** |

Union equivalence (what the catalog assertion `test_evaluator_app_write_set_is_exactly_the_traced_set` actually compares): script INSERT-privilege set (24 tables) == `EVALUATOR_INSERT_UPDATE | EVALUATOR_INSERT_ONLY` (24) — **True**; script UPDATE-privilege set (18) == `EVALUATOR_INSERT_UPDATE | EVALUATOR_UPDATE_ONLY` (18) — **True**. So `submission_artifacts` (INSERT+UPDATE) and `execution_sessions` (UPDATE-only, W23-R2-a B1) are both in exactly the right effective sets, and the INSERT canary for `execution_sessions` still asserts the denial.

**Default privileges:** both scripts carry the same 16 `ALTER DEFAULT PRIVILEGES` statements; the 7 new-role ones are: admin_api app-tables S/I/U/D; admin_api app-seq U/S/U; evaluator_app app-tables SELECT; evaluator_app app-seq U/S; **`ALTER DEFAULT PRIVILEGES IN SCHEMA gt REVOKE ALL ON TABLES FROM gt_author`**; audit tables I/S to admin_api+evaluator_app+gt_author; audit seq U/S to the same three. `test_default_privileges_mirror_the_explicit_grants` builds exactly this expected set — including **no** `(gt_author, gt, …)` rows (the REVOKE also cleans stale ACLs on kept dev volumes, closing R2's secondary point) and **no** gt_reader rows anywhere (also asserted separately by `test_gt_reader_gets_no_default_privileges`). The test's `pg_get_userbyid(d.defacluserid) = current_user` filter matches the grantor (pgadmin) that runs the bootstrap in both CI jobs and local dev.

**Verdict: CLOSED.** The round-2 "default-privilege drift" red path is gone; scripts ↔ tests ↔ matrix (re-synced: `submission_artifacts` in the INSERT+UPDATE row, `execution_sessions` UPDATE-only with the practice.py:225/234 trace, "gt_reader AND gt_author get NO default privileges in the gt schema") are back in three-way agreement.

## 3. CI path trace — COHERENT (green prediction)

- **Guard (~line 245):** simulated exactly (`for file in backend/tests/test_*.py; grep -q "$name" .github/workflows/ci.yml`) → **all 67 test files referenced, status 0**. The five called-out files: `test_db_role_grants.py`, `test_gt_isolation.py`, `test_seed_reset_safety.py`, `test_scoring.py` → `flow-and-workers` shard (ci.yml:130–132); `test_process_isolation.py` → dedicated `process-isolation` job (ci.yml:303, no DB needed — the 3 new pinning tests are string-only/SystemExit-before-connect; **35 passed locally**).
- **Shard ordering:** every shard: flag manifests → `bash scripts/ci_bootstrap_db.sh` (creates DB + all 7 roles with `*_dev` passwords → runs migrate.sh internally → grant block) → `migrate.sh` again (tracked no-op) → pytest, with job env `CI_PREPARED_DB: "1"`, `PGPORT: 5433`, `CI_DB: bughunt_test`. conftest's `_test_db` therefore skips re-bootstrap and the roles the per-role DSNs need (`admin_api:admin_api_dev`, `evaluator_app:evaluator_app_dev`, `gt_reader:gt_reader_dev`, `gt_author:gt_author_dev`, `gt_admin:gt_admin_dev`) all exist **before** pytest; `TEST_DB` defaults to `bughunt_test` (matches `CI_DB`) and `PGPORT` matches the 5433:5432 service mapping. The passwordless `pgadmin` ADMIN_DSN works under trust auth.
- **e2e job DSNs:** `DATABASE_URL_APP=app_api:app_api_dev`, `DATABASE_URL_GT=gt_admin:gt_admin_dev`, `DATABASE_URL_ADMIN=pgadmin` — all valid. Diffing both scripts vs `71bbf93`: the only REVOKEs added in Wave 3 are `REVOKE ALL … FROM admin_api` / `FROM evaluator_app` (idempotency for the NEW roles) and `ALTER DEFAULT PRIVILEGES IN SCHEMA gt REVOKE ALL ON TABLES FROM gt_author` — **gt_author's default ACL only**. gt_admin's table grants (`GRANT SELECT/INSERT/UPDATE/DELETE ON ALL TABLES IN SCHEMA gt`, plus its gt-schema default privilege) and every app_api/scheduler grant are untouched; the legacy `GRANT USAGE ON SCHEMA app` line was only *extended* with the two new roles. e2e's `uvicorn app.main:app` is the transitional combined app (explicitly kept working until Wave 4), `seed.py --reset` runs its TRUNCATE/gt DELETEs on the pgadmin owner connection and GT re-INSERTs on the gt_admin session (INSERT granted), and `python worker.py` is the unchanged legacy path (item 5).
- **vs base `80c7ddd`:** the full ci.yml delta is one shard-matrix line (`tests/test_db_role_grants.py` added, Wave 3) plus the Wave-1 `process-isolation` job (added earlier in the program, additive). No job definition, service, DSN, or gate that was green at base was modified or removed. `requirements*.txt` untouched → pip-audit/cache keys unaffected; bandit surface (`backend/app`) changes are string-parsing and test-only code; coverage margin: the only new uncovered app lines (~150 in `config.py`/`evaluator_worker.py`, exercised only by the deliberately no-coverage process-isolation job) sit against ~24k app LOC at an 84% measured baseline vs an 80% gate — no realistic risk.

**CI-green prediction for the PG shards: GREEN.** Reasoning: the two round-2 red paths are precisely fixed — (a) `test_default_privileges_mirror_the_explicit_grants` now expects exactly what the bootstrap's ALTER DEFAULT PRIVILEGES produces on a fresh service container (name-by-name simulation, both directions, empty symmetric difference); (b) ruff format failures are resolved file-by-file. Every other grant assertion's expected set matches the shipped SQL exactly (§2), the roles/passwords/ordering the tests rely on are created by the pre-pytest bootstrap step, and the flow-and-workers shard's other files were green at `959bae0`'s equivalent set (their wave-3 adjustments — `test_scoring` app-session read, `test_seed_reset_safety` gt_admin repoint, conftest gt_author identity — all trace to valid grants). Residual risk is only what a DB-less sandbox cannot remove: the grant matrix is verified by static/diff analysis plus the author's reported 65-pass local run, not by executing PostgreSQL here.

## 4. conftest GT identity coverage — COMPLETE

conftest's in-process GT engine is `gt_author:gt_author_dev` (`GT_URL`, conftest.py:56) — `SELECT/INSERT/UPDATE` on gt_bugs/gt_locations/gt_aliases/gt_flags/gt_revisions + audit INSERT/SELECT + entries_seq USAGE/SELECT. Every `gt_session` user in tests:

| File | GT operations on the in-process engine | Fit under gt_author |
|---|---|---|
| `tests/test_scoring.py` | INSERT `gt.gt_flags` (fixture); SELECT `gt.gt_flags` | ✅ (the app-table read was correctly moved to `app_session`, W23-R1-b B2) |
| `tests/test_admin_challenge_scoring.py` | SELECTs on gt_bugs / gt_locations / gt_aliases (joins) | ✅ read-only |
| `tests/test_storage_sessions.py` | SELECT + INSERT `gt.gt_flags` (rollback probe) | ✅ |
| `tests/test_evaluator_handlers.py` | INSERT `gt.gt_bugs`, `gt_aliases`, `gt_locations`, `gt_flags` (synthetic fixtures) | ✅ |
| `tests/test_review_second_review.py` | SELECT `gt.gt_bugs` | ✅ |
| `tests/test_process_isolation.py` | no role-bound GT DB work — the refs are the raise-without-init subprocess probe and the import-allowlist AST scan | ✅ N/A |
| `tests/conftest.py` | engine init itself | — |

Every `DELETE`/`TRUNCATE` on gt tables in the suite is a **denial probe** (wrapped in `pytest.raises(InsufficientPrivilege)` in test_gt_isolation/test_db_role_grants) — none expects success. The app code these tests drive in-process also fits: seed's GT writes are INSERT-only into the five tables (gt DELETEs during `--reset` run on the pgadmin owner session — seed.py:623–637 comment + code), `admin_gt` handlers INSERT gt_bugs/gt_locations/gt_aliases/gt_flags + UPDATE gt_flags + `audit_write` (audit grants present), evaluator/evaluator_level/models_gt reference only the four read tables (gt_test_cases/gt_revisions appear solely as ORM class names, never queried by the evaluator). `flow_helpers.py` reads the organizer JSON manifest only. `test_seed_reset_safety`'s `GT_ADMIN_DSN` repoint is deliberate and documented: its TRUNCATE-guard probe targets the frozen legacy gt_admin role (kept until the Wave 5 revocation), not the test-process identity. The narrower identities (gt_reader/gt_admin/evaluator_app/admin_api) are proven by direct per-role psycopg connections in test_db_role_grants/test_gt_isolation, which is the correct division of labor.

**Verdict: SATISFIED.**

## 5. worker.py legacy path — UNCHANGED SEMANTICS (extraction + wiring only)

`git diff 71bbf93:backend/worker.py 1806eee:backend/worker.py`, plus a mechanical verbatim proof:

- **`run_loop()` extraction is verbatim:** the loop body (signal handlers, handler log, REM-021 advisory leader lock, lease recovery, scans, REM-070 drain, `_on_shutdown()`) extracted from old `main()` compares **33/33 lines identical** after normalization. Only the `def` line + docstring are new.
- **Legacy `main()` behavior unchanged:** same `get_evaluator_settings().database_url_gt` env read, same fail-fast SystemExit when `DATABASE_URL_GT` is missing, same `validate_gt_dsn_for_production(..., "bughunt-evaluator")`, same `init_gt_engine(gt_url, "bughunt-evaluator")`, and the app side stays on the import-time default engine (app_api DSN from env) — the comment marks Wave 4 as the retirement point. The only textual change in the moved block is a `raise SystemExit(...)` line-wrap (formatting).
- **The single behavioral delta is deliberate evaluator wiring:** `_try_acquire_leader_lock` now reads `db.app_engine` at call time instead of a frozen `from app.db import app_engine` import binding. For the legacy process (which never rebinds) `db.app_engine` **is** the import-time engine — identical behavior; for `evaluator_worker.py` it makes the leader lock connect as evaluator_app. The evaluator entrypoint itself wires correctly: EvaluatorSettings → fail-fast on missing `DATABASE_URL_APP`/`DATABASE_URL_GT` → production validators for both DSNs → `dsn_has_identity_override` rejection (`?user=`/`?username=`, fail-closed on unparseable) → role pin to exactly `evaluator_app`/`gt_reader` (names only in errors) → `db.init_app_engine` + `init_gt_engine` before a late `import worker` → `worker.run_loop()`.

**Verdict: SATISFIED.**

---

## Round-2 finding closure summary

| Round-2 finding | Status in `1806eee` |
|---|---|
| R2-a B1 / R2-b — evaluator_app missing UPDATE on `app.execution_sessions` | **CLOSED** (both scripts UPDATE-only list + `EVALUATOR_UPDATE_ONLY` + matrix re-sync; INSERT canary kept) |
| R2-a B2 / R2-b F1 — gt_author default-privilege test contradiction (PG-shard red) | **CLOSED** (test expects no gt_author/gt rows; explicit `ALTER DEFAULT PRIVILEGES … REVOKE` added to both scripts for kept volumes) |
| R2-a M1 / R2-b — pinning bypass via `?user=` + missing regression tests | **CLOSED** (`dsn_has_identity_override` rejection in evaluator_worker; `_dsn_role` percent-decodes; 3 regression tests, 35/35 pass locally) |
| R2-a M2 / R2-b F2 — DB_ROLE_MATRIX stale; ruff format failures; `scheduler_dev` sentinel | **CLOSED** (matrix re-synced to shipped SQL; ruff check+format clean repo-wide; `scheduler_dev` in `_DEV_DB_ROLE_PASSWORDS`) |
| R2-b Min-2 (compose db-init syncs only legacy role passwords) & R1-M2-2nd-half (no behavioral evaluator_app run) | **Not addressed — carried open**, inert until Wave 4 wires `evaluator_worker.py` into compose/CI; not blockers for this round's mandate, flag for Wave 4/5. |

## Overall verdict: **SATISFIED**

All five verification items pass at `1806eee`; the round-2 blockers and majors are closed with scripts/tests/matrix in three-way agreement; the CI workflow traces green end to end (predicted PG-shard green, with the caveat that the grant matrix is verified statically + by the author's local PG run, since this sandbox has no PostgreSQL).
