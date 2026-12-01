# Event Workflows: documented vs implemented

Agent 1 (Event Vision and Product Discovery), round 2026-12-01, repo @ `0342434`.
The mandated chain: registration → login → rules → level unlock → workspace → submission → evaluation → review → publication → leaderboard. Each stage below is classified as **Documented + Implemented** (with router file citations), **Documented only**, or **In code but undocumented** (from the requested reading list).

## Legend

- D+I = documented in the requested docs AND implemented in a router.
- D-only = documented, no implementation found.
- C-only = implemented in code, not documented in the requested doc set (some appear in other docs like API_REFERENCE/BEYOND_SPEC; noted where found).

## 1. Registration → login → rules → level unlock → workspace → submission → evaluation → review → publication → leaderboard

| # | Workflow step | Status | Evidence |
| --- | --- | --- | --- |
| 1 | **Staff registration** (admin + step-up, admin-assigned password) | D+I | Docs: docs/PRODUCT_SPEC_WEBSECTIONS.md:180-186; docs/EVENT_OPERATIONS_PLAYBOOK.md:439. Code: POST /v1/auth/register, backend/app/routers/auth.py:249-295 (`require_admin` + `step_up_verified`). |
| 2 | **Participant registration** (admin console, email + name + team, no password until first sign-in) | D+I | Docs: PRODUCT_SPEC:181-186; PLAYBOOK:440. Code: POST /v1/admin/events/{id}/participants, backend/app/routers/admin.py:1040-1178. Frontend page frontend/src/pages/admin/Participants.tsx (real API calls, api() usage confirmed). |
| 3 | **Reassign / remove participant** (disqualification path = membership removal) | D+I | Docs: PRODUCT_SPEC:496-500; PLAYBOOK:314-323. Code: PATCH .../participants/{user_id}/team (admin.py:1180-1242), DELETE .../participants/{user_id} (admin.py:1242-1299). |
| 4 | **Password reset (admin-only, step-up)** | D+I | Docs: PRODUCT_SPEC:344-347; PLAYBOOK:441. Code: POST /v1/admin/users/{user_id}/password-reset, admin.py:1300-1352; frontend/src/pages/admin/AdminPasswordReset.tsx. |
| 5 | **Login incl. passwordless first-claim and session limit 2** | D+I | Docs: PRODUCT_SPEC:158-175; PARTICIPANT_HANDBOOK:26-31. Code: POST /v1/auth/login, backend/app/routers/auth.py:65-247. |
| 6 | **Session refresh / rotation / reuse-revocation / logout / device sessions / revoke** | D+I | Docs: PRODUCT_SPEC:31-36, 332-340. Code: /v1/auth/refresh (auth.py:300-437), /v1/auth/logout (438-474), GET /v1/me/sessions (573-597), DELETE /v1/me/sessions/{id} (598-647). |
| 7 | **Rules acceptance gate** | D+I | Docs: PRODUCT_SPEC:54-56; COMPETITION_RULES.md:47-49. Code: POST /v1/me/acceptances (auth.py:648-688) + `require_rules_accepted` enforced in submissions/challenges/levels (backend/app/deps.py:150-181). |
| 8 | **Event lifecycle** (draft→configured→ready→live→closed→finalized→archived, readiness gate blocks go-live) | D+I | Docs: PRODUCT_SPEC:387-393; PLAYBOOK:142-148. Code: POST /v1/admin/events/{id}/status (admin.py:266-330), readiness GET/POST (admin.py:2411-2465). |
| 9 | **Level unlock** (repo lock for L1; per-team gate: window + teammates done with N-1) | D+I | Docs: docs/EVENT_FLOW.md:66-107. Code: GET /v1/levels/{n}/gate (levels.py:336-348), POST /v1/team/repo-lock (levels.py:573-640), GET /v1/team (692-726), node machine backend/app/flow.py:20-52. |
| 10 | **Level content / workspace materials** (explain md, gate-checked) | D+I | Docs: EVENT_FLOW:107-115. Code: GET /v1/levels (291-335), /levels/{n}/content (350-395), /levels/{n}/workspace (413-497), /repo/tree (915-945), /repo/files/{path} (946-1023). |
| 11 | **Workspace editing + drafts + upload artifacts** | D+I | Docs: EVENT_FLOW:111-129. Code: GET/PUT /v1/levels/{n}/draft (499-572), POST /v1/uploads (1025-1115); frontend LevelWorkspace.tsx (draft/version/submit states at :112-201). |
| 12 | **Level submission** (idempotent, 202 receipt, pointer advance) | D+I | Docs: EVENT_FLOW:130-144. Code: POST /v1/levels/{n}/submit (levels.py:1116-1425). |
| 13 | **Deadline auto-submit** | D+I | Docs: EVENT_FLOW:147-163; PLAYBOOK:372-375. Code: admin trigger POST /v1/admin/jobs/auto-submit (admin_levels.py:218-233) + worker job (backend/app/auto_submit.py, referenced TODO.md F-D-02). |
| 14 | **Evaluation** (per-submission jobs enqueued at accept; deterministic matcher) | D+I | Docs: docs/SCORING_MODEL.md:102-127. Code: enqueue at levels.py:1385 (`refresh_leaderboard`) and evaluator jobs via backend/app/evaluator.py / evaluator_level.py (named in SCORING_MODEL.md:5-7). |
| 15 | **Offline functional test recording** (step-up, ledger application) | D+I | Docs: SCORING_MODEL:60-68; PLAYBOOK:442. Code: POST /v1/admin/challenges/{id}/ground-truth/test-results (admin.py:2040-2161). |
| 16 | **Review queue** (claim, 10-min lock, six decisions, rubric) | D+I | Docs: docs/REVIEWER_HANDBOOK.md:37-59, 96-131; PRODUCT_SPEC:350-382. Code: GET /v1/review/queue (review.py:49-137), claim (138-206), detail (207-287), decision (288-420). |
| 17 | **Publication** (Evaluate + Release barriers; defaults, penalties, snapshot in one transaction) | D+I | Docs: SCORING_MODEL:197-226; PLAYBOOK:348-391. Code: POST /v1/admin/stages/{id}/release (admin.py:781-906). |
| 18 | **Leaderboard** (snapshots, publication-gated, hidden mode pre-release) | D+I | Docs: PRODUCT_SPEC:319-329; SCORING_MODEL:185-199. Code: GET /v1/leaderboard/{stage_id} (leaderboard.py:43+), enqueue refresh_leaderboard (levels.py:1385). |
| 19 | **Disputes + resolution with ledger adjustment** | D+I | Docs: PARTICIPANT_HANDBOOK:209-219; SCORING_MODEL §9. Code: POST /v1/submissions/{id}/dispute (submissions.py:519-559), GET /v1/admin/disputes (admin.py:2675-2774), resolve (2803-2904). |
| 20 | **Classic single-stage bug-report submissions** (caps/cooldown/idempotency) | D+I | Docs: PRODUCT_SPEC:254-278; COMPETITION_RULES:82-108. Code: POST /v1/submissions (submissions.py:123-421), GET /v1/submissions (444-488), detail (489-518). |

## 2. Documented only (in the requested docs) — no implementation found

1. **The v1 "Lobby" surfaces** described throughout PRODUCT_SPEC_WEBSECTIONS.md section 5.1 (round clock EX-01, readiness checklist EX-02, schedule phases EX-03, team panel EX-04, announcements EX-05) — the four-level frontend replaced the Lobby with Dashboard (frontend/src/pages/participant/Dashboard.tsx:3-5 "Replaces the v1 Lobby"), and /app/workspace is now a redirect to /dashboard (frontend/src/App.tsx:129, TODO.md F-G-17). The endpoints behind them still exist (state.py:70-135, announcements.py:61), so this is a **docs-stale** case rather than missing code.
2. **`/v1/state` + `/v1/config` + `/v1/time` polling contract as described** (5s/15s/30s fixed intervals) exists, but the Dashboard now uses visibility-aware conditional polling (Dashboard.tsx:7-10), so the documented polling numbers are partially stale. Endpoint itself: state.py:26-31, 70-135.
3. **Rules "self-claim initial password via login form" documented as the only account entry** (PRODUCT_SPEC:177-193) — implemented in the login handler; **no pending/unactivated account states** exist, so nothing is "documented only" here. (Verified, not a gap.)
4. **Participant-facing docs still describe the 12-per-file/80-per-round report flow in the workspace with code viewer + report desk three columns** (PARTICIPANT_HANDBOOK:79-140) — the LevelWorkspace is now the flag-list flow (EVENT_FLOW:111-116: "Levels 1 and 2: ... Flag drafts ... one location per flag"), so the handbook's field-by-field report guide (target file, category taxonomy, 5-120 char title etc., PARTICIPANT_HANDBOOK:115-140) documents a surface the four-level frontend no longer drives. Endpoint /v1/submissions with those field checks still exists (submissions.py:77-121), so again stale-doc rather than missing code.
5. **Nothing in the requested doc set documents the workspaces/execution router family** — see section 3. (Documented elsewhere: ARCHITECTURE_V3_6.md / BEYOND_SPEC.md; confirmed in repo.)

## 3. In code but undocumented in the requested doc set

These exist in backend/app/routers/ but are absent from README/EVENT_FLOW/PRODUCT_SPEC/handbooks/rules/playbook/scoring/challenge-design:

1. **Workspace service family** (backend/app/routers/workspace.py — 735 lines): /v1/workspaces (list/lease/renew/changes/document/revisions/submit/state/resolve-conflict/join), admin revoke/compact, a **websocket /v1/workspaces/{id}/notify** (:664), and a block of /v1/testing/* endpoints (:340-663). The four-level flow doc (EVENT_FLOW.md:111-129) describes level drafts via /v1/levels/{n}/draft instead; the frontend partially consumes this service (frontend/src/lib/workspace-api.ts + workspace-sync/* imported by LevelWorkspace.tsx:51).
2. **Execution control plane** (backend/app/routers/execution.py — 495 lines): /v1/execution/sessions, lease, challenge commands, practice runs + cancel, official-run-signature, admin job cancel/requeue/health/toolchains/commands/fallback heartbeat, /v1/testing/official-jobs and queue-state. Not in the requested docs (covered by BEYOND_SPEC.md:13-76 as "beyond the strict spec").
3. **Malpractice telemetry + incident workflow** (backend/app/routers/admin_malpractice.py — 572 lines): POST /v1/malpractice/events ingest, admin incident list/detail/status/notes/warning/penalty. The rules ban AI/cheating (COMPETITION_RULES.md:169-207) and the playbook handles cheating as a manual desk procedure (PLAYBOOK:312-323) — the automated incident pipeline is undocumented in the event docs, **and no frontend page calls it** (pages/admin/Malpractice.tsx runs on the local mock store, see feature-intent doc).
4. **Admin repo-lock override + repo options + progress matrix + auto-submit trigger + level bootstrap** (backend/app/routers/admin_levels.py): POST /v1/admin/teams/{id}/repo-lock (:40-132, the organizer override EVENT_FLOW.md:99-101 mentions in one line), POST /v1/admin/events/{id}/repo-options (:133-176), GET /v1/admin/events/{id}/progress (:177-217), POST /v1/admin/jobs/auto-submit (:218-233), POST /v1/admin/events/{id}/levels/bootstrap (:235-278).
5. **Rescore** (backend/app/routers/admin.py:2162-2230): POST /v1/admin/submissions/{id}/rescore — not in the requested docs (REM-007).
6. **Manual ledger adjustment** (admin.py:2905-2959): POST /v1/admin/adjustments, admin role only — PLAYBOOK:438 lists it in the endpoint table, so this one is actually documented there (borderline; keeping for completeness).
7. **Integrity scan** (admin.py:3073-3177): POST /v1/admin/integrity/scan.
8. **Feature-flag kill switches** (admin.py:3038-3072 + backend/app/feature_flags): POST /v1/admin/ops/flags/{name}, GET /v1/ops/flags — documented in PLAYBOOK §5a (REM-036), so borderline documented.
9. **Hidden-test runner endpoint** (levels.py:1544-1619): POST /v1/levels/{n}/tests/run with operator-configured `hidden_test_runner_path` — an undocumented participant-facing surface with a known gate bug (TODO.md:12 "Per-level gate on the hidden-test route").

## 4. Gaps between the mandated chain and reality

- **Registration is not a platform workflow for participants** — it is an admin operation; there is no public signup anywhere (by design, README.md:110-113). The "registration→login" chain is really "admin provisioning→first-sign-in claim".
- **Evaluation/review/publication exist for both the v1 single-stage loop and the four-level loop**, but the two share endpoints unevenly: rescore refuses level-kind submissions (admin.py:2162-2177), and the four-level E2E journey is a known gap (TODO.md:22, KNOWN_GAPS item 12: e2e_journey.py covers only the v1 loop; the flow test suite covers four-level in-process).
- **`missed` levels have no recovery endpoint** (TODO.md F-B-02) — a participant who misses a level window cannot be moved on by organizers through any documented or coded path, which breaks the "level unlock" step of the chain for that case.
