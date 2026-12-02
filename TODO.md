# TODO

**Status:** open work list, current as of 2026-12-02 after merging upstream `main` through `32cc1bc` (fork rewrite base `238450f`). This pass removed every completed item — landing evidence lives in `docs/audit/issue-registry.md`'s closure table and the commit history — plus the local-environment-only note and the superseded audit trees (`docs/audit/codebase-f9f0769f/`, `sha-f96eb5ca/`, `marina-wave1/`; their unique still-open claims were adopted into the registry as AUD-038..042). Check items off here in the same commit that fixes them; append new audit findings here. Upstream's 2026-12-02 TODO additions (subpar observations §4 and the DB-robustness plan DB-1..DB-8) were adjudicated on merge: DB-1/2/3/6/7 verified already fixed at HEAD, DB-5 and DB-8 map to AUD-039 and AUD-013, and the genuinely-open DB-4 remainder is appended to §4 below.

The REM register in `docs/remediation/README.md` (with `scripts/findings/REM-*.json`) remains the register of record for REM-numbered items.

## 1. P0 — the admin console's second face

- [ ] **AUD-003: route the real Participants page and gate the mock twin.** `App.tsx:183` still serves the placeholder twin; the API-backed `Participants.tsx` has zero importers; the six mock surfaces read the localStorage store with no DEV gate (`admin/store.tsx:142,167`).
- [ ] **AUD-004: wire the four-level bootstrap family into the admin UI** (`admin_levels.py:40,133,235` — still zero frontend callers, re-verified 2026-12-02).

## 2. Owner-approved decision work (answers in commit `238450f`; distilled in `docs/audit/discovery/confirmed-decisions.md`)

- [ ] **AUD-006 / DEC-2 (denied — both options are core to the event): build real Option B content** — plant defects + GT + hidden tests for the Marina clean tree, certify A/B parity, keep the unscoreable-option lock guard until B is scoreable.
- [ ] **AUD-007 / DEC-3 (approved): rewrite handbook + rules to the four-level flow**, delete the leaked worked example, and keep `/rules` and the handbook in lockstep (fold in the DEC-7 missed-level recovery sentence).
- [ ] **DEC-6 (approved, with the owner's requirement that role abilities/limits be easy to change in code via a YAML or JSON file): make the role matrix data-driven**, then scope review claim/decide to reviewers (organizer/admin monitor-only) and add the organizer-403 test.

## 3. P1 — event-day essentials

- [ ] **AUD-008: announcement `audience` on the write path** (`admin.py:2273-2281` — the INSERT drops it; the read side already filters).
- [ ] **AUD-009: `/v1/config`+`/v1/state` level filter** — include level stages (preference order) so level-only events do not 404 (`state.py:84,150`).
- [ ] **AUD-038 / REM-002: evaluator-GT process split** — wire the separate privileged runtime into the new `Dockerfile`/`docker-compose.yml`/`deploy/systemd/` artifacts and extend the readiness checklist beyond the DB grant.

## 4. P2 — hardening and correctness

- [ ] AUD-013: per-family key derivation / re-key path for `jwt_secret` (F-A-02).
- [ ] AUD-017: move the level-submission helpers out of `routers/levels.py` (REM-050) so the worker stops importing router internals.
- [ ] AUD-021: refresh the published leaderboard snapshot after a malpractice penalty.
- [ ] AUD-022: derive `level_no` from the team pointer, not the client payload.
- [ ] AUD-026: decide tenant-scoped vs global email uniqueness (needs a migration).
- [ ] AUD-039: F-D-06/07 remainder — least-privilege grants for `app_api` (drop TRUNCATE), a non-trigger ledger protection (or an explicit policy), and `--reset` clearing `audit.entries` (or a privileged reset path).
- [ ] AUD-040: new migration adding `event_id` to the 0003 uniqueness keys.
- [ ] AUD-042: React render-test harness for the participant workspace fixes.
- [ ] **DB-4 remainder (upstream's consolidated DB-robustness plan, `docs/audit/database/database-audit.md` §6):** add the `gt.gt_revisions` FK + `(challenge_version_id, revision_no)` unique, the missing FKs on the 0019 execution plane (`execution_jobs.team_id`/`worker_id`, `execution_leases.worker_id`, `execution_results.lease_id`), and a status index on `review_items`. The plan's other sub-items are already covered (AUD-026, AUD-039, AUD-040) or verified fixed at HEAD (DB-1 timeouts, DB-2 lock scope, DB-3 terminal-state, DB-6 migrations, DB-7 upload read).

## 5. P3 — polish

- [ ] AUD-031 dead-exports sweep; AUD-032 stale "0016" comments; AUD-033 `load_test.py` docstring; AUD-034 `run_dev.sh` health-check exit status; AUD-035 README `npm ci`; AUD-037 Lobby copy references.
- [ ] AUD-041: regenerate event flags at packaging; keep real event flags out of the repo.
- [ ] Confirm the auto-submit paused-stage scan policy (F-B-03 remainder) and finish the full streaming-counter slice deferred with the body-size fix.

## 6. Explicitly closed by later work (do not redo)

Verified fixed, superseded by documented decisions, or moot at HEAD: the stale audit's F-A-01, F-A-03, F-A-06 (keyed HMAC chain live, `audit.py:70`), F-A-07, F-A-16, F-A-17, F-A-25, F-B-01, F-B-02, F-B-04, F-B-05 partial (substring aliases kept as a documented choice), F-B-06, F-B-09, F-C-01, F-C-02, F-C-03, F-C-05, F-C-06, F-C-07, F-C-08, F-C-10, F-C-14, F-D-01 (container + systemd artifacts, `43125f`), F-D-02, F-D-03, F-D-06 reset guard (`9988ba3`), F-D-08, F-E-01, F-E-02, F-I-01, F-I-02 (false positive), F-F-01..F-F-08, F-G-01..F-G-17, the whole F-H challenge-app cluster, round-1 audit Bugs 2, 3, 5, 6, 7, 8, 9, 10 and both review findings, marina-wave1 M1..M35 (adjudicated 2026-11-29, fixes live in `challenge-app/`), and registry items AUD-001, AUD-002, AUD-005, AUD-010, AUD-011, AUD-012, AUD-014, AUD-015, AUD-016, AUD-018, AUD-019, AUD-020, AUD-023, AUD-024, AUD-025, AUD-027, AUD-028, AUD-029, AUD-030, AUD-036 (closure evidence in `docs/audit/issue-registry.md`). Do not reopen without new evidence.
