# REVIEW W4 ITER2 R1 - independent fresh-context review of DB-4 Wave 4 (iteration 2)

**Reviewer:** R1, iteration 2. **Fresh context:** no prior exposure to this project; iteration-1
reports were read only AFTER my own findings were formed and frozen (they corroborate, and none of
my substantive findings duplicates theirs - see F1, which is new). **Scope:** the uncommitted
Wave-4 set on `fix/db-4-event-scoped-state-integrity` (base `00ccff4`): `0026_db4_constraint_hardening.sql`
(new), `test_db4_catalog_integrity.py` (new), `backend/seed.py` (gt-before-app reset reorder),
`.github/workflows/ci.yml` (one shard line), and the DB-4 doc folds (DECISIONS D-5, RUNBOOK, PLAN,
SCHEMA_MAP, WAVE_LOG).

**Method (verify, don't trust):** full reads of 0026 and the test module; `git diff` of seed.py /
ci.yml / all docs; the gt FK graph from `0001_init.sql`; the real queue SQL in
`app/routers/review.py` (line cites re-checked); `scripts/migrate.sh` + `scripts/dev_db.sh`; live
PostgreSQL 127.0.0.1:5434 (pgadmin trust, binaries `tools/pg17/bin`). I created my own throwaway
DBs `bughunt_r1w4i2_a/b` only; `bughunt_test` (26-chain) was queried read-only. I did NOT run the
pytest probe test itself (its fixed DB name `bughunt_upgrade_probe` is outside my sanctioned
namespace) - I reproduced the probe's contract manually instead.

## Verdict: SATISFIED - 0 BLOCKER / 0 MAJOR / 3 MINOR (+2 INFO/observations)

## Task 1 - 0026 full read: header, D-5, DDL names, REVOKE scope - ALL TRUE

- **No hygiene-gate token.** The CI source-hygiene step greps `TODO|Lorem|XXX` over
  `backend/migrations/` (ci.yml:445). `rg "TODO|Lorem|XXX"` over 0026 and the new test file:
  **zero matches**; the header now cites "the open-work tracker's §4 DB-4 item" without the
  literal `TODO.md` filename (the fold's wording - verified: the only doc filenames in 0026 are
  DECISIONS/MIGRATION_RUNBOOK/SCHEMA_MAP/WAVE_LOG .md).
- **D-5 cross-refs correct.** 0026:143 cites "DECISIONS.md D-5 / WAVE_LOG.md"; DECISIONS.md D-5
  exists and accurately records BOTH the REVOKE (0025_level_ticket_results.sql:36 `GRANT ALL` →
  app_api; F-D-06/07 drift; reproduced-on-pristine-main) and the seed reorder. RUNBOOK §2, PLAN §5
  and SCHEMA_MAP §4 all now say "DDL-disjoint + the one grant-level touch (D-5)" - consistent
  everywhere.
- **DDL names match** MIGRATION_RUNBOOK §5's operational-check list and the test's
  `EXPECTED_CONSTRAINTS` exactly; live renderings on my throwaway DB are byte-equal to the test's
  pinned strings (all four `pg_get_constraintdef` + `EXPECTED_QUEUE_INDEXDEF`); dropped
  `gt.ix_gt_gt_revisions_challenge_version_id` count = 0.
- **REVOKE scope:** exactly one REVOKE statement (0026:152), one table (`app.level_ticket_results`),
  one role (`app_api`), stripping only TRUNCATE/REFERENCES/TRIGGER. Live-verified on my fresh DB:
  app_api holds exactly SELECT/INSERT/UPDATE/DELETE on that table; **zero** TRUNCATE/REFERENCES/
  TRIGGER grants for app_api anywhere in schema `app`; gt_admin/scheduler keep ALL (dev_db.sh:129
  policy). Lexical order guarantees 0025 (grant) precedes 0026 (revoke) on every path, incl. a
  future Archit `0025_event_scoped_*`.

## Task 2 - EXPLAIN shapes: reproduced on my throwaway DB (3200 synthetic queue rows)

Default queue (status IN + ORDER BY priority, created_at, id + LIMIT): **Index Scan using
ix_app_review_items_active_queue in index order, no Sort** - the structural claim holds. Keyset
continuation (cursor tuple): true **Index Only Scan**. Explicit `status='resolved'`: Seq Scan
(genuinely outside the predicate - matches WAVE_LOG). Both admin counts: Seq Scan. **BUT the
claimed_by shape contradicts the WAVE_LOG fold wording** - see F1.

## Task 3 - test module: docstring truthful, 11 post-0026 tests, cutoff correct

11 tests counted; docstring's "9 failed / 2 passed" pre-0026 split is arithmetically exact
(only the NULL-rows nullability test and the self-contained probe can pass pre-0026). Cutoff logic
verified in code: `DB4_CUTOFF = "0026_"` + `path.name < DB4_CUTOFF` (lines 59, 465) - lexical.
`MIGRATE_LOCK_KEY = 8675309` matches migrate.sh:49; psql discovery mirrors migrate.sh:13-21. I ran
the four purely-read tests against the shared `bughunt_test` with `CI_PREPARED_DB=1`:
**4 passed** (no mutation of the shared DB). The invalid-insert matrix (6 behaviors) and the
probe contract I reproduced manually on my own DBs: orphan/duplicate/unknown-worker/unknown-lease
each raise the exact named constraint; NULL worker/lease rows insert fine; referenced-worker
DELETE blocked (RESTRICT, worker survives via savepoint). Probe: 25-file cutoff chain applied with
migrate.sh semantics → 3 dirty rows → `migrate.sh` **exit 1**, stderr carries "applying
0026_db4_constraint_hardening.sql" + "3 orphan challenge_version_id row(s)" (the orphan check
fires first and counts the duplicate pair's orphaned version too - matching the test docstring) →
repair → exit 0, "migrations applied: 1", chain = 26, all objects present; idempotent re-run =
26 skipped, NOTICEs only.

## Task 4 - seed.py diff vs HEAD: correct and provably necessary

Diff moves the gt DELETE block (unchanged statement set, child-first: aliases, locations,
test_cases, flags, revisions, bugs last) BEFORE the app block; the app list is untouched. 0001 FK
graph: the ONLY FKs into gt are gt-internal (aliases/locations/test_cases → gt_bugs, 0001:620/632/
644); **no app table references gt.*** (grep of all migrations) - so "gt first" is necessary (the
one gt→app edge, the new RESTRICT FK) AND sufficient. Proven live on my DB: the OLD order
(`DELETE FROM app.challenge_versions` with gt rows present) raises `fk_gt_revisions_challenge_version`;
the new order clears cleanly. Full `python seed.py --reset` end-to-end on my throwaway DB (env URLs
redirected, ALLOW_DEV_RESET=1 for the nonstandard name): **exit 0, seed complete** under the
26-chain. "No production path deletes challenge_versions": grep - seed.py:709 is the only DELETE
site; no runtime DELETE on execution_workers/execution_leases/challenge_versions anywhere in
backend/app.

## Task 5 - git status: exactly the expected set

7 modified (ci.yml, seed.py, DECISIONS, MIGRATION_RUNBOOK, PLAN, SCHEMA_MAP, WAVE_LOG) + 4
untracked (0026, test module, the two iteration-1 review reports). Nothing else touched; no
`backend/app` changes; Archit's surfaces untouched - `0025_event_scoped_flow_uniqueness.sql` is not
in the tree at all, `0025_level_ticket_results.sql` unmodified, no 0003/participant object
mentioned by 0026. ci.yml adds exactly one line to the flow-and-workers shard.

## Findings

**F1 [MINOR] - WAVE_LOG:236-238 mischaracterizes the claimed_by EXPLAIN shape.** The folds bullet
says the claimed_by shape (plus both admin-count shapes) is "deliberately outside the partial
predicate, Seq Scan". Wrong for claimed_by: review.py:94 stacks `claimed_by` ON TOP of the default
`ri.status IN ('open','claimed')` filter (review.py:88), so the shape is INSIDE the partial index's
service range - my reproduction chose **Index Scan using ix_app_review_items_active_queue** with a
claimed_by filter (not Seq Scan). The admin-count half is half-true: the `('open','in_review')`
count is genuinely outside; the `status='open'` count implies the index predicate (it yielded
Seq Scan in my run purely on cost - counting ~40% of rows). PLAN §5 F9's "claimed_by - also
outside" carries the same inaccuracy (repeated by iter-1 R1's §1, which I read after freezing this).
No code/DDL defect; a one-line WAVE_LOG wording fix.

**F2 [NIT] - "Index Only Scan" for the default queue (WAVE_LOG:203) is shape-true but not
query-true.** With the queue's real SELECT list (claimed_by/claimed_at/status are heap-only
columns) the node is an Index Scan with heap fetches; a true Index Only Scan materializes only for
the keyset/cursor continuation (verified) or a column-subset query. Also, the full tenant-joined
queue on a single-tenant synthetic table drove from the submissions side - plan choice is
distribution-dependent. The structural claim (the partial index serves the queue's ORDER BY+LIMIT,
no Sort) is verified either way.

**F3 [MINOR] - F9 record-keeping thin.** PLAN §5 promised shapes (b)–(d) would be "recorded in
SCHEMA_MAP.md as deliberately outside the index's service range"; SCHEMA_MAP.md has no such
annotation (row 37 says only "predicate/EXPLAIN-verified"). The completed matrix's only record is
the single WAVE_LOG folds line - which is itself inaccurate for claimed_by (F1). Traceability gap,
not correctness.

**F4 [INFO, pre-existing - out of scope]** The CI source-hygiene `! grep -rnE "TODO|Lorem|XXX"
…` step is already red at base `00ccff4` and on `origin/main` (`22dadfe`): 7 matches (admin.py:115/
357, seed.py:161/183/199, test_level_artifact_scoring.py:558, test_malpractice.py:446 - all
"TODO.md §3" doc references). The wave adds no new match (0026/test file clean - verified); this
is an owner cleanup decision outside DB-4 (matches iter-1 R2 F1/F7; my independent check concurs).

**F5 [INFO]** Fixed probe-DB name `bughunt_upgrade_probe` (unchanged from iter-1 R2 F2): CI-safe
(one shard, sequential pytest); a local concurrency hazard only. I deliberately reproduced the
probe manually rather than running it (it creates a DB outside my sanctioned namespace).

## Wave-gate answer

**Closeable: YES.** Every substantive Wave-4 claim was independently reproduced on live
PostgreSQL by this reviewer: fresh 26-chain bootstrap; idempotent re-runs; fail-closed preflight
with counts and repair path; byte-exact catalog definitions; DML-only app_api invariant restored;
seed --reset green with the reorder proven necessary and sufficient; read-only catalog tests pass
against the shared test DB; expected uncommitted set exact; Archit untouched. Remaining items:
(1) optionally fold F1's one-line WAVE_LOG wording fix (and F2's node-type wording) before
commit - non-blocking; (2) commit + push + update the PR description (owner packet per DECISIONS);
(3) the pre-existing red source-hygiene gate (F4) is an owner decision to escalate, not a DB-4
blocker. CI-on-postgres:17 remains unobserved (honest limitation carried from iteration 1).

- R1, iteration 2, 2026-12-04. All runtime evidence collected on my own throwaway databases
(`bughunt_r1w4i2_a/b`); `bughunt_test` queried read-only only (4 catalog/bootstrap tests,
`CI_PREPARED_DB=1`, zero writes).
