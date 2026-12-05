# REVIEW_W1_ITER2_R1.md - Wave 1, iteration 2, reviewer R1 (fresh context)

**Reviewer:** R1, independent fresh-context reviewer (no prior exposure to this project; iteration-1
reports read only AFTER this reviewer's own findings were fixed - any match is convergent
evidence, not influence).
**Repo:** `/home/z/my-project/bug-hunt-hackathon`, branch `fix/db-4-event-scoped-state-integrity`,
HEAD `67ffc8a` + uncommitted doc edits (verified docs-only, see item 5).
**Scope:** `EVENT_AUTHORITY_DESIGN.md` rev 2 (uncommitted), Wave-1 records in `STATUS.md` /
`WAVE_LOG.md`, against `PLAN.md` §6, `QUERY_MAP.md`, `DECISIONS.md` (D-2), and the actual code.

**Method:** all nine D-2 sites read at the cited lines; flow.py read in full (398 lines) and every
line-cite in §3/§4/§5 re-verified; full re-grep of every `flow.*` caller (app + tests + seed +
scripts) for the eight renamed signatures; sweep for membership-`LIMIT 1` shapes beyond the nine
(`leaderboard.py`, `admin_malpractice.py`, `admin.py`, `auth.py:105`, `workspace.py:712`,
`execution/practice.py:386`, `artifact_lifecycle.py`); schema checks (`0001_init.sql`: events
status/created_at NOT NULL, `team_members UNIQUE(team_id, user_id)`); `pytest --collect-only`
on the exact WAVE_LOG file lists (53 / 85 - matches); smoke run of `test_flow_gates` +
`test_flow_uploads` on the live local PG (26 passed).

---

## Verdict: **SATISFIED-WITH-NITS - 0 BLOCKER / 0 MAJOR / 5 MINOR (+2 nits)**

The two iteration-1 majors are verifiably fixed and correct against the code; the contract is
internally consistent, code-accurate at every site I checked, and safe to hand to Wave-2 code
agents. Remaining findings are documentation-precision items, all foldable in one doc edit; none
can produce silently-wrong code (the mandatory `event_id` parameter compile-forces every missed
call site).

## Findings (numbered; severity + cite + fix)

1. **MINOR - §4/§5 workspace_submissions block enumeration imprecise.**
   `EVENT_AUTHORITY_DESIGN.md` §4 says "the flow-call block `:506-520` (`init_participant_flow`,
   `get_level_status`, `set_level_status` ×2, `advance_pointer`)" and §5 cites "the sibling
   `assert ptr is not None` … at `workspace_submissions.py:506`". Actual code: the assert is at
   **:505** (:506 is `current_status = flow.get_level_status(...)`); the block spans **:500-520**
   (`init_participant_flow` at :500, outside the stated range); `set_level_status` appears **×3**
   (:510, :515, :520), not ×2. QUERY_MAP T4 already has the correct list (:500/506/510/513/515/520).
   Fix: re-state the block as `:500-520`, ×3, and move the assert cite to :505. (A missed call
   cannot ship silently - the new `event_id` positional param makes it a TypeError at import/test
   time - so minor, not major.)
2. **MINOR - DECISIONS.md D-2 not updated to the design's nine-site scope.**
   D-2 (DECISIONS.md:44-62) still lists **five** sites, says "tenant predicates preserved exactly
   as today" (now contradicted by §2's added `e.tenant_id` predicate at `submissions.py:154`),
   and omits the `tm.team_id` final tiebreak now in §2's target ORDER BY. Iteration-1 R1-M2's
   required fix explicitly asked for the D-2/QUERY_MAP amendment. The design is the operative
   coding contract (superset, strictly stricter), but the decision record an auditor reads now
   diverges from it. Fix: one-paragraph D-2 update (nine sites, added tenant predicate at
   submissions.py:154 as REM-001 closure, `tm.team_id` tiebreak); optionally note the QUERY_MAP
   sibling-list as superseded by §2.
3. **MINOR (carried from iter-1, both reviewers) - §3 teammate_view row miscount persists.**
   "all five `pp_levelN` LEFT JOINs + the `ptr` join" - there are **four** `pp_levelN` joins
   (flow.py:368-371) plus the `ptr` join (:372) = five LEFT JOINs total. A literal-minded agent
   hunts for a nonexistent fifth `pp_levelN`. Fix: "the four `pp_levelN` joins plus the `ptr`
   join (five LEFT JOINs total)".
4. **MINOR (carried from iter-1 R1-M3) - test raw-SQL mirrors still not enumerated in §4.**
   §4's tests bullet covers "every direct `flow.*` call" only. QUERY_MAP T4 also flags raw-SQL
   mirrors, esp. `test_release_barrier_and_late_mutations.py:443-452` (mirrors jobs.py's
   pending-count query per its own keep-in-sync comment; needs the same `ptr.event_id = pp.event_id`
   predicate once jobs.py:105 gains it), plus `test_worker_auto_submit.py` / `test_flow_repo_lock.py:98`
   / `test_flow_gates.py:325` / `test_admin_levels.py:174/460/471` user-keyed rows. Single-event
   fixtures stay green either way; enumerate update-or-N/A per mirror so the exit check is provable.
5. **MINOR (carried from iter-1 R1-M6 / R2-F6) - WAVE_LOG baseline lacks its reproduction
   precondition.** Both iteration-1 reviewers reproduced 53/85 only on a freshly
   migrated/pristine DB; re-running against post-baseline local state crashes mid-reset
   (FK cascade). One WAVE_LOG line ("freshly migrated DB, or `seed --reset` twice") makes the
   recorded numbers one-command reproducible for the Wave-2 post-change evidence run.
6. **NIT - §4 jobs.py:105 wording.** "ptr join gains `ptr.event_id` from the job's event context"
   is loose; the precise form (QUERY_MAP T4 / auto_submit symmetry) is `AND ptr.event_id =
   pp.event_id` (pp is already stage-event-scoped at jobs.py:112). One clause.
7. **NIT - §2's N/A list omits two already-deterministic membership picks.** My independent sweep
   found `admin_malpractice.py:128-141` (tenant-scoped, `ORDER BY tm.joined_at DESC`, FOR UPDATE OF
   t) and `leaderboard.py:137-148` (`my_results`, event-explicit, ordered). Both are deterministic
   today (no action needed; different pick-policy than D-2's, disclosed residual at most), but one
   N/A line each would make the "nine is the complete sweep" claim provably exhaustive. Also
   checked and fine (existence checks, not resolvers): `auth.py:105`, `leaderboard.py:62-73`,
   `workspace.py:611/712`, `execution/practice.py:386`, `admin.py:1228/1296` (event-explicit).

**Benign delta noted (no action required):** §5.2's "final re-UPDATE" after the idempotent
defensive INSERT goes beyond PLAN §6's stated mitigation (idempotent INSERT only). It is
race-tolerant hardening (closes the concurrent-insert lost-status window), a deterministic no-op
under old keys, and touches no API shape - but it is a design-side addition that reviewers of the
Wave-2 code will encounter without a PLAN-side paper trail; one sentence in §5.2 flagging it as an
intentional addition beyond PLAN §6 mode-2 text would prevent it being "found" as scope creep.

## Spot-check table (all verified against the working tree this session)

| # | Claim (design cite) | Code evidence | Result |
| --- | --- | --- | --- |
| 1 | §2 nine D-2 sites exist as described: `levels.py:70` | `routers/levels.py:63-76` joined tm⋈t⋈e, tenant predicate, `LIMIT 1` | TRUE |
| 2 | `routers/workspace.py:70` | `routers/workspace.py:63-79` same shape, SELECT `tm.team_id, t.event_id, e.tenant_id, e.status` | TRUE |
| 3 | `workspace_submissions.py:79` | `workspace_submissions.py:71-88` tenant-optional `(tid IS NULL OR e.tenant_id=:tid)`, `LIMIT 1` | TRUE |
| 4 | `auth.py:570` /me team | `auth.py:564-576` SELECT `t.id, t.name, t.join_code, e.id, e.slug, e.status`; row → `dict(team)` verbatim; `ORDER BY tm.team_id` legal (non-DISTINCT) | TRUE |
| 5 | `app/workspace.py:501/572` | `workspace.py:494-507` / `:567-578` joined + tenant predicate, `LIMIT 1` | TRUE |
| 6 | `submissions.py:154` "currently tenant-less" | `routers/submissions.py:149-160` `WHERE tm.user_id=:u LIMIT 1`, no tenant; `p.tenant_id` available; member["event_id"] → stage lock :176-178 | TRUE |
| 7 | `challenges.py:27` bare `team_members` LIMIT 1; joined form prescribed | `routers/challenges.py:25-30` `SELECT team_id FROM app.team_members WHERE user_id=:u LIMIT 1`; prescribes tm⋈t⋈e + tenant + ORDER BY returning `tm.team_id` (same None-handling downstream) | TRUE |
| 8 | `auto_submit.py:353` stage-event filter | `auto_submit.py:348-359` joined, no tenant/event filter today; `stage` carries `st.event_id` (:43, :347); scheduler has no Principal → no tenant filter is correct | TRUE |
| 9 | ORDER BY SQL-valid at all sites | all nine join tm⋈t⋈e after the challenges.py prescription; `e.status`/`e.created_at` NOT NULL (0001:67/77); `team_members UNIQUE(team_id,user_id)` (0001:408) makes `tm.team_id` tiebreak meaningful | TRUE |
| 10 | §3 signature table | `get_pointer`:59 / `get_pointer_for_update`:74 / `init`:91 (event param present; assert at :129) / `advance_pointer`:133 / `set_level_status`:149-186 (defensive INSERT 172-186, pointer-subquery at :176) / `get_level_status`:189 / `get_all_progress`:197 / waiting-join at :326 / `teammate_view`:357-380 / unchanged: `level_stage`:215, `require_gate`:345, `_effective_end`:231, `is_team_lead`:383 | TRUE (join-count nit, finding 3) |
| 11 | §4 levels 7 direct statements | draft SELECTs :383-384 / :434-435; PUT :479 `ON CONFLICT (author_id, level_no)`, :487 FOR UPDATE, :495-497 UPDATE; recover UPDATE :538; repo-lock UPDATE :644; `_member` discarded at :430 | TRUE (7 statements exact) |
| 12 | §4 caller coverage | full re-grep: levels.py 33 call sites; auto_submit :221/:224/:249/:263/:322/:323/:325 + ptr join :77 + draft :101; workspace_submissions :212 + :500-520 (finding 1); admin_levels :113/:196; seed.py:985 (event passed - "verify, don't rewrite" accurate); test_worker_flow.py direct calls | TRUE except enumeration nits (findings 1, 4) |
| 13 | §5 mitigations vs PLAN §6 | §5.1 = mode 1 (`FlowError` ⊂ `ApiError`; `NOT_FOUND` the existing 4xx family, advance_pointer precedent); §5.2 = idempotent INSERT (+ benign re-UPDATE delta); §5.3 = mode 3 (:485-492 cite exact; 4xx draft-conflict family) | TRUE |
| 14 | §6 no-change list / /me rule | SELECT-preservation explicit in §2 AND §6; nothing alters response shapes (ORDER BY adds no column; submissions.py:154 cross-tenant outcome → 403 = intended REM-001 closure; challenges.py:27 returns same team_id-or-None; levels.py:479 stays `(author_id, level_no)`) | TRUE |
| 15 | §7 baseline evidence | `--collect-only`: 53 and 85 exactly; smoke run gates+uploads = 26 passed on live PG 16.2 :5434; WAVE_LOG/STATUS records match | TRUE |
| 16 | Git state docs-only | `git diff --stat` since 67ffc8a: EVENT_AUTHORITY_DESIGN.md (45+/18-), STATUS.md (stale PG blocker removed); untracked: the two iter-1 review docs; zero backend/ changes | TRUE |

## Iteration-1 fix verification (convergent with my independent findings)

| Iter-1 finding | Folded? | Evidence |
| --- | --- | --- |
| R1-M1 / R2-F2 (auto_submit:353 stage-event, not tenant) | **YES** | §2 bullet: `AND t.event_id = CAST(:e AS uuid)`, ":e is the stage row's event_id … NOT a tenant/user event resolution"; matches code + QUERY_MAP T3 |
| R1-M2 (four extra D-2 sites) | **YES in design** (records not - finding 2) | §2 lists all four; each verified against code |
| R1-minor STATUS stale PG blocker | **YES** | STATUS.md diff removes it |
| R1-M4 (tenant-heuristic N/A list) | **YES** | §2 "Explicit N/A": auth.py:579+, deps.py:381+, state.py:113/138/220 - all verified ordered/tenant-wide |
| R1-M5 / R2-F4 (`tm.team_id` tiebreak) | **YES** | §2 target ORDER BY ends `t.event_id, tm.team_id` |
| R2-F1 (/me "SAME shape" foot-gun) | **YES** | §2 now "ONLY the added ORDER BY … SELECT list and WHERE predicates are otherwise preserved exactly as today"; full-SQL block removed |
| R2-F3 (workspace_submissions flow-call block) | **YES in substance** (imprecise - finding 1) | §4 names the block + functions |
| R1-M2-minor / R2-F5 (teammate_view miscount) | **NO** - finding 3 | §3 unchanged wording |
| R1-M3 (test raw-SQL mirrors) | **NO** - finding 4 | §4 tests bullet unchanged in scope |
| R1-M6 / R2-F6 (pristine-DB precondition) | **NO** - finding 5 | WAVE_LOG unchanged |
| R2-F7 (old-key no-op disclosure) | **PARTIAL** | §5.2 "idempotent under old keys" gestures at it; explicit line still absent |

## Go/No-Go for Wave-2 code agents

**GO.** Zero blockers, zero majors; both iteration-1 majors verifiably folded and code-accurate.
The five minors are documentation-precision items - recommend the orchestrator folds findings 1-3
(one pass over §3/§4/§5 + D-2, ~15 lines) before dispatching code agents, and 4-5
opportunistically with the Wave-2 test work. Wave-2 entry gate ("no outstanding blocker/major")
is met.
