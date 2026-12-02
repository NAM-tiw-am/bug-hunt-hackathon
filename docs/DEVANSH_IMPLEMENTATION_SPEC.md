# Devansh Implementation Specification: Scoring, Evaluation, Admin Console and Integration

**Status:** Implementation specification for the 15 tasks assigned to Devansh in TODO.md. This document is a delivery contract, not evidence that any implementation is complete.  
**Owner:** Devansh  
**Prepared:** 2026-12-02  
**Repository baseline reviewed:** main at 8695670cdea4af6b353c45c0b6345e081d308993  
**Assignment source:** TODO.md entries marked "Assigned to: Devansh."  
**Companion execution prompt:** docs/PROMPT_DEVANSH_IMPLEMENTATION.md

---

## 1. Outcome

Deliver two outcomes as one coordinated engineering programme:

1. A participant can submit meaningful work at all four levels, the platform evaluates it with server-owned rules, every accepted score is explainable and exactly-once, and published totals agree across the ledger, results and leaderboard.
2. An organizer can prepare and operate the four-level event through real, permission-checked admin screens. The console must not imply that a local demo action changed production event data.

The target is not a larger admin dashboard or a more abstract evaluator. The target is a coherent event workflow with demonstrable correctness. A feature is not done because its route exists, a page renders, or CI is green. It is done when the end-to-end behavior and its failure boundaries have evidence.

## 2. Scope and traceability

This specification covers only the 15 open TODO entries assigned to Devansh. It does not take ownership of unrelated open work.

### 2.1 Scoring and evaluation workstream

| TODO item | Required outcome |
| --- | --- |
| P0 / AUD-002 | Level 3 and Level 4 artifact submissions create real award claims and non-zero ledger scores under an owner-approved rubric. Level 3 test results are per ticket. |
| Level 3 side-quest content and rubric | The side quest is versioned, scoreable, visible only at the appropriate level gate, and included in content-readiness validation. |
| AUD-017 / REM-050 | Worker/domain code no longer imports private helpers from HTTP routers. Review decision and status mapping has one source of truth. |
| AUD-021 | A post-publication malpractice penalty refreshes the published leaderboard snapshot without mutating prior ledger entries or creating inconsistent totals. |
| AUD-022 | Evaluator level selection comes only from the persisted server-owned stage/submission relationship. |
| Reviewer claim release | A reviewer can safely release their own active claim; ownership, audit and queue transitions remain correct. |
| E2E worker drain | Journey tests wait on real queue/domain conditions with a bounded timeout and useful diagnostics, not arbitrary fixed sleeps. |

### 2.2 Admin console and end-to-end integration workstream

| TODO item | Required outcome |
| --- | --- |
| AUD-001 | Remove the broken self-service reset route and link unless a new public reset policy is explicitly approved. Continue using the existing authorized admin-assisted password reset. |
| AUD-003 | Route the live Participants screen to the real API-backed page. Keep local-store/demo pages out of production navigation and make their development-only status technically enforceable. |
| AUD-004 | Admins can bootstrap four levels, manage repo options and challenge-version bindings, see team progress, and invoke guarded organizer overrides/auto-submit from the real console. |
| DEC-6 | Role capabilities are driven by a validated YAML or JSON policy file. Organizers/admins are monitor-only for review claim/decision; reviewer actions remain reviewer-only. |
| Admin event-day operations | Wire real malpractice incident operations, manual score adjustments and rescore actions, or hide unsupported mock controls. No local-store action may claim to update a real event. |
| Level 3 side-quest content and rubric | Admin-side authoring/configuration is included in the event setup journey, coordinated with the scoring workstream. |
| AUD-008 | Announcement audience selection is validated and persisted on write; participant/staff read filtering works end to end. |
| AUD-009 | State and config endpoints choose a current level stage for a level-only event, with tenant/event scoping and deterministic selection. |
| AUD-042 | Add rendered React/router tests for the authentication provider, workspace, route guard, Participants and Operations flows. |

The Level 3 side-quest requirement is one shared deliverable. The scoring workstream owns its content/scoring contract; the admin workstream owns the authoring/configuration workflow. Do not create two different side-quest formats.

### 2.3 Explicitly outside this ownership package

Do not silently absorb or close other TODO work, including:

- AUD-006: Option B defect planting, ground truth, hidden tests and A/B parity certification.
- AUD-007: participant handbook and rules rewrite.
- AUD-038 / REM-002: evaluator process and credential split.
- AUD-013 / DB-8: purpose-separated cryptographic keys.
- DB-4 / DB-5 and other database hardening beyond what is strictly required by the assigned features.
- Load-test, backup/restore, venue rehearsal and wider event-readiness evidence.
- Other polish items and audit findings without Devansh ownership.

These may be dependencies or separate release blockers. Report them accurately, but do not mark them complete because this package is complete.

## 3. Source-of-truth hierarchy

At the start of implementation, re-fetch the current main branch and reconcile the documents below against the current source. File/line references in historical audits are navigation hints, not authority.

1. AGENTS.md is binding for repository engineering, security and workflow policy.
2. TODO.md is the current accepted work list and records Devansh's 15 assignments.
3. docs/audit/discovery/confirmed-decisions.md records owner decisions already made. Do not ask the owner to repeat settled decisions.
4. Current database schema, API models, routes, source code and executable tests establish what is actually implemented.
5. docs/SCORING_MODEL.md describes the current v1 scoring contract, but its production score ceilings are provisional and need owner approval.
6. docs/EVALUATION_PIPELINE_DESIGN.md is a draft design note. Use it as a direction and testable proposal, not as proof that its proposed interfaces or model-review features already exist.
7. Audit reports describe evidence at their recorded revision. Re-verify any finding before changing code.
8. If sources conflict, record the conflict and ask the owner when it changes product policy, score outcomes, access rights, irreversible data or event behavior.

The TODO.md re-opened state for AUD-001 and AUD-002 is authoritative for this implementation package. Do not use older closure text in docs/audit/issue-registry.md to suppress the current TODO findings without re-verifying the current code and tests.

## 4. Non-negotiable invariants

Every implementation and sub-agent must preserve these invariants from AGENTS.md:

1. The server owns time, identity, event state, stage progression, eligibility, verdicts and scores. Client-provided fields never select a team's level, change a deadline, or decide an award.
2. Ground truth is a separate trust domain. Participant-facing code and bundles must not expose GT records, answer keys, flag plaintext, hidden tests, scoring secrets or reviewer-only material.
3. The score ledger is append-only. Corrections use linked reversal/adjustment entries; never update or delete historical ledger rows.
4. Award claims are unique at the database level. Evaluation and queue delivery must tolerate retries and at-least-once delivery.
5. Preserve the submission transaction ordering and the existing stage locking/publication barrier.
6. Participant feedback, matched bug codes, reviewer text and points remain hidden until the required release and publication markers are set.
7. Backend authorization is authoritative. A hidden button or client route guard does not replace a server-side role, tenant, event and step-up check.
8. Migrations are forward-only and ordered. Do not edit already-applied historical migrations.
9. Use the shared stable error envelope and avoid account/resource existence leaks.
10. Do not run uploaded challenge code inside the API process. The hidden-test runner remains disabled unless its separately approved isolation gate is satisfied.
11. Do not claim AI/LLM assessment, automated code execution, capacity or production readiness unless it exists and has been measured.
12. Never add real event secrets to source, participant trees, frontend bundles, CI artifacts or logs.
13. Keep the Bug Hunt CTF / Fall Back naming and the documented frontend design direction. Echelon is out of scope.

## 5. Current-state facts to re-verify before implementation

These are the working facts reflected in the current TODO and audit set. Each sub-agent must confirm them against current main before modifying the relevant area.

### 5.1 Evaluation and scoring

- The shared scoring primitives live in backend/app/scoring.py. They include award claim uniqueness, component scoring, ledger insertion and best-member aggregation. Do not create a second scoring ledger or copy this logic into four implementations.
- The current level evaluator is a shared handler in backend/app/evaluator_level.py.
- The level-artifact branch currently creates a review item but no award claims. The review outcome path can therefore accept an artifact while its claimed-unit loop has nothing to pay.
- The admin functional-test result route currently limits accepted submission kinds and does not accept the required Level 3 level-artifact result path.
- The current review rubric records five dimensions, but the implemented review-quality calculation uses root_cause and code_quality. testing and evidence are not currently included in that score.
- The current scorer must not silently give an unknown scoring unit a zero base value and then record a misleading accepted result.
- The current evaluator has a payload/job fallback for level selection. It must be removed in favor of the stored stage ordinal/relationship, failing closed if the stage is not a valid level stage.
- The publication barrier and independent second-review behavior are already important existing mechanics. New human or automated review paths must go through the same review item, ownership and publication rules.

### 5.2 Admin console and API integration

- The API-backed frontend Participants page exists, but the route currently uses a placeholder/local-store twin.
- Several admin pages are seeded from a localStorage demo store. A disclaimer alone is not a production safety control.
- The four-level bootstrap, repo-option, progress and auto-submit operations exist server-side but are not fully called from the live admin console.
- Admin adjustment, rescore and malpractice endpoints exist, but the corresponding Scoreboard/Evaluations/Malpractice pages are mock-backed or have no real integration.
- The announcement form sends an audience field but the backend write model/insert drops it; the read filter already expects an audience.
- The state/config stage queries exclude level-kind stages and may fail on a level-only event.
- The admin password reset page calls a route that is absent from the current auth router. The actual reset mechanism is admin-assisted. Follow the current TODO recommendation: remove the misleading self-service route and link, do not add a new public token-reset flow without an owner-approved policy.

### 5.3 Testing

- Frontend test coverage is currently logic-heavy; rendered components and router integration need a proper test harness.
- The current end-to-end journey needs stronger assertions for the real four-level loop, meaningful participant input, worker completion, scoring and published totals.
- Fixed sleeps make asynchronous worker tests slow and nondeterministic. Tests should observe the state they are waiting for.

## 6. Functional specification: scoring and evaluation

### 6.1 Server-owned evaluation context

Every evaluation must resolve its context from persisted server-owned records:

- submission ID and persisted submission kind;
- stage ID, event ID and tenant ID;
- stage kind and authoritative level ordinal;
- team/participant ownership derived through database relationships;
- frozen challenge version and scoring/rule configuration;
- submission artifact and its verified materialization metadata.

Do not accept a level number from a request body, job payload, metadata document or mutable client state as an authority. A queue payload may identify a submission/job; it must not be the source of truth for the level.

If a submission is not attached to a valid level stage, fail closed with a stable internal/domain error. Do not fall back to Level 1 or derive a default level from a payload.

### 6.2 One shared scoring core

backend/app/scoring.py remains the canonical implementation for:

- award claim creation and uniqueness;
- score component calculation;
- ledger entry creation and idempotency;
- score reversal/adjustment semantics;
- level/team aggregation and best-member rules.

Per-level evaluation modules may decide what evidence is valid and which award units are earned. They must return typed, validated results to the shared scoring layer. They must not independently insert ledger rows or invent their own idempotency scheme.

A small registry/dispatcher is acceptable if it removes duplicated level branching and clarifies dependencies. A four-module evaluator structure described in docs/EVALUATION_PIPELINE_DESIGN.md is a candidate architecture, not a mandate to create abstractions without a measurable benefit. The architecture reviewer must validate the final shape before it expands the surface area.

### 6.3 Manifest-backed award units

The award unit and base-points resolver must be grounded in the frozen challenge version/organizer manifest. Expected unit families include:

- Level 1 and Level 2 bug units, keyed by their canonical bug IDs.
- Level 3 repair-ticket units, keyed by stable ticket IDs.
- Level 4 testing/documentation deliverable units, keyed by stable rubric/deliverable IDs.

Do not hard-code event answers or point values in evaluator branches. Do not infer base points from participant-submitted content. A missing/unknown unit or missing base-points record must fail closed and produce diagnostic evidence for the operator; it must not become an accepted zero-point award.

Use the existing app.award_claims uniqueness path wherever the current schema supports it. Inspect the actual schema and constraints before considering a migration. If a new schema object is genuinely required, use a forward migration with FK/index/upgrade tests and document why the existing model cannot represent the requirement.

For every award unit, retain enough audit provenance to explain:
- which frozen challenge version and manifest revision defined it;
- what evidence/submission artifact established eligibility;
- which evaluation/review result awarded it;
- which component values and rule revision produced the points;
- which actor or evaluator identity caused the decision.

### 6.4 Level 3 per-ticket functional testing

The Level 3 result contract must support ticket-level outcomes. An aggregate test fraction alone is insufficient to determine whether the correct repair ticket passed its discriminating tests.

Requirements:

1. Validate that each ticket belongs to the submission's frozen challenge version and Level 3 stage.
2. Reject unknown, duplicate, missing-required or cross-version ticket identifiers according to the approved test-run protocol.
3. Persist a deterministic per-ticket result record or a schema representation that preserves the same information and is queryable.
4. Derive aggregate test fractions from the stored ticket results; do not accept client-supplied aggregate numbers as truth when per-ticket evidence is available.
5. Apply each ticket's functional-test component once, using the canonical score ledger and claim uniqueness rules.
6. Store who performed/recorded the test, when, against which artifact hash/build and under which hidden-test revision. Do not expose hidden test definitions or expected outcomes to participants before release.
7. Preserve the documented manual two-person test recording protocol unless the isolated runner is separately approved and available. Never describe a manually recorded result as automated execution.

The exact policy for partial credit, per-ticket base points and aggregation must come from the owner-approved scoring decision. The implementation may build the data model and validation around an explicitly provisional policy, but must not publish provisional scores as final.

### 6.5 Level 4 rubric and evidence

Level 4 submissions need explicit scoreable deliverables for tests and documentation. The stored review rubric currently has five axes: functionality, root_cause, code_quality, testing and evidence.

Requirements:

- Identify the exact Level 4 deliverables and stable award unit keys in the frozen event package.
- Validate that the submission artifact contains the expected test and documentation evidence.
- Route the artifact through the human review process and independent second-review rules where configured.
- Map all owner-approved rubric dimensions to the appropriate score components.
- Retain reviewer notes, evidence references, review identity and rule revision in the audit record.
- Prevent an artifact from being accepted as scoreable if its unit mapping or base points are absent.
- Make the resulting ledger entries explainable and reproducible from stored evidence and frozen rules.

Do not quietly change the global v1 weights or use an unapproved formula. The current SCORING_MODEL documents functional_test 0.5, code_review 0.3 and evidence_report 0.2, while its review-quality formula uses root_cause and code_quality. The Level 4 requirement to use testing and evidence dimensions needs an explicit owner-approved mapping. See Section 12.

### 6.6 Review workflow and exactly-once behavior

All evaluator and reviewer decisions must preserve:

- existing legal review-item states;
- active claim ownership and expiry rules;
- mandatory independent second review where applicable;
- prohibition on the same reviewer completing the independent follow-up;
- one terminal decision per review item;
- one ledger component per award unit/component/revision as enforced by the database;
- rejection/duplicate/reversal semantics already present in the scoring implementation;
- stage publication barrier and audit transaction behavior.

An LLM or agent must never directly write a ledger row or bypass the review queue. The current owner decision keeps AI assessment out of v1. Do not introduce model APIs, prompts, external network calls, agent verdict authority, model costs or model secrets as part of this scope unless the owner explicitly changes that policy.

### 6.7 Review claim release

Add an explicit release/unclaim operation for the active reviewer claim.

Authorization and behavior:

- The current claimer may release their own active claim.
- A supervisor override is only permitted if an existing confirmed role/policy grants it; do not invent a new supervisor privilege.
- A different reviewer cannot release someone else's claim.
- A decided, published or otherwise terminal item cannot be reopened by this endpoint.
- Clear claim owner and claim timestamp atomically and return the item to the appropriate open state.
- Add an audit record with actor, item, event/stage scope, reason and request context.
- Make repeated release requests safe and return an intentional state error or idempotent response.
- Expose the action in the reviewer queue/detail UI only to the current claimer.
- Test foreign reviewer, no active claim, expired claim, already decided, publication race and successful release.

### 6.8 Post-publication malpractice penalty and leaderboard

The backend malpractice router already applies audited ledger penalties. When a penalty changes a stage that has already been published:

- append the penalty entry to the immutable ledger;
- use the same canonical snapshot refresh mechanism used by other post-publication corrections;
- ensure the snapshot refresh is ordered after the committed ledger change;
- preserve idempotency if the request or job is delivered more than once;
- do not mutate historical score entries or silently rebuild unpublished stages;
- ensure the participant results endpoint, organizer view and leaderboard agree.

Test the complete flow: incident -> authorized decision -> penalty ledger row -> snapshot refresh -> results total and leaderboard total. Include duplicate delivery and a penalty on an unpublished stage.

## 7. Functional specification: admin console and integration

### 7.1 Production vs preview boundary

The production console must only expose controls backed by real API state and behavior.

- Route /admin/participants to the API-backed Participants page.
- Do not mount the local-store ParticipantsTeams twin as the live page.
- Local sample pages/data may remain as explicit development previews, but their routes and imports must be unreachable in a production build.
- Apply the same treatment to mock-backed Overview, Evaluations, Scoreboard, Malpractice, Infrastructure demo charts, EventConfig, AdminAccounts and NotificationCentre.
- A warning banner is not enough. Use a build-time/dev-only route boundary and verify production build output/navigation cannot reach local-only controls.
- Replace Overview quick actions that point at mock pages.
- A UI action must report success only after the corresponding API operation succeeds. On a failed request, display the error and preserve the prior server-backed state.
- Do not delete a useful placeholder if it can be safely retained as a dev preview. Do not imply it is a production module.

The exact list of retained preview pages should be confirmed with the owner if that choice changes visible product scope. The safe default is to hide unfinished pages from production navigation and retain them only in a development preview.

### 7.2 Participants page

The real Participants page must be routed and fully usable with its existing backend contracts.

Acceptance:
- /admin/participants resolves to the API-backed Participants page.
- The page loads the current selected event/team roster from the server.
- Registration, movement, removal and admin-assisted password reset actions call their real endpoints.
- Loading, empty, validation, authorization, server-error and retry states are rendered.
- The frontend never shows fake success from localStorage.
- Navigation and quick links resolve to the real page.
- Component/router tests assert the rendered page calls the expected API and displays its returned data.

### 7.3 Four-level setup and operations

The real Setup and Live Operations surfaces must support the backend four-level API family without requiring manual API calls or opaque ID copying.

Setup workflow:

1. Resolve the selected event from the authenticated admin context.
2. Validate prerequisites and show the current level-stage/bootstrap state.
3. Bootstrap the four level stages with an explicit confirmation and an idempotent retry path.
4. Create or edit repo options through the real API.
5. Bind each scoreable option to a frozen challenge version.
6. Show scoreability as a server-derived state, including a clear explanation when an option is not yet scoreable.
7. Show the progress matrix for teams and levels using real API data.
8. Configure the Level 3 brief/rubric through the same versioned challenge-content contract used by the evaluator.
9. Show readiness blockers for missing content, rubric, score-unit mappings or challenge-version bindings.

Live Operations workflow:

- Show actual stage and team progress state.
- Show relevant worker/auto-submit state and failures from the real API.
- Provide organizer override and auto-submit actions only where the backend authorizes them.
- Require reason and fresh step-up where the API requires it.
- Make destructive or score-affecting actions explicit, scoped, and confirmed.
- Display server outcome and audit reference after success.
- Do not show a successful action if the API rejected it or timed out ambiguously.

Do not make an event scoreable solely because a frontend dropdown says it is scoreable. The server must enforce repository scoreability and frozen-version constraints.

### 7.4 Role matrix (DEC-6)

DEC-6 is already approved. Do not ask the owner to re-answer it.

- Role capabilities must be easy to adjust through a YAML or JSON policy file.
- Organizers and admins are monitor-only for reviewer claim/decision actions.
- Reviewers retain the claim/decide permission.
- Authorization lives in backend dependencies/services, not duplicated one-off checks in routers.
- The frontend reflects the same capability policy for usability, but the backend is authoritative.
- Validate the file at startup: unknown role, duplicate action, malformed schema or unsupported permission must fail closed.
- Tests prove organizer/admin claim and decision attempts return 403 through the API even if they bypass the frontend.
- Tests prove reviewers can still use their intended workflow.
- A role config change must have a documented reload/restart behavior. Do not create live-editable permissions unless the owner explicitly requests that capability.
- Do not invent a general policy engine if a small declarative role/action map meets the requirement.

A separate emergency/break-glass override is not implied by DEC-6. Keep it disabled unless the owner approves its role, expiry, reason, step-up and audit semantics.

### 7.5 Real admin event-day operations

The live console must wire the existing backend capabilities:

- incident list, detail, status and notes;
- warning action;
- confirmed penalty action;
- manual adjustment;
- supported rescore operation.

Before exposing each action, verify the current endpoint contract, role requirement, event/tenant scope, step-up rule, request fields, audit behavior and response semantics.

Requirements:
- no localStorage source of truth;
- require a reason where the backend or event policy requires one;
- require confirmation for score-affecting operations;
- present the team/submission/stage and expected effect before sending;
- append ledger adjustments/reversals rather than changing ledger history;
- protect against duplicate button submissions and retries;
- refresh score/results queries only after a successful server response;
- display the returned audit or operation reference where available;
- do not grant broader API permissions merely to make a button work.

If the action cannot be safely integrated within this package, remove it from production navigation and record the operator fallback. Do not invent a client-side approximation.

### 7.6 Password reset path (AUD-001)

Use the account model already documented in AGENTS.md and the current TODO:

- Remove the broken /admin/admins/reset page route and the AdminLogin link to it.
- Do not add a public reset-token or email-based self-service flow.
- Keep the existing admin-assisted password reset endpoint and UI action for authorized staff.
- Explain that a staff member who needs a reset must ask another authorized admin.
- Add a router/navigation regression test proving the broken route and link are absent.
- Keep reset authorization, step-up and audit behavior on the backend.
- Verify the reset operation does not log raw passwords or reset tokens.

### 7.7 Announcement audience

- Add a validated audience field with the supported values all, participants and staff.
- Persist it in the same write transaction as the announcement.
- Keep backward compatibility for old requests by using the approved default of all.
- Reject unsupported values with the stable API error envelope.
- Ensure participants only see all/participants and authorized staff see the allowed staff audience according to the existing read-side policy.
- Preserve tenant/event scope.
- Test creation through the HTTP API, database persistence and reads as participant and staff. A SQL-seeded test alone is insufficient.

### 7.8 Level-only state/config

- Determine the active/current stage from the event's stage records.
- If a classic stage exists, preserve the existing behavior.
- If the event is level-only, select a current level stage according to an explicit deterministic ordering/state rule.
- Preserve tenant and event scope on both selectors.
- Do not use client-provided level IDs to choose the stage.
- Define and test behavior for no stages, all stages terminal, multiple active stages and malformed state.
- Ensure GET /v1/state and GET /v1/config agree on the selected stage for a level-only event.
- Verify the frontend workspace can read runner_enabled/config without a 404. Keep the runner disabled unless independently approved.

### 7.9 React rendered-test harness (AUD-042)

Add the smallest compatible rendered test stack for the existing frontend project. Verify package versions, test runner and existing npm scripts before adding dependencies.

Required first coverage:
- AuthProvider session restore, refresh failure and account change/cache isolation;
- LevelWorkspace loading, error/retry, submit pending/failure, role/gate/deadline states;
- admin route guard for anonymous, participant, reviewer, organizer and admin roles;
- Participants page with real API responses, empty state, validation and failure states;
- Operations page actions with authorization, step-up and server failures;
- real admin route/navigation selection versus dev preview route selection.

Tests must assert user-visible outcomes and API interactions. Do not snapshot every DOM node or mock all business logic. Add MSW or request mocks only where they preserve the contract boundary. Keep backend permission and database tests as the final authority.

## 8. Cross-workstream contracts and dependency order

The workstreams can be parallelized only after the shared contracts are agreed.

| Order | Dependency | Why |
| --- | --- | --- |
| 0 | Current-main inventory and owner decision packet | Prevent stale assumptions and unapproved scoring/permission policy. |
| 1 | Award-unit, artifact, review and admin API contract | Frontend needs stable response and error semantics; evaluator and reviewer need a common scoring contract. |
| 2 | Backend evaluation/scoring and admin API | Establish the source of truth before UI integration. |
| 3 | Admin frontend and reviewer UI | Consume verified API contracts; never create alternate local state. |
| 4 | Render tests and joined E2E | Verify actual routes, API, workers, ledger and publication. |
| 5 | Independent review and exact-head verification | Catch security, architecture, concurrency, docs and content regressions. |

### Required interface between workstreams

- Evaluation exposes typed, testable outcomes and stable status/error states.
- Review operations expose ownership-aware claim/release/decision responses.
- Admin APIs expose capability and state fields the UI can render without reconstructing business policy.
- Challenge content is versioned and frozen before scoring. The evaluator reads the frozen version.
- The admin setup UI never edits the active scoring policy in-place after the stage is frozen.
- All score-affecting actions use canonical ledger/snapshot paths.
- The E2E journey consumes public/participant-safe data and uses organizer credentials only for authorized setup and result recording.

## 9. Sub-agent operating model

Use sub-agents to create independent specialist work packages, not to fragment ownership or allow conflicting writes. The lead agent remains accountable for the integrated implementation and all decisions.

### Recommended agent roles

| Agent | Role | Primary ownership |
| --- | --- | --- |
| Lead/orchestrator | Devansh's primary coding agent | Baseline, owner questions, architecture decisions, task allocation, integration, TODO ownership and final verification. |
| Agent A | Scoring domain specialist | AUD-002 award-unit model, shared scoring integration proposal, L3 per-ticket scoring, L4 rubric implementation after approval. |
| Agent B | Evaluator/reviewer lifecycle specialist | AUD-017, AUD-022, reviewer unclaim, AUD-021 snapshot propagation, worker-drain helper. Avoid overlapping edits to scoring core owned by Agent A. |
| Agent C | Admin API/security specialist | AUD-001, AUD-004 backend contract, DEC-6, AUD-008, AUD-009 and admin action authorization. |
| Agent D | Admin frontend specialist | AUD-003, AUD-004 UI, real event-day operation screens and removal/gating of mock routes. |
| Agent E | Test and integration specialist | AUD-042 render harness, stack-level four-level journey assertions, joined scoring and admin integration tests. Coordinate test-file ownership with implementation agents. |
| Agent F | Independent reviewer / red team | Read-only review of the final diff, trust boundaries, scores, role bypasses, ledger invariants, concurrency and event usability. |

If the agent environment supports independent worktrees/branches, isolate each writing agent. If it does not, run the roles sequentially and use read-only parallel analysis only. Never pretend an agent ran when the platform did not spawn one.

### File ownership and conflict prevention

- Agent A owns the scoring contract, award unit resolution, evaluator scoring paths and scoring tests. It must not independently alter the admin UI.
- Agent B owns reviewer claim lifecycle, review decision mapping, worker module boundaries and E2E drain implementation. Agent B must coordinate with Agent A before touching any shared evaluator or scoring file.
- Agent C owns admin backend routes, auth/dependency/config policy, state/config selectors and their backend tests.
- Agent D owns frontend admin pages, routes, API clients and related UI tests.
- Agent E owns new cross-layer E2E and rendered tests, unless a test file is explicitly assigned to an implementation agent. Avoid two agents editing the same test file.
- Agent F is read-only and must not patch the branch. It returns findings with evidence and severity.
- The lead integrates changes, resolves conflicts, updates shared docs and owns final commits/PR.

Each writing agent must return: files changed, findings reproduced, decisions assumed, API/schema changes, tests added/run, risks, open questions and a patch/branch reference. No agent may mark TODO items complete.

## 10. Delivery phases and gates

### Phase 0: Inventory and baseline

- Fetch current origin/main and record the exact SHA.
- Check clean working tree and branch before editing.
- Read AGENTS.md, TODO.md, this spec, confirmed decisions and every relevant audit/design section.
- Inspect all callers and tests for the affected code, not only cited lines.
- Record current behavior with focused reproductions or tests.
- Produce a task-to-file-to-test map.
- Build the owner decision packet in Section 12.
- Do not ask questions whose answers are already recorded in confirmed-decisions.md.

### Phase 1: Contracts and architecture

- Confirm canonical award unit representation and manifest resolver.
- Confirm Level 3 per-ticket result contract.
- Confirm Level 4 rubric-to-component mapping.
- Confirm current admin API contracts and capability policy.
- Decide whether a small evaluator registry/module split is justified. Record an ADR only for a meaningful boundary or policy decision.
- Add or update API/data-model documentation before frontend integration.
- Get owner approval for unresolved score/role decisions.

### Phase 2: Backend scoring and lifecycle

- Implement manifest-backed L3/L4 award claims and non-zero base points.
- Implement Level 3 per-ticket test-results path.
- Implement the approved Level 4 rubric score mapping.
- Remove client/payload level fallback.
- Extract shared helpers from router to domain/service layer.
- Centralize review status/decision mapping.
- Add reviewer claim release.
- Refresh published leaderboard after malpractice penalty.
- Replace fixed-sleep worker drain with condition-based bounded polling.
- Add database-backed, API-level and worker tests for every changed behavior.

### Phase 3: Admin backend and frontend

- Implement/confirm the declarative role matrix and server dependencies.
- Remove the broken reset route/link.
- Wire the real Participants page.
- Hide or dev-gate placeholder admin pages.
- Wire level bootstrap, repo options, scoreability, progress and live operations.
- Wire incident, warning, penalty, adjustment and rescore flows.
- Persist announcement audience.
- Fix level-only state/config selection.
- Add rendered tests for important pages and route guards.

### Phase 4: Integrated tests and quality

- Run backend tests against real PostgreSQL roles where authorization/grants/ledger behavior is involved.
- Run API tests for role bypass, event/tenant scope, step-up and request validation.
- Run worker tests with duplicate delivery, restart, timeout and publication races.
- Run full four-level stack E2E with meaningful submissions and actual scoring assertions.
- Run admin E2E for event bootstrap, Participants, incident operations, announcement audience and level-only event state.
- Run frontend tests and production build.
- Review the actual built frontend bundle and production routes for demo-page leakage.
- Do not use an in-process unit test as a substitute for a joined API/worker/database test where integration is the point.

### Phase 5: Independent review and release

- Run the code-review orchestrator and relevant specialist lenses.
- Address every blocker/major finding or document why it is false with source evidence.
- Verify exact candidate commit CI; do not rely on a previous commit's checks.
- Check docs/API reference/handbook/runbook/README for stale contracts.
- Update TODO.md only for tasks whose complete acceptance criteria are met.
- Keep all unresolved items open and assigned.
- Prepare a summary with evidence and explicit limitations.

## 11. Acceptance matrix

A task is not complete until its evidence exists.

| Item | Minimum proof required |
| --- | --- |
| AUD-002 | L3/L4 accepted artifacts each produce non-zero, correct ledger entries; per-ticket L3 results affect the right unit; L4 approved rubric dimensions affect the intended components; duplicate delivery cannot double-award; results/leaderboard reconcile; publication barrier holds. |
| L3 side quest | Content/rubric belongs to a frozen challenge version; only L3-eligible participants can fetch the brief; no answer keys/hidden tests leak; readiness fails when required content is absent. |
| AUD-017 | Import-boundary test proves worker/domain modules do not import router-private helpers; reviewer/evaluator transition tests prove one status mapping. |
| AUD-021 | Published-stage malpractice penalty produces one ledger row and a refreshed snapshot; participant result and leaderboard match; unpublished-stage behavior is unchanged. |
| AUD-022 | Forged/mutated payload level numbers cannot change candidate selection; malformed/non-level stage fails closed. |
| Reviewer claim release | Current claimer can release, foreign reviewer cannot, terminal/published item cannot reopen, audit row is present, duplicate release is safe. |
| E2E drain | No hard-coded fixed sleep as the completion signal; bounded condition polling returns success when target state is observed and diagnostic failure on timeout. |
| AUD-001 | Broken self-service route/link absent; admin-assisted reset remains tested and authorized; reset secrets do not leak. |
| AUD-003 | Production route mounts real Participants page; demo pages are unreachable in production; local fake data cannot masquerade as live data. |
| AUD-004 | Organizer completes bootstrap/configuration/progress/override/auto-submit workflow via UI; API authorization and audit protections remain enforced. |
| DEC-6 | Validated data-driven config; organizer/admin review claim and decision attempts return 403; reviewer workflow passes; malformed config fails closed. |
| Admin event operations | Malpractice, adjustment and rescore use real endpoints; correct role/step-up/reason/event checks; server failure does not show success; totals refresh from server. |
| AUD-008 | API-created audience persists; participant/staff visibility matches policy; invalid audience rejected. |
| AUD-009 | Classic event behavior unchanged; level-only event state/config works; no-stage and multi-stage edge behavior is tested. |
| AUD-042 | Rendered tests cover named providers/pages/route guards and meaningful loading/error/permission states; tests fail when wiring breaks. |

## 12. Owner clarification packet

The implementation lead must present these questions to Devansh before coding the affected policy paths. Ask them together in one concise decision packet. Continue independent, non-policy-sensitive work while awaiting answers. Do not repeatedly ask for decisions already documented.

### Q1. Level 3 scoring units and points

For each Level 3 repair ticket, should the unit receive a fixed base-point value from the frozen organizer manifest, with functional-test credit calculated per ticket? Confirm the per-ticket partial-credit rule and the approved Level 3 total maximum.

**Safe recommendation:** one stable award unit per repair ticket, explicit manifest points, per-ticket test fractions, and canonical component scoring. Do not publish production max_points until approved.

### Q2. Level 4 rubric-to-score formula

The current v1 scoring model allocates 0.5 functional_test, 0.3 code_review and 0.2 evidence_report. The review form records functionality, root_cause, code_quality, testing and evidence, but testing/evidence do not currently influence the review formula.

Choose the intended mapping:
- Preserve the three existing ledger components and define how all five rubric axes contribute to code_review/evidence_report; or
- Approve separate testing/evidence ledger components and specify their weights, ensuring all component weights sum to 1.0.

Also approve Level 4 deliverable units and the production level maximum.

**Safe recommendation:** preserve the three component families and current event weights unless there is a deliberate event policy change. Do not silently turn a draft formula into a production policy.

### Q3. Manual adjustment and rescore authority

Which roles may submit manual score adjustments and rescore operations? Should high-impact changes require a second approver, or is current backend step-up plus reason plus audit sufficient?

**Safe recommendation:** preserve existing backend permissions and step-up checks. Do not broaden role permissions or add two-person policy without approval.

### Q4. Review emergency coverage

DEC-6 makes organizers/admins monitor-only for claim/decision. Is an emergency break-glass decision override required if all reviewers are unavailable?

**Safe recommendation:** no organizer/admin decision override in this delivery. Support reassignment/release of stale claims and document the reviewer staffing fallback. Add a break-glass mechanism only with explicit role, expiry, reason, step-up and audit approval.

### Q5. Placeholder pages in production

For mock-backed Overview, Evaluations, Scoreboard, Malpractice, Infrastructure charts, EventConfig, AdminAccounts and NotificationCentre, should unfinished pages be removed or retained behind development-only preview routes?

**Safe recommendation:** hide them from production navigation and keep them only as dev previews where useful. Wire only those pages with verified real API flows.

### Q6. Level 3 side-quest authoring model

Should organizers create and edit the side quest in an admin editor before freezing the challenge version, or should the initial implementation accept a prepared versioned content package that the admin uploads/selects?

**Safe recommendation:** versioned, pre-event authoring and freeze. Once a level starts, no silent in-place edit; create a new revision with an audit trail. The brief remains Level 3-gated and restricted answer material remains outside participant content.

### Q7. Lead-no-lock policy

The existing policy supports manual and auto_after_grace_s, and the owner decision record says the production choice remains open. Should the admin setup flow expose this setting now, and which production behavior should it default to?

**Safe recommendation:** surface the current policy and validation state, but do not change the default or event behavior until approved.

Do not ask again about:
- DEC-2: both repository options are core to the event and must be prepared.
- DEC-3: the handbook/rules four-level rewrite was approved.
- DEC-6: role abilities must be data-driven through YAML/JSON; organizers/admins are monitor-only for review claim/decision.
- DEC-7: audited, step-up organizer missed-level recovery was approved, with auto-submitted teammates satisfied in the normal progression story.
- DEC-4: the enforced combined coverage gate is documented at 80%; raising it was deferred.

## 13. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Scoring formula invented by an agent | Require owner answer; use manifest and frozen config; block publication when required values are unresolved. |
| Duplicate or concurrent scoring | Database uniqueness, stage locks, idempotency and real PostgreSQL race tests. |
| Participant learns GT or score before release | Separate data paths, participant serialization tests, bundle/content leakage scans and publication-barrier tests. |
| Admin UI claims false success | Remove local store from production, wait for API success, test request failure and stale-state behavior. |
| Frontend bypasses RBAC | Backend 403 tests using direct requests, including organizer/admin role. |
| Sub-agents overwrite one another | Named file ownership, isolated branches/worktrees when available, lead-controlled integration. |
| Draft design mistaken for approved policy | Mark draft proposals, ask owner, add ADR/decision record for any approved change. |
| Green unit suite masks broken journey | Joined PostgreSQL/API/worker/frontend E2E and explicit ledger/publication assertions. |
| Unrelated TODO items disappear | Only edit the assigned items; preserve historical notes, ownership and all unassigned work. |

## 14. Definition of done

This assignment package is complete only when:

1. All 15 assigned TODO tasks have a disposition backed by the acceptance matrix.
2. Any unimplemented or policy-blocked item remains unchecked, clearly assigned and explained.
3. Scores are correct, traceable, exactly-once and consistent across ledger, results and leaderboard.
4. The actual organizer flow works through the live admin UI without local mock state.
5. Server authorization, tenant/event scoping, step-up and audit behavior are covered by API tests.
6. Important frontend routes/components have rendered tests.
7. Worker and four-level E2E tests are deterministic and exercise the actual joined stack.
8. Backend tests, frontend tests/build and exact-head CI pass.
9. Independent security, architecture, implementation, test and production-readiness reviews have no unresolved blocker/major finding.
10. Relevant docs and TODO.md match the implementation.
11. Changes are committed on a feature branch and pushed. Follow AGENTS.md: no rebase, no force-push, no claiming completion before the remote CI for the exact pushed commit is green.
12. The final report states what changed, what was tested, what evidence exists, what questions were answered and what remains open.

The event is not automatically READY when this package is complete. Unassigned launch blockers such as evaluator process isolation, Option B certification, load testing, backup/restore, production secrets and venue rehearsal remain separate gates.
