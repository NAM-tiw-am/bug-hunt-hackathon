# Removal Candidates

Round: 2026-12-01. Read-only audit; **nothing was deleted.** Concrete removal list only — dead exports, dead config, dead links, stale doc sentences that can be struck. Each entry names the exact `file:line`, what deleting it touches (importers), and the safety check performed. Items needing owner decisions or rewrites rather than deletion live in `ai-slop-and-filler-audit.md`; the fake-admin-twin family (admin store/pages/reset flow) was verified by other agents this round and is only cross-referenced, not restated.

Every importer count below was produced by `grep -rn '<symbol>' frontend/src/ --include='*.ts' --include='*.tsx'` minus the defining file, at HEAD `e76f3b1`.

## A. Dead frontend exports and components

| # | Candidate | Exact location | Importers today | What deleting it touches | Safety check |
| --- | --- | --- | --- | --- | --- |
| R-1 | `fetchRepoTree()` function | `frontend/src/lib/api-levels.ts:332-335` | 0 (only the definition) | Nothing. `RepoTreeResponse` type at `api-levels.ts:250-253` is used only by this function and by no other import — delete both together (R-2). The **backend** route `GET /v1/repo/tree` (`backend/app/routers/levels.py:915-`) is a separate live endpoint: deleting the frontend client does not orphan the backend (it is a public API surface), but if both are deemed unwanted, the backend route needs its own sweep of `backend/tests/` first — none of the tests import the frontend function. | grep across all `.ts/.tsx`: zero callers; workspace file tree comes from `/v1/levels/{n}/workspace` `files` (`LevelWorkspace.tsx`) |
| R-2 | `RepoTreeResponse` interface | `frontend/src/lib/api-levels.ts:250-253` | only `fetchRepoTree` (R-1) | Removing with R-1; no other type import exists | type-only usage grep |
| R-3 | `PreFlightCheck` default export page wrapper | `frontend/src/pages/participant/PreFlightCheck.tsx:230-237` | 0 for the default export | The file's named export `PreFlightCheckCard` (lines 137-227) stays and keeps its single importer `Dashboard.tsx:33,140`. Deleting only the default wrapper removes an unused own-query (`/v1/state`) component. | only `import { PreFlightCheckCard }` exists anywhere; no `import PreFlightCheck from` |
| R-4 | `UserIcon` | `frontend/src/ui/icons.tsx:155` | 0 | Nothing (icon component, no side effects) | grep `\bUserIcon\b`: 0 uses outside the icons file |
| R-5 | `ExportIcon` | `frontend/src/ui/icons.tsx:194` | 0 | Nothing | grep: 0 uses |
| R-6 | `LinkIcon` | `frontend/src/ui/icons.tsx:205` | 0 | Nothing | grep: 0 uses |
| R-7 | `ReceiptIcon` | `frontend/src/ui/icons.tsx:216` | 0 | Nothing | grep: 0 uses |
| R-8 | `NAV['/admin']` block in chrome.tsx | `frontend/src/components/chrome.tsx:128-135` (the `'/admin': [...]` entry of `NAV`, `:119-136`) | The `NAV` map itself is read by `ConsoleShell` (`chrome.tsx:145`) — but `area="/admin"` is **never passed**: `App.tsx` instantiates `ConsoleShell` only with `area="/app"` (`:83,107,126`) and `area="/review"` (`:146`); all admin routes render inside `AdminShell` with `AdminShell.tsx:20-34`'s own NAV. | Deleting the `'/admin'` key only makes `NAV[area]` return `[]` for an area that is never requested. Touches nothing else in the map (`/app` and `/review` entries stay). | grep `ConsoleShell area=` — 4 hits, none `/admin`; grep `area="/admin"` — 0 hits repo-wide |
| R-9 *(conditional)* | `Skeleton` component | `frontend/src/ui/components.tsx:283-305` | 0 | Nothing today. **Conditional** — see classification: a sane primitive a future page may want. Owner call. | grep: 0 uses outside definition |
| R-10 *(conditional)* | `ErrorState` component | `frontend/src/ui/components.tsx:306-328` | 0 | Nothing today; conditional for the same reason. | grep: 0 uses outside definition |
| R-11 *(conditional)* | `OfflineBanner` component | `frontend/src/components/chrome.tsx:264-282` | 0 | Nothing today; deleting also removes the only remaining use of `ShieldIcon` in chrome.tsx (ShieldIcon stays used by 5 other files, so no cascade). The alternative fix is wiring it into `ConsoleShell` for the real offline state — that makes it a keep. | grep: 0 importers |

## B. Dead / stale links and routes

| # | Candidate | Exact location | What deleting it touches | Safety check |
| --- | --- | --- | --- | --- |
| R-12 | Stale CTA "Open workspace" → `/app/workspace` | `frontend/src/pages/Submissions.tsx:44` | The link feeds the redirect route `App.tsx:129` (`/app/workspace` → `/dashboard`). Delete the CTA **or** repoint it at `/dashboard` / the current level's run route (repointing is the better fix; the route itself is a harmless intentional redirect). | route verified as `<Navigate to="/dashboard" replace>` |
| R-13 | `['team-score']` invalidation (not a deletion — a no-op today) | `frontend/src/pages/participant/LevelWorkspace.tsx:315,423` | Touches `lib/event-session.ts:134` (real key `['team-points']`). Listed here because the code is dead as written: post-submit points refresh silently does nothing until the 5 s poll. Fix is a one-word key change, not a removal. | grep `['team-score']`: exactly these 2 sites; no query uses that key |
| R-14 *(cross-ref)* | `/admin/participants` routing to the placeholder twin | `frontend/src/App.tsx:31,174` | Cross-referenced from the admin-twin finding: `Participants.tsx` (real, 532 lines) has zero importers; `ParticipantsTeams.tsx` is routed instead. The removal pair is decide-then-delete: route the real page, then delete the placeholder twin + its `useAdmin` deps. **Not actionable as a blind deletion** — the twin is also the only consumer of `admin/helpers.ts:participantsForTeam` (with `Scoreboard.tsx:9`) and `CsvImportWizard.tsx`. | importers of `pages/admin/Participants` counted: 0 |

## C. Stale doc sentences (strike-and-replace, exact locations)

These are deletions of specific false sentences; replacements are stated so the docs stay truthful after the strike.

| # | Candidate | Exact location | The false sentence to strike | Replace with | What deleting it touches |
| --- | --- | --- | --- | --- | --- |
| R-D1 | Argon2 parameters claim | `docs/SECURITY_ARCHITECTURE.md:9` (§1, first bullet) | "`time_cost=2, memory_cost=19456 KiB, parallelism=1` (`security.py`, AUTH-07)" | actual defaults: `time_cost=3, memory_cost=65536 KiB, parallelism=2`, sourced from `backend/app/config.py:59-61` via `settings` (`security.py:29-35`, REM-072) | Nothing else quotes the old numbers: `docs/AUTONOMOUS_DECISION_LOG.md:34-40` (ADR-005) says only "OWASP-tuned" — stays true; `docs/SECURITY_REVIEW.md` and `docs/SOURCE_OF_TRUTH_AND_TRACEABILITY.md:37` name Argon2id without numbers |
| R-D2 | Dependency-scan claim | `docs/SECURITY_ARCHITECTURE.md:95` (§11 item 7) | "dependencies are pinned in `requirements.txt` / lockfiles, but no automated vulnerability scanning is configured." | what CI actually runs: `pip-audit` (`.github/workflows/ci.yml:69-75`, backend quality), `npm audit --audit-level=high` (`ci.yml:330-331`, frontend quality), advisory CodeQL (`codeql.yml`, never required); keep any true residual (e.g. no Python lockfile-based scan) in the honest list | `docs/CI_CD_PIPELINE.md` already documents the audits correctly — the fix makes the two docs agree; no other doc repeats the false claim (grep for "no automated" in docs: this line only) |
| R-D3 | Coverage-gate numbers | `docs/TESTING_STRATEGY.md:139`; `docs/CI_CD_PIPELINE.md:44-46` | "enforces the 85% combined branch and statement gate (5 points below the 90% measured locally)" / "… `--fail-under=85` … The gate is 5 points below the 90% total coverage measured by a local full-suite … run" | whichever number the owner picks: `ci.yml:239` enforces `--fail-under=65` today. Either raise the workflow to 85 (after re-measuring, since the "90% local" figure is unverifiable from the repo) or set both docs to 65 with the rationale. The 90%-local sentence should not survive unmeasured either way. | both sentences are the docs' only coverage-gate claims (grep "85": 2 doc hits; "90% measured": 2 hits, same lines); `docs/ONBOARDING_GUIDE.md:52` lists job names only, unaffected |
| R-D4 | Handbook answer-leak warning + the leaking example | `docs/PARTICIPANT_HANDBOOK.md:8-11` (warning block) and `:117-134` (worked example) | The example documents a real planted defect (missing `%` wildcards in the LIKE pattern, file `db.js`; cf. clean `challenge-app/domain/search.js:5-9` and the builder gate `scripts/build_marina_challenge.py:734-744` that fails exactly "search by prefix returns seeded rows"). | Replace the example with a fictional defect (different file/mechanism, e.g. an off-by-one in a pagination limit), then **delete the warning block** — a published handbook cannot carry an organizer-only leak warning either. Both the TO BE FILLED fields (`:3-6,229`) and the v1-flow rewrite (§1.2-4) can land in the same edit. | the example is referenced nowhere else; `docs/COMPETITION_RULES.md` teaches the same report fields without the example |
| R-D5 | Papyrus branding + stale TODO carve-out rationale | `docs/CI_CD_PIPELINE.md:58` and the mirrored comment `.github/workflows/ci.yml:387-388` | "the challenge-app is a separate vendor product (Papyrus) and keeps its own documented TODO" | current reality: the tree is "Marina" (`README.md:21`, `docs/audit/marina-wave1/README.md:16` rename record (removed; see git history and issue-registry §preamble)) and contains **no** documented TODO (grep in `challenge-app/`: only a base64 integrity string in `package-lock.json:658`). Reword to: "the placeholder ban covers platform code; the challenge app is participant-facing challenge material." | only these two spots use the Papyrus brand for the carve-out; `backend/seed.py:8,553-559` uses "papyrus" as a stable internal challenge slug — intentional, keep |
| R-D6 | "exactly once" shard wording (already TODO.md §1) | `docs/CI_CD_PIPELINE.md` (shard table, job-3 rows) | stale after `db15d6e` (two tests now run in two shards each) | reword on next touch; already tracked in TODO.md §1 "CI shard doc nit" — not independently re-counted here; cite as given | cosmetic |
| R-D7 *(cross-ref only)* | v1-flow language in participant-facing docs | `docs/PARTICIPANT_HANDBOOK.md:58,62-68,81,108,176`; `docs/COMPETITION_RULES.md:16,72,180,242` | "lobby" wording and `/app/workspace` instructions against the shipped four-level flow (`Dashboard.tsx:3` replaced the Lobby; `App.tsx:129` redirects the workspace URL) | not a sentence-level strike — a rewrite tracked in discovery Q8 and audit D5/D6; the one-line mechanical part (s/lobby/dashboard/, fix `yourname/app` URLs to `/app`, `/dashboard`) can be done sentence-by-sentence | out of scope for pure removal; cross-referenced |

## D. Verified NOT removal candidates (checked because they look like filler)

These were swept and **confirmed legitimate** — recorded so nobody re-litigates them in a later cleanup pass:

| Item | Location | Why it stays |
| --- | --- | --- |
| `DESCRIPTION_PLACEHOLDERS` humor pool | `frontend/src/components/workspace/flagValidation.ts:28-44` | Empty-input placeholder text, never sent to the server; on-product UX copy |
| `keepPreviousData` | `pages/review/Queue.tsx:40` | React Query API option, not content |
| "placeholder identity ('' / 0)" | `lib/persistence.ts:413-415` | Accurate doc comment for the reconcile contract |
| `_DUMMY_PASSWORD_HASH` | `backend/app/security.py:51-65` | Anti-enumeration dummy-verify, a real security control |
| Advisory provider seam `provider_call` | `backend/app/execution/advisory.py:366+` | Injectable for tests; production path (`worker.py:215`) does real HTTPS; module is flag-gated off by default |
| `seed.py` | `backend/seed.py` | Dev/test-only by header and README; CI e2e depends on it (cross-referenced as given) |
| `agent/` folders in both challenge trees | `challenge-app/agent/*`, `challenge-app-option-b/agent/*` | Level 3 workspace material by design (owner decision recorded in `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md`, 2026-11-28 deviation) |
| Exhibit stamps ("EX-…" x89) | across `frontend/src` | Deliberate case-file design system per FRONTEND_DESIGN_DIRECTION |
| `?preview=admin` dev bypass | `components/chrome.tsx:141-144,196-213` | Gated on `import.meta.env.DEV`; production never exposes it |
| `EVENT_PRESET` | `frontend/src/admin/data.ts:5-13` | Part of the placeholder store family (owner decision F7); not separately actionable |

## Suggested deletion order (if the owner approves)

1. R-4..R-7 (four dead icons) + R-8 (dead NAV key) + R-3 (dead default export) — zero-risk, no importers.
2. R-1/R-2 (dead client function + type) — zero-risk in frontend; note the backend route stays.
3. R-D1, R-D2 (stale security sentences) — one-line each, high honesty value.
4. R-D5 (Papyrus reword) — one line in a doc + one CI comment.
5. R-12/R-13 (stale CTA, query key) — two-word fixes.
6. R-D3 (coverage number) — only after the owner picks the number and it is re-measured.
7. R-D4 (handbook example rewrite + warning strike) — content work, do before any participant-facing publication.
8. R-9/R-10/R-11 (dead primitives) and R-14 (admin twin family) — owner decisions from the filler audit, then delete.
