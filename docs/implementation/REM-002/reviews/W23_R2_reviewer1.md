# REM-002 Waves 2+3 — Review 2, Reviewer 1 (security, fresh context)

- **Task ID:** W23-R2-a
- **Reviewer:** Code-review agent 1 (security, no prior context)
- **Scope:** verification of the round-1 fix commit `959bae0` against Waves 2 (`71bbf93`) + 3 (`bb7c1cb`), then a fresh adversarial pass over the whole Wave 3 grant surface
- **Governing spec:** `docs/implementation/REM-002/SPEC.md` §4 (inv. 4/5/6), §5.3–§5.4, §7, §9; matrix `docs/implementation/REM-002/DB_ROLE_MATRIX.md`
- **Verdicts:** **Wave 2: SATISFIED. Wave 3: NOT SATISFIED** (2 blockers, 2 majors)

---

## Part 1 — Round-1 fix verification (commit 959bae0)

| # | Round-1 finding | Fix shipped | Verdict |
|---|---|---|---|
| B1 (R2) | `GRANT USAGE ON SCHEMA app` missing for admin_api/evaluator_app | `GRANT USAGE ON SCHEMA app TO app_api, gt_admin, scheduler, admin_api, evaluator_app;` in dev_db.sh:163 + ci_bootstrap_db.sh:108 (grant blocks byte-identical, verified by diff); new test `test_new_app_roles_have_schema_usage` probes both DSNs | **CLOSED** |
| B1/M1 (convergent) | evaluator_app missing INSERT on `app.submission_artifacts` | Moved into the INSERT,UPDATE list (dev_db.sh:243 / ci_bootstrap:185); `EVALUATOR_INSERT_UPDATE` updated (test_db_role_grants.py:46-59); behavioral INSERT probe now parametrized over it | **CLOSED in scripts+tests. NOT CLOSED in the matrix** — see W23-R2-M2 |
| B2 (R2) | test_scoring read an app table via gt_session | gt_session block deleted, replaced by an explanatory comment; app reads stay on the app session (test_scoring.py:544-555) | **CLOSED** |
| M1 (R1) | evaluator identity not pinned (could boot as app_api) | Pin block added to `evaluator_worker.main()` (evaluator_worker.py:68-87): both DSN roles must be exactly `evaluator_app`/`gt_reader`, checked unconditionally (dev too); app DSN production validation added | **NOT CLOSED** — the pin is bypassable by a crafted DSN (W23-R2-M1) and has **no regression test** (round-1 action #3 explicitly required one; reviewer 2's fix list required one too; neither `test_config.py` nor `test_process_isolation.py` mentions `validate_app_dsn_for_production`/`_dsn_role`/pinning) |
| M2 (R2) | dev-password sentinels missing for new roles; app DSN unvalidated in evaluator | `_DEV_DB_ROLE_PASSWORDS` extended to all four new roles (config.py:325); `validate_app_dsn_for_production` (config.py:424-439) wired into evaluator_worker.py:73-77 | **PARTIALLY CLOSED** — `scheduler_dev` is still absent from the sentinel set (both scripts still create + password-sync `scheduler`; "every runtime role's dev password" is therefore not true); no regression test |
| m1 (R1) | execution_sessions over-grant (INSERT) | INSERT removed, canary `test_evaluator_app_cannot_insert_execution_sessions` added | **NOT CLOSED — over-corrected into a missing UPDATE grant** (W23-R2-B1, regression introduced by this fix) |
| m2 (R1) | gt_author future-table default privileges | `ALTER DEFAULT PRIVILEGES IN SCHEMA gt … TO gt_author` deleted from both scripts (replaced by a comment) | **NOT CLOSED — scripts now contradict the shipped test and the matrix** (W23-R2-B2); also not revoked for already-bootstrapped databases |
| m3/m4, W2-2 | admin_gt.py stale gt_admin docstring; advisory_provider_registry matrix wording | Docstring fixed (admin_gt.py:74); matrix line 37 corrected | **CLOSED** |
| W3-Min-1 (R2) | `init_app_engine` does not dispose the replaced engine | Disposal added (db.py:96-110), guarded, never blocks boot | **CLOSED** |
| W3-Min-3 (R2) | unreachable rollback in test_gt_reader_cannot_write | Removed with an explanatory comment (test_gt_isolation.py:164-171) | **CLOSED** |

Local run: `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_db_role_grants.py -q` → **62 passed, 1 skipped** (grant module skips: no PG in sandbox — expected). `bash -n scripts/dev_db.sh scripts/ci_bootstrap_db.sh` → clean. Wave-3 grant blocks byte-identical between the two scripts (diff of dev_db.sh:206-301 vs ci_bootstrap_db.sh:148-243 → empty).

---

## Part 2 — Fresh adversarial pass over the Wave 3 grant surface

Method: AST call-graph probe (209 functions reachable from `run_loop`, `_on_shutdown`, the leader scans, and all 11 `@jobs.handler` handlers) + per-fragment SQL extraction, cross-checked against a repo-wide raw-SQL grep and manual caller verification of every suspicious table (probes in /tmp/w23r2/). ORM writes (`session.add`) checked separately — they exist in exactly two places (scoring.py:117 ScoreLedgerEntry, scoring.py:283 LeaderboardSnapshot), both granted.

### W23-R2-B1 (BLOCKER) — Missing grant: evaluator_app has NO UPDATE on `app.execution_sessions`, but the worker leader cycle SELECTs it FOR UPDATE (and UPDATEs it) on two default-enabled paths

- **The code that needs it:** `app/execution/practice.py:220-238 destroy_sessions_for_workspace` executes `SELECT session_id, state FROM app.execution_sessions WHERE workspace_id = … AND state IN ('queued','active') FOR UPDATE` (practice.py:225-226) plus `UPDATE app.execution_sessions SET state='destroyed' …` (practice.py:234). `SELECT … FOR UPDATE` requires the UPDATE privilege at plan time regardless of matching rows (the repo's own `test_evaluator_app_can_row_lock_stages_and_teams` relies on exactly this equivalence).
- **Worker-reachable chain A (default-enabled):** worker.py:163 → `workspace_submissions.scan_and_submit_fenced()` (:643) → `submit_workspace_level(trigger="auto")` (:688) → destroy call at workspace_submissions.py:400-402. `submit_workspace_level` is the canonical fenced L3/L4 transaction; the destroy is on its main path, behind no flag (`flag_auto_submit_enabled` ceiling is None → default ON, feature_flags.py:41). Under evaluator_app the FOR UPDATE is denied → the whole fenced submission transaction aborts → deadline auto-submit fails for every L3/L4 workspace, every cycle, forever (per-target try/except contains the blast radius but never heals it).
- **Worker-reachable chain B:** worker.py:173 → `artifacts.scan_materializations()` → `materialize_submission` → `mark_submission_frozen` (artifacts.py:456) → destroy call at workspace_submissions.py:610-612 (whenever the submission has a workspace_id — the L3/L4 case) → same denial → artifact materialization/freezing never completes → the §9 two-pass judging that depends on frozen artifacts stalls.
- **The shipped grant:** nothing at all on `execution_sessions` — 959bae0 removed it from the INSERT,UPDATE list (dev_db.sh:245-247 documents "the worker never INSERTs them", which is true for INSERT and silent about UPDATE). bb7c1cb had INSERT+UPDATE, so **this is a regression introduced by the round-1 fix**: the m1 over-privilege removal was based on an INSERT-only trace and dropped a needed UPDATE.
- **Locked in as "correct" by the tests:** `test_evaluator_app_write_set_is_exactly_the_traced_set` asserts UPDATE exactly equals `EVALUATOR_UPDATE_SET` (no execution_sessions) and the new canary asserts INSERT is denied — the defect is test-asserted, same aggravator as round-1 W3-M2. Latent until Wave 4 wiring (nothing runs evaluator_worker today), same latency round-1 B1 had.
- **Fix:** add `app.execution_sessions` to the UPDATE-only list in BOTH scripts + `EVALUATOR_UPDATE_ONLY` in test_db_role_grants.py + DB_ROLE_MATRIX.md (same PR per the matrix rule). Keep the INSERT canary — INSERT is genuinely HTTP-only (`admit_session` ← routers/execution.py:85; `issue_session_lease` UPDATE ← routers/execution.py:113 and `queue_practice_command` FOR UPDATE ← routers/execution.py:141 are HTTP-only too — verified, no worker callers).

### W23-R2-B2 (BLOCKER) — The gt_author default-privilege removal contradicts the shipped grant test: `test_default_privileges_mirror_the_explicit_grants` fails on any real PostgreSQL

- 959bae0 deleted `ALTER DEFAULT PRIVILEGES IN SCHEMA gt GRANT SELECT, INSERT, UPDATE ON TABLES TO gt_author;` from both scripts (dev_db.sh:295-298 / ci_bootstrap_db.sh:237-240, now a comment), but **did not touch the test**: test_db_role_grants.py:576-577 still builds `expected` with `("gt_author","gt","r",{SELECT,INSERT,UPDATE})`. On a fresh CI service container (ci.yml:132 runs this file; ci.yml:200 bootstraps with the current script; no migration creates default privileges — grep verified), `actual` from `pg_default_acl` cannot contain those tuples → `assert actual == expected` fails ("default-privilege drift: missing={('gt_author','gt','r','SELECT'),…}") → **PG-shard CI red**, invisible in the no-PG sandbox. Same failure class as round-1 B1: the fix changed one artifact of the mandated same-PR trio (scripts) and not the others.
- **Secondary (same root):** the removal is not enforced on re-used databases — there is no `ALTER DEFAULT PRIVILEGES IN SCHEMA gt REVOKE ALL ON TABLES FROM gt_author;`, so any database bootstrapped between bb7c1cb and this fix (dev clusters, compose kept volumes — the script's own header advertises re-running against a kept volume) **retains** the gt_author default ACL indefinitely. The scripts apply REVOKE-then-GRANT for exactly this reason everywhere else (dev_db.sh:174-176, 193-199); the stated intent ("gt_author gets NO default privileges on future gt tables") is only true on fresh databases.
- **Fix:** decide the intended end state; if "no defaults" is intended: (a) add the REVOKE line to both scripts, (b) delete the gt_author/gt rows from the test's `expected`, (c) fix DB_ROLE_MATRIX.md:45 which still documents "gt_author gt S/I/U" as a default privilege.

### W23-R2-M1 (MAJOR) — Identity pinning is bypassable: a DSN query parameter overrides the connection role while `_dsn_role` still reports the pinned name

- Probe (SQLAlchemy 2.1.9, the installed version): for `postgresql+psycopg://evaluator_app:pw@host/db?user=app_api`, `_dsn_role()` returns `evaluator_app` → **pin passes**, but the engine's effective connect args are `{'host':'host','dbname':'db','user':'app_api','password':'pw'}` — the PG dialect's `create_connect_args` does `opts.update(url.query)`, so the query string **overrides the username**. The evaluator would silently run as broad `app_api` — precisely the wrong-identity boot the pin exists to prevent. `user=` is a documented libpq URI component, so this is a realistic DSN form, not a purely synthetic one. The production sentinel check does not catch it (a real app_api password is not a `*_dev` sentinel).
- Fix options: reject DSNs whose query contains `user`/`role` keys (fail-closed, one line), or verify the effective identity via `engine.dialect.create_connect_args(engine.url)` after engine construction.
- **No regression tests exist** for the pin or for `validate_app_dsn_for_production` (round-1 required actions 3/4 both asked for tests; a refactor or removal of the pin block would pass the entire suite today).
- Parsing edge cases probed (all fail-closed, non-exploitable, noted for completeness): percent-encoded username (`evaluator%5Fapp` — urlsplit does not decode, SQLAlchemy does → pin fails on a legitimately-encoded DSN, availability nit); multiple `@` in netloc (pin passes, connect fails on a garbage host — no role confusion); empty username / unparseable DSN → "an unparseable DSN" exit ✓; uppercase role name → pin fails (PG roles are case-sensitive anyway) ✓; `?options=-c role=…` cannot escalate (evaluator_app is member of nothing — bootstrap creates no memberships) ✓.

### W23-R2-M2 (MAJOR) — DB_ROLE_MATRIX.md is stale: it no longer "matches the shipped grant SQL byte-for-byte" (its own header), and the fix commit's claim "grant tests + matrix updated" is false

- Line 25-26 still lists `execution_sessions` in the **INSERT+UPDATE** set and omits `submission_artifacts`; line 31-32 still lists `submission_artifacts` as **UPDATE-only**; line 45 still documents gt_author gt S/I/U **default privileges** (removed). The matrix header mandates that any grant change updates "THIS document plus both scripts plus the tests, in the same PR" — round-1's B1/M1 fix list said the same. The scripts and tests were updated; the document was not. The matrix is the coordination artifact Wave 5 revocation and future grant reviews rely on; as shipped it describes a *different* (and partly more privileged) boundary than the database enforces.
- Fix: rewrite lines 25-26/31-32 (submission_artifacts → INSERT+UPDATE, execution_sessions → per B1 resolution), line 45 (no gt_author defaults), same PR as the B1/B2 grant changes.

### Fresh-pass verification of the rest of the write set — no other mismatches

Every shipped grant has a traced code path and every worker-reachable write has a grant, table-by-table: INSERT+UPDATE (12: submissions, review_items, submission_scores, jobs, outbox_events, participant_pointers, participant_progress, artifact_manifests, execution_jobs, execution_leases, execution_capacity_state, submission_artifacts ✓); INSERT-only (12 ✓ incl. leaderboard_snapshots via `save_snapshot` ORM → `refresh_leaderboard` handler); UPDATE-only (workspace_state, stages [data UPDATE evaluator.py:915 + FOR SHARE locks :147/:303/:394/:641/:720], teams [FOR UPDATE locks evaluator.py:312, scoring.py:370 — no data update], advisory_jobs/advisory_budget [scan_advisory, flag-gated leader path] ✓); DELETE award_claims (evaluator.py:517-area apply_review_outcome) ✓; sequences USAGE/SELECT only (nextval `audit.entries_seq` only; no setval anywhere in worker code) ✓. Row-lock inventory across all worker-reachable modules: every locked table is granted UPDATE **except** `execution_sessions` (B1). No over-privilege found (the previous one, execution_sessions INSERT, was the only one and was removed). gt_reader = exactly the four tables the evaluator reads (whole-app grep of `gt.` SQL: evaluator.py + evaluator_level.py touch only gt_bugs/gt_aliases/gt_locations/gt_flags; admin_gt.py touches only the four authoring tables; seed adds gt_revisions — exactly gt_author's five) ✓.

### Secrets scan — VERIFIED

Diff-wide scan of 959bae0 and the current grant-bearing files: only `*_dev` defaults, psql `:'variable'` placeholders, and env-var *names*. No hosts, no production credentials, no DSNs beyond dev sentinels. (Nano-gap: `scheduler_dev` missing from `_DEV_DB_ROLE_PASSWORDS` — see M2 verdict.)

### Notes

- **W23-R2-n1 (NOTE):** STATUS.md still shows Waves 2/3 as PENDING with "Next action: Agent B/C implement", and WAVE_LOG.md has no Wave 2/3 records, despite three shipped commits. Presumably wave-close bookkeeping, but spec §13 wants honest status; "IN REVIEW" would be accurate today.
- **W23-R2-n2 (NOTE):** Wave 2 surface untouched by 959bae0 except the admin_gt.py docstring (fix W2-2/m3). Round-1's Wave 2 verification (verbatim AST moves, boundary tests) remains valid; nothing new against Wave 2.
- The new canary/USAGE tests and the fixed test_scoring read are correctly formed; the local 62-pass/1-skip run matches the commit's evidence.

---

## Required next actions (blocking Wave 3 sign-off)

1. **W23-R2-B1:** grant UPDATE (only) on `app.execution_sessions` to evaluator_app — both scripts + `EVALUATOR_UPDATE_ONLY` + matrix (keep the INSERT canary).
2. **W23-R2-B2:** reconcile the gt_author default-privilege removal: add the REVOKE for re-used databases, fix the test's `expected` set, fix matrix line 45.
3. **W23-R2-M1:** close the `?user=` pin bypass (reject role-bearing query params or verify effective connect args) + add regression tests for the pin and `validate_app_dsn_for_production`.
4. **W23-R2-M2:** update DB_ROLE_MATRIX.md lines 25-26/31-32/45 to the actual shipped SQL (same PR as 1-2).
5. Add `scheduler_dev` to `_DEV_DB_ROLE_PASSWORDS`; add the missing regression tests; consider percent-decoding in `_dsn_role`.
6. Re-run the PG-backed grant suite (CI or local dev_db) — the sandbox skip is exactly what hid B2.

---

## Files inspected

`git show 959bae0` (full), `git show 71bbf93`/`bb7c1cb` (spot), `git diff bb7c1cb 959bae0 -- DB_ROLE_MATRIX.md`; scripts/dev_db.sh, scripts/ci_bootstrap_db.sh, scripts/migrate.sh (grant scan), backend/migrations (GRANT/DEFAULT-PRIVILEGES scan); backend/evaluator_worker.py, backend/worker.py, backend/app/{config,config_evaluator,db,db_gt}.py, backend/app/routers/{admin_gt,execution}.py, backend/app/{evaluator,evaluator_level,scoring,jobs,artifacts,artifact_lifecycle,auto_submit,workspace_submissions,workspace,flow,level_domain,feature_flags,audit,models_app}.py, backend/app/execution/{control,practice,judging,advisory}.py; backend/tests/{test_db_role_grants,test_process_isolation,test_config,test_scoring,test_gt_isolation}.py, backend/tests/conftest.py; .github/workflows/ci.yml; docs/implementation/REM-002/{SPEC.md,DB_ROLE_MATRIX.md,STATUS.md,WAVE_LOG.md}; reviews W23_R1_reviewer1/2.md.

## Probes run (under /tmp/w23r2/)

1. `write_set.py`/`write_set2.py` — AST call-graph (209 reachable functions, 11 handler seeds) + SQL write/lock/sequence extraction vs shipped grants → the execution_sessions UPDATE mismatch; everything else covered.
2. Raw-SQL greps: UPDATE/INSERT/DELETE per table in all worker-reachable modules; full FOR UPDATE/FOR SHARE inventory; ORM `session.add` inventory; gt-schema SQL inventory (reader/author minimality).
3. Caller verification for `destroy_sessions_for_workspace`, `admit_session`, `issue_session_lease`, `queue_practice_command`, `record_practice_completion`, `save_snapshot`, `mark_submission_frozen` (worker vs HTTP ownership).
4. `pin_probe3.py` — `_dsn_role` vs SQLAlchemy `make_url`/`create_connect_args` on 13 crafted DSNs (bypass + fail-closed edge cases).
5. Grant-block byte-diff between the two scripts; secrets scan of the fix diff.
6. `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_db_role_grants.py -q` → **62 passed, 1 skipped**; `bash -n` both scripts → clean.

*No code changes were made; no git state was modified. This report is the only file created.*
