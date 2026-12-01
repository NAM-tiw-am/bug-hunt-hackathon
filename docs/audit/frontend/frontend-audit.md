# Frontend Audit — Routes, Pages, Completeness

Round: 2026-12-01. Scope: `frontend/src` at `origin/main` lineage (HEAD `0342434`, which adds only the audit scaffold on top of `2d0da04`; the frontend tree is identical between the two). Stack: React 19 + Vite + TypeScript + Tailwind 4 (CSS-heavy, Tailwind used minimally) + react-router-dom v7 + @tanstack/react-query v5 + CodeMirror 6. All 38 `pages/*.tsx` files, `lib/` (api.ts, auth.tsx, persistence.ts, api-levels.ts, event-session.ts, guards.ts, workspace-api.ts, types.ts, format.ts, diff.ts), `components/` (chrome, event, lock, workspace + editor), `admin/` (store, data, shell) and `ui/` (components.tsx, icons.tsx) were read in full.

Classification key:
- **complete** — wired to real backend endpoints with loading/error/empty states.
- **partial** — works, but parts are stubbed, mismatched, or fall back to local/demo data.
- **placeholder** — UI present but backed only by the local seeded admin store, no platform API.
- **dead route** — registered URL that redirects away or a page nothing routes to.

## 1. Router architecture (App.tsx)

`frontend/src/App.tsx` defines one `BrowserRouter` tree (`main.tsx:34`) with:
- Public layout routes (`App.tsx:68-74`): `/`, `/event`, `/rules`, `/privacy`, `/terms`.
- `/login` standalone (`App.tsx:76`).
- Participant: `/dashboard` (`:80`), `/level/:levelNo/run` (`:92`), level sub-routes `explain|rules|guide|repo/:optionKey` under `/level/:levelNo` (`:104-117`), and legacy `/app/*` v1 routes (`:122-139`) where `index` and `workspace` both `<Navigate to="/dashboard">` (`App.tsx:128-129`) — dead v1 URLs kept as redirects.
- Reviewer console `/review` + `/review/items/:itemId` (`:142-154`).
- Admin: `/admin/login` (`:157`), `/admin/admins/reset` (`:160`), and `/admin/*` under `AdminShell` with `RequireRole(['organizer','admin'], devPreview)` (`:163-184`) — 11 child routes.

Auth guard `RequireRole` (`components/chrome.tsx:184`) waits for session restore, redirects anon users to `/login` with a `from` state, and renders an "Access denied" panel for the wrong role. Route-level guards for levels are UX-only (`lib/guards.ts:1-7`), with the backend re-checking — confirmed by the workspace fetch and gate errors handled in `LevelWorkspace.tsx:573-713`.

## 2. Page inventory summary (38 pages)

**Public — complete (7):** Landing (595 lines, live `/v1/time` + `/v1/public/event` polling, `Landing.tsx:157-237`), EventDetails (fully server-rendered from `/v1/public/event` + `/v1/public/rules`, `EventDetails.tsx:58-78`), Rules (`Rules.tsx:8-12`), Privacy/Terms (static text, intended), Login (`Login.tsx:24-96`), NotFound.

**Participant — complete (10):** Dashboard (progress/levels/team/points/leaderboard/state + PreFlightCheck + announcements), LevelWorkspace (907 lines; workspace, drafts, outbox, lease, submit), LevelExplain, LevelRules, LevelGuide, LevelKnowMore, Submissions, SubmissionDetail, Results, Leaderboard, Account. All data comes from `lib/api-levels.ts`/`lib/api.ts`; every query has loading/error/empty branches (see per-page table in `route-and-page-inventory.md`).

**Participant — dead code (1):** `pages/participant/PreFlightCheck.tsx` default export (the standalone wrapper, lines 230-237) is never routed or imported; only `PreFlightCheckCard` is used (`Dashboard.tsx:33`). Dead export.

**Review — complete (2):** Queue (cursor pagination, claim flow), ItemDetail (claim + decision + rubric). Both match backend contracts (see §5).

**Admin — mixed (17 files, 18 pages):**
- Real-API, complete: `Operations` (Dashboard.tsx, 1013 lines; events/lifecycle/live-ops/readiness/exports/audit/disputes/health/kill-switches all against `/v1/admin/*`), Participants (register staff/participant, move, remove, reset; `/v1/auth/register` + `/v1/admin/events/{id}/participants*`) — **but see §4.5: Participants.tsx is not actually routed**, Challenges, Setup, GroundTruthBugs, GroundTruthFlags, AdminLogin, AdminPasswordReset-flow shell.
- **Placeholder (local seeded store only, 8):** Overview, ParticipantsTeams, Evaluations, Scoreboard, Malpractice, Infrastructure (partly), EventConfig, AdminAccounts, NotificationCentre. These render `useAdmin()` state from `admin/store.tsx` seeded by `admin/data.ts` (fake teams "Segfault Saints"…, `data.ts:15-28`) persisted to `localStorage['bhctf.admin.workspace.v1']` (`store.tsx:27,121-143`). Each carries a "Sample local store" disclaimer (e.g. `Overview.tsx:160-163`, `ParticipantsTeams.tsx:83`, `Scoreboard.tsx:36`, `Malpractice.tsx:44`).
- **AdminPasswordReset is a fake flow:** it "resets" against the local store's admin list and a locally generated token (`AdminPasswordReset.tsx:26`, `store.tsx:348-360`), while the real platform has no password-reset endpoint (the admin router exposes only `/admin/users/{id}/password-reset`, an admin-assisted reset, `backend/app/routers/admin.py:1300`). The page's own copy admits "This preview reset runs on the local admin store" (`AdminPasswordReset.tsx:39`), and AdminLogin links to it as if it were real (`AdminLogin.tsx:59`).

## 3. Dead routes

| Route | Evidence | Note |
| --- | --- | --- |
| `/app` (index) | `App.tsx:128` → Navigate `/dashboard` | Intentional v1 redirect; fine. |
| `/app/workspace` | `App.tsx:129` → Navigate `/dashboard` | TODO F-G-17 verified still-present: dead-end redirect; but `Submissions.tsx:44` empty-state CTA still links to `/app/workspace` ("Open workspace"), sending users into the redirect instead of `/dashboard` or `/level/n/run`. Misleading link + dead route pair. |
| `PreFlightCheck` default page export | `pages/participant/PreFlightCheck.tsx:230` | Never routed or imported; dead code. |

No other dead routes: every registered path renders a real component; `*` → NotFound.

## 4. UI exists but backend calls missing or mismatched

1. **Announcement audience selector is inert.** `Dashboard.tsx (admin) :475-479` renders an audience `<select>` (all/participants/staff) and posts `audience` in the body (`:302`), but `AnnouncementIn` (`backend/app/routers/admin.py:2226-2229`) accepts only `severity` and `body` — the field is silently dropped. The page's own comment at `Dashboard.tsx:297-299` acknowledges this ("this selector is inert until the write side accepts it"). Read-side audience filtering does exist (`backend/app/routers/announcements.py:70`), so the UI over-promises targeting. **Verified against backend.**
2. **`fetchRepoTree` has no caller.** Exported at `lib/api-levels.ts:332-335` (GET `/v1/repo/tree`), zero usages in pages/components; the workspace uses the `files` array from `/v1/levels/{n}/workspace` instead. Dead API-client export; the backend route itself (`backend/app/routers/levels.py:915`) is exercised only via `RepoTreeResponse` typing.
3. **`['team-score']` invalidation key mismatch (review-added TODO item, verified still present).** `LevelWorkspace.tsx:315` and `:423` invalidate `['team-score']`, but the points query key is `['team-points']` (`lib/event-session.ts:134`). Post-submit and outbox-drain points refresh is dead until the 5 s poll picks it up. Confirmed: no `['team-score']` query exists anywhere.
4. **`clearAllForUser` has zero callers** (TODO F-F-08 verified): `lib/persistence.ts:170` defines it "for explicit sign-out"; no page calls it, and logout (`lib/auth.tsx:158-167`) also never calls `queryClient.clear()`, so react-query caches (submissions, leaderboards) survive a sign-out/sign-in as a different user until refetch.
5. **The real Participants page is unreachable; the router mounts the placeholder twin.** `App.tsx:31,174` imports and routes `AdminParticipantsTeams` (the local-store placeholder from `pages/admin/ParticipantsTeams.tsx`) at `/admin/participants`. The complete real page `pages/admin/Participants.tsx` — staff/participant registration, team moves, removals, password resets, all against live endpoints — has **zero importers anywhere in `frontend/src`** (verified by grep; only `chrome.tsx:132`'s never-mounted legacy NAV points at the URL). So the sidebar link "Participants & Teams" (`admin/AdminShell.tsx:22`) opens the sample store, and the working roster tool is dead code as shipped. **This is the single largest wiring defect found.**

## 5. API contract cross-checks (frontend call ↔ backend route)

Checked against `backend/app/routers/*.py` at the same commit:

1. **POST `/v1/review/items/{id}/decision`** — `review/ItemDetail.tsx:71-84` sends `{decision, rubric{functionality,root_cause,code_quality,testing,evidence}, notes}`. Backend `review.py:279-285` (`DecisionIn` + `RubricScores` `ge=0 le=1`) matches exactly: decision enum values identical to `lib/types.ts DECISIONS`, five rubric keys identical, `notes` optional max 2000 (frontend `maxLength={2000}`, `ItemDetail.tsx:282`). **Match.**
2. **GET `/v1/announcements` / participant card** — `lib/event-session.ts:147` expects `{announcements}`; `announcements.py:61` returns that shape with `id/severity/body/created_at` (+`audience`), which `types.ts Announcement` and `Dashboard.tsx AnnouncementsCard` consume. **Match** (frontend ignores `audience`, harmless).
3. **GET `/v1/team/score`** — `api-levels.ts:240-248` declares `team_id, levels[], total, points, released, released_total`; `levels.py:832-840` returns exactly those keys. **Match.**
4. **GET `/v1/state`** — `types.ts` `StateResponse` (server_time, round{...ends_at_effective...}, rules_version, announcements_version, leaderboard_version, leaderboard_visibility) matches `state.py:107-124`. **Match.** (Note: `/v1/state` in Results/Leaderboard uses `round.id` of a *non-level* stage — `state.py:78` selects `kind <> 'level'` — then feeds it to `/v1/results/{stage_id}`/`/v1/leaderboard/{stage_id}`, which do accept any stage id; consistent but subtle.)
5. **POST `/v1/auth/login`** — `Login.tsx` `minLength={12}` on password matches `auth.py:61` `min_length=12`; generic error surface matches the single `AUTH_INVALID_CREDENTIALS` envelope. **Match.**
6. **GET `/v1/levels/{n}/workspace`** — `api-levels.ts WorkspaceResponse` matches `levels.py:468-490` keys (`level_no, stage_id, editable, repo_option, challenge_id, files, draft, ends_at_effective, grace_seconds, limits`); frontend's optional `workspace_id/revision/state_hash/lease/allowed_commands` are correctly documented as legacy-fallback absent from the levels router (`api-levels.ts:114-131`) — the page instead sources them from `/v1/workspaces` + `/lease` (`workspace.py:110,144`). **Match by design.**
7. **POST `/v1/admin/events/{id}/announcements`** — **Mismatch on `audience`** (see §4.1): frontend sends a field the Pydantic model rejects/drops (extra fields are ignored by default, so the request succeeds but targeting silently does not happen).

## 6. TODO.md Block F/G verification (sample of 5)

| TODO item | Claim | Verdict at HEAD | Evidence |
| --- | --- | --- | --- |
| F-G-17 `/app/workspace` dead-end redirect | still present | **Still present** | `App.tsx:129` `<Navigate to="/dashboard" replace>`; plus stale CTA `Submissions.tsx:44` linking there. |
| Review-added `['team-score']` key mismatch | still present | **Still present** | `LevelWorkspace.tsx:315,423` vs `event-session.ts:134` `['team-points']`. |
| F-F-08 `queryClient.clear` never called on logout; `clearAllForUser` zero callers | still present | **Still present** | grep across `frontend/src` finds zero calls; logout in `auth.tsx:158-167` does not touch the query cache or IndexedDB. |
| F-F-07/F-G-02 conflict dialog wires both buttons to one state object | still present | **Still present** | `LevelWorkspace.tsx:264` `setConflict({local: outcome.state, serverState: outcome.state})` — both `conflict.local` and `conflict.serverState` are the same object, so the "Use this browser's draft" vs "Use the server draft" buttons (`:689-690`) hydrate identical content; the loser's state is not offered. |
| F-G-04 submit does not check flush/save outcome | still present | **Still present** | `LevelWorkspace.tsx:414` `await flushNow()` result is discarded; `flushServerSave` failures only set a chip (`:198`), and `doSubmit` proceeds to submit regardless of save failure. |

Additional Block F/G spot-checks (beyond the required 5): F-F-01 confirmed (refresh failure collapses to anon with no retry surface — `api.ts:147-152` returns false, `auth.tsx:68-71` sets anon; no "couldn't restore session, retry" UI); F-F-03/F-G-03 partial confirmed (workspace uses `ends_at_effective`, but `Warnings.tsx:67-68` and `ProgressBar.tsx:100` still compare raw `ends_at`); F-G-01 confirmed (editor `readOnly` only for conflict/frozen, `WorkspaceEditor.tsx:196`; keystrokes during a pending/failed file fetch are accepted); F-G-06/07 confirmed (deadline modal `Warnings.tsx:133-143` has no poll-failure/retry state and its copy asserts auto-submission that no client path confirms; the copy is intended, per the file header). F-B-09's "silent truncation" half is *not* what the code does anymore: the backend now rejects over-limit flag lists with `SUBMISSION_CAP_REACHED` (`levels.py:1240-1242`) and the FlagPanel blocks adding past `maxFlags` (`FlagPanel.tsx:104`) — that part reads as fixed; the deadline-writable-draft half is a backend item outside this audit's scope.

## 7. Overall assessment

The participant and reviewer consoles are production-grade: server-authoritative state, idempotent submits with an offline outbox, ETag-aware polling, conflict reconciliation, skip links, aria labeling, and consistent status/tone mapping (`ui/components.tsx:39-79`). The admin area is the weak half: 9 of 18 admin surfaces are localStorage sample-store placeholders presented in the same sidebar as real pages, one fake password-reset flow, one inert audience selector, and a duplicate participants tool. Route hygiene issues are small but real (dead PreFlightCheck export, stale `/app/workspace` CTA, invalidation-key typo).
