# Issue Registry — Round 2026-12-01 (re-verified 2026-12-02; partial sweep 2026-12-04)

Consolidated live register. Originally built from the nine area reports of round 2026-12-01 (baseline `2d0da04`); re-verified on 2026-12-02 at fork `main` @ `238450f` (upstream fixes through `43125fc`, plus the owner's human approvals in commit `238450f`). Findings that were fixed were removed from the open lists into the closure table below with their landing evidence; every open item below was re-verified against the current tree this pass. **Sweep 2026-12-04 (branch `fix/admin-no-demo-data`, against `main` @ `951ea18`):** the admin-console rows AUD-003/AUD-004 and the landed-in-#97 rows AUD-008/AUD-009 were re-verified against current source and moved into the closure table; the remaining rows are unchanged by that sweep.

The prior external audit trees (`codebase-f9f0769f/`, `sha-f96eb5ca/`, `marina-wave1/`) were claim-verified and removed: every still-open claim that is unique — not already covered below — was adopted as AUD-038..042; everything else in them was verified fixed, moot, refuted, or already covered by this round. Their text stays retrievable from git history (dataset `findings_all.json` = blob `6145b346cf395d252d98d55fe2bf2ec9ce846e37`).

Status "open" unless noted. IDs are AUD-*; adopted items carry their source in parentheses.

## P0 — critical blockers

*(Empty as of the 2026-12-04 sweep: AUD-003 and AUD-004, the two open P0 rows of the 2026-12-02 re-verification, closed with the merged admin-console work; see the closure table.)*

## P1 — major

| ID | Finding | Location | Status |
| --- | --- | --- | --- |
| AUD-006 | Option B unscoreable (`GT_BUGS_B = []`, re-verified `seed.py:286`). Owner DENIED shipping Option A only (DEC-2): both repository options are core to the event, so Option B must gain planted defects + GT + hidden tests before 6 Dec; the unscoreable-option lock guard stays until B is scoreable | `seed.py:283-286`, repo-lock in `levels.py` | open (DEC-2: prepare both) |
| AUD-007 | Handbook/rules still teach the retired v1 flow and the handbook worked example leaks a real planted-defect answer; rewrite approved by owner (DEC-3). Re-verified: `docs/PARTICIPANT_HANDBOOK.md` still headed "v1 draft for organizer review, 2026-11-22" | `docs/PARTICIPANT_HANDBOOK.md`, rules text in `seed.py` | open (DEC-3: approved) |
| AUD-038 | (adopted; REM-002 / round-1 audit Bug 1) Participant API process still holds the GT credential; the evaluator/GT process split is deployment wiring — the new `Dockerfile`/`docker-compose.yml`/`deploy/systemd/` artifacts (commit `43125f`) exist but the split is not wired, and the readiness item only checks the DB grant | `db.py:47-61`, `main.py`, `deploy/`, `seed.py` readiness | open |

## P2 — moderate

AUD-026 cross-tenant email uniqueness is global, not tenant-scoped (re-verified `0001_init.sql:519` `ix_app_users_email ON app.users (email)`; still open). *(The 2026-12-04 sweep re-verified and closed the other P2 rows: AUD-013, AUD-017, AUD-021, AUD-022, AUD-039, AUD-040 and AUD-042; see the closure table.)*

## P3 — minor

AUD-031 dead exports (`fetchRepoTree` at `api-levels.ts:333` has no callers; `PreFlightCheck` default export unused); AUD-032 stale "migration 0016" comments (`workspace_submissions.py:26`, `seed.py:420` — no 0016 exists, it was renumbered 0011); AUD-033 `scripts/load_test.py:11` docstring claims it appends to `docs/LOAD_TEST_REPORT.md` but the script never writes it (re-verified); AUD-034 `scripts/run_dev.sh:43` health-check exit status comes from `head`; AUD-035 README says `npm install` where CI pins `npm ci` (`README.md:62`); AUD-037 Results/Leaderboard empty-state copy still points participants at a "Lobby" that no longer exists; AUD-041 (adopted; F-H-04/06/F-J-12) event flag plaintexts (dev seed flag + sidequest plaintexts) are committed — regenerate all flags at packaging time and keep real event flags out of the repo.

## Closed this round (removed from the open lists; landing evidence)

| ID | Closure evidence |
| --- | --- |
| AUD-003 | Closed by the merged admin-console pass: PR #104 (`admin-panel`, merge `bc90385`, 2026-12-04) routed `/admin/participants` to the API-backed `Participants.tsx` and `/admin/event-config` to the real `Setup.tsx`, deleted the mock twins and the localStorage store (`admin/store.tsx`, `admin/data.ts`, `admin/types.ts`, `admin/scoring.ts`, `admin/csv.ts`, `EventConfig.tsx`, `ParticipantsTeams.tsx`, `CsvImportWizard.tsx`), purged `bhctf.admin.workspace.v1` on shell mount, and rebuilt Overview/Infrastructure/AdminAccounts/NotificationCentre on real API queries. PR #97 (merge `2e57a57`, same day) kept the rewritten `Evaluations.tsx`. Verified against current source 2026-12-04 (branch `fix/admin-no-demo-data`); the removal is pinned repo-wide by `frontend/tests/render/admin_demo_store_removal.test.mjs` (9 checks: the nine deleted files stay gone, zero references to the removed modules, purge-only storage key, `/admin/event-config` mounting the real Setup page, sidebar targets all mounted routes, and no demo/sample markers rendered by the four remaining pages with their API query contracts pinned) |
| AUD-004 | Closed by PR #104 (Setup bootstrap button) plus PR #97 (merge `2e57a57`): `LevelOperationsSection` in `frontend/src/pages/admin/Dashboard.tsx` (helpers :1260-1283, section :1300) calls `POST /v1/admin/events/{id}/levels/bootstrap`, `POST /v1/admin/events/{id}/repo-options` (step-up), `POST /v1/admin/teams/{id}/repo-lock`, `POST /v1/admin/jobs/auto-submit` and renders the team progress matrix from `GET /v1/admin/events/{id}/progress`; render-pinned by `frontend/tests/render/admin_levels_ops.test.mjs`. Verified in source 2026-12-04 |
| AUD-008 | Landed in PR #97 (merge `2e57a57`): `AnnouncementIn.audience` is a validated `Literal["all","participants","staff"]` persisted in the announcement INSERT and audited (`backend/app/routers/admin.py` announcement handler); `/v1/state` `announcements_version` is audience-scoped (`backend/app/routers/state.py`); regression tests in `backend/tests/test_participant_review_announcements.py`. Verified in source 2026-12-04 |
| AUD-009 | Landed in PR #97 (merge `2e57a57`): shared `_level_fallback_stage()` (`backend/app/routers/state.py:75`) serves both `/v1/state` (`:149`) and `/v1/config` (`:238`) so a level-only event keeps a current stage; level-only tests in `backend/tests/test_participant_public_state.py`. Verified in source 2026-12-04 |
| AUD-013 | Per-family key derivation landed (`backend/app/security.py::family_key_version`, `security_<family>_key_version` settings at `:137-143`, HKDF family labels in `key_material`); rotation recipes in `docs/SECURITY_ARCHITECTURE.md` §1; regression tests in `backend/tests/test_per_family_rekey.py`. Same closure as TODO §5 F-A-02 (2026-12-02). Verified in source 2026-12-04 |
| AUD-017 | The shared submission helpers moved out of the router into `backend/app/level_submission.py`; `backend/app/auto_submit.py:30` now imports `MAX_LOCATIONS`/`FlagIn`/diff+validate helpers from `level_submission`, not `routers/levels.py` (grep over `auto_submit.py`/`worker.py` for a router import: zero hits). Verified in source 2026-12-04 |
| AUD-021 | `apply_penalty` triggers the published-leaderboard refresh inside the caller's transaction: `refresh_public_snapshot_if_published` (`backend/app/routers/admin_malpractice.py:19` import, `:568` call) enqueues a deduplicated `refresh_leaderboard` job (guarded on the publication marker in `backend/app/snapshot.py`); the worker rebuilds the snapshot. Verified in source 2026-12-04 |
| AUD-022 | `backend/app/evaluator_level.py` derives `level_no` only from the joined `st.ordinal AS stage_ordinal` and fails closed with `ValueError` on a non-level stage (`:45`, `:157-160`); no client-influenced fallback remains. Verified in source 2026-12-04 |
| AUD-039 | Migration `backend/migrations/0024_app_api_grant_normalize.sql` runs after all `GRANT ALL` in `migrate.sh` order and re-grants only the DML quartet; `seed.py --reset` clears `audit.entries` on the privileged admin connection; guard tests in `backend/tests/test_seed_reset_safety.py`. Same closure as TODO §4 F-D-06/07 (stale-item correction 2026-12-04). Verified in source 2026-12-04 |
| AUD-040 | Migration `backend/migrations/0025_event_scoped_flow_uniqueness.sql` re-keys the 0003 uniqueness targets on `(event_id, ...)`; landed with PR #93 per TODO §"Review-added issues". Verified in source 2026-12-04 |
| AUD-042 | The zero-dep render harness landed in PR #97 (merge `2e57a57`): `frontend/tests/render/harness.mjs` (SSR renderToString + query-contract pins + grepSrc) with 18 render test files at the merge (15 SSR-tier suites plus a 3-suite real-DOM client tier under `tests/render/client/`, happy-dom); branch `fix/admin-no-demo-data` adds `admin_demo_store_removal.test.mjs` for 19 (counted 2026-12-04); runs in `npm test` (`node --test`, 223 tests green on the branch). Verified in source 2026-12-04 |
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
| AUD-036 | Deadline-writable drafts and armed-stage submissions closed (F-B-09/F-C-03) |

External-audit claims closed without adoption (verified fixed/moot/refuted at HEAD, 2026-12-02): round-1 audit Bugs 2, 3, 5, 6, 7, 8, 9, 10 and both review findings (fixed — several were this round's AUD-012/018/023/024/025/028); the sha-f96eb5ca sweep's 25 fixed / 10 moot (old planted-defect challenge app) / 1 false positive (F-I-02) / 2 documented-intended; marina-wave1 M1..M35, fully adjudicated 2026-11-29 (26 fixed, 3 partial-fixed, 6 refuted/intentional; fixes live in `challenge-app/`, `npm test` 63/63); the F-A-06 unkeyed-SHA-256 chain remainder (new audit rows now use the keyed HMAC chain, `audit.py:70`); F-D-01 process supervision (container + systemd artifacts in commit `43125f`); F-D-06's reset guard (see AUD-011).

Full evidence per open item: see the area report under `frontend/`, `backend/`, `database/`, `integration/`, `qa/`, `cleanup/`, `architecture/`, `local-readiness/`. Decisions: `human-decisions-required.md` (owner answers, commit `238450f`) and `discovery/confirmed-decisions.md`. Remediation ordering: `remediation-roadmap.md`; exact fixes: `remediation/SOLUTIONS.md`; REM-numbered items: `docs/remediation/README.md`.
