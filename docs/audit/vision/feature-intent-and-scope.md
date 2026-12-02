# Feature Intent and Scope

Agent 1 (Event Vision and Product Discovery), round 2026-12-01, repo @ `0342434`.
Classification is evidence-based: a feature is event-essential if removing it breaks the documented event contract (rules/scoring/flow) for 6 Dec 2026. Candidate cuts are decisions to propose, not actions taken.

## 1. Event-essential features (the spine)

1. **Admin-provisioned accounts + first-sign-in password claim + admin password reset** — the whole "no email, offline venue" account model depends on it (COMPETITION_RULES.md:33-46; auth.py login/register/reset; admin.py:1040-1352). No cut possible without inventing email delivery.
2. **Rules acceptance gate** — a condition of submitting, per the published contract (COMPETITION_RULES.md:47-49; deps.py:150-181).
3. **Four-level flow: gates, pointer state machine, level content, level draft, level submit, deadline auto-submit** — the owner-approved baseline (EVENT_FLOW.md:5-12, flow.py:20-52, levels.py). The event IS this flow.
4. **Repo-option lock (team lead, A/B)** — Level 1 cannot open without it (EVENT_FLOW.md:83-107; levels.py:573-640; seed.py:594-612). Caveat: Option B has **zero planted defects** (GT_BUGS_B = [], seed.py:283-285) — see cut candidate 1.
5. **Idempotent submissions + receipts** — every dispute and the desk's receipt verification rest on receipts (PLAYBOOK:208-212; submissions.py/levels.py idempotency).
6. **Deterministic matcher + reviewer queue + offline test-result recording + release barrier** — the 0.5/0.3/0.2 scoring contract (SCORING_MODEL.md:44-98; admin.py:2040-2161, 781-906; review.py). Scoring finalization is a READY blocker without it.
7. **Score ledger (append-only) + publication-gated results/leaderboard + disputes + audit chain** — traceability of every point is promised to participants (COMPETITION_RULES.md:141-142; SCORING_MODEL.md:14-41).
8. **Stage control (seal/arm/start/pause/resume/end/extend/time-adjustments) + readiness gate + announcements** — the run of show (PLAYBOOK §3-§6).
9. **Server clock ownership + effective-end computation** — "the server owns the clock" is a rule (COMPETITION_RULES.md:71-75).
10. **PreFlightCheck card** — REM-073 explicitly wired into the day-0 desk procedure (PLAYBOOK §1a; PreFlightCheck.tsx). Cheap, high operational value.

## 2. Peripheral features (real code, not needed by the documented 6 Dec event contract)

1. **Workspace service family** (routers/workspace.py, 735 lines: leases, revisions, resolve-conflict, join, admin revoke/compact, websocket notify, /testing/*) — a v3.6 "workspace service" beyond the strict spec (BEYOND_SPEC.md:34-58, 59-75). The four-level flow needs only /v1/levels/{n}/draft + /v1/uploads + /v1/runs stub (EVENT_FLOW.md:111-129); LevelWorkspace uses the lease machinery only partially (frontend/src/lib/workspace-sync/*).
2. **Execution control plane** (routers/execution.py, 495 lines: sessions, practice runs, official-run signatures, toolchains, fallback heartbeat, testing views) — for a runner that is disabled by default and whose enabling is a blocking owner decision (ADR-010; KNOWN_GAPS item 8). Zero participant-facing calls today (no frontend importer of execution endpoints; the `/v1/runs` UI button renders a disabled BuildPanel, LevelWorkspace.tsx:820-822).
3. **Malpractice telemetry pipeline** (routers/admin_malpractice.py, 572 lines) — the rules rely on proctors and network policy (COMPETITION_RULES §9.5-9.6); `telemetry_enabled` defaults false (config.py:86); no frontend caller (see below).
4. **Mock-store admin pages**: ParticipantsTeams, Scoreboard, Evaluations, Malpractice, NotificationCentre, EventConfig, AdminAccounts run on a localStorage-backed seeded store (frontend/src/admin/store.tsx:123-140 `seedWorkspace()`, data.ts with fake teams "Segfault Saints" etc.), NOT on the API — while the real participants CRUD already exists in Participants.tsx. This is the single largest scope anomaly: two parallel admin consoles, one real (Dashboard/Setup/Participants/Challenges/GroundTruth/Overview/Infrastructure pages call api()), one simulated.
5. **Rescore endpoint** (admin.py:2162) — refuses level-kind and published submissions; useful for edge recovery, unused by any frontend page.
6. **Integrity scan** (admin.py:3073) — a supplementary GT check; readiness items do not require it.
7. **Certificates, FAQ page, public status page, accommodation form** — REM-064 explicitly marks them NOT delivered and non-blocking (KNOWN_GAPS item 15).
8. **Multi-tenancy machinery** (Principal.tenant_id, require_tenant everywhere) — exercised with exactly one tenant in seed; keep (cheap, already woven in) but do not invest further pre-event.
9. **The v1 single-stage "main" stage mode** (PRODUCT_SPEC workspace/report-desk flow, /v1/submissions bug-report caps flow) — still supported by design (EVENT_FLOW.md:37-41), but the live frontend no longer drives it (App.tsx:129 redirect). The participant handbook still documents it (stale docs).

## 3. Candidate scope cuts (decisions, not actions)

1. **Decide Option B now or cut it for this event.** Option B (FastAPI Marina) has no planted defects/flags and no answer key (GT_BUGS_B = [], seed.py:283-285; REM-047 documents untracked XSS + unauthenticated /admin/overview in option-b). Keeping a two-option lock where one option is unscoreable risks teams locking B and having nothing to find. Cut = seed only Option A, keep the lock endpoint (already built) with a single option; or plant B's defects before content freeze (the READY blocker, KNOWN_GAPS item 3). Cheapest safe cut for 6 Dec: single option.
2. **Disable or hide the simulated admin console pages** (Scoreboard/Evaluations/Malpractice/NotificationCentre/ParticipantsTeams/EventConfig/AdminAccounts on the mock store). They present fake teams, fake rounds, fake notifications next to real operations — an operator trusting the wrong page on event day is a live risk. Cut = route the admin nav only to the real-API pages (Dashboard, Setup, Participants, Challenges, GroundTruth, Overview, Infrastructure) until the mock pages are either wired to the API or removed.
3. **Freeze the v3.6 execution/workspace-service surfaces behind a feature flag off for the event** (execution.py + workspace.py beyond levels-draft). They are dormant, undocumented in the event docs, and carry open bugs on shared paths (TODO.md items 1.4 hidden-test gate, F-G-01/G-02/G-04 editor states). Cutting them from the live build reduces attack surface and test burden; the endpoints can stay in the codebase behind flags.
4. **Drop the four-level E2E journey extension from pre-event scope and rely on the in-process flow tests + the v1 e2e_journey.py** — TODO.md:22 and KNOWN_GAPS item 12 already classify it as a gap; if the dry-run readiness item (PLAYBOOK §1, T-3 days) exercises the real four-level loop manually with 3 external people (challenge audit protocol §5.3), the missing automated journey is a nice-to-have, not a blocker. Keep as first post-event task.
5. **Do not build email/SSE/MFA/runner pre-event** — already deliberate v1 exclusions (README.md:109-115); reconfirm as cuts, not debts, in the READY review.
6. **Keep (do not cut)**: audit hash chain, readiness gate, dispute flow, receipts, auto-submit, release barrier — each is a promise made to participants in the published rules text; cutting any converts the rules document into a lie.

## 4. Essential-vs-peripheral summary table

| Feature | Essential? | Evidence |
| --- | --- | --- |
| Four-level flow + gates + auto-submit | Yes | EVENT_FLOW.md:5-12; flow.py; levels.py |
| Repo lock (A/B) | Yes (mechanism) / Option B content not ready | seed.py:283-285 |
| Idempotent submit + receipts | Yes | SCORING_MODEL.md:14-41 |
| Matcher + review queue + test recording + release barrier | Yes | SCORING_MODEL.md:44-98, 197-226 |
| Ledger + publication-gated results/leaderboard + disputes | Yes | COMPETITION_RULES.md:141-142 |
| Stage control + readiness + announcements + server clock | Yes | PLAYBOOK §3-§6 |
| PreFlightCheck | Yes (operational) | PLAYBOOK §1a |
| Execution control plane | No | execution.py; no frontend caller |
| Workspace service (v3.6) | No (partially used) | workspace.py; BEYOND_SPEC |
| Malpractice telemetry | No (policy handles it) | config.py:86; no caller |
| Mock-store admin pages | No — actively risky | store.tsx:123-140 |
| Certificates/FAQ/status page | No | KNOWN_GAPS item 15 |
| Multi-tenancy | Keep, do not invest | seed single tenant |
