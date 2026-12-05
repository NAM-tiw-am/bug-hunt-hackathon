# REM-002 / AUD-038 — Participant API and Ground-Truth Process Isolation

**Document type:** Implementation specification  
**Status:** Implementation-ready plan; verify all facts against the target branch before coding  
**Priority:** P0 / CRITICAL  
**Implementation lead:** Devansh (new assignment)  
**Security/deployment decision owner:** platform owner (preserve this existing owner authority; Devansh coordinates and implements approved decisions)  
**Canonical finding:** `REM-002` in `scripts/findings/REM-002.json`  
**Related finding:** `AUD-038` in `docs/audit/issue-registry.md`  
**Primary implementation PR:** to be opened by the REM-002 orchestrator on its own branch  

---

## 1. Executive intent

The challenge ground truth is the answer key: planted bug identities and locations, scoring values, aliases, flag hashes, hidden-test material and revision history. A participant must never gain access to this information, including by exploiting a bug in a participant-facing endpoint.

The current protection is incomplete. PostgreSQL roles separate ordinary `app_api` queries from the `gt` schema, but the participant-facing API process also loads or can load the privileged GT credential and mounts staff/admin routes that use it. A compromise of code running in that process therefore has a path to the GT credential. The trust boundary is still the process, not just the SQL grants.

**The required outcome is structural isolation:** the process that accepts participant requests must neither possess GT credentials nor import/register GT-authoring modules. Evaluator reads and GT authoring must run in separately restricted processes with separate credentials. Staff/admin routes and bundles must not be served as part of the participant application surface. The separation must be enforced by startup configuration, routing, database privileges, deployment wiring and tests, not by a checkbox or frontend-only role check.

This is a security boundary change, not a general microservices rewrite. Preserve the current FastAPI/PostgreSQL/job-queue architecture wherever it remains suitable.

## 2. Product and security vision

The vision is recorded across these sources:

- `scripts/findings/REM-002.json`: a participant API app must not import admin/GT modules or receive `DATABASE_URL_GT`; admin/authoring must be a separate service; evaluator access must be read-only; the participant bundle must exclude admin/reviewer code.
- `docs/SECURITY_ARCHITECTURE.md` §13: the process-level credential boundary is an open critical item and must be closed before D1.
- `docs/GROUND_TRUTH_ISOLATION.md`: one GT leak invalidates the competition; version freezing, step-up, hash-only flag storage and participant-safe serialization remain required controls.
- `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` item 9: the evaluator split is a blocker before D1, not an optional post-event cleanup.
- `docs/audit/architecture/architecture-audit.md` §3: the current runtime is API + worker; the API combines participant, review, admin and GT-authoring routes.
- `docs/audit/vision/feature-intent-and-scope.md`: the event's four-level flow, deterministic evaluation, review queue, publication barrier, ledger and audit chain are event-essential. Keep those capabilities working while reducing unnecessary exposure.

Do not interpret an outdated architecture paragraph as proof that the split already exists. Treat source code, deployment manifests and exact-head tests as the evidence.

## 3. Verified starting-point facts to re-check at implementation start

The orchestrator must record the exact base SHA and re-verify every statement below before implementation. File references are navigation anchors, not a substitute for reading the current code.

1. `backend/app/main.py` currently assembles the FastAPI route set and includes participant routers alongside review, admin, admin-level, malpractice and execution routers. The current factory is not yet a participant-only application boundary.
2. `backend/app/routers/admin.py` mixes ordinary admin operations with GT-related handlers. It imports `gt_session` and uses it in ground-truth bug/flag read/write paths. Moving only the import or only the routes is insufficient; inspect all direct and indirect imports.
3. `backend/app/db.py` has an application engine and a GT session/engine accessor. Recent code may build the GT engine lazily, but lazy construction is not isolation if the API process still loads `DATABASE_URL_GT`, imports GT-capable code or can call `gt_session()`.
4. `backend/app/config.py` contains GT credential configuration and the `EVALUATOR_SPLIT` acknowledgment gate. The acknowledgment is an interim warning/waiver, not implementation of the trust boundary.
5. `backend/worker.py` owns the durable job loop and imports evaluator handlers. `backend/evaluator_worker.py` has existed as a separate entry-point wrapper, but confirm whether the deployment actually starts it with a distinct environment and restricted role. A second executable name is not proof of a second credential boundary.
6. The current Compose configuration has historically supplied `DATABASE_URL_GT` to the API as well as the worker and set `EVALUATOR_SPLIT=1`. Confirm the exact current service variables before editing.
7. `backend/app/routers/admin.py` contains the GT-authoring routes and uses the `gt_admin` identity. The existing `gt_admin` role has historically had broader `app` privileges than an evaluator needs. Read `scripts/dev_db.sh`, CI bootstrap, all migrations and the actual grants before creating new roles.
8. `frontend/src/App.tsx` has historically imported participant, reviewer and admin screens into one SPA build. Confirm the current import graph and emitted production assets; hiding links is not bundle isolation.
9. `backend/seed.py` has a `gt_process_split` readiness item. A readiness checkbox alone cannot prove the deployment's process configuration.
10. `docs/GROUND_TRUTH_ISOLATION.md` contains historical statements that may not match the newer lazy-engine code. Update it to describe the final verified implementation, not simply append another optimistic claim.

## 4. Threat model and security invariants

Assume a participant can send arbitrary HTTP requests, manipulate identifiers and payloads, replay requests, inspect all participant-delivered JavaScript/assets, and exploit a vulnerability in any participant-reachable handler or its dependencies. Do not assume the frontend hides a route or that a role check in React is a security boundary.

The following invariants are mandatory:

1. **No GT secret in the participant process.** No `DATABASE_URL_GT`, `gt_reader`, `gt_author`, legacy `gt_admin` credential, GT connection pool or equivalent secret is present in the participant API environment or process configuration.
2. **No GT module path from participant API.** The participant app's import/dependency graph must not import GT session factories, admin GT routers, evaluator handlers or a helper that can materialize a GT connection. A lazy accessor is not enough.
3. **No GT route registration in participant API.** The participant app must fail closed at startup if privileged admin/GT routes are mounted. It must not proxy participant requests to an internal GT service.
4. **Evaluator is read-only against GT.** The evaluator worker uses a dedicated GT reader identity with SELECT-only rights on the required GT objects. It does not have GT INSERT/UPDATE/DELETE/TRUNCATE/CREATE privileges.
5. **GT authoring is isolated.** GT writes occur only through a separate staff/admin authoring process using a narrowly scoped authoring identity. Preserve staff authentication, role policy, tenant scoping, step-up authentication, challenge-version editability/freeze rules and audit behavior.
6. **Least-privilege app access.** Do not retain `gt_admin` broad access to the `app` schema merely because the evaluator needs to update application results. Give the evaluator an application-side identity with only the app-table operations it actually needs. Do not invent grants: derive the matrix from actual SQL and tests.
7. **Participant content stays safe.** Existing serialization allowlists, publication barriers, redaction, hash-only flag storage and answer-key-not-served tests remain intact.
8. **Frontend artifacts are split.** The public participant build must not contain admin/reviewer route modules, screens, source maps or GT-authoring strings. A lazy-loaded chunk still served publicly is not a strong artifact boundary. Prefer a distinct participant build and admin/reviewer build/deployment.
9. **Network and proxy routing are explicit.** Only the intended gateway may route staff/admin requests to the staff API. The participant API must not have an address, route or service credential to call the GT-authoring API.
10. **No self-attested readiness.** The release/readiness check must be backed by deploy-time validation and runtime evidence that the participant process is GT-free and that the required isolated services are healthy.

## 5. Target process and credential model

Implement the smallest architecture that satisfies the invariants. The intended logical split is:

### 5.1 Participant API

Responsibilities: public event pages, participant authentication/session operations, public state/config, challenges and participant-safe files, level gates/workspace/drafts/uploads/submissions, participant results/leaderboard, announcements, and other genuinely participant-safe routes.

Requirements:

- Runs with the application-only database identity required by participant endpoints.
- Has no GT environment variables, settings fields, connection pools or imported GT modules.
- Has no admin/GT router registration and no route to the GT-authoring service.
- Startup fails closed if forbidden GT variables are set, a privileged module is imported, or a privileged router is registered.
- Does not spawn participant-triggered subprocesses with privileged environment values. Review the hidden-test runner and any child process path; if execution is intentionally kept, it must receive a scrubbed environment and no GT or admin secrets.

### 5.2 Staff/admin API

Responsibilities: organizer/admin configuration, roster/account management, stage operations, review and other staff capabilities. Keep existing public API contracts where possible so the admin UI does not need unnecessary endpoint redesign.

Requirements:

- Runs as a separately supervised service and is not mounted inside the participant API process.
- Exposes only staff/admin/reviewer routes; all authorization remains server-side.
- Is placed behind the chosen admin identity proxy (Cloudflare Access or an explicitly approved equivalent) and its own hostname or an equivalently strong gateway route. A shared hostname with a purely frontend route guard is not sufficient.
- GT-authoring endpoints execute only in this restricted process. It may use a distinct GT authoring identity, not the evaluator reader identity.
- Step-up, role matrix, tenant/event scope, idempotency, audit and challenge freeze rules remain enforced by the backend.

### 5.3 Evaluator worker

Responsibilities: consume durable jobs, read GT for matching/flag verification/scoring and write resulting application records through its application-side worker identity.

Requirements:

- Runs separately from both HTTP APIs.
- Uses a dedicated application worker identity and a GT reader identity. The GT reader can SELECT only the minimum GT tables/columns the evaluator uses.
- Does not receive the authoring credential and cannot write or alter the answer key.
- Retains current job-queue semantics: transactionally claimed jobs, leases, bounded retries, dead-letter behavior, idempotent score/ledger operations and publication barrier.
- `evaluator_worker.py` must be a real deployment entry point with a distinct service environment, not just a wrapper that is never used.

### 5.4 GT authoring identity

- Used only by the staff/admin authoring process.
- Grants the minimum SELECT/INSERT/UPDATE privileges required for bug, location, alias, flag and revision operations; do not grant DELETE, TRUNCATE, CREATE or broad schema ownership without demonstrated requirement and explicit owner approval.
- Where a GT authoring transaction also needs `app` challenge-version locking or audit writes, design the transaction/session boundary explicitly. Avoid silently weakening either boundary or pretending two independent SQL sessions are one atomic transaction.
- Prefer deprecating the broad legacy `gt_admin` runtime role after all callers are moved and grants are verified. Do not drop it until deployments and all scripts have migrated.

### 5.5 Seed and migration processes

Seed/migration processes are controlled operator workflows, not HTTP request processes. They may use privileged credentials only in an explicit dev/CI or protected deployment step. They must not pass those credentials into API containers or frontend artifacts. Document which environment can seed GT and how those secrets are rotated.

## 6. Route, code and frontend boundary

Create an explicit router allowlist for each app factory. Avoid a single `main.py` import list that imports all routers before filtering them by role or environment; Python imports happen before registration checks.

At minimum:

- Create separate app factories or entry points for participant and staff/admin APIs.
- Separate the GT authoring handlers from the mixed admin router. Keep safe admin endpoints in the staff API and place GT data operations behind the authoring credential boundary.
- Move shared DTOs and safe domain logic into non-router modules. Do not let participant routers import admin routers to reuse a model or helper.
- Make `db.py` or new database modules process-specific. A participant import should not transitively import a module that reads the GT URL.
- Keep `gt_reader` and `gt_author` settings out of a common default settings object imported by the participant app. If one code repository builds multiple applications, use explicit process-specific settings objects and import boundaries.
- Preserve existing public API paths through a reverse proxy/API gateway if necessary. Route `/v1` path families to the correct process. Ensure the public participant origin has no direct upstream path to the internal authoring service.
- Split frontend entry points or deploy separate build artifacts for participant and admin/reviewer applications. Confirm the actual emitted artifact, not only the source import graph. Add CI scanning that fails if admin/reviewer modules or known GT-authoring strings appear in the participant artifact.
- Staff access must continue to work with browser auth/session refresh. Document exact origin, cookie, CORS, CSRF and proxy-header behavior. Never trust caller-supplied forwarded identity headers without a trusted-proxy contract.

## 7. Database-role and grant design

Before writing grants, produce a table mapping every runtime process to every database role, schema and operation. Trace all SQL in evaluator handlers, GT endpoints, admin operations and seed code.

The intended separation is:

| Runtime | App-schema identity | GT-schema identity | Must not have |
|---|---|---|---|
| Participant API | participant/application role | none | Any GT credential or GT access |
| Staff/admin API | admin application role with bounded app operations | GT author role only where required | Evaluator writer access or unrestricted DB ownership |
| Evaluator worker | evaluator application role | GT reader, SELECT only | GT authoring privileges |
| Migration/seed | operator-controlled migration/seed identity | explicit seed/author role when needed | Long-lived credentials in runtime containers |

Names above describe capabilities, not permission to blindly create roles. Decide whether existing `app_api`, `scheduler` and `gt_admin` can be narrowed or whether new `participant_api`, `admin_api`, `evaluator_app`, `gt_reader` and `gt_author` roles are needed. Preserve the real job/evaluator SQL behavior and make tests assert actual PostgreSQL grants, including default privileges and sequence privileges.

The evaluator currently updates application-side submissions, review states, award claims and ledger records. It therefore needs carefully scoped application write access; do not solve that by giving the evaluator broad GT authoring rights. Likewise, the GT-authoring endpoint may need application-side challenge-version validation and audit writes; model those required operations explicitly.

## 8. Deployment and readiness

Update every runtime/deployment entry point, not just Docker Compose:

- Dockerfile/Compose services and environment blocks.
- `deploy/systemd/` unit files and environment files.
- `scripts/run_dev.sh` and any developer launch helpers.
- CI database bootstrap and grant setup.
- health/readiness probes, deployment runbook, reverse proxy and Cloudflare Tunnel configuration where present.

The production deployment must not start a participant API with `DATABASE_URL_GT`, `EVALUATOR_SPLIT=1`, or an equivalent legacy bypass. Remove the acknowledgment as a way to claim the split is complete. If a temporary local development mode is retained, make it explicit, non-production-only and impossible to mistake for readiness.

Readiness evidence must verify at least:

- participant process environment has no GT secret names/values;
- participant app router list excludes staff/admin/GT routes;
- participant import graph does not load GT database code;
- participant DB role cannot access `gt`;
- evaluator DB role can SELECT required GT data and is denied GT writes;
- authoring DB role can perform intended GT writes and is denied unnecessary privileges;
- service-to-service and proxy routes match the intended deployment map;
- staff operations and participant journeys still function end to end.

A readiness item may report the outcome of these checks. It must not let an operator manually mark the process boundary true when the actual runtime check fails.

## 9. Required tests and evidence

### Static / import-boundary tests

- AST/import-graph test: participant application imports no admin/GT/evaluator DB modules.
- Router registry test: no privileged route path is registered in participant app.
- Settings test: participant settings reject GT URL or forbidden credential variables; participant app can boot without them.
- Frontend artifact scan: participant build contains no admin/reviewer chunk or GT-authoring references.

### PostgreSQL integration tests

- `app_api`/participant role cannot SELECT or mutate any `gt` table.
- Evaluator GT reader can SELECT only required GT tables and cannot INSERT/UPDATE/DELETE/TRUNCATE/CREATE.
- GT author can perform intended writes but cannot perform operations outside the approved matrix.
- Runtime migration tests inspect grants and default privileges; unit tests alone are insufficient.

### Process/runtime tests

- Start participant app in a clean environment with no GT URL and assert full app startup/health.
- Inject a forbidden GT variable and assert fail-closed startup (no warning-only pass).
- Attempt to instantiate the GT engine from participant process and prove the import/call boundary makes it unavailable.
- Verify participant process cannot reach the GT-authoring service via configured network/proxy paths.
- Start evaluator and staff API with their own environment files and prove they use distinct DB identities.

### End-to-end regression tests

- Participant can sign in, read public/level state, save drafts, upload/submit, receive evaluator result and read released results.
- Evaluator can process bug report, flag and L3/L4 jobs using read-only GT access.
- Staff can create/update GT while the challenge version is editable, step-up is enforced, writes are audited, and sealed versions reject changes.
- Staff/reviewer can use existing permitted routes; participant cannot access any staff API capability.
- Publication barrier, hidden-feedback redaction and answer-key-not-served checks continue to pass.

## 10. Rollout and compatibility constraints

1. Inventory active deployment topology and secrets before changing runtime manifests. Never print secret values into logs or docs.
2. Add new roles and services in a backward-compatible preparation step; verify role grants in PostgreSQL.
3. Move evaluator to its read-only GT identity and staff authoring routes to their author identity.
4. Switch gateway routes and frontend origins/builds.
5. Remove GT variables from participant API service configuration and add startup rejection.
6. Verify participant, evaluator and staff journeys against the integrated deployment.
7. Revoke legacy broad grants and retire old runtime secrets only after no service depends on them; rotate credentials according to the deployment runbook.
8. Keep rollback safe: a rollback must not restore the GT credential to the participant process. A code rollback may require the previous isolated service layout, not the previous combined process.

Do not claim zero downtime or production verification without actual deployment evidence. If the current event deployment is single-instance, document the maintenance window and the verified rollback procedure.

## 11. Out of scope

- Replacing FastAPI/PostgreSQL or introducing Kubernetes, Redis, a general microservice platform or distributed service mesh.
- Building a new participant runner/execution product. However, inspect any participant-triggered child process to ensure no privileged environment is inherited.
- Changing scoring formulas, review policy, challenge content or GT semantics.
- Treating frontend authorization as a substitute for backend authorization.
- Adding MFA beyond the approved proxy/step-up policy without an owner decision.

## 12. Owner clarification packet

The orchestrator must ask Devansh one batched set of questions after the baseline review, only for decisions not already answered in repository docs. Include a recommendation for each:

1. **Admin host / identity proxy:** Is a separate admin hostname behind Cloudflare Access already available for D1? Recommendation: use a distinct admin hostname and trusted identity proxy; if unavailable, propose the smallest equivalent gateway isolation and document the deployment prerequisite.
2. **Staff and GT authoring boundary:** Should all staff/admin routes live in one isolated admin API process with a narrow GT-author role, or should GT authoring be a third HTTP process? Recommendation: staff/admin API + isolated evaluator worker, with GT authoring endpoints in the admin process but using a separately scoped GT-author credential; split further only if the threat model or deployment requires it.
3. **Frontend delivery:** Approve separate participant and admin/reviewer build artifacts/entry points. Recommendation: yes; do not rely on lazy chunks on the participant origin.
4. **Existing deployment migration:** Is any live/staging environment currently using the combined API? Recommendation: inventory first and use a planned cutover; never silently retain the old bypass in production.
5. **Role naming/retirement:** Approve new least-privilege role names or reuse existing roles after narrowing grants. Recommendation: create explicit evaluator-reader and GT-author capabilities; retire `gt_admin` only after migration.

Do not pause harmless inventory, tests, documentation or independent implementation while waiting for answers. Do not make an irreversible permission, hostname or production-cutover decision on an invented assumption. Where an answer is unavailable, implement the safe, reversible portion, record the open decision in the decision log and keep the affected deployment gate closed.

## 13. Definition of done

REM-002 is closed only when all are true:

- Participant API has no GT URL, GT credential, GT pool, GT engine import, GT-authoring router or privileged service route.
- Staff/admin API is separate and protected; GT writes occur only there using narrowly scoped authoring rights.
- Evaluator is a separate process with read-only GT access and only required application write access.
- Actual PostgreSQL grants and default privileges are proven by integration tests.
- Participant and staff frontend artifacts are distinct and CI verifies the participant artifact is free of admin/reviewer surfaces.
- Compose, systemd, local launch scripts, CI and deployment documentation all use the same process/credential model.
- Production startup fails closed without the split; `EVALUATOR_SPLIT=1` cannot be used to certify readiness.
- Existing auth, tenant scope, step-up, audit, hidden feedback, scoring, publication and participant journeys pass.
- Two independent fresh-context code-review agents have completed at least two review/fix cycles for every implementation wave with no unresolved blocker/major finding.
- Docs, TODO status and exact-head test/deployment evidence are updated honestly.

