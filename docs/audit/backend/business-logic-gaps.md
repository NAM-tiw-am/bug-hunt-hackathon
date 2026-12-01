# Business Logic Gaps — Implementation vs Documented Intent

Audit date: 2026-12-01. Intent sources: `docs/EVALUATION_PIPELINE_DESIGN.md` ("EPD") and `docs/SCORING_MODEL.md` ("SM", self-described as "implemented as specified" — that claim is itself partially false; see §1). Implementation: `backend/app/evaluator.py`, `evaluator_level.py`, `scoring.py`, `matching.py`, `jobs.py`, `routers/admin.py`, `routers/review.py`, `routers/levels.py`, `workspace_submissions.py`, `auto_submit.py`. Line numbers at HEAD.

## 1. Where SCORING_MODEL.md's "as implemented" claims break

SM §2 states every number is implemented in the listed modules; two claims do not hold at HEAD:

1. **SM §2/§3 says reviewer rubric uses `root_cause` and `code_quality`** — true (`evaluator.py:425`: `review_quality = code_quality*0.4 + root_cause*0.6`, floor 0.5 for accept_full at `:427`, halved for accept_partial at `:428-429`). The EPD's complaint that `testing`/`evidence` dimensions are ignored is still accurate — five axes are recorded (`review.py:270-275`) and only two feed any number. L4's "testing component via code_review" (EPD policy table) therefore has no implementation.
2. **SM §3 promises "a submission with multiple claimed award units receives evidence, review, and functional-test components for each unit"** — the review and test-results paths do iterate all claims (`evaluator.py:412-458`, `646-685`), and the v1 matcher path awards one unit per submission; the level path can claim several units (one per flag, `evaluator_level.py:228-304`). Verified consistent. However `apply_review_outcome` reads GT bug points per unit with `bug[0] if bug else 0.0` (`evaluator.py:440`, `667`) — an award unit not found in GT silently pays code_review on zero base points rather than failing.
3. **SM §5 penalty basis**: release counts `status='rejected_auto' AND kind IN ('bug_report','level_report')` (`evaluator.py:862-871`) but the tie-break/invalid counts elsewhere use `kind='bug_report'` only (`evaluator.py:985-991`, `leaderboard invalid_counts`, `scoring.py:231-269`). Level-report rejects feed the penalty but not the "fewer invalid reports" tie-break — an internal inconsistency between the two counters.

## 2. Level evaluation: EPD "current mechanism, verified facts" — all still true at HEAD

EPD lists verified facts about the current (pre-split) evaluator; each re-verified:

- **One handler for all levels** — `evaluator_level.py:104-371` branches on kind/level inside a single handler; EPD's requested modular `evaluation/` registry does not exist.
- **Client-influenced level fallback path still present**: `evaluator_level.py:178-182` —
  `level_no = int(sub["stage_ordinal"]) if sub["stage_kind"] == "level" ... else int(payload_data.get("level_no") or payload.get("level_no") or 1)`.
  The job payload is created by `levels.py:1383` with the server's `level_no`, so the fallback is only reached for non-level stages (where the handler returns early anyway at `:111-113` for non-level kinds) — the reachable risk is low, but the exact code path EPD demanded removal of ("must go") is still there.
- **`apply_review_outcome` pays only claimed units; L3/L4 artifacts create no award claims, so an accepted artifact review produces no ledger points** — verified: the level-artifact branch of `evaluate_level_submission` only opens a review item (`evaluator_level.py:127-144`); `apply_review_outcome` iterates `app.award_claims WHERE submission_id = ...` (`evaluator.py:412-419`), which is empty for artifacts; the accept branch then pays nothing (the `for unit_id in claims` loop body never runs) while still marking the submission `decided` (`evaluator.py:459-462`). **This is the single largest scoring gap**: an organizer who "accepts" a Level 3/4 repair gets zero points unless someone manually adds an adjustment.
- **`record_test_results` rejects `level_artifact` kinds** — `admin.py:2087-2093` accepts only `bug_report`/`level_report`. Combined with the above, Level 3 hidden tests (EPD §"Level 3 hidden test results") cannot be recorded through the API at all, so the `functional_test` component of the documented 0.5 weight is unreachable for the four-level flow's artifact levels.

## 3. EPD items with NO implementation at HEAD

| EPD requirement | Status |
| --- | --- |
| `backend/app/evaluation/` registry with level1..level4 modules | **Missing** — `backend/app/` has no `evaluation/` package (only `execution/`) |
| Level 2 "mandatory LLM root-cause review" | **Missing** — L2 partial/borderline routes to the ordinary human reviewer queue (`evaluator_level.py:307-312`, priority 5, reason `level{N}_accept_partial`); no LLM reviewer kind exists |
| Level 3 "mandatory agentic review of repair log and diff" / Level 4 "mandatory agentic review of tests and docs" | **Missing** — artifacts open an ordinary review item, priority 3, reason `level_artifact` (`evaluator_level.py:127-144`) |
| Review records with reviewer kind/model version/prompt hash/idempotency over `(submission_id, reviewer_kind, prompt_hash)` | **Missing** — `app.reviews` carries only human reviewer_id, decision, rubric, quality, notes (`review.py:351-365`) |
| Per-ticket Level 3 hidden test results | **Missing** — only aggregate `(tests_passed, tests_total)` per submission (`admin.py:2034-2037`) |
| Level-scoped candidate selection via manifest + per-level base points | **Partial** — `evaluator_level._candidates_for_version` filters `b.level = :lvl` (`evaluator_level.py:70`), but base points still come from `gt_bugs.points` and there is no manifest-based resolver; L3 repair tickets and L4 unit keys (`L4-TESTS` etc.) have no points source, so EPD's warning that "artifact scoring never silently turns into zero points" is currently the live behavior (§2 above) |

## 4. Scoring pipeline mechanics — verified correct vs gaps

Verified correct (matches SM):

- Append-only ledger with dedupe and reversal discipline (`scoring.py:40-167`); award-claim atomicity via `ON CONFLICT (stage_id, team_id, award_unit_id) DO NOTHING` (`scoring.py:170-206`); unique award-per-unit-per-component dedupe (`scoring.py:70-98`).
- Component split `compute_award_points` with clamped quality factors (`scoring.py:209-220`).
- Best-member aggregation for L3/L4 with reversal of the superseded member's entries (`scoring.py:308-467`), including the self-exclusion fix at `scoring.py:380-395`.
- CTF bonus: per-flag `max_awards`, per-team cap with "(capped)" note, team-row lock + advisory lock per flag award unit (`evaluator.py:308-379`).
- Penalty at release only, capped, idempotent (`evaluator.py:858-899`).
- Publication barrier: every score-affecting handler takes `FOR SHARE` on the stage and returns if `results_published_at` is set (`evaluator.py:145-152, 242-254, 301-307, 392-398, 639-645`; `evaluator_level.py:114-122`); release re-checks `stage_release_blockers` while holding `FOR UPDATE` (`evaluator.py:712-732`); review decision and test-result writes take the same lock (`review.py:150, 301`; `admin.py:2097-2103`); auto-submit rechecks after locking (`auto_submit.py:206-215`). Matches SM §6 and ADR-021.
- Release defaults + feedback flags + marker + public snapshot enqueue in one transaction (`evaluator.py:901-930`).

Gaps:

1. **Level submissions skip the release-default code_review pass' prime target set**: `release_feedback`'s default code_review loop only covers `kind IN ('bug_report','level_report')` with `matched_bug_code IS NOT NULL` (`evaluator.py:753-765`). A `level_report` submission whose flags all matched does get defaults via its claims; but a level submission with zero matched flags and no review produces no entries — consistent with SM, but combined with §2's artifact gap the net effect is that L3/L4 teams can finish an event with a legitimately accepted artifact and zero automatic score.
2. **Rescore path is bug_report-only** (`admin.py:2184-2199`): documented REM-007 answer-pack deferral; level submissions cannot be re-run by admins even pre-publication.
3. **`evaluate_submission` (classic) reads weights with no fallback validation** — `weights = event_config.scoring.weights or defaults` (`evaluator.py:126-130`); a misconfigured non-frozen config that reached here unvalidated would flow through, but config freeze validation (`admin.py:331-372`) gates the freeze path, so this is a soft spot only for events that never froze (allowed by the code path: `require_event_in_tenant` doesn't require a frozen config for submissions).
4. **Dead jobs count as "evaluating" on the participant card** (`levels.py:776-781`: `j.status IN ('queued','running','dead')` → `evaluating=True`): after max attempts, a dead scoring job makes the participant's level show `evaluating` forever while the release barrier holds the event's publication hostage until an operator manually requeues via `/v1/admin/jobs/{id}/requeue` (TODO-verified still present). The status text and the recovery affordance disagree with each other.
5. **`unplanned_valid` severity→points mapping is undocumented in SM**: `evaluator.py:541-543` maps claimed severity {low:10, medium:20, high:30, critical:50} and `:544-547` derives both review and evidence quality from the rubric — SM §3 describes unplanned as "P2 capability routed to organizers with priority 2", but the code scores it immediately on `accept`-equivalent terms. Behavior is reasonable; the doc and code disagree on who decides and when.

## 5. Review queue gaps

- **Decision-state duplication (REM-050)**: `review.py:339-349` and `evaluator.py:383-627` must stay in lockstep manually; e.g. `needs_second_review` reopen logic exists in both (`review.py:366-375, 393-402` and `evaluator.py:615-627`).
- **The `duplicate` reviewer decision is a no-op in the evaluator**: `record_decision` maps it to status `duplicate` and enqueues `apply_review_outcome` (`review.py:342-349, 404-408`), but `apply_review_outcome` has no `duplicate` branch — the job consumes the delivery and writes nothing (no reversal of a prior auto-award, no audit effect beyond the review row). If a reviewer marks a report "duplicate" believing it nullifies an earlier erroneous auto-award, the ledger is untouched.
- **No unclaim endpoint**: a claimed item requires the 10-minute takeover timeout (`review.py:28`, `186-192`) before another reviewer can take it; the claimer has no way to release it (reviewer "claimed_by_me" filter exists at `review.py:69-75` but nothing else).
- **Second-review identity rule is enforced only via the `needs_second_review` reason** (`review.py:169-179, 323-337`); a fresh second item created with a different reason would not carry the restriction.

## 6. Publication barrier gaps

- The barrier counts `create_review_item` jobs with reason `auto_accept_confirm` as non-blocking (`jobs.py:63-67`), and release closes those items at publication (`evaluator.py:922-929`) — consistent.
- The barrier's `pending_auto_submit_participants` query (`jobs.py:100-119`) duplicates the logic of `auto_submit._pending_participants` by hand ("Keep in sync" comment at `jobs.py:96-99`) — a third copy of the deadline-scan predicate that must be maintained in lockstep; drift would either hold release forever or drop promised auto-submissions.
- **F-B-03 (TODO, partial → verified live)**: the auto-submit scan serves `paused` stages (auto_submit re-checks publication but not paused status — `auto_submit.py:206-215` checks only `results_published_at`); combined with F-C-03 (submit accepts `armed`, `levels.py:1217-1220`) the intake/deadline machinery accepts work in states the UI describes as not-open. Intended policy is genuinely ambiguous — the TODO asks to confirm it.
- **F-B-02 (TODO, verified still present)**: a `missed` stage has no recovery endpoint. `auto_submit.py:226-241` writes `status='missed'` and advances the pointer; grep over all routers shows no route reads or transitions `missed` — no mark-done, no pointer rollback, no gate reopen exists. An operator's only remedy is direct DB surgery.

## 7. Malpractice vs design

- Ingest → incident → warning → confirmed → penalty chain is complete and audited (`admin_malpractice.py:121-572`); penalty is admin+step-up, idempotent, ledger-append with `incident_id` linkage (`:530-545`).
- **Gap**: the penalty ledger write does not queue a public leaderboard refresh after publication (no `_refresh_public_snapshot_if_published` call, unlike `admin.py:2875` for disputes and `admin.py:2941` for adjustments) — a post-publication malpractice penalty silently diverges the public snapshot from the ledger until the next refresh.
- Telemetry is client-reported and unverifiable by nature; severity escalation to `high` after ≥2 prior events within 10 minutes (`admin_malpractice.py:189-197`) is a heuristic with no calibration gate (same MANUAL-REVALIDATION concern as the matcher, REM-013 at `evaluator.py:115`).

## 8. Priority ranking of gaps (for the orchestrator)

1. L3/L4 accepted artifacts pay zero points (no award claims + no test-results path) — `evaluator.py:412-462` + `admin.py:2087-2093`. Breaks the headline four-level scoring story.
2. Dead scoring jobs keep participant status `evaluating` and hold the release barrier; recovery is manual-only — `levels.py:776-781`, `jobs.py:53-59`.
3. Reviewer `duplicate` decision silently does nothing to the ledger — `review.py:342-349` vs no branch in `evaluator.py:383-627`.
4. Missing level-evaluation architecture (EPD §"Decision") — no `evaluation/` registry, no LLM/agentic review, no per-ticket hidden tests — all four levels route through two legacy handlers.
5. No missed-stage recovery + no unclaim endpoint — operational dead-ends (`auto_submit.py:226-241`; `review.py:186-192`).
