# REVIEW - Wave 6, Iteration 1, Reviewer R1 (final close-out pass)

- **Reviewer:** R1, fresh context (no other reviewer's report read before verdict; R2's
  on-disk file was only consulted after independent checks to cross-reference gate state).
- **Reviewed state:** branch `fix/db-4-event-scoped-state-integrity` @ `aa0477b`; working
  tree carries one uncommitted edit (`docs/implementation/DB-4/STATUS.md` final-state sync)
  plus untracked `REVIEW_W6_ITER1_R2.md`.
- **Method:** read-only tight scope per the wave contract - TODO.md DB-4 entry diff vs
  `866f964`, greps for the three note claims, `0026` DDL vs the four DATA_MODEL entries,
  `git log` vs the STATUS final-state line, honesty sweep of STATUS.md + WAVE_LOG.md,
  review-record inventory. No mutating command run; no test executed; the only write is
  this file.

## Verdict

**SATISFIED - 0 blockers / 0 majors / 3 minors (nits) + 2 process observations.**
Every checked claim in the Wave-6 docs corpus is true; the ownership contract is intact;
the honesty rule (CI never started, PR #70 unmerged) is respected everywhere. The
remaining items are close-out mechanics, not defects.

## Findings

1. **TODO.md DB-4 entry - PASS.** `git diff 866f964..HEAD -- TODO.md` touches only the
   DB-4 block: the Archit attribution sentences (lines 127–128) pass through verbatim as
   unchanged context, and his §6 deferred-remainders note (line 103, ending "(being worked
   on by Archit)") is untouched. The checkbox is honestly OPEN (`- [ ]`).
   The progress note's three claims verified: (a) `backend/migrations/0026_db4_constraint_hardening.sql`
   exists on the branch; (b) `grep "DECISIONS.md D-2" backend/app` = exactly 9 occurrences
   (8 files; workspace.py ×2), and all 9 carry the deterministic
   `ORDER BY (e.status='live') DESC, e.created_at DESC, t.event_id, tm.team_id`; (c)
   `grep "(tenant_id, lower(email)" backend/` = zero matches - no email-identity code.
2. **docs/DATA_MODEL.md - PASS.** The diff vs `866f964` contains exactly four hunks, and
   each matches the 0026 DDL byte-for-byte in substance: `review_items` →
   `ix_app_review_items_active_queue (priority, created_at, id) WHERE status IN ('open','claimed')`
   (0026:142–143); `execution_leases.worker_id` → FK to `execution_workers(worker_id)`,
   ON DELETE RESTRICT, nullable (0026:124–126); `execution_results.lease_id` → FK to
   `execution_leases(lease_id)`, ON DELETE RESTRICT, nullable / retained evidence
   (0026:128–130); `gt_revisions` → FK to `app.challenge_versions(id)` RESTRICT +
   `UNIQUE (challenge_version_id, revision_no)` (0026:104–112). The participant-keys
   section was NOT edited (no hunk touches it).
3. **STATUS.md working tree - PASS.** Final-state line matches `git log`: Waves
   0/1/2/4/5 CLOSED at `bc94980`/`447e498`/`00ccff4`/`74e920a`/`866f964` (each is that
   wave's closing commit); Wave 3 BLOCKED (owner Q1/Q2, `e2af298` record); Wave 6 stated
   as *closing* - accurate, since the four review passes are not yet recorded. Next-action
   line is sensible for a resuming agent (answer Q1/Q2 → unblock Wave 3; merge/comment
   upstream PR #93; start from WAVE_LOG's final entries + DECISIONS.md pending questions).
4. **Honesty sweep - PASS.** STATUS.md/WAVE_LOG.md contain no merged/deployed/CI-green
   false claim for DB-4: PR #70 is recorded OPEN; WAVE_LOG records "CI still not starting -
   recorded honestly" and "PR #70 CI at last look: no checks reported yet"; the Wave-6
   "309 passed + 1 skip / ruff clean" evidence is explicitly local PG 16.2. The only
   "MERGED" strings are the factual pre-DB-4 remote snapshot (fork PR #67 @ `22dadfe`,
   upstream `e04def4`). WAVE_LOG's "STATUS.md: final state recorded below" was the R2 F1
   gap - the uncommitted working-tree edit now makes it true (commit still pending).
5. **Minor 1 (nit, TODO wording):** the progress-note parenthetical bundles the seed
   reset-order fix under "migration 0026"; that fix actually lives in `backend/seed.py`
   (same Wave-4 commit `74e920a`), not inside the SQL file. Substantively true, loosely
   attributed.
6. **Minor 2 (nit, STATUS wording):** "PR #70 OPEN, living, current at the final push" is
   ambiguous - remote head is still `866f964` (branch ahead 1; `aa0477b` unpushed), so
   "current at the final push" reads forward-looking and could be misread as claiming the
   push already landed.
7. **Minor 3 (nit, DATA_MODEL residue):** the generic trailing line "Indexes:
   challenge_version_id on bugs/flags/revisions…" was left unchanged even though 0026
   drops `gt.ix_gt_gt_revisions_challenge_version_id`; the new unique's leading column
   subsumes it, so the sentence stays effectively true - drift-only.
8. **Process observation A:** Wave-6 review contract is 2/4 on disk after this file
   (this R1 + the untracked `REVIEW_W6_ITER1_R2.md`); `REVIEW_W6_ITER2_{R1,R2}.md` do not
   exist and WAVE_LOG's "Final review iterations (below)" placeholder is empty.
9. **Process observation B:** close-out mechanics pending - the STATUS.md final-state
   fold is uncommitted, and `aa0477b` is unpushed (remote PR head `866f964`).

## Closeable answer

**Content-closeable, gate-not-yet.** The docs work itself (DATA_MODEL sync, TODO note,
STATUS final-state sync) is done, accurate, and honest - 0 blockers/0 majors. But Wave 6
must NOT be declared closed yet: record iteration 2 (R1+R2) with dispositions, commit the
STATUS.md fold, and push `aa0477b` (+ any fold commit) to PR #70. Once those three
mechanics land, Wave 6 and the workstream close cleanly with the checkbox honestly open
on the two documented external blockers (owner Q1/Q2; Archit's PR #93).
