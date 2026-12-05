> **Post-round update (2026-12-02, main @ 238450f).** The snapshot below was accurate at the round baseline (`2d0da04`). Since then: 20 of 37 registry findings were fixed and closed — including P0 AUD-001 (fake reset twin) and AUD-002 (L3/L4 zero-scoring) — the owner answered the decision queue (DEC-2 denied: prepare both repository options; DEC-3/4/5/6/7 approved; see `discovery/confirmed-decisions.md`), and the three prior audit trees were claim-verified and removed, their unique open claims adopted as AUD-038..042. Live state: `issue-registry.md` (2 P0 + 15 P1-P3 open + 5 adopted + closure table) and root `TODO.md`.

# Executive Summary + Roadmap + Scorecard — Round 2026-12-01

## A. Executive summary

The Fall Back platform (FastAPI + React 19 + PostgreSQL 17, four-level bug-hunt CTF for VIT Bhopal, 6 Dec 2026) is a genuinely strong, honestly-documented v1: at `origin/main` @ `2d0da04` the full stack runs locally from clean checkout, and every repo gate passes on real hardware this round — **19/19 migrations, 695/695 backend tests on PostgreSQL 17, 100/100 frontend tests, tsc/vite/oxlint clean, the repo's own e2e journey (historical count at 2d0da04: 96 checks — 46 v1-loop plus 50 four-level; on today's split stack the CI job 'Backend e2e journey (live stack)' runs 105/105 participant-journey checks plus 177/177 four-level checks) green against the live stack, CI green on main and on merged PR 64.** The implementation broadly matches the documented vision (four-level flow, publication barrier, GT isolation, tenant scoping, review integrity — all verified in code and at runtime).

The most significant gap is **not** the engine but the **admin console's second face**: 9 of 18 admin surfaces run on a localStorage mock twin, including a fabricated password-reset flow, while the real, tested endpoints behind them (adjustments, rescore, malpractice→ledger penalty, four-level bootstrap) have zero frontend callers. Second, **L3/L4 artifact submissions score zero points** (accept writes no ledger rows; `functional_test` unreachable) — the single biggest scoring-integrity defect. Third, the shipped four-level flow has **no stack-level e2e test** (the repo journey covers the legacy v1 loop); my custom four-level journey reached 104/130 with residual failures being script sequencing (release-barrier timing), not app defects.

Estimated work to "fully functional local event, event-day ready": ~2-3 focused days (P0 items ~1 day, P1 ~1 day, P2 polish as time allows).

## B. Event understanding (confirmed)

Four levels (find → trace cross-file → repair+side-quests → tests/docs), teams of ≤5 with a lead who irrevocably locks repository option A (injected Marina, 22 planted award units, 625 pts) or B (clean, 0 bugs — AUD-006); staff (admin/organizer/reviewer, step-up for privileged mutations), server-authoritative pointer/gate progression, workspace leases + revisions, evaluator→jobs queue→worker, reviewer queue with decisions, publication barrier (REM-006) gating results/leaderboard/feedback, disputes/adjustments/rescore, malpractice→ledger penalties, audit hash chain. Confirmed-from-code; details in `vision/`.

## C. Critical blockers — see `issue-registry.md` AUD-001..004 (P0) with exact locations.

## D. Major/minor improvements — AUD-005..037, split per area reports.

## E. AI slop — essentially none (CI hygiene gate + this sweep agree); the risk is staleness (v1 flow docs, handbook answer leak, Argon2/coverage/shard doc drift) and the mock admin twin. Full lists in `cleanup/`.

## F. Local end-to-end run plan (verified this round on this machine)

1. `scripts/dev_db.sh` (PG17, 127.0.0.1:5434) → 2. `scripts/migrate.sh` (35 files, 0001-0035; the legacy duplicate 0005 pair is preserved by design; no 0016) → 3. `cd backend && python3 seed.py --reset` → 4. `uvicorn app.main:app --port 8100` + `python3 worker.py` → 5. `python3 ../scripts/e2e_journey.py` (historical 96/96 at the audited commit — 46 v1-loop plus 50 four-level; today's split stack runs 105 participant + 177 four-level checks) → 6. `cd frontend && npm ci && npm run dev` (5173). Plus this round: `scripts/four_level_journey.py` (new, committed on the audit branch) walks the shipped flow; P0 acceptance: AUD-001..004 fixed with tests; P1: AUD-005..010.

## G. Human decisions required — `discovery/question-bank.md` (8 questions, DEC-1..8 incl. delete-vs-wire the mock twin, Option B fate, handbook rewrite, coverage 65 vs 85).

## H. Testing/verification — `qa/` reports; this round's runs above; four-level stack journey is the missing piece (AUD-010).

## I. Roadmap

- **P0 (before any rehearsal):** AUD-001 (delete fake reset + wire real admin flows or hide), AUD-002 (L3/L4 award-claim path + functional_test kinds), AUD-003 (route real Participants page; quarantine mock twin behind a dev flag), AUD-004 (wire bootstrap family). Acceptance: new tests per `qa/missing-test-cases.md`.
- **P1 (event-day essentials):** AUD-005 duplicate-decision branch; AUD-006 decide Option B (plant bugs or block); AUD-007 rewrite handbook/rules to four-level (remove leaked answer); AUD-008 audience field; AUD-009 config/state level filter; AUD-010 four-level stack e2e; AUD-011 seed guard; AUD-012 token storage.
- **P2/P3:** registry order by risk; docs drift batch (AUD-025 etc.) is one afternoon.

## J. Readiness scorecard

| Area | Status | Evidence | Outstanding |
| --- | --- | --- | --- |
| Event vision | Verified | vision docs vs code | handbook v1 drift (AUD-007) |
| Frontend | Partially working | 100/100 tests, build clean | mock twin (AUD-003), UX debt AUD-030 |
| Backend | Verified | 695/695, API inventory | AUD-002/005 scoring gaps |
| Database | Verified | 19/19 migrations, integrity audit | AUD-026/027 |
| Authentication | Verified + residuals | auth suites; security-review | AUD-013/014/023 |
| API integration | Partially working | contract matrix 6/7 match | audience drop (AUD-008), unused backend (A-list) |
| Core event workflows | Partially working | four-level journey 104/130 | release-barrier e2e sequencing |
| Background processing | Verified | worker live, jobs drained | F-D-02 lock scope |
| Content and cleanup | Mostly clean | cleanup sweep | stale docs batch |
| Testing | Verified strong | 615 BE + 100 FE + 96 e2e | coverage 65 vs 85 |
| Local execution | **Verified** | full stack run this round | run_dev.sh polish (AUD-034) |
| End-to-end readiness | **Partially verified** | v1 loop green end-to-end | P0 fixes + rehearsal |
