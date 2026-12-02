# Codebase Audit Report

**Status:** Complete, source review at `f9f0769f59ba58cd0d3a61906b4d9d14a28716b5` (`main`), audited 2026-11-30.

## A. Overview

**Scope:** Backend API, services, data models and migrations; authentication and authorization; scoring, release and worker paths; frontend API/session/workspace code; both challenge-app implementations and their integration surfaces; scripts, CI, deployment configuration, tests, and relevant product/security/operations documentation. Findings were traced from current source and cross-checked against current documentation and recent Git history.

| Category           | Findings |
| ---                |   ---:   |
| Security risk      |     4    |
| Operational gap    |     2    |
| Implementation gap |     1    |
| Potential bug      |     1    |
| Documentation gap  |     2    |
| **Total**          |  **10**  |

| Severity      | Findings |
| ---           |    ---:  |
| Critical      |    0     |
| High          |    2     |
| Medium        |    6     |
| Low           |    2     |
| Informational |    0     |

**Limitations:** This was a static source and documentation audit. No backend or frontend tests, live stack, browser session, production system, or external infrastructure were exercised. Backend test setup reseeds its configured test database, so it was not run without first confirming a disposable isolated database. Restricted organizer material and the restricted challenge-authoring source were not opened. Conditional risks are identified as such; no exploit is claimed to have been demonstrated.

## B. Findings

**Bug 1: The participant API process also holds the ground-truth credential**

**Location:** `backend/app/db.py:47-61`; `backend/app/main.py:246-250`; `backend/app/config.py:35-41`; `backend/seed.py:463-477`

**Exact bug:** The API constructs `gt_engine` from `DATABASE_URL_GT` and mounts participant and GT/admin routers in the same process. Production startup permits this combined configuration when `EVALUATOR_SPLIT=1`; the seeded readiness checklist has no evaluator-process-split item, while its GT item checks only the `app_api` database grant.

**Question / fact / insight:** A participant-request-triggered code-execution or process-state compromise could reach the in-process GT credential despite SQL-role isolation. The documented split-before-D1 requirement is therefore not mechanically enforced by the live-transition readiness gate.

**Category:** SECURITY RISK

**Status:** Confirmed

**Severity:** High

**Bug 2: Refreshed access tokens are persisted in localStorage**

**Location:** `frontend/src/lib/api.ts:77-95`; `frontend/src/lib/api.ts:154-159`; `docs/SECURITY_ARCHITECTURE.md:12`

**Exact bug:** Cross-tab refresh coordination writes the bearer access token into `localStorage` under `auth:broadcast`, contradicting the security document's claim that the token exists only in memory.

**Question / fact / insight:** Any same-origin script can read the persisted token, and it remains available after refresh until another broadcast overwrites it. This widens the impact of an XSS or compromised same-origin dependency beyond the current tab's memory.

**Category:** SECURITY RISK

**Status:** Confirmed

**Severity:** Medium

**Bug 3: Password verification has no concurrency bound**

**Location:** `backend/app/security.py:29-36`; `backend/app/routers/auth.py:65-82`; `backend/app/config.py:54-61,71-74`

**Exact bug:** `security.py` says a semaphore limits concurrent Argon2 work, but the authentication code has no semaphore. Each verification uses the configurable default of 64 MiB, while `max_concurrent_requests_per_user` is declared but not enforced.

**Question / fact / insight:** A distributed burst using many source IPs and email addresses can run many expensive verifications concurrently and exhaust API memory or worker capacity. Per-IP and per-email rate limits do not cap aggregate concurrency across identities.

**Category:** SECURITY RISK

**Status:** Confirmed

**Severity:** Medium

**Bug 4: The optional hidden-test runner is not isolated by the API**

**Location:** `backend/app/routers/levels.py:1544-1617`; `backend/app/config.py:88-96`

**Exact bug:** When the feature flag and `HIDDEN_TEST_RUNNER_PATH` are set, a participant request launches the configured executable with `subprocess.run` in the API process. The route does not enforce that this executable is an isolated-runner wrapper, and returns its stdout and stderr to the participant.

**Question / fact / insight:** If an operator points this setting at a runner that executes in-process or emits private diagnostics, any team member can trigger host-side execution and receive its output. The code comments say ADR-010 requires an isolated runner, but that requirement is operational rather than enforced. This risk is conditional on the feature being enabled and a runner being configured.

**Category:** SECURITY RISK

**Status:** NEEDS MORE INVESTIGATION

**Severity:** Medium

**Bug 5: Staged artifact storage has no quota or cleanup path**

**Location:** `backend/app/routers/levels.py:1025-1100`; `backend/app/storage.py:25-56`; `backend/app/config.py:71-80`

**Exact bug:** Participants can repeatedly stage uploads (up to 6 MiB each, 20 requests per minute per process) and the files are written to local storage. There is no per-user/team quota, delete endpoint, or worker cleanup for staged or abandoned artifacts; the source comments identify these as unfinished lifecycle work.

**Question / fact / insight:** A participant or coordinated group can grow the local artifact directory until the host disk fills, disrupting submissions and other event operations. At the configured request limit, 50 accounts could request up to roughly 6 GiB of new payload per minute before storage is exhausted; the actual host capacity is unverified.

**Category:** OPERATIONAL GAP

**Status:** Confirmed

**Severity:** High

**Bug 6: CI does not run six backend test files**

**Location:** `.github/workflows/ci.yml:62-104`; `docs/CI_CD_PIPELINE.md:40-42`

**Exact bug:** The CI shard matrix explicitly lists test paths but omits `test_auth_session_ownership.py`, `test_feature_flags.py`, `test_malpractice.py`, `test_release_barrier_and_late_mutations.py`, `test_review_followups.py`, and `test_virtual_paths.py`. The CI documentation says every `test_*.py` file is included exactly once.

**Question / fact / insight:** Regressions in session ownership, runtime kill switches, malpractice authorization, publication barriers, review follow-ups, and shared path validation can merge without these tests running in CI. The documented full-suite gate is not the gate implemented by this workflow.

**Category:** IMPLEMENTATION GAP

**Status:** Confirmed

**Severity:** Medium

**Bug 7: The four-level participant flow has no stack-level E2E journey**

**Location:** `scripts/e2e_journey.py:1-10`; `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md:95-100`

**Exact bug:** The E2E journey describes and exercises the legacy organizer/participant/reviewer/report flow. The current four-level API and frontend are covered by in-process flow tests, but no running-stack journey exercises repo lock, level gates, uploads/artifacts, submissions, and publication together.

**Question / fact / insight:** Integration failures across HTTP, worker delivery, storage, database state, and the four-level frontend can escape the current E2E gate. The gap is already recorded as a follow-up, but remains open in the audited tree.

**Category:** OPERATIONAL GAP

**Status:** Confirmed

**Severity:** Medium

**Bug 8: Staff-only detailed health responses are marked publicly cacheable**

**Location:** `backend/app/main.py:189-190`; `backend/app/main.py:252-301`

**Exact bug:** Middleware sets every `/health` response to `Cache-Control: public, max-age=10`, including authenticated `?detail=full` responses containing job counts, worker lease owners, and scheduler-lock state.

**Question / fact / insight:** A shared cache that honors the public directive but does not partition on `Authorization` could serve staff operational details to an unauthenticated requester of the same URL. No such cache was inspected, so the exposure is conditional.

**Category:** POTENTIAL BUG

**Status:** Potential

**Severity:** Low

**Bug 9: Security architecture claims do not match current configuration and CI**

**Location:** `docs/SECURITY_ARCHITECTURE.md:9,94`; `backend/app/config.py:54-61`; `.github/workflows/ci.yml:45-54,315-320`

**Exact bug:** The security document reports Argon2 parameters of 19,456 KiB/time-cost 2/parallelism 1, while current defaults are 65,536 KiB/time-cost 3/parallelism 2. It also says automated dependency vulnerability scanning is not configured, while CI runs `pip-audit` and `npm audit`.

**Question / fact / insight:** Operators and reviewers may size login capacity against the wrong password-hash cost or believe dependency scanning is absent when it is active. Neither claim describes the current implementation accurately.

**Category:** DOCUMENTATION GAP

**Status:** Confirmed

**Severity:** Low

**Bug 10: Documentation overstates the enforced CI coverage threshold**

**Location:** `docs/TESTING_STRATEGY.md:139`; `docs/CI_CD_PIPELINE.md:46`; `.github/workflows/ci.yml:212-215`

**Exact bug:** Both documents say the combined coverage gate is 85%, while the workflow runs `coverage report --fail-under=65` on total coverage.

**Question / fact / insight:** Reviewers may assume a substantially stronger CI coverage floor than the workflow enforces. The workflow comment and command agree on 65%; the documentation is stale.

**Category:** DOCUMENTATION GAP

**Status:** Confirmed

**Severity:** Medium


### Review finding 1: Request-body limit trusts Content-Length and does not enforce a streaming cap

**Verdict: VALID**

**Location:** `backend/app/main.py:155-170`; concrete unbounded read at `backend/app/routers/admin.py:1505-1513`.

The middleware rejects oversized bodies only when a `Content-Length` header is present (`main.py:158-168`). Its comment says a streaming read is the authoritative guard, but execution continues directly to `call_next` at line 170; no streaming byte counter is implemented there. The admin challenge-file endpoint reads the entire uploaded file into memory at `admin.py:1511` and only checks the 512 KiB limit after the read at lines 1512-1513. A chunked request without `Content-Length` can therefore bypass the middleware's early size check and cause the endpoint to buffer the full file before rejecting it. The endpoint requires step-up authorization, which limits who can exercise that specific path; a reverse proxy may also impose a limit, but deployment configuration was not verified. This is an availability risk and makes the implementation's global request-size guarantee inaccurate.

### Review finding 2: Hidden-test route does not enforce per-level availability

**Verdict: NEEDS MORE INVESTIGATION**

**Location:** `backend/app/routers/levels.py:1544-1578`; output at `backend/app/routers/levels.py:1607-1617`.

The participant route validates that `level_no` is within the configured range, but after checking event membership it does not check the team's current level pointer, a per-level gate, or whether that level is active. `_require_live_event` is the only event-state guard. If the configured runner accepts arbitrary level numbers and exposes meaningful pass counts or diagnostics, a team could invoke tests for unopened levels and gain an oracle. The runner's contract and deployment configuration were unavailable, so this is a concrete missing gate in the route but its competition impact needs confirmation against the intended runner semantics and level policy.


## C. Important observations

- **Deliberate v1 exclusions, not bugs:** participant code execution is disabled pending the isolated runner (ADR-010); AI assessment is disabled by default (DEC-13); email/invite delivery remains manual; realtime updates use polling; MFA is a documented production follow-up. The two Marina variants are not yet equivalent planted-defect challenge packages; Option B is intentionally still clean and blocks readiness.
- **Accepted policy with residual account risk:** the owner-chosen first-password flow lets the first person who knows an assigned participant's registered email claim its password; mailbox ownership is not verified. Current docs require controlled distribution of participant emails. This is recorded policy, not an undecided code behavior.
- **Major release risks still requiring evidence:** the GT process split, approved score weights/timing, final challenge packages and independent content audit, load test, backup/restore rehearsal, external security review, and venue dry run remain open or unverified in the current readiness/owner-decision documents. Do not treat their existence in documentation as evidence they passed.
- **Content boundary:** intentional challenge weaknesses were not treated as platform defects. Restricted organizer artifacts and the restricted challenge-authoring source were not inspected, so challenge answer correctness, hidden-test completeness, and A/B fixture equivalence could not be verified.
- **Other unverified areas:** no production DB grants, deployed reverse proxy/CDN cache policy, external runner, production secrets/configuration, live worker shutdown, cross-browser behavior, or accessibility rehearsal was tested. The report makes no capacity or penetration-test claims.

## D. Second review (2026-12-01)

**Status:** Complete for the current tree, checked against `d81d725` (`main`) on 2026-12-01. This second review re-traced all 10 findings and both review findings of this report against current `main`, which has moved past the audited baseline `f9f0769f` (intervening changes include the v3.6 execution and control-plane merge #65, the CI shard fix `db15d6e`, and CI hardening commits). Restricted organizer material and `scripts/challenge_content.py` were not opened. No tests or live services were run; verdicts come from source inspection, and conditional risks are marked as such.

| Verdict | Count |
| --- | ---: |
| VALID, still present at HEAD | 11 |
| ALREADY FIXED at HEAD | 1 |
| FALSE POSITIVE | 0 |
| BEHAVIOR MISREPRESENTED | 0 |
| INTENT MISUNDERSTOOD | 0 |
| **Total reviewed** | **12** |

The report held up well: every issue it raised existed at the audited baseline and none of them misdescribes the code or contradicts a documented product decision. The only material change since the audit is that Bug 6 was fixed by commit `db15d6e` on 2026-12-01. Findings whose subject is already tracked work (Bug 1 as REM-002, Bug 5 as REM-045, Bug 7 as KNOWN_GAPS item 12) remain valid; the items that are both cheap and untracked are the priority list at the end of this section.

### Bug 1: The participant API process also holds the ground-truth credential

**Verdict: VALID, still present**

`backend/app/db.py` still constructs `gt_engine` in the API process, and `backend/app/config.py:251-255` still allows the combined configuration when `EVALUATOR_SPLIT=1`. The seeded readiness checklist (`backend/seed.py:489-497`) still contains no process-split item; its `gt_isolation` entry covers only the database-role grant. This is the REM-002 open blocker in `docs/remediation/README.md`.

**Needs work: yes, as tracked operations work.** The real fix is the documented evaluator process split (separate process that owns `DATABASE_URL_GT`, no GT credential in the participant API deployment), plus a readiness-checklist item that enforces it. This is not a one-line code patch; keep it in the remediation register rather than treating it as an untracked defect.

### Bug 2: Refreshed access tokens are persisted in localStorage

**Verdict: VALID, still present**

`frontend/src/lib/api.ts` (`writeAuthBroadcast`, called from `performRefresh`) still writes the rotated access token to `localStorage` under `auth:broadcast` on every successful refresh, while `docs/SECURITY_ARCHITECTURE.md` section 1 still claims the SPA keeps the access token "memory only; no localStorage". The document is now factually wrong about its own product.

**Intent check:** the cross-tab coordination itself is deliberate (REM-033), so this is not a misunderstanding of intent. What needs work is the persistence choice and the stale document. Suggested fix: switch the broadcast to `BroadcastChannel` (no storage, no persistence), or broadcast only a non-secret signal (timestamp, `revoked`) and let each tab refresh through the shared HttpOnly cookie under the existing in-flight mutex; if localStorage is kept for fallback, delete the key immediately after the other tab adopts it, and correct the security-architecture sentence in the same commit. The earlier review's nuance still applies: a same-origin script can generally act as the user anyway, so this is an exposure-surface and documentation-accuracy defect, not a new authorization boundary.

### Bug 3: Password verification has no concurrency bound

**Verdict: VALID, still present**

The comment at `backend/app/security.py:29-31` still claims "a bounded semaphore in the auth routers limits concurrent verification CPU/memory"; no semaphore exists anywhere under `backend/app/`. `max_concurrent_requests_per_user` (`backend/app/config.py:74`) remains declared but unenforced. The login path has per-IP and per-email rate limits (`backend/app/routers/auth.py:81-82`) but no aggregate concurrency bound, so the false comment still violates the repo's own invariant that every security claim must be real.

**Needs work: yes.** Suggested fix: implement the promised bound - a process-global semaphore sized from settings (for example an `anyio.CapacityLimiter` or `threading.BoundedSemaphore`) wrapped around `verify_password` and `hash_password` calls in the login and step-up paths - or, if the bound is deferred, delete the false comment and mark the gap in `docs/SECURITY_ARCHITECTURE.md` next to the existing unimplemented per-user cap. Implementing it is small and removes a load-bearing lie.

### Bug 4: The optional hidden-test runner is not isolated by the API

**Verdict: VALID as a conditional risk (the audit's NEEDS MORE INVESTIGATION stands)**

The route is unchanged in kind at `backend/app/routers/levels.py` (the `POST /levels/{level_no}/tests/run` handler): feature flag plus `HIDDEN_TEST_RUNNER_PATH`, then `subprocess.run` with a fixed argv, timeout and captured output, returning up to 4000 characters of stdout and 2000 of stderr to the participant. The code comments state the operator opt-in and the ADR-010 isolated-runner requirement explicitly. Without deployment evidence about the configured runner this remains a conditional risk, not a demonstrated defect.

**Needs work: the cheap part is the missing per-level gate (review finding 2 below); isolation stays an operational requirement.**

### Bug 5: Staged artifact storage has no quota or cleanup path

**Verdict: VALID, still present (tracked as REM-045)**

The upload route (`backend/app/routers/levels.py`, `POST /uploads`) still applies only the per-request cap and the 20-per-minute per-user rate limit. The source comment block above it still names the staged-artifact GET/status/delete surface, the per-participant/team quota and the abandoned-artifact cleanup job as orchestrator-owned follow-ups, and `backend/app/storage.py` still has no deletion, expiry or quota mechanism. The audit's 6 GiB-per-minute figure remains an arithmetic upper bound, not a measured throughput (content addressing also deduplicates identical bytes), so treat the impact as an unverified estimate.

**Needs work: yes, as scheduled work.** A per-team quota check at stage time, a cleanup job that reaps artifacts still in `staged` past their level window, and a status/delete endpoint. Keep it in the remediation register (REM-045).

### Bug 6: CI does not run six backend test files

**Verdict: ALREADY FIXED at HEAD**

Commit `db15d6e` ("Cover orphaned backend test files in CI shards", 2026-12-01) added all six files to the shard matrix. A mechanical check against the current workflow shows all 53 `backend/tests/test_*.py` files referenced and none missing. One residual nit: `test_malpractice.py` and `test_virtual_paths.py` are each referenced by two shards, so they run twice; `docs/CI_CD_PIPELINE.md` section on shards still says every file is included "exactly once", which is now inaccurate in the harmless direction. Reword the sentence when the doc is next touched.

### Bug 7: The four-level participant flow has no stack-level E2E journey

**Verdict: VALID, still present**

`scripts/e2e_journey.py` still exercises only the legacy v1 organizer/participant/reviewer loop, and `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` item 12 still records the four-level journey as outstanding.

**Needs work: yes, as scheduled work.** Extend the journey (or add a second one) to cover repo lock, level gates, artifact staging and submission, publication, and the four-level frontend against a running stack. This is the biggest engineering item on the list; keep it tracked.

### Bug 8: Staff-only detailed health responses are marked publicly cacheable

**Verdict: VALID, still present**

`backend/app/main.py` (middleware, the `/health` branch) still sets `Cache-Control: public, max-age=10` on every response whose path starts with `/health`, including the staff-only `?detail=full` responses that expose job counts, lease owners and scheduler-lock state. The exposure still requires an intermediary cache that honors the directive without partitioning on `Authorization` (none was inspected), so the disclosure is conditional, but the header defect itself is unconditional.

**Needs work: yes; this is the cheapest real fix in the report.** Suggested fix: apply `public, max-age=10` only when `detail != "full"` (or when no Authorization header is present), and let the detailed branch inherit the default `private, no-store`. One line plus a test.

### Bug 9: Security architecture claims do not match current configuration and CI

**Verdict: VALID, still present**

`docs/SECURITY_ARCHITECTURE.md` section 1 still states Argon2 parameters of `time_cost=2, memory_cost=19456 KiB, parallelism=1`, while `backend/app/config.py:60-62` defaults to 3 / 65536 / 2. Section 11 (supply-chain scanning) still says "no automated vulnerability scanning is configured", while CI runs `pip-audit` (backend-quality job) and `npm audit --audit-level=high` (frontend job).

**Needs work: yes; pure documentation fix.** Update both claims to the current values, and cite the CI job names as the verifying evidence. Any operator sizing login capacity from the current document would overestimate memory per verification by a factor of three.

### Bug 10: Documentation overstates the enforced CI coverage threshold

**Verdict: VALID, still present**

`docs/TESTING_STRATEGY.md` and `docs/CI_CD_PIPELINE.md` (coverage-gate section) still describe an 85 percent combined gate, while the workflow combines the shard artifacts and runs `coverage report --fail-under=65` (the step is literally named "Combine coverage and enforce the 65% gate"). The mismatch direction and the cited locations are unchanged since the audit.

**Needs work: yes; decide the number, then make code and docs agree.** Either raise the CI gate to 85 (the docs claim a 90 percent local measurement exists, so 85 may be achievable - verify by running the combined report before committing to it) or correct both documents to 65. Do not leave both numbers in circulation; this violates invariant 10.

### Review finding 1: Request-body limit trusts Content-Length and does not enforce a streaming cap

**Verdict: VALID, still present**

The middleware comment still says "the streaming read below is the authoritative guard", but no streaming byte counter exists in `backend/app/main.py`; execution still goes straight to `call_next`. The admin challenge-file endpoint still reads the entire upload (`await file.read()` in `backend/app/routers/admin.py`, the `POST /admin/challenges/{id}/files` handler) and checks the 512 KiB limit only after the read. The route-aware caps added in the v3.6 work (upload cap, 8 MiB workspace cap, global cap) still trust `Content-Length`, so a chunked request without it still bypasses the early check and the admin endpoint still buffers first. Step-up authorization limits who can exercise the admin path, and a reverse proxy may cap bodies (unverified), so the practical exposure is limited but the implementation's global guarantee remains inaccurate.

**Needs work: yes.** Suggested fix: wrap the request receive channel with a byte counter that aborts with 413 once the route-aware limit is exceeded (this is exactly what the middleware comment already promises), and make the admin endpoint enforce the limit incrementally or rely on the middleware counter and drop the post-read check.

### Review finding 2: Hidden-test route does not enforce per-level availability

**Verdict: VALID (concrete missing gate), competition impact conditional on the runner contract**

The route at `backend/app/routers/levels.py` still checks the level-number range, event membership, live-event state and tenant scoping, then passes the client-supplied `level_no` to the runner without consulting the team's level pointer, per-level gate or level-active state. Whether that yields an oracle for unopened levels depends on what the configured runner does with the level argument, which is deployment-specific.

**Needs work: yes; cheap and worth doing regardless of the runner contract.** Suggested fix: reuse the same level-pointer and stage-window gate the level-content routes apply before invoking the runner, so the route is safe under any runner semantics. Combine this with the Bug 4 review when touching the file.

## E. What actually needs work (second-review priority list)

**Do now (small, untracked, real):**

1. Bug 8: stop marking staff-only `/health?detail=full` responses publicly cacheable (one line in the middleware plus a test).
2. Bug 9 and Bug 10: correct `docs/SECURITY_ARCHITECTURE.md` (Argon2 parameters, dependency-scanning claim) and make the coverage threshold consistent between `docs/TESTING_STRATEGY.md`, `docs/CI_CD_PIPELINE.md` and `ci.yml`.
3. Review finding 2: add the level-pointer/level-active gate to the hidden-test route.
4. Bug 2: stop persisting the access token in the cross-tab broadcast (BroadcastChannel or tokenless signal), and fix the "no localStorage" claim in `docs/SECURITY_ARCHITECTURE.md` in the same commit.
5. Bug 3: implement the semaphore the comment in `security.py` promises, or remove the false comment and document the gap.
6. Review finding 1: implement the streaming byte counter the middleware comment promises and stop reading the admin upload fully before the size check.

**Scheduled work (tracked, larger):**

7. Bug 1: evaluator process split and a readiness-checklist item that enforces it (REM-002, open blocker).
8. Bug 5: artifact quota, cleanup job and status/delete surface (REM-045).
9. Bug 7: four-level stack-level E2E journey (KNOWN_GAPS item 12).
10. CI doc nit from the Bug 6 fix: reword the "exactly once" shard claim (two files currently run in two shards).

The root `TODO.md` mirrors this list so agents and contributors pick it up without reading the full audit.
