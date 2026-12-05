# REM-002 Wave 3 — Review 3, Reviewer 1 (security, fresh context)

- **Task ID:** W23-R3-a
- **Reviewer:** Code-review agent 1 (security, no prior context)
- **Scope:** verification of the round-2 fix commit `1806eee` ("execution_sessions UPDATE, pinning hardening, CI-format fixes") against Wave 3 (`bb7c1cb` + `959bae0`), then a fresh adversarial sweep of the evaluator_app grant surface vs the actual worker-reachable SQL, plus a scan for anything NEW introduced by `1806eee`.
- **Governing spec:** `docs/implementation/REM-002/SPEC.md` §4 (inv. 4/5/6), §5.3–§5.4, §7, §9; matrix `docs/implementation/REM-002/DB_ROLE_MATRIX.md`
- **Verdicts:** all 5 prior OPEN items **CLOSED**; fresh sweep clean (no over/under-privilege, no new security issue). **Wave 3: SATISFIED** (2 nano doc nits + 1 residual minor test gap noted, none blocking).

---

## Part 1 — Per-item verification of the round-2 OPEN list (commit 1806eee)

### 1. evaluator_app UPDATE (not INSERT) on app.execution_sessions — **CLOSED**

- **SQL:** `GRANT UPDATE ON TABLE app.workspace_state, app.submission_artifacts, app.stages, app.teams, app.advisory_jobs, app.advisory_budget, app.execution_sessions TO evaluator_app;` — dev_db.sh:256-259 and ci_bootstrap_db.sh:198-201. `execution_sessions` appears in NO other grant statement (INSERT list dev_db.sh:250-255/ci:192-197 excludes it). The two Wave-3 grant blocks remain **byte-identical** (diff of dev_db.sh:206-304 vs ci_bootstrap_db.sh:148-246 → empty, re-verified at HEAD).
- **Justification re-traced and confirmed:** `destroy_sessions_for_workspace` (execution/practice.py:220-240) executes `SELECT session_id, state FROM app.execution_sessions … FOR UPDATE` (statement at :225, `FOR UPDATE` on :226) and `UPDATE app.execution_sessions SET state='destroyed' …` (:234) — the line numbers cited in the scripts' new comment are exact. Worker-reachable chain A: worker.py:163 → `scan_and_submit_fenced()` (workspace_submissions.py:643, default-ON `flag_auto_submit_enabled`, per-target try/except) → `submit_workspace_level(trigger="auto")` (:688) → destroy at :400-402. Chain B: worker.py:173 → `artifacts.scan_materializations()` (:500, selects `workspace_id IS NOT NULL` so the destroy branch is certain, not incidental) → `materialize_submission` (:533) → `mark_submission_frozen` (:456) → destroy at workspace_submissions.py:610-612. `SELECT … FOR UPDATE` needs UPDATE at plan time; both chains run on `app_session()`, rebound to evaluator_app by `evaluator_worker.main` → `db.init_app_engine`. INSERT stays correctly denied: the only INSERT (`admit_session`, practice.py:193) has exactly one caller — routers/execution.py:85 (HTTP/app_api); `issue_session_lease` (:243) and `queue_practice_command` (:322) likewise HTTP-only.
- **Tests:** `EVALUATOR_UPDATE_ONLY` now includes `execution_sessions` (test_db_role_grants.py:88-95) with an accurate comment; the INSERT canary `test_evaluator_app_cannot_insert_execution_sessions` (:400-405) still asserts denial; `test_evaluator_app_write_set_is_exactly_the_traced_set` derives from the sets, so the UPDATE grant is now positively asserted (18-table UPDATE set incl. execution_sessions, probed per-table by `test_evaluator_app_can_update_write_set`).

### 2. Default-privilege test + explicit REVOKE — **CLOSED**

- **Test:** `test_default_privileges_mirror_the_explicit_grants` (test_db_role_grants.py:568-592) no longer builds any `("gt_author","gt",…)` tuple — the gt_author/gt rows were deleted and replaced by a comment explaining the W23-R2 B2 decision; the expected set now matches the shipped default-privilege statements exactly (admin_api app S/I/U/D + seq U/S/U; evaluator_app app SELECT + seq U/S; admin_api/evaluator_app/gt_author audit I/S + seq U/S; nothing for gt_reader or gt_author in gt). I re-derived the expected set from the SQL line by line — exact match, including no stray extras.
- **Scripts:** both carry `ALTER DEFAULT PRIVILEGES IN SCHEMA gt REVOKE ALL ON TABLES FROM gt_author;` (dev_db.sh:297, ci:239), executed as pgadmin — the same role that granted the stale ACL on bb7c1cb-era databases, so kept dev volumes lose it on re-run (the scripts' own re-runnability contract). A REVOKE of a non-existent default ACL is a no-op on fresh CI containers, so it cannot break the fresh-DB path; an empty defacl entry (if one were created) yields zero `aclexplode` rows, so the test is unaffected either way.

### 3. Identity pinning hardening — **CLOSED**

- **Code:** `dsn_has_identity_override` (config.py:462-471) parses the DSN query with `parse_qsl(keep_blank_values=True)`, flags `user`/`username` case-insensitively, and fails CLOSED on an unparseable query. `evaluator_worker.main` rejects an override on EITHER DSN before the role comparison (evaluator_worker.py:78-84), then pins `_dsn_role(app/gt) == evaluator_app/gt_reader` (:85-96). `_dsn_role` (config.py:451-459) now `unquote`s the username.
- **Premise re-verified against the installed SQLAlchemy 2.1.9** (probe `/tmp/w23r3/eff_args2.py`): for `…evaluator_app:pw@h/db?user=app_api`, the psycopg dialect's `create_connect_args` yields `user='app_api'` while the URL username is `evaluator_app` — the bypass was real and is now rejected outright. Probe of 10 crafted DSNs (`/tmp/w23r3/pin_probe.py`): `?user=`, `?username=`, `?User=`, bare `?user` → DENY; percent-encoded `evaluator%5Fapp` → pin passes AND the effective connect user is `evaluator_app` (pin and reality now agree — decoding closed the availability nit without opening a bypass); encoded wrong role `app%5Fapi` → DENY; `?options=-c role=…` cannot escalate (no role memberships exist anywhere in scripts/migrations — grep for `GRANT <role> TO` is empty, so SET ROLE from evaluator_app is denied by PG itself).
- **Tests:** the three required regression tests exist in test_process_isolation.py:705-739 — `test_evaluator_pinning_rejects_wrong_app_role` (boots `evaluator_worker.main()` with an app_api DSN → `SystemExit "identity pinning failed"`), `test_evaluator_pinning_rejects_identity_override_query` (user/username true; options/plain false), `test_evaluator_pinning_decodes_percent_encoded_roles` (evaluator%5Fapp → evaluator_app; app%5Fapi → app_api; unparseable → ""). They pass locally.

### 4. scheduler_dev sentinel — **CLOSED**

- `_DEV_DB_ROLE_PASSWORDS` (config.py:325-333) now holds all seven: app_api_dev, gt_admin_dev, admin_api_dev, evaluator_app_dev, gt_reader_dev, gt_author_dev, **scheduler_dev** — matching the seven roles both bootstrap scripts create and password-sync (dev_db.sh:105-146, ci_bootstrap_db.sh:40-92). "Every runtime role's dev password is a production sentinel" is now true; the sentinel check itself is exercised by `test_production_rejects_dev_database_role_password_on_any_host` (test_config.py:116-122, incl. wrong-role-password and percent-encoded cases).

### 5. DB_ROLE_MATRIX.md re-sync — **CLOSED**

One-by-one programmatic comparison (probe `/tmp/w23r3/matrix_vs_sql.py`), SQL ↔ matrix ↔ test-sets:

| Set | SQL | Matrix | Test | Verdict |
|---|---|---|---|---|
| INSERT+UPDATE | 12 | 12 | 12 | exact match (incl. submission_artifacts) |
| INSERT-only | 12 | 12 | 12 | exact match |
| UPDATE-only (effective) | 6 | 6 | 6 | exact match (incl. execution_sessions) |
| DELETE | award_claims | award_claims | award_claims | exact match |

- The stale `execution_sessions`-in-INSERT+UPDATE and `submission_artifacts`-as-UPDATE-only entries are gone; line 26 now documents the submission_artifacts worker INSERT chain; lines 31-32 document the execution_sessions UPDATE-only rationale (practice.py:225/234, HTTP-only INSERT).
- The default-privileges bullet (line 45) now states gt_reader AND gt_author get NO gt defaults, names the explicit `ALTER DEFAULT PRIVILEGES IN SCHEMA gt REVOKE ALL ON TABLES FROM gt_author`, and its grant list matches the 16 shipped `ALTER DEFAULT PRIVILEGES` statements exactly (verified against the extracted statement list).
- **Nano nit (new in 1806eee):** the UPDATE-only header label says "7" while listing 6 tables — the 7 counts the literal SQL UPDATE statement's entries (which redundantly re-list submission_artifacts). Table lists are correct; the count label is off-by-one/confusing. Cosmetic.

---

## Part 2 — Fresh adversarial sweep: evaluator_app grants vs worker-reachable SQL

Method: AST by-name call-graph from the worker's reachable roots (run_loop, _on_shutdown, the 6 leader scans, all job handlers — 181 reachable functions) + raw-SQL extraction (INSERT/UPDATE/DELETE/FOR UPDATE/FOR SHARE/nextval/setval) + a repo-wide app-schema write inventory + ORM `session.add` inventory + per-suspect caller verification (probes `/tmp/w23r3/write_sweep.py`, `allwrites.py`, `callers.py`, `callers2.py`, `enclosing*.py`, `locks.py`).

**Every worker-reachable write and row-lock maps to a granted privilege:**

- INSERT+UPDATE (12) each have a live worker path (submissions: auto_submit.py:270 INSERT / artifacts.py:564+ UPDATE; review_items, submission_scores, jobs, outbox_events, participant_pointers/progress via flow.py, artifact_manifests, execution_jobs/leases/capacity_state via control.py, submission_artifacts via level_domain.py:149 INSERT + artifact_lifecycle.py:76 / auto_submit.py:300 UPDATE).
- INSERT-only (12) all traced (score_ledger_entries + leaderboard_snapshots via ORM `session.add` in scoring.py:99/283 ← refresh_leaderboard handler evaluator.py:1013; award_claims scoring.py:190; submission_flag_results evaluator_level; artifact_objects/materializations artifacts.py; execution_results/provenance/job_events/output_index control.py + practice.py:482; judging_passes/verdicts judging.py:184/379).
- UPDATE-only (6) all traced (workspace_state workspace_submissions.py:393/602; stages evaluator.py:915 + locks :147/:247/:303/:394/:641/:720; teams locks evaluator.py:312, scoring.py:370; advisory_jobs/advisory_budget scan_advisory + _record_provider_outcome; execution_sessions practice.py:234 + locks :226/:347).
- DELETE: exactly one worker statement (award_claims, evaluator.py:517) ✓. Row-lock inventory across all worker modules: every locked table (stages, teams, jobs, outbox_events, participant_pointers, submissions, workspace_state, execution_jobs/leases/capacity_state/sessions, advisory_jobs/budget) holds UPDATE ✓. Sequences: only `nextval('audit.entries_seq')` (USAGE/SELECT granted); **no setval anywhere** ✓. No TRUNCATE ✓.

**Every non-granted write is provably NOT worker-reachable** (caller-verified):

| Table / op | Site | Owner |
|---|---|---|
| execution_sessions INSERT | practice.py:193 `admit_session` | routers/execution.py:85 only |
| challenge_commands I/U | practice.py:83/103 `queue_practice_command` | routers/execution.py:141 only |
| judging_verdicts UPDATE | judging.py:473 `sign_official_run` | routers/execution.py:199 only |
| toolchain_profiles I/U | control.py:229/272/287 `record_toolchain_profile`/`set_profile_status` | routers/execution_admin.py:134/151 only |
| execution_workers UPDATE | control.py:1058 `record_worker_heartbeat` | routers/execution_admin.py:182 only |
| feature_flags INSERT | feature_flags.py:134 `set_flag` | routers/admin.py:2753 only |
| advisory_provider_registry / advisory_budget / advisory_jobs INSERTs | advisory.py:100/127/220 `register_provider`/`enqueue_advisory_job` | **no callers at all** (dormant; registry case documented in matrix line 37) |
| workspace_state INSERT, workspace_snapshots/revisions/receipts INSERT, workspace_revisions DELETE | workspace.py:385/403/945/962/1112/1126 (`create_workspace`/`accept_change`/`compact_workspace`) | routers/workspace.py:145/173, routers/workspace_admin.py:68/308 only |
| submission_artifacts DELETE | routers/levels.py:1204 | participant HTTP (lifecycle cleanup uses UPDATE :76, no worker DELETE) |

**Result: no over-privilege, no under-privilege.** The grant set equals the worker write set — the same conclusion as round 2's dual trace, now with execution_sessions correctly in the UPDATE column instead of absent.

**New-issue scan over the 1806eee diff:** config.py (sentinel set + two new pure functions — no behavior change to existing validators), evaluator_worker.py (override check added BEFORE the pin compare; refactored error join only), staff_app.py (ruff reflow only, no semantic change), test files (set/comment updates), scripts (grant + REVOKE + comment), docs. No security-relevant regression found. Two nano doc nits and one residual minor:

- **W23-R3-m1 (MINOR, residual from round-2 action #3):** `validate_app_dsn_for_production` still has no direct production-mode unit test (the GT analogue `test_staff_app_refuses_dev_gt_credential_in_production` exists; the app-side one does not — the new pinning tests run in development env where the validator returns []). A regression in the validator's production branch would pass the suite today.
- **W23-R3-n1 (NANO, new):** matrix line 31 count label "7" vs 6 listed UPDATE-only tables (see item 5).
- **W23-R3-n2 (NANO, new):** WAVE_LOG.md Wave 3 entry cites "commits bb7c1cb, 959bae0, 879a4xx" — `879a4xx` is not a real hash (the round-2 fix commit is `1806eee`); placeholder leaked into the log. Also STATUS.md's "Next action" row still names the already-finished Agent B/C tasks.
- **Carried over (unchanged, out of 1806eee scope, Wave 4):** compose `db-init` syncs only the three legacy role passwords (round-2 F5) — inert until compose wires the evaluator process (compose still runs legacy `worker.py` on app_api/gt_admin).

---

## Required local evidence (all run at HEAD = 1806eee)

- `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_db_role_grants.py -q` → **65 passed, 1 skipped** (grant module skips: no PG in sandbox — expected; matches the commit message; the PG-backed assertion of the fixed expected sets remains a CI-shard responsibility as in every prior round).
- `bash -n scripts/dev_db.sh scripts/ci_bootstrap_db.sh` → clean.
- `python3 -m ruff check . && python3 -m ruff format --check .` from backend/ → **"All checks passed!" / "133 files already formatted"** (round-2 F2 closed).
- `CI_PREPARED_DB=1 pytest tests/ --collect-only -q` → **926 collected** (round-2's 923 + the 3 new pinning tests — consistent).
- Grant-block byte-diff dev_db.sh vs ci_bootstrap_db.sh → empty.
- Secrets scan of the 1806eee diff: only `*_dev` defaults, psql `:'variable'` placeholders, env-var names. No hosts/credentials/DSNs beyond dev sentinels.

No code changes were made; no git state was modified; probes under /tmp/w23r3/. This report is the only file created.

## Verdict

**Wave 3 (bb7c1cb + 959bae0 + 1806eee): SATISFIED.** All five prior OPEN items are verifiably closed in the SQL, the tests, the entrypoint code, and the matrix; the fresh grant-vs-code sweep finds the evaluator_app boundary exactly matching the worker's traced write set (INSERT denied where HTTP-only, UPDATE granted where the leader cycle locks/mutates, dormant paths ungranted). Remaining items are one minor test-depth gap and nano doc nits — none block sign-off; fold them into Wave 4 housekeeping.
