# REVIEW W4 ITER2 R2 - DB-4 Wave 4, fresh-context review (R2, iteration 2)

**Reviewer:** R2, iteration 2. Completely fresh context: no prior exposure to Wave 4, and the
iteration-1 review files (`REVIEW_W4_ITER1_R1.md`, `REVIEW_W4_ITER1_R2.md`) were read only AFTER
all evidence below was collected. **Scope:** the uncommitted Wave-4 changes on
`fix/db-4-event-scoped-state-integrity` (base `00ccff4`): `backend/migrations/0026_db4_constraint_hardening.sql`
(new), `backend/tests/test_db4_catalog_integrity.py` (new), `backend/seed.py` (gt-before-app reset
reorder), `.github/workflows/ci.yml` (one shard line), plus the doc folds in DECISIONS /
MIGRATION_RUNBOOK / PLAN / SCHEMA_MAP / WAVE_LOG.
**Environment:** local cluster 127.0.0.1:5434 (trust, pgadmin; server is **PostgreSQL 16.2** despite
the `tools/pg17/bin` binary path - STATUS.md:16 records this delta; CI `postgres:17-alpine` is
executor of record). Every runtime check ran on throwaway databases prefixed `bughunt_r2w4i2_`;
all were dropped at the end (verified); `bughunt_test` was never touched.

## Verdict

**ACCEPT-WITH-MINOR-CHANGES - GO. 0 BLOCKER / 0 MAJOR / 3 MINOR / 3 INFO.** Every substantive
claim of the wave survived independent adversarial reproduction end to end (fresh 26-chain
bootstrap, idempotency, fail-closed refusal + repair + forward-apply, exact catalog definitions,
grant remediation, seed reset ordering, fail-on-pre-fix 9/2 arithmetic, shard simulation). The
three minors are doc/evidence-hygiene only; two of them are iteration-1 folds that did not fully
land. Recommended: apply M1 before commit (one-comment edit); M2/M3 are cheap.

## Independent evidence (throwaway-DB transcript, in order)

1. **Full-chain bootstrap** - `bughunt_r2w4i2_main`: `DB=… bash scripts/dev_db.sh` →
   `DB=… bash scripts/migrate.sh` → **"migrations applied: 26"**, exit 0, `applying
   0026_db4_constraint_hardening.sql` in the transcript; `app.schema_migrations` = 26 rows.
2. **Catalog verification on that DB** - the four constraints present with `pg_get_constraintdef`
   renderings **byte-equal** to the test's `EXPECTED_CONSTRAINTS` (incl. `ON DELETE RESTRICT`
   and referent renderings), on the expected schema/table (`gt.gt_revisions` ×2,
   `app.execution_leases`, `app.execution_results`); `ix_app_review_items_active_queue` `indexdef`
   byte-equal to `EXPECTED_QUEUE_INDEXDEF` on `app.review_items`; `gt.ix_gt_gt_revisions_challenge_version_id`
   count = 0 (dropped); `execution_leases.worker_id` and `execution_results.lease_id` still nullable
   (`attnotnull = f`).
3. **Grant state on `app.level_ticket_results`** - `app_api` = exactly
   {SELECT, INSERT, UPDATE, DELETE}; `gt_admin`/`scheduler` = all 7 privileges each (policy:
   dev_db.sh:129–130 / ci_bootstrap_db.sh grant block). `app_api` TRUNCATE/REFERENCES/TRIGGER
   count = 0. The 0025:36 `GRANT ALL` drift (read in the file) and its 0026 REVOKE remediation are
   both real and correctly scoped.
4. **Idempotency** - direct re-apply of the 0026 file on the hardened DB: **exit 0**, only NOTICEs
   ("does not exist, skipping" / "already exists, skipping"); afterwards still exactly 4
   constraints, 1 queue index, dropped index still gone, registry still 26 (no double row).
5. **Fail-closed reproduction** - `bughunt_r2w4i2_prefix` built as a genuine 25-file pre-0026 chain
   (advisory-lock + per-file BEGIN/COMMIT, migrate.sh semantics; registry = 25). Inserted 1 orphan
   `gt.gt_revisions` row → `migrate.sh` **exit 1** with stderr
   `cannot add fk_gt_revisions_challenge_version: 1 orphan challenge_version_id row(s) in gt.gt_revisions; resolve them before migrating`
   (count in the message; the failing file was 0026 itself); **no partial DDL applied** (0/4
   constraints, queue index absent, old gt index still present). A direct `psql -f` run of 0026
   over the dirty DB exits 3 (ON_ERROR_STOP script error) - see INFO-1. Repair (delete the row) →
   re-run `migrate.sh`: "migrations applied: 1", registry = 26, 4 DB-4 constraints live. Both DBs dropped.
6. **Fail-on-pre-fix docstring empirically confirmed** - the module run against the 25-chain
   throwaway (`TEST_DB=… PGPORT=5434 CI_PREPARED_DB=1 pytest tests/test_db4_catalog_integrity.py`):
   **exactly 9 failed / 2 passed** - the reworded docstring's claim ("9 failed / 2 passed", the
   NULL-rows test + the self-contained probe as the only legitimate passes) matches observed behavior
   test-by-test (3 catalog-presence, 4 invalid-insert, RESTRICT-delete-block, bootstrap-listing fail;
   NULL-validity + probe pass).
7. **Post-0026 module run** - against a full 26-chain throwaway: **11 passed** in 0.60s (incl. the
   probe's own create→cutoff→dirty→fail→repair→apply→assert→drop lifecycle; no `bughunt_upgrade_probe`
   leftover after the run).
8. **seed.py FK-order simulation** - `bughunt_r2w4i2_post` (fresh 26-chain):
   `cd backend && python -c "from seed import main; main(reset=True)"` with the conftest env pattern
   (DATABASE_URL_APP/GT/ADMIN → my DB, ENVIRONMENT=development, JWT_SECRET, PGPORT=5434,
   ALLOW_DEV_RESET=1 for my non-dev-named throwaway) - run **twice**. The second run is the critical
   direction: 2 live `gt.gt_revisions` rows referencing the 2 `app.challenge_versions` rows existed
   at reset time, and the gt-before-app reorder cleared them without FK violation. Both exits 0;
   fresh seed data verified: challenge_versions=2, gt_revisions=2 (orphans=0), gt_bugs=22, users=14,
   events=1, no orphan lease-worker/result-lease rows, audit.entries=1.
9. **FK-direction completeness (from the migration tree, verified live)** - cross-schema edges:
   gt→app exactly one (the new `fk_gt_revisions_challenge_version`); app→gt **zero** (grep across
   all migrations: the only `REFERENCES gt.` lines are the three gt-internal bug_id FKs, 0001:620/632/644).
   gt-internal: aliases/locations/test_cases precede `gt_bugs` (children first; `gt_flags`/`gt_revisions`
   have no outbound FK). App plane: `execution_leases`/`execution_results` are TRUNCATEd in the first
   privileged block (replica mode) before the app DELETE block deletes `execution_workers`, so the two
   new app-internal RESTRICT FKs cannot fire. The seed comment's claims are all true as written.
10. **Shard simulation on a fresh throwaway** (`TEST_DB=bughunt_r2w4i2_test`, conftest bootstrap):
    `test_seed_reset_safety.py` + `test_db4_transitional_premerge.py` + `test_db4_multi_event_isolation.py`
    + `test_db4_catalog_integrity.py` → **38 passed + 1 expected key-gate skip, 0 errors** - including
    `test_app_api_grants_are_dml_only_on_every_app_table`, i.e. the D-5 remediation target passes.
    (First attempt used a non-dev-looking DB name and was refused by seed.py's guard - the guard
    works; renamed to `*_test` and re-ran green. Not a wave defect.)
11. **Hygiene/lint** - `ruff check` clean on both changed Python files (ruff 0.17.6); no `TODO`
    literal in 0026 or the test file (seed.py's 7 matches are pre-existing on main, untouched).

## Findings

### M1 - MINOR - 0026 header retains the stale absolutist disjointness claim (fold-miss)
`0026_db4_constraint_hardening.sql:35–39` still says "this file never touches them, nor any
`0003/0025_*` object - **disjoint object sets** (MIGRATION_RUNBOOK.md §2, SCHEMA_MAP.md §4)",
while the same file (lines 143–152, citing DECISIONS D-5) REVOKEs on `app.level_ticket_results` -
an object created by `0025_level_ticket_results.sql`. The RUNBOOK §2 / SCHEMA_MAP §4 / PLAN §5
texts were correctly synced in the iteration-1 folds to "DDL-disjoint … a grant-level touch, not a
DDL collision", but the in-file header's flat "never touches any 0025_* object / disjoint object
sets" phrase was left as-is and now contradicts both the file's own body and the docs it cites.
Comment-only, zero behavior impact. **Fix:** reword the header's exclusion sentence to the same
"DDL-disjoint; the one grant-level REVOKE on the 0025-created table is the D-5 remediation"
language used in RUNBOOK §2.

### M2 - MINOR - test-header provenance misstatement (carried, unfolded from iteration-1 R1 F4)
`test_db4_catalog_integrity.py:63–64` claims the exact definitions were "pinned against a live
**PostgreSQL 17** catalog". No PG17 exists in this environment (only port answering is 16.2;
STATUS.md:16 records the delta); the strings were pinned - and pass byte-exact - on 16.2 (my run +
iteration-1 reproductions). CI on `postgres:17` remains unobserved and is the only true cross-version
confirmation. **Fix:** correct the provenance line to PG 16.2 and let the observed CI run be the 17
confirmation (this reviewer also gates on it - see wave-gate).

### M3 - MINOR - EXPLAIN matrix only partially recorded where PLAN §5 promised it
PLAN §5 (F9) requires shapes (b)–(d) "recorded in SCHEMA_MAP.md as deliberately outside the index's
service range". SCHEMA_MAP carries no such annotation (grep: no outside/service-range note). WAVE_LOG's
evidence block records shapes (a) default (Index Only Scan - the index's target, properly evidenced)
and (b) explicit-status (Seq Scan) with plan text; shapes (c) claimed_by and (d) the two admin-count
shapes exist only as the fold-bullet one-liner "captured - both deliberately outside the partial
predicate, Seq Scan, as designed and recorded" with no transcript anywhere. The index decision itself
is sound and its target path is fully evidenced; this is an evidence-traceability gap only (iteration-1
R1 F3 was folded by assertion rather than by transcript). **Fix:** either paste the two/three plan
shapes into WAVE_LOG's evidence block or add the promised SCHEMA_MAP §2 annotation.

### INFO-1 - WAVE_LOG "exit 3" wording
The Wave-4 transcript bullet says the fail-closed proof produced "exit 3". `migrate.sh` itself exits
**1** on failure (verified live); exit 3 is the inner `psql -v ON_ERROR_STOP=1` exit code on a script
SQL error (also verified live, direct-file run). Both are nonzero and the probe only asserts
`returncode != 0`, so nothing is wrong functionally; the transcript's wording is ambiguous about which
exit is meant.

### INFO-2 - fixed probe-DB name (carried from iteration-1 R2, explicitly optional)
`PROBE_DB = "bughunt_upgrade_probe"` is a fixed name; two concurrent local pytest processes on one
shared cluster would race (teardown FORCE-drops the other's probe DB). CI-safe (one service container
per shard; module listed in exactly one shard; sequential pytest). Documented as acceptable by
iteration-1; not folded; no action required for the gate.

### INFO-3 - local server is 16.2 under a pg17-named binary path
`tools/pg17/bin` serves a 16.2 cluster (STATUS.md:16 already records this). All exact-string
assertions in the suite and the RUNBOOK §5 checks render identically on 16.2 (verified); an observed
CI run on 17 is still pending as the cross-version record.

## Full-catalog consistency (task item 3)

The five object names are **byte-identical** wherever they appear - programmatically counted:
`fk_gt_revisions_challenge_version`, `uq_gt_revisions_challenge_version_revision_no`,
`fk_execution_leases_worker`, `fk_execution_results_lease` (×4 in 0026, ×1 each in RUNBOOK §5,
×3 each in PLAN §5 DDL sketch + ×1 more in PLAN §7 test 1, ×3–5 in the test file, ×1 in WAVE_LOG);
`ix_app_review_items_active_queue` likewise (×2/×1/×2/×5/×2). SCHEMA_MAP §2 is semantic-only
("FK → app.challenge_versions(id) RESTRICT + unique (challenge_version_id, revision_no)" etc.) with
no verbatim names - the established convention (W0-iter2 finding: "SCHEMA_MAP carries no conflicting
set"); its semantic descriptions match the live catalog exactly. A fuzzy scan of all identifier
tokens across the DB-4 docs found **no near-miss/typo variants** of any of the five names (nor of the
dropped `ix_gt_gt_revisions_challenge_version_id`, ×5). No drift anywhere.

## ci.yml (task item 4)

Diff is exactly one line: `+ tests/test_db4_catalog_integrity.py` appended to the
`flow-and-workers` shard (ci.yml:142), same indentation/one-file-per-line as its siblings, directly
after the other two DB-4 files. All three DB-4 test files are referenced **exactly once** each
(grep-counted: 1/1/1); every one of the 72 `backend/tests/test_*.py` files on disk is referenced
(the 73rd matched string is `scripts/tests/test_drain_logic.py`, invoked by full path from repo root
in a separate job - not a shard reference, pre-existing). Probe prerequisites hold in CI
(`ci_bootstrap_db.sh` creates the roles before "Apply migrations"; psql present).

## Fold-regression hunt (task item 2)

- **0026 header reword** - done: no hygiene-gate token ("the open-work tracker's §4 DB-4 item");
  no `TODO` literal anywhere in 0026 or the test file. ✓ (but see M1: the other half of that header -
  the disjointness sentence - was not synced.)
- **DECISIONS D-5 record** - present (2026-12-03); every factual claim in it verified against live
  facts: 0025:36 is the `GRANT ALL` drift (read in file); 0026 carries exactly the minimal REVOKE of
  TRUNCATE/REFERENCES/TRIGGER from app_api on that one table; gt_admin/scheduler keep ALL (live grant
  check); the seed-ordering latent defect and its fix are accurately described (proven live, item 8
  above).
- **RUNBOOK §2 / SCHEMA_MAP §4 / PLAN §5 "DDL-disjoint" syncs** - all three present, mutually
  consistent, and consistent with every live fact (grant-level touch named, D-5 cross-referenced,
  ordering argument intact). No contradiction with the live catalog. ✓
- **Reworded test docstring** - empirically confirmed: "9 failed / 2 passed" reproduced exactly on
  a genuine 25-chain throwaway, and the "two exceptions" named in the docstring are exactly the two
  that pass. ✓

## Wave-gate answer (task item 6)

**GO - substantively met and independently reproduced on local PG 16.2:** full-chain bootstrap
green; the five objects exact; dropped index gone; idempotent re-apply green; fail-closed refusal
with count + zero partial DDL; repair→re-apply green; seed reset green over live FK rows (twice);
the DB-4 shard slice + seed-safety green (38 passed + 1 expected skip) on a fresh throwaway; CI
wiring correct; no catalog-name drift; ruff clean. **Not yet closeable:** (i) fold M1 (one-comment
edit; M2/M3 cheap) before commit; (ii) commit/push/PR - the wave is still uncommitted;
(iii) no observed CI run on `postgres:17` yet (executor of record AND the only cross-version
confirmation of the exact-string pins - also the fold item iteration-1 R1 gated on); (iv) per the
wave contract, iteration-2 review (this file) is now recorded. After (i)–(iii), the gate closes.

- R2, iteration 2, 2026-12-04. All runtime evidence collected on throwaway databases
(`bughunt_r2w4i2_main`, `_prefix`, `_post`, `_test`, `_drift` - all dropped, verified);
`bughunt_test` never read-modified or seeded by me; iteration-1 reviews read only after evidence
collection.
