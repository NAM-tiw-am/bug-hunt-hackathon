# TODO

**Status:** open work list, current as of 2026-12-02 at `43125fc` (`main`). Derived from the second review of `docs/audit/codebase-f9f0769f/audit/CODEBASE_AUDIT_REPORT.md` (section D and E) and from the re-verification sweep of the stale `sha-f96eb5ca` audit. Check items off here in the same commit that fixes them; when you add new audit findings, append them here so agents find the live list without reading the full audits. Sections 1-3 have been worked through; the remaining `[ ]` items are intentionally deferred (each with a plan in the commit history) or blocked on a real deploy. Section 5 is the consolidated DB robustness task (whole scope, tracked as one unit).

The REM register in `docs/remediation/README.md` (with `scripts/findings/REM-*.json`) remains the register of record for REM-numbered items; this file only tracks what is actionable now.

## 1. Quick fixes from the second review of the codebase audit (untracked, small, real)

- [x] **Health detail endpoint cache header (audit Bug 8).** The middleware marks every `/health` response `Cache-Control: public, max-age=10`, including the staff-only `?detail=full` responses with job counts and lease owners (`backend/app/main.py`, the `/health` branch of the response-header block). Fix: apply the public directive only when `detail != "full"`; let the detailed branch keep `private, no-store`. Add a test.
- [x] **Stale security-architecture claims (audit Bug 9).** `docs/SECURITY_ARCHITECTURE.md` section 1 still states Argon2 `time_cost=2, memory_cost=19456, parallelism=1` (actual defaults in `backend/app/config.py`: 3 / 65536 / 2), and section 11 still says no automated dependency scanning is configured while CI runs `pip-audit` and `npm audit`. Update both sentences to current reality and cite the CI jobs.
- [x] **Coverage threshold mismatch (audit Bug 10).** `docs/TESTING_STRATEGY.md` and `docs/CI_CD_PIPELINE.md` now describe the gate the workflow actually enforces: `coverage report --fail-under=80` on the combined data from the eight backend test shards. The optional raise above 80 stays open and needs a verified combined-coverage run first.
- [x] **Per-level gate on the hidden-test route (review finding 2).** `POST /levels/{level_no}/tests/run` now runs `flow.require_gate` (stage window, repo lock, team progression) plus the level-pointer check before invoking the runner, mirroring the level-content routes; covered by `tests/test_hidden_test_route.py` and wired into the participant CI shard.
- [x] **Access token persisted in localStorage (audit Bug 2).** The rotated access token never touches storage: cross-tab coordination uses a tokenless `BroadcastChannel('auth:broadcast')` signal ("rotated" / "revoked"), and a receiving tab refreshes its own token from the shared HttpOnly cookie. `docs/SECURITY_ARCHITECTURE.md` token-storage sentence corrected in the same commit.
- [x] **Implement or delete the promised Argon2 semaphore (audit Bug 3).** A process-global bounded semaphore (`_argon2_slots`, sized by the new `argon2_max_concurrent` setting, default 4) now wraps `hash_password` and `verify_password` in `backend/app/security.py`, covering login, first-password capture, step-up and admin resets in one bound; covered by `tests/test_argon2_bound.py` and wired into the auth CI shard.
- [x] **Streaming request-size cap (review finding 1).** `BodyLimitMiddleware` (pure ASGI, registered innermost) streams every request body through a byte counter and answers `413 SUBMISSION_INVALID` once the route-aware cap is exceeded, chunked or not; the admin challenge-file route gets a dedicated transport cap. Covered by `tests/test_body_size_limit.py`.
- [x] **CI shard doc nit (residue of audit Bug 6).** The Bug 6 fix (`db15d6e`) landed, but `test_malpractice.py` and `test_virtual_paths.py` now run in two shards each, so the "exactly once" wording in `docs/CI_CD_PIPELINE.md` is inaccurate. Reworded to "at least once" with the duplicate-shard note.

## 2. Scheduled work (larger, tracked)

- [ ] **Evaluator process split (audit Bug 1, REM-002 open blocker).** Stop running the GT credential in the participant API process: separate evaluator/GT process, deployment wiring, and a readiness-checklist item that enforces the split (current checklist only covers the DB-role grant, `backend/seed.py` readiness items).
- [x] **Artifact quota and lifecycle (audit Bug 5, REM-045).** Per-team quota at stage time, cleanup job for `staged` artifacts past their level window, and the staged-artifact status/delete surface named as follow-up in `backend/app/routers/levels.py` above `POST /uploads`.
- [x] **Four-level stack-level E2E journey (audit Bug 7, KNOWN_GAPS item 12).** Extend `scripts/e2e_journey.py` (or add a journey) covering repo lock, level gates, artifacts, submissions, publication and the four-level frontend against a running stack.

## 3. Still-open items carried from the stale sha-f96eb5ca audit

Re-verified against `d81d725` on 2026-12-01. Of the 75 claim groups verified from that audit and its review: 25 fixed at HEAD, 10 moot (the planted-defect challenge app was replaced by the clean Marina tree), 1 was a false positive (F-I-02), 2 became documented intended decisions, 8 partially fixed, 29 still present. The still-present list below is what remains of that audit's work; group order is roughly by risk.

**Deployment and operations (Block D, nothing landed yet):**

- [ ] F-D-01: process supervision is still nohup via `scripts/run_dev.sh`; no compose/systemd/Dockerfile. (being worked on by Archit)
- [x] F-D-02: auto-submit still holds the stage row lock across diff and artifact I/O (`backend/app/auto_submit.py`).
- [x] F-D-03: no PostgreSQL statement/lock/idle timeouts; only `connect_timeout` is set (`backend/app/db.py`).
- [ ] F-D-06/07: `seed.py --reset` still TRUNCATEs without a guard, and `app_api` GRANT ALL (including TRUNCATE) persists across migrations; ledger protection is still trigger-only. (being worked on by Archit)
- [x] F-D-08: `scripts/migrate.sh` still runs migrations per-statement without a single transaction or advisory lock; 0001 is not re-runnable.

**Frontend state and UX (Blocks F and G):**

- [x] F-F-01: refresh failure still collapses the session to logged-out with no retry state (`frontend/src/lib/auth.tsx`, `api.ts`).
- [x] F-F-06: draft reconciliation still compares client clocks (`frontend/src/lib/persistence.ts`).
- [x] F-F-07/F-G-02: conflict dialog still wires both buttons to one state object (`LevelWorkspace.tsx`).
- [x] F-F-08: `queryClient.clear` is still never called on logout; `clearAllForUser` has zero callers.
- [x] F-G-01: editor still accepts keystrokes while the file fetch is pending or failed.
- [x] F-G-04: submit still does not check the flush/save outcome before proceeding.
- [x] F-G-06/07: deadline modal still has no status/retry state on poll failure, and its copy still asserts auto-submission no code path confirms (modal itself is intended).
- [x] F-G-17: `/app/workspace` route still dead-ends at a dashboard redirect.
- [x] F-F-03/F-G-03 (partial): workspace views use `ends_at_effective` now, but the levels list, warnings and progress bar still compare raw `ends_at`, so adjusted schedules warn early.

**Auth residuals (Block A):**

- [x] F-A-02: the five token/hash families (plus JWT signing) now derive per-family, domain-separated keys through `security.key_material(family, version)` with per-family versions; version 0 stays byte-compatible and every verification path accepts retired keys (`backend/app/security.py`). Fixed with DB-8.
- [x] F-A-11: refresh grace path re-select still omits the user status gate.
- [x] F-A-12: refresh still has no row lock or rate limit, and reuse-revocation still writes no audit row.
- [x] F-A-14: the rules version accepted from the client at rules-accept is still unclamped.
- [x] F-A-06 (partial): audit chain now takes an advisory lock, but the chain hash is still plain unkeyed SHA-256.

**Scoring and lifecycle residues (Blocks B and C):**

- [x] F-B-02: a `missed` stage still has no recovery endpoint (mark done, move pointer, reopen gate).
- [x] F-B-09: level drafts are still writable after the deadline and over-12 flag lists are still truncated silently.
- [x] F-C-03: submissions are still accepted while a stage is `armed` before its start time (mitigated only by the content gate).
- [x] F-C-10: malformed UUIDs still return a clean 500 envelope instead of 404/400.
- [x] F-B-03 (partial): auto-submit now re-checks status in-lock and honors early ends, but the scan still serves `paused` stages; confirm intended policy or fix.
- [x] F-B-05 (partial): matching now caps span, requires aliases for auto-full and sorts candidates, but substring aliases remain.

**Review-added issues from the stale audit's review, still open:**

- [x] `['team-score']` invalidation key mismatch in `frontend/src/pages/participant/LevelWorkspace.tsx` (the query key is `['team-points']`); post-submit points refresh stays dead until the 5-second poll.
- [x] Stage start still derives `ends_at` from the event-level `duration_minutes` instead of a per-stage duration (`backend/app/routers/admin.py` start-stage handler).
- [ ] Migration 0003 uniqueness keys still omit `event_id` (level_drafts, participant_progress, participant_pointers): collides when a second event is created in the same database. Fix forward with a new migration. (being worked on by Archit)
- [x] Admin extend action still has no status gate and silently no-ops (returns ok) when `ends_at` IS NULL.
- [x] Lease requeue still ignores attempts/max_attempts (`backend/app/jobs.py`): a job that kills the worker or outlives the lease is re-claimed forever.
- [x] Dead jobs now have an operator requeue endpoint (step-up protected), but `evaluation_status` still counts dead jobs as "evaluating" on the participant card.
- [x] F-I-01: the README headline still overclaims load readiness while `docs/LOAD_TEST_REPORT.md` is marked unrun; reword the headline.

**Secret hygiene (from F-H-04/F-H-06/F-J-12, partially resolved):**

- [ ] Event flag plaintexts (the dev seed flag in `backend/seed.py` and the sidequest plaintexts in `scripts/build_marina_challenge.py`) are still committed; regenerate all flags at packaging time for the real event and keep the event flags out of the repo. The shipped challenge trees are clean at HEAD. (being worked on by Archit)

## 4. Subpar observations and deferred remainders

Noted while working the items above; not yet implemented.

- [ ] **No React-render test harness.** Frontend wiring (provider/component behavior behind F-F-01, F-F-08, F-F-07, F-G-01, F-G-04, F-G-17, and the deadline status/retry) is covered only by `npm test` + `npm run build`, not by dedicated render tests. Add a render-test setup (e.g., Testing Library) for the participant workspace.
- [ ] **`seed.py --reset` does not clear append-only `audit.entries`.** Stale audit rows accumulate in a long-lived dev/test database and can make `audit_verify` report a broken chain. The proper fix (a privileged reset path or a fresh test DB per session) is tracked with F-D-06/07.
- [ ] **Local venv missing declared `brotli`.** `test_architecture_harnesses.py` needs `brotli` (declared in `backend/requirements.txt`); it was absent from the local venv and had to be installed. CI installs requirements so it is unaffected, but local setup should install it.
- [ ] **Deferred remainders (tracked above, repeated here for visibility):** TODO §1 item 7 (middleware streaming counter), F-D-06/07 grants/ledger, and the migration-0003 `event_id` uniqueness refactor each shipped only a safe slice (or nothing) and remain open with a documented plan. (F-A-02 per-family re-key was completed on 2026-12-02 and removed from this list.)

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
  state first — §3 marks F-D-08 partially landed).
- [ ] **DB-7. Upload read-before-size-check.** Replace the unbounded
  `await file.read()` before the cap in the admin upload route with a bounded
  stream read (also a memory-spike fix).
- [x] **DB-8. Per-family key re-key path (F-A-02).** Landed: each keyed family (jwt
  signing, session-lease JWTs, successor encryption, receipts, flag hashes, IP
  hashes, audit chain, execution receipts) derives HKDF-SHA256 key material with
  the family label and version in the HKDF info through
  `security.key_material(family, version)`; per-family version settings in
  `config.py` (default `None` inherits `security_key_version`), v0 stays
  byte-compatible, and every verification path (flag candidates, audit-chain
  link candidates, JWT decode, successor decrypt, receipt verify) accepts the
  current and retired keys. Covered by `backend/tests/test_per_family_rekey.py`.
  Supersedes the §3 F-A-02 item.

Exit criteria: all sub-items landed with regression tests (constraint/concurrency
tests for DB-4, timeout behavior for DB-1, lease-wedge for DB-3), `cd backend &&
pytest` green, and the DB-audit §2 weaknesses marked resolved or documented as
accepted. Tick each sub-item here in the same commit that fixes it.

## 6. Explicitly closed by later work (do not redo)

For orientation: the stale audit's F-B-01, F-B-04, F-B-06, F-C-01, F-C-02, F-C-05, F-C-06, F-C-07, F-C-14, F-A-01 (disqualified resurrection, status column removed in migration 0007), F-A-03, F-A-07, F-A-16, F-A-17, F-A-25, F-C-08, F-D-14, F-E-01, F-E-02, F-E-01/F-I-04 test-count chaos, F-F-02, F-G-05, F-G-08, F-G-15, F-I-18, F-J-01, F-J-04, the whole F-H challenge-app cluster, and the newer audit's Bug 6 are verified fixed, superseded by documented decisions, or moot at HEAD. Do not reopen them without new evidence.
