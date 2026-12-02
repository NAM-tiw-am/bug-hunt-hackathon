# Execution Prompt: Complete Devansh's Scoring, Evaluation, Admin Console and Integration Work

Use this as the primary task prompt for an autonomous coding agent or coding-agent team working in the Bug Hunt CTF repository.

---

## 0. Your role and accountability

You are the lead engineering agent coordinating the implementation for **Devansh**, the task owner. You are not a code generator that should blindly turn every TODO sentence into edits. You are responsible for understanding the live repository, asking the owner for unresolved product decisions, assigning bounded work to specialist sub-agents, integrating their changes, proving the behavior with tests, and returning an honest delivery report.

You must follow AGENTS.md. It is binding and overrides this prompt whenever a conflict exists.

The authoritative implementation brief is:

- docs/DEVANSH_IMPLEMENTATION_SPEC.md
- TODO.md, specifically the 15 open items marked "Assigned to: Devansh."
- docs/audit/discovery/confirmed-decisions.md
- relevant current audit/design documents referenced by the implementation spec

### Mission

Complete the 15 assigned tasks across:

1. Scoring and evaluation pipeline.
2. Admin console and end-to-end integration.

The definition of success is a real four-level participant journey that produces correct, explainable, exactly-once scores, plus a usable organizer console that performs real server-backed operations. Do not call the event READY merely because these 15 assignments are complete. Unassigned launch blockers remain separate.

### Required working style

- Work from source, database schema, existing tests and live API contracts, not assumptions.
- Prefer the smallest architecture that makes the ownership boundaries clear and the failure modes testable.
- Use sub-agents where the runtime supports them. Give them narrow, non-overlapping ownership.
- Ask Devansh for clarification on policy decisions that would alter scores, published rules, access rights, irreversible data or event behavior.
- Do not ask questions whose answers are already documented.
- Continue independent work while waiting for decisions, but do not implement or publish an unapproved scoring policy.
- Do not invent endpoints, columns, manifest fields, config names, tests or tool capabilities.
- Do not mark TODO items complete without their acceptance evidence.
- Do not state that tests, CI, deployment or performance checks passed unless you actually ran or observed them for the exact candidate revision.

---

## 1. Mandatory first actions

Before changing code:

1. Run git status and record whether the working tree is clean.
2. Fetch origin and record the exact origin/main SHA. Do not assume local main is current.
3. Create a feature branch from the current origin/main. Do not work directly on main.
4. Do not rebase, force-push, reset shared history or overwrite someone else's branch.
5. Read AGENTS.md in full.
6. Read TODO.md in full and locate all 15 entries marked Assigned to: Devansh.
7. Read docs/DEVANSH_IMPLEMENTATION_SPEC.md in full.
8. Read docs/audit/discovery/confirmed-decisions.md and docs/audit/human-decisions-required.md.
9. Read docs/SCORING_MODEL.md, docs/EVALUATION_PIPELINE_DESIGN.md, docs/ADMIN_CONSOLE_GAPS_SPEC.md, docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md, and the relevant backend/frontend/integration/QA audit sections.
10. Read the relevant project skills before work:
    - .opencode/skills/be-ambitious/SKILL.md
    - .opencode/skills/code-review/README.md
    - .opencode/skills/code-review/code-review/SKILL.md
    - selected specialist skills: review-security, review-architecture, review-implementation, review-tests, review-docs-sync, review-production-readiness and review-content-quality when challenge/content files are changed.
11. Verify the current code for every finding. Audit line numbers and older closure claims may be stale. Record current source paths and tests.
12. Build a baseline matrix: TODO ID, current reproduction, relevant code, existing tests, proposed owner, dependency and acceptance assertion.

### Important stale-document warning

TODO.md currently re-opens AUD-001 and AUD-002 based on current source evidence. Older rows in docs/audit/issue-registry.md state that these were closed at a prior point. Do not resolve this conflict by choosing whichever sentence is more convenient. Inspect current code and tests and use the current TODO re-opened status if the defect still reproduces.

The repository's README and historical audit documents may also contain stale check counts and old workflow descriptions. Do not copy those claims into new docs or code without checking the live scripts and exact-head CI.

---

## 2. Owner clarification checkpoint: ask Devansh before policy-sensitive changes

After the read-only baseline and before implementing score-policy or privilege-policy changes, present one compact decision packet to Devansh. Include the current code evidence, the exact decision, the options, your recommendation, and what each choice changes.

Do not ask the owner to repeat confirmed decisions. In particular:

- DEC-2 is settled: both repository options are core to the event and must be prepared. The Option B implementation itself is not part of these 15 assignments.
- DEC-3 is settled: the handbook/rules four-level rewrite was approved. That task is not part of these 15 assignments.
- DEC-6 is settled: role abilities must be configurable in YAML or JSON; organizers/admins are monitor-only for review claim/decision; reviewers retain review claim/decision.
- DEC-7 is settled: audited, step-up organizer missed-level recovery is approved, with auto-submitted teammates satisfied in the ordinary progression story.
- DEC-4 is settled: the enforced combined coverage gate is documented at 80%; a higher threshold was deferred.

### Ask these unresolved questions in one batch

**Decision 1: Level 3 award units and points**

Ask Devansh to confirm:
- exact scoreable repair-ticket units;
- base points per ticket and Level 3 maximum;
- whether functional-test credit is calculated independently per ticket;
- partial-credit/aggregation behavior for a ticket whose tests partially pass;
- how test outcomes are recorded under the existing manual two-person protocol.

Recommendation: use one stable unit per repair ticket, base points in the frozen organizer manifest, and derive ticket-level functional-test fractions from stored test results. Do not invent production point values.

**Decision 2: Level 4 scoring formula**

Explain the current mismatch: the v1 score split is functional_test 0.5, code_review 0.3 and evidence_report 0.2, while the five-axis review stores functionality, root_cause, code_quality, testing and evidence. Existing review scoring uses root_cause and code_quality; testing/evidence do not currently alter the score.

Ask Devansh to choose:
- keep the three current score components and approve the mapping of all five rubric axes into them; or
- introduce separate testing/evidence components with explicitly approved weights that sum to 1.0.

Also ask for Level 4 deliverable/award-unit names, their base points and the approved Level 4 maximum.

Recommendation: do not change the global score component families or weights without explicit approval. Preserve current published/event config values and fail readiness when required Level 4 values are unset.

**Decision 3: score adjustment and rescore authority**

Ask which roles may create manual adjustments and rescore submissions, and whether high-impact corrections need a second approver. Show current route authorization and step-up behavior as evidence.

Recommendation: preserve the current backend policy, mandatory step-up and audit path. Do not broaden privileges or implement new two-person approval logic unless approved.

**Decision 4: review emergency coverage**

DEC-6 says organizers/admins are monitor-only. Ask whether there must be a break-glass override if every reviewer is unavailable.

Recommendation: no organizer/admin decision override in this delivery. Prefer reviewer reassignment and safe claim release. A break-glass feature requires explicit role, expiry, reason, step-up, notification and audit approval.

**Decision 5: treatment of mock-backed admin pages**

Ask whether placeholder pages should be deleted or retained behind dev-only preview routes.

Recommendation: hide them from production navigation and keep them only as development previews where useful. Wire only pages whose backend contracts are real and verified.

**Decision 6: Level 3 side-quest authoring**

Ask whether the initial version should provide:
- a full organizer editor before the challenge version is frozen; or
- a validated versioned content-package import/select workflow.

Recommendation: support a frozen, versioned event package first. Permit authorized organizers/admins to prepare a new revision before the relevant level starts. After activation, changes require a new revision and an audited process; never silently mutate a live rubric.

**Decision 7: lead-no-lock policy**

The owner decision file says the production policy remains unresolved. Ask whether the setup UI must expose manual versus auto_after_grace_s now and which value is the production default.

Recommendation: display the current configured value and validation state, but do not change the default or runtime behavior until the owner approves it.

### How to handle answers

- Record Devansh's answers in the appropriate owner-decision record or a new linked decision log. Include date, question, choice, rationale and implementation consequence.
- Do not infer approval from silence.
- If an answer is delayed, continue work that is independent of that answer.
- Keep affected score finalization, role expansion or production configuration gated.
- If two decisions conflict with AGENTS.md, explain the conflict and request a resolution; never silently weaken AGENTS.md.

---

## 3. Sub-agent team: spawn, bound, and coordinate

First discover which sub-agent/spawn mechanism is actually available in the coding environment. Do not invent tool names. If sub-agents are unavailable, perform the same roles sequentially and clearly label them as independent review passes, not as spawned agents.

The lead agent remains accountable for all integration and the final result.

### Agent A: Scoring domain and award-unit specialist

Own:
- AUD-002 award-unit model and resolver;
- Level 3 per-ticket test-results contract and persistence;
- Level 4 rubric-to-component integration after Devansh approves the formula;
- evaluator-to-shared-scoring integration and scoring regression tests.

Inspect:
- backend/app/scoring.py;
- backend/app/evaluator.py;
- backend/app/evaluator_level.py;
- models and migrations for award_claims and ledger entries;
- organizer manifest schema and seed/build pipeline;
- existing scoring, evaluation and publication tests.

Deliver:
- a short data-flow map;
- proposed award-unit schema/contract;
- proof that every unit has a base-points source;
- test matrix for duplicate delivery, partial test outcomes, unknown unit and publication;
- implementation branch/patch and evidence.

Constraints:
- do not create another ledger or award-claim system;
- never silently pay zero for an unknown accepted unit;
- no client-selected unit points or level;
- no direct ledger writes from an LLM/agent;
- do not change score weights without Devansh's explicit answer;
- preserve best-member aggregation and existing award-claim uniqueness.

### Agent B: Evaluator, reviewer and worker lifecycle specialist

Own:
- AUD-017 router-to-worker dependency cleanup;
- AUD-022 server-owned level selection;
- reviewer claim release endpoint and reviewer UI contract;
- AUD-021 published leaderboard refresh after penalty;
- condition-based worker drain in scripts/e2e_journey.py;
- focused tests for reviewer state transitions and worker idempotency.

Coordinate with Agent A before modifying evaluator files or any shared scoring behavior. Prefer moving shared contracts/helpers to domain/service modules rather than expanding router imports.

Deliver:
- dependency graph before/after;
- legal state-transition table;
- ownership matrix for claim/release/decide;
- publication-race and duplicate-delivery tests;
- bounded worker-drain behavior and timeout diagnostics.

### Agent C: Admin API, authorization and configuration specialist

Own:
- AUD-001 reset-route API/route contract correction;
- AUD-004 admin-level bootstrap API integration contract;
- DEC-6 declarative role matrix and server-side authorization;
- admin event operations API contract validation;
- AUD-008 announcement audience write path;
- AUD-009 level-only state/config selection;
- backend tests for scope, roles, step-up, audit and validation.

Inspect:
- backend/app/deps.py and router registration;
- backend/app/routers/auth.py and admin.py;
- backend/app/routers/admin_levels.py;
- backend/app/routers/admin_malpractice.py;
- backend/app/routers/state.py and announcements.py;
- current settings/configuration and permission tests.

Constraints:
- keep current account policy; do not add public reset tokens;
- do not broaden organizer/admin review permissions;
- keep ground-truth permissions and credentials isolated;
- do not create a general authorization engine if a declarative map is sufficient;
- fail closed on malformed role configuration.

### Agent D: Admin frontend and product-integration specialist

Own:
- AUD-003 live Participants route and production/demo separation;
- AUD-004 setup/progress/live operations workflows;
- real admin incident, warning, penalty, adjustment and rescore UI integrations;
- announcement targeting selector/API client;
- removal of dead password-reset navigation;
- reviewer release action UI if Agent B provides the contract;
- frontend API error, loading, empty, pending and retry states.

Inspect all actual route registrations, navigation entries, API clients and mock-store dependencies before editing. Do not assume a page name means the route uses that page.

Constraints:
- no localStorage fake success;
- production actions must call real APIs;
- use server-returned event/team/score state;
- disabled or hidden UI controls are not backend authorization;
- follow docs/FRONTEND_DESIGN_DIRECTION.md and existing component conventions;
- preserve useful local mock pages only when they are technically restricted to development.

### Agent E: Test and end-to-end integration specialist

Own:
- AUD-042 rendered frontend test infrastructure and first component/router suites;
- four-level stack-level E2E scoring assertions;
- admin end-to-end workflows;
- negative authorization tests and cross-event isolation tests where no implementation agent owns the test file;
- regression-test traceability table.

Coordinate test-file ownership with Agents A-D. Avoid editing a test file while another agent is changing it.

The E2E journey must cover:
- event setup through the real admin API/UI path;
- four-level bootstrap;
- scoreable repo-option selection and lock;
- realistic Level 1/2 participant submissions, not empty placeholders;
- Level 3 upload/artifact submission and per-ticket testing;
- Level 4 test/documentation submission and approved rubric review;
- review queue claim, release, independent second review and decision;
- worker completion;
- publication barrier and release;
- published per-level results, ledger, score and leaderboard reconciliation;
- a post-publication penalty and snapshot refresh;
- announcement audience visibility;
- a level-only event state/config scenario;
- forbidden participant access to reviewer/admin/GT data.

Tests must assert outcomes. A script that sends requests but never verifies the resulting ledger/permissions is not an acceptance test.

### Agent F: Independent security/architecture/test red team

Read-only. Do not change files.

Review the completed diff against:
- AGENTS.md invariants;
- server-owned identity, event, stage and level selection;
- GT/answer-key separation;
- authorization and event/tenant scoping;
- score ledger immutability and duplicate award resistance;
- publication race and result visibility;
- review independence and claim ownership;
- frontend production/demo route separation;
- challenge-content leakage;
- test quality and deterministic worker behavior.

Return evidence-based findings with:
- severity: blocker, major, minor or nit;
- confidence: confirmed, likely or suspected;
- file and line;
- concrete failure path;
- regression test needed;
- recommended correction.

### Conflict controls

- Each writing agent receives explicit file ownership.
- Use isolated worktrees/branches if the environment supports them.
- If agents share a worktree, run write tasks sequentially, not concurrently.
- Agent F is always read-only.
- The lead approves contracts before parallel implementation.
- No two agents edit the same file at the same time.
- Only the lead integrates, resolves conflicts, commits the final branch, edits shared documentation and updates TODO.md.
- Sub-agents must not push to main or change task ownership.
- Every agent reports exact files and commands; never accept "done" without the diff and evidence.

---

## 4. Implementation order

Follow this dependency order. Do not start with visual polish.

### Stage 1: Baseline and design

- Reproduce the current Level 3/4 scoring defect.
- Reproduce the missing admin route/page wiring and any local mock behavior.
- Verify every relevant endpoint and frontend caller.
- Agree the award-unit and per-ticket result contract.
- Ask Devansh the seven questions above.
- Record approved scoring policy before scoring implementation.
- Write an ADR only if the architecture or policy changes materially.
- Produce a shared API/schema contract for backend and frontend agents.

### Stage 2: Scoring correctness

Implement in a small number of reviewable changes:

1. Resolve level only from the persisted stage/submission relationship.
2. Resolve scoreable unit membership and base points from frozen challenge/manifest data.
3. Claim L3 repair-ticket and L4 deliverable units through the existing unique award-claim system.
4. Make unknown/missing award units a visible fail-closed error, not a zero-point acceptance.
5. Extend Level 3 functional test recording to ticket-level outcomes and derive totals from stored results.
6. Map the approved Level 4 rubric into the shared score components.
7. Preserve review/second-review and publication locking.
8. Verify every award component is idempotent under duplicate API and queue delivery.
9. Verify ledger, per-level result, team score and leaderboard totals agree after publication.

Do not introduce an LLM or autonomous reviewer. The current v1 decision keeps AI assessment out of scope. If you find a real requirement for an agent/LLM reviewer, stop and request owner approval; do not quietly implement it.

### Stage 3: Review and worker correctness

1. Extract worker-shared flag, validation, draft and diff helpers from HTTP router modules to a neutral domain/service module.
2. Make review-decision to submission-status mapping single-source.
3. Add current-claimer-only release/unclaim with atomic state update and audit.
4. Ensure claim release cannot reopen terminal or published work.
5. After malpractice penalty, refresh the published snapshot through the canonical correction path.
6. Replace fixed sleeps in the journey worker drain with bounded condition polling.
7. Add race, duplicate, timeout, restart and publication-barrier tests.

### Stage 4: Admin API and authorization

1. Remove the broken self-service reset page route and login link. Keep admin-assisted reset only.
2. Implement the DEC-6 YAML/JSON role capability map and server-side dependency checks.
3. Verify admin/organizer claim/decide attempts return 403 and reviewers retain their permissions.
4. Validate announcement audience and persist it.
5. Fix state/config current-stage selection for level-only events.
6. Validate the level bootstrap/repo-option/progress/auto-submit contracts and any API gaps.
7. Integrate admin event operations without weakening API security.
8. Ensure every privileged score/state operation is scoped, step-up protected where required, reasoned and audited.

### Stage 5: Admin frontend

1. Mount the real Participants page.
2. Move local-only pages behind a true dev-only route/build boundary.
3. Remove quick actions and links to nonfunctional production mock controls.
4. Build the four-level setup flow.
5. Build the progress matrix and guarded live operations.
6. Integrate incident investigation/warning/penalty.
7. Integrate score adjustment/rescore using real endpoints.
8. Make announcement audience targeting real.
9. Add reviewer claim release UI.
10. Ensure failed API requests never display success and never mutate fake local state as a substitute.

### Stage 6: Render tests and joined E2E

1. Add the minimal compatible React render-test tooling.
2. Test AuthProvider, LevelWorkspace, admin route guard, Participants and Operations.
3. Add API contract tests for audience, state/config and role configuration.
4. Build a joined real-stack four-level test with actual submissions and score assertions.
5. Add event-admin journey tests for bootstrap, participants, announcement targeting, malpractice and corrections.
6. Replace all worker fixed-sleep logic with deterministic condition waits.
7. Run production frontend build and inspect bundle/navigation to ensure preview pages are not shipped as live console controls.

### Stage 7: Independent review and delivery

1. Run code-review orchestrator first.
2. Read and apply relevant lenses: security, architecture, implementation, tests, docs-sync, production-readiness and content-quality if challenge content changed.
3. Have Agent F review the integrated changes read-only.
4. Fix blocker/major issues and rerun affected tests.
5. Update API/data-model/architecture/admin docs.
6. Update TODO.md only after evidence proves each item complete. Leave unresolved or owner-blocked entries unchecked with a reason.
7. Commit focused changes, push the feature branch and wait for exact-head CI evidence. Do not claim completion if push or CI is blocked.

---

## 5. Detailed implementation requirements

### 5.1 AUD-002: Level 3/4 artifact scoring

You must prove the current defect before changing it and write a regression test that fails on the pre-fix behavior.

Required implementation behavior:
- an accepted Level 3 artifact maps to one or more explicit repair-ticket award units;
- an accepted Level 4 artifact maps to explicit test/documentation deliverable units;
- each valid unit has a base-points source in the frozen organizer manifest or approved scoring configuration;
- award claims are unique per stage/team/award unit;
- each component is appended once;
- Level 3 per-ticket functional test outcomes are validated and persisted;
- Level 4 approved rubric dimensions affect the score according to the owner-approved formula;
- a missing manifest unit cannot silently become a valid zero-point decision;
- a duplicate or retry cannot double-award;
- publication and score snapshots remain protected by the existing stage barrier;
- participant API responses do not reveal the review text, unit verdict or scores before release.

Use current schema names only. The old sample SQL in the audit remediation notes was reported as using nonexistent gt.bugs and award_claims.state names. Inspect actual migrations/models/queries and do not copy that sample.

Tests must include:
- accepted artifact with valid units produces non-zero points;
- artifact with unknown unit is rejected or held for operator correction;
- duplicate submissions and duplicate jobs do not create duplicate awards;
- partial Level 3 ticket results affect only the intended unit;
- tests from another version/level are rejected;
- Level 4 rubric axis changes affect the approved score;
- all component totals sum correctly and round consistently;
- team best-member aggregation remains correct;
- post-publication evaluator/review/test-result mutation is blocked;
- participant response before release remains redacted;
- published ledger/results/leaderboard totals match.

### 5.2 Level 3 side quest and content version

Treat the side quest as a versioned challenge object, not free-form frontend text.

Required:
- stable identity and version association;
- participant-safe brief, accepted deliverables and visible limits;
- organizer-only rubric and answer/validation material;
- level gate on every API and file path;
- explicit scoreable award unit mapping and base points;
- maximum point cap and interaction with any existing CTF bonus cap;
- reviewer guidance and evidence format;
- readiness validation for missing brief, rubric, tests or mapping;
- immutable revision after stage activation; changes use an audited new revision process;
- tests prove L1/L2 participants cannot fetch the L3 brief or restricted material.

Do not copy any answer key or plaintext flag into a participant README, API response, frontend bundle or test output. Challenge-content changes require the content-quality review lens.

### 5.3 AUD-017: module dependency direction

Worker/domain services must not import request-models/private helpers from routers.

Create neutral service/domain contracts as justified by current usage:
- shared input/value types;
- flag validation;
- draft/diff computation;
- stage/workspace validation;
- review decision/status mapping.

The HTTP route validates transport-level input and calls the service. The worker uses the domain/service contract directly. Do not move business logic into another god module. Add import-boundary tests or static checks so a future router dependency cannot regress.

### 5.4 AUD-021: malpractice penalty refresh

Follow the same canonical snapshot update behavior already used for disputes/manual adjustments. Do not duplicate snapshot SQL or create a parallel leaderboard refresh path.

Test:
- a post-publication penalty is appended exactly once;
- the public snapshot is updated only after the ledger entry commits;
- the participant results and leaderboard show the same adjusted total;
- retries do not apply the penalty again;
- an unpublished stage remains unpublished and does not expose its scores;
- the audit record identifies the incident and actor without storing sensitive unnecessary data.

### 5.5 AUD-022: authoritative level

Remove any fallback to payload_data.level_no or job.payload.level_no when the stage is absent/invalid.

Use the stored submission -> stage -> event relationship. Enforce stage kind is level and stage ordinal is valid. Reject invalid relationships with the stable error handling and a useful internal log. Test a payload that claims L1 while the database stage is L3; evaluator must remain L3 or fail closed, never switch to L1.

### 5.6 Reviewer claim release

Add the backend operation first and test it. Then wire the frontend action.

At minimum, test:
- active reviewer releases own claim;
- another reviewer receives 403/409 and claim remains unchanged;
- organizer/admin cannot use it unless an already-approved policy says otherwise;
- expired/no claim path is deterministic;
- decided item cannot be reopened;
- published stage cannot be mutated;
- simultaneous release/decision has one valid outcome and no partial audit/ledger changes;
- successful release produces an audit row and reopens the item only according to the legal state machine.

### 5.7 E2E worker drain

Use a monotonic timeout and bounded polling/backoff. The success condition must observe the expected queue and domain state, not merely that a fixed duration elapsed.

On timeout, print:
- expected state;
- outstanding submission/job/review IDs;
- current queue states and attempt counts;
- last failure/error details safe for test output;
- elapsed time and timeout threshold.

The helper must not produce huge logs or leak restricted answer material. Tests should prove success, timeout, dead-letter and worker restart behavior.

### 5.8 AUD-001: reset navigation

Remove the dead self-service screen and route from the live app and remove the login link. Do not add a new public password reset flow. Preserve the real admin-assisted password reset action for an authorized admin resetting another staff/participant account. Test that the route is not registered and no live navigation points to it.

### 5.9 AUD-003: production admin pages

First inventory every admin route and all mock store consumers. Then:
- replace /admin/participants with the real API-backed page;
- move the placeholder twin to dev-only preview if it still helps development;
- remove mock pages from production sidebar/navigation/quick actions;
- use build-time route gating and avoid static imports that pull mock modules into the production bundle when practical;
- prevent production from writing to bhctf.admin.workspace.v1 localStorage;
- verify production routes and bundle after build.

Do not blindly delete all placeholder components. Keep or remove them based on usage and owner preference, but they must not be mistaken for live functionality.

### 5.10 AUD-004: bootstrap and operations

Build the organizer's actual setup path around the existing admin_levels endpoints.

The UI should:
- identify the selected event;
- inspect current levels and whether they already exist;
- bootstrap in a safe, repeatable way;
- create/edit repo options;
- bind repo options to challenge versions;
- display scoreable/unscoreable status from server response;
- show team/level progress;
- expose authorized override and auto-submit controls with confirmation, reason and step-up where required;
- expose clear errors and retry state;
- never leak GT content or use participant credentials.

Verify idempotent bootstrap behavior and recovery from partial completion. If no API returns enough information for a safe screen, extend the API with explicit versioned models rather than making the frontend infer database state.

### 5.11 DEC-6: configurable role capabilities

Implement the confirmed DEC-6 behavior using a small schema-validated YAML or JSON file.

Must include:
- explicit known roles;
- explicit action/capability keys;
- documented default policy;
- no wildcard allow for unknown roles or unknown actions;
- startup validation and fail-closed behavior;
- backend dependency integration;
- frontend capability display/disable logic derived from a safe capability response or matching configuration;
- direct API tests.

Keep organizers/admins monitor-only on review claim/decision. Reviewers can claim, release their own claims and decide within the existing rules. Do not add an organizer "emergency" claim/decision path without Devansh's approval.

### 5.12 Admin event operations

Implement real integrations for:
- incident list/detail/status/notes;
- warning;
- confirmed malpractice penalty;
- manual score adjustment;
- supported rescore operation.

Use the exact current API models and permission checks. A manual score adjustment must remain an append-only ledger operation. A rescore should call the supported server operation and report its result; do not simulate a rescore by changing cached UI values.

Provide:
- selected event/team/submission context;
- required reason/evidence and confirmation;
- step-up state and denial response;
- operation pending state;
- API success and API failure handling;
- ledger/result/leaderboard refetch after successful action;
- audit references when available.

Do not automatically penalize based on browser telemetry. The browser signal is evidence only, not proof.

### 5.13 AUD-008: announcement audience

The create model must accept a validated enum and persist it. The frontend selector must match the API type exactly. Test all, participants and staff audiences via API-created rows, not only raw SQL. Ensure a participant in one event cannot see another event's private announcement.

### 5.14 AUD-009: level-only stage selection

Inspect the current event/stage model and choose deterministic rules. Do not pick an arbitrary active row without handling multiple stages. Document whether current stage means armed, active, paused or in-progress according to existing lifecycle policy. Make /v1/state and /v1/config consistent. Include classic-event regression tests and level-only integration tests.

### 5.15 AUD-042: rendered React test harness

Before dependency changes, inspect package.json, lockfile and current node/npm versions. Add the least intrusive compatible setup.

Focus on behavior:
- auth provider state transitions;
- route guard by role;
- real Participants page routing/API binding;
- mock-preview route exclusion in production;
- Operations forms and server action handling;
- workspace submit/loading/error/role states.

Do not replace existing node tests. Add render tests as a separate clear suite and keep the lockfile consistent. Use accessible queries and realistic user interactions.

---

## 6. Security, content and data handling

- Never output GitHub tokens, .env values, passwords, refresh tokens, reset tokens or signing keys.
- Never log participant passwords, private submission content, hidden tests or answer keys.
- Do not include restricted organizer files in a participant bundle, README or public report.
- Do not inspect organizer answer-key content during ordinary review. If a scoring implementation cannot be completed without reading restricted content, ask Devansh for explicit authorization and state exactly which restricted file is needed.
- Do not alter real event data or production databases. Use isolated local test databases.
- Use PostgreSQL-backed tests for database constraints, roles, transactions and concurrency.
- Validate all user-controlled identifiers and uploaded content at the server boundary.
- Ensure all event/team/submission lookups are scoped to principal and event.
- Do not add model/agent calls to scoring or challenge evaluation. The v1 AI assessment decision remains disabled.
- Do not make event performance/security claims without measured evidence.

---

## 7. Required tests and verification

At minimum, run the actual project gates from AGENTS.md. Discover current scripts and CI commands first.

Backend:
- full backend pytest suite against PostgreSQL;
- focused scoring/evaluator/review/admin/state/announcement tests;
- real-role permission tests for reviewer vs organizer/admin;
- concurrency tests for duplicate award, decision race, claim release and penalty retry;
- migration upgrade tests if schema changes;
- GT isolation tests;
- publication barrier/redaction tests.

Frontend:
- existing npm test suite;
- new rendered React test suite;
- npm run build;
- route and bundle assertions for dev-only mock pages;
- no TODO/Lorem/XXX regressions in relevant frontend output.

Integration:
- current four-level stack journey, not only in-process flow tests;
- real API + worker + PostgreSQL;
- Level 1/2 meaningful submissions;
- Level 3 per-ticket artifact score;
- Level 4 approved rubric score;
- publication and totals reconciliation;
- real admin bootstrap and operation paths;
- announcement audience behavior;
- level-only state/config.

Worker:
- condition-based drain success;
- bounded timeout with diagnostic output;
- duplicate delivery;
- dead letter;
- process restart;
- published-stage no-op.

Review:
- code-review orchestrator first;
- review-security;
- review-architecture;
- review-implementation;
- review-tests;
- review-docs-sync;
- review-production-readiness;
- review-content-quality if challenge material/participant copy was changed.

Never use a test count as a substitute for assertions. A test that runs but never checks the ledger, authorization result, visible page or queue state is not evidence.

If a required service, database, credential or environment is unavailable:
- identify the exact missing access;
- run the maximum useful safe subset;
- mark the remaining gate as unverified;
- do not fabricate output or claim completion.

---

## 8. Documentation and TODO discipline

Update only the docs affected by actual behavior. Keep current API reference, data model, scoring model, admin setup documentation, event operations and testing documentation consistent with code.

Keep the distinction between:
- implemented and tested;
- implemented but not exercised in a joined deployment;
- owner-approved but not implemented;
- proposed/draft;
- blocked by missing owner decision;
- out-of-scope/unassigned.

For TODO.md:
- preserve all tasks and existing owner names;
- leave every task unchecked until its full acceptance criteria passes;
- check it off in the same logical commit as the implementation that proves it;
- do not check tasks based on mock screens, docs alone, or a unit test that does not exercise the behavior;
- never change an unrelated person's assignment;
- preserve all unassigned TODO work.

The two implementation docs are planning artifacts, not an excuse to mark the corresponding code tasks complete.

---

## 9. Git, CI and delivery requirements

Follow AGENTS.md exactly:

1. Work on a feature branch from current origin/main.
2. Use small focused commits with imperative messages.
3. Push the feature branch regularly after each logical unit is green.
4. Never rebase or force-push.
5. If the remote advances and your push is rejected, stop and report the exact blocker. Do not rewrite shared history.
6. Do not merge a red or unverified change.
7. Verify remote CI for the exact pushed head. A green run on an earlier SHA does not count.
8. Run code review before opening/merging the PR.
9. Do not report the task complete until the branch is pushed and exact-head CI is green.
10. Do not claim a live deployment, load test or event rehearsal was performed if it was not.

If the environment cannot push due to permissions, missing token scope or connector limitations, commit locally if permitted, preserve the branch and diff, and report that the hard push/CI gate is blocked. Do not claim completion.

---

## 10. Final report format

When implementation is finished or blocked, produce a concise but evidence-rich report with:

### A. Overall status
- Complete / Partially complete / Blocked.
- Feature branch and exact commit SHA.
- PR link if created.
- Exact-head CI link and status, if available.

### B. TODO disposition
For each of the 15 assigned items:
- completed, partial, owner-blocked or technically blocked;
- implementation paths;
- acceptance tests and exact commands;
- evidence link or test output;
- remaining limitation.

### C. Owner decisions
- questions asked;
- answers received;
- decisions recorded;
- unapproved policy paths kept gated.

### D. Sub-agent report
- which sub-agents were actually spawned;
- their assigned scope;
- files changed;
- findings accepted/rejected;
- conflicts resolved by the lead.

### E. Verification
- backend tests;
- frontend tests/build;
- stack E2E;
- concurrency/security tests;
- rendered tests;
- code review results;
- exact-head CI.

### F. Remaining risks
Include every known issue left open, especially:
- unassigned TODO tasks;
- evaluator process/credential separation;
- Option B certification;
- production scoring policy gaps;
- load testing and backup/restore;
- secrets and venue rehearsal;
- any review finding not fixed.

### G. Honest limitations
State clearly anything not tested, not deployed, not measured, or waiting for owner approval.

---

## 11. Final instruction

Start with the current-main inventory and decision packet. Use the specialists to produce independent evidence, but keep one lead responsible for the design and integration. Build the scoring contract before the UI depends on it. Prove every score through the ledger and published result. Prove every admin action through a real API call and server authorization. Prove the frontend by rendering it and exercising it. Prove worker behavior by observing its real state, not sleeping.

Do not optimize for number of files changed, number of agents spawned, number of tests, or a green build alone. Optimize for a correct, fair, secure, operable event workflow. Ask Devansh when policy is genuinely his decision, and never guess when a guess can alter a participant's score or privileges.
