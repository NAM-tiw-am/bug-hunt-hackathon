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
