# TODO

**Status:** open work list, reconciled against remote `main` at `e7664ffc0e36a4397eebb8f7641af5a59ef4bb62` on 2026-12-02. This pass preserves the existing task history and completed work, corrects stale checkboxes against current source, and adds the unique unresolved findings from the audit set. Historical closure claims for AUD-001, AUD-002 and AUD-025 are re-opened because the current source still contradicts their recorded acceptance (see §§3 and 5). The `docs/audit/issue-registry.md` remains the audit index; this file is the actionable implementation and launch-evidence register. Findings repeated across several reports are represented once and cross-referenced rather than duplicated. Check items off here in the same commit that fixes them; do not infer implementation from a design note or a green unit-test suite alone.

The REM register in `docs/remediation/README.md` (with `scripts/findings/REM-*.json`) remains the register of record for REM-numbered items.

**Devansh implementation package:** [Implementation specification](docs/DEVANSH_IMPLEMENTATION_SPEC.md) and [sub-agent execution prompt](docs/PROMPT_DEVANSH_IMPLEMENTATION.md). These documents cover the 15 tasks marked Assigned to: Devansh; they do not close or take ownership of any TODO item.

## 1. P0 — the admin console's second face

- [ ] **AUD-003: route the real Participants page and quarantine the mock admin twin.** **Assigned to: Devansh.** `frontend/src/App.tsx:30-31,174` imports/routes `ParticipantsTeams.tsx` (local-store data), while the API-backed `pages/admin/Participants.tsx` has no importer. Route `/admin/participants` to the real page, then remove or move the local twin and its local-only CSV wizard to an explicit development preview. Gate all remaining localStorage/sample-store admin pages and seeded mock data behind `DEMO_MODE` or a dev-only route; a small “sample data” disclaimer is not enough for controls presented in the live organizer sidebar. Replace Overview quick actions that navigate to mock pages. Keep real Operations, Setup, Challenge Tools and roster flows as the production surfaces. Also decide page-by-page whether Scoreboard, Evaluations, Malpractice, Infrastructure demo charts, EventConfig, AdminAccounts and NotificationCentre will be wired to their real API counterparts or hidden from the live navigation. Audit refs: `docs/audit/frontend/frontend-audit.md` §§2-4, `route-and-page-inventory.md`, `cleanup/removal-and-cleanup-candidates.md`, `cleanup/mock-and-placeholder-inventory.md`, `integration/missing-integrations.md`.
- [ ] **AUD-004: wire the four-level bootstrap and operations family into the admin UI.** **Assigned to: Devansh.** The backend routes exist, but the frontend has no callers for level bootstrap, repo-option creation/override, the progress matrix or the auto-submit trigger (`backend/app/routers/admin_levels.py:40,133,177,218,235`). Add a guided setup flow to the real Setup page: bootstrap the four level stages, bind each scoreable repo option to a challenge version, show which options are scoreable, and verify team progress. Add organizer override and auto-submit actions to Live Operations with reason/step-up handling. Do not require manual API calls or copying opaque IDs to get a fresh event into the four-level state. Audit refs: `docs/audit/integration/end-to-end-workflow-audit.md` §(a), `integration/missing-integrations.md`, `backend/backend-audit.md` §2.9.

## 2. Owner-approved decision work (answers in commit `238450f`; distilled in `docs/audit/discovery/confirmed-decisions.md`)

- [ ] **AUD-006 / DEC-2 (denied — both options are core to the event): build real Option B content** — plant defects + GT + hidden tests for the Marina clean tree, certify A/B parity, keep the unscoreable-option lock guard until B is scoreable.
- [ ] **AUD-007 / DEC-3 (approved): rewrite handbook + rules to the four-level flow**, delete the leaked worked example, and keep `/rules` and the handbook in lockstep (fold in the DEC-7 missed-level recovery sentence).
- [ ] **DEC-6 (approved, with the owner's requirement that role abilities/limits be easy to change in code via a YAML or JSON file): make the role matrix data-driven** **Assigned to: Devansh.**, then scope review claim/decide to reviewers (organizer/admin monitor-only) and add the organizer-403 test.

## 3. P1 — event-day essentials

- [ ] **AUD-001 (RE-OPENED at current main): remove or implement the broken admin self-service reset path.** **Assigned to: Devansh.** `App.tsx` still registers `/admin/admins/reset`, and `AdminLogin.tsx` links to it. The page now calls `POST /v1/auth/password/reset` from `pages/admin/AdminPasswordReset.tsx`, but the current auth router/API inventory has no matching handler; the only real reset operation is admin-assisted `POST /v1/admin/users/{user_id}/password-reset` in `backend/app/routers/admin.py`. The localStorage fake-success path was removed, but the replacement still fails because its API contract does not exist. Preferred event policy fix: remove the self-service page, route and login link, and direct staff to another authorized admin using the existing step-up-protected reset operation. Do not add a public reset-token flow unless the owner explicitly changes the account policy. Add a frontend/route test that no broken reset link is shipped. Audit refs: `docs/audit/issue-registry.md` historical AUD-001 closure, `docs/audit/frontend/frontend-audit.md`, `docs/audit/cleanup/removal-and-cleanup-candidates.md`, `docs/audit/integration/missing-integrations.md`.

- [x] **P0 / AUD-002 (RE-OPENED at current main): make Level 3/4 artifacts actually score.** **Assigned to: Devansh.** **closed** — evidence: `backend/app/award_units.py` resolves manifest-backed per-ticket award units (L3 = ticket id, L4 = `L4-<ticket>`) from the frozen stage config (`repair_tickets`, seeded by `backend/seed.py::_repair_ticket_points`, sum == stage `max_points`); `backend/app/evaluator.py::apply_review_outcome` claims every ticket unit on accept_full/accept_partial and pays code_review (existing formula/floors), evidence_report (max(rubric evidence axis, 0.6), decision Q2) and functional_test (per-ticket fraction, decision Q1) per claimed unit via `add_ledger_entry(dedupe_award=True)`; migration `backend/migrations/0023_level_ticket_results.sql` stores per-ticket outcomes (first-outcome-final); `backend/app/routers/admin.py::record_test_results` accepts the per-ticket payload for level_artifact submissions (step-up, fail-closed ticket validation with operator diagnostics, audited) and enqueues `apply_level_test_results` so both orderings converge; `backend/tests/test_level_artifact_scoring.py` (17 tests: non-zero ledger, per-ticket independence, L4 units, exactly-once under redelivery, unknown ticket 422, first-outcome-final, ordering convergence, reject pays nothing, publication reconciliation + barrier, step-up 403, base-points-sum == max_points, live-transition content gate, plus review-cycle regressions: tickets payload rejected for aggregate-kind submissions, aggregate-only payload rejected for artifacts, convergence job fails closed on an unresolvable ticket, results recorded against a non-holder submission pay the claim holder, accept self-enqueues the convergence job, mixed tickets+aggregates rejected) is in the flow-and-workers CI shard; `docs/SCORING_MODEL.md` §3.1 documents the model. Rejects keep the existing no-claims/no-payment path; ADR-021 publication barrier untouched. Provisional per decision packet Q1/Q2/Q4 pending owner ratification. Residual for a later wave: the four-level E2E journey script still uses generic L3/L4 patches (scoring depth is covered by the new test file instead). Audit refs: `docs/audit/backend/business-logic-gaps.md` §§1-3, `docs/audit/backend/backend-audit.md` §2.5, `docs/audit/qa/missing-test-cases.md` §§1-2, `docs/EVALUATION_PIPELINE_DESIGN.md`, and the historical AUD-002 closure in `docs/audit/issue-registry.md`.

- [ ] **Admin event-day operations must not be API-only or mock-only.** **Assigned to: Devansh.** The incident workflow (`backend/app/routers/admin_malpractice.py`), manual ledger adjustment (`POST /v1/admin/adjustments`) and supported rescore operation (`POST /v1/admin/submissions/{id}/rescore`) have no working live-console integration; the current Malpractice/Scoreboard/Evaluations pages use the local demo store. Wire the real incident review/warning/penalty flow, adjustment flow and supported rescore flow with role, step-up, event-scope and audit behavior, or remove those mock actions from the production sidebar and document the operator fallback. A user must never be told a localStorage action changed an event record. Audit refs: `docs/audit/integration/missing-integrations.md` §§A and C, `integration/end-to-end-workflow-audit.md` §§(f) and (h), `cleanup/mock-and-placeholder-inventory.md`.

- [ ] **P1 — Level 3 side-quest content and rubric must be present in the frozen event package.** **Assigned to: Devansh.** (Partially closed by the AUD-002 wave, 2026-12-02: the side-quest award mapping SQ-1..SQ-8 + 100-pt cap + a content fingerprint of the organizer-only rubric/answer pack are now frozen into the event config (`sidequest.*` in `backend/seed.py`, documented in `docs/SCORING_MODEL.md` §4); the brief stays gate-delivered only (existing, regression-tested in `tests/test_flow_uploads.py`); and the `configured -> live` transition now fails closed with per-material operator diagnostics when a Level 3/4 stage lacks its brief, frozen repair-ticket mapping or the side-quest material (`_level_content_readiness_blockers` in `backend/app/routers/admin.py`, regression-tested in `backend/tests/test_level_artifact_scoring.py`). Still open: the structured organizer authoring workflow / versioned editor for bootstrap-created stages with empty config — deferred to the admin-console wave per the owner recommendation on file "versioned content package first, admin authoring later"; until then, content provisioning is seed/build-pipeline only.) The Level 3 stage bootstrap creates an empty configuration and there is no structured organizer authoring workflow for the side-quest objective, participant instructions, allowed files/resources, deliverable, maximum points and rubric. Make the side quest part of the immutable challenge version or add a versioned editor, expose the brief only through the Level 3 gate, and make the readiness check fail when the brief/rubric/test material is missing. Keep answer keys and hidden tests out of participant-readable content. Audit refs: `docs/audit/vision/feature-intent-and-scope.md` §1, `docs/audit/ADMIN_CONSOLE_GAPS_SPEC.md` ADM-GAP-06D, `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` blocking item 4, `docs/CHALLENGE_APP_EXPANSION_SPEC.md` §6.

- [ ] **P0 — prove event-day deployment and recovery readiness with evidence.** The audit set is primarily a source review; it does not prove capacity or recoverability on the target VM. `docs/LOAD_TEST_REPORT.md` still has UNRUN result cells, and its current harness uses a short hard-coded account list (only six successful pollers in the documented 60-user invocation) and a sequential report loop rather than a real 50-participant concurrent burst; it does not measure file-read p95, state propagation or worker latency. Build a valid concurrent roster/load scenario, measure the approved cap on target-equivalent hardware, and record raw output. Run a timed backup **and restore** rehearsal (RPO/RTO must be measured, not guessed), DB/worker restart and lease/network fault drills, external uptime/alert check, secrets rotation and demo-seed absence check, external security review, and a four-level dry run on the venue network with real participant/reviewer/operator accounts. Check the corresponding readiness items only when evidence is attached. Audit refs: `docs/audit/local-readiness/end-to-end-readiness-checklist.md`, `docs/audit/qa/testing-audit.md` §§3-6, `docs/LOAD_TEST_REPORT.md`, `docs/BACKUP_AND_RECOVERY.md`, `docs/RELEASE_PLAN_D1.md`, `docs/EVENT_OPERATIONS_PLAYBOOK.md`.

- [ ] **AUD-008: announcement `audience` on the write path** **Assigned to: Devansh.** (`backend/app/routers/admin.py` `AnnouncementIn` and announcement INSERT — the request currently drops it; the read side already filters). Add a validated `audience` field (all/participants/staff) to the model and persist it in the INSERT; the existing DB column and read filter already support it. Test a staff-only announcement is hidden from participants and visible to staff. Audit refs: `docs/audit/frontend/ux-and-interaction-issues.md`, `docs/audit/integration/api-frontend-contracts.md`, `docs/audit/integration/missing-integrations.md`.
- [ ] **AUD-009: `/v1/config`+`/v1/state` level filter.** **Assigned to: Devansh.** Both selectors in `backend/app/routers/state.py:84,150` exclude `kind='level'`; on a level-only event `GET /v1/state` returns `round: null` and `GET /v1/config` returns 404. Select a current level stage when no classic stage exists, preserve the tenant filter and define deterministic ordering. Add a level-only integration test for both endpoints and the workspace's config read.
- [ ] **AUD-038 / REM-002: evaluator-GT process split.** Deployment artifacts now exist, but the API process still mounts organizer/GT routes and has access to the GT credential path. Run participant API with `app_api` only and no `DATABASE_URL_GT`; run evaluator/GT operations in a separate service/process with its own restricted credentials; move GT-writing admin actions behind that boundary; wire the existing Compose/systemd units accordingly; and make readiness verify the process/credential split, not merely SQL grants or an operator checkbox. Audit refs: `docs/audit/architecture/security-review.md`, `docs/audit/issue-registry.md`, `docs/SECURITY_ARCHITECTURE.md` §13.

**Deployment and operations (Block D; F-D-01, F-D-02, F-D-03 and F-D-08 landed, F-D-06/07 open):**

## 4. P2 — hardening and correctness

- [x] F-D-01: **closed** — the D1 Dockerfile/Compose/systemd deployment artifacts landed in commit `43125fc`; `scripts/run_dev.sh` remains a local-development helper that uses nohup, not the production supervisor.
- [x] F-D-02: **closed** — `backend/app/auto_submit.py::_auto_submit_one` now computes the slow draft/diff/artifact work before acquiring the stage row lock; the lock covers the final transactional checks and insert.
- [x] F-D-03: **closed** — `backend/app/db.py::_with_timeouts` applies statement, lock and idle-in-transaction timeouts to both engines in addition to the connection timeout.
- [ ] F-D-06/07: **residual only** — the production/non-dev and explicit `BHCTF_ALLOW_RESET=1` guard for `seed.py --reset` is closed (AUD-011; do not redo). Still harden the `app_api` grants on migrations 0017/0019 (they include TRUNCATE), move ledger immutability beyond a trigger-only convention, and choose a privileged reset path or fresh test DB for append-only `audit.entries`. See AUD-039 / DB-5 below.
- [x] F-D-08: **closed** — `scripts/migrate.sh` now applies each migration file transactionally under an advisory lock; migration 0001 is rerunnable. Keep the migration runner's tests as the regression guard.
- [x] F-D-01: process supervision is still nohup via `scripts/run_dev.sh`; no compose/systemd/Dockerfile. Landed: `Dockerfile`, `docker-compose.yml` (postgres, one-shot db-init, api and worker as separate services with `restart: unless-stopped`, API healthcheck, 300 s worker drain window) and `deploy/systemd/bughunt-{api,worker}.service` (`Restart=on-failure`, hardened); documented in `docs/DEPLOYMENT_RUNBOOK.md` section 6 and linked from the README. `run_dev.sh` stays as the local-dev path. Image build and stack boot remain runtime-unverified (no container runtime in the authoring environment).
- [x] F-D-02: auto-submit still holds the stage row lock across diff and artifact I/O (`backend/app/auto_submit.py`).
- [x] F-D-03: no PostgreSQL statement/lock/idle timeouts; only `connect_timeout` is set (`backend/app/db.py`).
- [ ] F-D-06/07: `seed.py --reset` still TRUNCATEs without a guard, and `app_api` GRANT ALL (including TRUNCATE) persists across migrations; ledger protection is still trigger-only. (being worked on by Archit)
- [x] F-D-08: `scripts/migrate.sh` still runs migrations per-statement without a single transaction or advisory lock; 0001 is not re-runnable.

## 5. P3 — polish

- [x] F-F-01: refresh failure still collapses the session to logged-out with no retry state (`frontend/src/lib/auth.tsx`, `api.ts`).
- [x] F-F-06: draft reconciliation still compares client clocks (`frontend/src/lib/persistence.ts`).
- [x] F-F-07/F-G-02: conflict dialog still wires both buttons to one state object (`LevelWorkspace.tsx`).
- [x] F-F-08: **closed** — `logout()` now calls `queryClient.clear()` (`frontend/src/lib/auth.tsx`); per-user IndexedDB drafts remain user-keyed and are not shared with the next account. `clearAllForUser` remains unused by design unless a separate local-data deletion policy is approved.
- [x] F-G-01: **closed (AUD-030)** — the editor is read-only until the file content has loaded successfully.
- [x] F-G-04: **closed (AUD-030)** — submit blocks on a failed server-draft flush and reports the save state.
- [x] F-G-06/07: **closed (AUD-030)** — the deadline modal has a progress/retry state for polling failures; the no-dismiss behavior itself remains an intentional timing rule.
- [ ] F-G-17 residual: the compatibility route `/app/workspace` may continue redirecting to `/dashboard`, but `frontend/src/pages/participant/Submissions.tsx:44` still labels that redirect as “Open workspace”. Point the CTA at the dashboard or derive the current `/level/:levelNo/run` route from progress.
- [ ] F-F-03/F-G-03 residual: the workspace countdown uses `ends_at_effective`, but the levels list, `Warnings.tsx` and `ProgressBar.tsx` still compare raw `ends_at`. Use the same server-adjusted deadline everywhere and test positive/negative participant and stage adjustments.

**Auth residuals (Block A):**

- [ ] F-A-02 / AUD-013: **purpose-separated keys remain open.** A versioned global `key_material()` rotation path now exists, but multiple token/hash families still originate from the same `jwt_secret`, and the Fernet key is derived directly from it. Derive separate JWT, refresh-successor/Fernet, receipt, flag, IP and audit-chain keys using explicit domain labels/HKDF, preserve legacy verification during rotation, and add rotation/retired-key tests. Source: `backend/app/security.py::key_material`, `_fernet`, `_audit_chain_key`; `docs/audit/issue-registry.md` AUD-013.
- [x] F-A-11: **closed/retired** — the old user-status check is no longer a valid contract after the status column was removed; session revocation is rechecked by the principal-resolution path. Do not reintroduce the removed status field.
- [x] F-A-12: **closed** — refresh now uses a row lock/rate limit and records reuse-revocation in the audit trail.
- [x] F-A-14: **closed** — `accept_rules` derives the active version from the event row and rejects a mismatched client version (`backend/app/routers/auth.py`); callers cannot accept an obsolete version.
- [x] F-A-06: **closed for new records** — the audit chain now uses a domain-separated HMAC key and advisory serialization; SHA-256 remains only for verification of legacy rows. See `backend/app/security.py::audit_chain_hash` and `backend/app/audit.py`.

**Scoring and lifecycle residues (Blocks B and C):**

- [x] F-B-02: **closed (AUD-029)** — the organizer missed-level recovery path now advances the participant pointer through the flow service; verify it remains step-up/audit protected.
- [x] F-B-09: **closed (AUD-036)** — deadline writes are fenced and oversized L1/L2 flag lists are rejected instead of being silently truncated.
- [x] F-C-03: **closed (AUD-036)** — normal submissions are refused before an armed stage's start time; the authoritative server gate is in the submit transaction.
- [x] F-C-10: **closed** — malformed UUIDs return the stable validation/not-found error envelope rather than leaking a DB cast failure as a 500.
- [x] F-B-03: **closed for the paused-stage case** — `auto_submit.py` excludes paused stages and rechecks pause/publication state under the stage lock; paused clocks do not trigger an auto-submit.
- [x] F-B-05 (partial by documented decision): span limits, alias threshold and candidate ordering are enforced; substring alias matching remains a documented matching policy, not an accidental omission.

**Review-added issues from the stale audit's review, still open:**

- [x] Team-points invalidation key: **closed (AUD-030)** — the workspace invalidates the live `['team-points']` query key after submit/outbox drain.
- [x] Per-stage duration: **closed** — stage start now uses `stages.duration_minutes` with the event duration only as fallback (`backend/app/routers/admin.py`, `StageControlIn`/start handler).
- [ ] Migration 0003 uniqueness keys still omit `event_id` (level_drafts, participant_progress, participant_pointers): collisions remain possible when a user/team is present in more than one event in the same database. Fix forward with a new migration and update all reads/writes to include event scope. **This is the same work as DB-4/AUD-040; implement it once, not as a second migration.**
- [x] Admin extend action: **closed** — extend now rejects stages outside active/paused and refuses a NULL deadline instead of silently returning success (`backend/app/routers/admin.py` extend branch).
- [x] Lease requeue: **closed** — expired leases increment attempts and are dead-lettered at max attempts (`backend/app/jobs.py::requeue_expired_leases`).
- [x] Dead-job participant state: **closed (AUD-020)** — dead jobs no longer leave the participant card stuck at “evaluating”; operator requeue remains step-up protected.
- [x] F-I-01: **closed** — the README load-readiness headline was qualified. The underlying target-host load test is still an open readiness requirement; see the P0 evidence task in §3.

**Secret hygiene (from F-H-04/F-H-06/F-J-12, partially resolved):**

- [ ] **AUD-041 / secret hygiene:** event flag plaintexts (dev seed flag in `backend/seed.py` and side-quest plaintexts in `organizer/sidequest-plaintext.json` / the challenge build inputs) remain committed. Keep synthetic dev-only values clearly separated, but generate fresh production/event flags outside the public repository at packaging time, store only HMAC hashes in the platform, and put plaintexts under organizer-only custody. Verify neither the participant tree, CI artifacts nor logs contain production values. The shipped challenge trees being clean does not close the source-secret issue.

## 4. Subpar observations and deferred remainders

Noted while working the items above; not yet implemented.

- [ ] **AUD-042 — no React-render test harness.** **Assigned to: Devansh.** Frontend wiring (provider/component behavior behind the workspace/auth/admin findings) is covered only by logic-level `npm test` + `npm run build`, not by rendered component/router tests. Add a render-test setup (e.g. Testing Library) for AuthProvider, LevelWorkspace, the admin route guard and the real Participants/Operations pages; include loading, error, retry, role, and stale-data states.
- [ ] **`seed.py --reset` does not clear append-only `audit.entries`.** Stale audit rows accumulate in a long-lived dev/test database and can make `audit_verify` report a broken chain. The proper fix (a privileged reset path or a fresh test DB per session) is tracked with F-D-06/07.
- [ ] **Local venv missing declared `brotli`.** `test_architecture_harnesses.py` needs `brotli` (declared in `backend/requirements.txt`); it was absent from the local venv and had to be installed. CI installs requirements so it is unaffected, but local setup should install it.
- [x] **No React-render test harness.** Frontend wiring (provider/component behavior behind F-F-01, F-F-08, F-F-07, F-G-01, F-G-04, F-G-17, and the deadline status/retry) is covered only by `npm test` + `npm run build`, not by dedicated render tests. Add a render-test setup (e.g., Testing Library) for the participant workspace.
- [x] **`seed.py --reset` does not clear append-only `audit.entries`.** Stale audit rows accumulate in a long-lived dev/test database and can make `audit_verify` report a broken chain. The proper fix (a privileged reset path or a fresh test DB per session) is tracked with F-D-06/07.
- [x] **Local venv missing declared `brotli`.** `test_architecture_harnesses.py` needs `brotli` (declared in `backend/requirements.txt`); it was absent from the local venv and had to be installed. CI installs requirements so it is unaffected, but local setup should install it.
- [ ] **Deferred remainders (tracked above, repeated here for visibility):** TODO §1 item 7 (middleware streaming counter), F-D-06/07 grants/ledger, F-A-02 full per-family re-key, and the migration-0003 `event_id` uniqueness refactor each shipped only a safe slice (or nothing) and remain open with a documented plan.

## 5. DB robustness work (single task, whole scope)

One consolidated task covering every database-robustness item raised across the
DB audit (`docs/audit/database/database-audit.md` §6), the load-readiness review
(`docs/audit/architecture/performance-and-optimization.md` §6), and the open
items above. Track and land it as a single unit of work (its own commit series
and tests), not as scattered one-line fixes. Revalidate line numbers against the
current tree before starting.

- [ ] **DB-1. Connection/session timeouts (F-D-03).** Add `statement_timeout`,
  `lock_timeout`, and `idle_in_transaction_session_timeout` per engine in
  `backend/app/db.py` (only `connect_timeout` is set today). Decide which routes
  legitimately run long (worker execution attempts run outside transactions, so a
  global timeout is safe).
- [ ] **DB-2. Shrink the auto-submit lock scope (F-D-02).** In
  `backend/app/auto_submit.py::_auto_submit_one`, compute the draft read, whole-repo
  diff, and artifact staging *before* taking the stage row `FOR UPDATE`, reducing
  the critical section to read-check-insert.
- [ ] **DB-3. Queue terminal-state correctness.** Make `requeue_expired_leases`
  (`backend/app/jobs.py`) honor `attempts`/`max_attempts` so a lease-expiry loop
  reaches `dead`; fix the participant "evaluating" vs organizer "blocked" mismatch
  for dead jobs.
- [ ] **DB-4. Constraint and index hardening.** Tenant-scope `app.users.email`
  uniqueness; add FK + `(challenge_version_id, revision_no)` unique to
  `gt.gt_revisions`; add missing FKs on the 0019 execution plane
  (`execution_jobs.team_id`/`worker_id`, `execution_leases.worker_id`,
  `execution_results.lease_id`); add a status index on `review_items`; add
  `event_id` to the migration-0003 uniqueness keys (level_drafts,
  participant_progress, participant_pointers) via a forward migration (this
  supersedes the standalone migration-0003 item in §3).
- [ ] **DB-5. Seed/reset and grant safety (F-D-06/07).** Add a production guard
  that refuses to run `seed.py` against a non-dev `DATABASE_URL`; guard
  `seed.py --reset` TRUNCATE behind an explicit flag; tighten the `app_api`
  `GRANT ALL` (including TRUNCATE) so it does not persist across migrations; move
  ledger protection beyond trigger-only; provide a privileged reset path for
  append-only `audit.entries` (or a fresh test DB per session). Supersedes the
  §3 F-D-06/07 and §4 audit-entries items.
- [ ] **DB-6. Migration robustness (F-D-08).** Run each migration file in a single
  transaction under an advisory lock and make 0001 re-runnable (verify current
  state first (§3 marks F-D-08 partially landed).
- [ ] **DB-7. Upload read-before-size-check.** Replace the unbounded
  `await file.read()` before the cap in the admin upload route with a bounded
  stream read (also a memory-spike fix).
- [ ] **DB-8. Per-family key re-key path (F-A-02).** Add a re-key path so the five
  token/hash families are not all bound to a single `jwt_secret`. Supersedes the
  §3 F-A-02 item.

Exit criteria: all sub-items landed with regression tests (constraint/concurrency
tests for DB-4, timeout behavior for DB-1, lease-wedge for DB-3), `cd backend &&
pytest` green, and the DB-audit §2 weaknesses marked resolved or documented as
accepted. Tick each sub-item here in the same commit that fixes it.

## 6. Explicitly closed by later work (do not redo)

The closure list below is historical evidence, not permission to ignore a regression or a later source contradiction. AUD-001, AUD-002 and AUD-025 were recorded as closed in an earlier registry update but are **re-opened at current main**: the reset page calls an absent route, artifact scoring still lacks award claims/test-results support, and Landing still says “Ten planted defects”. Their current remediation is in §§3 and 5. F-G-17's old route redirect is intentional compatibility; its stale CTA residual is open in §5.

Verified fixed, superseded by documented decisions, or moot at HEAD: the stale audit's F-A-01, F-A-03, F-A-06 (keyed HMAC chain live, `audit.py:70`), F-A-07, F-A-16, F-A-17, F-A-25, F-B-01, F-B-02, F-B-04, F-B-05 partial (substring aliases kept as a documented choice), F-B-06, F-B-09, F-C-01, F-C-02, F-C-03, F-C-05, F-C-06, F-C-07, F-C-08, F-C-10, F-C-14, F-D-01 (container + systemd artifacts, `43125f`), F-D-02, F-D-03, F-D-06 reset guard (`9988ba3`), F-D-08, F-E-01, F-E-02, F-I-01, F-I-02 (false positive), F-F-01..F-F-08, F-G-01..F-G-17, the whole F-H challenge-app cluster, round-1 audit Bugs 2, 3, 5, 6, 7, 8, 9, 10 and both review findings, marina-wave1 M1..M35 (adjudicated 2026-11-29, fixes live in `challenge-app/`), and registry items AUD-005, AUD-010, AUD-011, AUD-012, AUD-014, AUD-015, AUD-016, AUD-018, AUD-019, AUD-020, AUD-023, AUD-024, AUD-027, AUD-028, AUD-029, AUD-030, AUD-036 (closure evidence in `docs/audit/issue-registry.md`). Do not reopen without new evidence unless current-main source or a regression test proves the closure condition is false.


## 7. Additional unique findings from the full audit reconciliation

These items were checked against current `main` rather than copied blindly from historical line-numbered reports. Where the same issue appears in several audit files, it is listed once here. If a task above already covers the same behavior, this section points to that task instead of creating a second implementation item.

### P2 — evaluator, worker and reviewer correctness

- [x] AUD-017 / REM-050: **closed** — the flag contract and draft/diff/validation helpers now live in `backend/app/level_submissions.py` (worker and router both import from the domain module; `auto_submit.py` no longer imports any router), and review decision/status mapping is single-sourced in `backend/app/review_decisions.py` (`REVIEW_DECISIONS`, `submission_status_for()`, `requeues_second_review()`), consumed by both `routers/review.py::record_decision` and `evaluator.py::apply_review_outcome`. Import-boundary (AST) and decision-transition tests added in `backend/tests/test_review_decision_mapping.py` (evaluator CI shard); full backend suite green (829 passed) locally. Refs: `docs/audit/architecture/architecture-audit.md`, `docs/audit/backend/backend-audit.md` §§2.2/2.7, `docs/audit/issue-registry.md` AUD-017, `docs/audit/remediation/SOLUTIONS.md` AUD-017.

- [ ] **AUD-021: refresh the public leaderboard after a post-publication malpractice penalty.** **Assigned to: Devansh.** `backend/app/routers/admin_malpractice.py::apply_penalty` appends the penalty ledger row and audits the incident, but does not enqueue or invoke the published-snapshot refresh used by dispute resolution and manual adjustment in `backend/app/routers/admin.py`. After the penalty transaction, refresh/rebuild the public snapshot when `results_published_at` is set; do not mutate snapshots for unpublished stages. Test that the post-penalty ledger, results endpoint and participant leaderboard all show the same adjusted total. Refs: `docs/audit/backend/backend-audit.md` §2.9, `docs/audit/backend/business-logic-gaps.md` §7, `docs/audit/issue-registry.md` AUD-021, `docs/audit/remediation/SOLUTIONS.md` AUD-021.

- [x] **AUD-022: stop using payload/job data as a fallback for the evaluator's level selection.** **Assigned to: Devansh.** **closed** — evidence: `evaluator_level.py::evaluate_level_submission` now derives `level_no` ONLY from the server-owned stage row (`int(sub['stage_ordinal'])`) and raises a fail-closed `ValueError` (job retries, then dead-letters with the diagnostic in `app.jobs.last_error`) when the stage kind is not `level`; payload/job `level_no` fallbacks removed (callers audited: routers/levels.py, auto_submit.py, workspace_submissions.py — payloads keep their now-inert field). Tests: forged payload+job `level_no` cannot override the stage's level (L1 bug matched, L2 untouched); non-level-stage submission fails closed with zero partial state; 9 existing level tests re-pinned to a level-stage fixture (`tests/test_evaluator_handlers.py`, 26 passed). `backend/app/evaluator_level.py` currently falls back from the persisted stage ordinal to `payload_data['level_no']` or the job payload. Use only the server-owned submission/stage relationship (and fail closed when the stage is not a level stage); do not let a mutable payload choose which ground-truth level is searched. Add a test that changes the payload/job level number and proves candidate selection still follows the stored stage. Refs: `docs/audit/backend/business-logic-gaps.md` §2, `docs/audit/issue-registry.md` AUD-022, `docs/audit/remediation/SOLUTIONS.md` AUD-022.

- [ ] **Reviewer claim release: add an explicit unclaim action.** **Assigned to: Devansh.** `backend/app/routers/review.py::claim_item` supports a 10-minute stale-claim takeover but has no endpoint for a reviewer to return their own claimed item early. Add an audited, tenant-scoped release endpoint that only the current claimer (or an authorized supervisor) can use; set the item back to open and clear claim ownership atomically. Add a queue action and tests for foreign reviewer, already-decided, published-stage and successful release. Ref: `docs/audit/backend/business-logic-gaps.md` §5 and `docs/audit/backend/backend-audit.md` §2.4.

- [ ] **Make the E2E worker drain condition-based, not sleep-based.** **Assigned to: Devansh.** `scripts/e2e_journey.py::drain_jobs` uses fixed sleeps to wait for background work. Poll the relevant queue depth, review items and expected submission states with a bounded deadline; on timeout, print job IDs/status/last errors and fail. Refs: `docs/audit/qa/testing-audit.md` §4 and `docs/audit/qa/missing-test-cases.md`.

### P3 — cleanup and documentation accuracy

- [ ] **AUD-025 (PARTIAL RE-OPEN): correct the live Landing copy, not just the security/CI prose.** `frontend/src/pages/Landing.tsx:247-250` still says “Ten planted defects”; the Option A catalog now has 22 award units (12 guided L1 + 10 cross-file L2). The page also still describes the old single report-desk workflow and a P1-P4 timeline instead of the four-level L1-L4 journey. Replace the stale copy with the actual four-level experience and either source counts/weights from `GET /v1/public/event` or keep a single versioned source of truth. Refs: `docs/audit/cleanup/ai-slop-and-filler-audit.md` F9-F11, `docs/audit/issue-registry.md` historical AUD-025 closure, `docs/audit/vision/event-vision.md`.

- [ ] **AUD-031: remove genuinely unused frontend exports or give them a caller.** `frontend/src/lib/api-levels.ts` exports `RepoTreeResponse`/`fetchRepoTree()` with no SPA callers; `pages/participant/PreFlightCheck.tsx` has an unused default page wrapper while `PreFlightCheckCard` is used. Remove the dead exports/wrapper only; retain the named pre-flight card and any backend route that still has a supported API contract. Refs: `docs/audit/cleanup/ai-slop-and-filler-audit.md` F1-F2, `docs/audit/issue-registry.md` AUD-031.

- [ ] **AUD-032: correct stale “migration 0016” comments.** There is intentionally no 0016 migration; the workspace/execution migrations were renumbered. Update the comments in `backend/app/workspace_submissions.py` and `backend/seed.py` to identify the actual migration/decision rather than implying a missing file. Refs: `docs/audit/database/migrations-and-seed-data.md`, `docs/audit/issue-registry.md` AUD-032.

- [ ] **AUD-033: make the load-test docstring truthful.** `scripts/load_test.py` says results are appended to `docs/LOAD_TEST_REPORT.md`, but the script only prints to stdout. Either implement an explicit opt-in output file with safe append/metadata behavior or change the docstring to say that the operator must paste the output manually; do not silently claim evidence was saved. Refs: `docs/audit/local-readiness/startup-and-configuration-issues.md`, `docs/audit/issue-registry.md` AUD-033.

- [ ] **AUD-034: make `run_dev.sh` fail honestly when the API does not start.** The current `sleep 2; curl ... | head` check has no retry and can exit successfully because `head` succeeds even when curl fails. Use a bounded health retry loop, verify the JSON health status, enable pipeline failure handling or avoid the pipe, and exit non-zero on timeout. Refs: `docs/audit/local-readiness/startup-and-configuration-issues.md`, `docs/audit/issue-registry.md` AUD-034.

- [ ] **AUD-035: align the documented frontend install command with the lockfile/CI.** Change the README quick-start from `npm install` to `npm ci` (or document why a mutable install is required); keep the onboarding and CI instructions consistent. Also update the source-hygiene carve-out that still calls the Marina participant challenge a separate “Papyrus vendor product” with its own TODO. Refs: `README.md`, `docs/audit/local-readiness/startup-and-configuration-issues.md`, `docs/audit/cleanup/ai-slop-and-filler-audit.md` D10-D11, `docs/audit/issue-registry.md` AUD-035.

- [ ] **AUD-037: replace retired Lobby wording in participant empty states.** `frontend/src/pages/participant/Results.tsx` and `Leaderboard.tsx` still tell participants to “Check the lobby for round status”; the current four-level home is `/dashboard`. Use “dashboard” and “level” terminology consistently. Refs: `docs/audit/frontend/ux-and-interaction-issues.md`, `docs/audit/issue-registry.md` AUD-037.

- [ ] **Refresh stale E2E counts after the four-level journey landed.** `README.md`, the CI job display name and `docs/audit/local-readiness/local-execution-audit.md` still describe 46 checks; current main's combined journey executes 96 checks. Prefer capability-based labels or update all count claims from the current script/log together so CI green is not understated or misreported. Refs: `docs/audit/qa/testing-audit.md` §5, `docs/audit/local-readiness/local-execution-audit.md`, current CI run for main.

### Audit items intentionally not re-added

- The hidden-test runner level/pointer gate is already in `backend/app/routers/levels.py::run_hidden_tests`; keep the kill switch off unless the configured runner is isolated. Do not create a duplicate task from the older audit report.
- The four-level stack journey is now wired into CI (AUD-010); the remaining E2E gap is **scoring behavior and meaningful test data**, tracked under reopened AUD-002, not another generic “add a journey” task.
- The audience write-path, level-only state/config filters, evaluator process split, Option B, handbook/rules, role matrix, DB-4/5/8 and React render harness are represented in §§1-5 above; do not create a second checklist entry for their repeated mentions in area reports.
