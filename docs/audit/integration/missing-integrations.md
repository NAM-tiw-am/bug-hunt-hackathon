# Missing Integrations

Round: 2026-12-01, `origin/main` @ `2d0da04`. Two directions: backend endpoints with zero frontend callers, and frontend features whose backend either does not exist or ignores what the frontend sends.

## A. Backend endpoints with zero frontend callers

### Four-level bootstrap family — the event cannot be set up from the UI
- `POST /admin/events/{event_id}/levels/bootstrap` — `admin_levels.py:235`
- `POST /admin/events/{event_id}/repo-options` — `admin_levels.py:133`
- `POST /admin/teams/{team_id}/repo-lock` — `admin_levels.py:40`
- `POST /admin/jobs/auto-submit` — `admin_levels.py`/`admin.py`
- `GET /admin/events/{event_id}/progress` — `admin_levels.py`

Impact: journey (a) dead-ends; a fresh event cannot gain the level stages/pointer from the admin console. The seed script is the only working path today. Fix: wire buttons on the real admin Dashboard (the endpoints are implemented and tested backend-side).

### Disputes/adjustments/rescore operational trio
- `POST /v1/admin/adjustments` — `admin.py:2905` (post-publication ledger correction)
- `POST /v1/admin/submissions/{id}/rescore` — `admin.py:2162` (REM-007)
- Impact: the mock `Scoreboard.tsx` shows fake totals while the real correction tools exist only via API/e2e. Dispute resolve is the only wired member of the trio.

### Malpractice suite — whole router unused by UI
- `POST /v1/malpractice/events`, `GET /v1/admin/events/{event_id}/incidents`, `PATCH /admin/incidents/{id}/status|notes|warning|penalty` — `admin_malpractice.py:121–496`. Penalty writes a ledger entry (reason `MALPRACTICE`) via `add_ledger_entry`; backend fully implemented. `Malpractice.tsx` is a localStorage mock.

### Participant-side legacy/optional
- `POST /v1/workspaces/{team_ref}/join` (`workspace.py:466`) — zero FE callers.
- `POST /v1/submissions` legacy endpoint (`submissions.py`) — e2e-only; the frontend's real submit path is `/v1/levels/{n}/submit`.
- `GET/PUT /v1/drafts/{challenge_id}` — zero FE callers (superseded by workspace revisions).
- `POST /v1/levels/{n}/tests/run` + `GET /v1/runs/{run_id}` — zero FE callers (runner is 503-by-design).

### Workspace/execution power tools
- `workspace.py`: `POST /workspaces/{id}/submit`, `GET .../revisions/current`, `GET .../revisions`, `POST .../resolve-conflict` — zero FE callers (frontend uses the levels-facing equivalents).
- `execution.py`: `official-run-signature`, `execution/jobs/{id}/cancel`, all `/admin/execution/*` — v3.6 control plane with zero frontend callers (documented as v3.6 architecture; deliberate backend-only for now).
- `admin.py`: `POST /admin/jobs/{job_id}/requeue`, `POST /admin/integrity/scan` — no UI.
- `main.py`: `/readyz` — never used by run_dev.sh (which checks only `/health`; see local-readiness findings).

## B. Frontend features whose backend ignores them

1. **Announcement `audience` targeting is a silent no-op.** `Dashboard.tsx:300,473–479` sends `audience` (all/participants/staff selector); `AnnouncementIn` (`admin.py:2226–2228`) accepts only `severity`+`body`; Pydantic drops the extra key. Read side filters on `audience` (`announcements.py:70`) — on a field the write side can never set. Fix: add `audience` to `AnnouncementIn` (validated enum) or remove the selector.
2. **`GET /v1/config`/`GET /v1/state` level-kind filter** (`state.py:84,136`): suspected breakage of `runner_enabled` on pure level events (`LevelWorkspace.tsx:95` expects the flag). Runtime verification pending (Phase 5).

## C. Frontend features with no backend at all

1. **Admin password-reset twin.** `AdminPasswordReset.tsx:26` + `admin/store.tsx:348–360` validate a token minted in localStorage and declare success; no backend endpoint exists or is called. `AdminLogin.tsx:59` links admins into it. This is the only fabricated "backend" in the app — everything else mock-driven at least has a real endpoint behind it.
2. **Fake admin data.** `admin/data.ts` seeds fake teams ("Segfault Saints" etc.) into `localStorage['bhctf.admin.workspace.v1']` for 8 admin pages. Real endpoints exist for most of those surfaces (see A) — the mock twin shadows real, tested functionality.

## Priority

1. P0 — remove/replace the localStorage password-reset twin (real security UX hazard: an admin who "resets" a password there has reset nothing).
2. P0 — wire the four-level bootstrap family or block those event setups from the UI until wired.
3. P1 — wire adjustments/rescore/malpractice (already implemented backend-side), or hide the mock pages on event day.
4. P2 — announcement `audience` field; `/v1/config` level-kind filter.
5. P3 — the unused legacy surfaces (`POST /v1/submissions`, drafts, workspace submit-by-id) are test/e2e tools; document rather than remove.
