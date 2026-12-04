# Issue Registry — Round 2026-12-01 (re-verified 2026-12-02)

Consolidated live register. Originally built from the nine area reports of round 2026-12-01 (baseline `2d0da04`); re-verified on 2026-12-02 at fork `main` @ `238450f` (upstream fixes through `43125fc`, plus the owner's human approvals in commit `238450f`). Findings that were fixed were removed from the open lists into the closure table below with their landing evidence; every open item below was re-verified against the current tree this pass.

The prior external audit trees (`codebase-f9f0769f/`, `sha-f96eb5ca/`, `marina-wave1/`) were claim-verified and removed: every still-open claim that is unique — not already covered below — was adopted as AUD-038..042; everything else in them was verified fixed, moot, refuted, or already covered by this round. Their text stays retrievable from git history (dataset `findings_all.json` = blob `6145b346cf395d252d98d55fe2bf2ec9ce846e37`).

Status "open" unless noted. IDs are AUD-*; adopted items carry their source in parentheses.

## P0 — critical blockers

| ID | Finding | Location | Status |
| --- | --- | --- | --- |
| AUD-003 | Real Participants page unreachable: router serves the placeholder twin while the API-backed `Participants.tsx` has zero importers; the mock surfaces (Scoreboard, Evaluations, EventConfig, AdminAccounts, NotificationCentre, ParticipantsTeams) still read the localStorage mock store with no DEV gate (re-verified: no `import.meta.env` gate exists for them) | `App.tsx:30,183`, `admin/store.tsx:142,167`, `pages/admin/Participants.tsx` (0 importers) | open |
| AUD-004 | Four-level bootstrap family has zero frontend callers — a fresh event cannot gain level stages from the admin UI (re-verified: no `bootstrap` reference anywhere in `frontend/src/`) | `admin_levels.py:40,133,235` | open |

## P1 — major

| ID | Finding | Location | Status |
| --- | --- | --- | --- |
| AUD-006 | Option B unscoreable (`GT_BUGS_B = []`, re-verified `seed.py:286`). Owner DENIED shipping Option A only (DEC-2): both repository options are core to the event, so Option B must gain planted defects + GT + hidden tests before 6 Dec; the unscoreable-option lock guard stays until B is scoreable | `seed.py:283-286`, repo-lock in `levels.py` | open (DEC-2: prepare both) |
| AUD-007 | Handbook/rules still teach the retired v1 flow and the handbook worked example leaks a real planted-defect answer; rewrite approved by owner (DEC-3). Re-verified: `docs/PARTICIPANT_HANDBOOK.md` still headed "v1 draft for organizer review, 2026-11-22" | `docs/PARTICIPANT_HANDBOOK.md`, rules text in `seed.py` | open (DEC-3: approved) |
| AUD-008 | Announcement `audience` still dropped on write (re-verified: the INSERT lists only id/event/severity/body/created_by) while the read side filters on audience | `admin.py:2273-2281` vs `announcements.py:70` | open |
| AUD-009 | `/v1/config`+`/v1/state` filter `st.kind <> 'level'` → a level-only event has no current-stage row and `/v1/config` 404s (`LevelWorkspace.tsx:95` reads `runner_enabled` from it). The seeded event is unaffected (it also ships a `main` stage) — latent, runtime-confirmed this round on a level-only event | `state.py:84,150` | open |
| AUD-038 | (adopted; REM-002 / round-1 audit Bug 1) Participant API process still holds the GT credential; the evaluator/GT process split is deployment wiring — the new `Dockerfile`/`docker-compose.yml`/`deploy/systemd/` artifacts (commit `43125f`) exist but the split is not wired, and the readiness item only checks the DB grant | `db.py:47-61`, `main.py`, `deploy/`, `seed.py` readiness | open |

## P2 — moderate

AUD-013 single `jwt_secret` keys all five token/hash families with no re-key path (`security.py`; = upstream F-A-02, re-verified open); AUD-017 worker imports router internals (`auto_submit.py:30` imports `MAX_LOCATIONS`, `FlagIn`, diff/validate helpers from `routers/levels.py`; REM-050); AUD-021 malpractice penalty writes the ledger and incident trail but never refreshes the published leaderboard snapshot (re-verified in `apply_penalty`, `admin_malpractice.py:496+`); AUD-022 client-influenced `level_no` fallback survives in the level evaluator (`payload_data.get("level_no") or payload.get("level_no") or 1` when stage data is missing, `evaluator_level.py:180`); AUD-026 cross-tenant email uniqueness is global, not tenant-scoped (re-verified `0001_init.sql:519`); AUD-039 (adopted; F-D-06/07 remainder) `app_api` still receives GRANT ALL incl. TRUNCATE on new tables (0017:144, 0019:432) while ledger immutability is trigger-only, and `seed.py --reset` does not clear `audit.entries` (a long-lived dev DB can fail chain verification); AUD-040 (adopted; review-added) migration 0003 uniqueness keys omit `event_id` (level_drafts, participant_progress, participant_pointers) — a second event in one database collides; AUD-042 (adopted; upstream TODO) no React render-test harness — the F-F/F-G frontend fixes are covered only by `npm test` + build, not dedicated render tests.

## P3 — minor

AUD-032 stale "migration 0016" comments (`workspace_submissions.py:26`, `seed.py:420` — no 0016 exists, it was renumbered 0011); AUD-033 `scripts/load_test.py:11` docstring claims it appends to `docs/LOAD_TEST_REPORT.md` but the script never writes it (re-verified); AUD-034 `scripts/run_dev.sh:43` health-check exit status comes from `head`; AUD-041 (adopted; F-H-04/06/F-J-12) event flag plaintexts (dev seed flag + sidequest plaintexts) are committed — regenerate all flags at packaging time and keep real event flags out of the repo.

## Closed this round (removed from the open lists; landing evidence)

| ID | Closure evidence |
| --- | --- |
| AUD-001 | Fake reset twin replaced by the real `/v1/auth/password/reset` (page now API-backed) plus admin-issued reset `POST /admin/users/{id}/password-reset` (`admin.py:1331`) |
| AUD-002 | Level evaluator now creates award claims with exactly-once UNIQUE (`evaluator_level.py`) and `apply_review_outcome` pays every claimed unit — accepted L3/L4 artifacts score |
| AUD-005 | `duplicate` is now a terminal mapped state on both reviewer and evaluator paths (REM-012 mapping, REM-007 branch in `evaluator.py`) |
| AUD-010 | `scripts/four_level_journey.py` + extended `scripts/e2e_journey.py` wired into CI ("Backend e2e journey (46 checks)" green; PR #82 merged as `f7129e0`) |
| AUD-011 | `_is_dev_reset_target()` guard refuses destructive reset on non-dev databases (`seed.py:384`, commit `9988ba3`) |
| AUD-012 | Access token no longer persisted: tokenless `BroadcastChannel` signal + HttpOnly cookie refresh (`api.ts:92-98`) |
| AUD-014 | Refresh rate limit + row lock + reuse-revocation audit row (F-A-12; `auth.py:305,348`) |
| AUD-015 | Auto-submit no longer holds the stage row lock across diff/artifact I/O (F-D-02) |
| AUD-016 | statement/lock/idle-in-transaction timeouts on both engines (`db.py:46-48`; F-D-03) |
| AUD-018 | Coverage gate and docs aligned (`coverage report --fail-under=80` on combined shard data, `ci.yml:260`) |
| AUD-019 | Shard docs reworded to match the 8-shard matrix ("at least once" + duplicate-shard note) |
| AUD-020 | Dead jobs no longer count as `evaluating`; operator requeue endpoint (commit `06133d4`) |
| AUD-023 | Argon2 bounded semaphore implemented (`security.py:47` `_argon2_slots`, `argon2_max_concurrent` setting, `test_argon2_bound.py`) |
| AUD-024 | `BodyLimitMiddleware` streams request bodies and enforces the cap before buffering (`main.py:235`, `test_body_size_limit.py`) |
| AUD-025 | SECURITY_ARCHITECTURE corrected: real Argon2 params + CI dep scanning documented (merge `650185f` / pr-69) |
| AUD-027 | `migrate.sh` runs in a single transaction with an advisory lock (F-D-08) |
| AUD-028 | `/health` public cache header only when `detail != "full"` (`main.py:426`); detailed branch keeps `private, no-store` |
| AUD-029 | Missed-level recovery endpoint landed (F-B-02; DEC-7 approved) |
| AUD-030 | Frontend UX batch: session-restore retry, distinct conflict-dialog states, `team-points` key fix, submit flush check (commits `7b625d4`, `0b3ff25`, `526599a`) |
| AUD-031 | Dead frontend exports removed in PR #116 (commit `87eec1f`): `fetchRepoTree`/`RepoTreeResponse` (`api-levels.ts`) and the unused `PreFlightCheck` default wrapper deleted with zero remaining repo references; named `PreFlightCheckCard` retained (`Dashboard.tsx:33,140`) |
| AUD-035 | Frontend install aligned on `npm ci` in PR #116 (commit `399e3b7`): `README.md:62`, `docs/DEPLOYMENT_RUNBOOK.md:37`; source-hygiene carve-out reworded in `ci.yml` + `docs/CI_CD_PIPELINE.md` to match the job's real grep path list |
| AUD-036 | Deadline-writable drafts and armed-stage submissions closed (F-B-09/F-C-03) |
| AUD-037 | Empty-state copy points at the dashboard in PR #116 (commit `19145a9`): `Leaderboard.tsx:51`, `Results.tsx:84`; `scripts/docs_consistency_lint.py` now also bans retired-lobby wording in `docs/TERMS_OF_USE.md` (PR #116 review follow-up) |

External-audit claims closed without adoption (verified fixed/moot/refuted at HEAD, 2026-12-02): round-1 audit Bugs 2, 3, 5, 6, 7, 8, 9, 10 and both review findings (fixed — several were this round's AUD-012/018/023/024/025/028); the sha-f96eb5ca sweep's 25 fixed / 10 moot (old planted-defect challenge app) / 1 false positive (F-I-02) / 2 documented-intended; marina-wave1 M1..M35, fully adjudicated 2026-11-29 (26 fixed, 3 partial-fixed, 6 refuted/intentional; fixes live in `challenge-app/`, `npm test` 63/63); the F-A-06 unkeyed-SHA-256 chain remainder (new audit rows now use the keyed HMAC chain, `audit.py:70`); F-D-01 process supervision (container + systemd artifacts in commit `43125f`); F-D-06's reset guard (see AUD-011).

Full evidence per open item: see the area report under `frontend/`, `backend/`, `database/`, `integration/`, `qa/`, `cleanup/`, `architecture/`, `local-readiness/`. Decisions: `human-decisions-required.md` (owner answers, commit `238450f`) and `discovery/confirmed-decisions.md`. Remediation ordering: `remediation-roadmap.md`; exact fixes: `remediation/SOLUTIONS.md`; REM-numbered items: `docs/remediation/README.md`.
