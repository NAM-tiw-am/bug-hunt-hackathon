# DB-4 Wave 1 - Review Iteration 2, R2 (fresh context)

**Reviewer:** R2, independent fresh-context reviewer (general-purpose sub-agent; no prior
exposure to this project). Iteration-1 review files were read only AFTER my own findings
were fixed (per the fresh-context protocol).
**Scope:** `EVENT_AUTHORITY_DESIGN.md` (rev 2, uncommitted edits - the Wave-2 coding
contract) + Wave-1 records in `STATUS.md`/`WAVE_LOG.md`, against `PLAN.md` §6,
`QUERY_MAP.md`, `DECISIONS.md` (D-2). Branch `fix/db-4-event-scoped-state-integrity`,
HEAD `67ffc8a` + uncommitted doc edits; verified `backend/` is byte-identical to
`bc94980`, so the design's line cites are valid.
**Method:** full reads of `auto_submit.py`, `flow.py`, and the cited regions of
`routers/submissions.py`, `routers/challenges.py`, `routers/levels.py`, `routers/auth.py`,
`routers/state.py`, `routers/admin_levels.py`, `routers/workspace.py`,
`workspace_submissions.py`, `workspace.py`, `jobs.py`, `level_submissions.py`,
`deps.py`; schema verification against `migrations/0001_init.sql` and
`migrations/0003_four_level_flow.sql`; independent `pytest --collect-only` count check of
both claimed baseline suites; PG cluster liveness check.

**Verdict: SATISFIED-WITH-NITS - 0 BLOCKER / 0 MAJOR / 6 MINOR (+3 NIT).**
**Go/No-Go for handing the contract to Wave-2 code agents: GO.**

The iteration-1 majors are verifiably folded and correct (§2's auto_submit stage-event
pinning; the extended nine-site sweep incl. submissions.py:154 + challenges.py:27; the
§2 bold SELECT-list-preservation rule; the §4 workspace_submissions flow-call block).
Every prescription I traced is implementable exactly as written at the cited sites; the
ORDER BY is NULL-safe and total on the real schema; the authority chain admits no
caller-supplied event. Remaining findings are documentation-precision/governance items,
all foldable in one doc pass; none blocks Wave-2 entry.

---

## Independent check results (the six assigned checks)

**1. `auto_submit.py` (full read; §2 :353 / §4 :77, :101) - IMPLEMENTABLE AS WRITTEN.**
- `scan_and_submit` :347-359: the member query is `SELECT tm.team_id, t.event_id,
  e.tenant_id FROM tm⋈t⋈e WHERE tm.user_id = :u LIMIT 1` - unordered, no tenant, no event
  predicate (QUERY_MAP T3 row 348-359 accurate). The stage's `event_id` IS in scope: the
  loop var `stage` comes from `_expired_levels`, whose SELECT includes `st.event_id`
  (:43). Binding `{"u": user_id, "e": str(stage["event_id"])}` with the prescribed
  `AND t.event_id = CAST(:e AS uuid)` + ORDER BY is a mechanical edit; `e` is already
  joined, so all four ORDER BY keys resolve without touching the SELECT list. The §2
  text ("the stage decides", not a tenant/user resolution) is implementable and matches
  QUERY_MAP T3 / PLAN Q30 (PLAN §6: "gains the stage's `event_id` filter").
- :77 `_pending_participants`: the ptr join is user-only today (`ON ptr.user_id =
  pp.user_id`); `pp.event_id = (SELECT event_id FROM app.stages WHERE id = :s)` is already
  in the WHERE, so §4's "`ptr.event_id = stage.event_id`" lands as
  `ptr.event_id = pp.event_id` (QUERY_MAP T3's exact form). `participant_pointers.event_id`
  exists (0003:46, NOT NULL). Accurate.
- :101 draft SELECT: `level_drafts` HAS `event_id` (0003:72); `member` is in scope in
  `_auto_payload_for` (param; `event_id = str(member["event_id"])` at _auto_submit_one
  :202). The `AND event_id = :e` addition is implementable. Accurate.

**2. `submissions.py` :140-170 / `challenges.py` :20-40 - IMPLEMENTABLE AS DESCRIBED.**
- `create_submission` (:123-160): `p: Principal = Depends(get_principal)` at :128;
  `Principal.tenant_id` exists (deps.py:190, selected at deps.py:209) and is populated
  for every authenticated caller - so §2's "add `e.tenant_id = CAST(:tid AS uuid)`
  (Principal.tenant_id) plus the ORDER BY" for the member query at :149-160 (WHERE line
  :154 - cite exact) is implementable; today's query is verbatim tenant-less + unordered,
  so the design's premise is accurate. The ORDER BY keys resolve: `e` is joined (SELECT
  includes `e.status AS event_status`; `e.status` remains a valid ORDER BY reference).
- `challenges._participant_team_id` (:25-30): today a bare `team_members` LIMIT 1 (:27 -
  cite exact). The prescribed joined form (tm⋈t⋈e + tenant predicate + ORDER BY,
  returning `tm.team_id`) is implementable: `p: Principal` is the function's param
  (p.tenant_id available; the same file already uses `p.tenant_id` at :44). All three
  callers (:93, :146, :190) consume ONLY the returned team_id string - no response-shape
  consequence; `team_id → tm.team_id` is column qualification, not a SELECT-list change
  (consistent with §2's bold rule, which protects rows embedded verbatim in responses).

**3. `workspace_submissions.py` :490-525 - COVERED BY §4/§5, with citation nits (M1).**
- The two raw pointer FOR UPDATEs are at :496 and :502 - §4's cites exact. Both gain
  `AND event_id = CAST(:e AS uuid)` with `:e` = the function's `event_id` parameter.
- `event_id` provenance traced: `_close_team_level` receives `event_id=` from
  `submit_workspace_level` (:445-447), which derives it at :146-147 from
  `_member_context` (membership) and cross-verifies it against the workspace row's
  `event_id` at BOTH fences (:171 pre-lock, :246 post-lock, mismatch → 404). So the
  event keyed into the raw FOR UPDATEs is simultaneously membership-derived and
  workspace-fenced - §4's "event-keyed on the fenced `workspace_state.event_id`,
  cross-checked with membership" is accurate.
- §4's flow-call block IS covered (init_participant_flow, get_level_status,
  set_level_status, advance_pointer all named) but the enumeration/cite is imprecise -
  see M1. §5.1 covers the sibling `assert ptr is not None` - actual line :505, not :506
  (folded into M1). §3's new signatures make every such call compile/runtime-forced,
  so a missed site fails loudly (TypeError), not silently.

**4. ORDER BY NULL-safety / determinism on the real schema - CONFIRMED.**
`app.events.status` VARCHAR(20) NOT NULL (0001:67); `app.events.created_at` TIMESTAMPTZ
NOT NULL (0001:77); `app.teams.event_id` UUID NOT NULL (0001:242);
`app.team_members.team_id` UUID NOT NULL (0001:404). So `(e.status = 'live')` is never
NULL (boolean), `e.created_at DESC` is NULL-safe, and `t.event_id, tm.team_id` are
non-NULL UUIDs. `UNIQUE (team_id, user_id)` (0001:408) makes the 4-key ORDER BY a total
order over a user's candidate memberships: live-first, then newest, then event, then
team - deterministic. `tm.team_id` final tiebreak IS present in §2's ORDER BY (line 34).
All nine D-2 sites join `e` (verified per-site), so the ORDER BY needs no SELECT-list
change.

**5. §1 authority / §2 bold rule - CONFIRMED.** §1's four authority classes match the
code: participant = `_member(s, p)` (server-derived; workspace = member event cross-equal
to `workspace_state.event_id`; admin = path event + `tenancy.require_event_in_tenant`
(verified in use, e.g. admin_levels.py:181); worker = stage row's event. No §2/§3/§4
prescription takes event from request body/params; auto_submit binds `:e` from the stage
row, submissions/challenges from `Principal.tenant_id`, workspace from the fenced event.
§2's bold rule is honored: every D-2 change is ORDER BY (+ WHERE predicates); no
SELECT-list replacement anywhere (challenges' `tm.team_id` qualification aside, which
returns the same single column; §6 reiterates the /v1/me and embedded-row preservation).

**6. Baseline/PG evidence - corroborated.** `pytest --collect-only` on the exact WAVE_LOG
file sets: flow suite (gates+submissions+repo_lock+uploads+**flow_auto_submit**) = **53**
collected; auth/worker/review/participant set (auth, auth_http_lifecycle, worker_flow,
worker_auto_submit, review_claim_release, participant_public_state) = **85** collected.
Cluster live on 127.0.0.1:5434 (accepting connections); binaries verified at
`/home/z/my-project/tools/pg17/bin`; STATUS/WAVE_LOG/§7 mutually consistent incl. the
PG16-vs-CI-17 delta. (Both iteration-1 reviewers reproduced the numbers as green runs; I
verified the counts and environment, which suffices for a docs-only wave.)

---

## Findings (numbered; severity + cite + required fix)

**M1 (MINOR - new, introduced by the iteration-1 fold): §4's workspace_submissions
flow-call block mis-enumerates the calls.** §4: "the flow-call block `:506-520`
(`init_participant_flow`, `get_level_status`, `set_level_status` ×2, `advance_pointer`)".
Actual code: `init_participant_flow` at **:500** (outside the cited range), `get_level_status`
:506, `set_level_status` **×3** (:510, :515, :520 - the :520 one is the else-branch
"behind it" call), `advance_pointer` :513. QUERY_MAP T4 (its own cited inventory, row
":500, 506, 510, 513, 515, 520 … set_level_status×3") is correct - the contract
mis-transcribed it. Related: §5.1 cites the sibling assert at ":506"; actual :505.
Failure mode of a literal-minded agent is a loud TypeError (mandatory new event_id
param), not silent wrong-event - but a Wave-2 contract must not disagree with its own
inventory. **Fix:** reword to "the flow-call block :500-522 (init_participant_flow :500,
get_level_status :506, set_level_status ×3 at :510/:515/:520, advance_pointer :513)";
§5.1 cite → :505.

**M2 (MINOR - new): DECISIONS.md D-2 text not reconciled with the folded `tm.team_id`
tiebreak.** §2 now mandates `ORDER BY (e.status='live') DESC, e.created_at DESC,
t.event_id, tm.team_id` (folding iter-1 R1-M5/R2-F4), but D-2's interim-behavior line
still reads "(live event first, then newest event, then `event_id`)". PLAN §6 F2
obligation (c) requires each site's comment to cross-reference D-2, and the PR
description must describe the D-2 interim - the record and the contract now specify
different ORDER BYs. **Fix:** amend D-2's ruling line to "…then `event_id`, then
`team_id` (final same-event multi-team tiebreak per EVENT_AUTHORITY_DESIGN §2)".

**M3 (MINOR - new): PLAN §3 Wave-2 exit site list is stale vs the design's nine sites.**
PLAN line 71 still enumerates the original five `LIMIT 1` sites; the design now sweeps
nine (adds submissions.py:154, challenges.py:27, app/workspace.py:501/572). An exit
check run against PLAN's parenthetical would under-verify. **Fix:** update the PLAN §3
Wave-2 exit parenthetical to the nine sites (or mark it "including / non-exhaustive").

**M4 (MINOR - carried unfixed from iter-1 R2-F5): §3 teammate_view join miscount.**
"all five `pp_levelN` LEFT JOINs + the `ptr` join" - actual: FOUR `pp_levelN` joins
(flow.py:368-371) + the ptr join (:372) = five LEFT JOINs total. **Fix:** reword per
iter-1's required fix ("all four pp_levelN joins plus the ptr join - five LEFT JOINs
total").

**M5 (MINOR - carried unfixed from iter-1 R1-M3): §4's test obligation covers only
`flow.*` signature updates.** QUERY_MAP T4 additionally flags raw-SQL test mirrors
needing the same predicates (test_release_barrier_and_late_mutations.py:443-452 ptr
join; test_worker_flow.py:63/67/116; test_worker_auto_submit.py raw UPDATE/SELECTs;
test_flow_repo_lock.py:98; test_flow_gates.py:325; test_admin_levels.py:174/460/471;
test_security_dependencies.py:276/285). Single-event fixtures keep them green, so
nothing breaks, but "update-or-N/A per mirror" isn't provable from the contract.
**Fix:** one §4 line enumerating the mirrors (or an explicit N/A rationale).

**M6 (MINOR - carried unfixed from iter-1 R1-M6/R2-F6): WAVE_LOG baseline lacks its
reproducibility precondition.** Both iter-1 reviewers found the 53/85 reproduction
requires a pristine (freshly migrated / double `--reset`) DB; dirty post-suite state
crashes mid-reset (seed.py:645-647's own warning). One WAVE_LOG line recording the
precondition makes the recorded numbers one-command reproducible and prevents a false
"environment failure = code failure" read at post-change evidence time.

**NITs:** (n1) §7's file list "flow+submission+repo-lock+uploads = 53" omits
`test_flow_auto_submit`, the fifth file that makes up the 53 (WAVE_LOG has the precise
list; collect-only verified 53). (n2) §4's `level_submissions.py:110` phrase "event
sourced from the owning submission's level/stage event" is loose - for levels.py submit
the event is the member-derived local; for auto-submit the stage/member event; the
parenthetical (server-owned authority) saves it. (n3) §4's `jobs.py:105` "from the job's
event context" - jobs.py holds `stage_id` (`:s`), the event arrives via subquery;
QUERY_MAP T4's exact `ptr.event_id = pp.event_id` form is the tighter instruction.

---

## Fold verification (iteration-1 findings vs current rev-2 design)

- R1-MAJOR-1 / R2-F2 (auto_submit :353 stage-event pinning): **folded correctly** - §2
  now prescribes `AND t.event_id = CAST(:e AS uuid)` from the stage row, explicitly "NOT
  a tenant/user event resolution", citing QUERY_MAP T3 / PLAN Q30; independently
  verified implementable (check 1).
- R1-MAJOR-2 / R2-F2 (four extra resolvers): **folded** - submissions.py:154 and
  challenges.py:27 prescriptions added and accurate; app/workspace.py:501/572 added to
  the full-join list (both verified unordered + tenant-filtered today).
- R2-F1 (SELECT-list preservation): **folded** - §2's bold rule + §6 reiteration; verified
  honored (check 5).
- R2-F3 (workspace_submissions flow-call block): **folded** - §4 now names the block and
  the calls, but with M1's transcription defects.
- R1-M5 / R2-F4 (`tm.team_id` tiebreak): **folded into the design's ORDER BY**, but D-2's
  record text not updated (M2).
- R1-M1 (STATUS stale PG blocker): **folded** - Blockers now says PG is no longer a
  blocker. R1-M4 (N/A the tenant heuristics): **folded** - §2 "Explicit N/A" list;
  verified all three cites (auth.py:579+, deps.py:381+, state.py:113/138/220) are
  deterministic tenant-scoped selectors, not membership picks.
- R1-M3 / R1-M6 / R2-F5 / R2-F6: **not folded** (M5/M4/M6 above). R2-F7 (§5.2 no-op
  disclosure): not folded; remains a nit.

## Go/No-Go

**GO.** The contract is implementable exactly as written at every traced site, the
authority chain is sound, the D-2 ORDER BY is NULL-safe/deterministic on the real schema,
and all iteration-1 majors are correctly folded. M1-M6 are one doc pass (contract
precision + record consistency) - recommended to fold before or alongside the Wave-2
handoff so code agents transcribe correct call counts, but none makes the contract
unsafe or un-implementable: the signature changes compile-force every flow-call site
(quiet misses are impossible), and the remaining items are records hygiene.
