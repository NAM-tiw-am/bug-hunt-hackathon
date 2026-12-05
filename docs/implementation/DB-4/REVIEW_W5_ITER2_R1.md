# REVIEW W5 ITER2 R1 - fresh-context review of Wave 5, iteration 2 (fold verification + new-issue hunt)

**Reviewer:** R1, iteration 2, independent fresh context. **Method:** every load-bearing claim
reproduced live on the real cluster (`127.0.0.1:5434`, PG 16.2 (the pg17-named directory carries the 16.2 binaries — STATUS.md:16 records the delta; CI's postgres:17 remains the cross-version executor of record), `pgadmin` trust, binaries
`/home/z/my-project/tools/pg17/bin`). Own findings were completed BEFORE the iteration-1 reviews
(`REVIEW_W5_ITER1_R1.md`, `REVIEW_W5_ITER1_R2.md`) were read; the concurrent iteration-2 R2 report
was NOT read (independence). **Scope:** head `9d9a6d0` on `fix/db-4-event-scoped-state-integrity`
- the four iteration-1 folds + the Wave-5 gate.

**Reproduction artifacts (all cleaned up afterwards):** scratch DB `db4_iter2_skip` (cloned from
`bughunt_test`, Archit's 0025 mirrored by hand: 3 `ux_*` ADDs + 3 old-key DROPs + replacement
index + `schema_migrations` row) + a detached worktree at `68988fd`; dropped/removed after
capture; `bughunt_test` untouched; working tree clean at `9d9a6d0`.

## Verdict: SATISFIED on substance - 0 BLOCKER / 1 MAJOR / 2 MINOR / 3 informational

## Fold verification (the four iteration-1 minors + the five brief questions)

1. **Key-gate DSN resolution - CORRECT, and genuinely connecting.** The gate now reads
   `DATABASE_URL_ADMIN` (the variable conftest actually exports, built from the run's
   `PGPORT`/`TEST_DB`) with a dead-default fallback that mirrors conftest's shape
   (pgadmin@127.0.0.1:$PGPORT/$TEST_DB, same 5434/bughunt_test defaults); the old broken
   `ADMIN_URL`-first branch is gone (diff `1c305b1..9d9a6d0`).
   - **Required run:** `CI_PREPARED_DB=1` from `backend/` on the current old-keys DB
     (`bughunt_test`: old `*_user_id*` keys present, 0 `ux_*`) → **4 passed in 5.15s**.
   - **The gate connects, not excepts:** direct invocation with conftest's env → returned
     `False` while a live cursor counted 0 event keys on the resolved DSN (the exception
     fallback would also have returned False; this proves the real connection).
   - **Skip path:** simulated new-keys DB (`TEST_DB=db4_iter2_skip`) → **module-level
     skip** with the correct window-closed reason; fallback DSN standalone → `True`.
2. **WAVE_LOG Wave-5 wording - consistent, and the 154/152 partition REPRODUCED EXACTLY
   (previously not reproducible).** Retention wording ("RETAINED locally until the Wave-6
   close-out… never pushed; deleted at Wave 6 close") matches reality: the branch exists
   locally, no remote ref. On the faithful integration sim (worktree @ `68988fd`, new-keys DB):
   - part 1 (the 12 listed files) → **154 passed** - bit-exact;
   - part 2 (the 11 listed files) → **152 passed + 3 failed**, and the 3 failures are
     exactly `test_multi_membership_user_gets_deterministic_4xx_never_500`,
     `test_event_a_rows_untouched_by_the_multi_membership_4xx_paths`,
     `test_mixed_rows_draft_save_gets_deterministic_4xx_never_500` (control passes) -
     bit-exact;
   - activation evidence: multi-event + his flow-uniqueness files → **13 passed** = the
     6/6 + 7/7 claims; **27 migration files** with `0025_event_scoped_flow_uniqueness.sql`
     ordered before `0025_level_ticket_results.sql` (`e` < `l`).
3. **Integration branch evidence - intact and faithful.** Merge `68988fd` (parents
   `74e920a` + `281b8a6117`, six-file diff = only his files); levels.py keeps our 14
   event-scoped predicates + his `ON CONFLICT (event_id, author_id, level_no)` flip;
   ci.yml carries all four DB-4/flow test files incl. his; TODO.md keeps our Devansh
   assignment + his three 2026-12-02 landed notes; **never pushed** (only remote tmp/* is
   the unrelated pre-existing `origin/tmp/transcription-check`).
4. **PR-branch purity - holds.** Migrations diff vs main = only `0026_db4_constraint_
   hardening.sql`; `levels.py:481` still `ON CONFLICT (author_id, level_no)`; no Archit
   file (neither his migration nor his test) on the PR branch.
5. **Wave-gate - see the closeable answer below.**

## New findings

1. **MAJOR (CI regression in the fold commit; one-line fix): `ruff format` violation at
   `backend/tests/test_db4_transitional_premerge.py:61`.** The long `dsn = …` line
   introduced by `9d9a6d0` exceeds the formatter's wrap (ruff.toml: line-length 120,
   "enforced by CI (ruff check + ruff format --check)"). Running CI's exact step
   (`ruff format --check .` at repo root, pinned `ruff==0.17.6`) → **1 file would be
   reformatted** - this file. The required `backend-quality` check will go red the moment
   the branch is pushed, so the wave's "commit/push/PR update" exit cannot be green until
   the line is wrapped (fix: the exact reformat ruff prints). Note: two further violations
   (`scripts/e2e_journey.py:319`, `scripts/four_level_journey.py:533`) pre-exist verbatim
   on `origin/main` and are untouched by this branch - out of scope, recorded for awareness.
   `ruff check .` (lint) passes clean repo-root.
2. **MINOR (doc completeness): WAVE_LOG "### Review iterations (pending)" is still a bare
   stub.** Every prior wave folds each iteration's verdict into WAVE_LOG; Wave-5's iter-1
   results (and the four minors' fold dispositions) live only in the review files. Fold the
   iteration record at wave close, per convention.
3. **MINOR (wording precision):** "the 3 failures are exactly the transitional pre-merge
   tests" is precisely *3 of the 4* tests in that file (the single-event control passes -
   my reproduction confirms). Count is explicit and the claim is honest as scoped, but
   "3 of the 4" would be exact.
4. *Informational:* the gate's `count(*) = 3` is catalog-wide (no `conrelid` filter); a
   same-named constraint in another schema could in principle compose a false 3 - any
   realistic collision overshoots (>3 → False → tests run, fail-visible). Negligible.
5. *Informational:* the stray `D` line at TODO.md:127 of `68988fd` (merge artifact; neither
   parent has it - found independently; also iter-1 R1 Minor 2) is still present on the
   throwaway branch; no action beyond awareness if the branch is ever regenerated.
6. *Informational:* the branch is 3 commits ahead of origin (`e2af298`, `1c305b1`,
   `9d9a6d0`) - push + PR-text update pending at close per the PLAN exit criterion.

## Closeable answer

**Substance: yes - closeable after one mechanical fix.** All four iteration-1 folds are
verified in place and empirically sound; the previously not-reproducible 154/152 partition
now reproduces bit-exactly in both directions of the key-gate; the integration evidence,
PR purity, and never-pushed status all hold. The single MAJOR (ruff-format line, introduced
by the fold itself) must be fixed before the push, else the required backend-quality check
fails - a one-line reformat, then Wave 5 closes as SATISFIED. Fold Minor 2 (iteration
record) at close.
