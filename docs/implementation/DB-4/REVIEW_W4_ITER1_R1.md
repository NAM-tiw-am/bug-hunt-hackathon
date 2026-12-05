# REVIEW W4 ITER1 R1 - fresh-context review of Wave 4 (migration 0026 + catalog/upgrade tests)

**Reviewer:** R1, iteration 1. **Independent fresh context:** no prior exposure to this project, no other
reviewer's report read. **Scope:** the uncommitted Wave-4 changes on `fix/db-4-event-scoped-state-integrity`
(base `00ccff4`): `backend/migrations/0026_db4_constraint_hardening.sql`,
`backend/tests/test_db4_catalog_integrity.py`, `backend/seed.py` (gt-before-app reset reorder),
`.github/workflows/ci.yml` (shard entry).

**Method (verify, don't trust):** read PLAN.md §5/§7, MIGRATION_RUNBOOK.md, DECISIONS.md (D-1..D-4 + Q5),
SPEC.md §6.1–6.3/§7/§9.1; `git diff` of seed.py + ci.yml; both new files fully; the gt FK graph in
`0001_init.sql`; the real queue SQL in `app/routers/review.py`; `scripts/migrate.sh` + `scripts/dev_db.sh`
grant policy; `0025_level_ticket_results.sql` + `0024_app_api_grant_normalize.sql`;
`tests/test_seed_reset_safety.py`. Live PostgreSQL (local cluster 127.0.0.1:5434, PG 16.2, trust/pgadmin):

- Read-only catalog checks on `bughunt_test` (schema never modified): `schema_migrations` = 26 rows ending at
  `0026_db4_constraint_hardening.sql`; the four constraints with exact `pg_get_constraintdef` renderings
  matching the test's `EXPECTED_CONSTRAINTS` strings; `ix_app_review_items_active_queue` indexdef matches
  the test's `EXPECTED_QUEUE_INDEXDEF` exactly; `gt.ix_gt_gt_revisions_challenge_version_id` gone;
  `app_api` holds exactly SELECT/INSERT/UPDATE/DELETE on `app.level_ticket_results`; zero
  TRUNCATE/REFERENCES/TRIGGER grants for `app_api` anywhere in schema `app`; Archit's three
  `ux_participant_*`/`ux_level_drafts_*` keys absent (his PR is not merged - as expected).
- THROWAWAY DB `bughunt_r1w4_iter1` (created via `dev_db.sh` + `migrate.sh`, DB prefixed `bughunt_r1w4_`):
  26 migrations applied; `migrate.sh` re-run → `migrations applied: 0` (idempotent skip);
  direct re-apply of `0026` file → exit 0, NOTICEs only, still exactly 4 constraints (in-file idempotency
  guards work without the registry).
- **`CI_PREPARED_DB=1 TEST_DB=bughunt_r1w4_iter1 PGPORT=5434 python -m pytest
  tests/test_db4_catalog_integrity.py` → 11 passed in 0.91s** (all 11, incl. the probe: cutoff apply →
  dirty seed → `migrate.sh` fail-closed with the orphan diagnostic in stderr → repair 3 rows → re-apply →
  five objects asserted on the probe DB → `bughunt_upgrade_probe` dropped in `finally` - no leftover
  databases after the run).
- `python seed.py --reset` end-to-end on the throwaway (env URLs redirected): reset + seed complete -
  the reordered reset works under the 0026-hardened chain.
- Surgical proof the reorder was **necessary**: in a rolled-back transaction on the throwaway, with the
  app-block prerequisite deletes done but `gt.gt_revisions` rows still present, `DELETE FROM
  app.challenge_versions` raises `fk_gt_revisions_challenge_version` (the old app-first order would have
  failed exactly here).
- `ruff check` + `ruff format --check` on both changed Python files: clean. CI unreferenced-test guard
  simulated: all 72 `backend/tests/test_*.py` files referenced in ci.yml (guard status 0), incl. all three
  `test_db4_*` files (catalog at ci.yml:142).
- Tree re-verification: `origin/main` (`22dadfe`) `git ls-tree` ends at `0025_level_ticket_results.sql`;
  `git ls-remote origin main` unchanged - **no competing `0026_*`** anywhere.

## Verdict: SATISFIED-WITH-NITS - 0 BLOCKER / 0 MAJOR / 4 MINOR (+3 nits)

## Review-question answers (task 1–5)

1. **Migration correctness vs PLAN §5 - conforms.** All five objects with the exact approved names,
   columns, referents and `ON DELETE RESTRICT` semantics (PLAN §5 sketch matched statement-for-statement;
   live catalog renderings identical). Preflight: all four PLAN checks present, fail-closed via
   `RAISE EXCEPTION` with counts in the message + `USING HINT` (beyond the sketch, same contract), NULL-safe
   orphan joins (`l.worker_id IS NOT NULL` guard). Idempotency: `pg_constraint` DO-block guards +
   `CREATE/DROP INDEX IF [NOT] EXISTS` - verified by direct re-apply. DROP INDEX rationale verified: the
   new unique's backing index leads on `challenge_version_id`, subsuming `ix_gt_gt_revisions_challenge_version_id`
   (0001:649); index verified dropped. Partial index predicate vs the REAL queue SQL - read
   `review.py:83–95/104–105/118` myself: default filter `ri.status IN ('open','claimed')` (line 88),
   keyset tuple `(ri.priority, ri.created_at, ri.id)` (104–105), `ORDER BY ri.priority, ri.created_at,
   ri.id LIMIT :n` (118) - index key + predicate match exactly; the explicit-status and `claimed_by`
   shapes are deliberately outside the predicate. REVOKE remediation: **minimal and policy-conformant** -
   verified `0025_level_ticket_results.sql:36` `GRANT ALL … TO app_api` is the drift;
   `test_seed_reset_safety.py::test_app_api_grants_are_dml_only_on_every_app_table` asserts the DML-only
   invariant on every app table, so the regression list genuinely requires the fix; the REVOKE strips
   exactly TRUNCATE/REFERENCES/TRIGGER on that one table (narrower than the 0024 schema-wide precedent),
   leaving the DML quartet - verified live; gt_admin/scheduler keep ALL per `dev_db.sh:129` policy;
   REVOKE is idempotent and runs inside the wrapper transaction. Justification in-file is accurate and
   flagged to the owner in WAVE_LOG (see F2 for the one doc that was not synced).
2. **Migration safety - safe.** New file only; no applied migration rewritten; Archit's three participant
   keys untouched (grep: no participant/level_drafts objects in 0026); `execution_jobs.team_id` FK
   (0019:140) not duplicated; phantom `execution_jobs.worker_id` (absent across 0019:135–164) not
   invented - verified the column list directly. No `BEGIN/COMMIT` statements in the file (only plpgsql
   `DO $$ … BEGIN … END $$` block syntax, which is not a transaction statement) - safe under the
   migrate.sh per-file transaction + advisory lock 8675309; proven by applying through migrate.sh on a
   fresh DB (26 applied) and by the probe. Lexical order: `0025_level_ticket_results.sql` < `0026_…`, and
   a future `0025_event_scoped_flow_uniqueness.sql` sorts before both - correctness-neutral for bootstrap
   and upgrade; the probe's cutoff `< '0026_'` is robust to it.
3. **seed.py diff - correct and necessary.** gt FK graph from 0001: `gt_aliases`/`gt_locations`/
   `gt_test_cases` reference `gt.gt_bugs`; `gt_flags`/`gt_revisions` reference nothing - new order
   (aliases, locations, test_cases, flags, revisions, bugs) is child-first with the parent last, so
   the internal order is FK-safe. "No app table carries an FK into gt.*" - verified by grepping every
   migration: the only `REFERENCES gt.` lines are the three gt-internal ones. The gt-before-app reorder
   is required by the new RESTRICT FK (proved surgically, above) and the full `seed.py --reset` run is
   green on the 26-chain. The TRUNCATE statements (privileged, replica-mode, first transaction) never
   touch `app.challenge_versions`, so no TRUNCATE-vs-RESTRICT interaction. Comment claims all true
   (WAVE_LOG's "seed.py is the only DELETE site" also re-verified by grep).
4. **Test file - honest and substantially per PLAN §7 items 1/1b.** 11 tests map as: catalog presence
   with exact definitions (3) = "exist with exact columns/predicate"; invalid-insert matrix (6) =
   "orphan + duplicate inserts fail" (asserting the exact `constraint_name` in each raised violation),
   "NULL worker_id/lease_id rows remain valid", plus a RESTRICT delete-block proof beyond the plan;
   bootstrap==tree (1); probe (1). The probe re-uses migrate.sh semantics faithfully - I compared the
   generated script statement-for-statement against migrate.sh:52–66 (bootstrap preamble, advisory lock,
   `\gset` skip, per-file BEGIN/INSERT/COMMIT, unlock); cutoff is the lexical `< '0026_'` as specified;
   it proves fail-closed (asserts 0026 itself is the failing file + the orphan diagnostic in stderr),
   repair (exactly 3 rows), re-apply (0026 in registry, registry == full tree) and the five objects on
   the probe DB, and drops the throwaway in `finally` (verified no leftover). Vacuous passes: none
   post-0026 (the NULL-rows test is a real nullability-preservation proof); pre-0026 exactly 2 of 11
   pass (NULL-rows vacuously; the probe is self-contained) - see F1. Ruff clean; `timeout(300)` mark
   overrides the CI `--timeout=120` per-test (pytest-timeout present).
5. **ci.yml - correct.** Entry appended to `flow-and-workers` with identical formatting; guard
   simulated → passes for all 72 test files including `test_db4_catalog_integrity.py` (ci.yml:142),
   `test_db4_multi_event_isolation.py` (:141), `test_db4_transitional_premerge.py` (:140). Probe
   prerequisites hold in CI (per-shard postgres service, `POSTGRES_USER=pgadmin` + trust, roles created
   by `ci_bootstrap_db.sh` before pytest; psql present for migrate.sh already).
6. **Re-run on a throwaway DB:** done - 11 passed (evidence above).

## Findings

**F1 [MINOR] - fail-on-pre-fix docstring overclaims (test file header, lines 10–15).**
It states the catalog, invalid-insert-matrix *and probe* tests "FAIL - deliberately" while the target
DB lacks 0026; in fact 2 of 11 pass on a 25-chain (the probe migrates its own throwaway and passes; the
NULL-rows test passes vacuously) - WAVE_LOG itself records "9 failed/2 passed". The suite still fails
loudly pre-fix (9 red), so the contract holds in substance, but the header misdescribes it and a reader
could mistake a green probe for evidence 0026 is applied. **Fix:** reword to "the catalog + insert-matrix
tests fail (9 of 11); the probe is self-contained and the NULL-rows test passes vacuously pre-0026."

**F2 [MINOR] - disjointness/inventory docs not synced after the REVOKE addition.**
PLAN §5 justification (b), SCHEMA_MAP §4 and MIGRATION_RUNBOOK §2 all state 0026's objects are disjoint
from both 0025 files / list 0026's contents as "gt_revisions FK+unique, two execution FKs, review_items
index". The REVOKE now deliberately touches `app.level_ticket_results` - an object created/granted by
`0025_level_ticket_results.sql` - so "disjoint objects" is no longer literally true (ordering stays safe:
every `0025_*` < `0026_` lexically, so grant precedes revoke on any fresh bootstrap or upgrade, and
Archit's file sorts before both). Also, the 0026 comment cites "recorded in DECISIONS/WAVE_LOG" but only
WAVE_LOG records it. **Fix:** add the REVOKE step + the one-table exception to MIGRATION_RUNBOOK §2's 0026
inventory and SCHEMA_MAP §4; add a dated DECISIONS.md entry (D-5) for the grant remediation.

**F3 [MINOR] - EXPLAIN shape matrix incomplete vs PLAN §5 F9.**
PLAN demands the four-shape matrix (default / explicit-status / claimed_by / admin counts) with shapes
(b)–(d) recorded as deliberately outside the index's service range. WAVE_LOG records only two (default →
Index Only Scan; explicit-status → Seq Scan); the claimed_by-filtered and admin-count shapes were never
run/recorded. The index decision itself is properly evidenced (the default path - the index's target -
shows use), so this is an evidence/documentation gap, not a correctness gap. **Fix:** run + record the two
missing shapes (or annotate SCHEMA_MAP with the outside-service-range note for them) before wave close.

**F4 [MINOR] - unsupported provenance claim (test header line 59–61).**
"pinned against a live PostgreSQL 17 catalog after 0026 applied" - the only live cluster in this
environment is PG 16.2 (only port answering; STATUS.md confirms 16.2 + "CI uses postgres:17 -
environment delta recorded"), and wave-4 CI on 17 has not been observed. The strings were necessarily
pinned against the 16.2 catalog (where they pass - my run). The renderings for these constructs are
stable across 16/17, but the comment misstates the pinning source and pre-empts CI's role as executor of
record. **Fix:** correct the provenance line to PG 16.2 and treat the observed postgres:17 CI run as the
cross-version confirmation (gate the wave on observing it).

**Nits (no action required for the gate):** (a) the `pg_constraint` DO-block guards are catalog-wide
rather than schema-qualified - a same-named constraint in another schema would silently skip the add;
matches the PLAN-approved sketch verbatim and names are unique in this DB (verified), so acceptable;
(b) the probe DB name `bughunt_upgrade_probe` is fixed, so two concurrently running local pytest
processes would collide (CI shards have isolated clusters; local runs are serial by convention);
(c) `docs/implementation/DB-4/STATUS.md` "Current wave" is stale at Wave 1 (WAVE_LOG is current).

## Wave-gate answer

Substantively met on local PG: migration green on a disposable PG (fresh 26-chain bootstrap + idempotent
re-runs); catalog tests + fail-closed probe green (11/11 independently reproduced); tree re-verified at
review time - no competing `0026_*` on fork `main` (ends at `0025_level_ticket_results.sql`). Not yet
closeable: (i) the four minor doc/evidence fixes above (F1–F4, all doc-only), (ii) the second review
iteration per the wave contract, (iii) an observed CI run on postgres:17 (executor of record; also the
cross-version confirmation for F4), and (iv) the changes are still uncommitted (commit/push/PR update
pending). **GO for the fix pass; gate closes after those items.**

- R1, iteration 1, 2026-12-03. All runtime evidence collected on throwaway databases
(`bughunt_r1w4_iter1`, since dropped); `bughunt_test` was only queried read-only and its schema was
never modified; no `seed.py` was ever run against `bughunt_test`.
