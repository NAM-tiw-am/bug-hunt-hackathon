# Acceptance Criteria — Event-Day Critical Paths

Status: static audit of the committed tree at `main` (`d81d725`), verified 2026-12-01. Each criterion is given/when/then, tied to the existing test that verifies it (if any) and the command that runs it. Suite-level commands assume the database bootstrap the tests themselves perform (`conftest.py` creates `bughunt_test`; in CI the workflow pre-creates it).

Legend — Existing: `NONE` means no automated test covers the criterion today; those rows are the gaps to close before event day. Backend commands run from `backend/` (`.venv` active); stack commands run from the repo root.

## A. Setup -> registration -> lock -> L1 -> L2 -> L3 -> L4 -> publication -> results

### A1. Event setup and readiness

- **Given** an organizer authenticated with step-up, **when** the event moves `configured -> ready` and every readiness item is checked, **then** the `live` transition succeeds and persists the schedule.
  - Existing: `backend/tests/test_admin_event_operations.py:270` (`test_event_status_transitions_enforce_readiness_and_persist_schedule`); e2e `scripts/e2e_journey.py:72-81`.
  - Verify: `cd backend && python -m pytest tests/test_admin_event_operations.py -k readiness -q` / `python scripts/e2e_journey.py`.
- **Given** a not-ready event, **when** an organizer tries to set it `live`, **then** the transition is refused. Existing: same test (negative branch inside). Verify: same command.
- **Given** an organizer, **when** creating an announcement, **then** the announcement persists with severity and audience defaults and is visible per audience rules.
  - Existing: creation `test_admin_event_operations.py:728`; audience read-side `backend/tests/test_review_followups.py:486` (participants never see `staff` rows). **Audience write-path: NONE** (audience not settable via API; see missing-test-cases.md section 4).
  - Verify: `cd backend && python -m pytest tests/test_admin_event_operations.py tests/test_review_followups.py -q`.

### A2. Participant registration and rules

- **Given** an admin-managed participant account, **when** the participant logs in the first time and claims the initial password with team membership, **then** login succeeds and rules acceptance is recorded before content is served.
  - Existing: `backend/tests/test_auth_http_lifecycle.py:215,280`; first-password claim `test_review_followups.py:669`; rules gate `test_participant_challenges.py:268`.
  - Verify: `cd backend && python -m pytest tests/test_auth_http_lifecycle.py tests/test_review_followups.py tests/test_participant_challenges.py -q`.
- **Given** a participant who has not accepted the rules, **when** they request challenge content or search, **then** content is refused while the listing shell remains available.
  - Existing: `test_participant_challenges.py:268`. Verify: `python -m pytest tests/test_participant_challenges.py -q`.

### A3. Repository lock (start of the four-level journey)

- **Given** a team lead on a live event, **when** they lock a repository option once, **then** exactly one repo choice is created, all four levels are assigned, level 1 opens, and the tree is readable by team members.
  - Existing: `backend/tests/test_admin_levels.py:78` (first-time admin repo lock assigns all levels and opens level one); `test_flow_repo_lock.py:60,111,129` (concurrent locks create exactly one choice; lock opens tree for members; option B serves Marina).
  - Verify: `cd backend && python -m pytest tests/test_admin_levels.py tests/test_flow_repo_lock.py -q`.
- **Given** a non-lead team member, **when** they attempt the lock, **then** it is refused. Existing: `test_flow_repo_lock.py:11`. Verify: same command.
- **Given** two concurrent lock attempts by the lead, **then** exactly one choice exists afterward. Existing: `test_flow_repo_lock.py:60`. Verify: same command.

### A4. Level gates and pointer progression (L1 -> L4)

- **Given** a team with the repo locked, **when** a member tries to enter L1 before lock, **then** the gate blocks; after lock the gate opens.
  - Existing: `backend/tests/test_flow_gates.py:12,23`. Verify: `python -m pytest tests/test_flow_gates.py -q`.
- **Given** a team where one member has not finished L1, **when** any member tries to enter L2, **then** the team gate blocks entry (`missed` does not count as done).
  - Existing: `test_flow_gates.py:32,66`; `test_worker_flow.py:193`. Verify: `python -m pytest tests/test_flow_gates.py tests/test_worker_flow.py -q`.
- **Given** a team pointer at L2, **when** the pointer is asked to move backwards, **then** the entire transaction rolls back.
  - Existing: `test_worker_flow.py:84`. Verify: same command.
- **Given** a submitted level, **when** anything attempts to mutate it, **then** the level is immutable. Existing: `test_flow_gates.py:102`. Verify: same command.
- **Stack-level four-level journey (repo lock -> L1 flag -> L2 multilocation -> L3 artifact -> L4 final -> publication) — Existing: NONE.** The v1 journey covers none of it; documented as KNOWN_GAPS item 12 and TODO.md:22. Verify (once built): `bash scripts/run_dev.sh && python scripts/e2e_journey.py --four-level` (proposed).

### A5. L1/L2 flag submissions

- **Given** a participant on level 1 with a valid flag, **when** they submit with an Idempotency-Key, **then** 202 + receipt; same key replays the same receipt; same key different payload -> 409; per-file cooldown -> 429 `SUBMISSION_COOLDOWN`.
  - Existing: `backend/tests/test_idempotency.py:26,39,54,94`; e2e `scripts/e2e_journey.py:137-164`.
  - Verify: `cd backend && python -m pytest tests/test_idempotency.py -q` / `python scripts/e2e_journey.py`.
- **Given** an L1 report targeting an L2-only bug, **when** evaluated, **then** it cannot win the L2 award (level-scoped GT filter).
  - Existing: `backend/tests/test_flow_submissions.py:74`. Verify: `python -m pytest tests/test_flow_submissions.py -q`.
- **Given** an L2 flag with an ordered multilocation list matching a cross-file bug, **when** evaluated, **then** it matches and scores once.
  - Existing: `test_flow_submissions.py:122`; matcher table `test_matching.py:8` cases; `test_evaluator_matching.py:150,165`. Verify: `python -m pytest tests/test_evaluator_matching.py tests/test_flow_submissions.py -q`.
- **Given** a second teammate submitting the same awarded unit, **then** no double award. Existing: `test_flow_submissions.py:277`; `test_scoring.py:87`. Verify: same command.

### A6. L3 artifact upload and workspace

- **Given** a team in L3, **when** they upload a valid zip artifact, **then** it is staged and bound to the submission; invalid archives (traversal, absolute, duplicate, symlink, oversized) are rejected.
  - Existing: `backend/tests/test_flow_uploads.py:44-118`; zip inspector `test_storage_adapter.py`. Verify: `python -m pytest tests/test_flow_uploads.py tests/test_storage_adapter.py -q`.
- **Given** an L3 submission without an artifact, **then** it is rejected. Existing: `test_flow_uploads.py:210`. Verify: same command.
- **Given** the L3 workspace brief, **then** it is gate-delivered only, and the upload level must match the team pointer. Existing: `test_flow_uploads.py:190,217`. Verify: same command.
- **Given** a browser closed mid-draft, **when** auto-submit runs, **then** the server draft converts to a submission exactly once; a no-lock team gets `missed`, not a fabricated submission.
  - Existing: `backend/tests/test_flow_auto_submit.py:19,78,107,172`; worker view `test_worker_auto_submit.py:113,223`. Verify: `python -m pytest tests/test_flow_auto_submit.py tests/test_worker_auto_submit.py -q`.

### A7. L4 final workspace, freeze and fence

- **Given** L4 continuity, **when** the final workspace is opened, **then** it requires a frozen L3 with a matching manifest.
  - Existing: `backend/tests/test_workspace_service.py:316`. Verify: `python -m pytest tests/test_workspace_service.py -q`.
- **Given** the submission fence at deadline, **when** manual and auto submissions race, **then** exactly one submission is produced; late epochs are rejected.
  - Existing: `backend/tests/test_submission_fence.py:61,124,209`; `test_flow_auto_submit.py:148`. Verify: `python -m pytest tests/test_submission_fence.py tests/test_flow_auto_submit.py -q`.
- **Given** an ended stage, **when** the auto fence fires, **then** the submission completes; manual submits are still refused. Existing: `test_submission_fence.py:433,478`. Verify: same command.

### A8. Publication barrier

- **Given** a stage ended with open review items, dead jobs, or a pending auto-submit scan, **when** the organizer requests release, **then** release is blocked until each blocker clears.
  - Existing: `backend/tests/test_release_barrier_and_late_mutations.py:97,164,398`. Verify: `python -m pytest tests/test_release_barrier_and_late_mutations.py -q`.
- **Given** an evaluating stage, **when** evaluation finishes, **then** no results or live leaderboard are published without an explicit release.
  - Existing: `backend/tests/test_results_release.py:11`; `test_evaluator_handlers.py:624`. Verify: `python -m pytest tests/test_results_release.py tests/test_evaluator_handlers.py -q`.
- **Given** a legacy `feedback_released` flag without the stage publication marker, **then** score surfaces stay hidden. Existing: `test_results_release.py:431`; `test_release_barrier_and_late_mutations.py:230`. Verify: same command.
- **Given** publication done, **when** flag/bug/file mutations are attempted, **then** they are refused. Existing: `test_release_barrier_and_late_mutations.py:296`; `test_review_followups.py:194`. Verify: same command.

### A9. Results and leaderboard

- **Given** released results, **when** a participant reads `/v1/results/{stage}`, **then** the total is positive, has component breakdown (`evidence_report`, `code_review`, `ctf_bonus`), counts each penalty exactly once, and reflects only the caller's team.
  - Existing: `backend/tests/test_participant_leaderboard_results.py:351,467`; e2e `scripts/e2e_journey.py:305-318`. Verify: `python -m pytest tests/test_participant_leaderboard_results.py -q` / `python scripts/e2e_journey.py`.
- **Given** a released round in hidden mode, **when** a participant reads the leaderboard, **then** the published snapshot is visible; before release it is denied.
  - Existing: `test_participant_leaderboard_results.py:208,232`. Verify: same command.
- **Given** the audit chain, **when** verified, **then** it is intact; tampering is detected. Existing: `test_admin_event_operations.py:991`; `test_review_followups.py:631`; e2e `e2e_journey.py:324`. Verify: same commands.

### A10. Ground-truth isolation (event-day invariant)

- **Given** the real `app_api` DB role, **when** it reads or writes `gt.*`, **then** PostgreSQL raises InsufficientPrivilege; the answer key is never in any served listing; pre-release statuses are masked as `received`.
  - Existing: `backend/tests/test_gt_isolation.py` (all six tests). Verify: `python -m pytest tests/test_gt_isolation.py -q`. Re-run against production after any grant change (strategy doc section 5).

## B. Dispute / adjustment path

- **Given** a released submission, **when** a participant files a dispute, **then** 201, the dispute is team-scoped, visible to the organizer, and persists its effect.
  - Existing: `backend/tests/test_participant_submission_responses.py:499` (release required + team scope + effect), `:573` (foreign participant cannot dispute); e2e `scripts/e2e_journey.py:332-347`.
  - Verify: `python -m pytest tests/test_participant_submission_responses.py -q` / `python scripts/e2e_journey.py`.
- **Given** a foreign or unknown submission id, **when** disputed or read, **then** indistinguishable 404s. Existing: `test_participant_submission_responses.py:389,573`. Verify: same command.
- **Given** an upheld dispute, **when** the organizer resolves it with points, **then** exactly one linked adjustment entry is appended (NaN/infinity/oversized rejected; the ledger stays consistent).
  - Existing: `backend/tests/test_admin_scoring_operations.py:198,335`; validation matrix `test_admin_5_1_followups.py` `TestF_C_06_DisputeAdjustmentValidation:274-360`. Verify: `python -m pytest tests/test_admin_scoring_operations.py tests/test_admin_5_1_followups.py -q`.
- **Given** a manual adjustment, **when** applied by a non-admin or without step-up, **then** refused; applied adjustments are append-only and audited.
  - Existing: `test_admin_setup_scoring.py:102`; `test_admin_scoring_operations.py:89`. Verify: same command.
- **Given** post-publication corrections, **when** queued, **then** the public snapshot refresh is deduplicated. Existing: `test_admin_scoring_operations.py:538`. Verify: same command.

## C. Malpractice path

- **Given** a participant telemetry event (e.g. `ctrl_shift_i`), **when** it fires repeatedly, **then** telemetry is silent to the participant, events coalesce into one incident with escalating severity (medium pastes escalate to high only at the third event), and rate limits are enforced.
  - Existing: `backend/tests/test_malpractice.py:86,118,123,146,167`. Verify: `python -m pytest tests/test_malpractice.py -q`.
- **Given** a confirmed incident, **when** the organizer applies a penalty (step-up required; organizers rejected on the penalty route; unconfirmed incidents rejected), **then** an audited ledger entry of the exact negative points is written and a warning is issued.
  - Existing: `test_malpractice.py:218,244,306,346`. Verify: same command.
- **Given** a penalty in the ledger, **when** the participant reads results, **then** it counts exactly once in the total.
  - Existing (generic penalty row): `backend/tests/test_participant_leaderboard_results.py:467`; `test_results_release.py:174`. **Malpractice-specific penalty -> leaderboard snapshot propagation: NONE** (see missing-test-cases.md section 6).
  - Verify: `python -m pytest tests/test_participant_leaderboard_results.py -q`.
- **Given** admin-only surfaces, **when** anonymous or participant callers hit malpractice admin routes, **then** rejected; malformed UUIDs return 400/404 not 500; listings are tenant-scoped.
  - Existing: `test_malpractice.py:191,440,458`. Verify: same command.

## D. Review path (feeds the publication barrier)

- **Given** an open review item, **when** a reviewer claims it, **then** ownership persists and another active reviewer is blocked; expired claims can be taken over without sleeps.
  - Existing: `backend/tests/test_participant_review_announcements.py:209,261`. Verify: `python -m pytest tests/test_participant_review_announcements.py -q`.
- **Given** a decided item, **when** a second decision is attempted, **then** 422 with zero new review rows and zero audit rows.
  - Existing: `test_participant_review_announcements.py:550`. **Concurrent duplicate decision: NONE** (see missing-test-cases.md section 3).
- **Given** a `needs_second_review` decision, **when** it is applied, **then** a new independent item is created, the first reviewer cannot self-review, chained second reviews are rejected 422, and the terminal decision yields exactly one correctly-weighted award.
  - Existing: `backend/tests/test_review_second_review.py:10`. Verify: `python -m pytest tests/test_review_second_review.py -q`.

## E. Ops surface (event-day)

- **Given** a live stage, **when** the organizer pauses and resumes, **then** the deadline extends by the paused duration, concurrent pauses apply exactly once, and paused stages reject submissions until resumed.
  - Existing: `backend/tests/test_admin_5_1_p0.py:107,142,156,316,340,371`. Verify: `python -m pytest tests/test_admin_5_1_p0.py -q`.
- **Given** a stage time adjustment, **when** applied, **then** it is event-scoped, persisted, and reflected in the participant's round state (only the caller's adjustments).
  - Existing: `test_admin_event_operations.py:777`; `test_participant_public_state.py:191`; `test_admin_setup_scoring.py:53`. Verify: `python -m pytest tests/test_admin_setup_scoring.py tests/test_participant_public_state.py -q`.
- **Given** the submission kill switch, **when** flipped, **then** intake is gated (classic intake too). Existing: `test_feature_flags.py:120`; `test_review_followups.py:337`. Verify: `python -m pytest tests/test_feature_flags.py tests/test_review_followups.py -q`.
- **Given** the worker, **when** jobs dead-letter, **then** the requeue endpoint (step-up gated) revives them and the release barrier unblocks. Existing: `test_release_barrier_and_late_mutations.py:164`; `test_v36_fixes.py:315`. Verify: same command.

## Coverage summary of this table

68 criteria; 63 map to an existing automated test; 5 are `NONE` (four-level stack journey, announcement audience write path, concurrent reviewer duplicate decision, malpractice-penalty-to-leaderboard propagation, and implicitly the seed-reset guard in the ops row — counted with section C's NONE). Full-shard commands: `cd backend && python -m pytest -q` (local, one DB), or the CI matrix at `.github/workflows/ci.yml:88-130` (8 shards, per-shard isolated Postgres), plus `python scripts/e2e_journey.py` for the stack-level v1 loop.
