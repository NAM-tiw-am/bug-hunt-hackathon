> **Status update (2026-12-02, main @ 238450f).** Landed since this was written: AUD-001, AUD-002, AUD-005, AUD-010, AUD-011, AUD-012, AUD-014, AUD-015, AUD-016, AUD-018, AUD-019, AUD-020, AUD-023, AUD-024, AUD-025, AUD-027, AUD-028, AUD-029, AUD-030, AUD-036 (closure evidence in `../issue-registry.md`). Still current below: AUD-003, AUD-004, AUD-007 (approved, DEC-3), AUD-008, AUD-009, AUD-013, AUD-017, AUD-021, AUD-022, AUD-026, AUD-031..035, AUD-037. AUD-006's remedy changed per DEC-2: build real Option B GT instead of only blocking B. Remedies for the adopted AUD-038..042 live in root `TODO.md` and the REM register.

# SOLUTIONS — Exact Fixes for AUD-001..AUD-037

Round 2026-12-01, `origin/main` @ `2d0da04` + audit branch `audit/round-2026-12-01-e2e`. Every fix below was designed against the verified code at the cited lines. Implementation groups follow master prompt §11: **Group A** = safe autonomous (unambiguous, small, reversible), **Group B** = needs a product decision first (DEC-1..8 in `human-decisions-required.md`), **Group C** = needs explicit authorization (destructive/large).

Recommended order: G-AUD-001 → G-AUD-002 → G-AUD-003 → G-AUD-004 → (decisions DEC-1/2/3) → P1 fixes → P2/P3.

---

## P0 — AUD-001. Delete the fake admin password-reset twin

**Group A (safe, small).**

1. `frontend/src/App.tsx:40,45` — remove `AdminPasswordReset` import and its route element.
2. `frontend/src/pages/admin/AdminPasswordReset.tsx` — delete the file (0 other importers; verified this round).
3. `frontend/src/admin/store.tsx:348-360` — delete the localStorage token mint/validate helpers (`resetToken` state, `requestReset`/`completeReset` actions). Nothing else in the store consumes them.
4. `frontend/src/pages/admin/AdminLogin.tsx:59` — remove the "Forgot password?" link into the deleted flow.
5. `frontend/src/admin/data.ts` — no change (data seeds remain for the mock pages until DEC-1).

**Replacement behavior:** admins are seeded accounts (`backend/seed.py`, dev-only password). On a locked-out admin, the documented operator procedure is the organizer re-issues credentials via `POST /v1/admin/events/{event_id}/participants`-style provisioning or direct `psql` credential rotation per `docs/DEPLOYMENT_RUNBOOK.md` — write those two sentences into `docs/EVENT_OPERATIONS_PLAYBOOK.md` §admin access.

**Test:** `node --test` suite still 100/100; add a frontend test asserting `/admin/reset` route no longer exists (route table snapshot). **Acceptance:** no route or reference to AdminPasswordReset anywhere (`grep -r AdminPasswordReset frontend/src` → empty); admin login page shows no reset link.

---

## P0 — AUD-002. Make L3/L4 artifact submissions actually score points

**Group A (backend, ~half a day with tests). Root cause verified:** `evaluator_level.py:127-144` — for `kind='level_artifact'` the handler only creates a `review_items` row and sets `NEEDS_REVIEW`; it never creates `award_claims`, and `apply_review_outcome` (`evaluator.py:412-419`) pays only from `award_claims`. Also `admin.py:2088` rejects `functional_test`-kind submissions, making the 0.5-weight component unreachable.

**Fix (three edits):**

1. `backend/app/evaluator_level.py` — in the `level_artifact` branch, after the review-item insert, create award claims for the level's GT units:

```python
# after the review_items INSERT (evaluator_level.py:134-141)
units = session.execute(
    text("SELECT unit_id, points FROM gt.bugs WHERE level_no = :lvl"),
    {"lvl": sub["level_no"]},
).fetchall()  # gt.bugs is the level-scoped GT table read by the L1/L2 path
for unit_id, points in units:
    session.execute(
        text(
            "INSERT INTO app.award_claims (submission_id, award_unit_id, state) "
            "VALUES (CAST(:s AS uuid), :u, 'claimed') ON CONFLICT DO NOTHING"
        ),
        {"s": submission_id, "u": str(unit_id)},
    )
```
(Adjust column names to the actual `app.award_claims` schema used by `matching.py` — mirror `matching.py:170-175` exactly; the reviewer's `accept_full` then pays every unit through the existing `apply_review_outcome` loop.)

2. `backend/app/evaluator.py` — add the two missing decision branches next to the accept branches (~line 415):

```python
elif decision in ("duplicate", "reject_invalid"):
    # AUD-005 fix (see below) — revoke the prior auto-award for this submission
    session.execute(
        text("UPDATE app.award_claims SET state='revoked' "
             "WHERE submission_id = CAST(:sid AS uuid) AND state='awarded'"),
        {"sid": submission_id},
    )
```
and write the revocation into the ledger with a negative entry via the existing `add_ledger_entry(reason_code='REVIEW_DUPLICATE'/'REVIEW_INVALID')` so the append-only ledger stays consistent (same pattern `admin_malpractice.py` penalty uses).

3. `backend/app/routers/admin.py:2088` — widen the kind gate:
`if sub["kind"] not in ("bug_report", "level_report", "level_artifact", "functional_test"):` and extend the kind filter in the error message accordingly. This makes `record_test_results` usable for L4 test/doc artifacts.

**Tests (backend/tests/):**
- `test_evaluator_level_artifact.py` (new): seed → submit L3 artifact → drain worker → reviewer `accept_full` → assert `app.score_ledger` has rows > 0 for the team and `GET /v1/levels/3/team-score` > 0.
- Extend: reviewer `duplicate` → prior auto-award revoked, ledger delta negative, team score drops.
- `test_admin_record_test_results.py`: functional_test kind accepted (200), level_artifact accepted.

**Acceptance:** L3/L4 accepted artifacts produce non-zero scores in results breakdown; `functional_test` component appears in `by_component` after admin records results; ledger audit chain still verifies (`e2e_journey.py` "audit hash chain intact" check stays green).

---

## P0 — AUD-003. Route the real Participants page; quarantine the mock twin

**Group A for the routing fix; Group B for the mock-twin fate (DEC-1).**

1. `frontend/src/App.tsx:31,174` — replace `import AdminParticipantsTeams from './pages/admin/ParticipantsTeams'` with the real `Participants.tsx` import and route `participants` → `<AdminParticipants />`. The real page already exists, is complete, and calls the API (`Participants.tsx:196` → `POST /v1/admin/events/{id}/participants`); it has zero importers today.
2. Delete `frontend/src/pages/admin/ParticipantsTeams.tsx` (verify no other importers first: `grep -r ParticipantsTeams frontend/src` → only App.tsx).
3. Remaining mock pages (Scoreboard, Evaluations, Malpractice, NotificationCentre, EventConfig, AdminAccounts) — pending DEC-1; interim hardening (Group A, do now): in `frontend/src/admin/store.tsx:123-140`, gate `seedWorkspace()` on `import.meta.env.DEV` so production builds get an EMPTY mock store — a mock page then shows empty states, not fake teams. One-line change:

```ts
const seed = import.meta.env.DEV ? seedWorkspace() : emptyWorkspace()
```

**Tests:** existing `node --test` admin store tests updated for the DEV gate; route test asserting `/admin/participants` renders the API-backed page (mock `api()` calls, assert fetch happens). **Acceptance:** `grep -rn "Segfault Saints" frontend/src` only matches dev-gated code; `/admin/participants` shows real seeded teams against a running stack.

---

## P0 — AUD-004. Wire the four-level bootstrap family into the admin UI

**Group A (the backend exists and is tested; this is frontend wiring, ~2-3 h).**

Add a "Four-level setup" section to the real admin Setup page (`frontend/src/pages/admin/Setup.tsx`, after stage creation at :155) calling in order:
1. `POST /v1/admin/events/{event_id}/levels/bootstrap` — `admin_levels.py:235`
2. `POST /v1/admin/events/{event_id}/repo-options` — `admin_levels.py:133`
3. team locks happen participant-side; the organizer tools `POST /admin/teams/{team_id}/repo-lock` (`admin_levels.py:40`) and `POST /admin/jobs/auto-submit` go on the Dashboard next to stage controls (Dashboard.tsx:242 pattern), and `GET .../progress` (`admin_levels.py`) renders the existing progress matrix.

Use the established page conventions: `api()` from `lib/api-levels.ts`, action + reason body where the backend requires it, error surfaces from the shared `ErrorState`. Verify each payload against the router's `BaseModel` before writing the form (same discipline as the contract matrix in `integration/api-frontend-contracts.md`).

**Tests:** frontend test mocking the four endpoints, asserting the wizard calls them in order; backend side is already covered by `tests/test_admin_levels*.py`. **Acceptance:** on a fresh seeded event, an organizer can produce the four level stages from the UI alone (this round that required running `seed.py`).

---

## P1 — AUD-005. Reviewer `duplicate` / `reject_invalid` become real ledger operations

Covered by edit 2 of AUD-002 (single `apply_review_outcome` change serves both). **Test** there covers revocation; **acceptance:** a duplicate decision on an auto-awarded L1 flag lowers the team total and writes a revocation ledger row; `reject_invalid` same. If you prefer the softer option (keep prior award, log only), that is DEC-6-adjacent — flagged in `human-decisions-required.md` Q6 note.

## P1 — AUD-006. Option B is unscoreable — do not let teams lock it

**Group B (DEC-2).** Interim hardening (Group A, do now regardless of DEC-2): `backend/app/routers/levels.py:588-589` — when resolving options, skip options whose GT bug set is empty for the event's challenge version, so the lock endpoint returns `REPO_ALREADY_LOCKED`-style guidance instead of letting a team lock a 0-point tree. Concretely, in `_public_repo_options` (used by level content) and in the repo-lock option lookup (`levels.py:614-620`), filter:

```python
option  = ... existing query ...
if option is not None and _gt_unit_count(event_id, option["challenge_version_id"]) == 0:
    option = None   # AUD-006: unscoreable options are not lockable
```
with `_gt_unit_count` a small SELECT count on the GT tables (mirror how `matching.py` resolves units). **Acceptance:** on the current seed, `POST /v1/team/repo-lock {option:"B"}` returns the "Unknown repository option"/validation error; UI shows only Option A until DEC-2 lands real B GT.

## P1 — AUD-007. Rewrite participant docs to the four-level flow

**Group B (content, DEC-3) — the rewrite itself is then Group A.** `docs/PARTICIPANT_HANDBOOK.md`: delete the leaked worked example (lines 117-134), rewrite the journey sections (79-140) around lock → L1 flags → L2 cross-file → L3 repair+side-quests → L4 tests/docs → publication; update `RULES_MD` in `backend/seed.py:324+` to match so `/rules` serves the same text; sweep `docs/COMPETITION_RULES.md:82-108` (report-desk caps no longer apply) and the retired-Lobby references in `docs/PRODUCT_SPEC_WEBSECTIONS.md:200-227`. **Acceptance:** no doc references `/app/workspace` lobby, report-desk caps, or the worked example; `/rules` text and handbook agree (diff them in CI — add a docs-consistency grep to the existing CI docs job).

## P1 — AUD-008. Stop dropping announcement `audience`

**Group A (two-line backend + zero frontend change — the FE already sends it).** `backend/app/routers/admin.py:2226-2228`:

```python
class AnnouncementIn(BaseModel):
    severity: str = Field(default="info", pattern="^(info|warning|critical)$")
    body: str = Field(min_length=3, max_length=1000)
    audience: str = Field(default="all", pattern="^(all|participants|staff)$")  # AUD-008
```
and pass `audience=body.audience` into the INSERT a few lines below (the `app.announcements` table already stores `audience` — the read side at `announcements.py:70` filters on it). **Test:** extend the existing announcement suite: create with `audience='staff'` → participant `GET /v1/announcements` does not see it, staff does. **Acceptance:** the Dashboard selector (Dashboard.tsx:473-479) round-trips.

## P1 — AUD-009. `/v1/config` + `/v1/state` on pure four-level events

**Group A. Runtime-confirmed defect this round.** `backend/app/routers/state.py:84,136` — both queries filter `st.kind <> 'level'`, so a level-only event has no "current stage" row and `/v1/config` 404s (LevelWorkspace.tsx:95 reads `runner_enabled` from it). Replace the filter with a preference ordering (non-main stage wins when present, else the live level stage):

```sql
WHERE e.status IN ('ready','live','closed','finalized')
ORDER BY (st.kind <> 'level') DESC,
         CASE st.status WHEN 'active' THEN 0 WHEN 'armed' THEN 1 ELSE 2 END,
         st.ordinal DESC
LIMIT 1
```
(keep the existing tenant clause). Apply the identical change at both sites (:84 round selector, :136 config selector). **Test:** new `test_state_level_only_event.py` — create event + only kind='level' stages (active L1), call `GET /v1/config` → 200 with `runner_enabled` present; same for `/v1/state`. **Acceptance:** four-level journey log no longer depends on the seeded 'main' stage for config; `LevelWorkspace` config fetch returns 200 on a level-only event.

## P1 — AUD-010. Promote the four-level stack journey to a maintained e2e

**Group A.** `scripts/four_level_journey.py` (committed on the audit branch) — finish it:
1. Replace the `/v1/admin/jobs?status=` polling (404s — endpoint never existed) with `/v1/admin/system/health` job-depth fields (verified present) and a proper "quiet" predicate.
2. Between `evaluate` and `release`, loop: drain review queue → poll system health → retry release up to N times with backoff (the REM-006 barrier legitimately waits for the last decision to land; my current run left a 1-item timing gap — 104/130 with all review items closed in DB at the end).
3. Assert `GET /v1/results/{sid}` returns `released: true` and `total > 0` (after AUD-002, L3/L4 totals too), leaderboard rows > 0.

Wire into CI as a new shard job after the existing e2e job (mirror `ci.yml`'s e2e block: boot API+worker against the service DB, run script, upload log). **Acceptance:** journey exits 0 with all checks green in CI; the shipped four-level flow finally has a stack-level test (KNOWN_GAPS item 12 closed).

## P1 — AUD-011. Mechanical guard on `seed.py --reset`

**Group A (≤20 lines).** `backend/seed.py:383` — at the top of `main(reset)`:

```python
if reset:
    env = os.environ.get("ENVIRONMENT", "development")
    dsn = os.environ.get("DATABASE_URL_APP", "")
    if env == "production" or "prod" in dsn.lower():
        sys.exit("refusing --reset against a production environment (AUD-011)")
    if os.environ.get("BHCTF_ALLOW_RESET") != "1":
        sys.exit("seed --reset truncates all event data; set BHCTF_ALLOW_RESET=1 to confirm")
```
`ci.yml:298` and the local runbook then export `BHCTF_ALLOW_RESET=1` explicitly (one-line change each). **Test:** unit test invoking `main(reset=True)` without the env var exits with the message; with it, proceeds (existing seed tests already reset — they set the var in conftest). **Acceptance:** bare `python3 seed.py --reset` refuses; documented in README quickstart.

## P1 — AUD-012. Stop persisting the access token to localStorage

**Group B-lite (DEC-5) but the minimal fix is Group A.** `frontend/src/lib/api.ts:90` (`writeAuthBroadcast` → `localStorage.setItem`) called at :158 on every refresh; no `removeItem` anywhere. Minimal, honest fix (no backend change): drop the localStorage write; keep the in-memory token + `BroadcastChannel` signal so other tabs fetch their own session via refresh; accept re-login on full page reload (document it), OR adopt the fuller cookie-transport option in DEC-5. Also add a one-time migration: on boot, if the legacy key exists, remove it. **Acceptance:** after login, `localStorage` contains no access-token key; tabs still share session via the channel; `node --test` auth suite green.

---

## P2 — compact solutions (AUD-013..030)

| ID | Fix (one line each; details in area reports) | Group |
| --- | --- | --- |
| AUD-013 | Split `jwt_secret` into per-purpose keys via `security.py` keyring (derive `jwt_a`, `fernet`, `receipt_hmac`, `flag_hmac`, `ip_hmac` from one master with HKDF labels); rotation = new master + re-derive | B (auth change) |
| AUD-014 | Add rate limit + `SELECT ... FOR UPDATE` on refresh row; write audit entry on reuse-revocation (`auth.py:300-435`) | A |
| AUD-015 | Move diff/artifact I/O out of the stage-lock: compute diff before `FOR UPDATE` or post-commit (`auto_submit.py:207-213`) | A |
| AUD-016 | `connect_args={"options": "-c statement_timeout=15000 -c idle_in_transaction_timeout=30000 -c lock_timeout=10000"}` on both engines (`db.py:39`) | A |
| AUD-017 | Move `_validate_flag`/diff helpers from `routers/levels.py` into a `app/services/level_submission.py`; routers and `auto_submit.py:30` import from there (REM-050) | A |
| AUD-018 | Decide 65 vs 85 (DEC-4); update `TESTING_STRATEGY.md:139` + `CI_CD_PIPELINE.md:46` to the enforced number | B |
| AUD-019 | Docs: 8 shards not six; dedupe `test_malpractice.py`/`test_virtual_paths.py` shard double-assignment in `ci.yml:88-130` | A |
| AUD-020 | Dead-scoring job handler: release-barrier preflight treats `dead` jobs as blockers; participant card reads stage status not job state (`levels.py:776-781`) | A |
| AUD-021 | After malpractice penalty, enqueue `refresh_leaderboard` (`admin_malpractice.py:530-545`) | A |
| AUD-022 | Ignore client `level_no` when pointer disagrees: use pointer-derived level (`evaluator_level.py:178-182`) | A |
| AUD-023 | Delete false Argon2 semaphore comment; implement or drop `max_concurrent_requests_per_user` (`security.py`) | A |
| AUD-024 | Stream-count upload size (chunked read, reject at >512 KiB before buffering) in the admin upload route | A |
| AUD-025 | Docs-drift batch: Argon2 params (`config.py:59-61`), dep-scan exists (`ci.yml:69-75,330`), Landing "Ten planted defects" → "22 award units" (`Landing.tsx:248`) | A |
| AUD-026 | Decide tenant-scoped email uniqueness (migration + drop global unique) — flag as DEC follow-up | B/C (migration) |
| AUD-027 | Wrap migration files in BEGIN/COMMIT; add drop-guard to 0002 trigger (`scripts/migrate.sh`) | A |
| AUD-028 | Split `/health` public/staff fields (omit pool detail for non-staff callers) | A |
| AUD-029 | Add step-up organizer endpoint to mark a missed level done (pointer advance via `flow.py:133-141`) — Q7/DEC-7 | B |
| AUD-030 | Frontend UX batch per `frontend/ux-and-interaction-issues.md`: session-restore collapse, conflict-dialog state, `['team-score']` key, submit flush check | A |

## P3 — AUD-031..037

Dead exports sweep (`cleanup/removal-candidates.md` lists all 8 with importers), stale "0016" comments, `load_test.py` docstring, `run_dev.sh` `head` exit-status fix, README npm→`npm ci`, deadline-writable drafts guard, Lobby copy references — all Group A, one cleanup PR, tests = existing suites unchanged.

---

## Verification loop for every fix

1. `pytest backend/tests -q` (must stay 695+ green, plus each new test).
2. `npm run build && npx oxlint && npm test` in `frontend/`.
3. `python3 scripts/e2e_journey.py` → 96/96 at the audited commit (46 v1-loop plus 50 four-level; on the split stack the CI job runs under its capability-based name "Backend e2e journey (live stack)" (renamed 2026-12-04 because hardcoded counts drift as checks are added; the branch-protection required-check string was flipped to the new name the same day, per the ci.yml note), running 105 participant-journey checks plus 177 four-level checks per the EXECUTIVE-SUMMARY recorded run).
4. `python3 scripts/four_level_journey.py` → green after AUD-010 completion.
5. Update `docs/audit/issue-registry.md` status per item (open → fixed → verified) with the evidence line, per master prompt §11.
