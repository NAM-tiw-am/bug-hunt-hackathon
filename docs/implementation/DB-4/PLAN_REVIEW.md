# DB-4 PLAN_REVIEW.md - W0-PR1 plan-reviewer (red-team) output

**Reviewer:** W0-PR1 (independent adversarial plan reviewer; no code or docs touched except this file)
**Reviewed:** `docs/implementation/DB-4/PLAN.md` (planner output) against `SPEC.md`, `ARCHIT_STATUS.md`, `SOURCE_MATRIX.md`, `QUERY_MAP.md`, `AUTH_EMAIL_BRIEF.md`, and the current tree on `fix/db-4-event-scoped-state-integrity`.
**Method:** full read of the six DB-4 docs plus direct verification of 18 of the plan's factual claims in code/migrations/CI (list below), statement-by-statement reasoning of the §6 conflict-target strategy under BOTH schemas, and adversarial passes over migration data-loss risk, login gating, membership ambiguity, migration ordering, rollout hazards, test coverage, file ownership overlap, and scope discipline.

---

## Verdict: **ACCEPT-WITH-CHANGES**

No blockers. The plan's core engineering judgment - the "predicates now, activation on integration" conflict-target strategy, the 0026 numbering decision, the email index-last ordering, and Archit's ownership boundary - is verified correct (see §3 of this review). The four MAJOR findings are disclosure/decision-record/test-matrix gaps, not design errors; all are fixable in the plan text before Wave 2 starts. Wave 2 must not start until F1 and F2 are folded into PLAN.md (they change what implementers believe the transitional behavior is).

**Counts: 0 BLOCKER / 4 MAJOR / 6 MINOR.**

---

## 1. Findings

### F1 (MAJOR) - Undisclosed transitional failure modes for multi-event users between Wave 2 and Archit's merge
- **Where:** PLAN §6 item 1 ("All predicates go event-scoped in Wave 2 immediately … simply keeps today's DB-level refusal for second-event rows"), §3 Wave 2 exit criteria, §8 deploy order ③.
- **Risk:** The claim "keeps today's DB-level refusal" is imprecise and hides three concrete 500-class application crashes that did not exist before Wave 2. Multi-event membership is structurally possible **today** (`0001_init.sql:401–411`: `team_members` is `UNIQUE (team_id, user_id)` only - nothing prevents one user on teams in two events of one tenant). For such a user whose rows exist only in event A while the new deterministic `_member` resolves event B (possible whenever B is live/newer - see F2's ordering):
  1. `flow.init_participant_flow` (flow.py:100–129): event-scoped `get_pointer` returns `None` → all three INSERTs (flow.py:103–127, bare `ON CONFLICT DO NOTHING` at 107/115/124) are conflict-**swallowed** under the old `participant_pointers_user_id_key` → final `assert ptr is not None` (flow.py:129) raises → 500.
  2. `flow.set_level_status` (flow.py:160–186): event-scoped UPDATE matches 0 rows → the defensive INSERT…SELECT (flow.py:172–186) has **no ON CONFLICT** → `IntegrityError` on the old user-global key → 500.
  3. `levels.put_level_draft` (levels.py:483–492): INSERT falls through (rowcount 0) → event-scoped `SELECT … FOR UPDATE` (485–490) finds no row → `INTERNAL_ERROR` 500.
  Today the same user gets a silently wrong arbitrary-event read (bad, but no crash); after Wave 2 pre-merge they get hard 500s on mount/draft/submit paths. The §7 multi-event tests are **key-gated OFF** in exactly this window, so nothing in the suite can catch it.
- **Required change:** Add a "Transitional semantics (pre-`0025_event_scoped_flow_uniqueness`)" subsection to §6 listing these three exact failure modes with file:line; then either (a) record explicit acceptance (bounded deploy window; document in MIGRATION_RUNBOOK + PR description; CI fixtures are single-event so green CI is not evidence), or (b) implement a guard while old keys are live (event-scoped row missing but a user-global row exists → return the SPEC §4.3 intentional ambiguity error instead of crashing). Add one pre-merge test (multi-membership user under old keys) asserting whichever behavior is chosen.

### F2 (MAJOR) - Deterministic `_member` pick deviates from SPEC §4.3's recommended safe default and ships in Wave 2 before Q3 is answered, with no decision record
- **Where:** PLAN §6 "Deterministic membership resolution (safe default while SP §10 Q3 is PENDING)".
- **Risk:** SPEC §4.3 (SPEC.md:121) recommends: "return an intentional ambiguity error rather than silently selecting an arbitrary membership." The plan instead ships an ordered `LIMIT 1` (`ORDER BY (e.status='live') DESC, e.created_at DESC, t.event_id`) into `levels._member`, `workspace._member`, `workspace_submissions._member_context`, `/v1/me` (auth.py:570) and auto_submit's scan - i.e. **user-visible behavior changes in Wave 2, before the owner has answered Q3**. The ordered pick is reproducible and strictly safer than today's arbitrary pick, but it still silently selects an event the user did not choose - precisely the concern SPEC §4.3 raises - and it becomes the de-facto event-selection contract users experience first. The plan documents the residual ambiguity in DECISIONS.md "post-hoc", but does not record the interim choice itself as a dated decision with rationale and upgrade path.
- **Evidence:** unordered `LIMIT 1` verified at levels.py:70, workspace.py:70, workspace_submissions.py:78–79, auth.py:570, auto_submit.py:353 (the last with **no tenant filter either** - plan's Q30 fix is correct and needed).
- **Required change:** Promote the interim choice to a dated DECISIONS.md entry made **before Wave 2 merges** (chosen-interim / rationale: reproducible ≪ arbitrary, reversible read-side, single-event behavior unchanged / residual risk: silent wrong-event selection for multi-live-membership / explicit upgrade path to the approved contract); surface it in the PR description; if the owner answers Q3 before the Wave-2 merge, prefer gating on that answer. Keep the planned code comment + DECISIONS.md cross-reference.

### F3 (MAJOR) - Multi-event test matrix omits the cross-event bulk-UPDATE hazards the plan itself fixes (Q19/Q35)
- **Where:** PLAN §7 test 2 (`test_db4_multi_event_isolation.py`).
- **Risk:** The plan flags "cross-event unlock hazard" for the repo-lock family and fixes both `levels.py:642–649` (repo-lock pp bulk UPDATE by team-member subquery - verified: no event predicate) and `admin_levels.py:111–118` (admin override, same shape - verified), yet §7's matrix (drafts, pointer mutation, gate/progress, concurrent autosaves, submit/auto-submit, recovery, foreign-tenant 404s) has **no repo-lock or admin-override A/B assertion**. SPEC §9.2 requires mutate-in-A / prove-B-unchanged across the operation set; these are the two bulk statements most likely to regress silently.
- **Required change:** Add two rows to the §9.2 matrix: "repo-lock in A must not unlock L1 in B" and "admin repo-override in A must not unlock L1 in B" (with the multi-event fixture already specified).

### F4 (MAJOR) - "Upgrade from a representative pre-DB-4 database" has no specified mechanism
- **Where:** PLAN §7 test 1 / §3 Wave 4 ("bootstrap-from-empty + upgrade-from-pre-DB-4 tests through `migrate.sh`").
- **Risk:** The existing harness only ever migrates the full chain: conftest.py:71–90 runs `dev_db.sh` + `migrate.sh` over all files (or is skipped wholesale under `CI_PREPARED_DB=1`, conftest.py:80–81). Nothing constructs a partial-chain (pre-0026) database, so the SPEC §9.1 / DoD §12.7 "upgraded from a representative pre-DB-4 database" requirement silently degrades to a full-chain rerun and the 0026 preflight's fail-closed behavior is never exercised against seeded dirty data.
- **Required change:** Specify the mechanism in §7/Wave 4: a fixture/script that (a) creates a second throwaway DB and applies migrations 0001–0025 only; (b) seeds one orphan `gt.gt_revisions.challenge_version_id` and one duplicate `(challenge_version_id, revision_no)` and proves 0026 **fails closed** with the diagnostic; (c) repairs them; (d) re-runs `migrate.sh` and asserts 0026 applied and the five constraints/index exist. Run on local PG or CI-of-record per the plan's gating.

### F5 (MINOR) - §5 DDL sketch contradicts its own idempotency contract
- **Where:** PLAN §5 "Contract" paragraph vs the DDL sketch (lines 149–160).
- **Risk:** The contract requires idempotent guards (`DO $$ IF NOT EXISTS (pg_constraint…)`); the sketch shows plain `ALTER TABLE … ADD CONSTRAINT` with only a comment. PostgreSQL has no `ADD CONSTRAINT IF NOT EXISTS`, so the guard is mandatory, not stylistic.
- **Required change:** Put the `pg_constraint` DO-block guards into the sketch (or annotate that Wave 4 wording will), so implementers do not copy the sketch literally.

### F6 (MINOR) - Redundant index retained next to the new gt_revisions unique constraint
- **Where:** PLAN §5 sketch comment "keep `ix_gt_gt_revisions_challenge_version_id` (0001:649) for now".
- **Risk:** `uq_gt_revisions_challenge_version_revision_no (challenge_version_id, revision_no)` covers the old single-column index's leading column; keeping both is redundant write amplification - contrary to SPEC §6.3's "avoid … index that … harms write throughput" spirit.
- **Required change:** Either drop it inside 0026 (guarded `DROP INDEX IF EXISTS`) or record the measured retention reason in SCHEMA_MAP.md.

### F7 (MINOR) - Merge-conflict surfaces with Archit's PR #93 are not named
- **Where:** PLAN §3 Wave 5 / §8 risk register #1.
- **Risk:** His PR changes `.github/workflows/ci.yml` (+1: his test in a shard), `TODO.md`, `levels.py`, `docs/DATA_MODEL.md` (ARCHIT_STATUS.md:24–31) - the exact files Waves 2/4/6 also edit (shard additions for `test_db4_*`, TODO narrative, levels.py Q16/Q17 near his 479-line, DATA_MODEL participant-key section). Conflicts are likely and trivially resolvable, but the plan has no resolution rule.
- **Required change:** Add to Wave 5: preserve both hunks; never drop his test from the shard matrix (the ci.yml:249–259 guard would catch it - still, state it); never revert the `levels.py:479` conflict-target line; re-verify the three constraint names post-merge (already planned).

### F8 (MINOR) - `_member_context`'s tenant-optional fallback deserves an explicit non-primary statement
- **Where:** PLAN §6 Q32 / §3 Wave 2 Q32.
- **Risk:** `workspace_submissions._member_context` (71–88) matches across tenants when `:tid IS NULL`; giving it the same ordered-LIMIT-1 treatment makes the fallback deterministic but still cross-tenant-capable.
- **Required change:** State that the fence path's primary resolution is `workspace_state.event_id` verified against membership (the §6 explicit-context override), and the ordered query is only a safety net for that path - never the primary.

### F9 (MINOR) - Review-index EXPLAIN evidence should cover the non-default filter shapes
- **Where:** PLAN §5 "Review-items index justification" / EXPLAIN-verification plan.
- **Risk:** The partial index (`WHERE status IN ('open','claimed')`) cannot serve an explicit status filter (review.py:83–85 applies `ri.status = :status` when the client provides one, e.g. `resolved`) or the status-filtered admin counts (admin.py:2716/3320 per the plan's own text). Those paths will keep other plans - fine, but the "actually used / not a duplicate" verdict should be measured against all queue shapes, not only the default path.
- **Required change:** Add the explicit-status and `claimed_by`-filtered variants to the Wave-4 EXPLAIN matrix, or record that they are deliberately outside the index's service range.

### F10 (MINOR) - Deploy-order arrows vs the real ordering mechanism
- **Where:** PLAN §8 deploy order ①→②.
- **Risk:** ①→② reads as a chosen sequence, but the actual mechanism is lexicographic filename glob order at `migrate.sh` time (migrate.sh:53, verified). If the DB-4 PR merges before Archit's, the fork carries 0026 without `0025_event_scoped_flow_uniqueness` for a window - safe by the disjoint-object argument + §6 strategy, but §8 should say so explicitly. ASSUMPTION-3 (no upstream 0026 lands first) is real: the fork's own PR #67 added 0025 recently.
- **Required change:** One sentence in §8 stating the mechanism and the 0026-without-0025_event safety; make the Wave-4 tree re-verification an explicit Wave-4 exit criterion, not only an assumptions-line item.

---

## 2. Factual spot-check results (claim → verified)

| # | Plan claim | Result |
|---|---|---|
| 1 | `flow.get_pointer` / `get_pointer_for_update` predicates are user-only (flow.py:63–64 / 80–81) | **TRUE** |
| 2 | `init_participant_flow` INSERTs carry `event_id` values and use bare `ON CONFLICT DO NOTHING` (flow.py:105–124, ON CONFLICT at 107/115/124) | **TRUE** |
| 3 | `advance_pointer` / `set_level_status` UPDATE / `get_level_status` / `get_all_progress` predicates are user-only (flow.py:141–142 / 162–165 / 191 / 201–202) | **TRUE** |
| 4 | `set_level_status`'s defensive INSERT derives event from a user-global pointer subquery (flow.py:176); INSERT has no ON CONFLICT | **TRUE** |
| 5 | `compute_gate` waiting-list join has no `pp.event_id` predicate (flow.py:321–333) | **TRUE** |
| 6 | `teammate_view`'s five progress joins + pointer join have no event predicates (flow.py:368–372) | **TRUE** |
| 7 | `levels._member` unordered `LIMIT 1` at levels.py:70 | **TRUE** |
| 8 | `put_level_draft`: `ON CONFLICT (author_id, level_no)` at levels.py:479; FOR UPDATE (485–490) and UPDATE (495–501) user-scoped; INSERT already carries event_id | **TRUE** |
| 9 | `get_level_draft` discards `_member`'s result (levels.py:430) and its SELECT is user-scoped (431–441) | **TRUE** |
| 10 | `level_workspace` draft SELECT (380–390), recover pointer UPDATE (536–541), repo-lock pp bulk UPDATE (642–649) all lack event predicates | **TRUE** |
| 11 | auto_submit: `_pending_participants` ptr join lacks event match (73–88); draft lookup at :101 is **not** event-scoped; `scan_and_submit` member resolution is an unordered `LIMIT 1` with no tenant or event filter (348–359) | **TRUE** |
| 12 | 0019: `execution_jobs.team_id` FK **exists** (:140); `execution_jobs.worker_id` column is **absent** (135–164); `execution_leases.worker_id TEXT` nullable no FK (:184); `execution_results.lease_id UUID` nullable no FK (:202); `execution_workers.worker_id TEXT PRIMARY KEY` (:10) | **TRUE** |
| 13 | 0001:519 `ix_app_users_email` is UNIQUE on bare `(email)`; `gt.gt_revisions` (0001:604–612) has no FK and no `(challenge_version_id, revision_no)` unique; only `ix_gt_gt_revisions_challenge_version_id` (0001:649) | **TRUE** |
| 14 | Migration inventory: 25 files, duplicate 0005 ×2, no 0016, single 0025; migrate.sh applies per-file in one psql session under advisory lock 8675309, filename-PK tracking, lexicographic glob (migrate.sh:53, 49–66) | **TRUE** |
| 15 | conftest: PGPORT default 5434 (conftest.py:25), local bootstrap dev_db.sh+migrate.sh (71–90), **no skip markers anywhere** (read 1–198); ci.yml: `CI_PREPARED_DB=1` (152–156), `postgres:17-alpine` service (159–172), unreferenced-test guard (249–259); pytest.ini:3 `timeout = 120` | **TRUE** |
| 16 | Sibling resolvers unordered `LIMIT 1`: workspace.py:70, auth.py:570 (`/v1/me`), workspace_submissions.py:78–79 (tenant-optional); jobs.py:105 ptr join lacks event match; admin_levels.py:111–118 bulk pp UPDATE lacks event; `level_submissions._compute_diff_from_draft` user+level only (108–115); auth.py:84–94 login is a global `lower(email)` `FOR UPDATE` + `.first()` | **TRUE** |
| 17 | Review queue SQL: default filter `ri.status IN ('open','claimed')` (review.py:88), `ORDER BY ri.priority, ri.created_at, ri.id LIMIT :n` (review.py:118) - the plan's partial index matches the default path exactly | **TRUE** |
| 18 | `team_members` is `UNIQUE (team_id, user_id)` only (0001:401–411) - multi-event membership per user is structurally possible today (underpins F1/F2) | **TRUE** |

**Spot-check score: 18/18 verified true.** No factual claim sampled was false. STATUS.md:16/33 and ARCHIT_STATUS.md's PR #93 changed-file list were also cross-checked and match the plan's citations.

---

## 3. Red-team verification: the §6 conflict-target strategy under BOTH schemas

Reasoned statement by statement against the live code:

1. **Read predicates (Q1/Q2/Q4–Q7):** the current keys (`UNIQUE(user_id)` / `(user_id, level_no)`) are strictly narrower than `(event_id, user_id[, level_no])`, so an event-scoped `WHERE` selects the same single row on single-event data (or none) under old keys, and exactly the right row under Archit's keys. **Correct both schemas.**
2. **Bare `ON CONFLICT DO NOTHING` inserts (flow.py:107/115/124):** under old keys the violation is on `user_id`, under new keys on `(event_id, user_id[, level_no])`; bare DO NOTHING swallows either and preserves the mount-race idempotency under both. The swallowed-violation imprecision is documented. **Correct both schemas.**
3. **`levels.py:479` explicit target:** an event-scoped `ON CONFLICT (event_id, author_id, level_no)` has no matching unique index under the current `(author_id, level_no)` key, so PostgreSQL would raise 42P10 ("no unique or exclusion constraint matching the ON CONFLICT specification") on **every** draft save and break current-main CI - deferring the flip to Wave 5 is the only strategy that is simultaneously CI-green pre-merge and fully activating post-merge (matches ARCHIT_STATUS integration #4 and SPEC §7 deploy ordering). **Correct.**
4. **`FOR UPDATE` lock predicates:** under the old schema, `(event_id, user_id)` equality can still drive the user_id unique index and filter; under the new schema `ux_participant_pointers_event_user` matches exactly (plus Archit's `ix_app_participant_pointers_user_id`). `get_pointer_for_update` remains the single lock entry point. **Correct both schemas.**
5. **UPDATE predicates (advance/set_level_status/recover/repo-lock/admin override):** under old keys a second-event row cannot exist (user-global unique), so the event predicate matches the one row or nothing - no cross-event mutation is possible under either schema; under new keys it is precise. **Correct both schemas.**
6. **Joins (compute_gate:326, teammate_view:368–372, `_pending_participants` ptr join, jobs.py:105, release-barrier pending count):** adding event equality under old keys is tautological (each user has at most one row per level, so both join sides carry the same row's event) - a no-op; under new keys it is mandatory. **Correct both schemas.**

**Conclusion:** the ordering strategy is genuinely correct under both schemas; the only real gap is F1 - the transitional *application-level* crash modes in the init / defensive-insert / draft-save paths, which are consequences of the "predicates now" half, not of the conflict-target choices themselves, and are currently undocumented.

---

## 4. Other red-team targets - clean

- **Data-loss / migration preflight:** gt_revisions orphan + duplicate preflights fail closed before DDL; execution-lease/result orphan preflights present; email preflight gated in Wave 3; RESTRICT choices match SPEC §6.1/§6.2 defaults; nullable `worker_id`/`lease_id` semantics preserved; no auto-repair or merge anywhere. (F5/F6 are wording/verbosity issues only.)
- **Login/multi-tenant ambiguity:** nothing activation-adjacent outside the decision gate - Wave 3 is design+preflight+gated-implementation only; index migration ordered strictly last; the no-slug row-count fold into `AUTH_INVALID_CREDENTIALS` is non-enumerating and behavior-neutral while the global index still forbids cross-tenant duplicates. Wave 2's `_member` determinism is the one behavior-adjacent item (F2).
- **Migration ordering/numbering:** 0026 chosen from the live tree; duplicate-number convention validated against the actual `0005_*` pair and the filename PK in `app.schema_migrations`; two-0025 collision reasoning (`e` < `l`) verified against migrate.sh:53; disjoint-object argument verified. (F10 asks for the mechanism sentence; F7 for conflict rules.)
- **Destructive-constraint rollout:** nothing breaks old code mid-rollout except the F1 window; the §6 strategy was explicitly built for schema-agnostic deploy; email ordering forbids the known cross-tenant-takeover coupling.
- **Scope discipline:** no `challenge_commands.created_by` absorption (owner-gated, excluded); no REM-002/DB-5/DB-1/DB-6/DB-7; no scoring/gate/publication semantics changes; no auth redesign; TODO §4 DB-4 canonical list fully represented (email, gt_revisions, the two real execution FKs, review index, query integration) - no silent drops.
- **File ownership:** flow.py/levels.py/auto_submit.py edits stay Devansh-owned per SPEC §3.1; Archit's migration file never touched; his levels.py conflict-target line preserved (F7 names the remaining coordination gap).

---

## 5. What the plan got right (brief)

1. **Fact discipline:** 18/18 sampled claims verified true - an unusually clean evidence base (SOURCE_MATRIX's phantom-column and stale-audit verdicts are correct).
2. **The schema-agnostic conflict strategy** is the correct (and only) design that is simultaneously CI-green pre-merge, correct under old keys, and fully activating on Archit's keys - reasoned through and confirmed above.
3. **Ownership preservation:** Archit's migration/filename/tests/PR are ring-fenced with a concrete integration contract and a re-verify step.
4. **Email gating done right:** decision-gated, index-last, non-enumerating, with the takeover coupling called out; preflight SQL ready.
5. **Honest PG gating:** no fake local-green claims; CI-of-record fallback explicit; test-file shard guard respected.
6. **Exhaustive call-site coverage:** the Q1–Q38 sweep matches QUERY_MAP, which itself matched every line I sampled.

---

## 6. Required changes before Wave 2 starts (summary)

1. **F1:** Add the transitional-semantics subsection (three crash modes, file:line) + chosen mitigation (accept-with-documentation or ambiguity-error guard) + one pre-merge multi-membership test.
2. **F2:** Record the deterministic-`_member` interim as a dated DECISIONS.md entry gated on Q3, surfaced in the PR description, before the Wave-2 merge.
3. **F3/F4:** Extend the multi-event matrix (repo-lock + admin-override rows) and specify the pre-DB-4 upgrade-path test mechanism.
4. **F5–F10:** fold the six MINOR wording/coverage fixes into §5/§7/§8 during the planner revision loop.

The plan is accepted conditional on items 1–3 being incorporated into PLAN.md (planner revision loop) before Wave 2 entry; items 4 are desirable but non-gating.
