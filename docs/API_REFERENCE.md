Status: describes the implementation as of 2026-11-29

# API Reference

Base URL: same origin as the SPA, paths under `/v1` (plus the unversioned `GET /health`). Development OpenAPI/Swagger is served at `/v1/docs` and `/v1/openapi.json` only when `ENVIRONMENT=development` (`main.py`). Every response carries `X-Request-Id`; every error uses one envelope:

```json
{"error": {"code": "ROUND_ENDED", "message": "Time is up. ...", "request_id": "a1b2c3...", "details": {}}}
```

Codes and HTTP statuses come from the catalog in `backend/app/errors.py`. The catalog messages with a `{n}` placeholder (`AUTH_RATE_LIMITED`, `SUBMISSION_COOLDOWN`) are interpolated server-side from `details.n`, and `details.n` also carries the raw remaining-seconds value (plus the code-specific keys noted below). `INTERNAL_ERROR` interpolates the request id into the message server-side.

Authentication: `Authorization: Bearer <access token>` on everything except the endpoints marked "no auth" below. Roles: `participant`, `reviewer`, `organizer`, `admin`. `require_staff` accepts reviewer/organizer/admin; `require_organizer` accepts organizer/admin. Step-up: sensitive admin routes raise 403 `ADMIN_STEP_UP_REQUIRED` unless `POST /v1/auth/step-up` succeeded within the last 5 minutes for the caller's session (AUTH-09).

Idempotency: `POST /v1/submissions` requires an `Idempotency-Key` header (8..80 chars). Replay semantics are described in section 4.

## 1. Public (no auth)

| Method, path | Purpose | Response |
| --- | --- | --- |
| GET `/v1/public/event` | Public event card (PUB-01) | `{event: {slug, name, status, starts_at, ends_at, timezone, duration_minutes, max_participants, max_teams, rules_version, format}}`; `{event: null}` if nothing published |
| GET `/v1/public/rules` | Latest rules document | `{rules: {version, body_markdown, frozen_at, event_name}}` or `{rules: null}` |
| GET `/health` | Real probes, never fabricated green | 200 `{status:"ok", database_app:"up", database_gt:"up", clock}` or 503 `{status:"degraded", ...}`; a failed probe adds `database_*_error` with the exception class name |
| GET `/v1/time` | Server clock (unauthenticated) | `{server_time_ms, server_time}` from `clock_timestamp()` |
| GET `/readyz` | Readiness probe (liveness stays on `/health`): database + schema/migration state | 200 `{status:"ready", checks:{database_app, schema}}` or 503 with the failed check |

## 2. Auth and account

| Method, path | Role | Limits / notes | Body | Response, errors |
| --- | --- | --- | --- | --- |
| POST `/v1/auth/login` | anon | 20/min per IP + 10/min per email; password min 12 chars | `{email, password}` | Only admin-registered accounts can sign in. Unknown emails and wrong passwords return generic 401 `AUTH_INVALID_CREDENTIALS`. Only a passwordless participant who already has a team membership may claim an initial password at first sign-in. Staff accounts are created with an administrator-assigned password. This event deliberately does not verify mailbox ownership before a participant's first password claim. Errors: 401 `AUTH_INVALID_CREDENTIALS` for every rejected sign-in (unknown email, wrong password, passwordless staff, participant without a team membership); 429 `AUTH_RATE_LIMITED` when either login bucket trips. Success sets the HttpOnly refresh cookie and returns the access token and user. AUTH-10 reclaims zombie sessions and evicts the oldest live session at the cap. |
| POST `/v1/auth/refresh` | cookie | CSRF: `Origin` must equal an allow-listed origin AND header `X-BHCTF-Client` must be present (NET-05) | none | `{access_token, expires_at, server_time}`; rotates the refresh family. Reuse of a rotated token within 10 s grace returns the same successor (AUTH-04); reuse outside grace revokes the whole family and session. Errors: 403 `AUTH_FORBIDDEN` (bad Origin/header), 401 `AUTH_SESSION_REVOKED` |
| POST `/v1/auth/logout` | any | bearer required | none | `{ok:true}`; revokes all refresh tokens and the session, clears cookie |
| POST `/v1/auth/register` | admin + step-up | Staff account creation; the password is assigned by the administrator, not claimed by the staff member. | `{email, name, role: reviewer|organizer|admin, password (min 12)}` | 201 `{ok, email, role, message, password_setup_required:false}`. Participant accounts are created by `POST /v1/admin/events/{id}/participants`.
| POST `/v1/auth/step-up` | any | 5 failures/300 s per user | `{password}` | `{ok, valid_until}`; records `sessions.step_up_at = now()`. Error: 401 `AUTH_INVALID_CREDENTIALS` |
| GET `/v1/me` | any | none | none | `{id, email, name, role, team{id,name,join_code,event_id,slug,event_status}|null, rules_accepted, rules_version}` |
| GET `/v1/me/sessions` | any | none | none | `[{id, created_at, last_seen_at, device(user_agent, 80 chars)}]` for unrevoked sessions |
| DELETE `/v1/me/sessions/{session_id}` | any | own sessions only | none | `{ok:true}`; revokes that session and its refresh tokens. Unknown or foreign session id returns generic 404 `NOT_FOUND` |
| POST `/v1/me/acceptances` | any | none | `{version?}`; if provided it must equal the server's current rules version | `{ok, rules_version}`; inserts `acceptances` (unique per user+version) with hashed IP. A stale or future version returns 422 `VALIDATION_ERROR` |

## 3. Round state and participant config

| Method, path | Role | Notes |
| --- | --- | --- |
| GET `/v1/state` | any authenticated | Latest stage of the latest event in ready/live/closed/finalized. Returns `{server_time, round{id,name,kind,status,event_status,starts_at,ends_at_effective,grace_seconds,paused}, rules_version, announcements_version, leaderboard_version, leaderboard_visibility}`. `ends_at_effective` includes summed `time_adjustments` for the caller (global + per-user). Participants poll this every 5 s |
| GET `/v1/config` | any authenticated | Safe operational config only (TIM-safe): `{stage_id, grace_seconds, runner_enabled, ai_assessment_enabled, scoring_weights, ctf_bonus_cap_points, limits{feedback_mode, leaderboard_mode, leaderboard_delay_s, max_span, max_reports_per_file, max_reports_per_round, file_cooldown_s, location_tolerance_lines, ctf_bonus_cap_points, penalty}, schedule}`. Never leaks ground-truth material (DAT-03) |

## 4. Challenges (participant delivery)

| Method, path | Role | Limits | Notes |
| --- | --- | --- | --- |
| GET `/v1/assignments` | any authenticated (content gated by team) | 30/min per user | Requires the current stage to be armed/active/paused/ended/evaluating/released/final. Returns `{assignments:[{challenge_id, slug, title, version, instructions_markdown, repo_url, codespace_url, stage_id, stage_status, files:[{path, lang, size_bytes, line_count}]}]}` or `{assignments:[], message}`. File list comes from `app.challenge_files`; the organizer answer key is never seeded into platform storage |
| GET `/v1/challenges/{challenge_id}/files/content?path=` | participant (+rules accepted) | 120/min per user | Path canonicalized with the shared `normalize_virtual_path` helper (`app/paths.py`, posixpath-based); `..` traversal, absolute paths, Windows drive prefixes, NUL and control characters raise 400 `PATH_INVALID` (SEC-03). Unassigned/unknown challenge or file -> 404 `FILE_NOT_FOUND` (no existence oracle). Response `{path, lang, content, line_count, sha256}`, files > 512 KiB are refused |
| GET `/v1/challenges/{challenge_id}/search?q=` | participant (+rules accepted) | 30/min per user, `q` 2..100 chars | Server-side bounded `LIKE` search over `app.challenge_file_lines`, max 50 results, text truncated to 200 chars (WS-10). Same 404 discipline as above |

## 5. Submissions and drafts

### POST `/v1/submissions` (participant, rules accepted) -> 202

Rate limit 30/min per user. Required header `Idempotency-Key`. Body (`SubmissionIn`):

```json
{
  "kind": "bug_report | ctf_flag",
  "challenge_id": "optional, server ignores it and resolves the assignment itself (see tests/test_authorization.py)",
  "file_path": "routes/notes.js",       // bug_report: required, max 500 chars, must exist in the assigned challenge
  "line_start": 44, "line_end": 46,     // required, 1..100000, start <= end
  "related_locations": [{"file_path": "...", "line_start": 1, "line_end": 2}],  // max 5
  "category": "data_handling",          // must be in the 12-value taxonomy
  "claimed_severity": "low|medium|high|critical",   // informational only
  "title": "5..120 chars", "description": ">= 20 chars, <= 2000",
  "impact": "<= 500", "evidence": "<= 2000", "suggested_fix": "<= 500",
  "flag_code": "4..200 chars (ctf_flag only)"
}
```

Ordered transaction (routers/submissions.py):

1. Identity and team resolved from the token; participation is gated by team membership (teams have no `status` field; migration `0008_drop_team_status.sql` dropped it).
2. Idempotency: existing `(author_id, idempotency_key)` row with the same canonical payload hash replays the original receipt (`"replay": true`) even after the deadline; a different payload raises 409 `IDEMPOTENCY_CONFLICT` (DAT-02).
3. Stage row locked `FOR UPDATE`, then `clock_timestamp()` read once (ADR-012).
4. State validation, first failure wins (spec 10.4): `paused` -> 409 `ROUND_PAUSED`; not active -> 409 `ROUND_NOT_ACTIVE` (ended/evaluating/released/final -> 409 `ROUND_ENDED`); `now > ends_at + adjustments + grace_seconds` -> 409 `ROUND_ENDED`.
5. Assignment and file membership, then caps, then cooldown, then field validation. Stage config: `max_reports_per_file` (12, excluding `rejected_auto`), `max_reports_per_round` (80), `file_cooldown_s` (20), `max_span` (default 25) -> 429 `SUBMISSION_CAP_REACHED` / `SUBMISSION_COOLDOWN`, 404 `FILE_NOT_FOUND`, 422 `SUBMISSION_INVALID`.
6. Insert submission + `evaluate_submission` job + `refresh_leaderboard` job + outbox event + audit row in ONE transaction; receipt code is HMAC-derived (`security.receipt_code`).

Response: `{submission_id, receipt_code, received_at, status:"received", replay, team_id}`.

### Other endpoints

| Method, path | Role | Notes |
| --- | --- | --- |
| GET `/v1/submissions` | participant | Own last 200. Before publication every evaluator state collapses to `received`; verdict fields are returned only when the stage is released/final, `results_published_at` is non-null, and the submission `feedback_released` flag is true. `flag_code` is echoed only for ctf_flag rows |
| GET `/v1/submissions/{submission_id}` | participant | Ownership-scoped; another participant's id returns 404 `NOT_FOUND`, never 403 (SEC-02, IDOR). Full payload included; `matched_bug_code`/`points` only after the stage publication marker commits and the per-submission feedback flag is true |
| POST `/v1/submissions/{submission_id}/dispute` | participant | 201 `{ok}`; own submission only, after stage status is released/final, `results_published_at` is non-null and `feedback_released` is true; statement 10..1000 chars; sets status `disputed` |
| GET `/v1/drafts/{challenge_id}` | participant | `{payload, version, updated_at}` or empty defaults |
| PUT `/v1/drafts/{challenge_id}` | participant | Body `{payload, version?}`; version mismatch -> 412 `DRAFT_VERSION_CONFLICT`; returns the new version |

## 6. Leaderboard, results, announcements

| Method, path | Role | Notes |
| --- | --- | --- |
| GET `/v1/leaderboard/{stage_id}` | participant or staff | A participant must belong to the exact event and tenant; every non-participant caller goes through the staff gate. Publication completion (released/final plus non-null `results_published_at`), not leaderboard mode, controls when a participant can read score data: before it the response is hidden regardless of mode. After publication a participant receives only snapshots written with `visibility='public'`; a restricted or pre-release snapshot yields `{visible: true, snapshot: null, message: "No results published yet."}`. Staff readers bypass the visibility filter. `frozen` applies `leaderboard_delay_s` (default 600) to the snapshot cutoff for every caller |
| GET `/v1/results/{stage_id}` | participant | REM-009: before publication (released/final plus non-null `results_published_at`) the response is a hard 409 `RELEASE_BLOCKED` (never a soft 200), with participant membership scoped to the exact event and tenant (foreign/unknown stage: 404). After publication: team-scoped ledger breakdown `{released, total, by_component, penalties, bonuses, rank, entries[{component, kind, points, reason_code, title, receipt_code, matched_bug_code, received_at}]}` (rank counts teams with a strictly higher stage total, +1) |
| GET `/v1/announcements` | any authenticated | `?limit<=200&cursor=` (REM-028/034), newest first: `{event_id, announcements:[{id, severity, audience, body, author, created_at}], next_cursor}`; a tampered cursor is a 422 `VALIDATION_ERROR`. Audience is enforced in SQL: participants never receive `staff` rows |

## 7. Reviewer

| Method, path | Role | Notes |
| --- | --- | --- |
| GET `/v1/review/queue` | staff | Open/claimed items ordered by priority then age, limit 200. Item: `{review_item_id, submission_id, kind, title, file_path, line_range, category, received_at, priority, status, claimed_by_me}` |
| POST `/v1/review/items/{item_id}/claim` | staff | Row locked; refuses items claimed by another reviewer within the 10-minute claim timeout (`CLAIM_TIMEOUT_MIN`); sets submission to `in_review`; refused with 422 once the stage publication marker (`results_published_at`) is set |
| GET `/v1/review/items/{item_id}` | staff | `{review_item_id, status, submission{id, kind, title, payload, file_path, line_range, category, received_at, receipt_code, flag_code, status}, file{content, lang, line_count}|null, team_total_reports}`. Participant text is data, rendered as plain text by the SPA (EVA-05) |
| POST `/v1/review/items/{item_id}/decision` | staff | Body `{decision, rubric{functionality, root_cause, code_quality, testing, evidence (0..1)}, notes?<=2000}`. Decision values: `accept_full | accept_partial | duplicate | reject_invalid | unplanned_valid | needs_second_review`. Writes `app.reviews`, sets item `decided`, updates submission status, enqueues `apply_review_outcome`, writes audit with scope `review`. `needs_second_review` instead creates a second, independent review item for a different reviewer in the same transaction (the first reviewer can neither claim nor decide it, and a second review cannot request a third); every claim and decision is refused with 422 once the publication marker is set |

## 8. Organizer / admin

Auth as listed; `step_up` column means the route additionally requires a fresh step-up (403 `ADMIN_STEP_UP_REQUIRED` otherwise).

| Method, path | Auth | Notes |
| --- | --- | --- |
| POST `/v1/admin/events` | organizer | Body `{name, slug, starts_at?, duration_minutes=180, max_participants=50, max_teams=12, timezone="Asia/Kolkata"}` -> 201 `{event_id}`. Duration must be positive; timezone is persisted. Config embeds the provisional-capacity note (ADR-011) |
| POST `/v1/admin/events/{id}/status` | organizer | `{status}`; validated transition, readiness gate before `live` (422 with pending count), sets event window on going live |
| POST `/v1/admin/events/{id}/config` | organizer | `{config, reason (5..500), freeze}`. Weights must sum to 1.0 (422 otherwise). Computes `rule_set_hash` = sha256 of canonical JSON; `freeze:true` snapshots the config onto the event (DAT-04) and increments `rules_version` when the frozen config differs from the current one, forcing re-acceptance. No-op freezes and draft revisions leave `rules_version` unchanged |
| GET `/v1/admin/events/{id}/config/revisions` | organizer | Returns `{config_version, current_config, revisions[]}` with immutable version, config, hash, reason, created and frozen timestamps; latest 100 revisions |
| GET `/v1/admin/events` | organizer | List with status, window, rules/config versions |
| POST `/v1/admin/events/{id}/stages` | organizer | Body `{name, kind="main", grace_seconds=3, config?}`; merges `DEFAULT_STAGE_CONFIG`, computes the stage `rule_set_hash` -> 201 `{stage_id, rule_set_hash}` |
| POST `/v1/admin/stages/{id}/control` | organizer | `{action: seal|arm|start|pause|resume|extend|end, reason, seconds?}`. Reason required (422). `extend` 1..3600 s. See state machine notes in SYSTEM_ARCHITECTURE.md Section 5.2 for the resume caveat |
| POST `/v1/admin/stages/{id}/release` | organizer + step-up | `{action: evaluate|release, reason}`; both actions require a fresh step-up. Evaluate moves ended->evaluating only. Release checks queued/running/dead scoring jobs, unresolved submissions, required open reviews, and (for level stages) participants the deadline auto-submit scanner still owes a submission, then queues `release_feedback` with `publish=true`. The worker repeats the barrier under the stage lock, applies defaults/penalties and commits `feedback_released` plus `results_published_at`, then enqueues the public snapshot. Releasing an already-published stage is idempotent (`already_published`) and re-arms the public snapshot refresh when no post-publication snapshot exists |
| POST `/v1/admin/jobs/{job_id}/requeue` | organizer + step-up | Requeues one dead-lettered job (`attempts` reset, full retry budget, `last_error` cleared) with an audit entry; 422 when the job is not dead, 404 when unknown. This is the supported recovery path when a dead job blocks result publication |
| POST `/v1/admin/events/{id}/teams` | admin + step-up | `{name}` -> 201 `{team_id, join_code}`; event-row lock serializes capacity checks and enforces `max_teams` |
| GET `/v1/admin/events/{id}/teams` | organizer | Event-scoped teams and member counts; join codes are never returned |
| POST `/v1/admin/events/{id}/participants` | admin + step-up | `{email, name, team_id}` -> 201 `{participant_id, email, team_id, password_setup_required}`. Creates a participant account without a password, or assigns an existing passworded participant account to this event team. No invite or activation token is issued. Enforces the per-team member cap (config `max_team_members` = 6) -> 409 `TEAM_FULL` |
| GET `/v1/admin/events/{id}/participants` | organizer | Tenant-scoped registered participant roster (REM-001) including team membership and `password_set`; supports `search` (name/email ILIKE, wildcards escaped, 422 on blank or control characters), `email` (email-substring filter used by the admin console), `team_id` (422 when not a UUID), `limit` (1..500, default 500), `offset`, and REM-028 cursor pagination (`cursor` takes precedence when supplied); returns `participants` plus `next_cursor`, `total`, `limit`, and `offset`; no account lifecycle status, token or password hash data |
| PATCH `/v1/admin/events/{id}/participants/{user_id}/team` | admin + step-up | `{team_id}`; reassigns the participant to another team in the same event. The per-team member cap (config `max_team_members` = 6) applies -> 409 `TEAM_FULL` |
| DELETE `/v1/admin/events/{id}/participants/{user_id}` | admin + step-up | Removes the participant from this event. If they have no other team membership, revokes all sessions and future sign-in is rejected. The user row remains for audit/scoring foreign-key history. |
| POST `/v1/admin/users/{user_id}/password-reset` | admin + step-up | `{password (min 12)}`; updates the password, increments `token_version`, and revokes all sessions and refresh tokens. Admins cannot use this endpoint to reset their own password |
| GET `/v1/admin/events/{id}/challenges` | organizer | Safe challenge version registry: id, slug, title, version, status, hash and timestamps only; no instructions or ground-truth values |
| POST `/v1/admin/events/{id}/challenges` | organizer + step_up | `{slug, title, instructions_markdown?}` -> 201 `{challenge_id}` |
| POST `/v1/admin/challenges/{id}/files` | organizer + step_up | multipart `file` (path = filename); 512 KiB max; traversal rejected (`PATH_INVALID`); upserts file content + rebuilds the line index (first 5000 lines, 500 chars each); refused once status is sealed/published (409 `GROUND_TRUTH_LOCKED`) |
| POST `/v1/admin/challenges/{id}/freeze` | organizer + step_up | Requires >= 1 file; computes `content_hash` over ordered file hashes; sets status sealed (409 `GROUND_TRUTH_LOCKED` otherwise) |
| POST `/v1/admin/challenges/{id}/publish` | organizer | `{stage_id}`; sealed only; sets published and creates the `assignments` row |
| POST `/v1/admin/challenges/{id}/ground-truth/bugs` | organizer + step_up | `{code<=40, title, severity, category, points>0<=1000, root_cause_group, explanation, fix_guidance?, locations<=8, aliases<=12}` -> 201 `{bug_id}`. Writes via `gt_session` only; refused after seal (DAT-03/04) |
| GET `/v1/admin/challenges/{id}/ground-truth/flags` | organizer + step-up | Returns only `{id, flag_key, points, max_awards, position_label, created_at}`. It never returns plaintext flag codes or stored hashes |
| POST `/v1/admin/challenges/{id}/ground-truth/flags` | organizer + step-up | `{flag_key 1..40, code 4..200, points>0<=500, max_awards>=1}` -> 201 `{flag_id, ok}`; unique key and code per challenge; stores only the HMAC hash |
| PATCH `/v1/admin/challenges/{id}/ground-truth/flags/{flag_id}` | organizer + step-up | Partial `{flag_key? 1..40, code?, points?, max_awards?}`; draft/reviewed challenge versions only. Omit `code` to preserve the existing secret. List responses never expose codes or hashes |
| POST `/v1/admin/challenges/{id}/ground-truth/test-results` | organizer + step_up | `{submission_id, tests_passed, tests_total}`; enqueues `apply_test_results` (ADR-019); refused with 422 once the stage publication marker is set; audit scope `scoring` |
| POST `/v1/admin/events/{id}/announcements` | organizer | `{severity: info|warning|critical, body 3..1000}` |
| POST `/v1/admin/events/{id}/time-adjustment` | organizer | `{stage_id, delta_seconds (nonzero, +/-86400 max), reason_code: ACCOMMODATION|OUTAGE|DEVICE_FAILURE|OTHER, user_id?}`; stage and optional active participant must belong to the event in the path (TIM-05) |
| GET `/v1/admin/events/{id}/live` | organizer | Control room: submission status counts, team/participant counts, job queue `{oldest_queued_age_s, dead_letters, dead_letter_jobs[{id, kind, last_error, updated_at}] (10 most recent)}`, review backlog, stages (including `results_published_at` so published vs pending is distinguishable), health probes, kill-switch state. `participants_online_estimate` is accounts-with-membership, not live presence |
| GET `/v1/admin/events/{id}/readiness` | organizer | Checklist rows |
| POST `/v1/admin/events/{id}/readiness/{key}` | organizer | `{state: checked|unchecked|na}`; gates the live transition. Unknown event/key returns 404 |
| GET `/v1/admin/audit/verify` | organizer | Recomputes the hash chain, every scope paged in full (no silent truncation): `{scope, scopes_checked, entries, verified, broken_at|null, broken_scope|null, intact}` |
| GET `/v1/admin/audit` | organizer | `?limit<=500&action=`; newest first, no actor_id in the listing projection |
| GET `/v1/admin/events/{id}/export/{kind}` | organizer | `kind = results|submissions|ledger`; returns `{filename, content}` CSV text, computed on demand |
| GET `/v1/admin/disputes` | organizer | `?event_id=&limit=50&offset=0`; limit 1..100, newest first with deterministic ID tiebreak. Returns `{disputes, total, limit, offset}`; the organizer console pages through results with Load more |
| POST `/v1/admin/disputes/{id}/resolve` | organizer | `{outcome: upheld|rejected, resolution, adjust_points?}`; adjustments must be finite and within the ledger numeric range. Upheld with `adjust_points` appends a `DISPUTE_UPHELD` ledger adjustment (never mutates old entries, DAT-05) and, when the stage is already published, queues a deduplicated public leaderboard refresh (`snapshot_refresh_queued`) |
| POST `/v1/admin/adjustments` | admin + step-up | `{stage_id, team_id, points (nonzero, +/-10000 max), reason<=1000}` -> `MANUAL` ledger adjustment; stage and team must belong to the same event; when the stage is already published a deduplicated public leaderboard refresh is queued (`snapshot_refresh_queued`); audit scope `scoring` |
| POST `/v1/admin/submissions/{submission_id}/rescore` | organizer + step-up | 202; re-runs the deterministic evaluator (REM-007 answer-pack slice): `{reason (3..500)}`; requires a terminal submission (matched_auto / duplicate / rejected_auto / decided / ledgered / disputed) of kind `bug_report` on a stage whose results are not yet published (published-stage corrections use reversal entries instead); audited `scoring.rescore_requested`; returns `{ok, submission_id}` and enqueues the evaluation job. Error: 409 `RESCORE_NOT_AVAILABLE` (non-terminal status, non-bug_report kind, or published stage) |
| GET `/v1/admin/system/health` | organizer | DB probes, job counts by status, oldest queued age, profile, kill switches |
| GET `/v1/ops/flags` | staff | Runtime feature flags: `{flags:[{name, description, overlay_enabled, ceiling_enabled, effective_enabled, reason, changed_at, ceiling_setting}]}`; effective = runtime overlay AND environment ceiling |
| POST `/v1/admin/ops/flags/{name}` | admin + step-up | `{enabled: bool, reason: 1..500}` -> flips one runtime kill switch; audited (`ops.flag_changed`); enabling a flag whose environment ceiling denies it returns 422 `FEATURE_FLAG_INVALID` (flips can only disable). Flags: `flag_runner_enabled`, `flag_ai_assessment_enabled`, `flag_auto_submit_enabled`, `flag_submissions_enabled`, `flag_disputes_enabled`, `flag_hidden_tests_enabled`. API processes see a flip within 5 s; the worker on its next cycle |
| POST `/v1/admin/integrity/scan` | admin + step-up | Anti-collusion scan report `{checks:{same_ip_different_team, duplicate_payload_hash_across_teams, submissions_with_concurrent_sessions}}`; privacy-preserving (hashed IPs, no report contents); audited (`integrity.scan`); reports `no data` where no signal exists |

**Event account policy:** There are no public account-activation or self-service password-reset endpoints. All accounts are created by administrators. Participant registration is event/team-scoped through the admin endpoint above; global `/auth/register` is limited to staff roles and requires an administrator-assigned password plus step-up. Only a participant with an existing team membership and no password can choose an initial password on first sign-in. Mailbox ownership is intentionally not verified for this participant first-password claim; registered participant email addresses must be distributed through a controlled channel. Staff passwords are always administrator-assigned. Unknown emails, passwordless staff accounts and participants without team membership receive the same generic invalid-credentials response as incorrect passwords. No invite tokens, activation links, account lifecycle status or public reset tokens are used. Migrations `0006_remove_legacy_account_tokens.sql`, `0007_remove_account_status.sql` and `0008_drop_team_status.sql` remove the old token stores, the account lifecycle column and the obsolete team status column. Participant registration, team creation, team moves/removal and password reset are admin-only and require step-up confirmation. Passwords are delivered in person or through an organization-approved authenticated one-to-one channel, never by email or public/team/event chat. The Setup & scoring page also exposes stage and team creation, configuration revision history/editing, event-scoped time adjustment, and admin-only step-up score adjustments. (REM-004's stricter no-claim proposal was superseded by this owner-chosen policy, PR 59/60 lineage.)

## 9. Error codes (catalog)

The API uses the following stable response codes:

- Authentication: `AUTH_INVALID_CREDENTIALS` (401), `AUTH_TOKEN_EXPIRED` (401), `AUTH_SESSION_REVOKED` (401), `AUTH_RATE_LIMITED` (429), `AUTH_FORBIDDEN` (403), `ADMIN_STEP_UP_REQUIRED` (403), `RULES_NOT_ACCEPTED` (403).
- Round and submission lifecycle: `ROUND_NOT_ACTIVE` (409), `ROUND_PAUSED` (409), `ROUND_ENDED` (409), `SUBMISSION_INVALID` (422), `SUBMISSION_CAP_REACHED` (429), `SUBMISSION_COOLDOWN` (429), `IDEMPOTENCY_CONFLICT` (409), `DRAFT_VERSION_CONFLICT` (412), `NOT_FOUND` (404), `VALIDATION_ERROR` (422), `RELEASE_BLOCKED` (409), `REASON_REQUIRED` (422), `RESCORE_NOT_AVAILABLE` (409), `FINALIZE_BLOCKED` (409), `CLIENT_VERSION_UNSUPPORTED` (426), `AUDIT_CHAIN_BROKEN` (409).
- Transport: `PAYLOAD_TOO_LARGE` (413).
- Repository and level flow: `REPO_ALREADY_LOCKED` (409), `REPO_NOT_LOCKED` (409), `LEVEL_NOT_OPEN` (409), `TEAM_GATE_BLOCKED` (409), `LEVEL_ALREADY_SUBMITTED` (409), `TEAM_FULL` (409).
- Artifact and location input: `ARTIFACT_INVALID` (422), `ARTIFACT_REQUIRED` (422), `LOCATION_INVALID` (422), `FILE_NOT_FOUND` (404), `PATH_INVALID` (400).
- Runner and service: `RUN_RATE_LIMITED` (429), `RUN_LANGUAGE_UNSUPPORTED` (422), `RUNNER_UNAVAILABLE` (503), `KEY_NOT_AVAILABLE` (425), `SERVICE_DEGRADED` (503), `HIDDEN_TESTS_UNAVAILABLE` (501).
- Ground-truth and flags: `GROUND_TRUTH_LOCKED` (409), `FLAG_INVALID` (422), `FLAG_ALREADY_SUBMITTED` (409).
- Feature flags and kill switches: `FEATURE_FLAG_INVALID` (422), `SUBMISSIONS_DISABLED` (503), `DISPUTES_DISABLED` (503).
- Internal: `INTERNAL_ERROR` (500).

The four-level flow codes above are raised by the corresponding server-side repository, gate, submit, and artifact validations. `RUNNER_UNAVAILABLE` is raised by the disabled runner endpoints; `SERVICE_DEGRADED` is raised by artifact-storage failure handling. `KEY_NOT_AVAILABLE` is raised by challenge-file reads while a stage is armed or active before its `starts_at` (armed/pre-start reads are 425 so a cached SPA does not mislead during setup); `RUN_RATE_LIMITED`, `RUN_LANGUAGE_UNSUPPORTED`, `FLAG_INVALID`, and `FLAG_ALREADY_SUBMITTED` remain compatibility codes not raised by current routes. CTF flag submissions use the generic submission path and return the ordinary submission receipt; invalid/duplicate outcomes are represented in evaluator state and remain hidden until publication. CTF flag intake shares the report caps and cooldown configuration (`max_flags_per_round` falls back to `max_reports_per_round`; REM-058).

Rate limiting is an in-process sliding-window bucket keyed by identity (`deps.rate_limit`, NET-01 identity keys). Keys are evicted once their newest hit is older than the widest window in use (300s): a key with no live hits behaves exactly like a fresh key, so eviction is lossless and 429 traffic cannot pin stale keys. The map is capped at 10,000 entries; when the cap is reached the limiter sweeps and, if the cap still binds, a brand-new key is served untracked (fail open) instead of locking new identities out of the platform - tracked keys always keep their limits. Rate-limit and cooldown errors include `retry_after_s` in their details, and the API mirrors it as a `Retry-After` header for `AUTH_RATE_LIMITED` and `SUBMISSION_COOLDOWN`. SEC-07 caveat: the bucket is still per-replica and resets on restart. `max_concurrent_requests_per_user` exists in `config.py` but no middleware enforces it yet.

Known UUID path parameters (`event_id`, `stage_id`, `team_id`, `user_id`, `challenge_id`, `submission_id`, `item_id`, `session_id`, `flag_id`, `dispute_id`) are validated at the API boundary. Malformed values return 422 `VALIDATION_ERROR`; well-formed but nonexistent IDs keep their established 404 `NOT_FOUND` responses.

## 10. Four-level event flow endpoints (added 2026-11-25)

All participant routes below enforce: identity from the token, rules
acceptance, live event, and the server-owned node pointer. Details and
semantics: `docs/EVENT_FLOW.md`. Admin additions live under the existing
admin boundary.

| Endpoint | Method | Role | Notes |
| --- | --- | --- | --- |
| GET `/v1/levels` | auth | participant | Level catalog with gate state, per-level participant status, `max_points` evaluation ceiling (or null), and the pointer |
| GET `/v1/levels/{n}/gate` | participant | `allowed, reason, waiting_on[]`; authoritative at call time, never cached |
| GET `/v1/levels/{n}/content` | participant | Explanation-node content plus gate state, repo options and deadlines |
| GET `/v1/levels/{n}/workspace` | participant | Enters the execution node: gate enforced server-side, pointer explain->exec, file list, editable flag, draft |
| GET/PUT `/v1/levels/{n}/draft` | participant | Versioned server draft per level; PUT rejected once the level is submitted |
| POST `/v1/levels/{n}/submit` | participant | 202 receipt; ordered transaction identical to the v1 flow (idempotency reservation, stage lock, one clock read, gate re-check, payload validation, artifact binding, pointer advance in ONE transaction) |
| POST `/v1/levels/{n}/tests/run` | participant | REM-043: optional hidden functional test run. Requires `HIDDEN_TEST_RUNNER_PATH` AND the runtime `flag_hidden_tests_enabled` kill switch; 501 `HIDDEN_TESTS_UNAVAILABLE` when unavailable, disabled or timed out, with the manual two-person recording protocol as the fallback. Audited (`tests.hidden_run`); per-run output capped, never raw GT |
| GET `/v1/progress` | participant | Pointer, per-level statuses, teammates, repo choice, live gates |
| GET `/v1/team` | auth | Team, members with lead badge, per-level statuses, locked option |
| POST `/v1/team/repo-lock` | participant (lead only) | `{option, confirm:true}` + `Idempotency-Key`; 403 non-lead, 409 `REPO_ALREADY_LOCKED` on conflicting choice, idempotent replay |
| GET `/v1/team/score` | auth | Cumulative `points` plus per-level `points`, evaluation `score`, `max_points`, and `evaluation_status` (`not_released`, `not_submitted`, `evaluating`, `complete`). REM-009: point-bearing fields (`total`, `points`, `score`, per-level `total`/`points`/`score`, `components`) are `null` until that stage's results are published, never zero. Points include every ledger entry; level score excludes `ctf_bonus`. Legacy `total` remains an alias for points, and `released_total` keeps its existing release-gated meaning |
| GET `/v1/repo/tree`, GET `/v1/repo/files/{path}` | participant | Read-only delivery of the team's locked option only; the repo path passes the strict REM-024 segment guard (`_safe_repo_path`) and is canonicalized with the same shared `normalize_virtual_path` helper as challenge file reads, so traversal/backslash/dot-segment keys raise `PATH_INVALID` and the read resolves the same canonical key on every platform; levels above the pointer are 409 |
| POST `/v1/uploads` | participant | `.zip/.diff/.patch` staging for the current level; central-directory-only ZIP inspection (no extraction in the API process): absolute paths, `..`, duplicate names, symlink/device entries, entry-count and decompression caps rejected |
| POST `/v1/runs`, GET `/v1/runs/{id}` | participant | Runner disabled (ADR-010): 503 `RUNNER_UNAVAILABLE`; saving and submission continue |
| POST `/v1/admin/teams/{id}/repo-lock` | organizer + step_up | Audited set/override with reason; `lock_source=admin_override` |
| POST `/v1/admin/events/{id}/repo-options` | organizer + step_up | Data-driven option registration bound to a challenge version |
| GET `/v1/admin/events/{id}/progress` | organizer | Team x member x level progression matrix |
| POST `/v1/admin/jobs/auto-submit` | organizer | Manual enqueue of the deadline scan (the worker also scans every 10 s) |
| POST `/v1/admin/events/{id}/levels/bootstrap` | organizer | Creates missing level stages (kind=level, ordinals 1-4) |

New error codes: `REPO_ALREADY_LOCKED` 409, `REPO_NOT_LOCKED` 409,
`LEVEL_NOT_OPEN` 409, `TEAM_GATE_BLOCKED` 409, `LEVEL_ALREADY_SUBMITTED` 409,
`ARTIFACT_INVALID` 422, `ARTIFACT_REQUIRED` 422, `LOCATION_INVALID` 422.
`RUNNER_UNAVAILABLE` is now actually raised by the run endpoints (was
spec-only before this branch).

Submission kinds: the level surface writes `level_report` (Levels 1-2, flag
list with ordered locations) and `level_artifact` (Levels 3-4, zip/diff/patch
binding or a server-computed draft diff) into the existing `app.submissions`
table; evaluation runs through the `evaluate_level_submission` job and the
same append-only ledger. The v1 `/v1/submissions` surface is unchanged and
the single-stage endpoints ignore `kind='level'` stages explicitly.

## 11. Malpractice telemetry and incident workflow (added 2026-11-29, migration 0015)

Participant telemetry is silent and best-effort: the client observes
copy/paste and devtools-shortcut events and POSTs them while the token's
participant is in a live team; the server derives team/event/stage from the
authenticated membership (never from the body), ignores `occurred_at`
(participant clocks are untrusted) and stores the server-observed time.

| Method, path | Role | Limits | Notes |
| --- | --- | --- | --- |
| POST `/v1/malpractice/events` | participant (team member of a live event) | 30/min per user | Silent `200 {"ok": true}` ack for any accepted event. Body `{type: clipboard_copy|clipboard_paste|ctrl_c|ctrl_v|ctrl_shift_i|repeated_suspicious_activity|admin_warning|other, detail?, occurred_at? (ignored), metadata?}`. Non-finite metadata values (NaN/Infinity) are rejected with 422 `VALIDATION_ERROR` instead of failing at the jsonb boundary. Repeated same-type events within 10 minutes coalesce into one incident: severity starts `medium` for `ctrl_shift_i` or pastes with `metadata.length >= 200` (otherwise `low`) and escalates to `high` from the third event on. Telemetry never returns incident ids |
| GET `/v1/admin/malpractice/event-types` | organizer | - | Supported incident types with labels: `{types:[{value,label}]}` |
| GET `/v1/admin/events/{event_id}/incidents` | organizer | - | Tenant-scoped (`require_event_in_tenant`); filters `type`, `status`, `severity`, `team_id` (UUID), `limit` 1..100, `offset`; newest first. Returns `{incidents, total, limit, offset}` |
| GET `/v1/admin/incidents/{incident_id}` | organizer | - | Tenant-scoped incident with full timeline (`incident_events`) and investigation notes |
| PATCH `/v1/admin/incidents/{incident_id}/status` | organizer | - | `{status, severity?}`; state machine `new -> under_review -> confirmed/dismissed` (each status may also reopen to `under_review`, `action_taken` is terminal); illegal transitions 422. Audited (`incident.status_changed`) |
| POST `/v1/admin/incidents/{incident_id}/notes` | organizer | - | `{body 1..2000}`; appends an investigation note and a `note_added` timeline event. Audited (`incident.note_added`) |
| POST `/v1/admin/incidents/{incident_id}/warning` | organizer | - | `{body}`; writes `app.warnings`, flags the incident `warning_issued`, appends a `warning_issued` timeline event. Audited (`incident.warning_issued`) |
| POST `/v1/admin/incidents/{incident_id}/penalty` | admin + step-up | - | Human-confirmed penalty `{amount > 0, <= 2 decimals, reason, confirm:true}`. Requires status `confirmed` and a stage; appends an append-only `MALPRACTICE` ledger row (`category='malpractice'`, `incident_id` set), flips the incident to `action_taken`, sets `penalty_applied`. Duplicate application is idempotent-conflict (409 `IDEMPOTENCY_CONFLICT`); a row lock plus `penalty_applied` guard the append. Audited (`malpractice.penalty_applied`) |

Malformed `event_id`/`incident_id` path parameters are rejected at the boundary with 422 `VALIDATION_ERROR` (not a 500). Every route is tenant-scoped: an organizer/admin of another tenant gets a non-enumerating 404 for foreign events and incidents (REM-001). Telemetry ingestion is audited per event (`malpractice.event_received`).

## REM-052: Drift status (2026-11-28)

Runtime behavior that has drifted from earlier reference material, recorded
here so integrators use the current shapes (REM-052):

- `GET /v1/team/score` returns `{released: bool, ...}` where the top-level
  `total`/`points` (and per-level `total`/`points`/`score`) are nullable:
  they are `null` until the corresponding stage's feedback is released
  (REM-009 redaction), not zero.
- The review queue and several admin lists (events, participants, audit
  entries, disputes) now return cursor-paginated envelopes
  (`{items..., next_cursor}`; the review queue also carries `total`, the
  announcements envelope is `{event_id, announcements, next_cursor}` and
  the disputes list keeps offset paging when no cursor is supplied)
  instead of plain arrays. A malformed cursor is a 422
  `VALIDATION_ERROR`, not a 500.
- `GET /v1/results/{stage_id}` before publication is a hard 409
  `RELEASE_BLOCKED` (REM-009 fail-closed gate), and after publication
  includes `rank` (REM-049: own-team rank among released stage totals).
- `/v1/state`, `/v1/config` and the leaderboard support ETag/`If-None-Match`
  conditional requests: an unchanged payload short-circuits to `304` with an
  empty body (REM-055).
- Rate-limit and cooldown 429s (`AUTH_RATE_LIMITED`, `SUBMISSION_COOLDOWN`)
  carry a `Retry-After` response header with the real remaining seconds
  (REM-022); cap errors carry no invented retry hint.
- A minimum-client-version gate is enforced by middleware on `/v1` requests
  when `minimum_client_version` is set: requests carrying an
  `X-Client-Version` header below the minimum, or omitting the header
  entirely, are rejected with 426 `CLIENT_VERSION_UNSUPPORTED` (REM-075).

The publication marker is added by `0011_stage_results_publication.sql`. Do not backfill legacy released stages from `feedback_released`; the prior release path could expose incomplete results. Participants remain hidden until an explicit release succeeds and the worker commits `results_published_at`.


## Result publication semantics

Stage status `released` alone does not expose results. The additive `0011_stage_results_publication.sql` migration adds the nullable `results_published_at` completion marker; it is not backfilled for legacy rows. Evaluate and Release are separate step-up-protected organizer operations. Evaluate starts evaluation only. Release checks for queued, running or dead scoring jobs, unresolved submissions and required open review items, then enqueues the publication worker. The worker repeats the barrier under the stage row lock and commits the marker, per-submission feedback flags/visible points, and public leaderboard refresh enqueue in one transaction. Participant results, leaderboard, team score and submission verdict details fail closed until publication completes. The per-submission `feedback_released` field is an additional gate, not a replacement for the stage marker.
