# Independent Audit Review

**Status:** Complete for the supplied report, checked against `f9f0769f59ba58cd0d3a61906b4d9d14a28716b5` (`main`) on 2026-11-30.

## Scope and method

This review independently traced all 10 findings in [`CODEBASE_AUDIT_REPORT.md`](../audit/CODEBASE_AUDIT_REPORT.md) against the checked-out source, tests, configuration and cited documentation. It also checked for significant omissions in request handling and the optional hidden-test path. Restricted organizer material and `scripts/challenge_content.py` were not opened. No tests or live services were run; production proxy/cache behavior, deployed settings, host capacity and the external test runner could not be inspected. Line references below refer to the checked-out commit above.

| Verdict | Count |
| --- | ---: |
| VALID | 5 |
| PARTIALLY VALID | 4 |
| FALSE POSITIVE | 0 |
| ALREADY FIXED | 0 |
| NEEDS MORE INVESTIGATION | 1 |
| **Total reviewed** | **10** |

## Verification of reported findings

### Bug 1: The participant API process also holds the ground-truth credential

**Verdict: VALID**

`backend/app/db.py:47-61` creates both the application and GT engines in the same process from separate URLs. `backend/app/main.py:246-250` mounts participant and evaluator/admin routers in that application. Production configuration allows the combined process when `EVALUATOR_SPLIT=1` (`backend/app/config.py:35-41`); the flag acknowledges the configuration but does not separate processes. The readiness check in `backend/seed.py:463-477` checks the GT DB grant, not process separation. The documented split-before-D1 requirement in `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md:75-84` confirms that deployment separation remains outstanding. `backend/tests/test_gt_isolation.py` verifies SQL role isolation; it does not test process credential isolation. The report's conditional consequence is realistic: process compromise can access credentials available to that process. It does not establish a participant route that directly reads GT data.

### Bug 2: Refreshed access tokens are persisted in localStorage

**Verdict: PARTIALLY VALID**

`frontend/src/lib/api.ts:77-95` broadcasts refresh state through `localStorage`; the successful refresh path at `frontend/src/lib/api.ts:154-159` includes the access token. This conflicts with `docs/SECURITY_ARCHITECTURE.md:12`, which says access tokens stay in memory. Same-origin script can read the persisted value, so the storage choice increases exposure and the documentation is wrong. The report overstates the incremental impact: a same-origin script able to execute in the app can generally make authenticated requests as the user, even without extracting a token. The finding is a real security weakness, but the stated “beyond the current tab” consequence is not a distinct authorization boundary.

### Bug 3: Password verification has no concurrency bound

**Verdict: PARTIALLY VALID**

`backend/app/security.py:29-36` claims a semaphore bounds Argon2 work, but this is only a comment; there is no semaphore in the authentication execution path. `backend/app/routers/auth.py:65-82` verifies a password after per-IP and per-email rate limits. The default Argon2 settings in `backend/app/config.py:54-61` use 65,536 KiB, time cost 3 and parallelism 2. `max_concurrent_requests_per_user` is configured at `backend/app/config.py:71-74` but is not the aggregate concurrency control the report suggests. Thus the missing explicit bound is real. However, actual memory exhaustion depends on server worker/thread limits, request scheduling, replica count and available memory; the claimed impact is plausible but not demonstrated. `docs/SECURITY_ARCHITECTURE.md:93` also identifies the per-user concurrency setting as unimplemented.

### Bug 4: The optional hidden-test runner is not isolated by the API

**Verdict: NEEDS MORE INVESTIGATION**

The route at `backend/app/routers/levels.py:1544-1617` checks a feature flag and configured runner, then calls `subprocess.run` with a fixed argument list, timeout and captured output. It does not itself enforce an OS/container isolation boundary, and returns bounded stdout/stderr to the participant. Configuration defaults the runner path to empty (`backend/app/config.py:88-96`), and the code comments around `backend/app/routers/levels.py:1538-1541` require an isolated runner by ADR-010. Whether this is a vulnerability depends on the configured executable and its actual isolation, which were not available for inspection. The report correctly treats the risk as conditional, but the source alone cannot establish that an enabled deployment executes participant-influenced code in the API host. No exploit is demonstrated.

### Bug 5: Staged artifact storage has no quota or cleanup path

**Verdict: PARTIALLY VALID**

The upload route at `backend/app/routers/levels.py:1025-1100` applies a per-request size cap and rate limit, then stores artifacts via `backend/app/storage.py:25-56`. The storage implementation has no deletion/expiry mechanism, and the source comments identify quota and lifecycle cleanup as follow-up work. There is no demonstrated per-team or global storage quota. This is a confirmed capacity and lifecycle gap. The report's 6 GiB-per-minute figure is an arithmetic upper-bound scenario, not measured throughput: the rate limit is process-local, storage content addressing can deduplicate identical bytes, and actual ingress, disk and host constraints were not measured. The finding is valid, but High severity and the numeric impact should be treated as unverified operational estimates.

### Bug 6: CI does not run six backend test files

**Verdict: VALID**

`.github/workflows/ci.yml:62-104` explicitly assigns test paths to shards. The six files listed by the original report are absent from those lists; `docs/CI_CD_PIPELINE.md:40-42` says every test file is included exactly once. This is an actual CI coverage gap. The impact is appropriately described as those tests not guarding merges through this workflow; it does not mean the tests never run locally or in any separately configured system. No separate full-suite workflow was found in the reviewed repository configuration.

### Bug 7: The four-level participant flow has no stack-level E2E journey

**Verdict: VALID**

`scripts/e2e_journey.py:1-10` describes the legacy organizer/participant/reviewer/report journey. `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md:95-100` records the current four-level flow as covered by in-process tests and a running-stack journey as outstanding. The report accurately identifies a verification gap across the integrated API, worker, storage, database and frontend. This is a test/readiness gap, not evidence that the flow itself is broken.

### Bug 8: Staff-only detailed health responses are marked publicly cacheable

**Verdict: PARTIALLY VALID**

`backend/app/main.py:189-190` applies `Cache-Control: public, max-age=10` to `/health` responses, and `backend/app/main.py:252-301` returns operational details for authorized `?detail=full` requests. The middleware does not vary that cache directive on authorization or remove it for the detailed response. This is a real cache-control defect. Exposure of one user's detailed response to another requester requires an intermediary cache that stores and reuses this response as described; no such cache was inspected, so the claimed disclosure is conditional rather than confirmed.

### Bug 9: Security architecture claims do not match current configuration and CI

**Verdict: VALID**

`docs/SECURITY_ARCHITECTURE.md:9` gives Argon2 parameters that differ from the current defaults at `backend/app/config.py:54-61`. `docs/SECURITY_ARCHITECTURE.md:94` says automated dependency scanning is not configured, while `.github/workflows/ci.yml:45-54` runs `pip-audit` and `.github/workflows/ci.yml:315-320` runs `npm audit`. These are material stale statements with the locations cited by the original report.

### Bug 10: Documentation overstates the enforced CI coverage threshold

**Verdict: VALID**

`docs/TESTING_STRATEGY.md:139` and `docs/CI_CD_PIPELINE.md:46` state an 85% combined threshold. The actual CI command uses `coverage report --fail-under=65` at `.github/workflows/ci.yml:212-215`. The mismatch is direct and could lead reviewers to overestimate the enforced minimum.

## Significant findings missed by the original report

### Review finding 1: Request-body limit trusts Content-Length and does not enforce a streaming cap

**Verdict: VALID**

**Location:** `backend/app/main.py:155-170`; concrete unbounded read at `backend/app/routers/admin.py:1505-1513`.

The middleware rejects oversized bodies only when a `Content-Length` header is present (`main.py:158-168`). Its comment says a streaming read is the authoritative guard, but execution continues directly to `call_next` at line 170; no streaming byte counter is implemented there. The admin challenge-file endpoint reads the entire uploaded file into memory at `admin.py:1511` and only checks the 512 KiB limit after the read at lines 1512-1513. A chunked request without `Content-Length` can therefore bypass the middleware's early size check and cause the endpoint to buffer the full file before rejecting it. The endpoint requires step-up authorization, which limits who can exercise that specific path; a reverse proxy may also impose a limit, but deployment configuration was not verified. This is an availability risk and makes the implementation's global request-size guarantee inaccurate.

### Review finding 2: Hidden-test route does not enforce per-level availability

**Verdict: NEEDS MORE INVESTIGATION**

**Location:** `backend/app/routers/levels.py:1544-1578`; output at `backend/app/routers/levels.py:1607-1617`.

The participant route validates that `level_no` is within the configured range, but after checking event membership it does not check the team's current level pointer, a per-level gate, or whether that level is active. `_require_live_event` is the only event-state guard. If the configured runner accepts arbitrary level numbers and exposes meaningful pass counts or diagnostics, a team could invoke tests for unopened levels and gain an oracle. The runner's contract and deployment configuration were unavailable, so this is a concrete missing gate in the route but its competition impact needs confirmation against the intended runner semantics and level policy.

## Overall assessment

The original report is substantially supported. Five findings are valid as written at their core; four identify real issues whose impact or severity is more conditional or overstated; one cannot be resolved without examining the deployed runner. No reported finding was already fixed or a false positive at the audited commit. The most actionable missed source defect is the absent streaming request-size enforcement, especially the post-read size check on the admin multipart upload. This review did not validate operational mitigations in deployment, execute test suites, or inspect restricted challenge content.
