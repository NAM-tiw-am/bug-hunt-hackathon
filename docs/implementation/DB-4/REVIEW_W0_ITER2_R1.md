# REVIEW_W0_ITER2_R1.md - Wave 0 iteration 2, reviewer R1 (fresh context)

**Reviewer:** R1, independent code reviewer, iteration 2 - completely fresh context (no prior
exposure to this project, and I did not read either prior review file until after my findings
were fully formed; they were read last, only to check for already-reported-and-fixed items).
**Reviewed:** branch `fix/db-4-event-scoped-state-integrity` (single commit `1473612` on base
`main` @ `22dadfe4`, TODO.md ownership wording only) + the untracked Wave-0 artifact set in
`docs/implementation/DB-4/` (SPEC, PROMPT, STATUS, ARCHIT_STATUS, SOURCE_MATRIX,
AUTH_EMAIL_BRIEF, QUERY_MAP, PLAN rev 2+fixes, PLAN_REVIEW, DECISIONS, SCHEMA_MAP,
MIGRATION_RUNBOOK, WAVE_LOG, plus the two prior review files).
**Method:** independent re-verification against the tree - full reads of the corrected PLAN
§5/§6, MIGRATION_RUNBOOK, SCHEMA_MAP, DECISIONS, and direct source reads of
`backend/migrations/0001/0003/0019` (the load-bearing DDL), `backend/app/flow.py`,
`levels.py` (put_level_draft/recover/_member), `auto_submit.py`, `auth.py`, `review.py`,
`admin.py`, `jobs.py`, `admin_levels.py`, `workspace_submissions.py`, `tenancy.py`,
`deps.py`, `conftest.py`, `scripts/migrate.sh`, `scripts/dev_db.sh`, `.github/workflows/ci.yml`,
and the TODO.md diff.

---

## Verdict: **SATISFIED-WITH-NITS**

0 BLOCKER / 0 MAJOR / 5 MINOR (+1 cosmetic). The corrected state holds: every one of the six
previously-fixed items verifies as correctly fixed against the tree (§1), the five canonical
constraint/index names are now identical across PLAN §5 / MIGRATION_RUNBOOK §5 / PLAN §7
test 1 / DECISIONS D-4 (and SCHEMA_MAP no longer carries any conflicting name set), and the
branch's only git change is TODO.md (+2/−8) with Archit's attribution preserved verbatim.
The new findings are documentation-precision nits, two of which sit in files touched by the
earlier fixes (a residual wording contradiction and two operator-facing catalog queries that
return zero rows as written). Nothing blocks Wave 2 entry, the Wave-0 close, or the living PR.

---

## 1. Prior-fix verification (each independently re-checked in code)

| Prior fix | Current state | Evidence (my own reads) |
|---|---|---|
| Runbook preflight joins / lease-PK naming | **FIXED** - `ON w.worker_id = l.worker_id`, `ON l.lease_id = r.lease_id … l.lease_id IS NULL`; header note "execution_leases PK is lease_id (0019:180), execution_workers PK is worker_id TEXT (0019:10)" | MIGRATION_RUNBOOK.md:18–25; 0019_execution_tables.sql:10, 180 |
| Runbook §5 constraint-name alignment | **FIXED** - the four constraint names + index name match PLAN §5 exactly; declares "Exact names from PLAN.md §5 / migration 0026 (single source of truth)" | MIGRATION_RUNBOOK.md:83–91 vs PLAN.md:152–182 |
| SCHEMA_MAP FK target column | **FIXED** - "FK → `app.execution_leases(lease_id)` (… leases PK `lease_id`, 0019:180)" | SCHEMA_MAP.md:36; 0019:180 |
| DECISIONS owner-packet status wording | **FIXED** - "has NOT been sent yet as of this writing" + answer log consistent | DECISIONS.md:10–14, 87–88 (but see Finding 3: PLAN still says "asked once") |
| DECISIONS D-4 typing resolution | **FIXED and code-true** - TEXT→TEXT (0019:10 vs :184), UUID→UUID (0019:180 vs :202), RESTRICT, nullable preserved; matches PLAN §5 sketch verbatim | DECISIONS.md:76–83; 0019:10/180/184/202; PLAN.md:170–177 |
| PLAN §6 transitional crash-mode reachability | **FIXED and code-true** - mode 1 (init assert flow.py:129) is dominant and always-reachable on mount paths (init-first callers verified at levels.py:220/269/286/349/840/890/1258/1634 and workspace_submissions.py:212/500); mode 3's `LEVEL_NOT_OPEN` 4xx fires before the draft INSERT (pointer gate levels.py:454–459 precedes INSERT 475–482); the narrow mixed-rows (pointer B + draft A) 500 shape is real and creatable under today's user-only gating. One residual imprecision remains (Finding 4) | flow.py:100–129; levels.py:447–502 |

---

## 2. Numbered findings

1. **[MINOR] MIGRATION_RUNBOOK.md §5 (lines 88–89) - pg_indexes operational check returns
   zero rows as written.**
   `SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN ('app.review_items','gt.gt_revisions')`
   cannot match: `pg_indexes.tablename` is the **unqualified** relation name (qualified name
   lives in `schemaname`). An operator running the post-apply check verbatim gets an empty
   result - indistinguishable from "constraints missing". The correct pattern is already
   demonstrated inside this same doc set (AUTH_EMAIL_BRIEF §4(e): `WHERE schemaname = 'app'
   AND tablename = 'users'`). Fix: `WHERE schemaname IN ('app','gt') AND tablename IN
   ('review_items','gt_revisions')` (the adjacent pg_constraint-by-conname query in the same
   block is fine).

2. **[MINOR] SCHEMA_MAP.md §3 (lines 50–55) - same pg_indexes defect + a mis-pointer.**
   `SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN ('app.users','app.review_items','gt.gt_revisions')`
   never matches for the same reason. The pg_constraint half of the block *does* work
   (`conrelid` is `regclass`; schema-qualified literals resolve), so only the index line is
   broken. Additionally the parenthetical "exact queries recorded in MIGRATION_RUNBOOK.md
   **preflight** section" mis-points - the catalog verification queries live in RUNBOOK §5
   ("Operational checks after apply"); §1 preflight contains only the data-risk joins. Fix the
   query and the pointer.

3. **[MINOR] PLAN.md line 21 + §3 Wave-1 task 1 vs DECISIONS.md - residual wording
   contradiction left by the earlier packet-status fix.** PLAN Goal 4 says "(status: **asked
   once**, PENDING; AEB §6)" and Wave-1 says "record the owner packet as **asked-once**/PENDING",
   while the corrected DECISIONS.md:10–14 says the packet "has **NOT been sent yet** as of this
   writing". The fix corrected DECISIONS but not the PLAN surfaces that repeat the old state;
   a resuming agent reading PLAN §1 could conclude the owner is non-responsive rather than
   not-yet-asked, wrongly biasing the no-response handling rules. Fix: "packet drafted, not
   yet sent (DECISIONS.md status)".

4. **[MINOR] PLAN §6 transitional mode 2 - the "(worker/auto-submit/job pipelines)"
   reachability parenthetical overstates.** jobs.py:101–121 (`stage_release_blockers`) is a
   read-only counter and never calls `set_level_status`; `auto_submit._auto_submit_one`
   no-ops on a None event-scoped pointer *before* any status write (auto_submit.py:221–224);
   and under the old keys every production `participant_progress` row is created in the
   pointer's event (init flow.py:113/122; the defensive INSERT flow.py:174 derives the event
   from the pointer subquery - grep confirms no other INSERT sites), so whenever a caller's
   event-scoped pointer read succeeds, the event-scoped UPDATE at 160–168 matches rows and
   the no-ON-CONFLICT defensive INSERT (172–186, verified: no ON CONFLICT clause) never fires.
   The `IntegrityError` mode is therefore not demonstrably reachable pre-merge; every other
   caller inits or pointer-gates first (grep of all `set_level_status` call sites:
   levels.py:362/535/1532/1535, auto_submit.py:249/322/325, workspace_submissions.py:510/515/520).
   The chosen mitigation (idempotent defensive INSERT) is unaffected and stays correct -
   this is a disclosure-precision over-claim in the conservative direction only.

5. **[MINOR] WAVE_LOG.md:39 - "Review iterations for this wave: pending" is stale.** Two
   review files exist (iteration artifacts) and iteration 2 is in flight. SPEC §11 / PROMPT §6
   require WAVE_LOG to record each iteration's reviewer identity, SHAs, findings and
   disposition; this must be written before the Wave-0 docs are committed (notably, iteration
   files for W0 are currently *untracked*, so the git-recorded history would otherwise contain
   none of it). Iteration-1 R2 already noted this in passing; it remains outstanding and is
   the one mandatory edit at close.

6. **[MINOR/cosmetic] REVIEW_W0_ITER2_R2.md - filename and internal title disagree on the
   iteration.** The file is named `REVIEW_W0_ITER2_R2.md` but its title reads "Wave-0
   independent review, **iteration 1**, reviewer R2". One of the two labels is wrong; since
   PROMPT §6 requires reviewer identity/iteration records to be appended to WAVE_LOG and
   surfaced in the PR, the label should be reconciled before those records are written from
   it.

Cosmetic (not numbered): QUERY_MAP's "levels.py (1695 lines)" vs `wc -l` 1694 - already
reported in iteration 1, zero impact (all sampled cites true). Remote-state claims (PR #93
details, fork PRs #67/#68/#69) rest on ARCHIT_STATUS's recorded fetch and are re-verified at
Wave 5 by the plan itself - acceptable, not a finding.

---

## 3. Factual spot-check table (independent, ≥8 required; 26 rows)

| # | Claim (doc) | Verdict | My evidence |
|---|---|---|---|
| 1 | `execution_leases` PK is `lease_id` (0019:180) | TRUE | 0019_execution_tables.sql:180 `lease_id UUID PRIMARY KEY` |
| 2 | `execution_workers.worker_id` TEXT PK (0019:10) | TRUE | 0019:10 `worker_id TEXT PRIMARY KEY` |
| 3 | `execution_jobs.team_id` FK EXISTS (0019:140); `worker_id` phantom (0019:135–164) | TRUE | 0019:140 `team_id UUID REFERENCES app.teams (id)`; column list 135–164 has no `worker_id` |
| 4 | `execution_leases.worker_id` TEXT nullable no FK (:184); `execution_results.lease_id` UUID nullable no FK (:202) | TRUE | 0019:184, :202 |
| 5 | `gt.gt_revisions` no FK / no `(challenge_version_id, revision_no)` unique (0001:604–612); sole index `ix_gt_gt_revisions_challenge_version_id` (0001:649) | TRUE | 0001:604–612, :649; grep: no other migration touches it |
| 6 | 0003 keys user-global: pointers `UNIQUE(user_id)` (:45), progress `(user_id, level_no)` (:64), drafts `(author_id, level_no)` (:77); all carry `event_id` | TRUE | 0003:45–46, :64, :77, :57, :72 |
| 7 | `review_items` only index is `ix_app_review_items_submission_id` (0001:563); no status index anywhere | TRUE | grep across all 25 migrations: single hit 0001:563 |
| 8 | Five names `fk_gt_revisions_challenge_version`, `uq_gt_revisions_challenge_version_revision_no`, `fk_execution_leases_worker`, `fk_execution_results_lease`, `ix_app_review_items_active_queue` identical in PLAN §5, RUNBOOK §5, PLAN §7 test 1, DECISIONS D-4; SCHEMA_MAP carries no conflicting set | TRUE | PLAN.md:152–182, :238; MIGRATION_RUNBOOK.md:85–91; DECISIONS.md:80; SCHEMA_MAP.md §2 (semantic only) |
| 9 | PLAN §6 mode 1: `assert ptr is not None` at flow.py:129 after conflict-swallowed INSERTs (bare `ON CONFLICT DO NOTHING` at 107/115/124) | TRUE | flow.py:100–129 read directly |
| 10 | PLAN §6 mode 2: defensive INSERT…SELECT (flow.py:172–186) has no ON CONFLICT; event derived from user-global pointer subquery at :176 | TRUE | flow.py:149–186 read directly |
| 11 | PLAN §6 mode 3: pointer gate (levels.py:454–459) raises `LEVEL_NOT_OPEN` **before** the draft INSERT (:475–482); `INTERNAL_ERROR` only at :491–492 after a swallowed insert + empty FOR UPDATE (:485–490) | TRUE | levels.py:447–502 read directly |
| 12 | `levels.py:479` currently `ON CONFLICT (author_id, level_no)` (flip deferred to Wave 5) | TRUE | levels.py:479 |
| 13 | Unordered `LIMIT 1` sites: levels.py:70, workspace.py:70, workspace_submissions.py:79 (tenant-optional), auth.py:570, auto_submit.py:353 (no tenant/event filter) | TRUE | all five read directly |
| 14 | `init_participant_flow` mounts first on list/gate/content/workspace/progress/readable/submit/tests routes | TRUE | grep: levels.py:220/269/286/349/840/890/1258/1634 |
| 15 | auto_submit `_pending_participants` ptr join user-only (73–88); draft lookup :99–106 NOT event-scoped; `scan_and_submit` member LIMIT 1 no filter (348–359) | TRUE | auto_submit.py:73–88, :99–106, :348–359 |
| 16 | jobs.py:101–121 `stage_release_blockers` ptr join lacks `ptr.event_id`; read-only | TRUE | jobs.py:101–121 |
| 17 | admin_levels.py:111–118 pp bulk UPDATE lacks event; `:196` calls `teammate_view` | TRUE | admin_levels.py:111–118, :196 |
| 18 | review queue: default `ri.status IN ('open','claimed')` + `ORDER BY ri.priority, ri.created_at, ri.id LIMIT :n` - matches the planned partial index exactly | TRUE | review.py:~83–88, :~118 |
| 19 | Status-filtered admin counts admin.py:2716 `status='open'`, :3320 `IN ('open','in_review')` | TRUE | admin.py:2716, 3320 |
| 20 | `ix_app_users_email` UNIQUE bare `(email)` global (0001:519); `app.tenants.slug` UNIQUE (:59) | TRUE | 0001:519, :53–60 |
| 21 | Login global `lower(email) FOR UPDATE` + `.first()` (auth.py:84–94); `LoginIn` has no tenant field (auth.py:60–62); rate-limit `login-u:{email.lower()}` (:82); admin.py:1191–1201 lookup not tenant-filtered in SQL | TRUE | all read directly |
| 22 | `team_members` UNIQUE (team_id, user_id) only - multi-event membership representable (0001:401–411) | TRUE | 0001:401–411 |
| 23 | `deps.get_principal` derives `tenant_id` server-side (deps.py:195–225); `tenancy.require_event_in_tenant` (tenancy.py:65–84) | TRUE | both read directly |
| 24 | migrate.sh: lexicographic glob (:53), per-file transaction + filename-PK tracking, advisory lock 8675309; dev_db.sh checks `../tools/pg17/bin` first (:25–27) | TRUE | scripts/migrate.sh:40–66; scripts/dev_db.sh:25–27 |
| 25 | conftest: PGPORT default 5434, local bootstrap dev_db+migrate, no skip markers; ci.yml `CI_PREPARED_DB=1` (:152–156), postgres:17-alpine service (:159–172), unreferenced-test guard (:249–259) | TRUE | conftest.py:22–36, 71–99; ci.yml sections read |
| 26 | Branch git state: one commit `1473612` (TODO.md only, +2/−8); untracked = `docs/implementation/DB-4/` only; TODO §6:103 Archit attribution preserved verbatim; 25 migration files, no 0016, one 0025 | TRUE | `git log main..HEAD`, `git status --porcelain`, `git diff main...HEAD --stat`, TODO.md:103, `ls backend/migrations` |

**Score: 26/26 TRUE.**

---

## 4. Scope, ownership, restart-handoff

- **Scope:** TODO DB-4 canonical sub-items all represented and gated correctly (email → Wave 3
  gated on Q1/Q2; gt_revisions + two real FKs + review index → 0026; query integration → Wave 2
  Q1–Q38); `challenge_commands.created_by` correctly held out (Q6); no invented columns; no
  duplicate of Archit's three keys anywhere in the docs.
- **Ownership:** Archit ring-fenced - his DDL/filename/tests untouched by every doc; the
  branch's only git change *adds* Devansh's assignment while preserving §6 attribution
  verbatim; PLAN §5 carries the explicit exclusion.
- **Restart handoff:** strong (STATUS environment/blockers, PLAN waves/exit criteria, QUERY_MAP
  call-site map, DECISIONS D-1–D-4, RUNBOOK). The residual risks for a resuming agent are
  exactly Findings 1–3 (an operator-facing check that silently returns empty; a mis-pointed
  pointer; "asked once" misread as "owner non-responsive") - all cheap doc edits, none
  behavior-defining. No blocker or major misleads a resuming agent into wrong action.

---

## 5. Final answer

**Wave 0 is closeable.** The 13 artifacts are complete, mutually consistent, and stand on a
factually verified base (26/26 of my sampled load-bearing claims true; the six earlier fixes
independently confirmed correct in code). The branch contains only the TODO.md ownership
wording (+2/−8, Archit attribution preserved) plus untracked docs - nothing else changed,
so there is no code to regress. **Safe to commit + push + open the living PR** after, in the
same closing edit: fix Findings 1–3 (and ideally 4–6) in the docs, and write the two review
iterations into WAVE_LOG (Finding 5) so the committed history carries them. None of the
findings requires revisiting any Wave-2+ design decision.
