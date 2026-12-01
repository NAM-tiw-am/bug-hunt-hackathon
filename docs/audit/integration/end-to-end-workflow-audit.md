# End-to-End Workflow Audit

Round: 2026-12-01, against `origin/main` @ `2d0da04`. Code-level trace: frontend call site ↔ backend route, both sides verified with file:line evidence. Runtime verification of the same journeys lives in the orchestrator's Phase 5 local run (see `local-readiness/` and `verification-status.md`).

Legend: ✅ works (contract matches, logic implemented) · ⚠️ partial · ❌ broken/no-op · 🔍 unverified (needs runtime).

## (a) Staff setup: event → stages → levels → challenge → GT

| Step | Path | Status | Evidence |
| --- | --- | --- | --- |
| Create event/stages | `POST /v1/admin/events`, `POST /v1/admin/events/{id}/stages` | ✅ | `Setup.tsx:155` → `admin.py:552` |
| Challenge upload/freeze/publish | `/v1/admin/challenges/...` | ✅ | `Challenges.tsx:95–156` → `admin.py:1480–1634` |
| GT bugs + flags | `/v1/admin/challenges/{id}/gt/...` | ✅ | `GroundTruthFlags.tsx:97–162` → `admin.py:1845–1954`; payloads match `FlagIn`/`FlagPatchIn` (code optional on PATCH) |
| **Four-level bootstrap** | `POST /admin/events/{event_id}/levels/bootstrap`, `.../repo-options`, `/admin/teams/{team_id}/repo-lock`, `POST /admin/jobs/auto-submit`, `GET .../progress` | ❌ **zero frontend callers** | `admin_levels.py:40,133,235`; staff create stages only via the generic endpoint. The four-level event cannot be bootstrapped from the admin UI. |

## (b) Participant onboarding

| Step | Path | Status | Evidence |
| --- | --- | --- | --- |
| Register | `POST /v1/admin/events/{event_id}/participants` (admin-provisioned) + `POST /v1/auth/register` (admin-only + step-up) | ✅ | `Participants.tsx:196` → `admin.py:1040`; `auth.py:249`; FE gates with `isAdmin && elevated` |
| Login / me / rules-accept | `POST /v1/auth/login`, `GET /v1/me`, `POST /v1/auth/rules/accept` | ✅ | `auth.tsx:59,144,160,175` → `auth.py:523,65,438,648`; FE sends `{}` matching `AcceptIn{version?}` |
| Team join | `POST /v1/workspaces/{team_ref}/join` | ⚠️ **zero frontend callers** | `workspace.py:466` — backend-only path |
| Repo lock | `POST /v1/team/repo-lock` | ✅ | `RepoLockSection.tsx:70` → `levels.py:573`; `{option, confirm:true}` + `Idempotency-Key` ≥ 8 chars matches `RepoLockIn`, lead-only check enforced |
| Level gate | `POST /v1/levels/{n}/gate` | ✅ | `GateButton.tsx:27` |

## (c) Participant workspace

| Step | Path | Status | Evidence |
| --- | --- | --- | --- |
| Workspace fetch | `GET /v1/levels/{n}/workspace` | ✅ | `LevelWorkspace.tsx:84` |
| Repo file read | `GET /v1/repo/...` | ✅ | `LevelWorkspace.tsx:351,549` |
| Autosave | `PATCH /v1/workspaces/{id}/changes` + `X-Workspace-Lease` | ✅ | `useWorkspaceSync.ts:189` |
| Lease issue/renew | `/v1/workspaces/{id}/lease` | ✅ | `useWorkspaceLease.ts:22–24` |
| Artifact upload | `POST /v1/uploads?level=N` (FormData) | ✅ | `UploadDialog.tsx:120` |
| Submit | `POST /v1/levels/{n}/submit` | ✅ | `LevelWorkspace.tsx:415`; body `{flags, confirm_empty, artifact_id, compute_diff}` matches `LevelSubmitIn` (`levels.py:271`) |

## (d/e) Evaluation → publication

| Step | Path | Status | Evidence |
| --- | --- | --- | --- |
| Review queue/claim/decide | `/v1/review/*` | ✅ | `Queue.tsx:35,71`, `ItemDetail.tsx:48–71` → `review.py:49,138,207,288` |
| Team score/results | `GET /v1/levels/{n}/team-score`, results | ✅ | `Results.tsx:34,55`, `api-levels.ts:312` → `levels.py:727` |
| Stage control + release barrier | `POST /v1/admin/stages/{id}/...` | ✅ | `Dashboard.tsx:242–278` → `admin.py:650,781`; barrier = open review items / disputes / audit chain via `_finalize_preflight` |
| Leaderboard | `GET /v1/leaderboard` | ✅ | `Leaderboard.tsx:28` → `leaderboard.py:43,121` |

## (f) Disputes / adjustments / rescore

| Step | Path | Status | Evidence |
| --- | --- | --- | --- |
| Dispute create/resolve | `POST /v1/submissions/{id}/dispute`, `/v1/admin/disputes` + `/resolve` | ✅ | `DisputeForm.tsx:39`, `Dashboard.tsx:689,709` |
| **Adjustments** | `POST /v1/admin/adjustments` (`admin.py:2905`) | ❌ **zero frontend callers** | rendered only by mock `Scoreboard.tsx` |
| **Rescore** | `POST /v1/admin/submissions/{id}/rescore` (`admin.py:2162`) | ❌ **zero frontend callers** | — |

## (g) Announcements

| Step | Path | Status | Evidence |
| --- | --- | --- | --- |
| Create | `POST /v1/admin/events/{id}/announcements` | ⚠️ **`audience` silently dropped** | FE sends `{severity, body, audience}` (`Dashboard.tsx:300,473–479`); `AnnouncementIn` accepts only `severity`+`body` (`admin.py:2226–2228`); every announcement stores `audience='all'` |
| Read + filter | `GET /v1/announcements` | ✅ | `announcements.py:61,70` — but the read side filters on a field the write side can never set, so targeting is inert end-to-end |

## (h) Malpractice → penalty

| Step | Path | Status | Evidence |
| --- | --- | --- | --- |
| Flag incident / list / status / notes / warning / penalty | `/v1/malpractice/events`, `/v1/admin/events/{id}/incidents`, `PATCH /admin/incidents/{id}/...` | ❌ **zero frontend callers** | `admin_malpractice.py:121–496`; penalty writes a ledger entry via `add_ledger_entry` with reason code `MALPRACTICE` — fully implemented backend, mock-only frontend (`Malpractice.tsx` reads `useAdmin` mock store) |

## Cross-cutting runtime concerns

1. 🔍 `GET /v1/config` filters `st.kind <> 'level'` (`state.py:136`) — on a pure four-level event the query returns no row; `LevelWorkspace.tsx:95` expects `{runner_enabled}` from it. Needs runtime confirmation (Phase 5).
2. `scripts/e2e_journey.py` covers the **legacy** flow (stage lifecycle, `/v1/submissions` bug_report/ctf_flag, review, results) and has **zero** references to repo-lock/levels/workspaces/uploads/execution. `POST /v1/submissions` itself has zero frontend callers — the frontend's real submit path `POST /v1/levels/{n}/submit` is never e2e-tested. (TODO.md audit Bug 7 confirms; still open.)
