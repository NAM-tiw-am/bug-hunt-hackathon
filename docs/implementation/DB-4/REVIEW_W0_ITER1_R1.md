# REVIEW_W0_ITER1_R1.md - Wave 0 iteration 1, reviewer R1 (fresh context)

**Reviewer:** R1, independent code reviewer, brand-new context (no prior exposure to this
workstream). Review-only role: the single write from this review is this file.
**Reviewed:** branch `fix/db-4-event-scoped-state-integrity`, base `main` @ `22dadfe4fd9a2ca800b582867abd5ff6a0bf1f81`, one commit on top (`1473612`, TODO ownership wording - the branch's only git change), plus the untracked Wave-0 artifact set under `docs/implementation/DB-4/` (SPEC, PROMPT, STATUS, ARCHIT_STATUS, SOURCE_MATRIX, AUTH_EMAIL_BRIEF, QUERY_MAP, PLAN rev 2, PLAN_REVIEW, DECISIONS, SCHEMA_MAP, MIGRATION_RUNBOOK, WAVE_LOG).
**Method:** full read of all 13 docs + the TODO diff; ~60 direct file:line verifications in `backend/migrations/`, `backend/app/`, `backend/tests/conftest.py`, `scripts/migrate.sh`, `scripts/dev_db.sh`, `.github/workflows/ci.yml`, `pytest.ini`, frontend login files; internal-consistency pass (PLAN rev 2 vs PLAN_REVIEW F1–F10; DECISIONS D-1/D-2 vs SOURCE_MATRIX/QUERY_MAP; SCHEMA_MAP vs ARCHIT_STATUS vs real 0003 auto-named constraints; MIGRATION_RUNBOOK vs `scripts/migrate.sh`); scope/ownership pass against TODO.md:127–135 and §6 line 103; restart-handoff pass.

---

## Verdict: **SATISFIED-WITH-NITS**

No BLOCKER, no MAJOR. The inventory's factual base is unusually clean: every load-bearing
code/schema/runner claim I sampled verified TRUE against the tree (spot-check table below,
30+ rows). PLAN rev 2 demonstrably folds all ten PLAN_REVIEW findings (F1–F10 each traced to
its rev-2 section). The defects found are documentation-level MINORs that either fail loud
on first use or mislead a restarting agent; none blocks Wave 2 entry.

**Counts: 0 BLOCKER / 0 MAJOR / 4 MINOR.**

---

## 1. Numbered findings

1. **[MINOR] MIGRATION_RUNBOOK.md §1 (execution-results orphan preflight, line 23)**
   - **Claim:** `SELECT count(*) FROM app.execution_results r LEFT JOIN app.execution_leases l ON l.id = r.lease_id WHERE r.lease_id IS NOT NULL AND l.id IS NULL;`
   - **Verification:** `app.execution_leases` has **no `id` column** - its PK is `lease_id`
     (`backend/migrations/0019_execution_tables.sql:180`). The join key `l.id` does not
     exist; run verbatim the preflight raises `column l.id does not exist` instead of
     returning an orphan count. `PLAN.md` §5 (line 143) has the correct form
     (`ON l.lease_id = r.lease_id … l.lease_id IS NULL`). Fail-loud, not fail-silent; Wave 4's
     fail-closed probe uses the migration's own DO-block (correct in PLAN), so this only
     bites an operator/implementer who copies the runbook.
   - **Required fix:** change the runbook join to `l.lease_id = r.lease_id` and the null test
     to `l.lease_id IS NULL` (copy PLAN.md:143); also resolve the adjacent `<worker key>`
     placeholder (`l.worker_id`) or annotate it as pending D-4.

2. **[MINOR] MIGRATION_RUNBOOK.md §5 (post-apply operational checks) vs PLAN.md §5**
   - **Claim:** runbook checks constraint names `gt_revisions_challenge_version_id_fkey`,
     `ux_gt_revisions_version_revision`, … (marked "final names in 0026").
   - **Verification:** PLAN.md §5 DDL sketch fixes different concrete names -
     `fk_gt_revisions_challenge_version`, `uq_gt_revisions_challenge_version_revision_no`,
     `fk_execution_leases_worker`, `fk_execution_results_lease`,
     `ix_app_review_items_active_queue` - and PLAN §7 test 1 asserts those exact names.
     A fresh Wave-4 implementer cross-checking the runbook would look for the wrong names.
   - **Required fix:** replace the runbook placeholders with PLAN §5's names, or make the
     runbook explicitly defer: "names per PLAN.md §5 DDL sketch (authoritative)".

3. **[MINOR] SCHEMA_MAP.md §2 (`execution_results.lease_id` row)**
   - **Claim:** target "FK → `execution_leases(id)`".
   - **Verification:** same column slip as finding 1 - the referenced key is
     `execution_leases(lease_id)` (0019:180); PLAN.md §5:176 is correct.
   - **Required fix:** correct the target column in the SCHEMA_MAP row (and audit the
     neighboring rows: `execution_leases.worker_id` "workers key" is intentionally pending D-4 - fine).

4. **[MINOR] DECISIONS.md (owner-packet status wording) vs STATUS.md**
   - **Claim:** "Owner clarification packet (asked once, together, 2026-12-03). Status:
     PENDING - **sent with the Wave 0/1 PR**."
   - **Verification:** STATUS.md:7 says "PR: not yet opened (Wave 0/1 gate…)". A packet cannot
     have been sent with a PR that does not exist; the owner has not in fact been asked yet.
     A restarting agent could conclude the owner is already non-responsive rather than
     not-yet-asked, wrongly biasing the "no-response" handling rules.
   - **Required fix:** reword to "to be sent with the Wave-0/1 PR when opened; until then
     PENDING-UNASKED" (or actually open the PR + send the packet before Wave 1 exits).

Cosmetic (not numbered): QUERY_MAP header says `levels.py (1695 lines)`; actual `wc -l` =
1694 - off-by-one with zero impact on any line cite (all sampled cites verified true).
Remote-state claims (Archit upstream PR #93 details, fork PRs #67/#68/#69, upstream sync
`e04def4`) could not be re-verified from this reviewer sandbox (no authenticated `gh`
here); they rest on ARCHIT_STATUS's recorded 2026-12-03 fetch, and the plan itself
mandates re-verification at Wave 5 (ASSUMPTION-1) - acceptable, not a finding.

---

## 2. Factual spot-check table (claim → verdict, cite)

| # | Claim (doc) | Verdict | Evidence |
|---|---|---|---|
| 1 | `ix_app_users_email` UNIQUE on bare `(email)` at 0001:519 (SM T1 #1, AEB §1.1) | TRUE | 0001_init.sql:519 |
| 2 | `app.tenants.slug` UNIQUE (0001:56–59; DECISIONS Q2) | TRUE | 0001_init.sql:53–60, UNIQUE at :59 |
| 3 | `gt.gt_revisions` (0001:604–612): no FK, no `(challenge_version_id, revision_no)` unique; only index `ix_gt_gt_revisions_challenge_version_id` (0001:649) | TRUE | 0001_init.sql:604–612, :649; no later migration touches it (grep: only 0001 references gt_revisions) |
| 4 | `review_items` has only `ix_app_review_items_submission_id` (0001:563); no status index in 0001–0025 | TRUE | grep across all 25 migrations: single hit at 0001:563 |
| 5 | 0003 three user-global uniques: pointers `user_id UNIQUE` (:45), progress `(user_id, level_no)` (:64), drafts `(author_id, level_no)` (:77); all three carry `event_id NOT NULL` (:46/:57/:72) | TRUE | 0003_four_level_flow.sql:45–46, 64, 77, 57, 72 |
| 6 | Auto-named catalog constraints `participant_pointers_user_id_key` / `participant_progress_user_id_level_no_key` / `level_drafts_author_id_level_no_key` (SCHEMA_MAP §2, ARCHIT_STATUS) | TRUE | 0003 declares no names; PG default naming for inline/table-level UNIQUE produces exactly these |
| 7 | `execution_jobs.team_id` FK EXISTS at 0019:140 (SM T1 #3 STALE verdict) | TRUE | 0019_execution_tables.sql:140 `team_id UUID REFERENCES app.teams (id)` |
| 8 | `execution_jobs.worker_id` is a PHANTOM column (SM T1 #4) | TRUE | 0019:135–164 column list contains no `worker_id` |
| 9 | `execution_leases.worker_id TEXT` nullable no FK at 0019:184; PK `lease_id UUID` at :180 | TRUE | 0019:180, :184 |
| 10 | `execution_results.lease_id UUID` nullable no FK at 0019:202 | TRUE | 0019:202 |
| 11 | `execution_workers.worker_id TEXT PRIMARY KEY` at 0019:10 | TRUE | 0019:10 |
| 12 | `challenge_commands.created_by UUID` nullable no FK at 0019:129 (SM T1 #9 adjacent) | TRUE | 0019:129 |
| 13 | `flow.get_pointer`/:59–71 and `get_pointer_for_update`/:74–88 predicates user-only (QM T1, PLAN Q1/Q2) | TRUE | flow.py:63, :80 - `WHERE user_id = CAST(:u AS uuid)` (FOR UPDATE on the latter) |
| 14 | `init_participant_flow` INSERTs carry `event_id` + bare `ON CONFLICT DO NOTHING` at flow.py:107/115/124; `assert ptr is not None` at :129 (F1 crash mode) | TRUE | flow.py:103–127, :129 |
| 15 | `advance_pointer` UPDATE user-only (~141); `set_level_status` UPDATE user-only (160–168); defensive INSERT…SELECT has NO ON CONFLICT and derives event via user-global pointer subquery at :176 (F1 crash mode 2) | TRUE | flow.py:141–142, 160–168, 172–186 |
| 16 | `get_level_status` (:189–194) / `get_all_progress` (:197–209) user-only | TRUE | flow.py:191, 201 |
| 17 | `compute_gate` waiting-list join has no `pp.event_id` predicate (321–333) | TRUE | flow.py:321–333 |
| 18 | `teammate_view` five progress joins + pointer join have no event predicates (357–380) | TRUE | flow.py:368–376 |
| 19 | `levels._member` unordered `LIMIT 1` at levels.py:70 (QM T2, D-2) | TRUE | levels.py:70 |
| 20 | `levels.py:479` `ON CONFLICT (author_id, level_no)`; FOR UPDATE (485–490) + UPDATE (495–501) user-scoped; INSERT already carries `event_id` | TRUE | levels.py:475–501 |
| 21 | `get_level_draft` discards `_member`'s result (:430); SELECT user-scoped (431–441) | TRUE | levels.py:430–441 |
| 22 | `level_workspace` draft SELECT (380–390), recover pointer UPDATE (536–541), repo-lock pp bulk UPDATE (642–649) all lack event predicates | TRUE | levels.py:383–390, 536–541, 642–649 |
| 23 | auto_submit `_pending_participants` ptr join lacks event match (73–88) | TRUE | auto_submit.py:76 `JOIN app.participant_pointers ptr ON ptr.user_id = pp.user_id` |
| 24 | auto_submit draft lookup at :99–106 is NOT event-scoped (SPEC §4.5 hazard) | TRUE | auto_submit.py:101 `WHERE author_id = CAST(:u AS uuid) AND level_no = :l` |
| 25 | auto_submit `scan_and_submit` member resolution unordered `LIMIT 1`, no tenant/event filter (348–359) | TRUE | auto_submit.py:348–359 |
| 26 | auth login is a global `lower(email)` `FOR UPDATE` + `.first()` (auth.py:84–94) | TRUE | auth.py:85–93 |
| 27 | Login rate-limit keys `login:{ip}` 20/min + `login-u:{email.lower()}` global (auth.py:81–82) | TRUE | auth.py:81–82 |
| 28 | `/v1/me` team lookup unordered `LIMIT 1` at auth.py:570; rules pick `ORDER BY created_at DESC LIMIT 1` at :584 | TRUE | auth.py:570, 584 |
| 29 | Sibling unordered LIMIT 1: workspace.py:70, workspace_submissions.py:79 (tenant-optional `:tid IS NULL`) | TRUE | workspace.py:70; workspace_submissions.py:71–88 |
| 30 | `workspace_submissions._close_team_level` pointer `FOR UPDATE` user-only at :496/:502 | TRUE | workspace_submissions.py:496, 502 |
| 31 | `jobs.py:101–121 stage_release_blockers` ptr join lacks `ptr.event_id` (QM T4) | TRUE | jobs.py:101–121 (`JOIN … ptr ON ptr.user_id = pp.user_id`, no event on ptr) |
| 32 | `admin_levels.py:111–118` pp bulk UPDATE no event; `:196 admin_progress` → `teammate_view(s, team_id)` | TRUE | admin_levels.py:111–118, 196 |
| 33 | `level_submissions._compute_diff_from_draft` user+level only (108–115) | TRUE | level_submissions.py:108–115 |
| 34 | `tenancy.require_event_in_tenant` = event row by explicit id + tenant (tenancy.py:65–84) | TRUE | tenancy.py:65–84 |
| 35 | `get_principal` derives `tenant_id` server-side (deps.py:195–225) | TRUE | deps.py:194–225 |
| 36 | migrate.sh: lexicographic glob (:53), per-file BEGIN/COMMIT (:60–63), session advisory lock 8675309 (:49), filename-PK tracking (:40) - RUNBOOK §2 & PLAN §0 claims | TRUE | scripts/migrate.sh:40, 49, 53, 60–63 |
| 37 | 25 migration files, no 0016, duplicate 0005 ×2, one 0025 (SM T2) | TRUE | `ls backend/migrations` = 25 files as listed |
| 38 | `team_members` UNIQUE (team_id, user_id) only - multi-event membership structurally possible (0001:401–411, F1 basis) | TRUE | 0001_init.sql:401–411 |
| 39 | conftest PGPORT default 5434; local bootstrap dev_db.sh+migrate.sh; NO skip markers; `CI_PREPARED_DB=1` skip (conftest.py:71–90) | TRUE | conftest.py:25, 80–81, 83–90; grep pytest.skip → none |
| 40 | ci.yml `CI_PREPARED_DB` (:152–156), `postgres:17-alpine` service (:159–172), unreferenced-test guard (:249–259); pytest.ini:3 timeout=120 | TRUE | ci.yml:152–156, 159–172, 249–259; pytest.ini:3 |
| 41 | review queue default filter `ri.status IN ('open','claimed')` (:83–88) + `ORDER BY ri.priority, ri.created_at, ri.id LIMIT :n` (:118) - partial index matches exactly | TRUE | review.py:83–88, 118 |
| 42 | Status-filtered admin counts admin.py:2716 `status='open'`, :3320 `IN ('open','in_review')` | TRUE | admin.py:2716, 3320 |
| 43 | review_items submission_id index also serves review.py:166, evaluator.py:259, levels.py:765 | TRUE | review.py:164–168, evaluator.py:259, levels.py:765 |
| 44 | seed: single tenant `'sdc-vitb'` (:717); reset deletes the three tables (~659–661); `init_participant_flow(s, event_id, uid)` at :985 | TRUE | seed.py:717, 659–661, 985 |
| 45 | auth register writes `body.email.lower()` (:272); IntegrityError → "This email is already registered." (:289–290) | TRUE | auth.py:272, 289–290 |
| 46 | admin.py existing-account lookup global `lower(email) FOR UPDATE` (:1191–1201) + Python cross-tenant guard (:1221–1225) | TRUE | admin.py:1191–1201, 1221–1225 |
| 47 | `0025_level_ticket_results.sql` touches none of the participant/execution/review/gt objects (disjointness claim, PLAN §5) | TRUE | grep over the file: zero hits |
| 48 | `0025_level_ticket_results.sql` header self-comment still says "0023_level_ticket_results.sql" (SM §5.5 cosmetic) | TRUE | file header, lines 1 |
| 49 | Frontend: Login.tsx:29 / AdminLogin.tsx:22 `email.trim()` only; auth.tsx:217–222 login body `{email, password}` | TRUE | frontend/src/pages/Login.tsx:29, AdminLogin.tsx:22, lib/auth.tsx:217–222 |
| 50 | dev_db.sh checks `../tools/pg17/bin` first (PLAN Wave-1 ladder, :25–27) | TRUE | scripts/dev_db.sh:25–27 |
| 51 | state.py ordered selectors at :113/:138/:220 (mirrors for D-2 ORDER BY) | TRUE | state.py:110–113, 133–138, 213–224 |
| 52 | TODO.md verbatim quotes: line 85 (0003 event-scope item), line 103 (Archit attribution), lines 127–128 (DB-4 entry) | TRUE | TODO.md:85, 103, 127–128 |
| 53 | Branch git state: base main @ `22dadfe4fd9…`, single commit `1473612` (TODO ownership wording only, preserves Archit) | TRUE | `git log main..HEAD` = 1 commit; diff shown in review |
| 54 | PLAN rev 2 folds PLAN_REVIEW F1–F10 | TRUE | F1→§6 transitional subsection; F2→§6 D-2 record + Wave-1 task 2; F3→§7 test 2 + Wave-2; F4→§7 test 1b + Wave-4; F5→§5 DO-block guards; F6→§5 guarded DROP INDEX; F7→§3 Wave 5 (1b) + §8 risk 1; F8→§6 explicit statement; F9→§5 shape matrix (a)–(d); F10→§8 mechanism + Wave-4 exit criterion |
| 55 | DECISIONS D-1/D-2 match SM/QM evidence | TRUE | D-1 = SM T1 #3–#7 (all verified above); D-2's five sites = QM sibling-resolver list, all five verified (rows 19/25/28/29) |
| 56 | SCHEMA_MAP vs ARCHIT_STATUS constraint names (ux_* new keys, auto-named old keys) - internally consistent | TRUE | SCHEMA_MAP §2 = ARCHIT_STATUS migration contract = QUERY_MAP target table |

**Spot-check score: 56/56 verified TRUE** (plus finding 1's runbook `l.id` column error and the
1695-vs-1694 line-count trivia, counted as findings/cosmetic, not sampled claims).

---

## 3. Scope & ownership check

- **TODO DB-4 canonical sub-items (TODO.md:127–128) all covered by the plan:** tenant email
  uniqueness (Wave 3, decision-gated), gt_revisions FK+unique (Wave 4), 0019 FKs "after
  checking the actual schema" (done: team_id verify-only, worker_id phantom-never, two real
  FKs in Wave 4), review_items status index (Wave 4, EXPLAIN-gated), migration-0003 query
  integration (Wave 2 Q1–Q38). No silent drops; no scope additions beyond owner-gated
  adjacents (`challenge_commands.created_by` correctly held at Q6).
- **Archit ownership:** no doc or plan item touches his three participant unique keys, his
  migration file, or 0003. PLAN §5 has the explicit exclusion; SCHEMA_MAP/DECISIONS D-3
  repeat it; the branch's only change to TODO.md *adds* Devansh's assignment while
  preserving the §6 Archit attribution verbatim. The one borderline wording - PLAN §6
  "applying the identical one-line change in the integration commit" for the not-merged
  case - is consistent with Wave 5 (3)'s throwaway-integration-branch rule (levels.py:479
  is a Devansh-owned integration surface per SPEC §3.1; his DDL is never re-authored).
  No violation found.
- **Tree support:** no doc claims code the tree contradicts - every sampled claim was TRUE,
  and the two invented-column/no-FK stale-audit verdicts (worker_id phantom; team_id
  present) are confirmed, which is exactly the load-bearing discovery of the wave.

## 4. Restart-handoff quality

A brand-new agent can resume from `docs/implementation/DB-4/*` + TODO: branch/base/head
SHAs, environment facts (no local PG; CI-of-record), wave state and next action
(STATUS/WAVE_LOG/PLAN §3), ownership and remote-PR evidence (ARCHIT_STATUS), complete
call-site map (QUERY_MAP), decisions register with interim rulings (DECISIONS D-1…D-4),
migration design + test plan + risk register (PLAN §5/§7/§8). Gaps: (a) finding 4's
"asked/sent" wording would mislead a restarter about owner-packet state; (b) the runbook's
unrunnable preflight (finding 1) and name placeholders (finding 2) would waste a fresh
implementer's first Wave-3/4 session; (c) no explicit "how to re-establish gh auth" note
beyond STATUS's env-token mention - acceptable since Wave 5 re-fetch is mandated anyway.

## 5. Is the wave's inventory+plan correct enough to start Wave 2 on?

**Yes.** Every Wave-2 work item (Q1–Q38) I sampled resolves to true statements about the
current tree; the transitional-semantics analysis (F1) and conflict-target strategy were
re-derived here and are sound under both schemas; D-2's five sites and the D-1 scope ruling
are tree-accurate; the Wave-2 entry gates on the documentation side (F1/F2 folded, D-2
recorded) are met. Fix the four MINORs during Wave-1 documentation cleanup - none requires
revisiting Wave-2 design.
