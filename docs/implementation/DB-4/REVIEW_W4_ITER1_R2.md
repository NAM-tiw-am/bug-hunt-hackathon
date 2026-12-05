# REVIEW_W4_ITER1_R2 - DB-4 Wave 4, fresh-context review (R2, iteration 1)

**Reviewer:** R2 (fresh context; no prior exposure to Wave 4 artifacts, no other reviewer's report)
**Date:** 2026-12-04 (evidence collected this session)
**Scope reviewed (Wave-4 uncommitted diff on `fix/db-4-event-scoped-state-integrity`, base `00ccff4`):**
`backend/migrations/0026_db4_constraint_hardening.sql` (new), `backend/tests/test_db4_catalog_integrity.py` (new),
`backend/seed.py` (gt-before-app reset reorder), `.github/workflows/ci.yml` (one shard line), `WAVE_LOG.md`.
**Method:** PLAN.md §5/§7 + SPEC.md §6 read first; then independent adversarial verification: full FK-graph
reconstruction from `backend/migrations/*.sql`, exhaustive DELETE-path grep of `backend/app`, `worker.py`, `scripts/`,
live-catalog hand-verification (read-only psql against `bughunt_test` @127.0.0.1:5434, PG 16.2, binaries
`/home/z/my-project/tools/pg17/bin`), and an empirical advisory-lock scoping experiment (scratch key, non-blocking
`pg_try_advisory_lock`). `bughunt_test` was never modified.

## Verdict

**ACCEPT-WITH-MINOR-CHANGES.** 0 BLOCKER / 0 MAJOR / 3 MINOR / 4 INFO. The migration is fail-closed, idempotent,
forward-only and data-preserving; the seed fix is provably sufficient for the entire cross-schema FK graph; the grant
remediation is exactly scoped and genuinely required; the probe test is safe for the shared test DB and cleans up on
all failure paths. Recommended: apply F1 (one-word comment reword) before wave close; F2/F3 are cheap and optional.

## Numbered findings

### F1 - MINOR - new source-hygiene gate match in a previously-clean path
**Evidence:** `backend/migrations/0026_db4_constraint_hardening.sql:2` contains the literal `TODO.md:127`. The CI
`source-hygiene` job runs `! grep -rnE "TODO|Lorem|XXX" frontend/src/ backend/app/ backend/tests/ backend/seed.py
backend/worker.py backend/migrations/ scripts/` (ci.yml:444–448). `backend/migrations/` had **zero** matches at HEAD
(verified: `git grep -nE "TODO|Lorem|XXX" HEAD -- … backend/migrations …` returns none there); after this wave it
contributes one. Mitigating: the gate is **already red on HEAD** from 7 pre-existing matches (admin.py:115/357,
seed.py:161/183/199, test_level_artifact_scoring.py:558, test_malpractice.py:446 - all committed on main), so the
wave does not newly break CI; but it adds a new match that would block any future cleanup of the gate.
**Required fix:** reword the comment to avoid the literal `TODO` (e.g. cite "the canonical task list, §6" or
"T0D0.md"), and flag the pre-existing 7 matches to the owner (separate cleanup decision, not this wave's scope).

### F2 - MINOR - fixed probe-DB name can collide between concurrent local pytest runs
**Evidence:** `PROBE_DB = "bughunt_upgrade_probe"` (test:50) is a fixed name; `_drop_probe_db()` uses
`DROP DATABASE … WITH (FORCE)`, which terminates connections. Two concurrent pytest processes on one shared dev
cluster would race: one run's teardown would sever the other's mid-probe session. In CI this cannot happen (each
shard job has its own `postgres:17` service container; pytest is sequential, no `-n`/xdist; the module is listed in
exactly one shard - ci.yml:142, grep-verified single occurrence).
**Required fix (optional):** derive a unique suffix (pid/uuid) for the probe DB name, or document the
single-pytest-process assumption in the module docstring. Not a wave-gate blocker.

### F3 - MINOR - stale cross-reference for the REVOKE decision record
**Evidence:** 0026:143–144 says the grant remediation is "recorded in DECISIONS/WAVE_LOG". WAVE_LOG's Wave-4 section
does record it (item 2, "Orchestrator integration"); `DECISIONS.md` has no entry for it (its D-4 is the
execution_leases.worker_id FK typing ruling; grep for `REVOKE`/`level_ticket_results` in DECISIONS.md finds nothing).
**Required fix:** either add a short DECISIONS.md entry (D-n: "0025 grant-drift remediation via REVOKE in 0026") or
change the comment to cite WAVE_LOG only. Traceability nit only.

### F4 - INFO - advisory-lock scoping: no cross-database hazard (verified empirically)
Advisory locks are **per-database** on this cluster: with key 987654321 held in `bughunt_test`, `pg_try_advisory_lock`
on the same key from the `postgres` DB returned `t`, while a second session *inside* `bughunt_test` got `f`. Hence the
probe's reuse of key 8675309 on `bughunt_upgrade_probe` cannot block or deadlock a concurrent real `migrate.sh` on
`bughunt_test`; within the probe DB the cutoff-loop session takes/releases the lock strictly sequentially
(single psql session, explicit unlock + disconnect) before the two `migrate.sh` runs. No defect; recorded as evidence.

### F5 - INFO - unqualified `pg_constraint` name guards
0026's DO-block guards match `pg_constraint` by `conname` only (no namespace join). A same-named constraint in
another schema would silently skip the ALTER. Not reachable in this catalog (single `app`/`gt` schemas, distinctive
names), and the guard shape mirrors the PLAN §5 sketch. No change required.

### F6 - INFO - exact-string catalog assertions vs. PG major-version drift
The test pins `pg_get_constraintdef`/`pg_indexes` renderings. I verified the four constraint definitions and the
partial-index `indexdef` (including the `WHERE ((status)::text = ANY ((ARRAY['open'::character varying,
'claimed'::character varying])::text[]))` predicate rendering) match **byte-for-byte** on the live cluster (PG 16.2)
and the strings were pinned on PG 17 (CI image `postgres:17-alpine`, ci.yml:164). Both majors render identically today;
if CI's image is ever bumped to a major that changes renderings, the test must be re-pinned (RUNBOOK §5 shares the
same strings). Acceptable engineering trade-off; no action now.

### F7 - INFO - pre-existing red CI on main (context, not wave-caused; wave reduces it)
Two independent pre-wave failures exist on a pristine main chain: (a) the `source-hygiene` job (7 TODO matches, F1);
(b) the flow-and-workers shard's `test_app_api_grants_are_dml_only_on_every_app_table` - 0025_level_ticket_results.sql:36
granted ALL to app_api on `level_ticket_results` *after* 0024's whole-schema normalize, so the exact-quartet assertion
fails. The wave's REVOKE fixes (b); (a) remains for the owner. WAVE_LOG's "reproduced on a PRISTINE main chain" claim
checks out by construction (CI bootstrap normalize runs *before* migrate.sh, then 0025 re-adds the drift).

## Verification evidence (read-only, live `bughunt_test`, PG 16.2 @5434)

1. **All four 0026 constraint definitions** returned by `pg_get_constraintdef` equal the test's
   `EXPECTED_CONSTRAINTS` strings exactly (incl. `ON DELETE RESTRICT` and referent rendering), on the expected
   schema/table (gt.gt_revisions ×2, app.execution_leases, app.execution_results). ✔
2. **`ix_app_review_items_active_queue` exists** with `indexdef` exactly equal to `EXPECTED_QUEUE_INDEXDEF`
   (btree (priority, created_at, id) + the WHERE predicate above). ✔
3. **`gt.ix_gt_gt_revisions_challenge_version_id` is gone** (0 rows in pg_indexes). ✔
4. **Chain continuity:** strict `diff` of `backend/migrations/*.sql` names vs `app.schema_migrations` is empty
   (26 == 26) - the bootstrap-continuity assertion passes on live. ✔
5. **Grants:** `information_schema.role_table_grants` on app.level_ticket_results: app_api = {SELECT, INSERT, UPDATE,
   DELETE} only; gt_admin = all 7 privileges; scheduler = all 7; `has_table_privilege('app_api', …, 'TRUNCATE')=f`,
   `'TRIGGER'=f`, `'REFERENCES'=f`; gt_admin/scheduler TRUNCATE = t/t. ✔
6. **Preflight on live:** all four 0026 preflight counts return 0. ✔
7. **Insert-matrix realism:** `_insert_matrix_parents` shapes validated against the live catalog - tenants' only
   required-without-default columns are (id, name, slug); events' (tenant_id, slug, name, timezone);
   challenge_versions' (id, event_id, slug, title); execution_jobs' (job_id, event_id, task_type, priority_class) -
   all satisfied by the test's inserts. gt.gt_revisions columns match the matrix inserts. ✔
8. **Queue SQL ↔ index:** review.py:88 (`ri.status IN ('open','claimed')` default filter), :104 (keyset tuple
   `(ri.priority, ri.created_at, ri.id)`), :118 (`ORDER BY ri.priority, ri.created_at, ri.id LIMIT :n`) match the
   index key + predicate exactly. ✔
9. **Ruff clean** on the new test file (run this session). ✔
10. **Advisory-lock scoping experiment** (F4). ✔

## Data-safety / rollback reasoning (task item 1)

- **Fail-closed with no partial application, doubly guaranteed:** the 4-check preflight DO-block is textually the
  *first* statement of 0026 - any raise precedes all DDL; and migrate.sh wraps each file in BEGIN/COMMIT with
  ON_ERROR_STOP, so even a mid-file failure rolls the whole file back (RUNBOOK §4's "DB at prior consistent state").
  The probe proves this end-to-end: dirty seed → migrate.sh nonzero, 0026 unapplied, diagnostic in stderr ("orphan
  challenge_version_id row(s)…", the check that fires first, counting all 3 rows); repair → re-run applies 0026.
- **Pre-existing NULL `worker_id`/`lease_id` rows are valid:** MATCH SIMPLE FK semantics - a NULL FK value always
  satisfies the constraint; both columns stay nullable (0019:184 / 0019:202, confirmed in DDL). The preflights only
  refuse *non-NULL orphans* (`WHERE l.worker_id IS NOT NULL AND w.worker_id IS NULL`, and analogously for
  results/leases and gt_revisions whose challenge_version_id is NOT NULL anyway). The test's
  `test_invalid_insert_matrix_null_worker_and_null_lease_rows_stay_valid` proves insertability of NULL rows.
- **RESTRICT consequences for actual code:** exhaustive grep of `backend/app`, `backend/worker.py`, `scripts/` finds
  **no DELETE** on `execution_workers`, `execution_leases`, `execution_results`, `challenge_versions` or
  `gt_revisions` anywhere in runtime code. Worker lifecycle is `compute_state` transitions (UPDATE);
  lease lifecycle is state UPDATE to 'expired'/'revoked'/'completed' (control.py:746/858/863/986). The only DELETE
  sites are seed.py's reset (ordering fixed by this wave; leases are TRUNCATEd in the privileged phase before the
  workers DELETE) and the new test's savepoint-scoped RESTRICT proof. RESTRICT therefore blocks no existing runtime
  path - it only prevents future accidental history erasure (SPEC §6.1/§6.2 intent).
- **DROP INDEX effect on plans:** `ix_gt_gt_revisions_challenge_version_id` is subsumed by the new unique's btree
  leading column; any `challenge_version_id`-filtered plan remains servable via the unique's backing index. No data
  touched. Non-concurrent DDL (full ACCESS EXCLUSIVE validation) is the documented deliberate choice - RUNBOOK §4
  explicitly records that `NOT VALID + VALIDATE` is only used on owner approval (SPEC §7 spirit).
- **Idempotency:** DO-block guards (pg_constraint names), `DROP INDEX IF EXISTS`, `CREATE INDEX IF NOT EXISTS`,
  naturally idempotent REVOKE - re-applying on a hardened catalog is a no-op (WAVE_LOG transcript: NOTICEs only).

## seed.py fix completeness (task item 2)

- **Complete cross-schema FK inventory (from the migrations themselves):** app→gt: **zero** FKs (grep of
  `REFERENCES gt.` matches only gt-internal bug_id FKs). gt→app: **exactly one** - the new
  fk_gt_revisions_challenge_version (gt_bugs/gt_flags carry challenge_version_id columns but no FK). gt-internal:
  gt_aliases/gt_locations/gt_test_cases → gt_bugs (0001:620/632/644). Therefore gt-first ordering is both *necessary*
  (the one gt→app edge) and *sufficient* (no reverse edges exist) - verified, not just claimed.
- **gt internal order correct:** children (aliases, locations, test_cases) before `gt_bugs`; flags/revisions have no
  outbound FKs; bugs last. No triggers exist on gt tables to block these DELETEs (grep: all triggers are on app/audit).
- **App-side list internally dependency-correct and unchanged:** the diff moves only the gt block; the app list is
  byte-identical to pre-wave. Verified against the catalog FK graph: every user-referencing table
  (incl. level_ticket_results.recorded_by, 0025:27) precedes `DELETE FROM app.users`; users precedes tenants
  (users.tenant_id FK, 0001:96); challenge_versions precedes events (0001:138); events precede tenants. `invites` and
  `password_resets` no longer exist as tables (verified live), so the delete list is complete for the existing schema.
- **Crash-mid-reset idempotency holds:** TRUNCATEs are idempotent on empty tables; DELETEs are no-ops on empty
  tables; the two INSERTs are `ON CONFLICT DO NOTHING`. Any crash point leaves a partially cleared DB whose rerun
  completes from the top - the "recovery = rerun" comment is true. (Caveat unchanged from pre-wave: the reset spans
  three separate transactions/role sessions; intermediate states are visible to concurrent readers - pre-existing
  dev-only behavior, out of scope.)

## Grant REVOKE remediation (task item 3)

(a) app_api DML-only is the enforced invariant - live-verified (see evidence #5); the invariant test
(test_seed_reset_safety:43) asserts the exact DML quartet on *every* app table, which is what 0025's `GRANT ALL`
(0025_level_ticket_results.sql:36) violated. (b) gt_admin/scheduler legitimately keep ALL on app tables - dev_db.sh
129–130 policy, live-verified TRUNCATE=t for both; 0026 revokes nothing from them. (c) The REVOKE is scoped to
exactly `app.level_ticket_results` (single statement, 0026:152; the file's only REVOKE). (d) The drift genuinely
originates in 0025 (PR #67), which ran *after* 0024's whole-schema normalize, and is not caused by anything in this
wave - 0026 grants nothing. Forward-only respected: 0025's file is untouched; the compensating REVOKE is the correct
remediation per SPEC §7 ("never rewrite already-applied files"). The remediation is *required* by PLAN §7's
regression list (test_seed_reset_safety must be green) - WAVE_LOG's justification is accurate.

## Upgrade-probe safety (task item 4)

- **No risk to shared `bughunt_test`:** every psql invocation is `-d <probe-db>` with env `DB=<probe-db>`;
  migrate.sh derives its target solely from `DB` env - the probe's two migrate.sh runs hit `bughunt_upgrade_probe`
  only. The module's other tests write solely inside a transaction rolled back per test (autouse `_pg_rollback`).
- **Cleanup on failure paths:** the probe wraps everything in try/finally with `_drop_probe_db()` (IF EXISTS + FORCE);
  the entry `_drop_probe_db()` also recovers crashed leftovers; the temp cutoff script is unlinked in its own finally.
- **Concurrency:** CI-safe (own service container per shard; sequential pytest; single-shard listing). Locally, the
  fixed probe name is the only collision surface (F2). Advisory lock 8675309: per-database scoping proven (F4) - no
  cross-DB deadlock with real migrate runs; within-DB usage strictly sequential. `@pytest.mark.timeout(300)` is
  backed by pytest-timeout (present in both requirements files). Roles needed by migration GRANTs exist cluster-wide
  before the probe in both CI (ci_bootstrap_db.sh CREATE ROLE) and local (`_test_db` → dev_db.sh) paths.
- **Watch item:** the probe adds a full 25-file chain application + two migrate.sh runs to the flow-and-workers
  shard (15-min job budget). Local evidence says minutes; verify the first CI run's shard timing.

## Archit's ownership boundaries (task item 6)

Confirmed untouched: 0026 never mentions `participant_pointers`/`participant_progress`/`level_drafts` or any 0003
object (grep-verified); the seed.py diff moves only the gt DELETE block (app list, including its pre-existing
participant-table row DELETEs, unchanged); ci.yml adds exactly one test-file line. The REVOKE targets
`app.level_ticket_results` - a table created by 0025_level_ticket_results.sql (PR #67), **not** Archit's future
`0025_event_scoped_flow_uniqueness.sql` (PR #93, participant keys); no applied migration file is rewritten.
The new test inserts no participant-table rows.

## Wave-gate answer

**GO.** Wave 4 satisfies its PLAN §5 contract (exact DDL set, guards, preflight, F6 index drop, queue-index
justification with EXPLAIN evidence per WAVE_LOG) and PLAN §7 tests 1/1b (catalog exact-definitions, invalid-insert
matrix, chain-continuity, fail-closed→repair→forward-apply probe), with live-catalog verification performed
independently by this reviewer. No blocker, no major. Apply F1 (reword the `TODO.md` citation) before commit; F2/F3
optional. Recommended next actions for the orchestrator: (1) reword 0026:2; (2) optionally add the DECISIONS.md
REVOKE entry; (3) watch the first CI run's flow-and-workers shard duration; (4) escalate the pre-existing red
source-hygiene gate (7 matches) as an owner decision outside DB-4.
