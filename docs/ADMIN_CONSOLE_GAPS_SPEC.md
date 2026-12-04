# Admin Console Gaps Specification

**Status:** Proposed  -  partially superseded: the malpractice incident workflow has been implemented (PR #60 lineage, migration `0015_malpractice_and_incidents.sql`) and the admin console now wires every operator action to the real API (the mock local-store admin pages were deleted; see the capability rows marked **Console-wired** below). The remaining rows stay requirements, not implemented features.  
**Last verified against:** `admin-panel` head (console wiring pass, 2026-12-03)  
**Verification date:** 2026-12-03  
**Purpose:** Specify the requested admin capabilities that are missing or only partially exposed in the current application. This is a requirements document, not a claim that the features below have been implemented, except where a row is explicitly marked superseded.

## 1. Current capability assessment

| Requested capability | Current status | What exists today |
|---|---|---|
| Change time remaining for an event or round | **Partial** | Admins/organizers can extend a stage by 1 to 3,600 seconds per action. The time-adjustment operation can apply a positive or negative delta to a stage globally or to one participant. There is no distinct event-wide deadline editor. |
| Monitor server load | **Not available (demo charts removed)** | The Infrastructure page reports only real signals: system health (database probes, job counts, outbox, review backlog, disputes), live-ops job-queue depth and dead letters, kill switches, execution health (capacity rows, priority queues, workers), execution toolchains, and the step-up-protected integrity scan. The previous fabricated CPU/RAM/network demo series was deleted; host/container CPU, RAM, disk, network and API latency remain unavailable and the page says so explicitly. |
| Create teams | **Available** | Admins can create teams individually, view the roster and receive a join code. Participants can be assigned to teams and reassigned. |
| Delete an account | **Not available as full account deletion** | Admins can remove a participant from an event. The team-membership row is removed and, when it was the user's last membership, sessions are revoked. The user row is retained for audit and score-ledger references. |
| Create participant accounts from CSV | **Console-wired (import removed, not available)** | The mock CSV import wizard (which mutated a local store with no backend) was deleted. The admin form creates one participant at a time. CSV export exists; there is still no CSV import or bulk-registration workflow (ADM-GAP-03 below remains the requirement to build, with the server-side preview/commit design). |
| Admin password reset | **Console-wired** | The Participants screen resets participant passwords, and the rebuilt Staff Accounts page lists the real staff directory (`GET /v1/admin/users?role=staff`: role, creation time, last-login proxy, active sessions), resets staff passwords through `POST /v1/admin/users/{user_id}/password-reset` (step-up gated, sessions and refresh tokens revoked) and revokes a lost staff session via `POST /v1/admin/sessions/{id}/revoke` (step-up gated, audited). Self-reset through the admin endpoint is still rejected by the backend. The old non-existent `POST /v1/auth/password/reset-request` token flow and its page were removed. |
| Create new admin accounts | **Available (Console-wired)** | Staff registration moved from the Participants page to the Staff Accounts page. The form supports reviewer, organizer and admin roles. The API enforces the admin role and a fresh step-up confirmation server-side (backend/app/routers/auth.py register dependency). |
| Configure evaluation content: repositories, questions, flags, side quests | **Partial (side-quest authoring delivered 2026-12-04)** | Admins can create challenge versions with a title and Markdown instructions, upload inert source files, freeze and publish versions, create ground-truth bugs, create/edit flags and manually record test results. Repo-option data and APIs exist, but there is no complete admin repo-option editor. The Level 3 side quest now has a structured, versioned authoring workflow (`/admin/sidequest`: revision table, participant and reviewer previews, audited publish, package import; `docs/API_REFERENCE.md` section "Side-quest authoring"), with the frozen stage-config copy delivered only through the Level-3-gated workspace entry and the readiness gate validating the published revision. |
| Change scores for bad practice | **Superseded (implemented, Console-wired)** | Implemented in the PR #60 lineage: silent participant malpractice telemetry (`POST /v1/malpractice/events`), incident investigation (timeline, notes, status workflow: new → under_review → confirmed/dismissed → action_taken), organizer-issued warnings and step-up-confirmed, human-explicit penalties appended to the score ledger with `category='malpractice'` and the incident linkage (migration 0015). See `docs/API_REFERENCE.md` Section 11. |
| Detect Ctrl+C/Ctrl+V and Ctrl+Shift+I, then notify admins | **Superseded (implemented, Console-wired)** | Implemented in the PR #60 lineage: participant clients POST clipboard copy/paste, Ctrl+C/V and Ctrl+Shift+I events to `POST /v1/malpractice/events` (rate-limited, coalesced into incidents, server-timestamped); incidents with severity escalation surface in the organizer incident feed (`GET /v1/admin/events/{event_id}/incidents`) and the investigation timeline. Browser devtools detection remains best-effort only (a web page cannot reliably observe devtools); the telemetry is evidence, not proof. |

### Important implementation details

- Stage control and the existing time-adjustment operation are distinct from an event-wide deadline control. The current time-adjustment API requires a stage ID.
- Participant removal is not account deletion. Existing user records and historical score/audit references are intentionally retained.
- Challenge source files are stored as inert text. The current deployment states that code execution is disabled; manual test-result entry must not be represented as automated test execution.
- The four-level flow has a data model and API for repo options. The migration stores an option key, label, description and challenge-version reference. The admin Setup page does not provide a repo-option creation/editor workflow.
- Level 3 is named **Repair and Side Quest**, but the bootstrap operation creates its stage with an empty configuration. The participant content endpoint reads explanation Markdown from stage configuration, while the current Setup form submits an empty stage configuration. There is no first-class side-quest object, editor or scoring rubric.
- The ground-truth flags screen supports creating and editing flag metadata. The ground-truth bugs screen supports adding bug records. Sensitive ground-truth writes use the isolated ground-truth database path and step-up confirmation.

## 2. Goals and non-goals

### Goals

1. Give admins reliable, auditable controls for event timing, account operations, evaluation content and scoring decisions.
2. Make bulk participant onboarding safe and repeatable.
3. Show actionable server and worker health before and during the event.
4. Provide clear admin notifications for operational incidents and limited participant browser activity signals.
5. Preserve historical audit and score integrity.

### Non-goals

- Do not replace or weaken the existing email-based first sign-in flow.
- Do not introduce invitation tokens or public account activation.
- Do not expose ground-truth records, flag plaintext or ground-truth database credentials to participant-facing code.
- Do not update or delete score-ledger entries. Corrections must remain append-only reversal/adjustment entries.
- Do not treat browser telemetry as proof of cheating or as an automatic basis for disqualification.
- Do not claim that a client-side control can prevent screenshots, external devices, operating-system clipboard use or developer-tools access.

## 3. Functional requirements

### ADM-GAP-01: Event-wide and stage-level time controls

**Priority:** P1

Extend the existing timing UI so an admin can distinguish and manage:

- **Event deadline:** the event's overall end timestamp.
- **Stage deadline:** the submission deadline for a specific round/stage.
- **Participant exception:** an additional or reduced time allowance for one participant on a stage.

Requirements:

1. Display the event deadline, stage deadline, current remaining time and effective participant deadline in the selected event timezone.
2. Allow an authorized admin to add or subtract time using a duration input. Support a reason code and a required human-readable reason.
3. Keep the existing per-action stage-extension bound unless a separately configured policy changes it.
4. Make event-level and stage-level adjustments explicit. An event-level change must not silently rewrite every stage's deadline.
5. Define and enforce one server-side effective deadline rule. A stage must not accept submissions beyond the event deadline. Participant exceptions may only apply within the event's permitted time window.
6. Use database time, lock the relevant event/stage rows, reject invalid lifecycle states and make retries idempotent.
7. Require a fresh admin step-up for deadline changes. Record actor, scope, old deadline, new deadline, delta, reason, timestamp and request ID in the audit log.
8. Update participant countdowns from server state without requiring a page reload. Send an announcement when an active deadline changes.

**Acceptance criteria**

- An admin can extend and shorten an event deadline and a stage deadline.
- A participant-specific exception affects only the selected participant.
- The API rejects a change that would produce an invalid or contradictory deadline.
- A submission racing with a deadline adjustment has one deterministic outcome based on the database transaction and server clock.
- The audit entry contains the before/after values and reason.
- Tests cover positive and negative deltas, boundary values, paused/ended/released stages, event closure and concurrent submissions.

### ADM-GAP-02: Server and worker resource monitoring

**Priority:** P0 for a live event

Add actual infrastructure metrics to the current System Health and Live Operations screens.

**Metrics**

- Host/container CPU utilization and load average.
- Memory used, available memory and memory pressure.
- Disk space and disk I/O pressure for volumes used by the application and databases.
- Network throughput and dropped/error counters where available.
- API request rate, error rate and p50/p95 latency.
- Worker heartbeat, active workers, job throughput, retry rate, oldest queued-job age and dead-letter count.
- Database availability, connection-pool use, connection wait time and query latency where instrumentation is available.
- Redis or other queue/cache health if the deployed architecture uses it.

**Requirements**

1. Collect metrics from the actual deployed host/container. Do not infer host load from database health or queue counts.
2. Identify the source node and timestamp for every sample. Support multiple application/worker nodes.
3. Display current values, short trend windows and an explicit stale-data state.
4. Configure warning and critical thresholds. Thresholds must be configurable rather than silently hardcoded.
5. Show a visible admin warning for critical resource pressure, database failure, worker-heartbeat loss or sustained queue backlog.
6. Keep metrics and dashboards admin/operations-only. Never expose internal metrics endpoints publicly.
7. Retain a bounded history suitable for incident review without storing participant secrets or request bodies.
8. Document the metrics collector, scrape interval, retention, alert delivery and failure behaviour.

**Acceptance criteria**

- A CPU or memory load test produces a corresponding change on the admin screen.
- Stopping a worker causes a stale/missing heartbeat warning.
- A growing queue produces a backlog warning with age and dead-letter counts.
- Database failure is distinguishable from an unavailable metrics collector.
- Tests cover missing, stale and malformed metrics. The UI must say **Unknown** rather than display zero when a metric is unavailable.

### ADM-GAP-03: CSV participant import

**Priority:** P0 before bulk registration

Add a CSV import workflow to Admin > Participants.

**Initial CSV schema**

Required columns:

- `email`
- `name`
- `team_name`

Optional columns may be added only through a versioned schema. CSV files must not contain passwords, password hashes, access tokens or other credentials.

**Workflow**

1. Admin selects the event and uploads a CSV.
2. Server parses the file using a bounded streaming parser and validates encoding, headers, row count, field lengths and email format.
3. The preview reports total rows, valid rows, invalid rows, duplicate emails, existing accounts, team names to create or reuse, event-capacity impact and per-row errors.
4. No account or team is created during preview.
5. Admin explicitly confirms the preview before import.
6. On commit, each accepted participant is registered and assigned to the selected event team using the existing account lifecycle. New participants remain passwordless and set their initial password on first sign-in.
7. Team creation from CSV must be an explicit import option. Default behaviour should reuse existing teams and show any unknown team names before confirmation.
8. Enforce event participant caps, per-team capacity, email uniqueness and event membership constraints on the server, not only in the preview.
9. Make commit idempotent. Re-uploading or retrying the same import must not create duplicate users or memberships.
10. Produce a downloadable result report with row number, status and safe error code. Never include passwords or sensitive internal data.
11. Record who imported the file, event ID, source-file hash, counts and result in the audit log. Do not retain the original file longer than the documented retention period.
12. Require admin role and fresh step-up confirmation for commit. Preview may be available before step-up, but must not mutate state.

**Failure policy**

The default commit mode is all-or-nothing for the validated import batch. If partial acceptance is later introduced, the admin must explicitly choose it and see the exact rows that will be skipped before committing.

**Acceptance criteria**

- Valid CSV creates the expected accounts and memberships.
- Duplicate emails, case variants, unknown teams, capacity overflow and malformed rows are reported before commit.
- A failed or retried commit cannot create duplicate users or team memberships.
- Existing accounts are handled according to the current registration policy. Their existing password is never overwritten by participant import.
- Tests cover UTF-8 BOM, quoted commas, newline variations, oversized files, duplicate rows, team-cap races and transaction rollback.

### ADM-GAP-04: Account deletion and privacy lifecycle

**Priority:** P1

Separate **remove from event** from **delete/deactivate account** in the UI and API.

**Current behaviour to preserve**

Removing a participant from an event removes their event team membership. If this was their last team membership, their sessions are revoked. The global user row remains so historical foreign keys and the audit/score ledger remain valid.

**Required behaviour**

1. Add a clearly named **Deactivate account** operation for authorized admins. It must revoke all sessions and refresh tokens, prevent future sign-in, and record actor, reason and timestamp.
2. Add a controlled **Personal-data deletion/anonymization request** workflow governed by an explicit retention policy and any legal/organizational hold.
3. Do not physically delete score-ledger entries, audit records or other records required to preserve competition integrity.
4. Where deletion is approved, remove or irreversibly anonymize eligible personal fields while retaining stable non-identifying references required by historical records.
5. Make the status visible to admins and distinguish active, event-removed, deactivated, pending deletion and anonymized states.
6. Prevent deletion/deactivation of the last active administrator. Self-deactivation must require a separate authorized administrator.
7. Require a reason and fresh step-up. High-impact or irreversible anonymization should require a second administrator's approval.
8. Provide a dry-run preview of related records and fields affected before the irreversible operation.
9. Document retention duration, backup expiry, legal holds and how restored backups reapply deletion requests.

**Acceptance criteria**

- Removing a participant from an event does not silently delete the global account.
- Deactivation revokes current sessions and blocks new login.
- An approved anonymization preserves ledger/audit referential integrity.
- Last-admin safeguards and second-approval rules are enforced by the backend.
- Every state transition is auditable and tested.

### ADM-GAP-05: Staff directory and password administration

**Priority:** P1

Extend the existing staff-registration and participant-management UI into one admin account-management area.

1. Add a staff directory showing name, email, role, creation time and account status. Do not expose password hashes, secrets or session tokens.
2. Allow an admin to reset another staff member's password, with the same minimum password policy and session/token revocation used by the current participant reset.
3. Keep self-reset separate from this operation. An admin must not use the admin reset endpoint to reset their own password.
4. Require a fresh step-up on the backend for staff registration, role assignment, password reset and deactivation. A frontend-only step-up check is not an authorization boundary.
5. Prevent privilege escalation by non-admins. Record role changes and password resets in the audit log.
6. Protect the last active admin from accidental removal or demotion.
7. Continue using administrator-assigned initial passwords for staff. Do not introduce passwordless staff claims.

**Acceptance criteria**

- Admin can list staff and reset another staff account from the console.
- API requests without valid admin role and fresh step-up are rejected, even if called directly.
- Reset revokes all active sessions and invalidates refresh tokens.
- The audit log records target account, actor and operation, never the password.

### ADM-GAP-06: Complete evaluation-content authoring

**Priority:** P0 before content freeze

Build on the existing challenge-version, ground-truth and four-level flow rather than replacing them.

#### A. Challenge and question authoring

1. Keep challenge version fields for title, slug and Markdown instructions.
2. Add structured question/task blocks that can be ordered within a level.
3. Each block should support a title, prompt, participant-visible constraints, evidence/submission requirements and a versioned scoring rubric.
4. Provide preview mode showing exactly what participants will see.
5. Preserve immutable published versions. Changes to frozen content must create a new revision and require explicit reassignment/publication.

#### B. Repository-option authoring

1. Add an admin UI to list, create, edit and archive repository options for an event.
2. Reuse the existing `repo_options` model and registration API where possible. An option currently maps an option key, label and description to a challenge version.
3. Make the repository source explicit: uploaded snapshot or an approved remote repository URL.
4. For remote repositories, pin the exact commit SHA used for the event. Do not rely on a moving branch name.
5. Display option key, label, description, source, pinned revision, linked challenge version and assignment count.
6. Support a safe preview of the files participants will receive.
7. Do not execute imported repository code during upload or preview. Any future execution must use the separately approved isolated runner design.
8. Validate that every option and referenced challenge version belongs to the selected event.
9. Require step-up for create, edit, archive and team-lock override. Audit every change.

#### C. Ground-truth bugs and flags

1. Preserve the existing isolated ground-truth write path.
2. Keep bug creation fields for code, title, severity, category, points, root-cause group, explanation, fix guidance and source locations.
3. Add a versioned edit workflow for bugs where needed. Published challenge versions must remain immutable; edits create a new challenge/evaluation revision.
4. Keep flag creation and editing. Never return plaintext flag codes or stored hashes after creation.
5. Preview the scoring impact and enforce unique bug codes, flag keys and flag-code hashes within the challenge revision.

#### D. Side-quest authoring

**Delivered (2026-12-04, branch `feat/l3-sidequest-versioned-authoring`):** the first-class Level 3 side-quest editor ships as versioned revisions (`app.sidequest_revisions` + `/v1/admin/events/{id}/sidequest/*`): items 1 through 7 below are implemented, with the evaluation mode allow-list intentionally excluding an automated mode (no runner exists, ADR-010), the declared max points enforced to equal the frozen event-config cap at publish time, participant and reviewer previews served from the exact revision content, publishing blocked once the Level 3 stage has started, and post-publication changes flowing through a new audited revision. The console route is `/admin/sidequest`.

1. Add a first-class side-quest editor for Level 3. The current Level 3 bootstrap only creates a stage named **Repair and Side Quest** with an empty config.
2. A side quest must support title, participant instructions, objective, allowed files/resources, deliverables, deadline, maximum points and a versioned rubric.
3. Support explicit evaluation mode: manual reviewer decision, organizer-recorded test result, or an approved future automated evaluation. Do not imply an automated mode exists until its runner is implemented and tested.
4. Define whether the side quest is individual or team-scoped and make that scope visible to participants and reviewers.
5. Define eligibility, submission limits, late-submission behaviour, review states and appeal handling.
6. Show a participant preview and a reviewer rubric preview before publishing.
7. Freeze a published side quest revision. Post-publication changes require a new revision and an audited reason.

#### E. Content readiness

Before an event can be marked READY, validate that each configured level has the required content, repo mapping, ground truth and scoring rubric. The readiness checklist must report exactly which required objects are missing.

**Acceptance criteria**

- An admin can configure repo options entirely from the UI without manually calling an API or copying opaque IDs from another page.
- A team can only lock to an option belonging to its own event.
- Level 3 has editable side-quest instructions and rubric rather than an empty stage configuration.
- Participant and reviewer previews match the published revision.
- No participant endpoint or frontend bundle exposes ground-truth content.
- Published evaluation data cannot be silently edited in place.

### ADM-GAP-07: Structured misconduct and score-penalty workflow

**Priority:** P1

Keep the current manual score adjustment as an audited low-level operation. Add a higher-level misconduct workflow so penalties are tied to a case rather than arbitrary free-text reasons.

1. Allow an authorized organizer/admin to open a misconduct case against a participant or team.
2. Require category, description, event/stage, affected account/team, incident time and evidence references.
3. Support case states: open, under review, upheld, dismissed and appealed/resolved.
4. Store evidence references and hashes. Do not place secrets or unnecessary personal data in the audit log.
5. Define event-configurable penalty actions, such as warning, fixed deduction, percentage deduction, submission invalidation or disqualification. Only actions approved in the published event rules may be applied.
6. Require a reason and fresh step-up for a penalty. Require a second administrator for disqualification or configured high-impact deductions.
7. Apply score effects only through append-only ledger entries. A correction must append a reversal and a replacement adjustment that references the original entry and misconduct case.
8. Show the before/after score, ledger references, actor, approver, reason and participant notification status.
9. Provide an appeal/dispute path and prevent the case creator from being the sole approver of a high-impact sanction.
10. Do not automatically penalize a participant solely because a browser event or anti-cheat heuristic fired.

**Acceptance criteria**

- A case can be opened, reviewed, upheld/dismissed and appealed with a complete audit trail.
- Penalty actions outside the event's published policy are rejected.
- Score changes are append-only and replay-safe.
- High-impact penalties cannot be applied by one person when dual approval is required.
- Browser telemetry alone cannot trigger a penalty.

### ADM-GAP-08: Browser activity signals and admin notices

**Priority:** P2, optional anti-cheat signal

Implement limited, privacy-preserving telemetry on participant pages.

**Copy, cut and paste**

1. Observe browser `copy`, `cut` and `paste` events within the active participant application document.
2. Record only event type, event timestamp, participant/session reference, current level/page and a request correlation ID.
3. Never capture clipboard contents, selected text, typed values, passwords or source-code contents.
4. Batch and rate-limit telemetry. A temporary telemetry outage must not block participant work or submission.
5. Make the telemetry policy visible in event rules and privacy information.
6. Display recent signals to authorized admins with a timestamp and the participant/team context. Mark them as **signals**, not findings.

**Developer-tools shortcut**

1. The client may observe an attempted `Ctrl+Shift+I` or platform-equivalent key chord when the participant page receives the key event.
2. Record it as **developer-tools shortcut attempted**, not **developer tools opened**.
3. Do not claim reliable detection of the developer-tools panel. Browsers may consume the shortcut before the page receives it, and a page cannot reliably inspect browser chrome or another process.
4. Do not use viewport-size heuristics, debugger traps or repeated console tricks as proof. They are bypassable and produce false positives.
5. The admin alert must state the detection limitation and must not automatically pause, disqualify or deduct points.

**Admin notification**

- Add a recent-activity panel to Live Operations.
- Show event type, participant/team, level, timestamp and whether the signal is new or acknowledged.
- Allow an authorized admin to acknowledge or annotate a signal. Acknowledgement must not alter a participant's score or state.
- Persist signals with a bounded retention period and access audit.

**Acceptance criteria**

- Copy/cut/paste events in the participant page produce metadata-only events.
- Clipboard contents and form values never reach telemetry storage.
- Shortcut attempts are labelled as attempts, and no test claims to prove DevTools actually opened.
- Admins receive a visible notice within the configured polling/notification interval.
- Telemetry failure does not block login, editing or submission.
- No penalty is automatically generated from these signals.

## 4. Security and authorization requirements

- Enforce role checks and step-up in backend dependencies. Hiding or disabling a frontend button is not an authorization control.
- Scope every query and mutation to the selected event and tenant. A user-provided event or team ID must not permit cross-event access.
- Keep ground-truth access isolated from participant API credentials and processes.
- Use server time for deadlines and all state transitions.
- Validate CSV and repository uploads with bounded reads, size limits and strict path handling.
- Do not execute uploaded source files or fetched repository contents in the API process.
- Audit all privileged mutations with actor, role, request ID, scope, reason and before/after references.
- Do not store passwords, clipboard contents, access tokens, raw flag codes or ground-truth hashes in audit events or telemetry.
- Require explicit confirmation for irreversible or high-impact actions.
- Preserve the append-only score ledger and published evaluation revisions.

## 5. Suggested delivery order

| Phase | Scope | Reason |
|---|---|---|
| 1 | CSV participant import; staff directory/reset | Immediate admin workload and account security |
| 2 | Event-wide deadline control; real host/worker metrics and alerts | Operational readiness during a live event |
| 3 | Repo-option editor; structured questions; side-quest editor and readiness validation | Complete the four-level event authoring workflow |
| 4 | Misconduct cases and policy-based penalties | Fair, explainable score enforcement |
| 5 | Privacy-preserving browser signals and admin notices | Optional proctoring support with explicit limitations |
| 6 | Account deactivation and controlled anonymization | Retention-policy and privacy lifecycle work; requires an owner-approved policy |

## 6. Required test and release evidence

A feature is not complete because its form renders. Each phase must include:

- Backend authorization tests, including direct API calls without the required role or step-up.
- Tenant/event boundary tests for reads and writes.
- Database constraint and concurrency tests for team capacity, participant import, timing and scoring.
- Frontend tests for validation, error states, confirmation and stale data.
- End-to-end tests covering the actual admin-to-participant workflow.
- Migration upgrade tests against both a fresh database and the current schema.
- Audit-log assertions for every privileged mutation.
- Documentation updates for operations, privacy, incident response and event readiness.

Do not mark the event READY based only on unit tests. Load tests, backup/restore rehearsal, production monitoring and deployment evidence remain separate launch gates.

## 7. Decisions required from the event owner

The following are policy decisions, not coding decisions:

1. What is the authoritative event-wide deadline, and should it cap every stage?
2. What is the maximum CSV import size and should unknown team names create teams automatically?
3. What data-retention period applies to deactivated accounts, anonymization requests, CSV import reports and browser signals?
4. Which misconduct categories and penalty amounts are actually permitted by the published event rules?
5. Which penalties require a second administrator's approval?
6. Is the Level 3 side quest individual or team-scoped, and what are its deliverables and scoring rubric?
7. Are repository sources uploaded snapshots, public remote Git repositories, or both?
8. What browser telemetry is disclosed to participants, and how long may it be retained?

**Do not invent answers to these policy questions in code.** Store approved policy in a versioned event configuration and include it in the event readiness review.
