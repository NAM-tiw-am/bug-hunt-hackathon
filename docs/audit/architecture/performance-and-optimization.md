# Performance and Optimization Review (Agent 9)

Audit date: 2026-12-01. Scope: load-readiness of the implementation versus the claims in `docs/PERFORMANCE_AND_CAPACITY.md`, and verification of the four named performance residuals (F-D-02, F-D-03, the dead-scoring-job release barrier, and frontend polling cadence). Read at HEAD of `main` (`d81d725`). Companion: `architecture-audit.md` and `security-review.md` in this directory. This review deliberately limits itself to bottlenecks that exist in code; speculative scaling (asyncpg, Gunicorn workers, read replicas) is out of scope for the 50-participant D1 profile the docs commit to.

## 1. Load-readiness vs PERFORMANCE_AND_CAPACITY.md — what the doc claims vs what exists

`docs/PERFORMANCE_AND_CAPACITY.md` (status line: "describes the implementation as of 2026-11-22") is the honesty baseline:

- **Claim: "No load-test scripts … exist" (§2)** — now **stale in both directions**. `scripts/load_test.py` exists (polling phase + acknowledgement burst, `--users 60`), and `docs/LOAD_TEST_REPORT.md` exists and explicitly says "SCRIPT READY, MEASUREMENT PENDING (UNRUN at the approved cap)". So the *doc sentence* in §2 is outdated relative to the artifacts it predates, but the substantive claim — **no accepted capacity measurement exists** — remains true and is correctly restated in LOAD_TEST_REPORT.md. The 50-participant cap therefore remains PROVISIONAL, exactly as PERFORMANCE_AND_CAPACITY.md §1 and §6 say. Nothing in this audit changes that status: readiness is gated on a rehearsal run, not on code reading.
- **Claim: measured frontend cadences (§3.1)** — re-verified against current code in §4 below; the numbers in the doc still match, with one addition (workspace-phase 5 s state polling is conditional, not constant).
- **Claim: connection budget (§5)** — verified: pool 8 + overflow 4 per engine (`config.py:33-34`, `db.py:33-40`), one API process with two engines (app + gt) and one worker process with the app engine plus the leader's dedicated autocommit connection (`worker.py:53-115`). Consistent with the doc's ~36-connection arithmetic.
- **Claim: worker drains 20 jobs/pass at 2 s polls (§3.4)** — verified in code: `jobs.drain(max_jobs=20)` in the worker loop with `POLL_INTERVAL_S = 2.0` (`worker.py:224-232`).

**Overall verdict on load-readiness**: the doc's core discipline (no invented benchmark numbers; the cap stays provisional until the rehearsal passes) is intact and matches the code. The only drift is the §2 sentence about the nonexistence of a load-test script while `load_test.py`/`LOAD_TEST_REPORT.md` now exist — a documentation sync issue, not a false capacity claim.

## 2. F-D-02 — auto-submit holds the stage row lock across diff/artifact I/O — CONFIRMED, Severity: MEDIUM (bounded by event scale; correctness-safe, latency-risky)

Evidence chain in `backend/app/auto_submit.py::_auto_submit_one`:

1. The transaction opens and takes the participant pointer `FOR UPDATE` (`auto_submit.py:196-199`, via `flow.get_pointer_for_update`).
2. It then takes the **stage row `FOR UPDATE`** (`auto_submit.py:207-213`) — the same row every manual submit, every other participant's auto-submit, and the publication marker all serialize on.
3. **Under that lock**, it performs pure-Python I/O-heavy work: `_auto_payload_for` reads the saved draft (`auto_submit.py:99-106`) and for levels 3-4 computes a full unified diff over every file in the repo (`_compute_diff_from_draft`, called at `auto_submit.py:148`; the diff routine itself reads the draft payload plus all `app.challenge_files` rows and runs `difflib.unified_diff` per file, `levels.py:1427-1459`) and stages the artifact to storage (`_stage_computed_diff` → `storage.save`, `levels.py:1463-1473`).
4. Only then does it insert the submission, enqueue jobs, advance the pointer and commit (`auto_submit.py:247-305`).

The window is per-participant inside one stage-row critical section. At deadline time the scanner runs this for **every** still-inside participant of a level sequentially (`auto_submit.py:341-345`), so the stage row is held lock-across-IO for participant after participant — a full level's deadline can serialize N × (draft read + whole-repo diff + artifact write) on one row. The lock also blocks manual submits racing the deadline (by design, that is the fence) and delays the release path (below). Correctness is fine — the lock is exactly what makes the deadline race idempotent — but the I/O should be computed *before* taking the stage lock (drafts are immutable after the window closes), shrinking the critical section to read-check-insert. TODO §3 F-D-02 — **verified still present**.

Partial mitigation already noted in TODO §3 for F-B-03: the scanner skips the publication-committed stages early (`auto_submit.py:213-221`), so a finished event stops paying this cost.

## 3. F-D-03 — no statement/lock/idle-in-transaction timeouts — CONFIRMED, Severity: MEDIUM (operational, becomes HIGH under an incident)

`db.py` sets only a TCP-level `connect_timeout: 5` in `connect_args` (`db.py:39`) — that bounds connection establishment, nothing else. Verified across `db.py` and `config.py`: no `statement_timeout`, no `lock_timeout`, no `idle_in_transaction_session_timeout`, no server-side defaults (grep: zero occurrences of any of the three in `backend/app/`). Consequences in this specific codebase:

- **A stuck lock holder stalls the platform's hot paths.** The submit path, the fence, the evaluators, and `release_feedback` all take `FOR UPDATE` on the stage row (`levels.py:1210`, `workspace_submissions.py:215`, `evaluator.py:146`, `evaluator.py:714`). With no `lock_timeout`, a manually-issued `SELECT ... FOR UPDATE` on a stage row (operator intervention during an incident — explicitly encouraged by the runbook-style recovery endpoints like `/admin/jobs/{id}/requeue`) hangs every concurrent submit indefinitely; the API has no circuit breaker for it.
- **An idle-in-transaction session holds locks silently.** The job queue's design already mitigates the worst case (claim commits *before* work starts, `jobs.py:278-303`; long work never holds a row lock by design), so the queue itself is safe — but the routers' `app_session()` context managers have no timeout guard, and a network stall between an API process and Postgres leaves a lock-holding transaction open for the TCP timeout only on the connect phase, not on an open session.
- Fix is one line per engine (`connect_args`/`execution_options` with `statement_timeout` / `lock_timeout` / `idle_in_transaction_session_timeout`) plus a decision about which routes legitimately run long (the worker's execution attempts already run outside transactions, `worker.py:184-191`, so a global timeout would not break them).

TODO §3 F-D-03 — **verified still present**; only `connect_timeout` is set.

## 4. Frontend polling cadence — verified, and consistent with the capacity model

Re-measured `refetchInterval` values in `frontend/src` (grep over all pages):

| Surface | Cadence | Evidence |
| --- | --- | --- |
| Dashboard round state | 10 s active / 60 s idle | `pages/participant/Dashboard.tsx:56` |
| Workspace-phase state | 5 s during levels / 30 s otherwise | `lib/event-session.ts:99,117,138` |
| Submissions list | 15 s | `pages/participant/Submissions.tsx:14` |
| Submission detail | 20 s | `pages/participant/SubmissionDetail.tsx:15` |
| Leaderboard | 10 s active / 60 s idle | `pages/participant/Leaderboard.tsx:16` |
| Results (unreleased) | 5 s while awaiting release, else 60 s | `pages/participant/Results.tsx:59` |
| Reviewer queue | 8 s (15 s when empty) | `pages/review/Queue.tsx:38` |
| Admin dashboard | 5-15 s across six panels | `pages/admin/Dashboard.tsx:227,595,697,795,832,866` |
| Landing | 60 s | `pages/Landing.tsx:58` |

This matches PERFORMANCE_AND_CAPACITY.md §3.1's numbers, with the refinement that the hottest cadences (5 s) are **conditional** on being inside an active round/awaiting release rather than constant — so the doc's worst-case estimate (12-15 req/s background at 50 participants) is conservative in practice. Two observations, neither a defect at this scale: the 5 s workspace-phase state poll and the 5 s awaiting-release poll mean a release moment triggers 50 clients × (state+results) simultaneously (the thundering-herd the docs already account for in §3.2); and `refetchIntervalInBackground: false` is consistently set on the participant surfaces (`Dashboard.tsx:328`, `Queue.tsx:39`), so background tabs stop polling — a real load mitigation the doc does not mention. Polling cadence is therefore **not** a bottleneck finding; it is documented, bounded, and background-gated.

## 5. Dead-scoring-job release barrier — the interaction, not just the finding

The publication barrier (`jobs.stage_release_blockers`, `jobs.py:38-126`) deliberately counts **`dead`** jobs as unfinished work (`status IN ('queued','running','dead')`, `jobs.py:56-57`) — fail-closed by design, so a job that exhausted its 5 attempts blocks results publication until an operator intervenes.

The interaction to understand is the full loop, verified end to end:

1. A scoring job dies (5 attempts, `jobs.py:222-227`).
2. The organizer hits release; `_release` computes `stage_release_blockers` and refuses with `RELEASE_BLOCKED` including the blocker counts (`admin.py:866-871`).
3. `release_feedback` (the worker-side publisher) re-checks the same barrier *inside* its stage-lock transaction and raises `RuntimeError` if anything is unfinished (`evaluator.py:725-728`) — so even a queued-but-not-run publish job cannot publish over dead work.
4. The supported recovery is `POST /admin/jobs/{job_id}/requeue` (step-up-gated, audited) which resets a dead job to queued with `attempts=0` (`admin.py:907-950`).

Two real residual defects sit inside this otherwise sound design:

- **A dead job is invisible to the participant and partially mis-reported to staff.** TODO §3 notes it: "evaluation_status still counts dead jobs as 'evaluating' on the participant card". Verified in the barrier SQL: the participant-facing evaluation state derives from submission/evaluation_state, which a dead `evaluate_level_submission` never updated (it raised before the `UPDATE`), so the participant sees the stage as eternally evaluating while the organizer sees `RELEASE_BLOCKED` — the two consoles disagree about the same underlying fact.
- **The lease-expiry path can feed the barrier indefinitely.** TODO §3: "Lease requeue still ignores attempts/max_attempts (`backend/app/jobs.py`): a job that kills the worker or outlives the lease is re-claimed forever." Verified: `requeue_expired_leases` (`jobs.py:244-261`) resets to `queued` without touching `attempts`, so a job whose handler reliably outlives its 120 s lease (e.g. a slow GT read) never reaches `dead` and never stops the loop — the barrier then blocks release on a `running`/`queued` job that has no terminal state, and the operator's requeue endpoint *refuses* it because it is not `dead` (`admin.py:931`). This is the sharpest operational corner in the queue design: a job that wedges between "too slow for its lease" and "not dead enough to requeue".

At D1 scale (the docs' own arithmetic: ~0.4 accepted submissions/s peak, worker idle almost always) these are incident-path problems, not throughput problems. They cost nothing while jobs succeed.

## 6. Real bottlenecks vs non-issues (to keep the next audit honest)

**Real (present in code, worth fixing before an event):**

1. F-D-02 stage-row lock across diff/artifact I/O (§2) — deadline-window latency for the whole level's participants; fix is reordering, not architecture.
2. F-D-03 no statement/lock/idle timeouts (§3) — turns any stuck lock into an unbounded hang on hot paths; one-line engine options.
3. Dead-job/lease-wedge visibility gap (§5) — participant "evaluating" vs organizer "blocked"; plus the `requeue_expired_leases` attempts-blindness that can make the barrier un-clearable via the supported endpoint.
4. The admin upload read-before-size-check (security report R6) doubles as a memory-spike performance issue — an unbounded `await file.read()` before the cap.

**Explicitly non-issues at the documented scale (not fashion):**

- The stage-row `FOR UPDATE` on manual submit (`levels.py:1210`): milliseconds of hold time, exactly the serialization that makes the fence correct; PERFORMANCE_AND_CAPACITY.md §3.3 already names it as "the first thing to watch under load" rather than a defect.
- Single-process uvicorn + sync SQLAlchemy: the docs commit to a single-replica D1 profile; the in-process rate limiter is correct under that commitment (the multi-replica story is a documented follow-up, not a current gap).
- Worker loop synchronous execution attempts on the leader (`worker.py:184-191`): serial by §13.1 design (single fallback slot); the poll-loop delay is bounded by the 60 s wall limit and accepted in a code comment.
- Frontend polling cadence (§4): documented, conditional when hot, background-gated.
- `__import__` inline imports (6 occurrences): hygiene noise from the architecture report, not measurable overhead.

## 6a. DB robustness work (single task, whole scope)

One consolidated task covering every database-robustness item raised across the
DB audit, the load-readiness review, and `TODO.md`. Treat it as a single unit of
work: land it as its own tracked task (with its own commit series and tests), not
as scattered one-line fixes. Each sub-item names its source so the evidence is
traceable; revalidate line numbers against the current tree before starting.

> **Adjudication at the merged HEAD (2026-12-02).** This section records
upstream's plan at `32cc1bc`, not open work at HEAD. DB-1 (AUD-016), DB-2
(AUD-015), DB-3 (AUD-020), DB-6 (AUD-027) and DB-7 (AUD-024) are verified
fixed; DB-5 maps to AUD-039 and DB-8 to AUD-013. DB-4's email-uniqueness and
`event_id` parts map to AUD-026 and AUD-040; only its FK/unique/index
remainder is open in root `TODO.md` §4. Checked items below are the upstream
record, not tasks to reland.

- [x] **DB-1. Connection/session timeouts (F-D-03).** Add `statement_timeout`,
  `lock_timeout`, and `idle_in_transaction_session_timeout` per engine in
  `backend/app/db.py` (the upstream baseline set only `connect_timeout`). Decide which routes
  legitimately run long (worker execution attempts run outside transactions, so a
  global timeout is safe). Source: performance-and-optimization.md §3.
- [x] **DB-2. Shrink the auto-submit lock scope (F-D-02).** In
  `backend/app/auto_submit.py::_auto_submit_one`, compute the draft read, whole-repo
  diff, and artifact staging *before* taking the stage row `FOR UPDATE`, reducing
  the critical section to read-check-insert. Source: performance-and-optimization.md §2.
- [x] **DB-3. Queue terminal-state correctness.** Make `requeue_expired_leases`
  (`backend/app/jobs.py`) honor `attempts`/`max_attempts` so a lease-expiry loop
  reaches `dead`; fix the participant "evaluating" vs organizer "blocked" mismatch
  for dead jobs. Source: performance-and-optimization.md §5; closure AUD-020.
- [ ] **DB-4. Constraint and index hardening (open remainder only).**
  Tenant-scope `app.users.email`
  uniqueness; add FK + `(challenge_version_id, revision_no)` unique to
  `gt.gt_revisions`; add missing FKs on the 0019 execution plane
  (`execution_jobs.team_id`/`worker_id`, `execution_leases.worker_id`,
  `execution_results.lease_id`); add a status index on `review_items`; add
  `event_id` to the migration-0003 uniqueness keys (level_drafts,
  participant_progress, participant_pointers) via a forward migration.
  Source: database-audit.md §2; open remainder in TODO.md §4, plus AUD-026 and AUD-040.
- [x] **DB-5. Seed/reset and grant safety (F-D-06/07).** Add a production guard
  that refuses to run `seed.py` against a non-dev `DATABASE_URL`; guard
  `seed.py --reset` TRUNCATE behind an explicit flag; tighten the `app_api`
  `GRANT ALL` (including TRUNCATE) so it does not persist across migrations; move
  ledger protection beyond trigger-only; provide a privileged reset path for
  append-only `audit.entries` (or a fresh test DB per session).
  Source: database-audit.md §5; AUD-039 and AUD-011.
- [x] **DB-6. Migration robustness (F-D-08).** Run each migration file in a single
  transaction under an advisory lock and make 0001 re-runnable (verify current
  state first; closure AUD-027 records the landed advisory-lock transaction).
- [x] **DB-7. Upload read-before-size-check.** Upstream flagged the unbounded
  `await file.read()` before the cap in the admin upload route; the body now
  streams under the cap before buffering (AUD-024).
  Source: performance-and-optimization.md §6.
- [x] **DB-8. Per-family key re-key path (F-A-02).** Add a re-key path so the five
  token/hash families are not all bound to a single `jwt_secret`.
  Source: AUD-013 in TODO.md §4.

Exit criteria for the remaining work: the DB-4 FK/unique/index remainder lands
with constraint/concurrency regression tests and `cd backend && pytest` green.
The checked sub-items above are already resolved or mapped and must not be
reopened without new evidence.

## 7. Bottom line

The implementation is **load-ready in structure** (queue separation,
single-clock transactions, bounded everything the docs promise) and **not
load-proven** (no accepted rehearsal numbers, correctly held as provisional by
every doc in the chain). The four residuals were confirmed present at the
upstream baseline; F-D-02 (deadline-window serialization across I/O) and the
dead-job/lease-wedge release-barrier interaction were resolved at the merged
HEAD (AUD-015 and AUD-020). The remaining event-day work is the DB-4
FK/unique/index remainder in root `TODO.md` §4; the architecture work queued in
REM-050/REM-002 stays separate.
