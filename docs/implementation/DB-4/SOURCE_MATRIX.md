# SOURCE_MATRIX.md - DB-4 claim-vs-code reconciliation (Wave 0 / Group 1)

**Verified against:** branch `fix/db-4-event-scoped-state-integrity`, head `1473612` (docs commit) on base `22dadfe` (merge of PR #67); working tree clean except this docs directory. Read-only pass: TODO.md, audit docs, all `backend/migrations/*.sql`, `backend/app/` listing. No code or git state was modified.
**Purpose:** every DB-4 audit claim is reconciled against the CURRENT tree so later waves implement against verified facts, not stale prose. Companion docs: `SPEC.md` (governing), `ARCHIT_STATUS.md` (Archit's preserved migration-0003 work - not re-derived here).

---

## 0. Canonical TODO.md quotes (verbatim)

`TODO.md` lines 85–86 (review-added open item + adjacent closed item):

> - [ ] Migration 0003 uniqueness keys still omit `event_id` (level_drafts, participant_progress, participant_pointers): collisions remain possible when a user/team is present in more than one event in the same database. Fix forward with a new migration and update all reads/writes to include event scope. **This is the same work as DB-4/AUD-040; implement it once, not as a second migration.**
> - [x] Admin extend action: **closed** - extend now rejects stages outside active/paused and refuses a NULL deadline instead of silently returning success (`backend/app/routers/admin.py` extend branch).

Line 86 is adjacent context only (closed, not DB-4 work). `TODO.md` lines 103–104 (Archit note; line 104 is blank):

> - [ ] **Deferred remainders (tracked above, repeated here for visibility):** TODO §1 item 7 (middleware streaming counter), F-D-06/07 grants/ledger, and the migration-0003 `event_id` uniqueness refactor each shipped only a safe slice (or nothing) and remain open with a documented plan. (F-A-02 per-family re-key completed 2026-12-02 and removed from this list.) (being worked on by Archit)
> (blank line)

`TODO.md` lines 127–135 (§7 DB-4 entry = canonical scope at 127–128; 129–135 is the already-landed DB-5 entry, quoted for range completeness):

> - [ ] **DB-4. Constraint and index hardening.** **Assigned to: Devansh (remaining unassigned DB-4 scope and participant query integration).** Preserve Archit's in-progress migration-0003 `event_id` uniqueness subtask recorded in §6 / deferred remainders: Archit retains that migration work; Devansh owns the remaining constraints/indexes and end-to-end application query/event-context integration, coordinating against Archit's migration. Do not duplicate or remove his work.
>   Tenant-scope `app.users.email` uniqueness only after resolving the corresponding login/tenant identity contract; add the FK and `(challenge_version_id, revision_no)` unique constraint to `gt.gt_revisions`; add only genuinely missing FKs on the 0019 execution plane (`execution_jobs.team_id`/`worker_id`, `execution_leases.worker_id`, `execution_results.lease_id`) after checking the actual schema; add a useful `review_items.status` index; integrate the migration-0003 event-scoped uniqueness changes with all participant flow, draft and auto-submit queries. The `execution_jobs.team_id` FK may already exist and `worker_id` may not be a real column: verify before changing. DB-4 is one workstream; do not create a duplicate migration for Archit's subtask.
> - [x] **DB-5. Seed/reset and grant safety (F-D-06/07).** Add a production guard
>   that refuses to run `seed.py` against a non-dev `DATABASE_URL`; guard
>   `seed.py --reset` TRUNCATE behind an explicit flag; tighten the `app_api`
>   `GRANT ALL` (including TRUNCATE) so it does not persist across migrations; move
>   ledger protection beyond trigger-only; provide a privileged reset path for
>   append-only `audit.entries` (or a fresh test DB per session). Supersedes the
>   §3 F-D-06/07 and §4 audit-entries items.

---

## 1. Table 1 - Canonical DB-4 sub-items: audit claim vs current code

| # | Sub-item | Audit claim (doc §) | Current-code reality (file:line) | Status | Owner |
|---|---|---|---|---|---|
| 1 | Tenant email uniqueness (AUD-026) | "users.email uniqueness is index-only and cross-tenant-global" (database-audit.md §2 wk#1); AUD-026 "re-verified 0001_init.sql:519" (issue-registry.md P2); TODO §7 DB-4 line 128 | `0001_init.sql:519` `CREATE UNIQUE INDEX IF NOT EXISTS ix_app_users_email ON app.users (email);` - UNIQUE on `(email)` alone; no tenant dimension. Table `app.users` at 0001:83–97 (`tenant_id UUID NOT NULL` FK). No later migration touches this index. | **VALID** (claim accurate; work open, gated on owner identity decision per SPEC §5/§10) | Devansh |
| 2 | `gt.gt_revisions` FK + `(challenge_version_id, revision_no)` unique | "no FK to gt.gt_bugs/challenge versions and no (challenge_version_id, revision_no) unique" (database-audit.md §2 wk#2); data-model-and-relationships.md §3 item 5 | `0001_init.sql:604–612`: `gt.gt_revisions` = `id UUID PK`, `challenge_version_id UUID NOT NULL`, `revision_no INTEGER NOT NULL`, `reason`, `payload JSONB` - **no FK, no table-level UNIQUE**; only index `ix_gt_gt_revisions_challenge_version_id` (0001:649). No later migration alters it (0010 touches `gt_bugs.level` only; 0005_ground_truth_flag_keys touches `gt_flags` only). | **VALID** | Devansh |
| 3 | FK: `execution_jobs.team_id` | "have no FK" (database-audit.md §2 wk#5); TODO line 128 hedges "may already exist" | **FK EXISTS**: `0019_execution_tables.sql:140` `team_id UUID REFERENCES app.teams (id)` (nullable). Verdict: PRESENT - do not add a duplicate. | **STALE** (audit superseded; TODO hedge confirmed) | Devansh (verify only - done) |
| 4 | FK: `execution_jobs.worker_id` | "execution_jobs.worker_id … no FK (0019); Worker ids are TEXT into execution_workers" (database-audit.md §2 wk#5); data-model-and-relationships.md §3 item 4 and §1 diagram line "execution_workers ← execution_jobs.worker_id (NO FK - text id)" | **COLUMN ABSENT**: `execution_jobs` DDL spans 0019:135–164; column list contains no `worker_id` (job PK, event/submission/session/team/workspace/toolchain FKs, digests, specs, task_type, priority_class, status, attempt_count, dispatch_expires_at, pass_label, output_policy, timestamps). Verdict: ABSENT - nothing to constrain; do not invent a column. | **STALE** (both audits wrong vs current tree) | Devansh (verify only - done) |
| 5 | FK: `execution_leases.worker_id` | no FK (database-audit.md §2 wk#5; data-model-and-relationships.md §3 item 4) | `0019:184` `worker_id TEXT` - **nullable, no NOT NULL, no REFERENCES** (type TEXT; target `execution_workers.worker_id TEXT PRIMARY KEY`, 0019:10). Verdict: genuinely missing. | **VALID** | Devansh |
| 6 | FK: `execution_results.lease_id` | no FK (database-audit.md §2 wk#5; data-model-and-relationships.md §3 item 4) | `0019:202` `lease_id UUID` - **nullable, no REFERENCES** (target `execution_leases.lease_id UUID PK`, 0019:180). Verdict: genuinely missing. | **VALID** | Devansh |
| 7 | `review_items.status` index | "review_items has only ix_app_review_items_submission_id; … no status index" (database-audit.md §2 wk#6) | Only index today: `ix_app_review_items_submission_id` (0001:563). Table 0001:459–471 (`status VARCHAR(20) DEFAULT 'open' NOT NULL`, `claimed_by`, `priority`). No migration 0002–0025 adds any other review_items index. | **VALID** (index still absent; queue-SQL fit to be confirmed by query wave) | Devansh |
| 8 | Migration-0003 event-scoped keys (AUD-040) | AUD-040 "migration 0003 uniqueness keys omit event_id … a second event in one database collides" (issue-registry.md P2); database-audit.md §6 DB-4 open remainder; TODO line 85 | `0003_four_level_flow.sql:45` `participant_pointers.user_id UUID NOT NULL UNIQUE`; `:64` `participant_progress UNIQUE (user_id, level_no)`; `:77` `level_drafts UNIQUE (author_id, level_no)` - all omit `event_id` (all three tables carry `event_id UUID NOT NULL REFERENCES app.events (id)`, 0003:46/57/72). **FIXED IN TREE 2026-12-03:** Archit's PR #93 + follow-ups PR #99 merged into fork main; `0025_event_scoped_flow_uniqueness.sql` is now present locally and byte-identical to main (never renumbered/reauthored), and the PR-70 merge adopted his conflict-target flip verbatim. | **RESOLVED** (was: open; DDL owned by Archit) | **Archit-preserved** (Devansh owns query integration - done) |
| 9 | *(adjacent)* `challenge_commands.created_by` FK | data-model-and-relationships.md §3 item 4 lists it among no-FK columns | `0019:129` `created_by UUID` - nullable, no FK. Real, but **not in TODO DB-4 canonical scope**; SPEC §3.3/§6.4 says record adjacent and ask owner. | NEEDS-VERIFY (scope question, not a code question) | Unassigned (owner decision) |

## 2. Table 2 - Migration inventory (25 `.sql` files; **no 0016**; **one** 0025)

Prompt said "26 files" - actual count is **25** (duplicate 0005 ×2 included, 0016 deliberately absent, single 0025; Archit's second 0025 lives on his PR branch, not this tree).

| File | Purpose | DB-4-relevant objects touched |
|---|---|---|
| 0001_init.sql | app/gt/audit schemas, ~30 core tables, roles/grants | **Yes** - `app.users` + `ix_app_users_email` (:519); `app.review_items` + `ix_app_review_items_submission_id` (:563); `gt.gt_revisions` (:604–612, :649); `app.challenge_versions` (PK `id`, :123–138) |
| 0002_score_ledger_immutable.sql | append-only ledger trigger | No |
| 0003_four_level_flow.sql | four-level flow tables | **Yes** - the three participant tables + their user-scoped UNIQUE keys (:45, :64, :77); repo_options/team_repo_choices; submission_artifacts |
| 0004_stage_ordinal_unique.sql | `ux_stages_event_kind_ordinal` | No |
| 0005_ground_truth_flag_keys.sql | `uq_gt_flags_challenge_flag_key` (duplicate 0005 #1) | No (gt_flags, not gt_revisions) |
| 0005_ledger_award_unique.sql | partial unique on ledger awards (duplicate 0005 #2) | No |
| 0006_remove_legacy_account_tokens.sql | drop invites/password_resets | No |
| 0007_remove_account_status.sql | revoke sessions, drop `users.status` | Touches `app.users` rows/column; **no email/index change** |
| 0008_drop_team_status.sql | drop `teams.status` | No |
| 0009_scoring_pipeline.sql | scoring/evaluator tables | No (no review_items/gt_revisions/participant/execution changes) |
| 0010_gt_bug_level.sql | `gt_bugs.level` scoping | No (gt_bugs only, not gt_revisions) |
| 0011_stage_results_publication.sql | `stages.results_published_at` | No |
| 0012_jobs_lease_owner.sql | `jobs.lease_owner` | No |
| 0013_artifact_status_check.sql | widen artifact status CHECK | No |
| 0014_feature_flags.sql | feature-flag overlay table | No |
| 0015_malpractice_and_incidents.sql | incidents/warnings (audit table calls it "0015_scoring_audit.sql" - **stale name**) | No |
| *(0016 - absent by design; stale code comments reference it)* | - | - |
| 0017_workspace_tables.sql | workspace_state/revisions/receipts/snapshots (audit name "0017_workspace.sql" stale) | No |
| 0018_submission_fence.sql | submission fence columns incl. `trigger_actor_id` FK (audit name/effect "0018_level_ordinal.sql" **stale and wrong**) | No |
| 0019_execution_tables.sql | v3.6 execution control plane (20 tables) | **Yes** - `execution_workers` (:9–31), `execution_jobs` (:135–176), `execution_leases` (:179–195), `execution_results` (:198–220), `challenge_commands` (:117–132), `execution_sessions` (:90–114) |
| 0020_artifact_quota_cleanup.sql | artifact quota/lifecycle | No |
| 0021_audit_chain_hash_algo.sql | HMAC audit chain | No |
| 0022_stage_duration_minutes.sql | `stages.duration_minutes` | No |
| 0023_ledger_truncate_guard.sql | DB-5 truncate guard | No |
| 0024_app_api_grant_normalize.sql | DB-5 grant normalization | No |
| 0026_level_ticket_results.sql (was 0025_level_ticket_results.sql) | per-ticket L3/L4 test outcomes (fork PR #67). **Post-merge 2026-12-03:** Archit's `0025_event_scoped_flow_uniqueness.sql` landed via PR #93 + #99, and main RENAMED this file to `0026_level_ticket_results.sql` (its duplicate-0025 fix; header carries the 0023→0025→0026 numbering note; idempotent re-apply for DBs that recorded the old filename) - exactly one 0025 and one 0026 remain in the tree | No (today) |

## 3. Table 3 - Exact current catalog facts (from migrations)

- **`app.users`** (0001:83–97): `id UUID PK`; `tenant_id UUID NOT NULL FK→app.tenants`; `email VARCHAR(320) NOT NULL`. Indexes: `ix_app_users_email` **UNIQUE (email)** (0001:519); `ix_app_users_role (role)` (:520); `ix_app_users_tenant_id (tenant_id)` (:521). (0007 later dropped `users.status`.)
- **`app.review_items`** (0001:459–471): PK `id`; FKs `submission_id→app.submissions`, `claimed_by→app.users`. Indexes: **only** `ix_app_review_items_submission_id (submission_id)` (0001:563). No status/priority/claimed_by index anywhere in 0001–0025.
- **`gt.gt_revisions`** (0001:604–612): PK `id`; `challenge_version_id UUID NOT NULL`, `revision_no INTEGER NOT NULL` - **no FK** (to `app.challenge_versions`, whose PK is `id UUID` at 0001:123–136, UNIQUE `(event_id, slug, version)`), **no UNIQUE (challenge_version_id, revision_no)**. Index: `ix_gt_gt_revisions_challenge_version_id` (0001:649).
- **Participant tables** (0003): `participant_pointers` - `user_id UUID NOT NULL UNIQUE` (inline, 0003:45; catalog name `participant_pointers_user_id_key`), `event_id UUID NOT NULL FK` (:46), indexes `ix_app_participant_pointers_event_id` (:103). `participant_progress` - table-level `UNIQUE (user_id, level_no)` (:64; catalog name `participant_progress_user_id_level_no_key`), `event_id UUID NOT NULL FK` (:57), indexes `ix_app_participant_progress_event_id`/`_user_id` (:104–105). `level_drafts` - table-level `UNIQUE (author_id, level_no)` (:77; catalog name `level_drafts_author_id_level_no_key`), `event_id UUID NOT NULL FK` (:72), index `ix_app_level_drafts_author_id` (:106). (These auto-names match exactly the constraint names Archit's PR #93 drops.)
- **Execution plane** (0019): `execution_workers.worker_id TEXT PRIMARY KEY` (:10); `execution_worker_capabilities` PK `(worker_id, toolchain_key)` with FK `worker_id→execution_workers` (:35, :43). `execution_jobs` (135–164): PK `job_id`; FKs `event_id`(NOT NULL), `submission_id`, `session_id`, **`team_id UUID REFERENCES app.teams (id)` (:140 - FK present, nullable)**, `workspace_id`, `toolchain_profile_id`; **no `worker_id` column**; partial/other indexes `ix_execution_jobs_queue`, `_active`, `_team (team_id, task_type, status)`, `_submission`, unique `uq_execution_jobs_pass (submission_id, pass_label) WHERE …` (:165–176). `execution_leases` (179–195): PK `lease_id`; `job_id FK NOT NULL`; **`worker_id TEXT` nullable, no FK** (:184); `UNIQUE (job_id, attempt_number)`; `uq_execution_leases_one_active (job_id) WHERE state='active'`. `execution_results` (198–220): PK `result_id`; `job_id FK NOT NULL`; **`lease_id UUID` nullable, no FK** (:202); `UNIQUE (job_id, attempt_number)`. Adjacent no-FK columns: `execution_sessions.lease_id UUID` nullable (:106), `execution_sessions.worker_id TEXT` nullable (:107), `challenge_commands.created_by UUID` nullable (:129), `execution_provenance.worker_id TEXT NOT NULL DEFAULT ''` (:238).

## 4. Historical-vs-current notes (audits superseded by current code)

1. **`execution_jobs.team_id` "no FK" is superseded** - database-audit.md §2 wk#5 and TODO's hedge: FK declared at 0019:140. Do not add a duplicate.
2. **`execution_jobs.worker_id` is a phantom column** - database-audit.md §2 wk#5 and data-model-and-relationships.md §1 (diagram line "execution_workers ← execution_jobs.worker_id") and §3 item 4 all describe a column that does not exist in 0019:135–164. TODO's "may not be a real column" hedge is the accurate one.
3. **migrations-and-seed-data.md filename drift**: its chain table names `0015_scoring_audit.sql`, `0017_workspace.sql`, `0018_level_ordinal.sql`, `0019_execution.sql` - none match the current tree (`0015_malpractice_and_incidents.sql`, `0017_workspace_tables.sql`, `0018_submission_fence.sql`, `0019_execution_tables.sql`); its "0018 level ordinal constraint" effect description is also wrong for the current 0018 (submission fence). Its chain stops at 0019; the tree now runs to 0025 (25 files, not the audit's "19 SQL files" per database-audit.md §1 / 18+no-0016 per migrations audit).
4. **Still-accurate audit anchors**: AUD-026's `0001_init.sql:519` line cite (issue-registry.md) matches the current file exactly; database-audit §2 wk#1/2/6 and data-model §3 items 4 (leases.worker_id / results.lease_id / challenge_commands.created_by parts) and 5 remain valid; DATA_MODEL.md's current participant-flow (§2b), gt (§3), execution (§2 §140–220) and review_items (§47) descriptions match the SQL.
5. **Prompt/file-count drift**: the "26 migration files" expectation vs 25 actual on the pre-merge branch (no 0016, one 0025). **Merged tree 2026-12-03 (second merge with main `9ed58ca`): 27 files** - Archit's `0025_event_scoped_flow_uniqueness.sql` (PR #93) plus main's rename `0025_level_ticket_results.sql` → `0026_level_ticket_results.sql`, which took the 0026 slot and forced the DB-4 hardening migration to renumber to `0027_db4_constraint_hardening.sql` (glob order now `event_scoped…` → `level_ticket…` → `db4…`; see WAVE_LOG second-merge addendum and DECISIONS D-3), and a later advance double-booked 0026 and consumed the 0027 slot, moving the pair to `0029_db4_constraint_hardening.sql` / `0030_db4_tenant_scoped_email.sql` pre-merge (audit F-003). **Delivered tree 2026-12-05 (final): 35 files, chain `0001`-`0035`** - the fourth renumber (inside the PR #72 merge) consumed the 0029 slot and moved the pair to `0030_db4_constraint_hardening.sql` / `0031_db4_tenant_scoped_email.sql` + `0032_users_login_email_probe_index.sql` (see PLAN.md's fourth-renumber addendum and STATUS.md's fourth-renumber box), `0033_submissions_idempotency_event_scope.sql` (PR-75 fresh-context review F-5) `0034_challenge_commands_created_by_fk.sql` (the Q6 FK, split out of 0031 by review round 2's one-concern-per-migration rule) and `0035_user_active_event.sql` (the Q3 explicit active-event selection, review round 3 M3) completed the DB-4 chain. The "Exact current catalog facts" table rows citing `0026_level_ticket_results.sql` reflect its final slot `0029_level_ticket_results.sql` (third renumber, then consumed-0029 fourth renumber applied to the DB-4 pair only).
6. **DEVANSH_IMPLEMENTATION_SPEC.md**: skimmed - unrelated to DB-4 by its own §2.3 ("DB-4 / DB-5 and other database hardening beyond what is strictly required by the assigned features" is explicitly outside that package). No conflicts with DB-4 scope; DB-4 governance lives in `docs/implementation/DB-4/SPEC.md`. (Minor doc-level tension only: TODO §7 DB-4 says "Assigned to: Devansh" while that spec scopes DB-4 out of its 15-task package - consistent, not conflicting.)
7. **Vision audit (feature-intent-and-scope.md §§1/2/4)**: four-level flow is the event spine (§1 item 3); execution plane is peripheral with zero participant-facing calls (§2 item 2); multi-tenancy = "keep, do not invest" with one seeded tenant (§2 item 8, §4 table) - this is the framing that makes tenant-scoped email an owner decision (SPEC §5/§10) rather than a mechanical fix.

## 5. Assumptions and open questions

1. **Assumption (dated, head `1473612`):** the working tree was the source of truth; Archit's `0025_event_scoped_flow_uniqueness.sql` was not present locally and landed via upstream PR #93. **Superseded 2026-12-03:** PR #93 + PR #99 merged into fork main; the migration is now present locally, byte-identical to main, never renumbered or reauthored.
2. **Open:** email uniqueness model (global vs tenant-local + login tenant context) - owner decision required before any index change (SPEC §5, §10 Q1–Q2); the audit claim itself is verified valid.
3. **Open:** whether `review_items` claim/queue SQL justifies a plain `(status)` index vs partial/composite - deferred to the query-mapping wave (database-audit §3 cites review.py:150/:292 `FOR UPDATE` paths).
4. **Open:** scope of adjacent no-FK columns (`challenge_commands.created_by`, `execution_sessions.lease_id`/`worker_id`, `execution_provenance.worker_id`) - SPEC §6.4 says record adjacent, ask owner; only `execution_leases.worker_id` and `execution_results.lease_id` are canonical.
5. **Resolved (cosmetic):** the level-ticket header's "0023" self-identification was fixed by upstream (renumber note 0023→0025→0026 in `0026_level_ticket_results.sql`); stale "migration 0016" code comments noted in the migrations audit remain a P3 item outside DB-4.
6. **Assumption:** FK/uniqueness additions must be forward-only additive migrations, next safe filename chosen from the live tree at authoring time (SPEC §7), mindful of the future second-0025 collision.
