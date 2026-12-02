# Bug Hunt CTF remediation register

**Status:** In progress. This register is not an event-READY approval.  
**Updated:** 2026-11-28  
**PR:** [#62](https://github.com/devansh1012007/bug-hunt-hackathon/pull/62) (fork-internal remediation PR; the changes reach the upstream repository through [#52](https://github.com/architgore050/bug-hunt-hackathon/pull/52))  
**Branch:** `remediation/2026-11-28-p0-p1`  
**Merge base before synchronization:** `31720a807a5a2e1513d677673fe731b8a23c5cf6`  
**Main synchronized from:** `bf34173a499e077a1bac3fd4e44c001ef8dd034d`  
**Planning baseline:** `31720a807a5a2e1513d677673fe731b8a23c5cf6` (historical)

## 1. Evidence and inventory

The historical source-audit dataset is `docs/audit/sha-f96eb5ca/findings_all.json` (Git blob
`6145b346cf395d252d98d55fe2bf2ec9ce846e37`), prepared against audit snapshot
`f96eb5ca`. That audit tree was removed from the working tree on 2026-12-02 after its claims
were re-verified and consolidated into `docs/audit/issue-registry.md`; the dataset remains
retrievable from git history via the blob hash above. Its paths and line numbers
are relative to that snapshot and must be revalidated against the current tree.

The dataset contains **389 unique source records**:

| Severity | Records |
|---|---:|
| Critical | 1 |
| High | 60 |
| Medium | 217 |
| Low | 110 |
| Info | 1 |
| **Total** | **389** |

The medium/low workstream therefore contains 327 source records. The older
narrative count of 393 is not supported by this source dataset. These are
historical source records, not 389 assertions that current defects still exist.

The companion `findings_verified_remaining.json`, which the revised plan
identifies as the source of 68 canonical active issues, was absent from the
repository at the original planning baseline. Canonical issue IDs are not
invented. The full source inventory is retained in
`source_inventory.json`, with historical path and line evidence treated as
needing revalidation.

## 2. Current P0 status

| Plan ID | Finding | Status | Required closure evidence |
|---|---|---|---|
| REM-001 | Tenant/event context is not consistently derived from the authenticated principal; several route/query families still need complete tenant and event scoping. | **Open blocker** | Server-derived context, route-by-route authorization audit, cross-tenant and cross-event negative tests, exact-head CI and staging evidence. |
| REM-002 | Participant and privileged GT/admin code and credentials are not fully separated into distinct process and database trust boundaries. | **Open blocker** | Separate runtime/process and credentials, participant process must not receive GT credentials, real-role isolation tests and deployed staging evidence. |
| REM-009 | Stage result publication could become visible before all scoring and review work was complete. | **Remediation implemented in PR #62; exact merged-head CI pending.** | Publication marker, API/worker barrier, participant feedback guards, concurrency tests, exact-head CI and staging validation. |
| REM-010 | Negative penalty entries could be counted twice in participant result totals. | **Corrected in current main and retained.** | Signed ledger entries summed once; regression coverage for positive award plus negative penalty. |

Relevant historical audit references:
- REM-001: `F-AD8A-01`
- REM-002: `F-ARA-01`, `F-ARB-03`, `F-B02A-02`, `F-B02A-14`
- REM-009: release transition, evaluator worker, participant result and leaderboard paths.
- REM-010: `F-QLT-01`, `F-S03B-02`

A code change alone does not close a P0. Closure requires reproduced evidence,
negative/concurrency tests where relevant, independent review, exact-head CI,
and staging proof for runtime boundaries.

## 3. PR #62 scope and implementation

### 3.1 Separate evaluation from publication

The organizer Evaluate action transitions an ended stage into evaluating. It
does not enqueue the publication/default-scoring worker. Per-submission jobs
continue to perform matching, flag verification, review scoring and functional
test scoring.

The explicit Release action requires recent step-up authentication. Before it
queues publication, the API checks for:
- queued, running or dead scoring jobs belonging to the stage;
- unresolved submissions in `needs_review` or `in_review`;
- required open/claimed review items;
- earlier non-publish release-feedback jobs that could still mutate results.

The publication worker repeats the barrier while holding the stage row lock.
This second check is intentional: API checks alone cannot close the race
between an organizer click and a worker that is already executing.

### 3.2 Serialize score-affecting writes with publication

The stage row is used as the serialization point for publication and late
mutations. The affected paths include:
- automatic submissions;
- review-item creation;
- reviewer claims and decisions;
- organizer-recorded functional-test results;
- evaluator jobs for review outcomes and flags.

A worker or organizer action that acquires the stage lock after publication
must observe the committed publication marker and refuse to append a new
score-affecting result.

### 3.3 Atomic participant visibility

Migration `0011_stage_results_publication.sql` adds nullable
`app.stages.results_published_at`. No unsafe automatic backfill is performed
for legacy released stages. Such rows remain hidden until an organizer safely
re-runs the explicit release path.

The marker, per-submission feedback flags/visible points, and public leaderboard
refresh enqueue commit in the publication transaction. Participant-facing
reads require the marker and the appropriate released/final state:
- `GET /v1/results/{stage_id}`;
- `GET /v1/leaderboard/{stage_id}`;
- `GET /v1/team/score`;
- submission list and detail;
- participant dispute creation.

The submission endpoints additionally require the legacy per-submission
feedback flag. That flag by itself is not sufficient. Before publication,
intermediate and terminal evaluator states collapse to `received`, and matched
bug codes and points are not returned.

### 3.4 Review integrity

A `needs_second_review` decision closes the first review item and inserts a
second open item in the same transaction. The original reviewer cannot claim
or decide the second item. The second reviewer must own the active claim and
must record a terminal decision. A second review cannot recursively request a
third review.

### 3.5 Scoring compatibility

The latest main-branch multi-award-unit scoring model is preserved. Review and
functional-test jobs apply their component scores to every claimed award unit,
not only one legacy matched-code field. Ground-truth flag claims continue to
use the distinct GT flag-row identity and preserve main's advisory-lock,
team-cap, uniqueness and at-least-once redelivery protections.

The signed ledger total counts every signed entry once. Penalties are already
negative ledger entries and must not be subtracted a second time.

### 3.6 Admin interface

The Evaluate and Release actions use the step-up window in the admin UI, with
the API as the authoritative enforcement point. The participant dashboard
displays a not-released state instead of raw score components while level
results remain unpublished.

## 4. Merge reconciliation and migration safety

PR #62 was synchronized against main twice. The second synchronization includes main's subsequent GT-model, seed, public-state test, admin-UI, documentation, and CI-sharding/coverage-aggregation updates. The latest main sync point is `bf34173a499e077a1bac3fd4e44c001ef8dd034d`. The merge review uses the shared ancestor
`31720a807a5a2e1513d677673fe731b8a23c5cf6` and synchronizes from
`bf34173a499e077a1bac3fd4e44c001ef8dd034d`.

Conflict resolution policy:
1. Preserve current main-branch account and sign-in implementation.
2. Preserve current main migrations `0006_remove_legacy_account_tokens.sql`,
   `0007_remove_account_status.sql`, `0008_drop_team_status.sql`, and
   `0009_scoring_pipeline.sql`.
3. Do not replay the stale branch copies of those account migrations.
4. Preserve current main's stronger stage creation, test-result input validation,
   Decimal score validation, multi-award-unit scoring and GT flag-row identity.
5. Layer the publication barrier and second-review behavior on those current
   implementations.
6. Preserve the current main CI workflow: six PostgreSQL-backed backend test shards plus a combined coverage gate; retain the corresponding current main CI/CD pipeline documentation.
7. Preserve main's `0009_scoring_pipeline.sql`; add the publication schema change as
   `0011_stage_results_publication.sql`.
8. Keep the branch as a normal two-parent merge descendant. No force-push and
   no merge of the PR into main is performed by this remediation step.

The accepted account model on current main remains authoritative. Staff and
administrator account creation stays admin-managed and step-up protected.
Passwordless initial-password claiming remains limited to registered
participants with an existing team membership. The old invite activation and
legacy password-reset token flows are not reintroduced.

## 5. Workstream status

| Workstream | Status | Evidence / next gate |
|---|---|---|
| WP0 source inventory | Partial | 389 historical records preserved; companion canonical active-issues register remains unavailable. |
| PR-3 result publication and score aggregation | Implemented; merged-head verification pending | Migration 0011, stage marker, fail-closed barrier, worker guards and result visibility regression tests. |
| Independent second review | Implemented; merged-head verification pending | Independent review task and first-reviewer exclusion test. |
| Main scoring and flag correctness | Preserved | Main-branch award-unit model, unique GT flag identity and concurrency/redelivery tests retained. |
| REM-001 tenant/event scope | Open blocker | Requires cross-route authorization work. |
| REM-002 process/credential isolation | Open blocker | Requires separate participant and privileged GT/admin runtime boundary. |
| P2 post-publication score corrections | Open follow-up | Manual adjustments and upheld disputes append ledger entries without refreshing the public leaderboard snapshot. Add stage locking and snapshot refresh in a separately tested change. |
| Owner policy decisions | Open | See `docs/KNOWN_GAPS_AND_OWNER_DECISIONS.md` and the revised plan. |

## 6. Verification record

The pre-merge code head `4b65c692e9df493ff92f02a93bdb8180161833df`
passed CI run #115:
- backend pytest/coverage;
- 46-check live-stack E2E;
- backend Ruff/format, Bandit and dependency audit;
- frontend audit, tests and build;
- docs/source hygiene;
- Gitleaks.

The immediately following documentation-updated pre-merge head
`04510db7723de10d7c109e3cffcc3aa9f16b5aa5` passed all six jobs in CI run
#116. That run reported 90 backend tests passed, 76.71% coverage, and 46/46
E2E checks passed.

These results are historical verification of the pre-merge tree. They are
**not** evidence that the newly synchronized merge commit passes. The merge
commit must receive a fresh exact-head CI run before the PR can be considered
verified.

## 7. Remaining release blockers and limitations

- REM-001 tenant/event authorization remains open.
- REM-002 process and database credential isolation remains open.
- Production/staging evidence, backup restore rehearsal, load/fault rehearsal,
  and owner policy approvals remain outstanding.
- Post-publication manual score corrections can leave the public leaderboard
  snapshot stale. This is an acknowledged follow-up, not a closed issue.
- This register does not establish event READY. Do not mark readiness items
  checked without the required implementation and evidence.

## 8. Closure standard

A finding is closed only when:
1. current evidence paths and a deterministic reproduction are recorded;
2. regression tests cover the failing and negative/concurrent paths;
3. independent review has checked the final diff and migration sequence;
4. CI passes for the exact commit;
5. staging evidence proves runtime, security and operational behavior where
  the finding crosses process, network, deployment or data boundaries.


## CI failure analysis (run #122, pre-fix head `6f76c726`)

The PR CI run passed backend E2E (46 checks), frontend quality, docs/source hygiene and secret scanning. Backend quality failed only on Ruff formatting in `backend/app/evaluator.py`. Backend test failures were stale contract expectations: participant fixtures omitted the stage publication marker and expected the old leaderboard denial message; review tests expected a scoring job immediately after `needs_second_review`; organizer release tests did not perform required step-up and expected the old eager leaderboard enqueue; functional-test and auto-submit fixtures used draft stages instead of active. The PR-specific `test_results_release.py` and `test_review_second_review.py` were also missing from the CI matrix and are now added to the appropriate shards. Run #122 remains a failed historical run and is not evidence that these fixes pass.
