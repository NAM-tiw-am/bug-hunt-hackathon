# REVIEW W5 ITER1 R1 - fresh-context review of Wave 5 (Archit-integration evidence + transitional-test retirement)

**Reviewer:** R1, iteration 1. **Independent fresh context:** no prior exposure to this project, no other
reviewer's report read. **Scope:** commit `1c305b1` on `fix/db-4-event-scoped-state-integrity`
(base `e2af298`): the module-level key-gate in `backend/tests/test_db4_transitional_premerge.py` +
the WAVE_LOG Wave-5 section; the throwaway integration branch `tmp/db4-w5-integration` (merge
commit `68988fd`, treated as read-only evidence).

**Method (verify, don't trust):** full read of the gated test file, his
`0025_event_scoped_flow_uniqueness.sql`, `scripts/migrate.sh` ordering semantics, `conftest.py`
env plumbing, PLAN.md §3 Wave 5 / F7 rules / §7 test 2b; `git diff`/`ls-tree` on both branches.
Live PostgreSQL (local cluster 127.0.0.1:5434, PG 16.2 (the pg17-named directory carries 16.2 binaries; STATUS.md:16 records the delta), `pgadmin` trust, binaries
`/home/z/my-project/tools/pg17/bin`):

- **PR-branch DB `bughunt_test` (26-chain, 0 `ux_` keys - read-verified before and after):**
  `CI_PREPARED_DB=1 python -m pytest tests/test_db4_transitional_premerge.py -q` →
  **4 passed in 4.91s** (exactly as required; the gate correctly does NOT skip on old keys).
- **Gate dual behavior, both directions, empirically:**
  - keys present → module-level skip: scratch DB seeded with the three `ux_` names, `ADMIN_URL`
    pointed at it → `1 skipped` with reason *"pre-merge transitional window closed: Archit's
    0025 event-scoped keys are live (covered instead by test_db4_multi_event_isolation.py)"*;
  - DB unreachable → fails open to old-keys (tests run, loud): `ADMIN_URL` pointed at dead port
    5435 → **4 passed** (connection error swallowed only by the probe, never converted to a skip).
- **Full independent reproduction of the activation evidence on a fresh throwaway DB
  `bughunt_w5r1`** (detached `git worktree` of merge commit `68988fd`; scratch DB dropped and
  worktree removed afterwards; `bughunt_test` untouched):
  - `dev_db.sh` + `migrate.sh` → **`migrations applied: 27`**; `schema_migrations` holds BOTH
    `0025_event_scoped_flow_uniqueness.sql` and `0025_level_ticket_results.sql` + `0026_*`;
    live catalog has exactly the three `ux_*` event-scoped keys, zero old `*_user_id_*_key`s.
  - His `tests/test_flow_uniqueness_event_scope.py` → **7 passed** (file has exactly 7 tests).
  - `tests/test_db4_multi_event_isolation.py` → **6 passed** (file has exactly 6 tests).
  - The integration branch's UNGATED copy of the transitional file → **3 failed, 1 passed**,
    and the three failures are exactly `test_multi_membership_user_gets_deterministic_4xx_never_500`,
    `test_event_a_rows_untouched_by_the_multi_membership_4xx_paths`,
    `test_mixed_rows_draft_save_gets_deterministic_4xx_never_500` - precisely the WAVE_LOG's
    "3 failures = the transitional pre-merge tests" (control-user test still passes, counted
    among the passers, matching "152 passed + 3 failed").
  - The PR-branch GATED copy of the same file against the same 27-chain DB → **1 skipped**
    (module gate, correct reason) - the exact "new-keys chain → module skip" dual-behavior claim.
- Git evidence: `git log tmp/db4-w5-integration --oneline -3` → merge `68988fd` (parents
  `74e920a` + `281b8a6117`, conflict list = TODO.md only);
  `git diff 74e920a..tmp/db4-w5-integration --stat` → his six files (ci.yml, TODO.md, levels.py,
  `0025_event_scoped_flow_uniqueness.sql`, `test_flow_uniqueness_event_scope.py`,
  `DATA_MODEL.md`); integration `levels.py` keeps our 14 `event_id = CAST` predicates (count 14;
  the only hunk change is his conflict-target flip at :485); PR branch has NO `event_scoped` /
  `flow_uniqueness` file (`ls-tree -r | rg` empty), `git diff main...fix/db-4-… --
  backend/migrations/` shows ONLY `0026_db4_constraint_hardening.sql` (main=25, PR=26,
  integration=27 - arithmetic consistent), and PR `levels.py:481` is still
  `ON CONFLICT (author_id, level_no) DO NOTHING` (inside the :479-485 span).
  No remote ref contains `68988fd` and no `origin/tmp/db4-w5-integration` exists -
  **never pushed**; `origin/fix/db-4-…` head is `74e920a`, so the merge is not the PR head.

## Verdict: SATISFIED - 0 BLOCKER / 0 MAJOR / 2 MINOR (+1 informational)

## Review-question answers (task 1–5)

1. **The key-gate is correct on all four required properties.** (a) It queries *exactly* the
   three names Archit's 0025 actually creates - I read his migration's three guarded
   `ADD CONSTRAINT ux_participant_pointers_event_user / ux_participant_progress_event_user_level /
   ux_level_drafts_event_author_level` statements and confirmed them in the live 27-chain
   catalog; `count(*) = 3` means a partial state runs the tests instead of skipping (loud, not
   silent). (b) The skip reason names the supersession and the successor file verbatim. (c) The
   skip is reachable only when all three keys exist (empirically: absent → 4 passed; present →
   module skip). (d) DB-unreachable is handled `except (psycopg.OperationalError, OSError) →
   False` - the gate fails open to "run the tests", so an unreachable DB surfaces as test
   failures, never as a silent skip (empirically: dead-port ADMIN_URL → 4 passed on the real
   DB). Env plumbing is sound: conftest sets `DATABASE_URL_ADMIN` (from `TEST_DB`/`PGPORT`)
   before module import, the gate's `.replace("+psycopg", "")` yields a valid psycopg DSN, and
   the `?options=-c%20timezone%3DUTC` suffix is accepted. Required run on the current PR-branch
   DB: **4 passed** - exactly as the task demanded.
2. **WAVE_LOG Wave-5 section is internally consistent, and its load-bearing numbers reproduce.**
   27 = 26 + his (ls-tree count, fresh-DB apply count, both 0025s + 0026 coexisting; the
   `e` < `l` ordering claim matches `migrate.sh`'s glob-order + filename-PK tracking). The
   "3 failed transitional" = the documented retirement - reproduced exactly (the three
   multi-membership tests fail under the new keys because the swallowed inserts now SUCCEED;
   the control-user test passes). Dual-behavior claims reproduced in both directions.
   "6/6" and "7/7" match the files' actual test counts and pass fresh. The PLAN §3 Wave-5 /
   F7 rules cited (preserve both hunks; never drop his shard entry; never revert his :479-485
   line; throwaway branch never pushed) are real PLAN text and were followed. The full-regression
   part-1 "154 passed" number was not re-run (recorded evidence); everything falsifiable around
   it was verified.
3. **Integration evidence exists in git and is faithful.** Merge commit + six-file diff + 14
   predicates + his conflict-target line at :485 all confirmed. F7 conflict resolution verified
   in content: TODO.md keeps our Devansh assignment AND his three 2026-12-02 notes; ci.yml adds
   his test to a shard (all four DB-4/flow files present); levels.py auto-merge preserved both
   sides (only his hunk differs from our Wave-4 head).
4. **PR-branch purity holds.** Only `0026` in the migrations diff vs main; his migration and his
   tests absent from the PR branch; conflict target still `(author_id, level_no)` at :481 - so
   the flip correctly rides his PR (PLAN §5 note: an event-scoped target pre-merge would break
   current-main CI with "no unique or exclusion constraint matching").
5. **Honest closure: yes.** Every testable claim survived independent reproduction, including a
   fresh-DB rebuild of the exact activation scenario; the throwaway branch was never pushed and
   his PR head (`281b8a6117`) is unchanged as the merge's second parent. No false claims found.

## Findings (numbered)

1. **MINOR (doc accuracy, WAVE_LOG:330):** "The integration branch is deleted after evidence
   capture" - it is not: `tmp/db4-w5-integration` (68988fd) still exists locally, and the review
   cycle itself depends on it staying inspectable. Reword to future tense ("deleted after the
   review window closes") or delete the branch once iterations finish; as written the sentence
   is false at review time.
2. **MINOR (throwaway-branch-only, TODO.md in `68988fd`):** the TODO.md conflict resolution left
   a stray single-character line `D` above the "DB-4. Constraint and index hardening" bullet -
   a merge-editor artifact. Cosmetic, confined to the never-pushed branch; no action needed
   beyond awareness (if the branch is ever regenerated, resolve without the stray line).
3. **Informational:** "his PR #93 still OPEN" is not verifiable from git alone offline
   (open/closed is GitHub state). Consistent with local refs (upstream head `281b8a6117`
   unchanged, no merge of his branch into any remote main), and the throwaway-branch protocol
   is the correct hedge either way. Also: WAVE_LOG's "part 1 = 154 passed" and Ruff/Bandit/e2e
   were accepted as recorded evidence (not re-run); the substance around them was verified.

## Closeable answer

**Yes - Wave 5 closes honestly.** The gate is correct and proven dual-behavioral
(old-keys: 4 passed on the live PR DB; new-keys: module-level skip with the supersession
reason, reproduced both on a synthetic three-name catalog and on a genuine fresh 27-chain
integration DB); the 27-migration chain, 6/6, 7/7 and the 3-failure retirement all reproduced
independently from git alone; the PR branch carries only 0026 and keeps the old conflict
target; the throwaway branch was never pushed and his PR head is untouched. Fix the two
wording nits (branch-deleted sentence; optionally note the stray `D` artifact) and Wave 5 is
closeable as SATISFIED.
