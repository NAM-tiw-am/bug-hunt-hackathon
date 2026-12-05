# DB-4 Implementation Status

**Branch:** `fix/db-4-event-scoped-state-integrity`
**Base SHA:** `22dadfe4fd9a2ca800b582867abd5ff6a0bf1f81` (fork `devansh1012007/bug-hunt-hackathon` `main`, recorded at clone time 2026-12-03)
**Base + carried docs commit:** `1473612` (docs(todo): assign remaining DB-4 work to Devansh; preserve Archit ownership - cherry-picked from `spec/db-4-event-scoped-state` @ `aeed7a7`; carries PR #69's TODO ownership wording)
**Working tree:** clean unless WAVE_LOG says otherwise
**PR:** #70 OPEN - https://github.com/devansh1012007/bug-hunt-hackathon/pull/70 (single long-lived implementation PR, living; updated after every wave).

## Environment / dependencies

| Dependency | State |
| --- | --- |
| git 2.47.3 | available |
| gh CLI 2.63.2 | installed in `/tmp/gh-install/gh` (symlinked `/usr/local/bin/gh`), authed as `devansh1012007` via env token |
| Python 3.12.16 + pip | available (`/home/z/.venv`) |
| PostgreSQL 16.2 (pgserver pip bundle) | **PROVISIONED (Wave 1)**: binaries at `/home/z/my-project/tools/pg17/bin` (PG_BIN discovery path of dev_db.sh/migrate.sh); dev cluster on 127.0.0.1:5434 (trust auth, pgadmin) with DBs `bughunt` + `bughunt_test`; full 25-file migration chain applied to both. NOTE: local PG is 16.2, CI uses postgres:17 - environment delta recorded; CI remains executor of record. |
| Docker | unavailable |

## Remote state snapshot (2026-12-03, recorded before any DB-4 edit)

- Fork PR #67 (`feature/devansh-scoring-admin-console`, Devansh's scoring/admin workstream) - MERGED at `22dadfe` = current fork main HEAD. Out of DB-4 scope; workstream kept separate.
- Fork PR #69 (`spec/db-4-event-scoped-state`) - OPEN, docs-only TODO ownership assignment (Devansh owns DB-4 remainder; Archit preserved). Not the implementation PR.
- Fork PR #68 (`spec/rem-002-process-isolation`) - OPEN, out of scope (REM-002).
- **Archit's DB-4 slice exists: upstream `architgore050/bug-hunt-hackathon` PR #93 (OPEN at time of recording - MERGED into fork main 2026-12-02/03; see the merge addendum below and `ARCHIT_STATUS.md`)** - see `ARCHIT_STATUS.md` for the full integration record.
- Upstream repo is the fork parent (`architgore050/bug-hunt-hackathon`); upstream PR #67 is a different PR from fork PR #67. Fork main last synced with upstream at upstream `e04def4` (PR #94 secret-hygiene-flags merged).

## Current wave

- **FINAL STATE (Wave 3 activation, 2026-12-04):** Waves 0/1/2/4/5 CLOSED (commits
  `bc94980`/`447e498`/`00ccff4`/`74e920a`/`866f964`); Wave 3 CLOSED - previously BLOCKED on
  owner Q1/Q2 (the gate held through Wave 6: packet complete in AUTH_EMAIL_BRIEF.md +
  DECISIONS.md, zero activation-adjacent leakage, 4 reviewer passes), ACTIVATED
  2026-12-04 under the owner's written directive "fix everything in DB-4 scope - proceed
  with the recorded recommended defaults": migration `0031_db4_tenant_scoped_email.sql`
  (tenant-scoped `(tenant_id, lower(email))` unique replacing the global email unique +
  Q6 `challenge_commands.created_by` FK, both fail-closed preflighted) plus the additive
  server-resolved `LoginIn.tenant` login per AUTH_EMAIL_BRIEF.md §5 - DECISIONS D-6.
  Wave 6 closing (docs sync `aa0477b` + this record). PR #70 OPEN, living, current at the
  final push. **Pending owner ratification:** the Q1/Q2/Q6 activations (and Q5's assumed
  RESTRICT default) await the owner's answers to the packet; the directive is recorded as
  the activation authority.

## Blockers

- Owner ratification pending on the ACTIVATED decisions (Q1/Q2/Q6 under the 2026-12-04
  directive, DECISIONS D-6; Q3/Q4/Q5 remain PENDING). The directive unblocked Wave 3 -
  implemented, see FINAL STATE - and nothing in DB-4 is blocked on the packet anymore.
  (PG is no longer a blocker: real PostgreSQL 16.2 provisioned - see environment table.)

## Next action

For the owner/reviewer: ratify the Q1/Q2/Q6 activations recorded in DECISIONS.md D-6 (the
2026-12-04 directive implemented Wave 3 with the recommended defaults; answering the packet
remains the ratification path). (2026-12-03 merge addendum: Archit's upstream PR #93 + review follow-ups PR #99 have
MERGED into fork main; the PR-70 merge resolution adopted his 0025 migration and conflict-target
flip byte-identically - integration evidence in WAVE_LOG Wave 5 is now realized, no further
changes needed to activate.) For a resuming agent: everything needed is in this directory; start
from WAVE_LOG's final entries and DECISIONS.md's pending questions.

## Continuation addendum (2026-12-03, post-close-out)

- Resumed in a fresh session from this directory only; state re-verified (branch @ `7f20946`,
  PR #70 OPEN, tree clean, waves 0-6 per WAVE_LOG; upstream PR #93 still OPEN at that time -
  superseded 2026-12-03: PR #93 + PR #99 have MERGED into fork main; see the merge addendum
  at the end of this file and in WAVE_LOG).
- CI-plane forensics completed (full evidence in WAVE_LOG's continuation entries): fork
  Actions dead since 2026-12-01T21:28Z at a plane BELOW repository settings - event
  ingestion (zero runs on any push/PR event), workflow_dispatch (422 "Actions has been
  disabled for this repository") and runner allocation (rerun created but permanently queued,
  zero jobs) are all dead, while repo permissions are enabled (fully cycled off/on), workflow
  states active, workflow files byte-verified valid, and the upstream repo runs healthily.
  Pattern matches an account-level hold (most likely billing/payment). NOT repo-fixable.
- Repair actions taken: workflow disable→enable toggle; full repo-permission off/on cycle;
  `workflow_dispatch:` added to this PR's ci.yml (permanent manual-trigger escape hatch);
  push/dispatch/rerun probes with results recorded.
- Owner action required (outside code): check github.com/settings/billing (payment method /
  spending limit); if clean, contact GitHub Support to lift the Actions hold. Queued rerun
  `46749153241` is the live canary (old run re-queued as probe - an audit-branch run, not a
  DB-4 branch run).
- Workstream remains complete per plan; nothing re-opened. Wave 3 still correctly gated on
  owner Q1/Q2. CI remains "executor of record" the moment the account unblocks - no changes
  needed to any workflow to resume: push events, manual dispatch and the queued rerun all
  stand ready.

## Renumber addendum (2026-12-03 second merge; renumbered again 2026-12-04 pre-merge, audit F-003)

Main's rename `0025_level_ticket_results.sql` → `0026_level_ticket_results.sql` (merged via
`9ed58ca`) took the 0026 slot; the DB-4 hardening migration renumbered to
`0027_db4_constraint_hardening.sql` (content unchanged). The first post-merge push's CI
failure (all nine backend jobs, `relation "app.level_ticket_results" does not exist`) was
this numbering collision applying the REVOKE before the table - resolved by the renumber;
see WAVE_LOG's second-merge addendum and DECISIONS D-3. **Third renumber (2026-12-04,
pre-merge, audit F-003, same collision class):** origin/main has since double-booked 0026
(`0026_level_artifact_scoring.sql`) and consumed 0027 (`0027_submission_ticket_result_bounds.sql`);
the pair renumbered to `0029_db4_constraint_hardening.sql` / `0030_db4_tenant_scoped_email.sql`
(content unchanged, never applied under the old names on any shared chain; the REVOKE still
sorts after the file that creates `app.level_ticket_results`). Current chain tail:
`0025_event_scoped_flow_uniqueness` → `0026_level_ticket_results` → `0029_db4_constraint_hardening`
→ `0030_db4_tenant_scoped_email` → `0031_users_login_email_probe_index` (audit F-027 closure,
2026-12-04; post-merge the tree also carries main's `0026_level_artifact_scoring` and
`0027_submission_ticket_result_bounds`).

**Fourth renumber (2026-12-04, inside the PR #72 merge of current main):** main consumed the
0029 slot too (the `0025_level_ticket_results` rename chain ended at
`0029_level_ticket_results.sql`), so the pair + the probe index moved one slot each - the
tree's live chain tail is `0025_event_scoped_flow_uniqueness` → `0026_level_artifact_scoring`
→ `0027_submission_ticket_result_bounds` → `0028_audit_action_prefix_index` →
`0029_level_ticket_results` → `0030_db4_constraint_hardening` → `0031_db4_tenant_scoped_email`
→ `0032_users_login_email_probe_index` (content unchanged throughout; the REVOKE still sorts
after `0029_level_ticket_results.sql`). References elsewhere in this file and WAVE_LOG that
say 0029/0030/0031 or `0026_level_ticket_results` are pre-renumber historical record.

**Post-merge chain completion (2026-12-05, upstream delivery pass):** the live chain tail now
ends `→ 0033_submissions_idempotency_event_scope` - the DB-4 completion migration recorded by
the PR-75 fresh-context review (F-5): the submission idempotency replay key was the one
participant write contract still keyed on the author alone after 0025, so a multi-membership
account reusing a client key across events was answered with the OTHER event's receipt. 0033
replaces the key with `ux_submissions_event_author_idempotency UNIQUE
(event_id, author_id, idempotency_key)` (strictly weaker than 0001's per-author key, so no
existing row violates it). Review round 2 (M1) then split the Q6 challenge_commands
created_by FK out of 0031 into `0034_challenge_commands_created_by_fk.sql`
(one-concern-per-migration), and review round 3 (M3) resolved Q3 by adding
`0035_user_active_event.sql` (the explicit active-event selection table + the
/me/events API; DECISIONS D-2b), so the delivered tree's migration chain is 35 files,
`0001`-`0035` (MIGRATION_RUNBOOK §2 items 9-11 carry the provenance).

## Wave 3 activation addendum (2026-12-04, session wave3-activation)

- Owner directive received 2026-12-04: "Fix everything in DB-4 scope - find the best fix,
  proceed with the recorded recommended defaults, record decisions." Wave 3 implemented
  exactly per AUTH_EMAIL_BRIEF.md §5 and DECISIONS D-6; every activation is annotated
  "pending owner ratification".
- Landed: `0031_db4_tenant_scoped_email.sql` (fail-closed within-tenant duplicate +
  created_by-orphan preflights; `ix_app_users_email` dropped for UNIQUE
  `ix_app_users_tenant_email ON app.users (tenant_id, lower(email))`; Q6
  `fk_challenge_commands_created_by ... ON DELETE RESTRICT` with a conrelid-qualified
  pg_constraint name-guard); additive `LoginIn.tenant` (server-resolved slug,
  non-enumerating; AEB §5.1 count-probe fail-closed for tenant-less ambiguous logins);
  `models_app.User.email` ORM declaration synced to the migrated schema; new
  `backend/tests/test_db4_tenant_email.py` (PG-gated, fail-on-pre-fix); 0029's four
  pg_constraint name-guards hardened with `AND conrelid = ...::regclass`; the
  `test_db4_catalog_integrity.py` queue-index assertion made PG-version-robust
  (normalized components instead of one exact indexdef string); WAVE_LOG's stale
  e2e check-count misrecord corrected (96, not 46).
- Known deferral (recorded in D-6, not silently dropped): the admin participant-create
  existing-account lookup stays global-by-email + Python tenant guard (fail-safe; the
  AEB §5.3 tenant-scoped rewrite belongs with the admin-router owner - outside this
  session's file ownership). **[SUPERSEDED 2026-12-04]** landed in commit `3afb68a`
  (tenant-scoped lookup, fresh-local-account cross-tenant semantics, pinned by a new
  `test_admin_managed_accounts.py` test); see the D-6 supersede note.
- Frontend deliberately untouched: AEB §5.5 makes the tenant-slug field an OPTIONAL
  backend-first addition (existing `{email, password}` clients keep working); the
  deliverable contract for this session was backend-only.
