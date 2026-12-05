# DB-4 Wave 5 - Review Iteration 2, R2 (fresh context, independent)

- Reviewer: R2, iteration 2, general-purpose sub-agent; **completely fresh** - iteration-1 reviews
  (`REVIEW_W5_ITER1_R1.md` / `REVIEW_W5_ITER1_R2.md`) were read only **after** my own checks were done,
  purely to cross-check that their folded fixes verified.
- Scope (task brief): the amended fold commit (brief named `dacbdb3`; see Observation A), the final
  key-gate code, the WAVE_LOG Wave-5 honest-claims pass, git hygiene, and the closeable answer.
- Method: verify, don't trust - every load-bearing number was re-derived from git and **reproduced
  live** on real PostgreSQL (127.0.0.1:5434, PG 16.2 binaries — the pg17-named directory carries 16.2, see STATUS.md:16 — `pgadmin` trust). No claim was accepted
  on the strength of the log alone where it could be re-run.

## Verdict: SATISFIED - 0 blocker / 0 major / 2 minor (+3 observations)

Wave 5's substance - the key-gate, its dual behavior, the retirement semantics, the integration
evidence, and the WAVE_LOG record - verified end-to-end and is sound. One trivial fold (a `ruff
format` line) and one record-keeping nit remain; neither affects behavior, evidence, or the gate.

---

## Check 1 - the amended fold commit

- The brief named head `dacbdb3`; the actual HEAD is **`9d9a6d0`** (same message, same parent
  `1c305b1`). `dacbdb3` is now a **dangling** commit (no branch contains it); the post-brief amend
  added exactly one line change: `.replace("+psycopg", "")` moved so it applies to the **resolved**
  DSN (`(env or fallback).replace(...)`), not just the default. That delta is *required*: conftest's
  `DATABASE_URL_ADMIN` is a SQLAlchemy-style `postgresql+psycopg://…` URI, and raw `psycopg.connect`
  rejects the `+psycopg` scheme. Reviewed content = `9d9a6d0` (superset of `dacbdb3`). **Observation A.**
- Full diff of `9d9a6d0`: (1) gate DSN resolution - `DATABASE_URL_ADMIN` first (conftest-set), dead
  fallback now derived from `PGPORT`/`TEST_DB` with conftest's own defaults, `+psycopg` stripped;
  (2) WAVE_LOG - per-part regression file lists + the integration-branch retention rewording;
  (3) the two iteration-1 review files (pure additions, +121/+165). Nothing else. No unintended
  code/schema/test-behavior change - **except** one new minor (Finding 1): the rewritten DSN line is
  126 chars and `ruff format --check` now wants to rewrap it (pre-fold file was format-clean).

## Check 2 - key-gate end to end (the required run + environments)

- **Required run, current PR-branch DB** (`bughunt_test`: 26-chain, head `0026_db4_constraint_
  hardening`, zero `ux_*` event keys - read-verified before and after): `CI_PREPARED_DB=1 pytest
  tests/test_db4_transitional_premerge.py` from `backend/` → **4 passed in 5.00s**. Gate correctly
  does NOT skip on old keys.
- **Conftest `?options` question, answered empirically:** conftest sets `DATABASE_URL_ADMIN =
  postgresql+psycopg://pgadmin@127.0.0.1:5434/bughunt_test?options=-c%20timezone%3DUTC`; the gate
  strips `+psycopg` → psycopg 3.3 accepts the URI **including the percent-encoded options query**
  (direct connect succeeded; `SHOW timezone` = `UTC`; the 4-pass run used this DSN). No misbehavior.
- **Dual behavior, both directions, reproduced on a fresh new-keys chain** (throwaway DB from a
  `tmp/db4-w5-integration` worktree: `dev_db.sh` grants + `migrate.sh` → 27 migrations, all three
  `ux_*` constraints live):
  - gated module (PR-branch copy) → **1 skipped** (module-level, correct supersession reason);
  - `test_db4_multi_event_isolation.py` → **6/6 PASSED**;
  - the tmp branch's pre-gate copy of the transitional file → **3 failed + 1 passed** - exactly the
    recorded trio (`multi_membership_4xx`, `event_a_rows_untouched`, `mixed_rows_draft_save`);
    the control-user test passes. Scratch DB and worktree dropped after capture; `bughunt_test`
    untouched (old keys + 0026 head re-verified after cleanup).
- **Remaining-environments sweep:** conftest always (re)sets `DATABASE_URL_ADMIN` from
  `PGPORT`/`TEST_DB` before module import, so CI's `PGPORT=5433` service container resolves
  correctly; the old `ADMIN_URL`-first branch (iter-1 R2 Minor 1) is gone - the silent-skip vector
  no longer exists; unreachable DB → `except (psycopg.OperationalError, OSError)` → False → tests
  RUN and fail loudly, never a silent skip; the query touches only `pg_constraint`, so an
  un-migrated-but-reachable DB can't confuse it. **No environment found where the gate misbehaves.**

## Check 3 - honest-claims final pass over WAVE_LOG Wave-5

Verified true (each reproduced or read from git/live):
- 27 migrations on the integration branch (ls-tree count = fresh-apply count; both `0025_*` files
  coexist with `0026`; the `e` < `l` ordering is the observed apply order). ✓
- 6/6 and 7/7 match the files' actual test counts and pass live on the new-keys chain. ✓
- Part 1 = **154** and part 2 = **152+3 = 155** - reproduced to the test by `--collect-only` on
  the tmp branch with the now-recorded file lists (12 files → 154 collected; 11 files → 155
  collected; arithmetic = Wave 4's verified 309). The pass *counts* remain recorded evidence (not
  re-run here); everything falsifiable around them was re-derived. ✓
- Merge mechanics: parents `74e920a` + `281b8a6117` ✓; TODO.md both hunks + both attributions ✓
  (incl. the stray `D` line - iter-1 R1 Minor 2, still present, cosmetic, never-pushed branch);
  levels.py keeps our event-scoped predicates with his conflict-target flip at :485 ✓; ci.yml
  carries all four DB-4/flow shard files incl. his ✓.
- Retention wording is now TRUE: `tmp/db4-w5-integration` **is** retained locally, unpushed,
  slated for Wave-6 deletion (iter-1 R1/R2 Minor fixed). ✓
- "his PR #93 still OPEN, head unchanged `281b8a6117`" - **verified live via the GitHub API**
  (state=open, head sha `281b8a6117…`, updated 2026-12-02T15:35:04Z) - upgrades iter-1 R1's
  offline-unverifiable informational item to verified-true. ✓
- "Full regression" = the two CI-shard-equivalent 23-file lists (309 tests; 6/6 and 7/7 reported
  separately) - same convention as Wave 4's close-out record; the file lists now recorded make the
  split reproducible (they reproduce exactly, see above).

## Check 4 - git hygiene

- `git status` clean; `ruff check .` repo-wide passes. ✓
- `tmp/db4-w5-integration` exists only locally - no `origin/tmp/db4-w5-integration` (the only
  `origin/tmp/*` ref is the unrelated pre-existing `origin/tmp/transcription-check`, correctly
  pre-recorded in iter-1 R2 O1); it is not the PR head. ✓
- PR branch migration diff vs main = **`0026_db4_constraint_hardening.sql` only** (154 insertions,
  one file); his `0025_event_scoped_flow_uniqueness.sql`, his tests and the conflict-target flip are
  absent from the PR branch, as recorded. ✓
- PR branch is ahead of origin by 3 (`e2af298`, `1c305b1`, `9d9a6d0`) - the normal mid-wave state;
  the push belongs to the wave close-out, not to this review.

## Check 5 - wave-gate answer

**Yes - closeable.** See below.

## Findings register

| # | Severity | Finding | Disposition suggestion |
|---|----------|---------|------------------------|
| 1 | minor | The amended fold's DSN line (`test_db4_transitional_premerge.py:61`, 126 chars) fails `ruff format --check`; CI's backend-quality job runs `ruff format --check .` at repo root. Pre-fold the file was format-clean; note `scripts/e2e_journey.py` + `scripts/four_level_journey.py` are already format-dirty on **main** (pre-existing, not ours). | One-command fold at wave close: `ruff format tests/test_db4_transitional_premerge.py` (behavior-neutral - 4 passed verified on the exact current bytes). Do it before the close-out push. |
| 2 | minor | WAVE_LOG Wave-5 still ends at "### Review iterations (pending)" with no iteration summaries, while both iteration-1 reports are already committed (Wave 4 used the same placeholder-then-fill pattern; not a false claim, just an unfilled record). | Fill the section at gate close with both iterations' verdicts + this fold, as Wave 4 did. |
| O-A | obs | Brief/head drift: task brief named `dacbdb3`; HEAD is `9d9a6d0` (dangling `dacbdb3` superseded by the `+psycopg`-strip amend - necessary and correct). | Record in WAVE_LOG/at close so a future pass doesn't hunt a dead hash. |
| O-B | obs | Sandbox residue (non-repo, inert): stale DBs `bughunt_test_r1i2` + `db4_r1i2_test` (25-chain, old keys), `db4_iter2_skip` (27-chain, new keys - evidently the iteration-2 R1 session's module-skip reproduction; corroborates that the skip side was re-verified empirically), and a stale worktree `/tmp/db4w5` (detached at `68988fd`) - all from earlier reviewer sessions. | Wave-6 cleanup sweep; I removed only my own artifacts (`w5r2_scratch` DB dropped, worktree removed). |
| O-C | obs | PR #93 state/head now live-verified (open, `281b8a6117` unchanged). | Upgrades iter-1 R1 informational #3 to verified; no action. |

## Closeable answer

**Yes.** The gate is correct and dual-behavioral (old-keys: 4 passed on the live PR DB; new-keys:
module-level skip with the supersession reason - both reproduced by me, the new-keys side on a
genuine fresh 27-chain DB); every number in the WAVE_LOG Wave-5 section reproduces (27 / 6/6 / 7/7 /
154 / 152+3 / the exact 3-failure trio); the merge evidence, retention wording and the PR-93
open/unchanged claim are all true; the tmp branch was never pushed and the PR branch carries only
0026. Iteration-1's four minors are all folded and independently re-verified. Before closing: fold
Finding 1's one-line format fix (Finding 2's record fill and the close-out push complete the
convention). No blocker, no major, nothing that undermines the pre-merge guard, the retirement path,
or the evidence.

## Reproduction record (for a future fresh-context pass)

- Live PR DB `bughunt_test` (26-chain, head 0026, zero `ux_*`): transitional module **4 passed**
  (CI_PREPARED_DB=1); psycopg accepts the conftest DSN with the `?options` query (timezone=UTC).
- Fresh scratch DB (tmp-branch worktree: `dev_db.sh` DB-grants + `migrate.sh`): 27 migrations, three
  `ux_*` live. Gated module → 1 skipped; `test_db4_multi_event_isolation.py` → 6 passed; tmp's
  pre-gate transitional copy → 3 failed + 1 passed (the recorded trio).
- Collect-only on the tmp branch: part-1 file list = 154, part-2 file list = 155; multi-event file
  = 6 tests; flow-uniqueness file = 7 tests.
- GitHub API: PR #93 state=open, head `281b8a6117d6ee6fd4d645c834f2561fc62e374a` (unchanged).
- Git: `git diff main HEAD -- backend/migrations` = 0026 only; no origin ref contains `68988fd`;
  working tree clean; `ruff check .` passes; `ruff format --check .` = 3 dirty files (1 ours -
  Finding 1; 2 pre-existing on main).
