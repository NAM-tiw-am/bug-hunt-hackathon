# Issue Registry — Round 2026-12-01 (main @ 2d0da04)

Consolidated from the nine area reports in this directory. IDs are AUD-*. Existing in-repo registers (TODO.md, docs/remediation/) are cross-referenced, not duplicated. Status "open" unless noted.

## P0 — critical blockers

| ID | Finding | Location | Status |
| --- | --- | --- | --- |
| AUD-001 | Fake admin password-reset flow: token minted/validated in localStorage, no backend; AdminLogin links admins into it; a "successful reset" resets nothing | `AdminPasswordReset.tsx:26`, `admin/store.tsx:348-360`, `AdminLogin.tsx:59` | open |
| AUD-002 | L3/L4 artifact submissions pay zero points: evaluator opens review items but creates no award claims; `apply_review_outcome` pays only from `award_claims`; accept marks decided, writes no ledger rows. `functional_test` 0.5-weight component unreachable (`record_test_results` rejects non-bug-report kinds) | `evaluator_level.py:127-144`, `evaluator.py:412-419`, `admin.py:2087-2093` | open |
| AUD-003 | Real Participants page unreachable: router serves placeholder twin; 9/18 admin surfaces localStorage-mock (fake teams, fake evaluations, fake malpractice) beside real, tested endpoints | `App.tsx:31,174` vs `Participants.tsx` (0 importers); `admin/data.ts`, `admin/store.tsx` | open |
| AUD-004 | Four-level bootstrap family has zero frontend callers — a fresh event cannot gain level stages from the admin UI (seed is the only working path) | `admin_levels.py:40,133,235` | open |

## P1 — major

| ID | Finding | Location | Status |
| --- | --- | --- | --- |
| AUD-005 | Reviewer `duplicate` decision is a silent ledger no-op (no branch in `apply_review_outcome`; prior auto-award stays paid) | `review.py:342-349`, `evaluator.py:383+` | open |
| AUD-006 | Option B unscoreable (`GT_BUGS_B = []`) while Level-1 gate lets teams lock it | `seed.py:283-285`, `levels.py:588-589` | open |
| AUD-007 | Handbook/rules teach retired v1 flow; handbook worked example leaks a real planted-defect answer (search.js LIKE-wildcards) | `PARTICIPANT_HANDBOOK.md:8-11,79-140,117-134` | open |
| AUD-008 | Announcement `audience` silently dropped on write while read side filters on it | `admin.py:2226-2228` vs `announcements.py:70`, `Dashboard.tsx:300` | open |
| AUD-009 | `/v1/config`+`/v1/state` filter `st.kind <> 'level'` → no stage row on pure four-level events (runtime-verified this round: query returns empty on such an event) | `state.py:84,136` | **confirmed at runtime** |
| AUD-010 | e2e journey covers only legacy v1 loop; shipped four-level flow has no stack-level test (custom journey this round: 104/130, residual failures are script sequencing, not app defects) | `scripts/e2e_journey.py` | open |
| AUD-011 | seed `--reset` TRUNCATEs with no environment guard; CI itself invokes it | `seed.py:383-420`, `ci.yml:298` | open |
| AUD-012 | Access token written to localStorage on every refresh, never cleaned; contradicts SECURITY_ARCHITECTURE §1 | `api.ts:90,158` | open (round-1 Bug 2) |

## P2 — moderate

AUD-013 single `jwt_secret` keys all five token/hash families, no re-key (`security.py:41,119,147,155,161`); AUD-014 refresh: no rate limit/row lock, reuse-revocation writes no audit row (`auth.py:300-435`); AUD-015 auto-submit holds stage row lock across diff+artifact I/O (F-D-02, `auto_submit.py:207-213`); AUD-016 no statement/lock/idle DB timeouts (F-D-03, `db.py:39`); AUD-017 worker imports router internals (`auto_submit.py:30` ← `levels.py`); AUD-018 coverage gate 65% enforced vs 85% documented (`ci.yml:239`); AUD-019 CI has 8 shards, docs say six, two files double-sharded (`ci.yml:88-130`); AUD-020 dead-scoring jobs hold release barrier while participant card shows evaluating (`levels.py:776-781`); AUD-021 malpractice penalties don't refresh public leaderboard post-publication (`admin_malpractice.py:530-545`); AUD-022 client-influenced `level_no` fallback in evaluator (`evaluator_level.py:178-182`); AUD-023 Argon2 semaphore comment false; `max_concurrent_requests_per_user` unenforced (`security.py`); AUD-024 admin upload read fully before 512 KiB check (`admin.py`); AUD-025 stale doc claims: SECURITY_ARCHITECTURE Argon2 params + dep-scan, Landing "ten defects" vs 22, TESTING_STRATEGY/CI_CD_PIPELINE shard/gate numbers; AUD-026 cross-tenant email uniqueness global not tenant-scoped (0001 index); AUD-027 migrations per-statement, 0002 trigger lacks re-run guard; AUD-028 health cache header marks staff-only detail public; AUD-029 `missed` level has no recovery endpoint (F-B-02); AUD-030 frontend session-restore collapse, conflict-dialog one-state-object, `['team-score']` key typo, submit ignores flush outcome (frontend-audit.md).

## P3 — minor

AUD-031 dead exports (fetchRepoTree, PreFlightCheck default, 4 icons, NAV['/admin']); AUD-032 stale "migration 0016" comments (`workspace_submissions.py:26`, `seed.py:408`); AUD-033 `load_test.py` docstring claims report it never writes; AUD-034 run_dev.sh health check exit status comes from `head`; AUD-035 README npm install vs ci; AUD-036 level drafts writable after deadline, armed-stage submissions accepted (F-B-09/F-C-03); AUD-037 Lobby references in Results/Leaderboard copy.

Full evidence per item: see the area report under `frontend/`, `backend/`, `database/`, `integration/`, `qa/`, `cleanup/`, `architecture/`, `local-readiness/`.
