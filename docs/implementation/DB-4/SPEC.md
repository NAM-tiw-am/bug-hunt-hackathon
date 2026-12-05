# DB-4 / AUD-040 - Database Integrity and Event-Scoped Participant State

**Document type:** Implementation specification  
**Status:** Implementation-ready plan; all schema and query facts must be re-verified at the exact base SHA before coding  
**Priority:** P2 database-hardening work with participant-state correctness and multi-tenant identity implications  
**Primary owner:** Devansh - unassigned DB-4 remainder and application-query integration  
**Preserved co-owner:** Archit - migration-0003/event-ID uniqueness subtask already recorded as in progress in `TODO.md` §6 / deferred remainders; do not remove, overwrite or duplicate that ownership  
**Canonical task:** `DB-4` in `TODO.md` §4  
**Related findings:** `AUD-026` (tenant-global email uniqueness), `AUD-040` (event-global participant state uniqueness), database audit §2, data-model audit §3  
**Primary implementation PR:** to be opened by the DB-4 orchestrator on its own branch

---

## 1. Executive intent

DB-4 closes a bounded set of relational-integrity defects that currently rely on application conventions where the database should enforce the relationship. Its most important user-visible concern is that participant progression, level drafts and pointers are event-specific, but the existing schema and query patterns can treat them as user-global. Its other concerns are incomplete foreign-key relationships, a missing review-queue index and an email uniqueness policy that does not match the declared tenant model.

The required outcome is not a broad database redesign. It is a forward-only, evidence-backed correction of the DB-4 constraint/index scope, plus the application changes needed to make the resulting keys authoritative. The platform vision keeps the four-level flow, submissions, review, scoring, publication, audit and tenant boundaries. This work must strengthen those guarantees without changing event rules, scoring policy, participant progression semantics, or the established v1 API contract unless an owner-approved identity/event-selection decision requires a compatible additive change.

**Critical ownership boundary:** Archit is already recorded as working on the migration-0003 event-ID uniqueness refactor. Preserve that work and name. Devansh owns the remaining DB-4 items and cross-layer integration: event-scoped reads/writes throughout the participant flow and auto-submit paths, tenant-aware email uniqueness and its auth/registration implications, `gt_revisions` integrity, the genuinely missing execution-plane foreign keys, review index verification, integration tests, documentation and coordination with Archit. Do not have two agents edit the same migration or reimplement Archit's uniqueness migration.

## 2. Product and data-model vision

The product vision is explicit about what must remain true:

- The event is the four-level flow: gates, pointer state machine, level content, server drafts, submission and deadline auto-submit.
- Idempotent submissions/receipts, deterministic evaluation, the reviewer workflow, publication barrier, append-only ledger, results/leaderboard and audit chain are part of the event contract.
- The tenant machinery is already woven through the code and must be kept. The vision says not to turn this pre-event task into a broad multi-tenancy expansion. DB-4 is a targeted correctness improvement, not a platform rewrite.
- A user, team, submission and piece of participant progress must resolve within the correct tenant and event. A row's `event_id` is not decorative metadata; it is part of the logical identity for event-scoped state.

Primary sources to read and reconcile:

1. `TODO.md` §4 DB-4 and §6 deferred remainders.
2. `docs/audit/vision/feature-intent-and-scope.md` §§1, 2 and 4.
3. `docs/audit/database/database-audit.md` §§2, 4 and 6.
4. `docs/audit/database/data-model-and-relationships.md` §§1–3.
5. `docs/audit/database/migrations-and-seed-data.md` and `docs/DATA_MODEL.md`.
6. `docs/audit/backend/backend-audit.md` participant, auth and levels sections.
7. `backend/migrations/0001_init.sql`, `0003_four_level_flow.sql`, `0019_execution_tables.sql` and every later forward migration.
8. `backend/app/flow.py`, `backend/app/routers/levels.py`, `backend/app/auto_submit.py`, `backend/app/routers/auth.py`, `backend/app/routers/admin.py`, `backend/app/tenancy.py` and every caller of affected functions.

Some audit documents are historical snapshots. Their claims and line references are leads, not truth. The exact current source, schema and migration state win.

## 3. Scope and ownership contract

### 3.1 Devansh owns

- The DB-4 remainder not currently assigned to another contributor.
- Participant application query/service integration so every pointer, progress and level-draft operation uses the correct event context.
- The cross-layer integration of Archit's event-ID uniqueness migration: confirm its branch/PR/contract, review it independently, adapt callers and tests to its final constraints, and resolve integration conflicts without taking over his authored migration.
- `app.users.email` tenant-scoped uniqueness design and implementation, including authentication, participant registration, staff/admin registration and any query whose behavior changes when email is no longer globally unique. This subtask requires an owner decision on identity semantics before making the constraint live.
- `gt.gt_revisions` foreign key and revision uniqueness.
- Missing 0019 execution-plane foreign keys after checking the actual live schema. In particular, verify whether the TODO-listed `execution_jobs.team_id` foreign key is already present; current inspected SQL appeared to declare it, so do not add a duplicate. Verify whether `execution_jobs.worker_id` exists at all; if absent, do not invent a column just to satisfy stale text. Verify `execution_leases.worker_id` and `execution_results.lease_id` individually.
- `review_items` status-index assessment and migration if still missing and query-plan supported.
- Regression tests, API/auth compatibility, docs, rollout and post-review fixes for the Devansh-owned pieces.

### 3.2 Archit’s work that must be preserved

`TODO.md` §6 currently notes that the migration-0003 `event_id` uniqueness refactor is being worked on by Archit. Preserve that note, his name and any existing code/branch/PR. Before touching the affected schema, the orchestrator must discover the current work's exact branch, head SHA, files, migration name, acceptance tests and whether it is already merged. Coordinate a clean handoff for query-layer integration.

Do not:

- delete or rewrite Archit's TODO attribution;
- recreate a second competing migration for the same three constraints;
- overwrite his branch or force-push his work;
- claim his migration was implemented by Devansh;
- block all DB-4 progress while waiting for the branch if independent DB-4 tasks can be completed safely.

If Archit has not actually started or the work is stale, ask the owner to confirm ownership before reassigning. Do not silently remove the existing assignment.

### 3.3 Explicitly outside scope

- Broad multi-tenant product redesign or changing the competition's event rules.
- New account recovery, email verification or email delivery features.
- Rewriting the full authentication model or adding a tenant selector without an approved contract.
- Workspace service redesign, scoring changes, GT process split (REM-002), database privilege/seed-reset work already tracked under DB-5/AUD-039, connection timeouts DB-1, migration-runner DB-6, upload streaming DB-7 or unrelated execution-plane redesign.
- Adding `challenge_commands.created_by` FK merely because a data-model note mentions it, unless current source confirms it is part of DB-4 or the owner approves the scope addition.
- Changing status semantics, queue behavior, or scoring results as incidental effects of an index/constraint migration.

Record adjacent issues as separate findings with evidence rather than absorbing them into DB-4.

## 4. Problem A - event-scoped participant state

### 4.1 The mismatch

The migration-0003 tables already carry `event_id`, but the original uniqueness and application lookup patterns have historically treated state as global to a user:

| Table | Existing / historically observed key | Required logical key |
| --- | --- | --- |
| `app.participant_pointers` | `UNIQUE (user_id)` | `(event_id, user_id)` |
| `app.participant_progress` | `UNIQUE (user_id, level_no)` | `(event_id, user_id, level_no)` |
| `app.level_drafts` | `UNIQUE (author_id, level_no)` | `(event_id, author_id, level_no)` |

The current source must be rechecked because Archit is recorded as working on the forward migration. The table keys and the code must converge on one event-scoped contract.

### 4.2 Application code must use the same event key

A new database unique constraint alone is not a fix. Every read, insert, update, lock, conflict target and join that addresses these rows must include `event_id` sourced from a trusted membership/event context.

Audit at least:

- `backend/app/flow.py`: pointer get/lock/init/advance, status get/set, progress snapshots, gate computation and team-progress joins.
- `backend/app/routers/levels.py`: `_member`, level list/gate/content/workspace, draft read/write, recovery, progress, repo lock, level submit and any pointer/progress/draft query.
- `backend/app/auto_submit.py`: pending-participant selection, pointer joins, draft lookup, payload construction and auto-submit insert/state updates.
- `backend/app/workspace.py`, `backend/app/workspace_submissions.py` and `backend/app/routers/workspace.py`: check whether those paths use the same user/event identity or have their own event/team keys; preserve their independent workspace constraints.
- `backend/seed.py`, fixtures, E2E journey scripts and any operational repair scripts.
- All callers of `flow.get_pointer`, `get_pointer_for_update`, `advance_pointer`, `get_level_status`, `set_level_status`, `progress_snapshot` and `init_participant_flow`.

Do not mechanically add an `event_id` parameter without tracing the authority source. The event must be derived server-side from an authenticated user's valid event membership/team selection or an explicitly approved event-selection contract. Never accept an arbitrary caller-provided event ID as proof of membership.

### 4.3 Ambiguous active-event membership is an owner decision

The current user may have more than one event membership in the same database. Queries such as `_member()` and `/v1/me` have historically used a `LIMIT 1` lookup. After making state event-scoped, an unordered `LIMIT 1` still cannot reliably select the user's intended event.

Ask the owner:

1. Can one participant account be a member of multiple events at the same time?
2. If yes, how does a signed-in participant select the active event: explicit event route/selection, tenant/event slug, or a server-side “current event” rule?
3. If no, should a database constraint enforce at most one active event membership, and what happens to historical participation?

**Recommended safe default:** retain historical multi-event support. Resolve an event from the authenticated participant's explicit active context, verify membership and tenant ownership, and return an intentional ambiguity error rather than silently selecting an arbitrary membership. Keep API changes additive where possible. Do not add a global one-event-only constraint without explicit approval.

### 4.4 Required behavior

A participant who belongs to Event A and Event B has independent:

- progression pointer and node per event;
- per-level status, submission linkage and submitted time per event;
- draft content and optimistic version per event;
- gate calculation and team-progress result per event;
- auto-submit candidate and draft source per event.

A save, recovery, progression update or auto-submit in Event A must not read or mutate Event B's state. Existing single-event participants must keep their current behavior and API response meaning.

### 4.5 Concurrency requirements

- Maintain pointer lock order and existing monotonic state transitions.
- Preserve draft optimistic version conflicts within one `(event, author, level)` identity.
- Two saves from separate tabs in the same event must serialize/reconcile as before.
- Two event drafts for the same author and level must not conflict with each other.
- Auto-submit must use the exact stage's event and cannot fetch an identically numbered draft from another event.
- Avoid widening transactions or holding stage/pointer locks during slow artifact work.

## 5. Problem B - tenant-scoped account email uniqueness

### 5.1 The mismatch

`app.users` carries `tenant_id`, but `0001_init.sql` historically created a global unique index on `email` alone (`ix_app_users_email`). The audit identifies this as inconsistent with tenant-local identity and the multi-tenant data model.

A likely target constraint is uniqueness of normalized email within a tenant, for example `(tenant_id, lower(email))`. Before selecting the exact expression/index, inspect the stored normalization contract, case sensitivity, NULL handling, current duplicates and every query that resolves users by email.

### 5.2 The auth ambiguity that must not be ignored

The current login flow has historically done:

```sql
SELECT ... FROM app.users
WHERE lower(email) = :email
FOR UPDATE;
```

If the same email can exist in more than one tenant, that query is ambiguous. Changing the index while leaving a global email lookup is unsafe. Similar global lookups exist in registration/roster creation and possibly staff provisioning.

Ask the owner:

1. Is email a globally unique identity across the entire deployment, or tenant-local identity?
2. If tenant-local, what stable tenant identifier does a person provide at login (tenant slug, organization code, domain mapping or a selected organization)?
3. Should staff logins use the same tenant resolution or a separate staff identity domain?
4. Are there existing users with the same normalized email in different tenants, and how should they be migrated?

**Recommended safe default:** follow the DB-4 tenant-local uniqueness requirement, but introduce an explicit, server-resolved tenant login context before enabling duplicate cross-tenant emails. Keep unknown-tenant, unknown-email and wrong-password responses non-enumerating. Do not trust a raw tenant UUID submitted by an unauthenticated client. Preserve the existing first-password-claim/admin-registration policy.

If the owner explicitly confirms email is global by design, do not implement `(tenant_id,email)` uniqueness; document the decision and ask whether DB-4 AUD-026 is to be retired or replaced. Do not silently contradict the owner or the published identity model.

### 5.3 Data migration safety

Before applying the new index:

- scan for duplicate `lower(email)` within tenant and across tenants;
- scan for NULL/invalid tenant references and inconsistent email normalization;
- determine how any conflicting rows are resolved without silently merging accounts or changing login ownership;
- build the forward migration with a deterministic failure report and a safe operational procedure;
- do not delete or merge users automatically. User rows are referenced by sessions, submissions, reviews, ledger/audit context and team membership.

## 6. Problem C - missing relationships and indexes

### 6.1 Ground-truth revision integrity

`gt.gt_revisions` has historically contained `challenge_version_id` and `revision_no` without:

- a foreign key to `app.challenge_versions(id)`; and
- a unique constraint on `(challenge_version_id, revision_no)`.

Verify current schema and migration history first. The intended invariant is one revision number per challenge version, and every revision belongs to a real challenge version. Prefer deletion behavior that preserves immutable revision/audit history (`ON DELETE RESTRICT` is the starting recommendation); inspect challenge-version retention/deletion semantics and owner policy before selecting cascade behavior.

Preflight existing orphan/duplicate rows. Do not delete or renumber GT history without a reviewed repair plan. Ensure the GT process/roles can apply the migration; coordinate with REM-002 if the separated GT author/evaluator roles affect migration execution, but do not implement REM-002 in this branch.

### 6.2 Execution-plane foreign keys

The TODO lists:

- `execution_jobs.team_id`;
- `execution_jobs.worker_id`;
- `execution_leases.worker_id`;
- `execution_results.lease_id`.

**The current source may already contain some of these relationships or may not contain a listed column.** The inspected `0019_execution_tables.sql` appears to declare `execution_jobs.team_id REFERENCES app.teams(id)`. Confirm this against the exact base branch and live catalog. Check whether `execution_jobs.worker_id` exists; do not fabricate a column or duplicate a foreign key. Inspect `execution_workers` primary/unique key, `execution_leases.worker_id` type/nullability, and `execution_results.lease_id` nullability and intended retention behavior. Add only missing and semantically correct constraints.

Use delete behavior that does not erase execution evidence. `RESTRICT`/`NO ACTION` is the default recommendation for worker, lease and result history; nullable references can remain nullable if the lifecycle contract allows unassigned/result-without-lease rows. Confirm whether lease rows are retained after worker deletion and whether worker identities are stable strings or UUIDs before defining types/FKs.

### 6.3 Reviewer queue status index

The audit says reviewer queue queries filter by `review_items.status` and claim ownership while only a submission index exists. Confirm the current queue SQL and schema indexes. Add a status index only if still absent. Consider a partial/composite index that matches actual query predicates and ordering, but avoid a speculative index that duplicates another index or harms write throughput. Record an `EXPLAIN (ANALYZE, BUFFERS)` or catalog evidence where reliable; tests should assert the intended index exists without depending on unstable cost estimates.

### 6.4 Adjacent relationship findings

`docs/audit/database/data-model-and-relationships.md` also mentions `challenge_commands.created_by` as a missing FK. It is not explicitly listed in TODO DB-4's canonical scope. Verify it, record it as adjacent, and ask before adding it to DB-4 unless the current TODO/owner clarifies that it belongs. Avoid scope creep.

## 7. Migration design and rollout rules

- Use additive forward migrations only. Never rewrite already-applied migration files.
- Inspect `app.schema_migrations`, actual catalog state and existing data before authoring the migration.
- Respect the repository's migration filename ordering; there are intentional duplicate `0005_*` files and no `0016` migration. Pick the next safe filename based on the current tree, not an assumed number.
- Migrations run transactionally under an advisory lock via `scripts/migrate.sh`; preserve this contract.
- Migration scripts must be safe under the repository's current migration runner and CI bootstrap; test failure and rollback semantics.
- Add preflight SQL/reporting for duplicate/orphan rows. Prefer failing closed with clear diagnostics over destructive cleanup.
- Use `NOT VALID` plus `VALIDATE CONSTRAINT` only if it genuinely helps a live, large table and the repo's single-node migration/runbook can safely support it. Do not introduce operational complexity without a measured reason.
- Coordinate the three event-scoped uniqueness constraints with Archit. One owner for the DDL. A separate PR may depend on his migration if that is the cleanest way to preserve reviewability; do not duplicate it.
- Do not drop old indexes/constraints until the replacement exists and dependent code uses the new key. Plan the transition so the deploy order is safe.
- Preserve append-only, audit and retention semantics.

## 8. API and compatibility requirements

- Do not expose internal tenant IDs or event IDs as authorization tokens.
- Tenant and event identity must be derived from authenticated context plus validated membership/selection.
- Preserve generic auth errors to avoid account enumeration.
- Keep existing single-event participant journeys working.
- If owner-approved identity semantics require new login context, make it explicit, versioned/additive where possible, update frontend types/UI, API reference, auth tests and operational instructions.
- Do not change scoring, level gates, participant pointer monotonicity, submission idempotency, review decisions, publication barriers or job retry rules.
- Cross-event and cross-tenant object IDs must still return the established non-enumerating 404 behavior.

## 9. Required test strategy

### 9.1 Schema/catalog tests (real PostgreSQL)

- Assert the intended unique indexes/constraints and their exact columns/expressions.
- Assert `gt_revisions` FK and revision uniqueness; reject orphan and duplicate test rows.
- Assert every missing execution FK selected for implementation; prove invalid references fail and allowed NULL states remain valid.
- Assert reviewer status index exists and is not a duplicate of an existing index.
- Check existing migration history can be applied on an empty database and upgraded from a representative pre-DB-4 database.

### 9.2 Multi-event participant integration

Create one participant identity with valid memberships in two events (subject to approved identity/event policy). For the same user and level number:

- save different drafts in Event A and Event B;
- read each draft back and verify content/version isolation;
- mutate progression/pointer in A and prove B is unchanged;
- run gate and progress queries in each event;
- perform concurrent autosaves in one event and confirm optimistic version behavior;
- submit or auto-submit in A and prove the draft/pointer/status from B was not consumed or mutated;
- recover a missed level in A and prove B's pointer is unchanged;
- verify all foreign-tenant requests still produce the standard non-enumerating error.

### 9.3 Email/auth behavior

After the owner decision:

- same normalized email in the same tenant is rejected;
- cross-tenant duplicate behavior follows the approved contract;
- login resolves one tenant identity deterministically;
- wrong password, unknown email and unknown tenant remain non-enumerating;
- participant registration, staff registration and roster flows use the same normalization/tenant rule;
- concurrent registrations for the same tenant/email converge safely under the database unique constraint.

### 9.4 Regression and whole-system checks

- Flow/gate/state-machine tests.
- Participant API tests for `/me`, `/levels`, `/levels/{n}/draft`, `/progress`, `/team/score`, `/levels/{n}/submit` and auto-submit.
- Reviewer claim/list/decision tests (the status index must not alter behavior).
- Execution dispatch/lease/result lifecycle tests for selected FKs.
- GT revision authoring/freeze tests.
- Full backend suite, Ruff, Bandit, migration bootstrap/upgrade tests and existing E2E journey.

Tests must fail on the pre-fix behavior where feasible. A test that merely inserts two rows while bypassing the relevant API query is insufficient to prove event isolation.

## 10. Owner clarification packet

Ask the owner these questions together at the start. Include recommended defaults and explain which implementation choices depend on the answers:

1. **Email identity:** globally unique or unique within tenant? Recommended: tenant-local only if the login flow also gets a safe tenant-discovery mechanism.
2. **Login tenant context:** if tenant-local, what should a user enter/select (tenant slug, organization code, mapped domain, or another server-resolved identifier)? Recommended: stable tenant slug/code, never an unauthenticated raw UUID.
3. **Concurrent event memberships:** may a participant belong to multiple live/historical events? Recommended: preserve multiple event memberships and make active event explicit; avoid arbitrary `LIMIT 1`.
4. **Archit migration ownership:** confirm Archit remains owner of the migration-0003 three-key uniqueness migration, with Devansh owning query/service integration and the remainder. Preserve unless the owner explicitly reassigns.
5. **Execution-plane semantics:** should worker deletion be blocked while lease/result history references it? Recommended: retain historical rows and use `RESTRICT`/`NO ACTION`; keep nullable assignments nullable where the lifecycle requires them.
6. **Adjacent `challenge_commands.created_by`:** include as DB-4 or track separately? Recommended: separate unless explicitly approved.

The orchestrator must not stop all work while waiting. It can complete inventory, duplicate/orphan scans, query maps, migration designs for independent safe sub-items and tests that do not assume unresolved behavior. Do not deploy a breaking email/login uniqueness change or a new event-selection contract without the owner decision. Record no-response status and a safe blocker rather than guessing.

## 11. Durable documentation and handoff

The DB-4 implementation must maintain:

- `docs/implementation/DB-4/STATUS.md`: exact base/head SHA, branch/PR, current wave, what is merged/under review, next action and blockers.
- `docs/implementation/DB-4/SCHEMA_MAP.md`: before/after ER diagram, constraints, indexes, migration catalog checks and migration-0003 ownership boundary.
- `docs/implementation/DB-4/QUERY_MAP.md`: every affected pointer/progress/draft query and caller, with event/tenant identity source.
- `docs/implementation/DB-4/DECISIONS.md`: owner questions, answer, recommendation, accepted decision, date, evidence and any superseding decision.
- `docs/implementation/DB-4/WAVE_LOG.md`: each wave's files, commits, tests, two review/fix iterations, exact CI links and PR update.
- `docs/implementation/DB-4/MIGRATION_RUNBOOK.md`: preflight queries, duplicate/orphan repair process, migration order, deployment sequence and rollback/forward-fix strategy. Never include production data or secrets.

Update `docs/DATA_MODEL.md`, the database audit, API/auth docs and participant flow docs only when the implementation is verified. After each wave write a concise continuation note so a new agent can resume without rebuilding context from chat history.

## 12. Definition of done

DB-4 can be closed only when:

1. Every DB-4 canonical sub-item is either implemented with evidence or explicitly resolved by an owner decision.
2. Archit's migration-0003 ownership and history are preserved, and the resulting schema and application query contract are integrated without duplicate migration work.
3. Pointer, progress, draft, gate, recovery, submission and auto-submit reads/writes are event-scoped end to end.
4. Email uniqueness and login resolution match the approved tenant identity model.
5. All truly missing GT revision and execution plane FKs are installed with safe lifecycle behavior; already-correct constraints are not duplicated.
6. The review queue index is verified or evidence shows a different existing index already satisfies the contract.
7. Existing and upgraded database migration paths are proven with actual PostgreSQL.
8. Multi-event, multi-tenant, concurrency and regression tests pass.
9. API behavior, scoring, publication and event-day flow remain unchanged except for approved compatibility changes.
10. At least two independent code-review/fix iterations were completed after every wave, with fresh reviewer contexts and recorded evidence.
11. Exact-head PR CI is monitored and failures are fixed in the same PR; no false claim of deployment or merge is made.
12. Documentation, migration runbook, TODO ownership and handoff status are accurate.

---

## 13. Key source links

- `TODO.md` - DB-4, deferred Archit ownership note.
- `scripts/findings/REM-002.json` - not in DB-4 scope; do not conflate with this task.
- `docs/audit/vision/feature-intent-and-scope.md`
- `docs/audit/database/database-audit.md`
- `docs/audit/database/data-model-and-relationships.md`
- `docs/audit/database/migrations-and-seed-data.md`
- `docs/audit/issue-registry.md`
- `docs/DATA_MODEL.md`
- `backend/migrations/0001_init.sql`
- `backend/migrations/0003_four_level_flow.sql`
- `backend/migrations/0019_execution_tables.sql`
- `backend/app/flow.py`
- `backend/app/routers/levels.py`
- `backend/app/auto_submit.py`
- `backend/app/routers/auth.py`
- `backend/app/tenancy.py`
