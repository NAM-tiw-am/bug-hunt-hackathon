# DB-4 DECISIONS

Decision register. "Owner" = Devansh (repo owner). "Orchestrator" = the DB-4 lead
implementation orchestrator acting within approved scope (interim rulings only; anything
behavior-defining is recorded as interim with an explicit upgrade path, and is surfaced in
the PR description). Recommended defaults come from `SPEC.md` §2/§10.

## Owner clarification packet (recorded 2026-12-03; delivered with the implementation PR - not yet sent)

Status: **PENDING - the packet goes out with the Wave 0/1 implementation PR (opens after this
wave's two review iterations) and with the final report to the owner; it has NOT been sent yet
as of this writing.** Work continued per SPEC §2 rules. These six questions with recommended
answers are in the implementation PR description and in the final report to the owner. Until
answered, the items they gate stay blocked as noted; independent work proceeds.

| # | Question | Recommended default | Status | Gates |
| --- | --- | --- | --- | --- |
| Q1 | Email identity: globally unique, or unique within a tenant? | Tenant-local ONLY if login gains a safe tenant-resolution mechanism (slug, never a raw unauthenticated UUID). Global answer → record decision, NO tenant-local index, raise retiring AUD-026 with the owner. Full consequences + preflight: AUTH_EMAIL_BRIEF.md §5/§4 | ANSWERED (recommended default) - **Activated 2026-12-04 under owner directive "fix everything in DB-4 scope"; pending owner ratification** (D-6) | Wave 3 activation: the `(tenant_id, lower(email))` unique index and any login contract change - ACTIVATED (0031 + LoginIn.tenant) |
| Q2 | If tenant-local, what does a user enter/select at login? | Stable tenant slug/code (`app.tenants.slug`, unique today - `0001_init.sql:56-59`), resolved server-side; full option analysis: AUTH_EMAIL_BRIEF.md §3 | ANSWERED (recommended default) - **Activated 2026-12-04 under owner directive "fix everything in DB-4 scope"; pending owner ratification** (D-6) | Same as Q1 - ACTIVATED (additive `LoginIn.tenant`, non-enumerating) |
| Q3 | Can one participant hold memberships in multiple events at once? | Yes (historical/multi-event support retained); explicit active-event selection with validated membership; never arbitrary `LIMIT 1` | **RESOLVED (2026-12-05, review round 3 M3)** - the explicit selection mechanism shipped: `app.participant_event_selections` (0035) + `GET /v1/me/events` + `POST /v1/me/events/{id}/activate` / `active/clear`, membership + tenant validated server-side; the D-2 deterministic ordering remains the fallback for unselected users | Final event-selection contract landed; see D-2b below |
| Q4 | Confirm Archit remains owner of the migration-0003 event-ID uniqueness DDL | Preserve the existing TODO §6 assignment | PENDING (evidence supports preserving; see ARCHIT_STATUS.md) | Any reassignment/absorption of his migration |
| Q5 | Block worker deletion while lease/result history references it? | RESTRICT/NO ACTION; retain evidence; keep nullable refs nullable where lifecycle requires | PENDING (recommended default assumed for the migration draft; see D-3) | Final delete semantics in migration 0029 |
| Q6 | Add adjacent `challenge_commands.created_by` FK to DB-4 or track separately? | Track separately unless owner includes it | INCLUDED - **Activated 2026-12-04 under owner directive "fix everything in DB-4 scope"; pending owner ratification** (D-6): `fk_challenge_commands_created_by` (RESTRICT) landed in **0034** (split out of 0031 by review round 2 M1's one-concern-per-migration rule) | 0034 (migration 0034_challenge_commands_created_by_fk.sql) |

## Orchestrator interim rulings (within approved scope, dated)

### D-1 (2026-12-03) - DB-4 execution-plane scope ruling from verified catalog evidence

`SOURCE_MATRIX.md` (Wave-0 discovery, verified line-by-line against
`backend/migrations/0019_execution_tables.sql`):

- `execution_jobs.team_id` FK to `app.teams(id)` **already exists** (0019:140) - DB-4
  will NOT add it again.
- `execution_jobs.worker_id` is a **phantom column** - it does not exist in the schema and
  no code reads it - DB-4 will NOT invent it.
- Genuinely missing and in scope: `execution_leases.worker_id` FK (0019:184, TEXT
  nullable - see D-4 typing note) and `execution_results.lease_id` FK (0019:202, UUID
  nullable).
- Also genuinely missing per TODO §4: `gt.gt_revisions` FK to `app.challenge_versions(id)`
  and UNIQUE `(challenge_version_id, revision_no)`; a useful `app.review_items.status`
  index (none exists today; only `ix_app_review_items_submission_id`, 0001:563).
- `challenge_commands.created_by` FK: NOT DB-4 scope absent owner answer (Q6).

### D-2 (2026-12-03) - Interim deterministic event resolution (pending Q3)

`_member()`-style membership lookups historically used unordered `LIMIT 1`. Interim
ruling (referenced by PLAN.md rev 2 §6 + EVENT_AUTHORITY_DESIGN.md §2; must appear in the
PR description):

- Interim behavior: deterministic `ORDER BY (e.status='live') DESC, e.created_at DESC,
  t.event_id, tm.team_id` before `LIMIT 1` at **nine sites**: levels.py:70,
  routers/workspace.py:70, workspace_submissions.py:79, auth.py:570 (`/v1/me`),
  app/workspace.py:501/572, submissions.py:154 (which also gains the missing tenant
  predicate), challenges.py:27 (which also gains the joined tm⋈t⋈e form), and
  auto_submit.py:353 (which filters by the stage's event). **ORDER BY and the noted
  predicate additions only - every site's SELECT list is preserved verbatim**
  (response shapes like `/v1/me`'s `team` row embed those lists verbatim).
- Why: removes nondeterminism without changing the API contract for single-event
  participants (the overwhelmingly current case); a hard ambiguity error today would be an
  unapproved behavior change for any existing multi-event rows.
- Residual risk (accepted, documented): a genuinely multi-event user is still served one
  deterministically-chosen live event rather than an explicitly selected one - the
  wrong-event-silent risk is reduced from "arbitrary" to "deterministic", not eliminated.
- Upgrade path (on Q3 answer): explicit active-event selection contract (validated
  membership + tenant check, intentional ambiguity error rather than silent pick), or an
  owner-approved at-most-one-active-membership constraint. The deterministic ORDER BY
  remains correct input for either.

### D-2b (2026-12-05, review round 3 M3) - Q3 resolved: the explicit selection shipped

The round-3 reviewer required an explicit resolution before multi-event support is
treated as complete; the selection mechanism (not the prohibition - the DB-4 event-scoped
state deliberately supports multi-event rows) landed as slice 11:

- **State**: `app.participant_event_selections (user_id PK -> app.users, event_id ->
  app.events, selected_at)` (migration 0035), participant-writable in its OWN table with
  the DML quartet grant for app_api - the selection cannot live on app.users because the
  participant runtime role deliberately holds no UPDATE on that table (the PR-74 GT
  isolation revoke); a missing row keeps the D-2 fallback ordering byte-for-byte.
- **API**: `GET /v1/me/events` (both memberships + is_active), `POST
  /v1/me/events/{event_id}/activate` (membership + tenant validated server-side, audited
  `me.active_event_selected`), `POST /v1/me/events/active/clear` (audited
  `me.active_event_cleared`; idempotent).
- **Resolvers**: every D-2 site now prefers the selection
  (`ORDER BY (t.event_id = sel.event_id) DESC NULLS LAST` before the live-first terms);
  a selection whose membership is gone degrades to the fallback (LEFT JOIN), and event or
  user deletion CASCADES the row away. The auto-scan's event-pinned site is unchanged.
- **Tests**: test_db4_multi_event_isolation.py covers listing, activation overriding the
  live-first fallback, invalid-event refusal, clear-to-fallback, and /v1/me + /v1/levels
  following the selection.
- **Residual (recorded)**: the participant SPA has no event-picker surface yet - the
  mechanism is API-complete and tested; a visible selector for multi-event users is the
  recorded UX follow-up.

### D-3 (2026-12-03, renumbered again 2026-12-04 pre-merge - audit F-003) - Migration filename and single-file scope

Devansh-owned schema work lands as one forward migration:
`backend/migrations/0029_db4_constraint_hardening.sql`. **Numbering (renumber addendum
2026-12-03, merge with main `9ed58ca`):** the file was drafted as `0026_db4_constraint_hardening.sql`
(next number after the then-live `0025_level_ticket_results.sql`; the repo's intentional
duplicate-number convention made a collision with Archit's `0025_event_scoped_flow_uniqueness.sql`
harmless - disjoint objects, lexicographic glob application). Upstream main has since RENAMED
`0025_level_ticket_results.sql` → `0026_level_ticket_results.sql` (its own duplicate-0025 fix),
taking the 0026 slot; keeping the draft at 0026 would make `0026_db4_constraint_hardening.sql`
apply lexicographically BEFORE `0026_level_ticket_results.sql` and fail closed on its
`REVOKE … app.level_ticket_results` (table not yet created) - exactly the CI failure observed on
the first post-merge push. The DB-4 migration therefore moved to **0027**, the next free number;
its content was unchanged and untouched. Archit's `0025_event_scoped_flow_uniqueness.sql` is
never renumbered. **Second renumber addendum (2026-12-04, audit F-003, same D-3 collision class):**
origin/main has since double-booked 0026 (`0026_level_artifact_scoring.sql` alongside
`0026_level_ticket_results.sql`) and consumed 0027 with `0027_submission_ticket_result_bounds.sql`;
merging the branch as-is would produce two files in slot 0027. The pair therefore moves to
**0029/0030** (next free slots; content unchanged; never applied under the old names on any shared
chain), keeping the REVOKE lexicographically after the `0026_level_ticket_results.sql` file that
creates `app.level_ticket_results` in every resulting tree. Contents: gt_revisions FK + (challenge_version_id, revision_no) unique
(with duplicate/orphan preflight), the two verified-missing execution FKs (RESTRICT/NO ACTION,
nullability preserved), and the review_items status index. Everything idempotent
(`pg_constraint` guards / IF NOT EXISTS) with a fail-closed duplicate pre-check per the
0004/0005 convention.

### D-4 (2026-12-03, resolved 2026-12-03) - execution_leases.worker_id FK typing

`execution_workers` primary key is `worker_id TEXT` (0019:10) and `execution_leases.worker_id`
is TEXT nullable (0019:184): types match directly, so migration 0029 adds
`fk_execution_leases_worker FOREIGN KEY (worker_id) REFERENCES app.execution_workers(worker_id)
ON DELETE RESTRICT` with the column left nullable. No coercion, no column rewrites.
`execution_results.lease_id` (UUID, 0019:202) references `execution_leases(lease_id)`
(UUID PK, 0019:180) - types match likewise.

## Answer log

No direct owner answers to the six-question packet exist yet - the packet travels with
the implementation PR (opening after this wave's review iterations) and the final report;
no response as of 2026-12-04. On 2026-12-04 the owner instead issued a written directive:
"Fix everything in DB-4 scope - find the best fix, proceed with the recorded recommended
defaults, record decisions." That directive is the activation authority for D-6 below;
per SPEC §2 the activated decisions stay annotated "pending owner ratification" until the
owner answers the packet itself.

### D-5 (2026-12-03) - Adjacent-finding remediation inside migration 0029 (renumbered 2026-12-03 and again 2026-12-04; recorded, owner-notified)

During Wave-4 integration, `test_seed_reset_safety` failed on the DB-4 branch. Root cause is a
**pre-existing defect on main, reproduced on a pristine main migration chain with no DB-4
changes**: `0025_level_ticket_results.sql:36` (fork PR #67) granted `ALL` on
`app.level_ticket_results` to `app_api`, violating the F-D-06/07 (DB-5) invariant the suite
enforces (runtime role = DML only; TRUNCATE would bypass the trigger-based append-only ledger/
workspace guards). Migration 0029 therefore carries a minimal REVOKE of
TRUNCATE/REFERENCES/TRIGGER on that one table from app_api (gt_admin and scheduler keep ALL on
app tables by the dev_db.sh grant policy). This is a remediation required by PLAN §7's own
regression list (test_seed_reset_safety must be green), recorded here as an adjacent-finding
fix rather than a silent scope absorption; the owner can move it to a separate follow-up if
preferred. Second adjacent finding recorded in Wave 4: `seed.py --reset` deleted
`app.challenge_versions` before `gt.gt_revisions` (latent until the new FK) - fixed by
reordering the gt DELETE block before the app DELETE block (child-first within gt).

### D-6 (2026-12-04, session wave3-activation) - Wave 3 activated under owner directive: Q1/Q2 answered with the recommended defaults, Q6 included

The owner's 2026-12-04 directive ("Fix everything in DB-4 scope - find the best fix,
proceed with the recorded recommended defaults, record decisions") activates the Wave-3
recommendations recorded at Q1/Q2/Q6. Each activation stays annotated "pending owner
ratification" until the owner answers the packet itself. What landed (files in
WAVE_LOG's wave3-activation entry):

- **Q1 - email identity: tenant-local.** `ix_app_users_tenant_email` UNIQUE
  `(tenant_id, lower(email))` replaces the global `ix_app_users_email`
  (`0031_db4_tenant_scoped_email.sql`; fail-closed within-tenant duplicate preflight per
  the 0004/0005/0029 convention, never auto-repair). AUTH_EMAIL_BRIEF.md §5 is the
  implemented design verbatim.
- **Q2 - login tenant context: stable tenant slug, resolved server-side, non-enumerating.**
  Additive optional `LoginIn.tenant` (slug only; never a raw unauthenticated UUID - a UUID
  string simply matches no slug and folds into the generic path). Explicit slug →
  server-side `app.tenants.slug` resolution + tenant-scoped user lookup; unknown slug →
  the same generic `AUTH_INVALID_CREDENTIALS` as a bad password. Slug omitted → the AEB
  §5.1 count-probe exactly: 0/1 matches → unchanged behavior; >1 → generic
  invalid-credentials (fail closed - never an arbitrary row, AEB §7).
- **Q6 - adjacent `challenge_commands.created_by` FK: included.** Originally drafted into
  0031; review round 2 (M1, one-concern-per-migration) split it verbatim into its own
  0034_challenge_commands_created_by_fk.sql, which adds
  `fk_challenge_commands_created_by FOREIGN KEY (created_by) REFERENCES app.users(id)
  ON DELETE RESTRICT` (Q5's recorded delete default; the nullable column stays nullable).
  The directive's "everything in DB-4 scope" supersedes the prior "track separately"
  default; pending ratification like the rest.
- **Deploy-order rule (AEB §5.7) satisfied by construction:** the login change and the
  index swap ship in one PR/deploy unit, so the forbidden ordering (index before
  tenant-aware login) cannot occur.
- **Rate-limit key (AEB §5.2 requires the choice be recorded):** `login-u:{email}` stays
  GLOBAL by email - the deliberate hardening alternative the brief sanctions: the
  per-email brute-force budget must not multiply out per named tenant, and the key must
  not leak whether any tenant exists.
- **Session/tenant binding needed no machinery change:** `app.sessions` carries no tenant
  column; `Principal.tenant_id` is always re-derived from the resolved `app.users` row
  (`deps.get_principal`), so an explicit-tenant login binds exactly the same tenant
  context non-tenant logins derive from - no mismatch is possible, nothing to redesign.
- **Registration mapping:** the pre-existing `/auth/register` `IntegrityError` → 422
  "This email is already registered." handler now serves the within-tenant duplicate
  under the NEW index name (`ix_app_users_tenant_email`); cross-tenant duplicates no
  longer surface there at all (permitted by Q1's default). `models_app.User.email`'s
  stale ORM-level `unique=True`/`index=True` declaration was updated to match the
  migrated schema (declarative metadata only - nothing runs `create_all`).
- **Known deferral (out of this agent's file ownership):** the admin participant-create
  existing-account lookup (`admin.py:1191-1201`) stays global-by-email with its Python
  tenant guard (AEB §5.3 wanted it tenant-scoped). It remains fail-safe - the guard
  still rejects any cross-tenant match with a 4xx - but cross-tenant email reuse via
  that endpoint is blocked at the app layer even though the index now allows it; the
  tenant-scoped rewrite belongs with the admin-router owner.
  **[SUPERSEDED 2026-12-04, same day]** The deferral landed in commit `3afb68a`
  (review round 1 follow-up): the lookup is now `WHERE lower(email) = :email AND
  tenant_id = CAST(:tenant AS uuid) FOR UPDATE` (server-derived via
  `require_event_in_tenant`), cross-tenant emails create a fresh passwordless local
  participant (201), the within-tenant 422 message is preserved verbatim, and the
  behavior is pinned by `test_admin_managed_accounts.py::
  test_participant_email_registered_in_other_tenant_creates_fresh_local_account`
  (fails loud on a pre-0031 chain). Known follow-up (non-blocking, recorded for the
  DB-5 owner pass): CLOSED by the F-026 fix (commit 392c6d3) - the participant login
  "must be attached to a team" gate is now tenant-predicated
  (`AND e.tenant_id = CAST(:tenant AS uuid)` in the membership check), with downstream
  queries `p.tenant_id`-scoped and fail closed.

### D-7 (2026-12-04, PR #72 merge-audit round) - Workspace-fence deadline contract; one residual owner question

The PR #72 merge audit (fresh-context reviewers R3/R5) found the workspace fence was the
ONLY acceptance path applying neither the stage's grace window nor an early admin close:

- Grace: the fence fired at the bare deadline and refused manual workspace submits from
  the deadline instant, while the levels API accepted the same user until `eff_end +
  grace` - a 409-vs-202 divergence inside the grace window, and the fence's auto close
  killed the grace promise entirely for L3/L4 teams (their level closed at the deadline
  before the grace window existed for them).
- Early close: an admin end (`ended_at` earlier than `ends_at`) moved every participant
  gate and the legacy scanner, but the fence's deadline stayed `ends_at`-only - the
  workspace submitted LATE while the legacy scanner submitted drafts early.

Both legs were fixed in the PR #72 remediation round as UNAMBIGUOUS consistency fixes
(one deadline contract everywhere, exactly like `flow._effective_end` consumers):
`_workspace_deadline` is early-close aware, the fence's stage row re-read carries
`ended_at`/`grace_seconds`, both fence triggers and `accept_change` apply the grace
window, and the fence scan's candidate query qualifies at the same due condition
(`LEAST(ends_at, ended_at) + global adjustments + grace`). Pinned by
`test_fence_deadline_contract_grace_window_and_early_close`.

**The residual question for the owner (recorded, not silently decided): do per-user
accommodations widen the workspace fence?** The documented rule (API_REFERENCE §12,
`_workspace_deadline` docstring) says per-participant accommodations do not widen the
SHARED workspace deadline - and the fence honors that (team-global close). But the same
accommodated user sees `ends_at_effective` (personal deadline) on `/v1/levels` and
`/v1/state`, the levels submit gate accepts their L3/L4 draft until their personal
window closes, and the legacy scanner leaves them alone until then - while the fence
closes their LEVEL at the team-global deadline and advances their pointer, so the
personal L3/L4 window is dead in practice whenever the team's workspace is open.

Competing options:

1. **Keep the team-global fence close (current, documented).** Cheapest; the
   accommodation promise for workspace levels is then over-displayed, and the honest
   fix is display-side: show the team-global deadline for L3/L4 workspace stages.
2. **Hold the fence while any member's personal window is open** (defer the close; the
   workspace submission then lands at the last member's effective close). Honors the
   accommodation for everyone but keeps the shared workspace editable past the team
   deadline because ONE member has an extension - a fairness call on the shared surface.
3. **Close the workspace at the team deadline but let members with open personal
   windows submit their individual draft via the levels API afterwards** (split the
   workspace close from the per-member level close). Most faithful to both promises;
   the largest change (fence no longer advances every pointer unconditionally).

Option 1 is the status quo recorded here; options 2 and 3 need owner sign-off before
implementation. No option was silently chosen in this round.

### D-8 (2026-12-04, PR #72 merge-audit round) - Auto-submit kill switch x stage publication barrier (R5-6, documented interaction)

`stage_release_blockers` counts still-inside participants unconditionally
(`jobs.py::pending_auto_submit`), and the release path fails closed on that count. With
`flag_auto_submit_enabled` switched OFF mid-event (the operator kill switch), both
deadline scanners stop, so still-inside participants never leave the count: results of
that level stage become permanently unpublishable until the flag is re-enabled, and the
release job dead-letters after its 5 attempts. This composition of two independently
fail-closed mechanisms is now recorded here and in the deployment runbook's
kill-switch note. Changing the barrier's behavior (excluding the count when the flag is
off) is an owner decision; the documented recovery path is to re-enable the flag (or
auto-submit manually) and publish once the count drains.
