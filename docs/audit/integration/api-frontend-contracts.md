# API ↔ Frontend Contract Matrix

Round: 2026-12-01, `origin/main` @ `2d0da04`. Every frontend-referenced endpoint, with the backend route and a contract verdict. Verdicts: **match** (path, method, payload/fields, auth role all agree) · **mismatch** (contract disagrees) · **backend-missing** · **frontend-unused** (backend endpoint with zero frontend callers — full list in `missing-integrations.md`).

## Participant console

| Frontend call | Site | Backend route | Verdict |
| --- | --- | --- | --- |
| `POST /v1/auth/login` | `auth.tsx:59` | `auth.py:523` | match |
| `GET /v1/me` | `auth.tsx:144` | `auth.py:65` | match |
| `POST /v1/auth/refresh` / logout / step-up | `auth.tsx` | `auth.py:438`+ | match |
| `POST /v1/auth/rules/accept` | `auth.tsx:175` | `auth.py:648` | match (FE `{}` ↔ `AcceptIn{version?}`) |
| `GET /v1/announcements` | announcements page | `announcements.py:61` | match |
| `GET /v1/levels` + `GET /v1/levels/{n}` family | `api-levels.ts` | `levels.py` | match |
| `POST /v1/levels/{n}/gate` | `GateButton.tsx:27` | `levels.py` | match |
| `POST /v1/team/repo-lock` | `RepoLockSection.tsx:70` | `levels.py:573` | match (`RepoLockIn`, lead-only, Idempotency-Key) |
| `GET /v1/levels/{n}/workspace` | `LevelWorkspace.tsx:84` | `workspace.py` | match |
| `PATCH /v1/workspaces/{id}/changes` (+ lease header) | `useWorkspaceSync.ts:189` | `workspace.py` | match |
| lease issue/renew | `useWorkspaceLease.ts:22–24` | `workspace.py` | match |
| `POST /v1/uploads?level=N` | `UploadDialog.tsx:120` | `levels.py` | match |
| `POST /v1/levels/{n}/submit` | `LevelWorkspace.tsx:415` | `levels.py:1116` | match (`LevelSubmitIn`) |
| `GET /v1/levels/{n}/team-score` | `api-levels.ts:312` | `levels.py:727` | match |
| `GET /v1/results` / `GET /v1/leaderboard` | `Results.tsx:34`, `Leaderboard.tsx:28` | `leaderboard.py:43,121` | match |
| `GET /v1/submissions` | `Submissions.tsx:13` | `submissions.py` | match |
| `POST /v1/submissions/{id}/dispute` | `DisputeForm.tsx:39` | `submissions.py` | match |
| `GET /v1/config` | `LevelWorkspace.tsx:95` | `state.py:136` | 🔍 suspect (stage-kind filter returns no row on level-only events; runtime check pending) |
| `GET /v1/state` | session bootstrap | `state.py:84` | same suspect as above (legacy round surface) |

## Reviewer console

| Frontend call | Site | Backend route | Verdict |
| --- | --- | --- | --- |
| `GET /v1/review/queue` | `Queue.tsx:35` | `review.py:49` | match |
| claim / decide | `Queue.tsx:71`, `ItemDetail.tsx:48–71` | `review.py:138,207,288` | match |

## Admin console (real pages)

| Frontend call | Site | Backend route | Verdict |
| --- | --- | --- | --- |
| events/stages CRUD | `Setup.tsx:155` | `admin.py:552`+ | match |
| stage seal/arm/start/end/release | `Dashboard.tsx:242–278` | `admin.py:650,781` | match |
| challenge upload/freeze/publish | `Challenges.tsx:95–156` | `admin.py:1480–1634` | match |
| GT bugs/flags | `GroundTruthFlags.tsx` (page deleted 2026-12-03, round 3 nit 10 - was unrouted) | `admin.py:1845–1954` | removed (page; backend contract unchanged) |
| participants create/move/reset | `Participants.tsx:196`+ | `admin.py:1040`+ | match |
| announcements create | `Dashboard.tsx:300` | `admin.py:2226` | **mismatch — `audience` dropped** |
| disputes list/resolve | `Dashboard.tsx:689,709` | `admin.py` | match |
| test-results record | Dashboard evaluation panel | `admin.py:2087` | match (but only `bug_report`/`level_report` kinds accepted — see backend audit finding 1) |

## Mock-driven admin pages (no real API calls at all)

`Malpractice.tsx`, `Scoreboard.tsx`, `Evaluations.tsx`, `ParticipantsTeams.tsx`, `NotificationCentre.tsx`, `AdminAccounts.tsx`, `EventConfig.tsx`, plus the password-reset twin `AdminPasswordReset.tsx` — all read `useAdmin` (`admin/store.tsx`) seeded from `admin/data.ts` (zero `api()` calls in that file). See `missing-integrations.md` and `cleanup/` reports.

## Sampled cross-check total

7 endpoint families cross-checked field-by-field this round: 6 exact matches, 1 mismatch (`audience`), consistent with the frontend agent's independent 7-check sample — the real API surface is coherent; the integration debt is concentrated in the mock admin twin and the four-level bootstrap family.
