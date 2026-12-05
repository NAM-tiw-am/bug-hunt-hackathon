# DB-4 Wave 5 - Review Iteration 1, R2 (fresh context, independent)

- Reviewer: R2, general-purpose sub-agent, fresh context; no prior reviewer's report read.
- Scope: commit `1c305b1` (Wave 5 key-gate retirement) + the WAVE_LOG Wave 5 section + the
  throwaway integration evidence, per the reviewer brief's six emphases.
- Method: everything load-bearing was **reproduced live** on real PostgreSQL in this sandbox
  (both the old-keys PR-branch DB and a fresh throwaway DB carrying the full integrated
  27-migration chain). Details inline below.

## Verdict: SATISFIED-WITH-NITS - 0 blocker / 0 major / 4 minor (+2 observations)

Wave 5's substance is verified end-to-end and is sound. The nits are hardening/record-accuracy
items, none of which can silently disable the pre-merge guard in this repo's harness.

---

## 1. Key-gate soundness (test_db4_transitional_premerge.py @ 1c305b1)

**Structure.** `1c305b1` is a pure addition to the file (+36 lines: `os` import, the
`_event_scoped_keys_present()` helper, the module-level `pytest.skip(..., allow_module_level=
True)` call) - 0 deletions, 0 modifications. The four old-keys tests and fixtures below the
gate are byte-identical to the pre-Wave-5 file; history trivially preserved.

**Connection handling.** `dsn = os.environ.get("ADMIN_URL") or os.environ.get(
"DATABASE_URL_ADMIN", "<default>").replace("+psycopg", "")`. Precedence note: the
`.replace()` binds to the `DATABASE_URL_ADMIN` lookup only, and `ADMIN_URL` is passed through
verbatim. In this repo's harness, `conftest.py` never exports `ADMIN_URL`; it sets
`os.environ["DATABASE_URL_ADMIN"] = postgresql+psycopg://pgadmin@127.0.0.1:{PGPORT}/{TEST_DB}
?options=...` - the gate strips `+psycopg` → a valid libpq URI for exactly the DB the app
engine targets (same `TEST_DB`/`PGPORT`). Proven live (see below): the skip fired via the
conftest-derived DSN on the new-keys DB, and the guard ran via the same DSN on the old-keys DB.

**Constraint names.** The gate's three names are a verbatim match for Archit's
`0025_event_scoped_flow_uniqueness.sql` (`ux_participant_pointers_event_user`,
`ux_participant_progress_event_user_level`, `ux_level_drafts_event_author_level`) and for
`test_db4_multi_event_isolation.py`'s gate - consistent across both modules. The query
`count(*) = 3` requires exactly all three; old-keys DBs have none of them.

**Failure direction.** `except (psycopg.OperationalError, OSError): return False` - an
unreachable DB or unparseable DSN yields "old keys" → the tests RUN → any real breakage is
fail-visible, never a silent skip. There is no code path that returns True without the three
constraints actually existing in the connected database.

**Silent-disable audit.** The only theoretical silent-disable path: an externally exported
`ADMIN_URL` env var pointing at a *different* database that already has the keys while the
test DB has old keys (the gate would query the wrong DB and skip). Nothing in the repo, CI
workflow, or scripts sets `ADMIN_URL` (grepped: only conftest's Python constant exists, which
is not exported). Inert here, latent elsewhere → Minor 1.

**Live proof (both directions):**
- Old-keys side: the live `bughunt_test` carries exactly the PR branch's 26-file chain
  (`app.schema_migrations` = 26, head `0026_db4_constraint_hardening`; the three old
  `*_key` constraints present; no `ux_*` flow constraints) → gate = False → `pytest
  tests/test_db4_transitional_premerge.py` = **4 passed** in 4.95 s. Guard intact.
- New-keys side: fresh throwaway DB `db4w5r2` provisioned with the tmp branch's full chain
  (27 migrations applied; the three `ux_*` constraints live in `pg_constraint`) → with the
  gate file in place, the module **skips at collection** ("pre-merge transitional window
  closed…") while `test_db4_multi_event_isolation.py` and Archit's
  `test_flow_uniqueness_event_scope.py` run (13 passed + 1 skipped in one session).

Ruff + format clean on the file.

## 2. Retirement logic

Retired, not deleted: the four tests remain in the file below the gate; the gate is the
retirement mechanism, with an explicit skip reason naming the superseding module
(`test_db4_multi_event_isolation.py`) - matching PLAN §7 test 2b's "retire or fold when the
new keys land".

**Obsolescence verified live, not just argued:** with the PRE-gate file on the 27-chain DB,
exactly **3 failed + 1 passed**:
- `test_multi_membership_user_gets_deterministic_4xx_never_500` FAILED - under
  `ux_*` event-scoped keys the (event,user)/(event,user,level)/(event,author,level) inserts
  into event B legally SUCCEED; the old 4xx expectations are obsolete;
- `test_event_a_rows_untouched_by_the_multi_membership_4xx_paths` FAILED - rows now
  legitimately materialize in B;
- `test_mixed_rows_draft_save_gets_deterministic_4xx_never_500` FAILED - the mixed-rows shape
  is impossible under new keys: `ux_level_drafts_event_author_level` =
  UNIQUE(event_id, author_id, level_no) means the B-event draft insert no longer conflicts
  with event A's row (read from the 0025 migration text and confirmed behaviorally);
- the single-event control test PASSED (valid under both key regimes).

**Mixed-rows mitigation pinning:** on old-keys chains the mitigation stays pinned by this
very module (the 4th test ran and passed live on the PR DB); under new keys the scenario
cannot exist. Correct retirement semantics.

## 3. Honest-claims audit - WAVE_LOG Wave 5

Independently verified true:
- "27 migrations" - 27 applied on the fresh throwaway DB; ordering claim observed live
  (`applying 0025_event_scoped_flow_uniqueness.sql` before `applying
  0025_level_ticket_results.sql`, both before 0026; all three coexist). ✓
- "6/6 PASSED" multi-event isolation - reproduced live. ✓
- "7/7 PASSED" Archit's own tests - reproduced live. ✓
- "3 failed = the transitional ones" - reproduced exactly (3F+1P, above). ✓
- "Dual behavior proven" - reproduced live in BOTH directions (4/4 old-keys; module skip
  new-keys). ✓
- Merge mechanics: merge commit parents = `74e920a` + `281b8a6117` (matches the recorded
  heads; local `upstream/fix/migration-0003-event-id-uniqueness` ref = `281b8a6117`). ✓
- levels.py: byte-diff between PR head and tmp = exactly his `ON CONFLICT (event_id,
  author_id, level_no)` flip + its 4 comment lines; our event-scoped predicates untouched
  (109→111 `event_id` refs). ✓
- ci.yml: all four DB-4/flow test files in shards incl. his. ✓
- Ruff/format clean. ✓

Not bit-exactly reproducible from the record (Minor 3): the "154 + 152 + 3 failed" two-part
regression - the per-part file lists are not specified in WAVE_LOG, so the exact split can't be
re-run verbatim; arithmetic is internally consistent (154+152+3 = 309 = Wave 4's verified
309-pass baseline, with 6/6 and 7/7 reported separately), and the load-bearing subsets were
all reproduced live. My full-suite re-run reached ~87 % all-green before hitting my tool
timeout (not completed; recorded honestly as partial).

Minor 2 (record accuracy): WAVE_LOG says "The integration branch is deleted after evidence
capture" - `tmp/db4-w5-integration` still exists locally (it had to, for this review to read
its TODO.md). Either delete it at wave close or reword to "to be deleted at wave close".

## 4. Merge-conflict resolution record (TODO.md)

Verified on `git show tmp/db4-w5-integration:TODO.md`: both hunks preserved -
- §3 migration-0003 item: our "This is the same work as DB-4/AUD-040; implement it once, not
  as a second migration" + his "**Partially landed 2026-12-02 (DB-4 slice):** migration
  `0025_event_scoped_flow_uniqueness.sql` … the draft upsert's `ON CONFLICT` target …
  follows the new key (regression tests in `tests/test_flow_uniqueness_event_scope.py`)";
- §5 DB-4 entry: our Devansh assignment wording intact + his "**Landed 2026-12-02, the
  migration-0003 slice only:** …" + his test-file attribution.
Both hunks, both attributions - the WAVE_LOG claim is accurate.

## 5. Throwaway branch never pushed

No `origin/tmp/db4-w5-integration` (or any `*db4-w5*`) remote-tracking ref exists; the branch
is local-only and is not the PR head (PR head = `origin/fix/db-4-event-scoped-state-integrity`
@ `1c305b1`). ✓ Caveat on the literal check: `git branch -r | grep tmp` is NOT empty - it
shows `origin/tmp/transcription-check`, an unrelated pre-existing remote branch (2026-11-29,
combine/pr30 workstream, predates DB-4). Record this so a future pass doesn't misread it as
leakage.

## 6. Wave-gate answer

**Not closeable at iteration 1.** The Wave 5 review contract (two iterations × R1+R2 fresh
contexts, per PROMPT.md) has only iteration 1 complete (R1 + this R2). Substance verdict:
SATISFIED-WITH-NITS - nothing found that undermines the gate, the retirement, or the evidence.
Closeable after: iteration 2 (R1+R2) passes, Minor 2 is folded (delete/reword the branch
claim), and Minors 1/3/4 are dispositioned (accept-as-recorded or harden).

---

## Findings register

| # | Severity | Finding | Disposition suggestion |
|---|----------|---------|------------------------|
| 1 | minor | Gate's `ADMIN_URL`-first branch: inert in this harness (nothing sets it; conftest only sets `DATABASE_URL_ADMIN`), but an externally exported `ADMIN_URL` pointing at a keys-bearing DB while the test DB has old keys would silently skip the guard. | Prefer `DATABASE_URL_ADMIN` first, or import conftest's `ADMIN_URL` constant (pattern of `test_db4_catalog_integrity.py`), or drop the env branch. |
| 2 | minor | WAVE_LOG "integration branch is deleted" vs reality: `tmp/db4-w5-integration` still exists locally. | Delete it at wave close (after iteration-2 reviews no longer need it) or reword the log line. |
| 3 | minor | The 154/152 two-part regression split is not reproducible from the record (file lists unspecified); core numbers reproduced live. | Record the per-part file lists in WAVE_LOG (one line each), or note the split as "the two CI-shard-equivalent local lists". |
| 4 | minor | The gate's hardcoded default DSN (port 5434, `bughunt_test`) ignores `PGPORT`/`TEST_DB`; dead path in practice (conftest always sets `DATABASE_URL_ADMIN` before collection - proven live). | Cosmetic hardening; optionally derive from `PGPORT`/`TEST_DB`. |
| O1 | obs | `git branch -r | grep tmp` shows the unrelated, pre-existing `origin/tmp/transcription-check` (2026-11-29, not DB-4). | Record; do not mistake for leakage. |
| O2 | obs | PLAN Wave-5 task (4)'s PR-branch TODO.md narrative + DATA_MODEL.md participant-key updates are outstanding (carried to Wave 6 close-out; WAVE_LOG does not claim them done - honest). | Carry into Wave 6 checklist. |

## Reproduction record (for a future fresh-context pass)

- Live old-keys DB `bughunt_test`: 26-file chain (head `0026_db4_constraint_hardening`), old
  `*_key` constraints present, no `ux_*` flow constraints → transitional module 4/4 passed.
- Fresh throwaway DB `db4w5r2` (from a `tmp/db4-w5-integration` worktree): dev_db.sh +
  migrate.sh → 27 migrations; three `ux_*` constraints live. Gate file in place → 13 passed +
  1 module-skip (isolation 6/6, Archit 7/7). Pre-gate transitional file → 3 failed + 1 passed
  (the obsolete trio). Throwaway DB dropped and worktree removed after capture.
