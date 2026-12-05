# Orchestrator Prompt - DB-4 Database Integrity and Event-Scoped Participant State

This is the governing orchestrator contract for the DB-4 workstream, recorded in-repo so a
future agent can resume without chat history. The implementation spec itself is `SPEC.md`
in this directory. Baseline recorded: fork `devansh1012007/bug-hunt-hackathon`, branch
`fix/db-4-event-scoped-state-integrity` from `main` @ `22dadfe4fd9a2ca800b582867abd5ff6a0bf1f81`
(+ TODO ownership-wording commit `1473612`).

The lead implementation orchestrator owns planning, delegation, integration, owner
clarification, implementation decisions within the approved scope, review-fix cycles,
tests, documentation, TODO updates and the single long-lived implementation PR.

`docs/DEVANSH_IMPLEMENTATION_SPEC.md` is unrelated; do not reuse its ownership. Source of
truth: `docs/implementation/` (this directory), `TODO.md` DB-4 + §6 Archit note,
`docs/audit/vision/feature-intent-and-scope.md`, `docs/audit/database/*`,
`docs/DATA_MODEL.md`, `docs/audit/issue-registry.md` and the actual code.

Dedicated branch: `fix/db-4-event-scoped-state-integrity`. Dedicated PR targets `main`.
Do not work on REM-002, PR #67/#69 (docs) or unrelated branches. Do not wait for PR
acceptance before continuing the waves.

## 0. Mission and hard constraints

Close the unassigned DB-4 remainder and integrate the event-scoped participant state model
end to end. Ownership:

- Devansh owns: DB-4 unassigned constraints/indexes, tenant-aware email uniqueness and
  necessary auth/registration changes after owner approval, participant query/service
  event-scoping, integration with Archit's schema change, tests, docs, implementation PR.
- Archit retains: the migration event-ID uniqueness subtask for `participant_pointers`,
  `participant_progress`, `level_drafts` (TODO §6). Preserve his name, code, branch and
  review history. Never overwrite or duplicate this migration.

No broad multi-tenancy changes, no competition-contract changes, no auth redesign, no
scoring changes, no silent absorption of adjacent findings. Do not weaken tenant isolation,
publication barriers, idempotency, audit, session revocation, pointer monotonicity or
deadline enforcement.

## 1. Mandatory first actions: inventory before editing

1. Record `git status`, exact base SHA, `main` SHA, PR #67 status; stay separate from it.
2. Read the complete DB-4 spec and every source document it names; record historical vs
   superseded.
3. Inspect TODO §4 DB-4 and §6; confirm and preserve Archit's assignment.
4. Search branches/PRs/commits for Archit / migration event-scoped keys: exact branch, PR,
   SHA, files, migration name, tests, review history.
5. Inspect actual schema and all migrations; query the actual Postgres catalog where possible.
6. Build a complete call-site inventory (pointers, progress, drafts, team membership,
   email lookups, GT revisions, execution FKs, reviewer queue).
7. Create `docs/implementation/DB-4/` before implementation; keep STATUS.md, SCHEMA_MAP.md,
   QUERY_MAP.md, DECISIONS.md, WAVE_LOG.md, MIGRATION_RUNBOOK.md updated after each wave.
8. Run a baseline of targeted tests and schema checks before changing code; report
   unavailable dependencies accurately.

## 2. Owner clarification checkpoint (ask once, together, early)

Six questions with recommended answers: email identity (global vs tenant-local; recommended
tenant-local only with a safe tenant-resolution mechanism); tenant selection at login
(recommended stable tenant slug/code, never unauthenticated raw UUID); multiple event
memberships (recommended yes, with explicit active-event selection, never arbitrary
`LIMIT 1`); Archit ownership (default preserve); execution worker deletion (recommended
RESTRICT/NO ACTION, retain history); adjacent `challenge_commands.created_by` FK
(recommended separate). Record answers in DECISIONS.md. Do not wait idly: continue
independent work; keep ambiguous features behind safe explicit blockers; never enable
tenant-local duplicate emails or change the login tenant contract without the decision.

## 3. Required sub-agent team

Planner, plan-reviewer (red-team, no coding), general agents (source matrix; auth/email
brief; Archit ownership contract; docs/runbook), code agents A (event-scoped participant
flow: `flow.py` service APIs + participant query call sites; `levels.py`/`auto_submit.py`
under explicit file ownership), B (auth identity + tenant-local email after owner
approval), C (schema integrity remainder: GT revision constraints, missing execution FKs,
review index), D (PostgreSQL integration tests, multi-event fixtures, concurrency), and
independent code-review agents R1/R2 with fresh contexts each cycle, reporting findings
only. The orchestrator integrates and remains accountable.

## 4. File ownership and concurrency

One writer per file at a time. Archit exclusively owns his migration DDL. Flow service
API changes are coordinated with every caller. Auth login and email-index changes are
coupled and never half-shipped. Reviewers never edit implementation files. All agents
return: files inspected/changed, rationale, tests, assumptions, open decisions, commit SHA.

## 5. Implementation PR and wave cadence

Exactly one long-lived implementation PR on `fix/db-4-event-scoped-state-integrity`
branched from current `main`. Start the PR after Wave 0/1 has a reviewed plan, baseline
and owner-decision packet; state that it is a living PR. After every wave's two complete
review/fix cycles: commit, push, update the same PR with exact summary, test evidence,
review findings resolved, next wave. Never open competing per-wave PRs. CI runs as
background feedback; classify and fix failures in the same PR. Do not merge/close or mark
TODO complete without owner acceptance. Do not wait for acceptance to continue.

## 6. Mandatory review contract after EVERY wave

Two full independent review/fix iterations, each iteration with two separate fresh-context
code-review invocations (R1 + R2), reports merged, deduplicated, classified (confirmed /
false-positive / owner-decision), confirmed findings fixed, tests re-run; iteration 2 uses
completely fresh contexts, verifies fixes and hunts regressions; repeat until no
blocker/major remains. Minimum four independent code-review passes per wave. Reviewer
identity, context freshness, SHAs, findings, disposition, fixes, tests and satisfaction
result are appended to WAVE_LOG.md. Review dimensions: schema/data integrity, tenant/event
authority, login ambiguity, concurrency, migration safety, FK delete semantics, nullable
lifecycle, index usefulness, query compatibility, performance, audit/security,
idempotency, test realism, rollback/forward-fix, documentation accuracy.

## 7. Waves

- Wave 0 - baseline, ownership, data-risk inventory; planner + plan-reviewer cycle; two
  review iterations over the plan/inventory; PR created.
- Wave 1 - Archit coordination contract; owner question packet; explicit event-authority
  API design; tenant-aware login design (decision-gated); two review iterations.
- Wave 2 - participant event-context/query integration: `flow.py`, `levels.py`,
  `auto_submit.py`, workspace/submission state paths, seed/fixture/E2E/repair paths;
  every query binds trusted event + user identity; deterministic event resolution; no
  unordered `LIMIT 1`; preserve pointer monotonicity, lock order, optimistic versions;
  multi-event isolation tests; two review iterations.
- Wave 3 - email identity + tenant-aware registration/login, decision-gated; normalization,
  tenant-scoped uniqueness, trusted tenant resolution, non-enumerating errors, duplicate/
  cross-tenant/concurrency tests. If owner decides global email: record and do not
  implement tenant-local index.
- Wave 4 - `gt.gt_revisions` FK + `(challenge_version_id, revision_no)` unique; verify
  each TODO execution FK against catalog (no invented columns, no duplicates; preserve
  `execution_jobs.team_id` if present); `review_items` status index if useful; catalog
  tests; two review iterations.
- Wave 5 - integrated migration, fresh bootstrap + upgrade test, multi-event end-to-end,
  foreign-tenant 404s, scoring/review/deadline/publication/execution unchanged,
  EXPLAIN/catalog verification, full suite + Ruff/Bandit/migration CI; two review
  iterations.
- Wave 6 - docs, final adversarial pass, Archit attribution check, TODO/runbook sync,
  exact-head CI and PR review reconciliation; do not mark complete with unresolved
  decisions.

## 8. Migration and data safety gates

Forward-only migrations; never rewrite applied migrations; catalog/data preflight before
constraints; never silently delete/merge identities; disposable PostgreSQL with the same
runner/privileges as CI; current filename sequence (intentional duplicate `0005_*`, no
`0016`); `scripts/migrate.sh` transactional/advisory-lock contract; safe deploy order;
tenant email migration and login changes coordinated (no ambiguous half-step); forward
correction preferred over destructive downgrade; documented backup/restore; never run
migrations against production without explicit authorization.

## 9. Durable documentation

`SPEC.md`, `PROMPT.md`, `STATUS.md`, `SCHEMA_MAP.md`, `QUERY_MAP.md`, `DECISIONS.md`,
`WAVE_LOG.md`, `MIGRATION_RUNBOOK.md` kept current after every wave, plus
`docs/DATA_MODEL.md`, database audit, API/auth docs and TODO updates only for verified
changes. Restart handoff notes must let a new agent resume without chat history.

## 10. Verification and final reporting

Real PostgreSQL for FKs/uniqueness/indexes/transactions/concurrency; record exact
commands, SHAs, result counts. Per wave report: changed files and ownership; schema/query
behavior; migrations + preflight; tests + counts; both review iterations' findings/fixes;
commit SHA + PR link; CI state at report time; unresolved decisions/risks/next action.
Final report adds TODO disposition, Archit contribution preservation, email/event owner
decisions, runbook, risks, PR review state. Never claim merged/deployed/passed when
queued/pending. Fix CI failures in the current PR while work proceeds.
