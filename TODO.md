# TODO

**Status:** open work list, current as of 2026-12-02 after merging upstream `main` through `32cc1bc` (fork rewrite base `238450f`). This pass removed every completed item — landing evidence lives in `docs/audit/issue-registry.md`'s closure table and the commit history — plus the local-environment-only note and the superseded audit trees (`docs/audit/codebase-f9f0769f/`, `sha-f96eb5ca/`, `marina-wave1/`; their unique still-open claims were adopted into the registry as AUD-038..042). Check items off here in the same commit that fixes them; append new audit findings here. Upstream's 2026-12-02 TODO additions (subpar observations §4 and the DB-robustness plan DB-1..DB-8) were adjudicated on merge: DB-1/2/3/6/7 verified already fixed at HEAD, DB-5 and DB-8 map to AUD-039 and AUD-013, and the genuinely-open DB-4 remainder is appended to §4 below.

The REM register in `docs/remediation/README.md` (with `scripts/findings/REM-*.json`) remains the register of record for REM-numbered items.

## 1. P0 — the admin console's second face

- [ ] **AUD-003: route the real Participants page and gate the mock twin.** `App.tsx:183` still serves the placeholder twin; the API-backed `Participants.tsx` has zero importers; the six mock surfaces read the localStorage store with no DEV gate (`admin/store.tsx:142,167`).
- [ ] **AUD-004: wire the four-level bootstrap family into the admin UI** (`admin_levels.py:40,133,235` — still zero frontend callers, re-verified 2026-12-02).

## 2. Owner-approved decision work (answers in commit `238450f`; distilled in `docs/audit/discovery/confirmed-decisions.md`)

- [ ] **AUD-006 / DEC-2 (denied — both options are core to the event): build real Option B content** — plant defects + GT + hidden tests for the Marina clean tree, certify A/B parity, keep the unscoreable-option lock guard until B is scoreable.
- [ ] **AUD-007 / DEC-3 (approved): rewrite handbook + rules to the four-level flow**, delete the leaked worked example, and keep `/rules` and the handbook in lockstep (fold in the DEC-7 missed-level recovery sentence).
- [ ] **DEC-6 (approved, with the owner's requirement that role abilities/limits be easy to change in code via a YAML or JSON file): make the role matrix data-driven**, then scope review claim/decide to reviewers (organizer/admin monitor-only) and add the organizer-403 test.

## 3. P1 — event-day essentials

- [ ] **AUD-008: announcement `audience` on the write path** (`admin.py:2273-2281` — the INSERT drops it; the read side already filters).
- [ ] **AUD-009: `/v1/config`+`/v1/state` level filter** — include level stages (preference order) so level-only events do not 404 (`state.py:84,150`).
- [ ] **AUD-038 / REM-002: evaluator-GT process split** — wire the separate privileged runtime into the new `Dockerfile`/`docker-compose.yml`/`deploy/systemd/` artifacts and extend the readiness checklist beyond the DB grant.

**Deployment and operations (Block D; F-D-01, F-D-02, F-D-03 and F-D-08 landed, F-D-06/07 open):**

## 4. P2 — hardening and correctness

- [x] F-D-01: process supervision is still nohup via `scripts/run_dev.sh`; no compose/systemd/Dockerfile. Landed: `Dockerfile`, `docker-compose.yml` (postgres, one-shot db-init, api and worker as separate services with `restart: unless-stopped`, API healthcheck, 300 s worker drain window) and `deploy/systemd/bughunt-{api,worker}.service` (`Restart=on-failure`, hardened); documented in `docs/DEPLOYMENT_RUNBOOK.md` section 6 and linked from the README. `run_dev.sh` stays as the local-dev path. Image build and stack boot remain runtime-unverified (no container runtime in the authoring environment).
- [x] F-D-02: auto-submit still holds the stage row lock across diff and artifact I/O (`backend/app/auto_submit.py`).
- [x] F-D-03: no PostgreSQL statement/lock/idle timeouts; only `connect_timeout` is set (`backend/app/db.py`).
- [ ] F-D-06/07: `seed.py --reset` still TRUNCATEs without a guard, and `app_api` GRANT ALL (including TRUNCATE) persists across migrations; ledger protection is still trigger-only. (being worked on by Archit)
- [x] F-D-08: `scripts/migrate.sh` still runs migrations per-statement without a single transaction or advisory lock; 0001 is not re-runnable.

## 5. P3 — polish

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

- [ ] F-A-02: all five token/hash families still derive from `jwt_secret` with no re-key path (`backend/app/security.py`). (being worked on by Archit)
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

Verified fixed, superseded by documented decisions, or moot at HEAD: the stale audit's F-A-01, F-A-03, F-A-06 (keyed HMAC chain live, `audit.py:70`), F-A-07, F-A-16, F-A-17, F-A-25, F-B-01, F-B-02, F-B-04, F-B-05 partial (substring aliases kept as a documented choice), F-B-06, F-B-09, F-C-01, F-C-02, F-C-03, F-C-05, F-C-06, F-C-07, F-C-08, F-C-10, F-C-14, F-D-01 (container + systemd artifacts, `43125f`), F-D-02, F-D-03, F-D-06 reset guard (`9988ba3`), F-D-08, F-E-01, F-E-02, F-I-01, F-I-02 (false positive), F-F-01..F-F-08, F-G-01..F-G-17, the whole F-H challenge-app cluster, round-1 audit Bugs 2, 3, 5, 6, 7, 8, 9, 10 and both review findings, marina-wave1 M1..M35 (adjudicated 2026-11-29, fixes live in `challenge-app/`), and registry items AUD-001, AUD-002, AUD-005, AUD-010, AUD-011, AUD-012, AUD-014, AUD-015, AUD-016, AUD-018, AUD-019, AUD-020, AUD-023, AUD-024, AUD-025, AUD-027, AUD-028, AUD-029, AUD-030, AUD-036 (closure evidence in `docs/audit/issue-registry.md`). Do not reopen without new evidence.
