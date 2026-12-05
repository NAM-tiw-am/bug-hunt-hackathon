# Missing Test Cases — Highest-Value Gaps

Status: static audit of the committed tree at `main` (`d81d725`), verified 2026-12-01. Every gap below is tied to a confirmed feature that exists in the code and to the tests that exist today. Priority = (event-day blast radius) x (likelihood the code path silently regresses).

## 1. Four-level journey E2E (highest value)

**Feature (confirmed):** the four-level flow is the shipped participant experience — `docs/EVENT_FLOW.md:47-50` defines L1 repo-lock -> explain -> exec -> submitted, through L4 -> DONE; `backend/app/routers/` ships `flow`, `levels`, repo-lock, artifact upload, draft, and per-level workspace routes; `backend/tests/flow_helpers.py:111-156` provides `go_live`, `lock_repo`, `enter_workspace`, `stage_id_for` precisely for this journey.

**What exists:** `scripts/e2e_journey.py` (96 checks at the audited commit — 46 v1-loop plus 50 four-level; on the split stack the CI job runs under its capability-based name "Backend e2e journey (live stack)", renamed 2026-12-04 with the required-check string flipped the same day, per the ci.yml note) exercises the v1 single-stage loop and, since the AUD-010 extension, the four-level flow on the live stack (repo lock, level gates, L1-L4 submissions, artifact upload). The still-unjourneyed remainder is the option A/B choice (covered by the separate `challenge-parity` CI job) and any frontend; in-process coverage continues via `test_flow_*` suites.

**Missing test:** a stack-level journey that, against a running API+worker, walks one team from repo lock (option choice, exactly once), L1 flag submission, L2 team-gated multilocation submission, L3 artifact upload + workspace draft + computed-diff submission, L4 final workspace + freeze, to publication and per-level results — including the negative probes already proven for v1 (traversal, answer key, IDOR, cooldown).

**Why it matters:** the in-process suites mock nothing but still share one process; wiring-level regressions (stage pointer vs. `X-Stage-Id`, level-scoped GT filter, worker auto-submit against a real deadline clock, artifact materialization on the real filesystem) only surface on a live stack. Also explicitly tracked: `TODO.md:22` ("Four-level stack-level E2E journey (audit Bug 7, KNOWN_GAPS item 12)") and `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` item 12.

**Verifying command:** `bash scripts/run_dev.sh && python scripts/e2e_journey.py` (today: passes v1 only; the four-level extension does not exist to run).

## 2. L3/L4 artifact scoring end-to-end at the points level

**Feature (confirmed):** `backend/app/scoring.py:308-364` implements best-member aggregation for L3/L4 (`kind='level_artifact'`: "only the best-scoring member's ledger [counts]"); artifact materialization/judging exists in `backend/app/` execution plane (`test_artifacts_pipeline.py`, `test_execution_judging.py` cover it unit-wise).

**What exists:** `test_scoring.py:781-932` covers best-member tie/overtake/no-submission/late-auto-submit-beats-manual using SQL fixtures and direct `finalize_submission_score` calls. `test_flow_uploads.py:119-217` covers artifact binding/validation. `test_execution_judging.py` covers verdict formation.

**Missing test:** the *joined* path — a real artifact upload through `POST /v1/levels/{n}/uploads`, real materialization, real two-pass judging, and the resulting award flowing through `finalize_submission_score` into the per-level team score and the leaderboard snapshot. Today the upload side and the scoring side are tested separately; nothing proves the artifact score computed by the execution plane lands in the ledger points a participant sees after release. Also missing: the artifact-quota/cleanup behavior itself (TODO.md section 2, REM-045, unimplemented and therefore untestable).

**Verifying command:** `cd backend && python -m pytest tests/test_scoring.py tests/test_flow_uploads.py -q` (both green separately; the joined journey has no test).

## 3. Reviewer duplicate-decision race (the covered case has a concurrency twin)

**Feature (confirmed):** decided items must reject a second decision with zero side effects — covered serially at `backend/tests/test_participant_review_announcements.py:550-580` (422, zero review rows, zero audit rows) and by the claim-rejects-decided test at `:293`.

**What exists:** serial duplicate decision, claim ownership/expiry, second-review self-review prohibition.

**Missing test:** two concurrent POSTs to `/v1/review/items/{id}/decision` by two different reviewers (or the same reviewer racing claim expiry) — only one must persist a review row and one ledger award; the loser must get 409/422 with no partial rubric or audit effects. The suite proves this class of guarantee elsewhere (concurrent same-key submissions in `test_review_followups.py:408,442`; concurrent claims in `test_worker_jobs.py:125`), so the pattern exists but was not applied to the decision route. Given review decisions directly mint ledger points, this is the most money-adjacent untested race.

**Verifying command:** `cd backend && python -m pytest tests/test_participant_review_announcements.py -q` (serial case green; no concurrent-decision test exists to run).

## 4. Announcement audience targeting and creation

**Feature (confirmed):** the read side enforces audience at the SQL layer — `backend/app/routers/announcements.py:25-32` (`_audience_filter`: participants see `('all','participants')`, staff see `('all','participants','staff')`). The write side (`AnnouncementIn`, `backend/app/routers/admin.py:2226-2228`) accepts only `severity` + `body`; `audience` is a column with default `'all'` (`backend/app/models_app.py:605`).

**What exists:** `test_review_followups.py:486-560` seeds a `'staff'` row via raw SQL and proves participants never see it while staff do, plus cursor pagination; `test_participant_review_announcements.py:632` covers ordering/limits; admin-side creation tests assert persisted `audience == 'all'` only.

**Missing tests:** (a) a *participants*-targeted row is visible to participants AND a participant cannot read another tenant's/event's announcements (the event-scope fallback at `announcements.py:36-40` is untested); (b) **audience is not settable through the API at all** — the only way a `staff` row exists is direct SQL. There is no test (and no route) for an organizer creating a staff-targeted announcement, which the read-side code explicitly supports. That asymmetry is either a missing feature or an over-permissive read filter; either way, untested.

**Verifying command:** `cd backend && python -m pytest tests/test_review_followups.py tests/test_participant_review_announcements.py -q` (read-side green; the write-side audience path has no test).

## 5. Admin Participants UI and admin page components

**Feature (confirmed):** 17 admin pages exist under `frontend/src/pages/admin/` (Participants, ParticipantsTeams, Scoreboard, Malpractice, Evaluations, NotificationCentre, ...), backed by real API clients.

**What exists:** `frontend/tests/admin.test.mjs` (4 tests) tests only pure helpers: `src/admin/csv.ts` `parseCsv`/`validateParticipantRow`/`normalizeParticipantRow` and `src/admin/scoring.ts` `teamTotal`/`penaltiesFor`. No page component, no router, no request wiring is tested anywhere in `frontend/tests/`.

**Missing test:** an SSR/component-level test that the Participants page renders the team roster, the CSV import wizard's error states map `validateParticipantRow` issues to UI rows, and the Scoreboard applies `teamTotal` to fetched rows — i.e., the glue between tested helpers and the actual page. Today a regression that drops the adjust-penalty column from Scoreboard or breaks the import wizard's row mapping passes the whole frontend suite.

**Verifying command:** `cd frontend && npm test` (green; 100 logic tests; zero admin-page tests).

## 6. Malpractice penalty -> team total -> leaderboard propagation

**Feature (confirmed):** a confirmed penalty writes an audited ledger entry (`test_malpractice.py:244-290` asserts `-10.0`, category `malpractice`, incident linkage, audit actions).

**What exists:** the penalty ledger row and its audit trail; separately, `test_participant_leaderboard_results.py:467` proves results count a generic penalty row exactly once.

**Missing test:** the joined journey — telemetry event -> incident confirmed -> penalty applied -> the penalized team's *leaderboard snapshot* and `/v1/results` total actually drop by the penalty, and the leaderboard refresh after the penalty (post-publication corrections path, `test_admin_scoring_operations.py:538`) re-publishes a corrected snapshot. Nothing today proves a malpractice decision changes anything a participant or organizer can see on the board. Related untested edge (also a TODO item): dead jobs still counted as "evaluating" on the participant card.

**Verifying command:** `cd backend && python -m pytest tests/test_malpractice.py tests/test_participant_leaderboard_results.py -q` (both green separately; no propagation test exists).

## 7. Seed reset guard (destructive operational path, zero protection, zero tests)

**Feature (confirmed):** `backend/seed.py:383-420` — `main(reset=True)` executes a long `TRUNCATE` list against whatever `DATABASE_URL_APP` points at. There is no environment guard, no confirmation, and no `ENVIRONMENT == production` check (`grep -c ENVIRONMENT backend/seed.py` = 0; `config.py:21` defines `environment` and other code paths call `validate_production_config`).

**What exists:** nothing. No test asserts that `--reset` refuses to run against a production DSN or requires confirmation; TODO.md section 3 (F-D-06/07) confirms "seed.py --reset still TRUNCATEs without a guard" as a live issue.

**Missing test:** a unit test that `main(reset=True)` with `ENVIRONMENT=production` (or a non-test `DATABASE_URL_APP`) aborts before any TRUNCATE. Today the e2e CI job itself calls `python seed.py --reset` (`.github/workflows/ci.yml:298`) against the `bughunt` DB — on a real VM, one mistaken flag wipes the live event. This is the cheapest high-value test in this list: guard + test, one commit.

**Verifying command:** `cd backend && python seed.py --reset` (runs unconditionally today; no guard, no test).

## 8. Frontend auth/session restore and logout hygiene

**Feature (confirmed):** `frontend/src/lib/auth.tsx` (191 lines) and `api.ts` (319 lines) implement login, refresh rotation, token broadcast, and logout; TODO.md section 3 lists known live defects in exactly this code (F-F-01 refresh failure collapses the session with no retry state; F-F-08 `queryClient.clear` never called on logout; access token persisted to localStorage per audit Bug 2 / TODO.md:13).

**What exists:** no file in `frontend/tests/` references `auth`, `auth.tsx`, `api.ts`, or `event-session` (grep confirms). The only auth-adjacent frontend coverage is the SSR XSS escape test for SubmissionPayload.

**Missing tests:** (a) session restore on reload (memory token + cookie refresh path); (b) refresh failure does not collapse to logged-out without a retry state; (c) logout clears the query cache; (d) the token broadcast does not persist the access token to localStorage. All four are *known open defects in untested files* — the tests would fail today, which is the point.

**Verifying command:** `cd frontend && npm test` (green only because none of these paths are loaded by any test).

## 9. Smaller confirmed gaps (lower priority, same standard)

- **Stage start duration:** `ends_at` derives from event-level `duration_minutes` instead of per-stage duration (`backend/app/routers/admin.py` start-stage handler, TODO.md review-added issues) — no test pins per-stage duration.
- **Level-gate on the hidden-test route:** `POST /levels/{level_no}/tests/run` passes the client-supplied level number without checking the team's pointer or level-active state (TODO.md:12) — no test asserts a wrong-level run is rejected.
- **`missed` stage recovery:** no recovery endpoint, therefore no test (TODO.md F-B-02).
- **Malformed UUID 500 envelope:** fixed for malpractice routes (`test_malpractice.py:440`) but not asserted for other routers (TODO.md F-C-10).
- **Readiness gate `load_test_50` / `backup_restore`:** readiness items exist in the seed and gate the live transition, but the load test and restore rehearsal are UNRUN (`docs/TESTING_STRATEGY.md:149-151`) — the gate can be checked without the underlying evidence.
- **Option A/B parity in CI exists** (`challenge-parity` job), but the participant-facing option-B lock journey only has the in-process test (`test_flow_repo_lock.py:129`); no stack-level check.

## Prioritized summary

| # | Gap | Risk if untested | Effort |
| --- | --- | --- | --- |
| 1 | Four-level stack E2E journey | Wiring regressions found only on event day | High (extension of existing script) |
| 2 | Artifact upload -> judging -> ledger -> leaderboard joined path | L3/L4 scores silently wrong | Medium |
| 3 | Concurrent reviewer duplicate decision | Double points under race | Low |
| 4 | Announcement audience write path + cross-event read | Staff notes leak or never targetable | Low |
| 5 | Admin Participants/Scoreboard page tests | Admin UI regressions pass CI | Medium |
| 6 | Malpractice penalty -> leaderboard propagation | Penalties invisible where it counts | Low |
| 7 | Seed reset production guard test | Live-event data wipe by one flag | Very low |
| 8 | Frontend auth/session tests | Known defects stay unfixed and invisible | Medium |
