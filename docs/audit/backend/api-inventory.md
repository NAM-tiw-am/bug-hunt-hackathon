# API Inventory: Bug Hunt CTF Platform Backend

Audit date: 2026-12-01 (amended 2026-12-04: route counts, the `state.py` rows, and the test-results row re-verified against the current code, see the Counts section and the levels/state/admin tables). Every route below is mounted under the `/v1` prefix by `backend/app/main.py:256-274`, except the root-level `/health`, `/readyz`, `/` and `/v1/ops/flags` defined directly in `main.py`.

Auth roles: **P** = any authenticated principal (`get_principal`); **PART** = participant-only; **STAFF** = reviewer/organizer/admin (`require_staff`); **ORG** = organizer+admin (`require_organizer`); **ADMIN** = admin only; **SU** = additionally requires recent step-up (`deps.step_up_verified`, 300 s window, organizer/admin only); **ADMIN+SU** = `admin_step_up_verified` (admin role + step-up). **NONE** = no auth. "Implemented" = yes (works as documented), partial (works with a caveat noted), stub (unreachable/fixed failure).

## App-level endpoints (main.py)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/health` | NONE (detail=full: staff) | DB probes; `?detail=full` adds jobs/leases/scheduler-lock | yes | `main.py:276-325`; TODO Bug 8: detail=full responses get `Cache-Control: public, max-age=10` (`main.py:209-210`) |
| GET | `/v1/ops/flags` | STAFF | Runtime feature flag view | yes | `main.py:327-332` |
| GET | `/readyz` | NONE | Readiness: app+GT DB, schema, flags table | yes | `main.py:334-373` |
| GET | `/` | NONE | Root marker | yes | `main.py:375-379` |

## auth.py

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| POST | `/v1/auth/login` | NONE | Password login, session create, token family seed | yes | `auth.py:65-239`; rate limits `auth.py:81-82`; first-claim for team-attached passwordless participants `auth.py:99-137` |
| POST | `/v1/auth/register` | ADMIN+SU | Staff account creation with assigned password | yes | `auth.py:249-297`; joins caller tenant (REM-001); auth.py staff_router (PR final R3: staff app only) |
| POST | `/v1/auth/refresh` | cookie+CSRF | Refresh rotation + reuse detection | yes | `auth.py:300-435`; F-A-12: no rate limit / no row lock; reuse-revocation writes no audit row |
| POST | `/v1/auth/logout` | P | Revoke own session family | yes | `auth.py:438-465` |
| POST | `/v1/auth/step-up` | P | Password re-check recorded on session | yes | `auth.py:476-517`; only meaningful for organizer/admin |
| GET | `/v1/me` | P | Identity + team + rules state | yes | `auth.py:523-570`; tenant-scoped |
| GET | `/v1/me/sessions` | P | Own live sessions | yes | `auth.py:573-595` |
| DELETE | `/v1/me/sessions/{session_id}` | P | Revoke own session (ownership-verified) | yes | `auth.py:598-641`; REM-078 fix |
| POST | `/v1/me/acceptances` | P | Accept rules version | partial | `auth.py:648-688`; F-A-14: client `version` unclamped (`auth.py:665`) |

## state.py

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/time` | NONE | DB clock | yes | `state.py:26-30` |
| GET | `/v1/state` | P | Round state + versions, ETag 304 | yes | `state.py:123-205`; selects the latest classic stage (`kind <> 'level'`, `state.py:136`) and falls back to the current level stage on a level-only event (AUD-009, `state.py:75`); `announcements_version` (`state.py:169`) counts only announcements the CALLER can see: role-derived `audience_filter` shared with the announcements read side, resolved against the latest publishable event (the read side's `caller_event` helper), not against the selected stage's event |
| GET | `/v1/config` | P | Participant-safe stage/event config | yes | `state.py:212-274`; same classic selector with the same AUD-009 level fallback (`state.py:225`), so a level-only event no longer 404s; 404 only when the tenant has no publishable event stage at all |

## challenges.py (classic rounds)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/assignments` | P | Latest classic stage challenge + file list | yes | `challenges.py:89-131`; release-gated `challenges.py:33-69` |
| GET | `/v1/challenges/{challenge_id}/files/content` | P | One frozen repo file | yes | `challenges.py:134-171`; path normalization + tenant scope |
| GET | `/v1/challenges/{challenge_id}/search` | P | Bounded line search | yes | `challenges.py:174-208` |

## levels.py (four-level flow)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/levels` | P | Level catalog + gates + pointer | yes | `levels.py:291-333` |
| GET | `/v1/levels/{level_no}/gate` | P | Gate decision for one level | yes | `levels.py:336-347` |
| GET | `/v1/levels/{level_no}/content` | P | Explain-node content | yes | `levels.py:350-393`; ungated read by design |
| GET | `/v1/levels/{level_no}/workspace` | P | Enter exec node; advance pointer | yes | `levels.py:413-493` |
| GET | `/v1/levels/{level_no}/draft` | P | Read level draft | yes | `levels.py:499-519` |
| PUT | `/v1/levels/{level_no}/draft` | P | Write level draft | partial | `levels.py:522-567`; F-B-09: no deadline check (writable after close) |
| POST | `/v1/levels/{level_no}/recover` | P | Reopen a level recorded as `missed` (F-B-02) | yes | `levels.py:516-565`; only a `missed` level, only while its window is open; moves the pointer back to the explain node |
| POST | `/v1/team/repo-lock` | P (lead) | Irreversible repo choice (idempotent) | yes | `levels.py:573-689`; lead-only `:588-589` |
| GET | `/v1/team` | P | Team roster + per-level statuses | yes | `levels.py:692-724` |
| GET | `/v1/team/score` | P | Per-level points gated on publication | yes | `levels.py:727-839`; marker gate `:757-769` |
| GET | `/v1/progress` | P | Pointer + progress + gates | yes | `levels.py:845-882` |
| GET | `/v1/repo/tree` | P | Frozen repo file list | yes | `levels.py:915-943`; content gate `_require_released_stage_content` |
| GET | `/v1/repo/files/{path}` | P | One frozen repo file (level-scoped) | yes | `levels.py:946-999`; `_safe_repo_path` + normalize |
| POST | `/v1/uploads` | P | Stage L3/4 artifact (zip/diff/patch) | partial | `levels.py:1025-1110`; size capped by streaming read (the REM-045 gap below is closed) |
| GET | `/v1/uploads` | P | List the caller's own artifacts with lifecycle status | yes | `levels.py:1141-1183`; optional `status` filter (`staged|submitted|used|abandoned`), team quota usage included (REM-045) |
| GET | `/v1/uploads/{artifact_id}` | P | Status of one of the caller's own artifacts | yes | `levels.py:1185-1201` (REM-045) |
| DELETE | `/v1/uploads/{artifact_id}` | P | Delete one of the caller's own STAGED artifacts | yes | `levels.py:1203-1239`; only `staged` rows, submitted/used artifacts are immutable (REM-045) |
| POST | `/v1/levels/{level_no}/submit` | P | Final level submission (idempotent) | partial | `levels.py:1116-1424`; F-C-03: accepts stage status `armed` (`:1217-1220`); duplicate path with workspace submit |
| POST | `/v1/runs` | P | (Runner stub) | **stub** | `levels.py:1497-1519`; always raises RUNNER_UNAVAILABLE even when flags on |
| GET | `/v1/runs/{run_id}` | P | (Run status stub) | **stub** | `levels.py:1522-1529`; always NOT_FOUND under current flags |
| POST | `/v1/levels/{level_no}/tests/run` | P | Invoke operator-configured hidden-test runner | partial | `levels.py:1544-1617`; no level gate/pointer check (TODO review-2); 501 without runner config |

## submissions.py (classic rounds)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| POST | `/v1/submissions` | PART | Classic bug report / CTF flag intake | yes | `submissions.py:123-419`; ordered transaction, caps/cooldown |
| GET | `/v1/submissions` | PART | Own submissions (publication-redacted) | yes | `submissions.py:444-486` |
| GET | `/v1/submissions/{submission_id}` | PART | Own submission detail | yes | `submissions.py:489-512`; tenant scope then ownership 404 |
| POST | `/v1/submissions/{submission_id}/dispute` | PART | File dispute post-publication | yes | `submissions.py:519-553`; flag-gated |
| GET | `/v1/drafts/{challenge_id}` | PART | Classic per-challenge draft read | yes | `submissions.py:561-577` |
| PUT | `/v1/drafts/{challenge_id}` | PART | Classic per-challenge draft write | yes | `submissions.py:580-620`; duplicates level-draft logic |

## leaderboard.py

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/leaderboard/{stage_id}` | P | Stage leaderboard snapshot | yes | `leaderboard.py:43-118`; participant requires event membership + publication marker; ETag/`?since=` |
| GET | `/v1/results/{stage_id}` | PART | Own team's ledger breakdown + rank | yes | `leaderboard.py:121-231`; RELEASE_BLOCKED before publication |

## announcements.py

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/announcements` | P | Audience-filtered announcements | yes | `announcements.py:61-119`; cursor-paginated |

## review.py (staff)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/review/queue` | STAFF | Reviewer queue (tenant-scoped) | yes | `review.py:49-135` |
| POST | `/v1/review/items/{item_id}/claim` | REVIEWER (DEC-6 role matrix) | Claim/takeover item | yes | `review.py:138-204`; 10-min takeover; second-review identity rule |
| POST | `/v1/review/items/{item_id}/release` | REVIEWER (DEC-6 role matrix) | Claimer-only claim release (spec 6.7) | yes | `review.py:213-294`; audited `review.claim_released`; decided 422, published 422, repeat idempotent |
| GET | `/v1/review/items/{item_id}` | STAFF | Full review context | yes | `review.py:297-360` |
| POST | `/v1/review/items/{item_id}/decision` | REVIEWER (DEC-6 role matrix) | Record decision (+apply job) | partial | `review.py:380-506`; `duplicate` decision enqueues an evaluator branch that does nothing (decision map itself is single-sourced in app/review_decisions.py since REM-050/wave 0) |

## admin.py (organizer/admin)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| POST | `/v1/admin/events` | ORG | Create event | yes | `admin.py:195-248` |
| POST | `/v1/admin/events/{event_id}/status` | SU | Event lifecycle transitions | yes | `admin.py:266-323`; readiness + finalize gates |
| POST | `/v1/admin/events/{event_id}/config` | SU | Config revision / freeze | yes | `admin.py:381-445`; weights validated pre-freeze |
| GET | `/v1/admin/events/{event_id}/config/revisions` | ORG | Revision history | yes | `admin.py:448-469` |
| GET | `/v1/admin/events` | ORG | List events (cursor) | yes | `admin.py:472-525` |
| POST | `/v1/admin/events/{event_id}/stages` | ORG | Create main stage | yes | `admin.py:552-629`; ordinal retry |
| POST | `/v1/admin/stages/{stage_id}/control` | SU | arm/start/pause/resume/extend/end | partial | `admin.py:650-771`; start uses event-level duration (no per-stage); extend has no status gate / NULL-ends no-op |
| POST | `/v1/admin/stages/{stage_id}/release` | SU | evaluate / release | yes | `admin.py:781-904`; barrier + recovery re-arm |
| POST | `/v1/admin/jobs/{job_id}/requeue` | SU | Requeue dead job | yes | `admin.py:907-947` |
| POST | `/v1/admin/events/{event_id}/teams` | ADMIN+SU | Create team | yes | `admin.py:964-1002` |
| GET | `/v1/admin/events/{event_id}/teams` | ORG | List teams | yes | `admin.py:1005-1023` |
| POST | `/v1/admin/events/{event_id}/participants` | ADMIN+SU | Register participant to team | yes | `admin.py:1040-1177`; caps under locks |
| PATCH | `/v1/admin/events/{event_id}/participants/{user_id}/team` | ADMIN+SU | Reassign participant | yes | `admin.py:1180-1239` |
| DELETE | `/v1/admin/events/{event_id}/participants/{user_id}` | ADMIN+SU | Remove participant (+token revocation) | yes | `admin.py:1242-1297` |
| POST | `/v1/admin/users/{user_id}/password-reset` | ADMIN+SU | Admin password reset | yes | `admin.py:1300-1349`; not self |
| GET | `/v1/admin/events/{event_id}/participants` | ORG | Roster (search/filter/pagination) | yes | `admin.py:1352-1446` |
| GET | `/v1/admin/events/{event_id}/challenges` | ORG | Safe challenge metadata | yes | `admin.py:1460-1477` |
| POST | `/v1/admin/events/{event_id}/challenges` | SU | Create challenge version | yes | `admin.py:1480-1502` |
| POST | `/v1/admin/challenges/{challenge_id}/files` | SU | Upload one source file | partial | `admin.py:1505-1574`; full-read before 512 KiB check (streaming cap TODO) |
| POST | `/v1/admin/challenges/{challenge_id}/freeze` | SU | Freeze + content hash | yes | `admin.py:1591-1627` |
| POST | `/v1/admin/challenges/{challenge_id}/publish` | SU | Publish + assignment | yes | `admin.py:1634-1682` |
| POST | `/v1/admin/challenges/{challenge_id}/ground-truth/bugs` | SU | Add GT bug (gt session) | yes | `admin.py:1731-1828`; location bounds validated |
| GET | `/v1/admin/challenges/{challenge_id}/ground-truth/flags` | SU | Flag metadata (no codes) | yes | `admin.py:1845-1863` |
| POST | `/v1/admin/challenges/{challenge_id}/ground-truth/flags` | SU | Add GT flag (HMAC code hash) | yes | `admin.py:1886-1951`; duplicate-key policy |
| PATCH | `/v1/admin/challenges/{challenge_id}/ground-truth/flags/{flag_id}` | SU | Update flag metadata/code | yes | `admin.py:1954-2031` |
| POST | `/v1/admin/challenges/{challenge_id}/ground-truth/test-results` | SU | Record functional test results | yes | `admin.py:2181-2348` (per-ticket writer `admin.py:2349-2521`); aggregate counts for `bug_report`/`level_report`, per-ticket payload for `level_artifact` (AUD-002, `tests_total <= 10000`); mixed shapes 422; first-outcome-final per (stage, team, ticket, level) |
| POST | `/v1/admin/submissions/{submission_id}/rescore` | SU | Re-run evaluator for terminal bug_report | partial | `admin.py:2162-2220`; bug_report only, unpublished stages only |
| POST | `/v1/admin/events/{event_id}/announcements` | ORG | Create announcement | yes | `admin.py:2609-2630`; audience persisted (AUD-008), unknown value 422 |
| POST | `/v1/admin/events/{event_id}/time-adjustment` | SU | Per-stage/per-user time adjustment | yes | `admin.py:2265-2333`; ±3600 s cap |
| GET | `/v1/admin/events/{event_id}/live` | ORG | Live control-room state | yes | `admin.py:2336-2405` |
| GET | `/v1/admin/events/{event_id}/readiness` | ORG | Readiness items | yes | `admin.py:2411-2425` |
| POST | `/v1/admin/events/{event_id}/readiness/{key}` | SU | Toggle readiness item | yes | `admin.py:2433-2463` |
| GET | `/v1/admin/audit/verify` | ORG | Chain verification (all scopes) | yes | `admin.py:2466-2472` |
| GET | `/v1/admin/audit` | ORG | Tenant-scoped audit log (cursor/filters) | yes | `admin.py:2475-2554` |
| GET | `/v1/admin/events/{event_id}/export/{kind}` | ORG | CSV export (results/submissions/ledger) | yes | `admin.py:2557-2664`; stored in app.exports |
| GET | `/v1/admin/disputes` | ORG | Dispute list (cursor/offset) | yes | `admin.py:2675-2757` |
| POST | `/v1/admin/disputes/{dispute_id}/resolve` | SU | Resolve dispute (+optional points) | yes | `admin.py:2803-2892`; idempotent; snapshot refresh |
| POST | `/v1/admin/adjustments` | ADMIN+SU | Manual score adjustment | yes | `admin.py:2905-2957`; ±10000 cap |
| GET | `/v1/admin/system/health` | ORG | Ops health (jobs/outbox/pools/flags) | yes | `admin.py:2960-3020` |
| POST | `/v1/admin/ops/flags/{name}` | ADMIN+SU | Flip runtime feature flag | yes | `admin.py:3038-3067`; fail-closed ceiling |
| POST | `/v1/admin/integrity/scan` | ADMIN+SU | Anti-collusion scan | yes | `admin.py:3073-3177` |

## admin_levels.py

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| POST | `/v1/admin/teams/{team_id}/repo-lock` | ORG (+manual step-up) | Override repo choice | yes | `admin_levels.py:40-130`; step-up called manually `:48` (not a Depends) |
| POST | `/v1/admin/events/{event_id}/repo-options` | ORG (+manual step-up) | Register repo option | yes | `admin_levels.py:133-174` |
| GET | `/v1/admin/events/{event_id}/progress` | ORG | Progress matrix | yes | `admin_levels.py:177-215` |
| POST | `/v1/admin/jobs/auto-submit` | ORG | Trigger auto-submit scan | yes | `admin_levels.py:218-232` |
| POST | `/v1/admin/events/{event_id}/levels/bootstrap` | ORG | Create 4 level stages | yes | `admin_levels.py:235-278` |

## admin_malpractice.py

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| POST | `/v1/malpractice/events` | PART | Telemetry ingest | yes | `admin_malpractice.py:121-248`; dedupe + severity escalation |
| GET | `/v1/admin/malpractice/event-types` | ORG | Telemetry type labels | yes | `admin_malpractice.py:251-263` |
| GET | `/v1/admin/events/{event_id}/incidents` | ORG | Incident list (filters) | yes | `admin_malpractice.py:266-333` |
| GET | `/v1/admin/incidents/{incident_id}` | ORG | Incident detail + events/notes | yes | `admin_malpractice.py:336-380` |
| PATCH | `/v1/admin/incidents/{incident_id}/status` | ORG | Status transition | yes | `admin_malpractice.py:383-418` |
| POST | `/v1/admin/incidents/{incident_id}/notes` | ORG | Investigation note | yes | `admin_malpractice.py:421-451` |
| POST | `/v1/admin/incidents/{incident_id}/warning` | ORG | Issue warning | yes | `admin_malpractice.py:454-493` |
| POST | `/v1/admin/incidents/{incident_id}/penalty` | ADMIN+SU(manual) | Apply penalty ledger row | yes | `admin_malpractice.py:497-589`; post-publication snapshot refresh added (AUD-021, same `refresh_public_snapshot_if_published` as dispute/adjustment) |

## workspace.py (L3/4 editing)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/workspaces` | P | Team workspace list | yes | `workspace.py:110-141` |
| POST | `/v1/workspaces/lease` | P | Issue L3/4 lease | yes | `workspace.py:144-151`; level 3-4 only (`:32-35`) |
| POST | `/v1/workspaces/{workspace_id}/lease/renew` | P | Renew lease | yes | `workspace.py:154-163` |
| PATCH | `/v1/workspaces/{workspace_id}/changes` | P | Autosave change (lease header) | yes | `workspace.py:172-195` |
| GET | `/v1/workspaces/{workspace_id}/document` | P | Full document | yes | `workspace.py:198-206` |
| GET | `/v1/workspaces/{workspace_id}/revisions/current` | P | Revision + state hash | yes | `workspace.py:209-217` |
| POST | `/v1/workspaces/{workspace_id}/submit` | P | Manual submit through fence | yes | `workspace.py:223-255` |
| POST | `/v1/admin/workspaces/{workspace_id}/revoke` | ORG | Revoke access (auth_version bump) | yes | `workspace.py:261-277` |
| POST | `/v1/admin/workspaces/{workspace_id}/compact` | ORG | Compact history | yes | `workspace.py:280-295` |
| GET | `/v1/admin/workspaces` | ORG | Admin workspace list | yes | `workspace.py:298-331` |
| POST | `/v1/testing/faults` | ORG (double-gated) | Arm fault | yes | `workspace.py:340-347`; dev-only |
| GET | `/v1/testing/health` | P (double-gated) | Harness probe | yes | `workspace.py:358-364` |
| GET | `/v1/testing/append-counts` | P (double-gated) | Append audit | yes | `workspace.py:367-381` |
| GET | `/v1/workspaces/{workspace_id}/state` | P | Revision/state/locked | yes | `workspace.py:384-408` |
| POST | `/v1/workspaces/{workspace_id}/resolve-conflict` | P | take-server conflict resolution | yes | `workspace.py:411-429` |
| GET | `/v1/workspaces/{workspace_id}/revisions` | P | Revision list | yes | `workspace.py:432-463` |
| POST | `/v1/workspaces/{team_ref}/join` | P | Harness discovery alias | yes | `workspace.py:466-492`; path carries no authority |
| POST | `/v1/testing/lease` | P (double-gated) | Drill lease | yes | `workspace.py:563-597` |
| POST | `/v1/testing/revoke-membership` | ORG (double-gated) | Drill membership revoke | yes | `workspace.py:600-615` |
| GET | `/v1/testing/compaction/status` | ORG (double-gated) | Open-level precondition | yes | `workspace.py:618-631` |
| POST | `/v1/testing/compaction` | ORG (double-gated) | Compaction drill | yes | `workspace.py:634-661` |
| WS | `/v1/workspaces/{workspace_id}/notify` | lease token (query) | Revision notifications | yes | `workspace.py:664-735`; lease token in URL (log exposure) |

## execution.py (v3.6 control plane; all flag-gated, default off)

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| POST | `/v1/execution/sessions` | P | Admit command session | yes | `execution.py:87-127`; requires execution flag |
| POST | `/v1/execution/sessions/lease` | P | Session lease token | yes | `execution.py:130-142` |
| GET | `/v1/execution/challenges/{challenge_version_id}/commands` | P | Command allowlist view | yes | `execution.py:145-152` |
| POST | `/v1/execution/practice` | P | Queue one bounded practice command | yes | `execution.py:155-173` |
| GET | `/v1/execution/practice/{job_id}` | P | Practice status | yes | `execution.py:176-180` |
| POST | `/v1/execution/practice/{job_id}/cancel` | P | Cancel practice job | yes | `execution.py:183-189` |
| POST | `/v1/execution/submissions/{submission_id}/official-run-signature` | SU | Sign official run (release feedback) | yes | `execution_admin.py` (PR final R3: moved from execution.py; staff app only) |
| POST | `/v1/execution/jobs/{job_id}/cancel` | ORG | Organizer job cancel | yes | `execution.py:241-251` |
| POST | `/v1/admin/execution/jobs/{job_id}/requeue` | ORG | Requeue stalled job | yes | `execution.py:254-259` |
| GET | `/v1/admin/execution/health` | ORG | Execution health view | yes | `execution.py:262-265` |
| GET | `/v1/admin/execution/toolchains` | ORG | Toolchain profiles | yes | `execution.py:268-299` |
| POST | `/v1/admin/execution/toolchains/{toolchain_profile_id}` | ORG | Upsert toolchain profile | yes | `execution.py:302-316` |
| POST | `/v1/admin/execution/toolchains/{toolchain_profile_id}/status` | ORG | Profile status | yes | `execution.py:319-322` |
| POST | `/v1/admin/execution/challenges/{challenge_version_id}/commands` | ORG | Register command | yes | `execution.py:325-339` |
| GET | `/v1/admin/execution/challenges/{challenge_version_id}/commands` | ORG | List commands | yes | `execution.py:342-345` |
| POST | `/v1/admin/execution/fallback/heartbeat` | ORG | Runner heartbeat | yes | `execution.py:348-354` |
| GET | `/v1/testing/official-jobs` | ORG (double-gated) | Harness view | yes | `execution.py:377-436` |
| GET | `/v1/testing/queue-state` | ORG (double-gated) | Harness view | yes | `execution.py:439-446` |
| GET | `/v1/admin/execution/submissions/{submission_id}/passes` | ORG | Judging passes + verdict | yes | `execution.py:452-495` |

## public.py

| Method | Path | Auth | Purpose | Implemented | Notes |
| --- | --- | --- | --- | --- | --- |
| GET | `/v1/public/event` | NONE | Public event info | yes | `public.py:15-47`; tenant-blind latest-wins |
| GET | `/v1/public/rules` | NONE | Public rules doc | yes | `public.py:50-73` |

## Counts

146 router routes (grep-verified 2026-12-04 across `backend/app/routers/*.py`): auth 9, state 3, challenges 3, levels 21, submissions 6, leaderboard 2, announcements 1, review 5, admin 41, admin_levels 5, admin_malpractice 8, workspace 21, execution 19, public 2, plus 4 app-level endpoints in `main.py` (`/health`, `/readyz`, `/`, `/v1/ops/flags`). Implemented tally from the 2026-12-01 audit pass: 118 yes / 13 partial or stub (noted above); the four levels routes added since (recover and the three REM-045 uploads surfaces, rows added above) are not in that tally.
