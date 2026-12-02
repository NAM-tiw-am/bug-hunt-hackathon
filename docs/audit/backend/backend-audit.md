# Backend and API Audit (Agent 3)

Audit date: 2026-12-01. Scope: `backend/app/` (participant + staff FastAPI service), read at HEAD of `main` (`d81d725` per TODO.md). Companion documents: `api-inventory.md` (full endpoint table), `auth-and-permissions.md` (auth model), `business-logic-gaps.md` (scoring pipeline vs design docs). All line numbers are file:line in the repo at audit time.

## 1. Service skeleton

- `backend/app/main.py` — app factory, request-ID + client-version + body-size middleware (`main.py:136-211`), uniform error envelope (`errors.py:99-140`), lifespan fail-closed production config validation (`config.py:225-257`), `/health` with staff-only `?detail=full` (`main.py:276-325`), `/readyz` schema + GT checks (`main.py:334-373`), `/v1/ops/flags` staff flag view (`main.py:327-332`). Routers are mounted at `/v1` prefix (`main.py:256-274`).
- `backend/app/db.py` — two engines: `app_engine` (app_api role, no `gt` access) and `gt_engine` (gt_admin, evaluator/GT only) (`db.py:44-50`). REM-002 pre-split warning at `db.py:10-16`.
- `backend/app/jobs.py` — durable Postgres job queue, `FOR UPDATE SKIP LOCKED` claim + lease, DB-clock arithmetic (`jobs.py:146-181`), bounded retries to `dead` (`jobs.py:209-241`), `stage_release_blockers` publication barrier (`jobs.py:38-126`).

## 2. Per-router assessment

### 2.1 `routers/auth.py` (688 lines) — login, refresh family, step-up, /me

What it does: participant/staff login with rate limits and non-enumerating failures (`auth.py:65-239`); passwordless participant first-claim limited to team-attached accounts (`auth.py:99-137`); concurrent-session cap with zombie reclaim + oldest-eviction (`auth.py:141-186`); admin-only staff registration with step-up (`auth.py:249-297`); cookie refresh rotation with successor encryption and reuse revocation (`auth.py:300-435`); logout, step-up, `/me`, `/me/sessions`, session revoke, rules acceptance.

User workflow dependence: every participant and staff session; the rules gate (`deps.py:150-181`) blocks all participant game routes until acceptance.

Incomplete endpoints / incorrect assumptions:

- **F-A-14 verified still present**: rules-accept takes the client-supplied `version` verbatim — `version = body.version or int(ev[1])` at `auth.py:665` — so a participant can record an acceptance for an arbitrary (e.g. older or nonexistent) rules version instead of the tenant's active one; the gate in `deps.require_rules_accepted` then compares against the real version and stays blocked (or, for a crafted match, could be satisfied by a stale version the event no longer uses).
- **F-A-12 verified still present**: `POST /v1/auth/refresh` has no rate limit and takes no row lock on the token family (`auth.py:300-435`; `rate_limit` appears only at `auth.py:81,82,257,493`). Reuse-revocation writes no audit row.
- **F-A-11 verified still present**: the grace-window re-select (`auth.py:356-371`) reads `id, role, token_version` only — no user-state gate; partially moot because migration 0007 removed the status column, but `sessions.revoked_at` is also not re-checked on this path (later `get_principal` catches it).
- Login rate limits are in-process (`deps.py:47-65`) — multi-worker deployments get N× the limit; the module itself documents this.

Security weaknesses: documented single-factor staff sign-in and password-re-entry step-up (REM-003 / ADR-008 waivers at `auth.py:67-79` and `auth.py:477-485`); refresh cookie `Secure` only in production (`auth.py:49`).

### 2.2 `routers/levels.py` (1627 lines) — the four-level participant surface

What it does: level catalog/gate/content (`levels.py:291-393`), workspace entry advancing explain→exec (`levels.py:413-493`), per-level drafts (`levels.py:499-567`), team repo-lock by the lead with idempotency (`levels.py:573-689`), team roster/score/progress (`levels.py:692-882`), repo tree/file delivery behind the starts-at content gate (`levels.py:915-999`), artifact uploads for L3-4 (`levels.py:1025-1110`), the durable level submit (`levels.py:1116-1424`), runner stubs (`levels.py:1497-1529`), hidden-tests runner invocation (`levels.py:1544-1617`).

User workflow dependence: the entire four-level game (levels UI, gates, submissions, auto-submit deadline promise).

Incomplete endpoints:

- **`POST /v1/runs` is a permanent stub**: even with `settings.runner_enabled=True` and the runtime flag on, the handler falls through to an unconditional `raise ApiError("RUNNER_UNAVAILABLE")` at `levels.py:1514-1519`; `GET /v1/runs/{id}` likewise always raises NOT_FOUND (`levels.py:1522-1529`). There is no code path that can ever run a participant command on this route.
- `POST /v1/levels/{level_no}/tests/run` (TODO review finding 2, still present): the client-supplied `level_no` is passed to the runner without checking the team's pointer or level-active state (`levels.py:1544-1590` — only `_member`, `_require_live_event`, tenant checks; no `flow.require_gate` / `_require_released_stage_content`). A participant can ask the operator-configured runner to run tests for a level they have not entered.
- **F-B-09 verified still present**: `PUT /v1/levels/{level_no}/draft` accepts writes with only a pointer-level check (`levels.py:522-567`) — no `eff_end`/deadline validation, so drafts stay writable after the level window closes (submit is blocked at `levels.py:1221-1224`, but drafting is not).

Incorrect assumptions / gaps:

- **F-C-03 verified still present**: level submit accepts `stage["status"] == "armed"` (`levels.py:1217-1220`) — a submission can be accepted while a level stage is armed before its start time; only the content gate (REM-014) mitigates reads, not submits. The classic `/v1/submissions` path is stricter (`submissions.py:204-210` requires `active`).
- Duplicate logic with the workspace path: L3/L4 final submission exists twice — `levels.py:1116-1424` (artifact upload + `evaluate_level_submission` enqueue) and `workspace_submissions.submit_workspace_level` (`workspace_submissions.py:124-403`, wired at `workspace.py:223-255`). Both insert `level_artifact` rows and enqueue the same handler with different gates (pointer fence vs workspace epoch fence).
- `_validate_flag` uses raw `locations[0]` for primary fields without guarding an empty list when `level_no <= 2` — an L1 flag with zero locations fails the count check first (`levels.py:220-227`), so no live path, but the fallback at `levels.py:247-249` would IndexError if the count check were relaxed.

Security notes: `_safe_repo_path` + `normalize_virtual_path` are applied before every file read (`levels.py:136-166`, `levels.py:957-966`); idempotency handling is thorough (pre-check, under-lock re-check, savepoint catch — `levels.py:1144-1166`, `1177-1205`, `1315-1374`).

### 2.3 `routers/submissions.py` (620 lines) — classic bug reports / CTF flags

What it does: the architecture-8.1 ordered submission transaction (identity → idempotency → stage lock → DB clock → validation → one transaction with job+audit+outbox; `submissions.py:123-419`), listing with publication-redaction (`submissions.py:444-486`), per-submission detail (`submissions.py:489-512`), dispute filing after publication (`submissions.py:519-553`), classic per-challenge drafts (`submissions.py:561-620`).

User workflow dependence: classic (non-level) rounds — report intake, caps, cooldowns, receipts; the reviewer queue is fed from these submissions.

Correct, notable properties: effective end with per-user time adjustments (`submissions.py:191-200`); caps/cooldown server-side (`submissions.py:237-320`); replay converges under lock (REM-053, `submissions.py:181-188`, `333-387`).

Gaps: this router picks the latest non-level stage (`submissions.py:166-176`) so it is unusable in a four-level-only event (by design; the levels router owns those); `GET/PUT /v1/drafts/{challenge_id}` duplicates the level-draft logic of `levels.py:499-567` nearly line-for-line (two draft stores: `app.drafts` vs `app.level_drafts`).

### 2.4 `routers/review.py` (420 lines) — reviewer queue

What it does: tenant-scoped, cursor-paginated queue (`review.py:49-135`), claim with timeout/takeover/idempotent re-claim (`review.py:138-204`), full review context with file content (`review.py:207-267`), decision recording with terminal-state mapping and second-review workflow (`review.py:288-420`).

User workflow dependence: the entire manual review stage of evaluation; every `needs_review`/partial/borderline/unplanned submission.

Gaps:

- **Duplicated decision logic (REM-050, comment at `review.py:287`)**: `record_decision`'s status map (`review.py:342-349`) must be kept in lockstep with `evaluator.apply_review_outcome` — two sources of truth for the same state machine.
- The `duplicate` reviewer decision maps submission to `duplicate` but enqueues `apply_review_outcome` which (for `duplicate`) has no branch at all in `evaluator.py:383-627` — the job runs and does nothing; harmless but a dead letter of intent.
- No pagination/queue endpoint for reviewer history; `claimed_by` filter is exposed but there is no unclaim/release endpoint — a reviewer who claims then abandons needs the 10-minute takeover timeout.

### 2.5 `routers/admin.py` (3177 lines) — organizer/admin surface

Systematically by endpoint group (full table in `api-inventory.md`):

- **Events/lifecycle**: create (`admin.py:195-248`), status transitions with readiness + finalize gates (`admin.py:266-323`), config revisions with weight validation (`admin.py:381-445`), listing with cursor pagination (`admin.py:472-525`). Solid; `EVENT_TRANSITIONS` at `admin.py:251-258`.
- **Stages**: create main stages with ordinal-conflict retry (`admin.py:552-629`), control (arm/start/pause/resume/extend/end; `admin.py:650-771`), release with barrier + recovery re-arm (`admin.py:781-904`), dead-job requeue (`admin.py:907-947`).
  - **Verified TODO (still present)**: `start` derives `ends_at` from the event-level `duration_minutes` (`admin.py:694-699`) — no per-stage duration, so all four level stages inherit the same event window.
  - **Verified TODO (still present)**: `extend` has no stage-status gate and silently no-ops when `ends_at IS NULL` (`admin.py:728-737`).
- **Teams/participants**: create team/list (`admin.py:964-1023`), register participant with caps (`admin.py:1040-1177`), reassign/remove (`admin.py:1180-1297`), admin password reset (`admin.py:1300-1349`), roster listing with filters (`admin.py:1352-1446`). All step-up gated for mutations; capacity checks under row locks.
- **Challenges**: list/create (`admin.py:1460-1502`), file upload (`admin.py:1505-1574`), freeze (`admin.py:1591-1627`), publish with stage/event consistency (`admin.py:1634-1682`).
  - **Verified TODO (streaming cap, still present)**: `upload_files` reads the whole body into memory before the 512 KiB check (`admin.py:1511-1513`); the middleware Content-Length check is the only early cap (`main.py:178-188`), and the "authoritative streaming read" comment at `main.py:181-183` has no byte counter behind it.
- **Ground truth (gt_session + step-up)**: add bug with location validation (`admin.py:1731-1828`), flag list/add/patch with duplicate-key checks (`admin.py:1845-2031`), test results recording (`admin.py:2040-2141`), rescore (`admin.py:2162-2220`).
  - `record_test_results` rejects every kind except `bug_report`/`level_report` (`admin.py:2087-2093`) — L3/L4 `level_artifact` submissions cannot receive hidden-test results at all (design doc flags this; see `business-logic-gaps.md`).
- **Live ops / readiness / audit / exports**: announcements, time adjustments (`admin.py:2265-2333`), live ops control room (`admin.py:2336-2405`), readiness get/set (`admin.py:2411-2463`), audit chain verify + tenant-scoped log (`admin.py:2466-2554`), CSV exports (`admin.py:2557-2664`).
- **Disputes/adjustments/health/flags/integrity**: dispute resolve with idempotent re-resolution and post-publication snapshot refresh (`admin.py:2775-2892`), manual adjustment (`admin.py:2905-2957`), system health (`admin.py:2960-3020`), feature flag flips (`admin.py:3038-3067`), integrity scan (`admin.py:3073-3177`).

User workflow dependence: everything the organizers/operators do on event day.

Security posture: consistent tenant scoping via `tenancy.require_*`; step-up on all sensitive mutations; reasons mandatory; audit on every mutation. Weaknesses: two-person rule is documented-deferred (REM-005/048 comments at `admin.py:273-275`, `795-797`, `2810-2812`); export CSV returns whole event content in JSON (no streaming, bounded by event size); `integrity_scan` is admin+step-up (good) but queries are cross-event global (no event scope; acceptable for an anti-collusion scan).

### 2.6 `routers/leaderboard.py`, `state.py`, `challenges.py`, `public.py`, `announcements.py`

- `leaderboard.py`: publication-marker gating for participants (`leaderboard.py:74-81`), snapshot serving with ETag/`?since=` conditional polling (`leaderboard.py:97-118`); `/results/{stage_id}` computes per-team ledger breakdown + rank (`leaderboard.py:121-231`). Clean; matches SCORING_MODEL.md §6.
- `state.py`: `/time`, `/state`, `/config` with ETag 304 short-circuit (`state.py:33-50`, `126-133`, `190-195`).
  - **Design concern (level-only events)**: `round_state` and `participant_config` select stages with `st.kind <> 'level'` (`state.py:84`, `state.py:150`), so an event with only the four level stages gets `{"round": null}` from `/v1/state` and 404 "No active stage configured yet." from `/v1/config` — the classic poll surface is dead for the flagship four-level flow; the frontend must rely on `/v1/levels` instead.
- `challenges.py`: assignments/file content/search behind stage-release + assignment checks (`challenges.py:33-69`, `89-208`). Same `kind <> 'level'` assumption (`challenges.py:41-42`) — unused in level events.
- `public.py`: public event/rules, no auth, cacheable (`public.py:15-73`). Tenant-blind (latest live/ready event wins across tenants — acceptable for a single-event deployment, a leak vector in true multi-tenant use since slug/name of another tenant's event could surface).
- `announcements.py`: audience-filtered, tenant/event-scoped listing with cursor pagination (`announcements.py:61-119`).

### 2.7 `routers/workspace.py` (735 lines) + `workspace_submissions.py` + `workspace.py` service

What it does: workspace discovery, lease issue/renew with origin checks (`workspace.py:144-163`), autosave with `X-Workspace-Lease` (`workspace.py:172-195`), document/revision reads, manual submit through the fence (`workspace.py:223-255`), organizer revoke/compact (`workspace.py:261-295`), fault-injection/testing harness endpoints behind the double gate (`workspace.py:340-661`), and the WSS notify socket authenticating with a lease token in the query string (`workspace.py:664-735`).

User workflow dependence: L3/L4 editing (the repair/test levels) and the deadline auto-submit path for those levels.

Gaps / concerns:

- The WSS endpoint takes `?token=<lease>` (`workspace.py:665`) — bearer material in a URL; access logs / proxy logs will capture it. The lease is short-lived (120 s) which mitigates but does not eliminate it.
- `renew_lease` validates `claims["wid"]` matches the path but authorization is re-derived inside `workspace.renew_workspace_lease` — consistent with the no-cache claim (§6.2 comments).
- Duplicate submission logic with `levels.py` (see 2.2).

### 2.8 `routers/execution.py` (495 lines) — v3.6 execution control plane

What it does: session admission + leases for the practice command runner (`execution.py:87-189`), challenge command allowlists (`execution.py:145-152`, `325-345`), organizer toolchain profile registry (`execution.py:262-322`), job cancel/requeue (`execution.py:241-259`), official-run signature with tenant scoping and step-up (`execution.py:199-238`), health/heartbeat (`execution.py:262-354`), dev-only testing views (`execution.py:372-446`), judging pass verification (`execution.py:452-495`).

User workflow dependence: L3/L4 remote command execution (currently behind `flag_execution_enabled` + `settings.execution_enabled`, both default off).

Gaps: everything is flag-gated fail-closed; the module imports `from ..workspace_submissions import _member_context` (a private symbol) — minor coupling smell (`execution.py:28`).

### 2.9 `routers/admin_levels.py` (278 lines) and `routers/admin_malpractice.py` (572 lines)

- `admin_levels.py`: organizer repo-lock override (`admin_levels.py:40-130`), repo options (`admin_levels.py:133-174`), progress matrix (`admin_levels.py:177-215`), auto-submit trigger (`admin_levels.py:218-232`), level bootstrap (`admin_levels.py:235-278`).
  - Note: `admin_repo_lock` and `admin_repo_option` call `step_up_verified(request, p)` manually inside the body (`admin_levels.py:48`, `136`) instead of a `Depends` — works, but inconsistent with the rest of the codebase; a future refactor that drops the manual call would silently lose the gate.
- `admin_malpractice.py`: participant telemetry ingest with dedupe/severity escalation (`admin_malpractice.py:121-248`), incident list/detail/status/notes/warning (`admin_malpractice.py:251-493`), penalty application with step-up + confirm + idempotency (`admin_malpractice.py:496-572`).
  - The telemetry ingest trusts client-reported clipboard events (by nature unverifiable); severity escalation past 2 events to `high` is arbitrary-but-documented.
  - `apply_penalty` writes a `penalty` ledger row but does NOT call `_refresh_public_snapshot_if_published` (unlike dispute resolve and manual adjustment, `admin.py:2875`, `2941`) — a post-publication malpractice penalty will not refresh the public leaderboard snapshot. Inconsistency worth fixing.

## 3. Cross-cutting observations

1. **Publication barrier is consistently enforced** — every score-affecting handler (`evaluator.py:145-152`, `242-254`, `301-307`, `392-398`, `639-645`; `evaluator_level.py:114-122`) and read surface (`leaderboard.py`, `submissions.py:422-428`, `levels.py:747-769`) gates on `results_published_at` with `FOR SHARE/UPDATE` serialization. This matches SCORING_MODEL.md §6 and is the strongest part of the codebase.
2. **Tenant scoping is near-universal** (`tenancy.py` helpers used across admin/review/leaderboard/levels); the public router is the one deliberate exception.
3. **Error envelope discipline is good** — one catalog (`errors.py:16-96`), uniform handlers, Retry-After for retryable codes (`errors.py:109-133`).
4. **Dead/never-reachable code**: `POST /v1/runs`'s flag-on branch (see 2.2); `errors.py` codes `RUN_RATE_LIMITED`/`RUN_LANGUAGE_UNSUPPORTED` have no producers.
5. **Duplication hot-spots** (maintainability risk): two draft stores and handlers; two L3/L4 submission transactions; two decision-state machines (review router vs evaluator); three "member context" resolvers (`levels._member`, `workspace._member`, `workspace_submissions._member_context`).

## 4. TODO.md Blocks A/B/C verification sample (5 items, independently re-verified)

| TODO item | Claim | Verdict at HEAD | Evidence |
| --- | --- | --- | --- |
| F-A-02 | All token/hash families derive from `jwt_secret`, no re-key path | **Still present** | `security.py:41` (Fernet from jwt_secret), `:119` (JWT sign), `:147` (receipt HMAC), `:155` (flag_code_hash), `:161` (ip_hash); no key-rotation code anywhere |
| F-A-14 | Rules version from client unclamped | **Still present** | `routers/auth.py:665` — `version = body.version or int(ev[1])`, written to acceptances unvalidated |
| F-B-09 | Level drafts writable after deadline; over-12 flag lists truncated silently | **Still present** | `routers/levels.py:522-567` — no `eff_end`/deadline check in `put_level_draft` (compare submit at `:1221-1224`); max_flags check at `:1240-1242` returns SUBMISSION_CAP_REACHED (that half is mitigated) |
| F-C-03 | Submissions accepted while stage `armed` | **Still present (levels path)** | `routers/levels.py:1217-1220` accepts `armed`; classic path `submissions.py:204-210` requires `active` |
| F-A-11 | Refresh grace re-select omits user status gate | **Still present as described** | `routers/auth.py:356-371` — grace path selects `id, role, token_version` only; no user-state/session check on this branch (partially moot: migration 0007 removed the status column; `get_principal` still re-checks `revoked_at` later) |

Additional quick-fix items verified while in the area (not part of the 5): health `?detail=full` cached public (`main.py:209-210`), admin upload full-read-then-check (`admin.py:1511-1513`), `max_concurrent_requests_per_user` defined but unenforced (`config.py:74`; only definition in repo), lease requeue ignores attempts (`jobs.py:253-261`), evaluation card counts dead jobs as evaluating (`levels.py:778`).

## 5. Router-level finding summary (top issues by router)

| Router | Highest-value findings |
| --- | --- |
| auth.py | F-A-12 no rate limit/row lock on refresh; F-A-14 unclamped rules version; F-A-02 shared secret |
| levels.py | `/runs` unconditional stub; tests/run without level gate (TODO review-2); F-B-09 drafts after deadline; F-C-03 armed submits; duplicate L3/4 submit path |
| submissions.py | Duplicate draft logic; otherwise the cleanest transactional router |
| review.py | Duplicated decision state machine with evaluator; `duplicate` decision is a no-op job |
| admin.py | per-stage duration ignored on start; extend no status gate; upload full-read; L3/4 test results unrecordable |
| state.py/challenges.py | `kind <> 'level'` filters make the classic poll/config surface dead for four-level events |
| workspace.py | Lease token in WSS query string; otherwise strong fence design |
| admin_malpractice.py | Penalty does not refresh public snapshot post-publication (inconsistent with dispute/adjustment paths) |
