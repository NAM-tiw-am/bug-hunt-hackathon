# Route and Page Inventory: Frontend SPA

> **REM-002 Wave 5 update (2026-12-05):** the single SPA this audit inventoried
> was split into TWO build artifacts in Wave 4. The tables below remain the
> route-by-route record, but ownership is now: `frontend/src/ParticipantApp.tsx`
> (entry `index.html` -> `dist/participant`, public origin) owns the public,
> auth and participant routes; `frontend/src/StaffApp.tsx` (entry
> `admin.html` -> `dist/staff`, admin origin only) owns the reviewer and admin
> routes. `frontend/src/App.tsx` no longer exists. Line references to
> `App.tsx` below are the 2026-12-01 pre-split snapshot. The emitted
> participant artifact is scanned in CI (`scripts/check_participant_bundle.sh`)
> for any staff marker; the committed backend route inventories live in
> `backend/tests/test_process_isolation.py` (participant 76 / staff 109
> signatures after the 2026-12-05 main merge of the admin console and the
> announcements dual-mount). Pre-split
> known issues (dead `/app/workspace` CTA, the
> `Participants.tsx` twin-page confusion) were carried into the split artifacts
> unchanged unless noted here later.

> **Merge amendment (2026-12-05, origin/main):** the merged tree carries main's
> admin-console rework (PR #104 plus the 2026-12-04 remediation) INSIDE the
> REM-002 split artifacts. The console was wired to the real API and the mock
> store purged (`admin/store.tsx`, `data.ts`, `csv.ts`, `scoring.ts`,
> `types.ts` deleted): Overview, Infrastructure, Notification Centre and the
> Staff Accounts directory are real-API pages, the `EventConfig.tsx`
> placeholder was replaced by the real `Setup.tsx` page at `/admin/event-config`
> (sidebar label "Setup"), and the Challenge Tools console gained a tabbed
> consolidation (`ChallengesTabs.tsx`). The admin rows below were re-verified
> against the merged sources (`StaffApp.tsx`, `AdminShell.tsx`, the page
> files); the public, participant and reviewer route sets are unchanged by the
> merge.

Round: 2026-12-01 (amended 2026-12-03: GroundTruth pages deleted on main, see their row; amended 2026-12-04: AUD-008 announcement audience and AUD-003 participants routing fixed in that remediation, admin table re-verified, see the evaluations/scoreboard/malpractice/admins/reset rows; amended 2026-12-05: REM-002 split merged with main's PR #104 admin console — staff-artifact rows re-verified, see the merge amendment above). Router audited this round (pre-split snapshot): `frontend/src/App.tsx` on `BrowserRouter` (`main.tsx:34`); post-split the routers are `frontend/src/ParticipantApp.tsx` (entry `index.html` -> `main.tsx`, emitted to `dist/participant`) and `frontend/src/StaffApp.tsx` (entry `admin.html` -> `staff-main.tsx`, emitted to `dist/staff`). Auth levels: **public** (no guard), **participant** (`RequireRole(['participant'])`), **reviewer**, **organizer/admin** (`RequireRole(['organizer','admin'])`; the pre-split `?preview=admin` DEV bypass no longer exists — `chrome.tsx` carries no preview path, and staff log in via `/admin/login` on the staff artifact). Status: **complete** (real APIs, all states handled), **partial** (works but with noted gaps), **placeholder** (local sample store only), **dead** (redirect/dead code).

## Public routes (participant artifact, public origin)

| Route | File | Auth | API calls used | Status |
| --- | --- | --- | --- | --- |
| `/` | `pages/Landing.tsx` | public | `GET /v1/time` (60 s poll, :57,160), `GET /v1/public/event` (:165) | complete |
| `/event` | `pages/EventDetails.tsx` | public | `GET /v1/public/event` (:61), `GET /v1/public/rules` (:66) | complete |
| `/rules` | `pages/Rules.tsx` | public | `GET /v1/public/rules` (:10) | complete |
| `/privacy` | `pages/Privacy.tsx` | public | none (static) | complete (intended static) |
| `/terms` | `pages/Terms.tsx` | public | none (static) | complete (intended static) |
| `/login` | `pages/Login.tsx` | public (redirects if authed) | `POST /v1/auth/login`, `GET /v1/me` (via `useAuth().login`) | complete |
| `*` | `pages/NotFound.tsx` | public | none | complete |

## Participant routes (participant artifact, public origin)

| Route | File | Auth | API calls used | Status |
| --- | --- | --- | --- | --- |
| `/dashboard` | `pages/participant/Dashboard.tsx` | participant | `GET /v1/levels`, `GET /v1/progress`, `GET /v1/team`, `GET /v1/team/score`, `GET /v1/state` (10/60 s adaptive), `GET /v1/leaderboard/{stage}` (version-keyed), `GET /v1/announcements?limit=50`, `GET /v1/time` (via useServerNow) | complete |
| `/level/:levelNo/run` | `pages/participant/LevelWorkspace.tsx` | participant + server gate | `GET /v1/levels/{n}/workspace`, `GET /v1/levels/{n}/draft`, `PUT /v1/levels/{n}/draft`, `POST /v1/levels/{n}/submit` (idempotency key), `GET /v1/repo/files/{path}`, `GET /v1/config`, `GET /v1/levels`, `GET /v1/progress`, `GET /v1/levels/{n}/content` (via FlagPanel context); lease stack via `useWorkspaceLease`: `GET /v1/workspaces`, `POST /v1/workspaces/lease`, `POST /v1/workspaces/{id}/lease/renew` | partial; submit ignores flush outcome (F-G-04), conflict dialog offers one state twice (F-F-07/F-G-02), editor editable while file fetch pending (F-G-01) |
| `/level/:levelNo/explain` | `pages/participant/LevelExplain.tsx` | participant | `GET /v1/levels/{n}/content`, `GET /v1/team`, `GET /v1/levels`, `GET /v1/progress`; repo lock: `POST /v1/team/repo-lock` (via RepoLockSection) | complete |
| `/level/:levelNo/rules` | `pages/participant/LevelRules.tsx` | participant | `GET /v1/levels/{n}/content`, `GET /v1/public/rules` | complete |
| `/level/:levelNo/guide` | `pages/participant/LevelGuide.tsx` | participant | `GET /v1/levels/{n}/content`, `GET /v1/team` | complete (empty states when no repo locked / no brief) |
| `/level/:levelNo/repo/:optionKey` | `pages/participant/LevelKnowMore.tsx` | participant | `GET /v1/levels/{n}/content` | complete |
| `/app` (index) | none (redirect) | participant | none | dead (by design; v1 → `/dashboard`, `App.tsx:128`) |
| `/app/workspace` | none (redirect) | participant | none | **dead route**; `App.tsx:129` redirects to `/dashboard`, stale CTA still links here (`Submissions.tsx:44`) |
| `/app/submissions` | `pages/participant/Submissions.tsx` | participant | `GET /v1/submissions` (15 s poll) | complete |
| `/app/submissions/:submissionId` | `pages/participant/SubmissionDetail.tsx` | participant | `GET /v1/submissions/{id}` (20 s poll), `POST /v1/submissions/{id}/dispute` (DisputeForm) | complete |
| `/app/results` | `pages/participant/Results.tsx` | participant | `GET /v1/state`, `GET /v1/results/{stageId}`, `GET /v1/team/score`, `GET /v1/submissions` (released only), `POST /v1/submissions/{id}/dispute` | complete (handles 409 RELEASE_BLOCKED as pending) |
| `/app/leaderboard` | `pages/participant/Leaderboard.tsx` | participant | `GET /v1/state`, `GET /v1/leaderboard/{stageId}` (version-keyed poll) | complete |
| `/app/account` | `pages/participant/Account.tsx` | participant | `GET /v1/me`, `GET /v1/me/sessions`, `DELETE /v1/me/sessions/{id}` | complete |
| (not routed) | `pages/participant/PreFlightCheck.tsx` default export | none | `GET /v1/state` (in default wrapper, :230-237) | **dead code**; only the named `PreFlightCheckCard` is imported (`Dashboard.tsx:33`) |

## Reviewer routes (staff artifact, admin origin)

| Route | File | Auth | API calls used | Status |
| --- | --- | --- | --- | --- |
| `/review` | `pages/review/Queue.tsx` | reviewer | `GET /v1/review/queue?cursor&limit` (8/15 s poll, keepPreviousData), `POST /v1/review/items/{id}/claim` | complete (contract verified vs `review.py:49`) |
| `/review/items/:itemId` | `pages/review/ItemDetail.tsx` | reviewer | `GET /v1/review/items/{id}`, `POST /v1/review/items/{id}/claim`, `POST /v1/review/items/{id}/decision` | complete (body matches `DecisionIn`/`RubricScores` exactly) |

## Admin routes (staff artifact, admin origin; all under `AdminShell`, `RequireRole(['organizer','admin'])` except the standalone login)

| Route | File | Data source | API calls used | Status |
| --- | --- | --- | --- | --- |
| `/admin/login` | `pages/admin/AdminLogin.tsx` (standalone) | platform | `POST /v1/auth/login` (role-checked client-side) | complete |
| `/admin/admins/reset` | removed (page `AdminPasswordReset.tsx` deleted, no route in `App.tsx`; `App.tsx:148` comments that resets have no self-service page) | n/a | none (admin-assisted `POST /v1/admin/users/{id}/password-reset` only) | removed |
| `/admin` (Overview) | `pages/admin/Overview.tsx` | platform (PR #104; was local store) | `GET /v1/admin/events` (via `useSelectedEvent`), `GET /v1/admin/events/{id}/live` (15 s), `GET /v1/admin/events/{id}/readiness`, `GET /v1/admin/events/{id}/incidents?status=new|under_review` (30 s, server-counted totals), `GET /v1/admin/audit?limit=12` (20 s), `GET /v1/admin/system/health` (10 s) | complete (PR #104 wired the console to the real API and purged the sample store; the health tile is no longer the only real one) |
| `/admin/participants` | `pages/admin/Participants.tsx` | platform | `GET /v1/admin/events`, `GET /v1/admin/events/{id}/teams`, `GET /v1/admin/events/{id}/participants?limit&cursor&team_id&email` (infinite), `POST /v1/auth/register`, `POST /v1/admin/events/{id}/participants`, `PATCH .../participants/{id}/team`, `DELETE .../participants/{id}`, `POST /v1/admin/users/{id}/password-reset`, `POST /v1/auth/step-up` (StepUpPanel) | complete |
| `/admin/evaluations` | `pages/admin/Evaluations.tsx` | platform | `GET /v1/admin/events`, `GET /v1/review/queue`, `GET /v1/admin/events/{id}/live` (via `useAdminLive`) | partial (now real APIs, the 2026-12-04 remediation; state coverage not re-audited in that amendment) |
| `/admin/scoreboard` | `pages/admin/Scoreboard.tsx` | platform | `GET /v1/leaderboard/{stageId}`, `GET /v1/admin/events/{id}/live` (15 s via `useAdminLive`), `GET /v1/admin/events/{id}/teams`, `POST /v1/admin/adjustments`, `POST /v1/admin/submissions/{id}/rescore` | partial (now real APIs, the 2026-12-04 remediation; state coverage not re-audited in that amendment) |
| `/admin/malpractice` | `pages/admin/Malpractice.tsx` | platform | `GET /v1/admin/events`, `GET /v1/admin/malpractice/event-types`, `GET /v1/admin/events/{id}/teams`, `GET /v1/admin/events/{id}/incidents`, `GET /v1/admin/incidents/{id}`, `POST /v1/admin/incidents/{id}/status|notes|warning|penalty`, `GET /v1/admin/audit?limit=100` | partial (now real APIs, the 2026-12-04 remediation; state coverage not re-audited in that amendment) |
| `/admin/infrastructure` | `pages/admin/Infrastructure.tsx` | platform (PR #104; was local store + real health) | `GET /v1/admin/system/health` (10 s), `GET /v1/admin/execution/health`, `GET /v1/admin/execution/toolchains`, `POST /v1/admin/integrity/scan`, `GET /v1/admin/events/{id}/live` | complete (PR #104; the demo charts/services/incidents banner is gone) |
| `/admin/event-config` | `pages/admin/Setup.tsx` (PR #104 replaced the `EventConfig.tsx` placeholder at this path; sidebar label "Setup". The pre-#104 inventories listed this page at `/admin/setup`, a path no router ever mounted) | platform | `GET /v1/admin/events`, `GET /v1/admin/events/{id}/live`, `GET /v1/admin/events/{id}/teams`, `GET /v1/admin/events/{id}/participants`, `GET /v1/admin/events/{id}/config/revisions`, `POST /v1/admin/events/{id}/stages`, `POST /v1/admin/events/{id}/teams`, `PUT /v1/admin/events/{id}/config`, `POST /v1/admin/events/{id}/time-adjustment`, `POST /v1/admin/events/{id}/levels/bootstrap`, `POST /v1/admin/adjustments`, `POST /v1/auth/step-up` | complete |
| `/admin/admins` | `pages/admin/AdminAccounts.tsx` (Staff Accounts directory, PR #104) | platform | `GET /v1/admin/users?role=staff&limit&offset` (infinite query, 30 s poll, load-more paging), `POST /v1/auth/register` (staff registration), `POST /v1/admin/users/{id}/password-reset`, `POST /v1/admin/sessions/{id}/revoke` | complete (PR #104; the pre-#104 placeholder rows — local-store accounts with a fake `POST /v1/auth/password/reset-request` — are obsolete) |
| `/admin/notifications` | `pages/admin/NotificationCentre.tsx` | platform (PR #104; was local store) | announcements tab: `GET /v1/announcements?limit` (staff view via `useStaffAnnouncements`, local read markers); audit tab: `GET /v1/admin/audit?limit=200&action` | complete (PR #104; was a placeholder) |
| `/admin/operations` | `pages/admin/Dashboard.tsx` (Organizer console) | platform | `GET /v1/admin/events`, `POST /v1/admin/events`, `POST /v1/admin/events/{id}/status`, `GET /v1/admin/events/{id}/live` (5 s), `POST /v1/admin/stages/{id}/control` (+extend), `POST /v1/admin/stages/{id}/release`, `POST /v1/admin/events/{id}/announcements` (audience persisted since AUD-008, unknown value rejected 422), `GET /v1/admin/events/{id}/readiness`, `POST .../readiness/{key}`, `GET /v1/admin/events/{id}/export/{kind}`, `GET /v1/admin/audit?limit&action`, `GET /v1/admin/audit/verify`, `GET /v1/admin/disputes?limit&offset`, `POST /v1/admin/disputes/{id}/resolve`, `GET /v1/admin/system/health`, `GET /v1/review/queue?limit=1` (workload), `GET /v1/ops/flags`, `POST /v1/admin/ops/flags/{name}`, `POST /v1/auth/step-up` | complete (announcement audience fixed in the 2026-12-04 remediation, AUD-008: backend `AnnouncementIn` persists the field, `admin.py:2605`; Dashboard sends it) |
| `/admin/challenges` | `pages/admin/Challenges.tsx` (Challenge Tools console; PR #104 also ships `ChallengesTabs.tsx`, a tabbed consolidation of challenge content + the ground-truth bug/flag pages for this console) | platform | `GET /v1/admin/events`, `GET /v1/admin/events/{id}/live`, `GET /v1/assignments`, `POST /v1/admin/events/{id}/challenges`, `POST /v1/admin/challenges/{id}/files`, `POST /v1/admin/challenges/{id}/publish`, `POST /v1/admin/challenges/{id}/ground-truth/test-results` (+ freeze, ground-truth bugs/flags) | complete (the merged staff artifact additionally routes the ground-truth pages standalone — see the next row) |
| `/admin/ground-truth-bugs`, `/admin/ground-truth-flags` | `pages/admin/GroundTruthBugs.tsx`, `pages/admin/GroundTruthFlags.tsx` (STAFF artifact, REM-002 Wave 4 routing: routed and nav'd only in `StaffApp.tsx` / `AdminShell.tsx`) | platform (staff) | `admin_gt` authoring API (`POST /v1/admin/challenges/{id}/ground-truth/bugs|flags`, step-up gated) | partial (deliberate backend-first surface). Lineage: deleted on main 2026-12-03 (round 3, nit 10) as unrouted orphans, re-added by PR #104 as Challenge Tools tabs (`ChallengesTabs.tsx`), and restored as dedicated staff-only routes by the REM-002 split — the merged tree carries both surfaces; the standalone staff-only routes are the live one |
| (page removed) | `pages/admin/ParticipantsTeams.tsx` | n/a | none | **deleted** (AUD-003, fixed in the 2026-12-04 remediation): the local-store placeholder was removed and `/admin/participants` routes the real roster page, see the note below |

Note on `/admin/participants`: fixed in the 2026-12-04 remediation (AUD-003). `App.tsx:164` binds `path="participants"` to `AdminParticipants` (`pages/admin/Participants.tsx`, imported at `App.tsx:30`), the fully real roster page (staff/participant registration, moves, removals, password resets against `/v1/admin/events/{id}/participants*` and `/v1/auth/register`). Post-split the binding lives in `StaffApp.tsx` (`path="participants"` inside the `AdminShell` route, guarded by `RequireRole(['organizer','admin'], loginPath='/admin/login')`). The local-store placeholder `pages/admin/ParticipantsTeams.tsx` is deleted (grep across `frontend/src` finds no reference), so the sidebar link "Participants" (`admin/AdminShell.tsx:26`) opens the working tool. (The legacy `chrome.tsx:132` NAV entry pointing at the same URL never mounts, since `ConsoleShell area="/admin"` is not used by any route in the merged `StaffApp.tsx`.)

## API path → backend route verification (all confirmed present)

Every `/v1/*` path referenced in `frontend/src` was grepped against `backend/app/routers/*.py` route decorators. All exist with matching methods: `auth/login|register|refresh|logout|step-up|me|me/sessions|me/acceptances` (`auth.py:65-648`), `levels|levels/{n}/gate|content|workspace|draft|submit` (`levels.py:291-1116`), `team|team/score|team/repo-lock|progress|repo/tree|repo/files|uploads` (`levels.py`), `submissions` + `submissions/{id}` + `dispute` (`submissions.py:123-519`), `review/queue|items/{id}|claim|decision` (`review.py`), `announcements` (`announcements.py:61`), `leaderboard/{stage}` + `results/{stage}` (`leaderboard.py:43,121`), `workspaces` + lease/renew/changes/document (`workspace.py`), `state|time|config` (`state.py`), `public/event|rules` (`public.py`), `admin/*` family (`admin.py`, `admin_levels.py`), `ops/flags` (`state.py`/admin router), `assignments` (`challenges.py:89`). The only contract mismatch found was the announcement `audience` field (see frontend-audit.md §4.1); it is fixed in the 2026-12-04 remediation (AUD-008): backend `AnnouncementIn` persists the audience and rejects unknown values with 422, and the admin Dashboard sends the field. `execution/challenges/{id}/commands`, `execution/practice` paths referenced from `CommandPanel` live in `execution.py` (not re-verified route-by-route; the panel is dev-only behind the runner flag).

Merge amendment (2026-12-05): the PR #104 console endpoints were added to the grep set and verified present — `GET /v1/admin/users` (`admin.py:3390`), `POST /v1/admin/sessions/{session_id}/revoke` (`admin.py:3583`), `POST /v1/admin/integrity/scan` (`admin.py:3280`), `POST /v1/admin/events/{id}/levels/bootstrap` (`admin_levels.py:239`), `GET /v1/admin/execution/health` and `GET /v1/admin/execution/toolchains` (`execution_admin.py:95,101`).
