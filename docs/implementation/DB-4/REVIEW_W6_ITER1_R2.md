# REVIEW - Wave 6, Iteration 1, Reviewer R2 (final adversarial pass)

- **Reviewer:** R2, fresh context (no prior reviewer's report visible). Iteration 1 of the
  Wave-6 final review per the wave contract.
- **Reviewed state:** branch `fix/db-4-event-scoped-state-integrity` @ `aa0477b` (clean tree);
  PR #70 living; remote head at review time `866f964` (see F3).
- **Method:** read-only. `git show` full-diff review of the last three commits
  (`1c305b1`, `866f964`, `aa0477b`); branch/remote/migration inventory via `git branch -a`,
  `git ls-files`, `git ls-remote origin` (read-only); wave-contract and ownership audits from
  WAVE_LOG/TODO/DECISIONS/ARCHIT_STATUS/SPEC; code spot-checks of every TODO/DATA_MODEL/WAVE_LOG
  claim touched by the three commits (nine D-2 sites, 0026 DDL, seed DELETE order, test counts,
  levels.py conflict target). No mutating command run; no test executed; no file edited except
  this review record.

## Verdict

**SATISFIED-WITH-CHANGES - GO for close-out after the F1 fold.** 0 blockers / 1 major / 2
process observations / 1 minor. No code regressions in the last three commits (they touch only
tests + docs). The ownership contract is fully intact - the SPEC's highest-priority rule holds
at every checkpoint. All five canonical TODO §4 deliverables have recorded dispositions; nothing
is undispositioned. The one major is a documentation-sync defect in the close-out itself
(STATUS.md stale vs WAVE_LOG's claim that its final state was recorded).

## 1. Wave-contract audit (six waves × 2 iterations × 2 fresh reviewers)

- On-disk count: **24 REVIEW_* files** under docs/implementation/DB-4/ - exactly
  W0–W5 × {ITER1_R1, ITER1_R2, ITER2_R1, ITER2_R2}; zero strays, zero missing.
- WAVE_LOG dispositions verified per wave: W0 (4 passes, gate PASSED), W1 (iter1 R1
  NOT-SATISFIED → iter2 both GO), W2 (iter1 found auth.py:570 gap → folded → iter2 both
  SATISFIED/GO), W3 (4 passes; wave correctly closed as blocked, zero activation leakage), W4
  (4 passes, gate PASSED), W5 (4 passes incl. a correctly-counted major for the ruff-format
  line, folded, gate PASSED).
- **No closed wave (0–5) is missing any of its four passes.**
- Wave 6 (closing): **0/4 review records on disk** at review time - this file is the first;
  WAVE_LOG's "Final review iterations (below)" is an empty placeholder and no
  `REVIEW_W6_ITER1_R1.md` exists in tree or history. This is the in-flight state, not a
  violation - but the Wave-6 gate cannot pass until all four passes (iter1 R1+R2, iter2 R1+R2)
  are recorded with dispositions (F2).

## 2. Ownership-contract audit (SPEC §3.2 - the highest-priority rule)

All six checkpoints PASS:

1. **His migration is NOT on the PR branch.** `backend/migrations/` ends at
   `0025_level_ticket_results.sql` + `0026_db4_constraint_hardening.sql`; no
   `0025_event_scoped_flow_uniqueness.sql` in tree, in `git ls-files`, or in any commit of the
   10-commit PR-branch history (`git log --name-only HEAD --not origin/main`).
2. **`levels.py` conflict target is still `(author_id, level_no)`** - `ON CONFLICT (author_id,
   level_no) DO NOTHING` at :481, with `event_id` already in the INSERT column list (:479–483),
   i.e. his conflict-target flip lives only on his branch, as recorded.
3. **TODO §6 attribution intact** - line 103 ends `(being worked on by Archit)`; §4 line 127
   "Preserve Archit's in-progress migration-0003 … Do not duplicate or remove his work" carried
   verbatim; the new Wave-6 progress note keeps the checkbox honestly open and names his open
   upstream PR #93 as the rider for that slice.
4. **His work appears only as record + throwaway branch.** PR-branch history touches only
   `ARCHIT_STATUS.md` (the discovery record - allowed); his test file
   `test_flow_uniqueness_event_scope.py` and ci.yml entry exist only on the tmp branch.
5. **The tmp branch was never pushed.** `tmp/db4-w5-integration` is local-only; `git ls-remote
   origin 'refs/heads/*'` shows no `tmp/db4-w5-integration` (only the fork's pre-existing
   `tmp/transcription-check`, unrelated). PR remote head `866f964` ≠ the tmp merge commit.
6. **WAVE_LOG credits him by name for the 0025 slice** - Wave 5 header ("Archit integration +
   activation; his PR #93"), "Archit's own: 7/7 PASSED", and the Wave-6 participant-keys rider
   note (lines 294/313/359/371/373).

## 3. Deliverables audit vs TODO.md §4 DB-4 canonical scope

| Canonical item | Disposition | Verified |
| --- | --- | --- |
| Tenant-scope `app.users.email` uniqueness (after login/tenant contract) | **BLOCKED on owner** - Q1/Q2 packet (DECISIONS, AUTH_EMAIL_BRIEF, STATUS blockers, TODO note); no 0027 authored; no login path touched | ✓ |
| `gt.gt_revisions` FK + `(challenge_version_id, revision_no)` unique | **DONE** - 0026 `:106/:110` (+ old index DROP `:118`); catalog tests + DATA_MODEL sync | ✓ |
| Execution-plane FKs - `team_id` may exist / `worker_id` may be phantom | `execution_jobs.team_id` verified-exists (0019:140, D-1: not re-added); `worker_id` verified-phantom (D-1: not invented); the two real ones (`execution_leases.worker_id`, `execution_results.lease_id`, RESTRICT, nullable) **DONE** in 0026 `:125/:129` | ✓ |
| Useful `review_items.status` index | **DONE** - partial `ix_app_review_items_active_queue` (0026 `:142`) + EXPLAIN evidence (WAVE_LOG Wave 4; SCHEMA_MAP §6 four-shape table) | ✓ |
| Event-scoped participant state (migration-0003 integration) | Queries **DONE** (Wave 2; all nine D-2 deterministic sites re-verified in code this pass - see §4); migration = **Archit's**, rides his PR; integration evidence recorded (Wave 5 tmp branch, 27-chain, 6/6 + 7/7 activation) | ✓ |

**Nothing in the canonical list is without a disposition.**

## 4. Last-three-commits regression scan (full diff review)

- `1c305b1` - test only: module-level key-gate in `test_db4_transitional_premerge.py`
  probing `pg_constraint` for the three `ux_*` names (names match ARCHIT_STATUS's read of his
  0025 exactly); DB-unreachable → treated as old keys (tests run, fail loudly - conservative);
  file contains exactly 4 tests as claimed. WAVE_LOG-only otherwise. **No regression.**
- `866f964` - test fold: gate DSN made conftest-consistent (`DATABASE_URL_ADMIN` primary;
  `PGPORT`/`TEST_DB` fallback mirrors conftest; `+psycopg` stripped; the ADMIN_URL-first
  hazard removed). Plus the four W5 review files + WAVE_LOG precision. **No regression.**
- `aa0477b` - docs only: DATA_MODEL sync (every added claim cross-checked against 0026's DDL
  line-by-line: both FKs RESTRICT+nullable, gt_revisions FK+unique, the two review_items
  indexes; participant-keys section untouched - correctly rides Archit's PR); TODO progress
  note (all claims spot-checked true); WAVE_LOG Wave-6 section. **No regression.**
- Independent code spot-checks this pass: nine D-2 sites all carry the deterministic
  `ORDER BY (e.status='live') DESC, e.created_at DESC, t.event_id, tm.team_id` (incl. the
  stage-event filter at the auto_submit site); seed.py gt-DELETE block precedes the app block
  (child-first within gt preserved); ci.yml wires only our three DB-4 test files.

## Findings

- **F1 (MAJOR - docs integrity, fold before close-out):** STATUS.md is stale at head. Its
  "Current wave" still reads "Wave 5 IN PROGRESS" and "Next action: Wave 5 … then Wave 6
  close-out", while WAVE_LOG records Wave 5 closed and Wave 6's sync + final verification done.
  The WAVE_LOG Wave-6 bullet "STATUS.md: final state recorded below" does not match the file -
  `aa0477b` did not touch STATUS.md. Per SPEC §9 STATUS.md is a living record; a maintainer
  reading it at merge time gets the wrong wave state and a wrong next-action. One status-sync
  edit (+ the push in F3) resolves it.
- **F2 (process):** Wave-6 review contract is 0/4 on disk at review time (this file = 1/4);
  `REVIEW_W6_ITER1_R1.md` is absent from tree and history, and WAVE_LOG's Wave-6 review
  section is an empty placeholder. Not a violation while the wave is closing, but the gate
  must not be declared PASSED until four passes with dispositions are recorded.
- **F3 (process):** Branch is ahead 1 - the Wave-6 commit `aa0477b` is not yet pushed to PR
  #70 (remote head `866f964`). Expected mid-close-out; the push (and any F1 fold) must land
  before close-out is declared complete.
- **F4 (minor):** Cosmetic line-cite drift in D-2-era records: the auto_submit D-2 site is now
  at :362 (recorded :353) and workspace_submissions at :80 (recorded :79) - patterns verified
  present; drift-only, no action required beyond an optional cite refresh.

## Final-state answer

**Yes - the workstream is in the correct final state for this PR**, with the F1 fold and the
F3 push still to be executed as the remaining close-out mechanics: the implementation PR is
complete per plan (Devansh-owned remainder fully implemented and verified: 309+1 skip, ruff
clean, recorded in WAVE_LOG Wave 6); the two genuine blockers are documented and correctly
gated (owner Q1/Q2 for tenant email; Archit's 0025 slice on his open upstream PR #93 with the
never-pushed tmp-branch integration evidence banked); the TODO checkbox stays honestly open.
The only inaccurate claim found anywhere in the close-out corpus is the WAVE_LOG/STATUS.md
sync gap (F1); TODO.md, DATA_MODEL.md, DECISIONS.md, and the code itself make no false claims.
