# Removal and Cleanup Candidates — Frontend

Round: 2026-12-01. Read-only audit; **nothing was deleted by this audit.** Every candidate is classified: **remove** (dead weight, safe to delete after the checks stated), **replace with real content** (UI should stay but must be backed by the platform API), **implement properly** (feature is half-built; finish or drop), **keep as dev-only** (legitimate behind a flag/localStorage preview), or **human decision** (owner call: demo value vs shipping risk before the event).

## A. Dead code — remove

| Candidate | Evidence | Why safe | Classification |
| --- | --- | --- | --- |
| `pages/admin/Participants.tsx` (532 lines) **if** the decision is to keep the placeholder twin | No importer anywhere in `frontend/src` (grep for `pages/admin/Participants` import: zero hits; only `chrome.tsx:132` legacy NAV references the URL). `App.tsx:31,174` routes `ParticipantsTeams.tsx` instead. | It is unreachable as shipped. **However it is the *good* page — see §C first row; deleting the wrong twin is the actual fix.** | **human decision** (delete placeholder + route this page, or delete this page) |
| `pages/participant/PreFlightCheck.tsx` default export (lines 226-237) | Only `PreFlightCheckCard` is imported (`Dashboard.tsx:33`); the default wrapper (its own `/v1/state` query) is never routed. | Zero references; named export keeps working. | **remove** |
| `lib/api-levels.ts fetchRepoTree` + `RepoTreeResponse` (lines 250-254, 332-335) | Zero callers (workspace uses `files` from `/v1/levels/{n}/workspace`). Backend route `/v1/repo/tree` exists (`backend/app/routers/levels.py:915`) but nothing in the SPA calls it. | Dead client export; keep only if a future file-browser plans to use it. | **remove** (or implement properly if the tree UI is wanted) |
| `ui/components.tsx Skeleton` (line 283) and `ErrorState` (line 306) | Zero usages across pages/components/admin (grep counts 0); every page uses `LoadingShell`/`ErrorBanner` instead. | Unused exports; they are reasonable building blocks, so an alternative is keeping them for future use. | **human decision** (remove for size hygiene, or keep as library) |
| `components/chrome.tsx OfflineBanner` (lines 264-282) | Zero usages; offline UX is handled per-page in the workspace instead. | Dead component; either delete or wire it into `ConsoleShell` for the missing offline state (ux-and-interaction-issues.md §6.2). | **human decision** |
| `ui/icons.tsx` unused icons: `ExportIcon`, `LinkIcon`, `ReceiptIcon`, `UserIcon` (0 page/component usages each) | Grep counts: Export 0, Link 0, Receipt 0, User 0 (others used 1-2 files). | Dead exports. | **remove** |
| `components/chrome.tsx` admin NAV block (lines 128-136) | `ConsoleShell area="/admin"` is never used by any route in `App.tsx` (admin uses `AdminShell`), so this NAV entry list is unreachable dead config, and it points at `/admin/setup`, `/admin/ground-truth-*` labels that no longer match the shell's naming. | Unreachable as long as admin routes stay under `AdminShell`. | **remove** (verify no other `area="/admin"` consumer first) |
| `['team-score']` invalidation keys | `LevelWorkspace.tsx:315,423` invalidate `['team-score']`; the real key is `['team-points']` (`event-session.ts:134`). | Not removal — one-word fix; listed here because it is cleanup of dead code paths (the invalidation is a no-op today). | **implement properly** (fix the key) |

## B. Filler / sample content — replace with real content, hide behind dev-only, or remove

| Candidate | Evidence | Today's behavior | Classification |
| --- | --- | --- | --- |
| `admin/data.ts` seed (425 lines: 12 fake teams, ~60 fake participants, fake rounds/incidents/services/metrics) + `admin/store.tsx` (386-line localStorage CRUD) | Every admin placeholder page reads this; persisted at `bhctf.admin.workspace.v1` (`store.tsx:27`). Sidebar presents these pages next to real ones with only small-print disclaimers (`Overview.tsx:160-163`, `ParticipantsTeams.tsx:83`, `Scoreboard.tsx:36`, `Malpractice.tsx:44`, `EventConfig.tsx:22`, `AdminAccounts.tsx:37`). | An organizer can "register participants" that only exist in localStorage. | **replace with real content** for ParticipantsTeams (real page already exists — route it), Scoreboard, Malpractice, Evaluations, AdminAccounts, NotificationCentre; or **human decision** to keep as clickable spec-preview but move behind `?preview=admin` (the `devPreview` mechanism already exists in `RequireRole`, `chrome.tsx:196-213`) and out of the production sidebar |
| `/admin/admins/reset` fake reset flow (`pages/admin/AdminPasswordReset.tsx`, routed at `App.tsx:160`, linked from `AdminLogin.tsx:59`) | Validates a token minted in localStorage (`store.tsx:348-360`); backend has no self-service reset (admin-assisted only, `admin.py:1300`). | Tells forgetful admins "Password reset complete" while the real password is unchanged. | **remove** (or **implement properly** a real flow if the platform ever grows one); **not** keep-as-dev-only in its current linked position |
| Announcement audience selector (`pages/admin/Dashboard.tsx:473-479,302`) | Backend `AnnouncementIn` (`admin.py:2226`) drops the field. | Users believe they targeted participants/staff only. | **implement properly** (add `audience` to `AnnouncementIn` — DB column already exists per the code comment — or remove the selector until then) |
| Admin Overview "Quick actions" (`Overview.tsx:119-127`) and "Leading teams" card (`:146-156`, "Sample data" note) | Navigate to placeholder pages; team totals come from the sample store. | Quick actions mutate localStorage. | **replace with real content** (point at Operations/Setup/Participants real surfaces; drop the sample leaderboard or derive from `/v1/leaderboard/{stage}` staff view) |
| Infrastructure demo metrics, services, incidents (`Infrastructure.tsx:66-108`) | Explicit `demo-banner` at `:79`; real health panel at `:49-64` is genuine. | Hybrid page, honestly labeled. | **human decision** (keep the labeled demo for the event-day big screen, or drop the fake series; the real panel should stay regardless) |
| `CsvImportWizard` (`admin/CsvImportWizard.tsx`, 152 lines) | Only usable from ParticipantsTeams (placeholder) via `?csv=1` (`Overview.tsx:120`); imports into the localStorage store (`store.tsx:195-236`). Real CSV import for the platform does not exist. | Duplicates the real "Register participant" form's purpose. | **replace with real content** (bulk import against the real participants API) or remove with the placeholder twin |
| Exhibit/stamp decoration (`exhibit="EX-…"` on 84 elements) and "EX-END" style flourishes | Consistent branding, applied unevenly in admin ("01"/"02" in `Participants.tsx:321`). | Cosmetic. | **keep** (harmless identity); optionally normalize the admin numbering |

## C. Wiring fixes that make existing pages deliver their value (no deletion)

| Candidate | Evidence | Fix |
| --- | --- | --- |
| Route the real Participants page | `App.tsx:174` mounts the placeholder; real `pages/admin/Participants.tsx` has no importer. | Swap the element to `AdminParticipants` (and update `AdminShell.tsx:22` label); then the placeholder ParticipantsTeams becomes the removal candidate. This is the highest-value cleanup in the frontend. |
| Stale `/app/workspace` CTA | `Submissions.tsx:44` links to the dead route redirecting at `/App.tsx:129`. | Point the empty-state action at `/dashboard` (or the current level's run route from progress). |
| `queryClient.clear()` + `clearAllForUser` on logout | `auth.tsx:158-167` does neither; `persistence.ts:170` has zero callers. | Call both on sign-out so another user on the same browser cannot see cached submissions/leaderboards from IndexedDB/react-query caches. |
| Offline banner reuse | `chrome.tsx:264` component unused while non-workspace pages show generic network errors. | Mount `OfflineBanner` in `ConsoleShell` bound to `navigator.onLine`. |

## D. Keep as dev-only (verified legitimate)

- `RequireRole devPreview` + `?preview=admin` bypass (`chrome.tsx:141-144,196-213`): gated on `import.meta.env.DEV`; production builds never expose it. Keep.
- `Challenges.tsx` `KNOWN_KEY` localStorage (last 20 challenge ids for form convenience, `Challenges.tsx:19-36`): harmless UX convenience on a real-API page. Keep.
- `Landing.tsx` scroll-reveal machinery with no-JS fallback (`Landing.tsx:12-38`): intentional progressive enhancement. Keep.
- `Privacy.tsx` / `Terms.tsx` static text: intended static documents. Keep (note both are marked "v1 draft" in their own chips, `Privacy.tsx:9`, `Terms.tsx:9` — that is a content question, not dead code).

## Summary counts

- **remove:** 6 items (dead icons x4 counted as one row, dead exports, dead NAV block, dead PreFlightCheck default export, dead fetchRepoTree, plus Skeleton/ErrorState/OfflineBanner if the owner wants full hygiene).
- **replace with real content:** 7 placeholder admin surfaces + audience selector + quick actions + CSV wizard.
- **implement properly:** team-score key fix, announcement audience field, logout cache clearing, session-restore retry surface.
- **human decision:** Participants-vs-ParticipantsTeams routing, the sample store's fate before the event (dev-only move vs deletion), Infrastructure demo series, Skeleton/ErrorState/OfflineBanner library retention.
- **keep as dev-only:** `?preview=admin` bypass, challenge-id memory, reveal animations, static legal pages.
