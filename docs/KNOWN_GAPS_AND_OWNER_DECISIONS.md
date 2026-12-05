Status: created 2026-11-25 for the four-level event flow branch; updated
2026-11-28 for the challenge expansion

# Known Gaps and Owner Decisions

Everything the four-level flow needs that cannot be decided by an agent.
Each item lists whether it blocks marking the event READY (the readiness
checklist in the admin console and `docs/ONE_SHOT_ACCEPTANCE_CRITERIA.md`
enforce the blocking ones).

## Deviation recorded with the expansion (2026-11-28)

- The spec's tree layout (section 2.3) places `agent/` and `REPAIR_SET.md`
  inside the participant tree. The repo file routes gate by level number
  only, so in-tree workspace materials were readable from Level 1 - a
  content leak the review confirmed. They are now excluded from the
  generated tree and delivered through the level-gated Level 3 brief
  (`organizer/l3-workspace-brief.md`, embedded in the Level 3 explain text).
  Accepting this layout change is the recorded owner decision; the spec
  sections 2.3/6.1 should be amended accordingly at the next spec revision.

## Landed in the challenge expansion (2026-11-28)

- The level-scoped ground-truth filter (former gap 2 dependency) is in:
  `gt.gt_bugs.level` (migration 0010), seeded from the generated manifest and
  filtered in `evaluator_level._candidates_for_version`. The expanded Option A
  catalog (22 award units) can be seeded into one challenge version safely.
- Option A parity gap closed by the generated two-tree pipeline
  (`challenge-app/` + builder + `organizer/` manifests). Option B (Marina) is
  now a clean nginx + FastAPI + SQLite source tree with the same frontend and
  clean parity to Option A, seeded from its own `PARTICIPANT_FILES.json`. It has
  no planted defects or flags yet and still blocks READY (item 3 below).
- The coding-agent rules, prompt template and handoff draft for Level 3 ship
  inside the workspace (`agent/`), and the side quest pack and HMAC flag
  manifest are generated; since AUD-041 the pack and the plaintext manifests
  (`organizer/sidequest-pack/`, `organizer/sidequest-plaintext.json`,
  `organizer/flag-1-plaintext.json`) are untracked packaging output and the
  tracked manifest keeps hashes only (see docs/PACKAGING_FLAG_GENERATION.md);
  the AI-rules
  amendment and side quest cap remain owner decisions below.

## Blocking before READY (event-critical)

1. Production schedule. The seed ships synthetic level windows (minutes) that
   are clearly labeled. The real 6 December 2026, 180-minute schedule must be
   configured per level (stage windows) and rehearsed. 
   Owner decision: Add ability to schedule and plan the event ; during the even admin must have the ability to reduce or increase the timing of each level . the full even must be planned out by the admin along with questions, solutions, marks, scores, etc .  
2. Final per-level score weights, tie-break and penalty policy. Dev defaults
   are provisional and labeled; the baseline forbids inventing production
   weights. 
   Owner decision: approve the policy; blocks score finalization; Admin must have the ability to alter the ability to alter the scores .
   and publication.
3. Final A/B challenge repositories with equivalent ground truth and hidden
   tests. **Planted and certified on branch `feat/option-b-marina-defects`
   (2026-12-03, AUD-006 / DEC-2).** Option A (Marina, Node/Express) keeps its
   generated two-tree build; Option B (Marina, nginx + FastAPI + SQLite) now
   mirrors the same 22-unit catalog (same codes, tickets, levels, points,
   categories, root-cause groups, aliases, decoys, hidden tests) via
   `scripts/challenge_content_option_b.py` -> generated
   `challenge-app-option-b-injected/` -> `organizer/gt-manifest-option-b.json`,
   and the seed ingests both (`GT_BUGS_B`, `MARINA_CHALLENGE_DIR_B`), with the
   shared level ceilings asserting catalog equality. Certified locally: clean
   A npm test 66/66 and clean B pytest 66/66; injected shipped suites green
   (18/18 each, default runs) with the full run failing only at the strict
   search integration test; all 22 hidden tests per option fail on the
   injected tree and pass on the clean reference; leakage lint clean;
   `scripts/check_challenge_parity.py` PASS 97/97 on the clean pair AND on the
   injected pair; the seed scores option B end to end
   (`test_option_b_lock_scores_a_correct_report`). Remaining before READY: the
   two-reviewer equivalence sign-off itself (owner decision), CI on the pushed
   branch, and the timed playtest numbers. The Option A register repair that
   made the injected gates runnable (stale patch texts + missing shipped-suite
   blessings) is recorded in commit `5f6111d`.
   Owner decision: two-reviewer sign-off of the injected packages; blocks READY.
4. Level 3 side-quest definition. The level is wired end to end but the side
   quest content is organizer input. **Authoring capability delivered (2026-12-04, branch
   `feat/l3-sidequest-versioned-authoring`):** organizers can now add the side quest themselves
   through the console (versioned revisions, previews, audited publish, package import; see
   `docs/ADMIN_CONSOLE_GAPS_SPEC.md` ADM-GAP-06D). 
   Owner decision: allow the admin or organizers to add the side quest , side quests are implanted in both Marina, Marina they will be part of repo ; blocks
   READY.
5. Level 4 test/documentation rubric and reviewer allocation. The review
   flow exists; the rubric weights are configuration. Owner decision:
   approve rubric; blocks READY.
6. Lead-no-lock policy. `levels.lead_no_lock_policy` supports `manual`
   (dev default) and `auto_after_grace_s`. 
   Owner decision: choose the
   production policy and default option; blocks READY.
7. Load test at the expected headcount. The platform caps (50 participants /
   12 teams) are provisional (ADR-011); the four-level endpoints add polling
   surfaces that should be included in the next load-test run. 
   Owner decision: confirm expected teams x participants and run the profile;
   blocks READY.
8. Runner approval. Run stays disabled (ADR-010). If Run is wanted for
   Levels 3-4, an isolated runner design and capacity review must pass.
   Owner decision: approve or keep disabled; blocks READY only if Run is
   expected on event day.
9. REM-002 (CRITICAL) evaluator split. RESOLVED IN CODE (Waves 1-4, 2026-12-05;
   see `docs/implementation/REM-002/ARCHITECTURE.md`): the combined API process
   was deleted; the participant API (`app.participant_app`) runs as `app_api`
   only with NO GT credential (fail-closed startup), GT authoring lives in the
   separate staff API (`admin_api` + `gt_author`), and the evaluator
   (`evaluator_worker.py`) runs on `evaluator_app` + read-only `gt_reader`.
   The interim acknowledgment variable was retired and is guarded out of
   runtime manifests (`scripts/check_no_evaluator_split.sh`). Remaining before
   the item can be closed: Wave 5 adversarial verification + evidence
   (`scripts/verify_split.py`), legacy `gt_admin`/`scheduler` revocation after
   owner sign-off, and the D-003 network-segmentation decision. Owner:
   platform owner; blocks READY until the Wave 5 evidence lands
   (docs/SECURITY_ARCHITECTURE.md section 13).

## Non-blocking (tracked, with owners)

10. Frontend concept selection. PRs #16, #17, #18 (recreated concepts) remain
    mutually exclusive alternatives; the owner picks one and funds its
    four-level adaptation (the backend keeps every v1 endpoint stable, so all
    three still run today). PR #19 (rebuild-base) is the shared baseline.
11. Fork PR #15 (landing-page contribution) cannot be reopened or recreated
    until the fork syncs with the rewritten main; recovery note is posted on
    the PR.
12. E2E journey extension for the four-level loop (scripts/e2e_journey.py
    covers the v1 loop; the flow test suite covers the four-level loop
    in-process).
13. IndexDB/local persistence and Monaco workspace behavior for Levels 3-4
    live in the frontend concepts; the server draft API they need
    (`GET/PUT /v1/levels/{n}/draft`, artifacts, computed diff) is shipped.
14. Email/invite delivery stays manual (organizer console), unchanged from
    v1.
15. REM-064 (LOW, owner decision): public FAQ page, public status page,
    accommodation form and certificates are not delivered. A dedicated
    participant-support surface - FAQ topics (supported browsers/devices,
    account access, offline/network drop, uploads, deadlines, appeals,
    escalation), a public status/incident page, a self-service accommodation
    request path, and participant certificates - does not exist; requests
    today travel through the organizers (COMPETITION_RULES.md section 13).
    Owner decision: mark which of these are mandatory before public launch;
    each then needs an owner, URL, response process and retention policy.

## What was deliberately NOT built in this branch

- No production answer keys for Option B: its ground truth lists in
  `backend/seed.py` are intentionally empty on the clean tree (they mirror
  Option A's structure so a future planting pass can populate them; they are
  not event content).
- No runner implementation (the endpoint answers RUNNER_UNAVAILABLE by
  design; see EVENT_FLOW.md section 8).
- No AI assessment integration (DEC-13 unchanged).
- No new frontend implementation: the three concept PRs plus the rebuild-base
  PR cover frontend alternatives; merging one is an owner decision.

## REM slice completion notes (2026-11-28 merge of fix/68-remaining-findings)

16. REM-004 (HIGH, superseded by owner decision): the stricter proposal "no
    self-service first-password claim at all, admin-mediated reset only" was
    superseded by the owner-chosen policy merged from main (PR 59/60 lineage):
    a passwordless participant who already has a team membership claims their
    initial password at first sign-in; mailbox ownership is deliberately not
    verified, so registered participant emails must be distributed through a
    controlled channel. The REM-004 proposal, its tests and its doc wording
    were reverted to the owner's version during the catch-up merge.
17. REM-036 (MEDIUM, code slice shipped): runtime kill switches are the
    `app.feature_flags` table (migration 0014) with a strict allow-list, a
    fail-closed environment ceiling per flag, a 5-second per-process read
    cache, staff view (`GET /v1/ops/flags`) and an admin + step-up + reason +
    audited flip. Still open (owner/external): a telemetry flag (no /metrics
    consumer exists yet), cross-process cache-invalidation events (TTL-based
    propagation: API within 5 s, worker on its next cycle), and the operator
    status/incident page (manual ops today).
18. REM-003 (HIGH, v1 limitation stands): step-up remains a re-entered
    password, now session-bound and re-verified server-side within a shared
    300-second window (`deps.STEP_UP_WINDOW_S`). True MFA (WebAuthn/TOTP,
    anti-replay, factor ids on the session), the separate admin origin behind
    Cloudflare Access and staff-specific 60-minute refresh inactivity remain
    the documented production path (ADR-008), not v1 scope.
19. REM-044 (MEDIUM, code slice shipped): the admin anti-collusion scan
    (`POST /v1/admin/integrity/scan`, step-up + audited, privacy-preserving
    hashed-IP signals, "no data" where no signal exists) is the v1 slice.
    Still open (owner decision): an `integrity_officer` role with scoped
    permissions, immutable case records, a case console with two-officer
    disqualification/reinstatement, and telemetry ingestion beyond the
    already-recorded login events.
20. REM-043 (HIGH, partial by design): hidden functional tests stay on the
    manual two-person recording protocol by default. An operator may opt in
    to an external runner script (`HIDDEN_TEST_RUNNER_PATH`) behind the
    runtime `flag_hidden_tests_enabled` kill switch; ADR-010 still requires
    that runner to be the isolated VM project before production use.
21. REM-056 (MEDIUM, code slice shipped): `/readyz` (database + schema
    readiness), structured request-correlated 500 logs and the staff-only
    `/health?detail=full` queue signals are the v1 slice. Still open
    (external): a `/metrics` endpoint with pool wait, queue age and
    dead-letter counters, alert thresholds and an external uptime check.
22. REM-078 (MEDIUM, closed in code): session/refresh-token revocation is
    ownership-scoped everywhere (refresh, logout, `DELETE /v1/me/sessions/{id}`)
    with a two-user regression test (`tests/test_auth_session_ownership.py`).
    Full WebAuthn-bound session tokens remain future hardening.
23. REM-021 worker leader election (shipped, then hardened): the deadline
    scan holds its `pg_try_advisory_lock` on a DEDICATED AUTOCOMMIT connection
    checked out for the whole worker lifetime (worker.py), released explicitly
    via `pg_advisory_unlock` plus close on graceful shutdown (a pooled close()
    alone returns the connection to the pool WITHOUT ending the session, so
    the lock would survive it). The lock connection is liveness-probed each
    cycle and re-acquired after a DB restart or network drop. Leadership
    acquire/release is logged at INFO, and `GET /health?detail=full` exposes
    `scheduler_leader_lock` ("held" / "free") so a dead scheduler is
    distinguishable from an idle one. Remaining gap: no automated worker
    lifecycle test covers SIGTERM drain end-to-end.
24. REM-042 (practice environment, deferred by design): a persistent
    post-event practice environment is intentionally not built. The deferral
    is recorded here per the finding's residual note: reopening the platform
    for practice requires a supervised dry run first (fresh event preset,
    restricted credentials, no live GT writes) before any public exposure.
    Owner: event organizers; revisit after the live event.
