Status: describes the implementation as of 2026-12-05 (REM-002 Waves 1-5 process split; v3.6 sections added 2026-11-30, migrations 0017-0019)

# API Reference

Base URL: same origin as the SPA, paths under `/v1` (plus the unversioned `GET /health`). Development OpenAPI/Swagger is served at `/v1/docs` and `/v1/openapi.json` only when `ENVIRONMENT=development` (wired in each app factory — `participant_app.py` / `staff_app.py` post-split; `main.py` pre-split). Every response carries `X-Request-Id`; every error uses one envelope:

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
| GET `/health` | Real probes, never fabricated green | 200 `{status:"ok", database_app:"up", database_gt:"owned-by-evaluator", clock, pool_app}` or 503 `{status:"degraded", ...}`; `database_gt` is an OWNERSHIP MARKER (the API process holds no GT credential; the evaluator owns GT), never an "up" probe — a checklist demanding `database_gt: up` fails a healthy stack. A failed app-DB probe adds `database_app_error` with the exception class name. The `?detail=full` worker/queue branch (REM-056) is staff-app-only post-split; the participant `/health` ignores `detail` |
| GET `/v1/time` | Server clock (unauthenticated) | `{server_time_ms, server_time}` from `clock_timestamp()` |
| GET `/readyz` | Readiness probe (liveness stays on `/health`): database + schema/migration state | 200 `{status:"ready", checks:{database_app, schema}}` or 503 with the failed check; post-split the STAFF `/readyz` additionally carries a `database_gt` check (a `SELECT 1` through the gt_author DSN), so a GT outage fails staff readiness 503 by design — the participant `/readyz` never gains that key |

## 2. Auth and account

| Method, path | Role | Limits / notes | Body | Response, errors |
| --- | --- | --- | --- | --- |
| POST `/v1/auth/login` | anon | 20/min per IP + 10/min per email; password min 12 chars | `{email, password}` | Only admin-registered accounts can sign in. Unknown emails and wrong passwords return generic 401 `AUTH_INVALID_CREDENTIALS`. Only a passwordless participant who already has a team membership may claim an initial password at first sign-in. Staff accounts are created with an administrator-assigned password. This event deliberately does not verify mailbox ownership before a participant's first password claim. Errors: 401 `AUTH_INVALID_CREDENTIALS` for every rejected sign-in (unknown email, wrong password, passwordless staff, participant without a team membership); 429 `AUTH_RATE_LIMITED` when either login bucket trips. Success sets the HttpOnly refresh cookie and returns the access token and user. AUTH-10 reclaims zombie sessions and evicts the oldest live session at the cap. |
| POST `/v1/auth/refresh` | cookie | CSRF: `Origin` must equal an allow-listed origin AND header `X-BHCTF-Client` must be present (NET-05) | none | `{access_token, expires_at, server_time}`; rotates the refresh family. Reuse of a rotated token within 10 s grace returns the same successor (AUTH-04); reuse outside grace revokes the whole family and session. Errors: 403 `AUTH_FORBIDDEN` (bad Origin/header), 401 `AUTH_SESSION_REVOKED` |
| POST `/v1/auth/logout` | any | bearer required | none | `{ok:true}`; revokes all refresh tokens and the session, clears cookie |
| POST `/v1/auth/register` (admin origin only — PR final R3: staff app route, rejected at the public origin) | admin + step-up | Staff account creation; the password is assigned by the administrator, not claimed by the staff member. | `{email, name, role: reviewer|organizer|admin, password (min 12)}` | 201 `{ok, email, role, message, password_setup_required:false}`. Participant accounts are created by `POST /v1/admin/events/{id}/participants`.
| POST `/v1/auth/step-up` | any | 5 failures/300 s per user | `{password}` | `{ok, valid_until}`; records `sessions.step_up_at = now()`. Error: 401 `AUTH_INVALID_CREDENTIALS` |
| GET `/v1/me` | any | none | none | `{id, email, name, role, team{id,name,join_code,event_id,slug,event_status}|null, rules_accepted, rules_version}` |
| GET `/v1/me/sessions` | any | none | none | `[{id, created_at, last_seen_at, device(user_agent, 80 chars)}]` for unrevoked sessions |
| DELETE `/v1/me/sessions/{session_id}` | any | own sessions only | none | `{ok:true}`; revokes that session and its refresh tokens. Unknown or foreign session id returns generic 404 `NOT_FOUND` |
| POST `/v1/me/acceptances` | any | none | `{version?}`; if provided it must equal the server's current rules version | `{ok, rules_version}`; inserts `acceptances` (unique per user+version) with hashed IP. A stale or future version returns 422 `VALIDATION_ERROR` |

## 3. Round state and participant config

| Method, path | Role | Notes |
| --- | --- | --- |
| GET `/v1/state` | any authenticated | Latest stage of the latest event in ready/live/closed/finalized; when the tenant has no classic (`kind <> 'level'`) stage (a pure four-level event) the current level stage is selected instead (AUD-009, deterministic: active > paused > armed > draft/sealed > terminal; lowest in-play ordinal first, highest terminal ordinal; same tenant clause). Returns `{server_time, round{id,name,kind,status,event_status,starts_at,ends_at_effective,grace_seconds,paused}, rules_version, announcements_version, leaderboard_version, leaderboard_visibility}`. `announcements_version` counts only announcements the caller's role can see (same audience filter as `GET /v1/announcements`). `ends_at_effective` includes summed `time_adjustments` for the caller (global + per-user). Participants poll this every 5 s |
| GET `/v1/config` | any authenticated | Safe operational config only (TIM-safe), for a stage selected with the same tenant window as `/v1/state` (including the level-only fallback, so `LevelWorkspace`'s `runner_enabled` read stops 404ing; the classic tie-break can still differ between the two endpoints): `{stage_id, grace_seconds, runner_enabled, ai_assessment_enabled, scoring_weights, ctf_bonus_cap_points, limits{feedback_mode, leaderboard_mode, leaderboard_delay_s, max_span, max_reports_per_file, max_reports_per_round, file_cooldown_s, location_tolerance_lines, ctf_bonus_cap_points, penalty}, schedule}`. Never leaks ground-truth material (DAT-03) |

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
| GET `/v1/review/queue` | staff | Open/claimed items ordered by priority then age, limit 200. Optional `status` filter must be one of `open`/`claimed`/`decided` (anything else 422, never a silent empty page). Item: `{review_item_id, submission_id, kind, title, file_path, line_range, category, received_at, priority, status, claimed_by_me}` |
| POST `/v1/review/items/{item_id}/claim` | reviewer | (DEC-6: enforced by `backend/app/role_matrix.json`; organizers/admins are monitor-only on the review queue.) Row locked; refuses items claimed by another reviewer within the 10-minute claim timeout (`CLAIM_TIMEOUT_MIN`); flips submission `needs_review` -> `in_review` only (other statuses such as `matched_auto` are preserved so claim+release restores the pre-claim state); fresh claims and stale takeovers are audited as `review.claimed` (entity `review_item`, scope `review`) with `took_over_stale: bool`; refused with 422 once the stage publication marker (`results_published_at`) is set |
| POST `/v1/review/items/{item_id}/release` | reviewer | (DEC-6 role matrix.) Body `{reason (3..500, required)}`. Claimer-only: releases the caller's own active claim, returns the item to the open pool (`status='open'`, `claimed_by`/`claimed_at` null) and reverts the submission `in_review` -> `needs_review`; audited as `review.claim_released` (entity `review_item`, scope `review`) with the reason. Foreign live or stale claim 403 (the remedy is the 10-minute claim takeover); decided item 422; published stage 422; no active claim or repeat release is idempotent `200 {ok: true, released: false}` with no audit row; a real release returns `{ok: true, released: true}` |
| GET `/v1/review/items/{item_id}` | staff | `{review_item_id, status, claimed_by_me, submission{id, kind, title, payload, file_path, line_range, category, received_at, receipt_code, flag_code, status}, file{content, lang, line_count}|null, team_total_reports}`. Participant text is data, rendered as plain text by the SPA (EVA-05) |
| POST `/v1/review/items/{item_id}/decision` | reviewer | (DEC-6 role matrix; the former admin bypass is removed.) Body `{decision, rubric{functionality, root_cause, code_quality, testing, evidence (0..1)}, notes?<=2000}`. Decision values: `accept_full | accept_partial | duplicate | reject_invalid | unplanned_valid | needs_second_review`. Writes `app.reviews`, sets item `decided`, updates submission status, enqueues `apply_review_outcome`, writes audit with scope `review`. `needs_second_review` instead creates a second, independent review item for a different reviewer in the same transaction (the first reviewer can neither claim nor decide it, and a second review cannot request a third); every claim and decision is refused with 422 once the publication marker is set |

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
| GET `/v1/admin/users` | organizer | Tenant-scoped staff directory for the admin console (organizer + admin, read-only; staff registration, password reset and session revocation on these accounts remain admin-only and step-up gated). `?role=` accepts `participant|reviewer|organizer|admin|staff`, where `staff` is the shorthand for reviewer+organizer+admin (any exact role value is also accepted); `limit` 1..500 (default 100), `offset`; returns `{users, total, limit, offset}`, each user `{id, email, name, role, created_at, last_login_at (newest session creation time, used as the login proxy because `app.users` records no login timestamp), active_sessions (true total), sessions (10 newest per account)}`; a read endpoint that writes no audit entry |
| POST `/v1/admin/sessions/{session_id}/revoke` | admin + step-up | Revokes a lost or compromised session and its refresh-token family; the target can be any tenant user (staff sessions via the console, and deliberately participants as part of the live malpractice response playbook). Audited `admin.session_revoked`; foreign, missing and already-revoked ids all return the same non-enumerating 404 `NOT_FOUND` |
| GET `/v1/admin/events/{id}/challenges` | organizer | Safe challenge version registry: id, slug, title, version, status, hash and timestamps only; no instructions or ground-truth values |
| POST `/v1/admin/events/{id}/challenges` | organizer + step_up | `{slug, title, instructions_markdown?}` -> 201 `{challenge_id}` |
| POST `/v1/admin/challenges/{id}/files` | organizer + step_up | multipart `file` (path = filename); 512 KiB max; traversal rejected (`PATH_INVALID`); upserts file content + rebuilds the line index (first 5000 lines, 500 chars each); refused once status is sealed/published (409 `GROUND_TRUTH_LOCKED`) |
| POST `/v1/admin/challenges/{id}/freeze` | organizer + step_up | Requires >= 1 file; computes `content_hash` over ordered file hashes; sets status sealed (409 `GROUND_TRUTH_LOCKED` otherwise) |
| POST `/v1/admin/challenges/{id}/publish` | organizer | `{stage_id}`; sealed only; sets published and creates the `assignments` row |
| POST `/v1/admin/challenges/{id}/ground-truth/bugs` | organizer + step_up | `{code<=40, title, severity, category, points>0<=1000, root_cause_group, explanation, fix_guidance?, locations<=8, aliases<=12}` -> 201 `{bug_id}`. Writes via `gt_session` only; refused after seal (DAT-03/04) |
| GET `/v1/admin/challenges/{id}/ground-truth/flags` | organizer + step-up | Returns only `{id, flag_key, points, max_awards, position_label, created_at}`. It never returns plaintext flag codes or stored hashes |
| POST `/v1/admin/challenges/{id}/ground-truth/flags` | organizer + step-up | `{flag_key 1..40, code 4..200, points>0<=500, max_awards>=1}` -> 201 `{flag_id, ok}`; unique key and code per challenge; stores only the HMAC hash |
| PATCH `/v1/admin/challenges/{id}/ground-truth/flags/{flag_id}` | organizer + step-up | Partial `{flag_key? 1..40, code?, points?, max_awards?}`; draft/reviewed challenge versions only. Omit `code` to preserve the existing secret. List responses never expose codes or hashes |
| POST `/v1/admin/challenges/{id}/ground-truth/test-results` | organizer + step_up | Records offline functional-test results per submission and enqueues the ledger job (ADR-019). Aggregate contract for `bug_report`/`level_report` submissions: `{submission_id, tests_passed>=0, tests_total>0<=10000}` -> `{ok}`, enqueues `apply_test_results`. Per-ticket contract for Level 3/4 `level_artifact` submissions (AUD-002): `{submission_id, tickets: [{ticket_id 1..64, tests_passed>=0, tests_total>0<=10000}]}` -> `{ok, level_no, tickets_recorded}`, enqueues `apply_level_test_results`, which pays the `functional_test` component per ticket whose award unit the team already claimed (to the claim-holder submission; `tests_passed>=1` required) and converges both orderings - results recorded before or after the reviewer accept - to the same totals, exactly-once under job redelivery. One contract per request: the per-ticket list XOR the aggregate counts (mixed -> 422); a `tickets` payload for an aggregate-kind submission -> 422; aggregate counts on a `level_artifact` request -> 422. Ticket ids are validated against the stage's frozen repair set: unknown or duplicate -> 422 with `{unknown, expected}`; first-outcome-final: a ticket already recorded for (stage, team, level) -> 422 with `already_recorded` (corrections use the manual ledger adjustment path); `tests_passed > tests_total` -> 422. The submission must belong to the challenge in the path and its event (cross-challenge references 422 here, not in the worker); refused with 422 once the stage publication marker is set; recordable only while the stage is active/paused/ended/evaluating/released/final; audit scope `scoring` |
| POST `/v1/admin/events/{id}/announcements` | organizer | `{severity: info|warning|critical, audience: all|participants|staff (default all), body 3..1000}`; audience is persisted and enforced by the `GET /v1/announcements` read filter (unknown value -> 422 `VALIDATION_ERROR`) |
| POST `/v1/admin/events/{id}/time-adjustment` | organizer | `{stage_id, delta_seconds (nonzero, +/-86400 max), reason_code: ACCOMMODATION|OUTAGE|DEVICE_FAILURE|OTHER, user_id?}`; stage and optional active participant must belong to the event in the path (TIM-05) |
| GET `/v1/admin/events/{id}/live` | organizer | Control room: submission status counts, team/participant counts, job queue `{oldest_queued_age_s, dead_letters, dead_letter_jobs[{id, kind, last_error, updated_at}] (10 most recent)}`, review backlog, stages (including `results_published_at` so published vs pending is distinguishable), health probes, kill-switch state. `participants_online_estimate` is accounts-with-membership, not live presence |
| GET `/v1/admin/events/{id}/readiness` | organizer | Checklist rows |
| POST `/v1/admin/events/{id}/readiness/{key}` | organizer | `{state: checked|unchecked|na}`; gates the live transition. Unknown event/key returns 404 |
| GET `/v1/admin/audit/verify` | organizer | Recomputes the hash chain, every scope paged in full (no silent truncation): `{scope, scopes_checked, entries, verified, broken_at|null, broken_scope|null, intact}` |
| GET `/v1/admin/audit` | organizer | `?limit (1..500, default 100; 500 = MAX_AUDIT_PAGE_SIZE, shared with the console's Load-more clamp so the UI cannot out-run the server cap)&cursor=&action=&action_prefix=&actor_id=&entity_type=&entity_id=`; newest first. `cursor` is the last `seq` returned (send it back to page older entries; `next_cursor` is null once a page is short); response `{entries, next_cursor, total}`. `action` matches exactly; `action_prefix` matches the leading action segment (e.g. `incident.`) as an escaped `LIKE` on a bound parameter (max length 60), so `%`, `_` and backslash still match literally, and a blank value is a 422 `VALIDATION_ERROR`. No actor_id in the listing projection |
| GET `/v1/admin/events/{id}/export/{kind}` | organizer | `kind = results|submissions|ledger`; returns `{filename, content}` CSV text, computed on demand |
| GET `/v1/admin/disputes` | organizer | `?event_id=&limit=50&offset=0`; limit 1..100, newest first with deterministic ID tiebreak. Returns `{disputes, total, limit, offset}`; the organizer console pages through results with Load more |
| POST `/v1/admin/disputes/{id}/resolve` | organizer | `{outcome: upheld|rejected, resolution, adjust_points?}`; adjustments must be finite and within the ledger numeric range. Upheld with `adjust_points` appends a `DISPUTE_UPHELD` ledger adjustment (never mutates old entries, DAT-05) and, when the stage is already published, queues a deduplicated public leaderboard refresh (`snapshot_refresh_queued`) |
| POST `/v1/admin/adjustments` | admin + step-up | `{stage_id, team_id, points (nonzero, +/-10000 max), reason<=1000}` -> `MANUAL` ledger adjustment; stage and team must belong to the same event; when the stage is already published a deduplicated public leaderboard refresh is queued (`snapshot_refresh_queued`); audit scope `scoring` |
| GET `/v1/admin/events/{id}/ledger` | organizer | Append-only score-ledger read for one event (the admin Scoreboard history): `?team_id=` (422 when not a UUID), `?kind=` (award|bonus|penalty|adjustment|reversal, 422 otherwise), `limit` 1..200 (default 50), `offset`; newest first with a deterministic id tiebreak; returns `{entries, total, limit, offset}` joined to team names; correction rows travel as their own reversal/adjustment entries and are never aggregated away |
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
- Artifact and location input: `ARTIFACT_INVALID` (422), `ARTIFACT_REQUIRED` (422), `ARTIFACT_QUOTA_EXCEEDED` (429), `LOCATION_INVALID` (422), `FILE_NOT_FOUND` (404), `PATH_INVALID` (400).
- Runner and service: `RUN_RATE_LIMITED` (429), `RUN_LANGUAGE_UNSUPPORTED` (422), `RUNNER_UNAVAILABLE` (503), `KEY_NOT_AVAILABLE` (425), `SERVICE_DEGRADED` (503), `HIDDEN_TESTS_UNAVAILABLE` (501).
- Ground-truth and flags: `GROUND_TRUTH_LOCKED` (409), `FLAG_INVALID` (422), `FLAG_ALREADY_SUBMITTED` (409).
- Feature flags and kill switches: `FEATURE_FLAG_INVALID` (422), `SUBMISSIONS_DISABLED` (503), `DISPUTES_DISABLED` (503).
- Workspace (v3.6): `WORKSPACE_LEASE_EXPIRED` (401; reauthorization semantics  -  the client re-issues a lease via `POST /v1/workspaces/lease` or `POST /v1/workspaces/{id}/lease/renew` instead of retrying), `WORKSPACE_NOT_OPEN` (409), `WORKSPACE_QUOTA_EXCEEDED` (429), `WORKSPACE_BACKPRESSURE` (429, `Retry-After`), `WORKSPACE_NOT_READY` (409), `WORKSPACE_BASE_MISMATCH` (409), `WORKSPACE_STATE_CORRUPT` (500), `REVISION_CONFLICT` (409, details carry `current_revision`, `state_hash` and the server full document), `NOT_DUE` (409), `COMPACT_BLOCKED` (409).
- Execution (v3.6): `EXECUTION_DISABLED` (503), `EXECUTION_QUEUE_FULL` (429, carries `Retry-After`), `EXECUTION_ALREADY_QUEUED` (429), `EXECUTION_UNAVAILABLE` (503), `TOOLCHAIN_UNAVAILABLE` (503), `COMMAND_NOT_ALLOWED` (422), `SESSION_NOT_ADMITTED` (409), `SESSION_LIMIT_REACHED` (429), `LEASE_MISMATCH` (409), `PROVIDER_NOT_APPROVED` (422), `ADVISORY_DISABLED` (503).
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
| POST `/v1/levels/{n}/recover` | participant | Reopens a level auto-submitted as `missed` (F-B-02): resets its participant status to `available` and moves the pointer back to that level's explain node. Only a `missed` level can be recovered and only while its window plus grace is open (409 `ROUND_ENDED` "The level window is closed." otherwise; 422 `VALIDATION_ERROR` for a non-missed level). Audited (`level.recovered`); consumed by the participant dashboard's Recover action on missed rows, which mirrors this gate client-side off the row's `ends_at_effective` and stage status — the action renders only while the window is plausibly open and a muted "window closed" chip otherwise; the server stays authoritative |
| POST `/v1/levels/{n}/tests/run` | participant | REM-043: optional hidden functional test run. Requires `HIDDEN_TEST_RUNNER_PATH` AND the runtime `flag_hidden_tests_enabled` kill switch; 501 `HIDDEN_TESTS_UNAVAILABLE` when unavailable, disabled or timed out, with the manual two-person recording protocol as the fallback. Audited (`tests.hidden_run`); per-run output capped, never raw GT |
| GET `/v1/progress` | participant | Pointer, per-level statuses, teammates, repo choice, live gates |
| GET `/v1/team` | auth | Team, members with lead badge, per-level statuses, locked option |
| POST `/v1/team/repo-lock` | participant (lead only) | `{option, confirm:true}` + `Idempotency-Key`; 403 non-lead, 409 `REPO_ALREADY_LOCKED` on conflicting choice, idempotent replay |
| GET `/v1/team/score` | auth | Cumulative `points` plus per-level `points`, evaluation `score`, `max_points`, and `evaluation_status` (`not_released`, `not_submitted`, `evaluating`, `complete`). REM-009: point-bearing fields (`total`, `points`, `score`, per-level `total`/`points`/`score`, `components`) are `null` until that stage's results are published, never zero. Points include every ledger entry; level score excludes `ctf_bonus`. Legacy `total` remains an alias for points, and `released_total` keeps its existing release-gated meaning |
| GET `/v1/repo/tree`, GET `/v1/repo/files/{path}` | participant | Read-only delivery of the team's locked option only; the repo path passes the strict REM-024 segment guard (`_safe_repo_path`) and is canonicalized with the same shared `normalize_virtual_path` helper as challenge file reads, so traversal/backslash/dot-segment keys raise `PATH_INVALID` and the read resolves the same canonical key on every platform; levels above the pointer are 409 |
| POST `/v1/uploads` | participant | `.zip/.diff/.patch` staging for the current level; central-directory-only ZIP inspection (no extraction in the API process): absolute paths, `..`, duplicate names, symlink/device entries, entry-count and decompression caps rejected. Enforces the server-owned per-team artifact quota (`ARTIFACT_QUOTA_EXCEEDED` 429) before the bytes are stored |
| GET `/v1/uploads` | participant | Lists the caller's own artifacts with lifecycle status (`staged`, `submitted`, `used`, `abandoned`); optional `?status=` filter; returns `{artifacts, used_bytes, quota_bytes}` (REM-045). Consumed by the participant frontend: the workspace My artifacts panel |
| GET `/v1/uploads/{artifact_id}` | participant | Status of one of the caller's own artifacts; 404 for a foreign or unknown id (REM-045). Consumed by the participant frontend: the My artifacts panel's per-row Refresh status |
| DELETE `/v1/uploads/{artifact_id}` | participant | Deletes one of the caller's own `staged` artifacts (metadata row and stored object); a `submitted`/`used` artifact is immutable and rejected with `ARTIFACT_INVALID` (REM-045). Consumed by the participant frontend: the My artifacts panel's confirm-modal-fenced Delete, which frees team quota |
| POST `/v1/runs`, GET `/v1/runs/{id}` | participant | Runner disabled (ADR-010): 503 `RUNNER_UNAVAILABLE`; saving and submission continue |
| POST `/v1/admin/teams/{id}/repo-lock` | organizer + step_up | Audited set/override with reason; `lock_source=admin_override` |
| POST `/v1/admin/events/{id}/repo-options` | organizer + step_up | Data-driven option registration bound to a challenge version |
| GET `/v1/admin/events/{id}/progress` | organizer | Team x member x level progression matrix; each member row carries a stable `user_id` alongside `name` |
| POST `/v1/admin/jobs/auto-submit` | organizer | Manual enqueue of the deadline scan (the worker also scans every 10 s) |
| POST `/v1/admin/events/{id}/levels/bootstrap` | organizer | Creates missing level stages (kind=level, ordinals 1-4) |

New error codes: `REPO_ALREADY_LOCKED` 409, `REPO_NOT_LOCKED` 409,
`LEVEL_NOT_OPEN` 409, `TEAM_GATE_BLOCKED` 409, `LEVEL_ALREADY_SUBMITTED` 409,
`ARTIFACT_INVALID` 422, `ARTIFACT_REQUIRED` 422, `ARTIFACT_QUOTA_EXCEEDED` 429, `LOCATION_INVALID` 422.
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
| POST `/v1/admin/incidents/{incident_id}/penalty` | admin + step-up | - | Human-confirmed penalty `{amount > 0, <= 2 decimals, reason, confirm:true}`. Requires status `confirmed` and a stage; appends an append-only `MALPRACTICE` ledger row (`category='malpractice'`, `incident_id` set), flips the incident to `action_taken`, sets `penalty_applied`. Duplicate application is idempotent-conflict (409 `IDEMPOTENCY_CONFLICT`); a row lock plus `penalty_applied` guard the append. On a published stage the same transaction enqueues the public leaderboard snapshot refresh (response gains `snapshot_refresh_queued: true`; unpublished stages keep the legacy response shape). Audited (`malpractice.penalty_applied`) |

Malformed `event_id`/`incident_id` path parameters are rejected at the boundary with 422 `VALIDATION_ERROR` (not a 500). Every route is tenant-scoped: an organizer/admin of another tenant gets a non-enumerating 404 for foreign events and incidents (REM-001). Telemetry ingestion is audited per event (`malpractice.event_received`).

## 12. Live team workspace (added 2026-11-30, migrations 0017/0018; spec v3.6 §6/§7)

One server-owned workspace per team and editable level (Levels 3-4). The
workspace identity is always derived from the authenticated session's team
membership; a client cannot select another team's workspace by changing an
identifier (non-enumerating 404). Architecture and semantics:
`docs/ARCHITECTURE_V3_6.md`.

| Method, path | Role | Limits | Notes |
| --- | --- | --- | --- |
| GET `/v1/workspaces` | participant (team member) | - | The caller's team workspaces: `{workspaces:[{workspace_id, level_no, status, revision, snapshot_revision, write_epoch, auth_version, deadline, base_commit}]}` |
| POST `/v1/workspaces/lease` | participant (+rules accepted) | 30/min per user; exact-origin check | Body `{level_no: 3..4}` (Levels 1-2 are submitted through the levels API and carry no workspace lease; the lease path also refuses a non-`live` event and a paused/ended stage). Derives event/team/workspace server-side (creates the Level 3 workspace from the locked repo choice, Level 4 only from the frozen Level 3 tree, else 409 `WORKSPACE_NOT_READY`); issues an HS256 lease (TTL 120 s, renewed after 90 s) bound to `auth_version`/`write_epoch`; returns `{lease_token, lease_expires_at, write_epoch, auth_version, write_until (display only), status, level_no, revision, state_hash, snapshot_revision, workspace_id}`. Errors: 403 `AUTH_FORBIDDEN` (no team / not a member / bad level), 409 `LEVEL_NOT_OPEN`, `REPO_NOT_LOCKED`, `LEVEL_ALREADY_SUBMITTED` |
| POST `/v1/workspaces/{workspace_id}/lease/renew` | participant | 60/min per user | Body `{lease_token}`; token's `wid` must equal the path workspace. Re-validates membership + row state and reissues in the SAME epoch. 401 `WORKSPACE_LEASE_EXPIRED` when `auth_version`/`write_epoch` no longer match the row (revocation/fence) |
| PATCH `/v1/workspaces/{workspace_id}/changes` | participant (+rules accepted) | 120/min per user; exact-origin check; per-client burst 10, team 100/s, global ingress 8 MiB/s + 16 MiB burst | The §6.3 write protocol. Lease travels in the `X-Workspace-Lease` header. Body `{client_change_id (UUID), base_revision, change_bytes, change_hash (sha256 hex), recovery?}` where `change_bytes` is the COMPLETE canonical file map (`{"files": {path: {content, mode}}}`) and `change_hash` its SHA-256; normal-path admission is 32 KiB (`recovery: true` admits cache-miss/recovery documents up to the 8 MiB workspace cap). One PostgreSQL transaction with `synchronous_commit = on`, per-workspace advisory mutex, row lock and ONE `clock_timestamp()` read. Returns the durable receipt `{client_change_id, workspace_id, revision, change_hash, committed_at, replay}` only after the commit flushed; the revision notification `{workspace_id, revision, state_hash}` is published after the commit. Replay of the same `client_change_id` + hash returns the original receipt (`replay: true`); same id + different hash -> 409 `IDEMPOTENCY_CONFLICT`; stale `base_revision` -> 409 `REVISION_CONFLICT` with `details.{current_revision, state_hash, document}` (the server full document) and no append; quota/backpressure codes preserve prior durable state |
| GET `/v1/workspaces/{workspace_id}/document` | participant (own team) | 120/min per user | Server full document `{workspace_id, revision, state_hash, files, manifest}` (reconstructed from snapshot + retained revisions with hash verification). Teammate fetch on notification, conflict resolution, bootstrap |
| GET `/v1/workspaces/{workspace_id}/revisions/current` | participant (own team) | 240/min per user | Polling fallback for degraded WSS: `{workspace_id, revision, state_hash, snapshot_revision}` only |
| POST `/v1/workspaces/{workspace_id}/submit` | participant (+rules accepted) | 10/min per user | Headers: `Idempotency-Key` (8-80 chars). Body `{confirm: true}` (manual submit ends the level immediately; the server refuses without explicit confirmation). The §7.2 fence: stage row then workspace row lock, ONE `clock_timestamp()` read, converge on an existing final submission (replay), optional `expected_epoch` fails closed on a stale epoch, `NOT_DUE` for early auto-submit, then epoch advance + `materializing` + immutable shell. 202 returns `{submission_id, receipt_code, received_at, status, revision_watermark, freeze_epoch, write_epoch, workspace_id, level_no, replay}`. Old-epoch notification sockets are closed after commit |
| POST `/v1/admin/workspaces/{workspace_id}/revoke` | organizer | - | Membership revocation: bumps `auth_version` under the per-workspace mutex, audits (`workspace.revoked`), closes the affected notification sockets. Returns `{workspace_id, auth_version, sockets_closed}` |
| POST `/v1/admin/workspaces/{workspace_id}/compact` | organizer | - | Post-event compaction (§6.5); fail-closed chain: `flag_workspace_compaction_enabled` AND environment ceiling AND stage released/event closed AND workspace `frozen`. Atomic snapshot boundary at `S = revision`; the DB trigger rejects deletes above the boundary; reconstructed hash verified in-transaction. 409 `COMPACT_BLOCKED` otherwise |
| GET `/v1/admin/workspaces` | organizer | - | Tenant-scoped inventory (latest 200) with status/revision/epoch/deadline per workspace |
| WS `/v1/workspaces/{workspace_id}/notify?token=<lease>` | participant (lease holder) | one socket per participant per workspace | Authenticated revision notifications: exact-origin allowlist; lease signature + workspace/team/level/epoch mapping re-checked against PostgreSQL at connect (close codes 4400 malformed workspace_id, 4401 stale epoch, 4403 forbidden, 4404 missing). Frames carry ONLY `{workspace_id, revision, state_hash}`; content is fetched over HTTPS. Client pings keep the socket alive; server frames flow one way |
| POST `/v1/testing/lease` | any authenticated + dev-only double gate | - | §20.1/§17.2 drill: body `{workspace_id, ttl_s (0-3600]}` -> a REAL workspace lease for the caller's own team workspace (the stale-lease drill arms `ttl_s: 0.5`). 403 unless the `/testing` double gate is on |
| POST `/v1/testing/revoke-membership` | organizer + dev-only double gate | - | Body `{workspace_id, principal?}`; revokes membership on a tenant workspace (bumps `auth_version`, closes sockets) for the §17.2 stale-authorization drill |
| POST `/v1/testing/compaction` + GET `/v1/testing/compaction/status` | organizer + dev-only double gate | - | §20.1 post-event compaction drill: `{workspace_id, boundary_revision}` -> `{committed, compacted, snapshot_revision}` (the §6.5 flag chain still applies); status -> `{open_level: bool}` (drill refused while a level is open) |
| POST `/v1/workspaces/{team}/join` | participant | - | Harness discovery alias: the signed session resolves the caller's OWN team and returns its editable workspace `{workspace_id, team_id, level_no, joined}`; 409 `WORKSPACE_NOT_READY` when none exists |
| GET `/v1/workspaces/{workspace_id}/revisions` | participant (own team) | - | Retained revision list `{workspace_id, revisions:[{revision, client_change_id, base_revision, change_hash, byte_length}]}` (durability harness reads revisions above a compaction boundary) |
| POST `/v1/testing/faults` | organizer + dev-only double gate | - | Arms a one-shot fault `{point, workspace_id}` for `durability_kill.py` (§20.1). 403 unless `allow_fault_injection` is True AND `environment != "production"` (default OFF). Kill points terminate the API process (`os._exit(70)`) at the named commit boundary; conflict points raise the deterministic conflict once |

The workspace deadline is the server-owned level deadline (stage end + event-wide
time adjustments). The ACCEPTANCE deadline is re-read LIVE from the stage row
in `accept_change` and the fence (the `workspace_state.deadline` column stays a
display snapshot written at creation); the stage status gate (paused ->
`ROUND_PAUSED`, ended -> fenced) is enforced on the edit, lease and fence paths
from the same live row; per-participant accommodations do not widen the shared
workspace deadline. Membership revocation and the submission fence close
notification sockets after their commit; bytes already in a client buffer are
not recalled (the client converges via fetch, §6.2).

## 13. Execution control plane (added 2026-11-30, migration 0019; spec v3.6 §8-§13, §15.5)

Participant surface = the bounded pre-defined command runner only (§10.0); the
interactive terminal (O9) is not implemented. Every dispatch-capable route and
the materialization scan are gated by `flag_execution_enabled` (ceiling
`execution_enabled=False`) -> 503 `EXECUTION_DISABLED` when off. Official
judging has no participant surface: verdicts live behind the existing feedback
release gates. Architecture: `docs/ARCHITECTURE_V3_6.md`.

| Method, path | Role | Limits | Notes |
| --- | --- | --- | --- |
| POST `/v1/execution/sessions` | participant (team member) | flag gate | Body `{workspace_id, level_no}`. Admits the ONE bounded command context per team; a re-admit REPLACES the team's existing context (the replaced session is destroyed) instead of 429; the context holds no execution capacity while idle. Frozen workspace -> 409 `LEVEL_ALREADY_SUBMITTED`. Returns `{session_id, admitted, level_no, replaced_sessions}` |
| POST `/v1/execution/sessions/lease` | participant | flag gate | Body `{session_id}`; issues a 300 s HS256 session lease (`iss=bughunt-execution`) bound to user/team/workspace/level/auth_version and REFRESHES the session's workspace watermark to the workspace's current revision (edit -> renew -> queue recovers a stale watermark). 409 `SESSION_NOT_ADMITTED` when the context is not active; 403 `AUTH_FORBIDDEN` when the workspace `auth_version` changed (revocation) |
| GET `/v1/execution/challenges/{challenge_version_id}/commands` | participant | - | Enabled allowlist entries `{commands:[{command_id, command_key, display_name, command_template, toolchain_profile_id, cwd, enabled}]}`  -  preview only; the server validates allowlist membership at dispatch |
| POST `/v1/execution/practice` | participant | flag gate | Body `{session_id, challenge_version_id, command_key, lease_token}`. Validates session/team/level/lease/membership, open workspace, CURRENT workspace watermark (stale -> 422 with stale and current revision), allowlist membership (else 422 `COMMAND_NOT_ALLOWED`), per-team bounds (one in-flight + one queued -> 429 `EXECUTION_ALREADY_QUEUED`) and the global queued bound (min(preset 18, cap 72) = 18 -> 429 `EXECUTION_QUEUE_FULL`); enqueues ONE `P2_PRACTICE` job. 202 `{job_id, status: "queued", command_key}` |
| GET `/v1/execution/practice/{job_id}` | participant (own team) | - | Capped panel semantics: `{job_id, status: queued|running|completed|cancelled|failed, exit_code, output, output_truncated}`. A wall-limit hit or non-zero exit maps `completed` -> `failed`; output replay is capped at 256 KiB with a visible `...[output truncated]...` marker; no internal error detail |
| POST `/v1/execution/practice/{job_id}/cancel` | participant (own team) | flag gate | Cancels own team's non-terminal job (graceful 2 s, then forced); already-terminal jobs return `cancelled: false` with the reason |
| GET `/v1/admin/execution/health` | organizer | - | §15.5 view: global/per-key capacity states with reasons, `official_reserve` per key, queue depth by priority class, oldest queued age, active fallback slot with lease expiry, official two-pass drain estimate (`attempts`, `pure_wall_s`, `with_overhead_s`, `window_s` 12,600, `breakeven_per_attempt_s` 87.5 at the cap), worker inventory with heartbeats, advisory health |
| GET `/v1/admin/execution/toolchains` | organizer | - | Profile registry; `pre_staging_input: true` while `base_image_digest` is NULL (digests are pre-staging inputs, never invented) |
| POST `/v1/admin/execution/toolchains/{toolchain_profile_id}` | organizer | - | Upsert `{toolchain_id, base_image_digest?, digest_verified?, command_template?, env_allowlist?, wall_limit_official_s?, wall_limit_practice_s?}`. Status flips to `ready` only with digest + verified + template; otherwise stays `draft` (unschedulable). Effective wall limits come from the `toolchain_profiles` DDL defaults (60 s official / 10 s practice) when the profile omits them |
| POST `/v1/admin/execution/toolchains/{toolchain_profile_id}/status` | organizer | - | `{status: ready|draft|quarantined}` (§16 quarantine row) |
| POST `/v1/admin/execution/challenges/{challenge_version_id}/commands` | organizer | - | Register/refresh one allowlisted command `{command_key, command_template (<=500), display_name?, toolchain_profile_id?, cwd?, enabled?}`; `UNIQUE (challenge_version_id, command_key)` |
| GET `/v1/admin/execution/challenges/{challenge_version_id}/commands` | organizer | - | Full registry including disabled entries |
| POST `/v1/execution/submissions/{submission_id}/official-run-signature` (admin origin only — PR final R3: staff app route, rejected at the public origin) | organizer (step-up) | - | Body `{reviewer_id?}` (defaults to the authenticated principal). §13.3: signs the official run and writes `judging_verdicts.feedback_released`; requires BOTH passes accepted and the finalized runtime verdict (else 422 `VALIDATION_ERROR`). Audited as `judging.official_run_signed` |
| POST `/v1/execution/jobs/{job_id}/cancel` (admin origin only — REM-002: staff app route under `/v1/execution`, rejected at the public origin) | organizer | - | Body `{reason?}`. Marks a queued/held job `cancelled` and revokes its lease; an in-flight attempt is NOT killed in-process: cancellation is logically enforced via stale-result rejection for running attempts (a late result records `stale` and never overwrites an accepted one) |
| POST `/v1/admin/execution/fallback/heartbeat` | organizer | - | The fallback VM runner heartbeat (§13.2): two missed 10 s heartbeats (~20 s) mark capacity `unavailable` and stop dispatch |
| GET `/v1/admin/execution/submissions/{submission_id}/passes` | organizer | - | Read-only judging verification: both passes with `output_hash`, image/bundle digests, container config hash, `receipt_signature` + `receipt_signature_valid`, and the verdict row (`agreement`, `points`, `review_signature`, `feedback_released`) |
| GET `/v1/testing/official-jobs` | organizer + dev-only double gate | - | `durability_kill`/`judging_drain` harness view (§20.5): official jobs with per-attempt dispatch/accept timestamps, result status, exit codes and the verdict block. 403 unless `allow_fault_injection` AND non-production (default OFF) |
| GET `/v1/testing/queue-state` | organizer + dev-only double gate | - | The §15.5 health view plus the server `clock_timestamp()` reading, for queue-age and drain measurement during drills. Same double gate |

Dispatch semantics (for operators): the queue is
`queued -> dispatched -> running -> result_received -> accepted | stale |
failed | cancelled | needs_review`; the `result_received` status and the
`RESULT_STALE` / `ARTIFACT_VERIFICATION_FAILED` codes are declared for forward
compatibility but are NOT produced by the current build (treat both as
reserved)  -  participant-visible statuses already map accepted→completed and
timed_out/non-zero-exit→failed (execution/practice.py). Every transition is
audited
(`execution_job_events`); priorities `P0_CORE` (VPS-side materialization, never
a slot) > `P1_OFFICIAL_DETERMINISTIC` > `P2_PRACTICE`; the required path
provisions exactly ONE fallback slot (§13.1) so admitted command contexts
serialize; leases allow ONE active lease per job, renew every 10 s, and expire
on the PostgreSQL clock  -  expired attempts requeue with a new attempt number up
to the ceiling of four, then `needs_review`. A result is accepted only when
job/attempt/lease/nonce match an active lease before the acceptance cutoff;
late or mismatched results are recorded `stale` and never overwrite an accepted
one. Official judging runs exactly two passes per frozen submission
(`pass_a`/`pass_b`) and records a verdict only when they agree exactly; any
mismatch is `needs_review`, never a preferred pick. Advisory judging is fully
implemented and dormant (`flag_advisory_judging_enabled` off): no participant
or organizer HTTP surface exists for it in this build beyond the internal
health counters exposed by `/v1/admin/execution/health`.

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

### Runner structured-output contract (judging, added 2026-11-30)

The runner (container or dev double) may emit ONE JSON object inside its
output (convention: the last line) carrying an optional judge block: `per_test`
(dict of test name -> `{"verdict": "<string>"}`, values validated; malformed
values are dropped) and `points` (int >= 0, bools rejected). Invalid keys are
dropped, never fatal: the executor flags (`exit_code`, `timed_out`,
`cancelled`, `output_truncated`) are always authoritative. The validated block
rides `execution_results.structured_result` and `judging_passes`, and
`finalize_verdict_if_complete` reads `per_test`/`points` from the agreed pass
into `judging_verdicts` (a missing/invalid block yields `per_test = {}`,
`points = 0`).

### Attempt input bundle contract (execution, added 2026-11-30)

Dispatch envelopes carry LOGICAL references (`artifact:<sha256>`,
`workspace:<uuid>@<watermark>`); nothing is ever mounted raw.
`control.resolve_attempt_bundle` resolves the reference into a fresh bounded
temp directory (0700, per attempt, removed after the attempt is recorded):
artifact refs come from the content-addressed `artifact_objects` store,
workspace refs from the §7.3 reconstruction. `AttemptRequest.bundle_host_dir`
carries the resolved path; the podman profile binds it read-only at
`/workspace`, the dev double uses it as the working directory. An
unresolvable reference refuses dispatch: the job goes terminal `failed` with
an `UNRESOLVABLE_INPUT` event (the `TOOLCHAIN_UNAVAILABLE` path).


## Side-quest authoring (ADM-GAP-06D; added 2026-12-04)

Versioned, immutable side-quest revisions for the Level 3 stage. Organizer role plus fresh
step-up on every mutation; reads are organizer-scoped. All routes are tenant-scoped and audited
(`sidequest.revision_created` / `_updated` / `_published` / `_imported`), and every failure uses
the standard error envelope.

| Method and path | Purpose | Notes |
| --- | --- | --- |
| `POST /v1/admin/events/{event_id}/sidequest/revisions` | Open a new draft revision | 201; one open draft at a time (422 names the open revision); body `{content, reason}` validated by the ADM-GAP-06D content model |
| `GET /v1/admin/events/{event_id}/sidequest/revisions` | Revision metadata + live version | `{event_id, stage_id, live_version, revisions[]}` |
| `GET /v1/admin/events/{event_id}/sidequest/revisions/{version_no}` | Full revision content (authoring view) | includes the reviewer-facing rubric |
| `PUT /v1/admin/events/{event_id}/sidequest/revisions/{version_no}` | Edit a draft | 409 `SIDEQUEST_REVISION_FROZEN` once published; optional `if_unchanged_fingerprint` gives 412 `DRAFT_VERSION_CONFLICT` on a stale tab |
| `POST /v1/admin/events/{event_id}/sidequest/revisions/{version_no}/publish` | Freeze the draft into the Level 3 stage config | requires a reason; 422 once the stage has started or when declared `max_points` differs from the frozen `sidequest.cap_points_per_team_per_stage`; returns both the full-document and participant-slice fingerprints |
| `GET /v1/admin/events/{event_id}/sidequest/revisions/{version_no}/preview?audience=participant|reviewer` | Preview before publishing | the participant slice never includes the rubric, rubric notes or review states |
| `POST /v1/admin/events/{event_id}/sidequest/import` | Import a prepared content package | stored as a DRAFT with `source='imported'`; same validation, never publishes |

Participant delivery: the frozen participant slice ships only through the Level-3-gated
`GET /v1/levels/3/workspace` response (`sidequest` field; `null` before authoring or when the
block fails its integrity recheck), never through the ungated explain read. Scoring is unchanged:
the ledger path stays `sidequest.award_units` + `sidequest.cap_points_per_team_per_stage`
(`docs/SCORING_MODEL.md` section 4).
