# REVIEW_W0_ITER2_R2.md - Wave 0 review, iteration 2, reviewer R2 (fresh context)

**Reviewer:** R2, iteration 2 - independent adversarial pass with a completely fresh context (no prior
exposure to this project, this workstream, or any other reviewer's report until after my own findings
were formed; the two iteration-1 REVIEW files were read last, only to verify the fixes).
**Reviewed:** branch `fix/db-4-event-scoped-state-integrity` (base `main` @ `22dadfe4fd9a…`, merge-base
verified; single commit `1473612`, TODO.md ownership wording +2/−8) + the untracked Wave-0 artifact set
under `docs/implementation/DB-4/` (13 core artifacts: SPEC, PROMPT, STATUS, ARCHIT_STATUS, SOURCE_MATRIX,
AUTH_EMAIL_BRIEF, QUERY_MAP, PLAN rev 2, PLAN_REVIEW, DECISIONS, SCHEMA_MAP, MIGRATION_RUNBOOK, WAVE_LOG).
**Method:** mandate checks (a)–(d) executed against the tree (0019, levels.py, flow.py, migrate.sh);
~45 further independent file:line verifications across 0001/0003/0019/0025 SQL, flow.py, levels.py,
auto_submit.py, auth.py, workspace_submissions.py, jobs.py, level_submissions.py, admin_levels.py,
routers/workspace.py, routers/review.py, tenancy.py, conftest.py, dev_db.sh, ci.yml; five-name
consistency audit across PLAN §5 / MIGRATION_RUNBOOK §5 / SCHEMA_MAP §2; git-state confirmation;
regression hunt over every text block the iteration-1 fixes touched (stale-string grep over the doc set).

---

## Verdict: **SATISFIED - Wave 0 is closeable**

The iteration-1 documentation defects are verifiably fixed in the current doc set (§2, item-by-item with
my own re-verification), the fixes introduced **no new factual errors** (every corrected statement I
re-derived against the code is true), and my independent re-verification of the Wave-0 evidence base
found zero blockers and zero majors. Remaining items are documentation/process nits that are one-line
edits or orchestrator bookkeeping - foldable into the Wave-0 commit itself; none changes any design,
safety, ownership or scope decision.

**Counts: 0 BLOCKER / 0 MAJOR / 4 MINOR (+3 cosmetics).**

---

## 1. Numbered findings (severity + cite + required fix)

1. **[MINOR] WAVE_LOG.md:39 - review-iteration record is stale.**
   - *Cite:* WAVE_LOG "Review iterations for this wave: pending (must cover plan + inventory artifacts)."
   - *Issue:* Iteration 1 is complete on disk (REVIEW_W0_ITER1_R1.md, 0B/0M/4 minor; and the iteration-1
     R2 report - see finding 2 - 0B/0M/5 minor; fixes applied and verified), and this review completes
     iteration 2's R2 half. The Wave-0 exit criterion (PLAN §3 Wave 0; PROMPT §6: reviewer identity,
     findings, disposition, fixes, satisfaction recorded in WAVE_LOG) is not yet written down.
   - *Required fix:* before/at the Wave-0 commit, append the two iterations' reviewer identities, verdicts
     (R1-iter1 SATISFIED-WITH-NITS 0/0/4; R2-iter1 SATISFIED-WITH-NITS 0/0/5; R2-iter2 SATISFIED 0/0/4),
     the deduped findings and their dispositions (all six substantive iteration-1 findings fixed - §2),
     and the iteration-2 R1 slot's verdict when it lands.

2. **[MINOR] Review-file naming collision - the iteration-1 R2 report occupies this file's path.**
   - *Cite:* prior content of `REVIEW_W0_ITER2_R2.md` (header: "Wave-0 independent review, **iteration 1**,
     reviewer R2"); no `REVIEW_W0_ITER1_R2.md` exists in the directory.
   - *Issue:* the iteration-1 R2 report was stored under the ITER2 filename; this iteration-2 write (my
     mandated single write) supersedes it. Without re-homing, the PROMPT §6 "minimum four independent
     code-review passes per wave" evidence trail loses the iteration-1 R2 record (its substance is
     preserved in §2 of this report, where I quote and verify each of its five findings).
   - *Required fix:* orchestrator re-homes the pre-overwrite iteration-1 R2 content to
     `REVIEW_W0_ITER1_R2.md` (it is recoverable from this file's prior git-less state only if preserved
     before the Wave-0 commit - otherwise reconstruct from this report's §2 quotes) and records the
     naming mistake in WAVE_LOG.

3. **[MINOR] SCHEMA_MAP.md:35 - `execution_leases.worker_id` target cell defers to an already-resolved decision.**
   - *Cite:* SCHEMA_MAP §2 row: "FK → workers key (RESTRICT/NO ACTION, stays nullable; **typing per D-4
     check**)". DECISIONS.md D-4 is now marked "resolved 2026-12-03" with the concrete typing
     (TEXT → `execution_workers(worker_id)` TEXT PK, 0019:10/:184 - both verified by me).
   - *Issue:* the cell still reads as pending. A fresh Wave-4 implementer chasing the pointer chain does
     land on the resolved D-4, so impact is small, but the map (the doc whose SPEC §11 job is exactly
     "before/after constraints") should carry the resolved target, not a stale deferral.
   - *Required fix:* one-line edit - "FK → `app.execution_workers(worker_id)` (TEXT, 0019:10; RESTRICT;
     stays nullable - D-4 resolved)".

4. **[MINOR] DECISIONS.md:8 - packet header wording still half-carries the "already asked" reading.**
   - *Cite:* header "Owner clarification packet (**asked once, together, 2026-12-03**)" vs body (correct,
     post-fix): "the packet goes out with the Wave 0/1 implementation PR … it has **NOT been sent yet** as
     of this writing" and STATUS.md:7 "PR: not yet opened".
   - *Issue:* the iteration-1 fix (R1 #4 / R2 F-5) corrected the body; the header alone can still be read
     as "asked on 2026-12-03", which is the exact confusion that finding targeted (biasing no-response
     handling for a restart agent).
   - *Required fix:* reword the header to "Owner clarification packet (to be asked once, together -
     attached to the Wave-0/1 implementation PR; prepared 2026-12-03)".

**Cosmetics (not numbered, non-gating):**
- QUERY_MAP.md:50 "levels.py (1695 lines)" vs actual 1694 (known off-by-one; every line cite verified true).
- SCHEMA_MAP §2 does not spell the five DB-4-owned object names; they are centralized in PLAN §5 with
  MIGRATION_RUNBOOK §5 explicitly deferring ("Exact names from PLAN.md §5 / migration 0026 (single source
  of truth)"). No conflicting spelling exists anywhere in the doc set (§3 audit) - completeness note only.
- PLAN §6 mode-2 parenthetical ("pre-empted by mode 1 on member-derived request paths") is imprecise for
  `recover_missed_level` (levels.py:508–553 calls no init; it is pre-empted instead by its own
  `get_level_status != 'missed'` VALIDATION_ERROR 4xx at :530–534). The subsection's outcome claim
  (deterministic 4xx, never 500) remains correct - nano-precision only, no action required.

---

## 2. Previously-reported items - verifiably fixed? (my own re-verification)

| Iteration-1 item (deduped) | Where it lived | Fix verified in | My independent check | Status |
| --- | --- | --- | --- | --- |
| Runbook `execution_results` orphan preflight joined non-existent `l.id` | RUNBOOK §1:23–25 | `ON l.lease_id = r.lease_id … l.lease_id IS NULL`; `<worker key>` placeholder resolved to `w.worker_id` (:21–22) | `execution_leases` PK is `lease_id UUID` at 0019:180; `execution_workers.worker_id TEXT` at 0019:10; join now runs verbatim | **FIXED** |
| Constraint-name alignment (runbook §5 examples contradicted PLAN §5) | RUNBOOK §5:85–92 | now lists `fk_gt_revisions_challenge_version`, `uq_gt_revisions_challenge_version_revision_no`, `fk_execution_leases_worker`, `fk_execution_results_lease` + expects `ix_app_review_items_active_queue` | byte-identical to PLAN §5 DDL sketch and PLAN §7 test 1 (count: each name ×3 in PLAN, ×1 in runbook, 0 conflicts); stale names survive only inside the iteration-1 review files as quoted evidence | **FIXED** |
| SCHEMA_MAP §2 `execution_results.lease_id` target "FK → execution_leases(id)" | SCHEMA_MAP §2:36 | now "FK → `app.execution_leases(lease_id)` … leases PK `lease_id`, 0019:180" | 0019:180 verified: `lease_id UUID PRIMARY KEY` | **FIXED** |
| DECISIONS packet status read as sent; no PR exists | DECISIONS §"packet" / answer log | "goes out with the Wave 0/1 implementation PR (opens after this wave's two review iterations) … has NOT been sent yet as of this writing" | STATUS.md:7 "PR: not yet opened" - now consistent (header residue = finding 4) | **FIXED** (residual header nit) |
| D-4 unnecessary deferral (typing resolvable in-tree) | DECISIONS D-4 | "resolved 2026-12-03": TEXT→TEXT, `fk_execution_leases_worker … REFERENCES app.execution_workers(worker_id) ON DELETE RESTRICT`, nullable preserved; `execution_results.lease_id` UUID → `execution_leases(lease_id)` UUID | 0019:10/:184/:202/:180 all verified; types match; RESTRICT matches SPEC §6.2 / Q5 recommended default | **FIXED** |
| PLAN §6 transitional crash-site mischaracterization (draft-save 500 "reachable"; set_level_status 500 on member paths) | PLAN §6 "Transitional semantics" | mode 1 = dominant always-reachable (init assert); mode 2 = pre-empted on member-derived paths, reachable on non-init pipelines; mode 3 = pointer gate 4xx **precedes** INSERT so `INTERNAL_ERROR` unreachable for the rows-only-in-A shape; narrower mixed-rows shape (pointer B + draft A) disclosed as the real residual 500 | levels.py:454–459 gate precedes INSERT :475–482 and FOR UPDATE :485–490 / INTERNAL_ERROR :491–492 - all line-verified; test 2b now asserts deterministic 4xx outcomes; mitigation set unchanged and sound | **FIXED** |

Stale-string regression hunt: `grep -rn "l.id = r.lease_id|execution_leases(id)|gt_revisions_challenge_version_id_fkey|ux_gt_revisions_version_revision|<worker key>|sent with the Wave 0/1 PR"` over the doc set - hits **only** inside the two iteration-1 review files (as quoted evidence), zero in the 13 core artifacts. **No fix introduced a new error.**

---

## 3. Mandate verification table (checks a–d + name audit + git state)

**a. `backend/migrations/0019_execution_tables.sql`**

| Claim | Doc source | My verification | ✓ |
| --- | --- | --- | --- |
| `execution_workers.worker_id TEXT PRIMARY KEY` | 0019:10 | line 10 exactly | ✓ |
| `execution_leases` PK `lease_id UUID` | 0019:180 | line 180 exactly | ✓ |
| `execution_leases.worker_id TEXT`, nullable, no REFERENCES | 0019:184 | line 184: `worker_id TEXT,` | ✓ |
| `execution_results.lease_id UUID`, nullable, no References | 0019:202 | line 202: `lease_id UUID,` | ✓ |
| `execution_jobs.team_id UUID REFERENCES app.teams (id)` | 0019:140 | line 140 exactly (nullable) | ✓ |
| `execution_jobs.worker_id` absent | 0019:135–164 | grep over the DDL range: zero `worker_id` occurrences; full column list read | ✓ (phantom confirmed) |
| `challenge_commands.created_by UUID` nullable no FK | 0019:129 | line 129 | ✓ |

**b. `backend/app/routers/levels.py` `put_level_draft` (447–502)**

| Claim | My verification | ✓ |
| --- | --- | --- |
| Pointer gate precedes draft INSERT | `ptr = flow.get_pointer(s, p.id)` at :454; `if ptr is None or int(ptr["level_no"]) != level_no:` at :455–459 raises `LEVEL_ALREADY_SUBMITTED`/`LEVEL_NOT_OPEN` (ApiError 4xx family) - INSERT is at :475–482 | ✓ |
| FOR UPDATE + INTERNAL_ERROR after INSERT | `SELECT version … FOR UPDATE` :485–490; `if row is None: raise ApiError("INTERNAL_ERROR")` :491–492 | ✓ |
| `ON CONFLICT (author_id, level_no) DO NOTHING` at :479 | line 479 exactly; INSERT carries `event_id` value (:477/:481) | ✓ |
| `get_level_draft` discards `_member` result; SELECT user-scoped | :430 `_member(s, p)` bare call; :434–435 `WHERE author_id = CAST(:u AS uuid) AND level_no = :l` | ✓ |

**c. `backend/app/flow.py`**

| Claim | My verification | ✓ |
| --- | --- | --- |
| `init_participant_flow` bare `ON CONFLICT DO NOTHING` ×3 + final assert | :107, :115, :124 (no column lists); `assert ptr is not None` at :129; INSERTs carry `event_id` (:105–126); predicates via user-global `get_pointer` (:100, :128) | ✓ |
| `set_level_status` UPDATE + defensive INSERT…SELECT without ON CONFLICT | UPDATE :160–168 (`WHERE user_id … AND level_no`); INSERT…SELECT :172–186, no ON CONFLICT; event derived via user-global pointer subquery at :176 | ✓ |
| Supporting: `get_pointer`/:59–71, `get_pointer_for_update`/:74–88 user-only; `compute_gate` join :321–333 no event; `teammate_view` :368–372 five joins no event | all read directly | ✓ |

**d. `scripts/migrate.sh`**

| Claim | My verification | ✓ |
| --- | --- | --- |
| Lexicographic glob | `for f in "$MIGDIR"/*.sql` at :53 | ✓ |
| Per-file transaction | `BEGIN;` :60 → file :61 → `INSERT INTO app.schema_migrations` :62 → `COMMIT;` :63 | ✓ |
| Advisory lock | `SELECT pg_advisory_lock(8675309)` :52 (LOCK_KEY :49, session-level, single psql session :70) | ✓ |
| PK-based skip | `app.schema_migrations (filename TEXT PRIMARY KEY)` :40; `SELECT EXISTS(… WHERE filename=…)` + `\if :applied` :55–58 | ✓ |

**e. Five-name consistency audit (PLAN §5 / MIGRATION_RUNBOOK §5 / SCHEMA_MAP §2)**

| Name | PLAN §5 | RUNBOOK §5 | SCHEMA_MAP §2 | Conflict? |
| --- | --- | --- | --- | --- |
| `fk_gt_revisions_challenge_version` | ×3 | ×1 | - (prose: "FK → app.challenge_versions(id) RESTRICT") | none |
| `uq_gt_revisions_challenge_version_revision_no` | ×3 | ×1 | - (prose: "unique (challenge_version_id, revision_no)") | none |
| `fk_execution_leases_worker` | ×3 | ×1 | - (row 35, see finding 3) | none |
| `fk_execution_results_lease` | ×3 | ×1 | - (prose target only) | none |
| `ix_app_review_items_active_queue` | ×2 | ×1 (with exact key/predicate echo) | - (prose) | none |

All names where stated are byte-identical between PLAN §5 and MIGRATION_RUNBOOK §5 (and PLAN §7 test 1);
SCHEMA_MAP §2 describes targets without names and the runbook explicitly designates PLAN §5 the single
source of truth - **consistent; no drifting name set exists** (the iteration-1 two-name-sets defect is gone).

**f. Git state**

- `git status --porcelain`: only `?? docs/implementation/DB-4/`; **no tracked file modified** - nothing in
  code or migrations touched. ✓
- `git diff main...HEAD --stat`: `TODO.md | 10 ++--------` only (one commit `1473612`). ✓
- `git merge-base main HEAD` = `22dadfe4fd9a…` = base claimed everywhere. ✓
- TODO.md §6:103 Archit attribution "(being worked on by Archit)" preserved verbatim; the DB-4 entry
  (:127–128) matches the docs' ownership contract (Devansh assigned, Archit preserved). ✓

**g. Additional independent spot-checks (all true):** 0001:519 global unique email index; 0001:563 sole
review_items index; 0001:59 `UNIQUE (slug)`; 0001:604–612 gt_revisions no FK/unique + :649 index;
0001:401–411 `team_members UNIQUE (team_id, user_id)`; 0003:45/:64/:77 user-global keys with event_id
NOT NULL at :46/:57/:72; 25 migration files, 0005 ×2, no 0016, one 0025 (no 0026); levels.py:70
unordered `LIMIT 1`; workspace.py:70 and workspace_submissions.py:78–79 same shape (latter
tenant-optional); auth.py:84–94 global `lower(email) FOR UPDATE` + `.first()`; auth.py:570/:584;
auto_submit.py:99–106 draft lookup NOT event-scoped; :73–88 ptr join user-only (pp event-scoped via
stage subquery :83); :348–359 unordered LIMIT 1 no tenant filter; jobs.py:101–121 same ptr-join gap;
workspace_submissions.py:496/:502 pointer FOR UPDATE user-only; review.py:83–88 default
`status IN ('open','claimed')` + :118 `ORDER BY ri.priority, ri.created_at, ri.id LIMIT :n` (matches the
planned partial index exactly); conftest.py:25 PGPORT 5434; ci.yml `CI_PREPARED_DB` / `postgres:17-alpine`
service / unreferenced-test guard (:249–259); dev_db.sh:25–27 `tools/pg17/bin` first; flow.py 398 lines,
auto_submit.py 371 lines (QUERY_MAP exact); no `psql` on PATH (STATUS.md:16 honest); recover/submit/
workspace init-first pattern (:349/:1258) as claimed by §6 mode-2 pre-emption.

---

## 4. Answers to the mandate questions

**(i) New errors introduced by the recent doc fixes?** **None found.** Every corrected statement was
re-derived against the tree and is true (§2 table + §3 spot-checks); the stale strings the fixes removed
survive only inside the iteration-1 review files as historical evidence; the name set is now single-sourced.
The four new findings above are pre-existing bookkeeping residue, not regressions of the fixes.

**(ii) Is Wave 0 closeable (commit docs, push, open the living implementation PR)?** **Yes.** The wave
gate - "reviewers satisfied after two iterations with no blocker/major outstanding" - is met on this
reviewer's side: iteration 1 ended 0B/0M (both reviewers SATISFIED-WITH-NITS) with all substantive
findings fixed and verified; this iteration-2 pass confirms the fixes and hunts regressions at 0B/0M.
Recommended close-out sequence: (1) fold findings 1–4 (two one-line edits + two bookkeeping actions -
all safe pre-commit); (2) commit the Wave-0 doc set (including both review files and the re-homed
iteration-1 R2 record); (3) push and open the single living implementation PR targeting fork `main`,
carrying the owner-decision packet per DECISIONS/PLAN §3 Wave 1; (4) update STATUS.md (PR link) and
WAVE_LOG (both iterations) at the same commit. None of my findings blocks any of those steps.

---

*R2 - iteration 2, fresh context. Files inspected: 13 core DB-4 docs + 2 iteration-1 review files,
TODO.md, 0001/0003/0019 SQL (full relevant ranges), migrate.sh, dev_db.sh, conftest.py, ci.yml,
flow.py, levels.py, auto_submit.py, auth.py, jobs.py, workspace_submissions.py, level_submissions.py,
admin_levels.py, routers/workspace.py, routers/review.py, tenancy.py. No code, migration, or repo state
modified by this review other than this file.*
