# REVIEW_W1_ITER1_R1.md - Wave 1, iteration 1, reviewer R1 (fresh context)

**Reviewer:** R1, independent fresh-context reviewer (no prior exposure to this project or any
other reviewer's report). Repo `/home/z/my-project/bug-hunt-hackathon`, branch
`fix/db-4-event-scoped-state-integrity`, HEAD `67ffc8a` (verified).

**Scope reviewed (Wave 1, docs only):** `EVENT_AUTHORITY_DESIGN.md` (the Wave-2 coding
contract), the Wave-1 additions in `STATUS.md` + `WAVE_LOG.md`, against `PLAN.md` §6,
`DECISIONS.md` (D-2/D-4), `QUERY_MAP.md`, `SPEC.md` §4.2, and the actual code.

**Method / evidence produced this session:**
- Read in full: `backend/app/flow.py` (398 lines), `backend/app/routers/levels.py` (all
  QUERY_MAP-cited regions), `backend/app/auto_submit.py`, `workspace_submissions.py`,
  `jobs.py`, `level_submissions.py`, `routers/admin_levels.py`, `routers/auth.py` (/v1/me),
  `routers/workspace.py`, `routers/submissions.py`, `routers/challenges.py`, `app/workspace.py`,
  `routers/leaderboard.py`, `app/errors.py`, `app/deps.py`, `app/config.py`, `seed.py` (reset),
  `scripts/dev_db.sh`, `scripts/ci_bootstrap_db.sh`, `scripts/migrate.sh`, `ci.yml`.
- Independent test-count verification: `pytest --collect-only` on the exact WAVE_LOG file
  lists → **53** and **85** collected (matches the claim exactly).
- Independent baseline reproduction: provisioned a **fresh** PG cluster database
  (`ci_bootstrap_db.sh` + `migrate.sh`, 25 migrations, PG **16.2** on 127.0.0.1:5434) and ran
  both claimed suites with `CI_PREPARED_DB=1 PGPORT=5434` → **53 passed** and **85 passed**.
  Scratch DB dropped afterwards. (See M6 for what happened against the pre-existing
  `bughunt_test` DB.)
- Swept the whole `backend/app` tree for membership-resolver shapes beyond QUERY_MAP's list.

---

## Verdict: **NOT-SATISFIED** (0 BLOCKER / 2 MAJOR / 6 MINOR)

The contract's substance - signature table, threading obligations, transitional mitigations,
no-change list, evidence - is verified sound and complete against QUERY_MAP's tables. Two
MAJOR findings are required to be fixed **before handing the design to Wave-2 code agents**;
both are one-paragraph doc edits, not redesigns. With them fixed, the design is safe to hand
off. Minors should be folded opportunistically.

---

## Findings

### MAJOR 1 - design §2 mis-specifies the auto_submit.py:353 change as "add the tenant filter"
**File/section:** `EVENT_AUTHORITY_DESIGN.md` §2 (site list parenthetical) and §4 (auto_submit bullet).
**Evidence:** Design §2: "`auto_submit.py:353` (add the tenant filter there if missing - see
QUERY_MAP T3)". Both upstream sources prescribe something else:
- QUERY_MAP T3 (row 348–359): "Constrain by the **stage's `event_id` being processed** (the loop
  already knows it); do not trust an arbitrary membership."
- PLAN §6: "auto_submit.py:348–359 additionally gains the **stage's `event_id` filter**."

Verified in code (`auto_submit.py:348-359`): the scan-time member resolution is
`WHERE tm.user_id = :u LIMIT 1` - unordered, **no tenant and no event predicate**. The
scheduler context has no `Principal`/tenant, so "add the tenant filter" is not even
implementable as written; and a tenant filter would NOT pin the membership to the event being
scanned. The resolved member is then used verbatim by `_auto_submit_one`
(`event_id = str(member["event_id"])` at :202) for the submission INSERT's
`tenant_id/event_id/team_id` (:277-296), `team_repo_choices` (:210-213) and the audit scope -
a wrong-event (even cross-tenant) member survives as the authority for a submission. This is
exactly the defect class DB-4 Wave 2 exists to eliminate.
**Required fix:** edit §2's parenthetical and §4's auto_submit bullet to: "auto_submit.py:353 -
constrain the member resolution to the stage's event: `AND t.event_id = :stage_event_id` (the
loop's `stage` already carries it), keep the ordered D-2 form as the intra-event tiebreak;
tenant correctness is implied by the event; there is no tenant context in the scheduler."

### MAJOR 2 - the D-2 "all five sites" sweep is incomplete; PLAN's Wave-2 exit criterion
("no unordered membership LIMIT 1 remains") is false as scoped
**File/section:** `EVENT_AUTHORITY_DESIGN.md` §2 ("all five sites"); inherited from
`QUERY_MAP.md` (its inventory is scoped to the three participant-state tables, so these
resolvers were never listed) and `PLAN.md` §3 Wave-2 exit.
**Evidence (fresh grep of `backend/app` - verified line-by-line):** beyond the five listed
sites (`levels.py:70`, `routers/workspace.py:70`, `workspace_submissions.py:79`, `auth.py:570`,
`auto_submit.py:353`), at least four more unordered membership `LIMIT 1` resolvers exist on
participant-facing paths:
1. `routers/submissions.py:151-160` (`POST /v1/submissions`): `SELECT tm.team_id, t.event_id,
   e.tenant_id … WHERE tm.user_id = :u LIMIT 1` - **unordered AND tenant-less** (worse than the
   five; REM-001 tenant isolation not enforced). member["event_id"]/team_id/tenant_id flow into
   the stage lock (:176-178) and the submission INSERT (:341-354).
2. `routers/challenges.py:25-30` (`_participant_team_id`): `SELECT team_id FROM
   app.team_members WHERE user_id = :u LIMIT 1` - unordered, tenant-less team pick feeding
   challenge/repo views (:93/:146/:190).
3. `app/workspace.py:494-503` (lease issue) - `WHERE tm.user_id = :u AND e.tenant_id = :tid
   LIMIT 1` unordered; member's event/team (:514-515) key the workspace lease.
4. `app/workspace.py:569-576` (lease renew) - same shape, fenced against the ws row at :582.

None touch the three tables (hence outside QUERY_MAP's declared inventory), but all are
participant event/team authority resolutions of the D-2 class; after a faithful Wave-2
implementation of the design as written, these remain arbitrary-pick resolvers, so the exit
criterion "no unordered membership `LIMIT 1` remains" would be satisfied only by an incomplete
list. (Checked and fine: `admin_malpractice.py:131` - ordered + tenant-scoped;
`leaderboard.py:68`, `auth.py:105`, `workspace.py:712` - existence checks, not resolvers.)
**Required fix:** extend design §2's site list with the four sites (same D-2 shape +
per-file quirks - note submissions.py:154 and challenges.py:27 additionally LACK the tenant
predicate, which must be added since `p.tenant_id` exists there), or record an explicit N/A +
adjacent-finding note for the owner packet; amend QUERY_MAP/D-2/PLAN Wave-2 exit accordingly.

### MINOR 1 - STATUS.md "Blockers" contradicts its own environment table
`STATUS.md:34` still lists "No disposable PostgreSQL server binaries in sandbox yet (install
path under evaluation; tests that require real PG must not be claimed green without it)",
while `STATUS.md:16` (same file, Wave-1 commit) records PostgreSQL 16.2 **PROVISIONED** and
`WAVE_LOG.md` records the 25-migration chain + 53/85 baseline on it. Stale blocker must be
removed/updated; otherwise the wave record self-contradicts.

### MINOR 2 - wording: "all five `pp_levelN` LEFT JOINs + the `ptr` join"
Design §3 (teammate_view row). There are only **four** `pp_levelN` LEFT JOINs (N=1..4) plus
the `ptr` join - five joins TOTAL (QUERY_MAP's "5 LEFT JOINs" = 4+1 is the accurate reading).
As written, a code agent may hunt for a nonexistent fifth `pp_levelN` join. Also §4's
`level_submissions.py:110` phrase "event from the submission's stage context" is loose: for
`levels.py submit_level` the event is the member-derived local (`levels.py:1256`); for
auto-submit it is the stage/member event. Fix both phrasings.

### MINOR 3 - test-file raw-SQL mirrors not covered by the caller obligations
Design §4 "Tests/fixtures: update every direct `flow.*` call to the new signatures (QUERY_MAP
T4)" covers signature updates only. QUERY_MAP T4 additionally flags raw-SQL mirrors needing
edits, esp. `test_release_barrier_and_late_mutations.py:443-452` ("First: add
`ptr.event_id = pp.event_id`", mirroring jobs.py's query per its own keep-in-sync comment),
plus `test_worker_flow.py:63/67/116`, `test_worker_auto_submit.py` raw UPDATE/SELECTs,
`test_flow_repo_lock.py:98`, `test_flow_gates.py:325`, `test_admin_levels.py:174/460/471`,
`test_security_dependencies.py:276/285`. Single-event fixtures keep them green, but the
contract should enumerate update-or-N/A per mirror so the exit check is provable.

### MINOR 4 - already-deterministic tenant-heuristic picks not N/A'd
QUERY_MAP T4 rows `routers/auth.py:579-587` (/v1/me rules, `ORDER BY created_at DESC LIMIT 1`),
`deps.py:381-394` (`require_rules_accepted`), `routers/state.py:102-119/130-144/213-224`
(stage-currency ordering) are deterministic but not membership-based, and are not addressed or
explicitly N/A'd anywhere in the design. One "no change: already deterministic; deferred to
owner Q3" line would make coverage against QUERY_MAP T4 provable.

### MINOR 5 - D-2 ORDER BY has no same-event multi-team tiebreak
The D-2 shape (`ORDER BY (e.status='live') DESC, e.created_at DESC, t.event_id LIMIT 1`) does
not disambiguate a user holding two memberships **within the same event** (two teams):
`t.event_id` ties, so the pick stays arbitrary. Structurally possible today
(`team_members UNIQUE (team_id, user_id)` only). Add a final `tm.team_id` tiebreak at each
site, or record the residual in D-2's risk text. (Design faithfully copies PLAN §6/D-2, so the
fix belongs in all three.)

### MINOR 6 - local test-DB state fragility (environment, not docs)
Reproduction detail for the record: running the claimed suites against the pre-existing
sandbox `bughunt_test` DB produced 8 failed / 36 passed / 9 errors, then cascading
FK (`sessions_user_id_fkey`) and duplicate-tenant errors under `seed --reset` (interrupted
resets leave the DB non-converging); a transient, unattributed `permission denied for schema
app` burst on `DELETE FROM app.execution_workers` also appeared once and could not be
reproduced standalone (app_api demonstrably holds the grants; pgadmin is superuser). A
**freshly provisioned DB reproduces the claimed 53/85 exactly**, so the claim itself is honest
- but `bughunt_test` should be re-bootstrapped (drop/create + `ci_bootstrap_db.sh` +
`migrate.sh`) before the post-change evidence run, and WAVE_LOG's post-change evidence should
note that a corrupted local DB can fail suites for environment reasons unrelated to code.

---

## Task-by-task verification (all checks performed against code this session)

**1. Completeness vs QUERY_MAP - VERIFIED (with MAJOR 2's caveat):** every QUERY_MAP-listed
site is addressed: T1 all 13 functions; T2's 7 direct statements (`:383`/`:434` draft SELECTs,
PUT path `:479-497`, recover `:538`, repo-lock `:644` - all line-cites verified) + all flow
call sites + the discarded `_member` at `:430` + D-2 at `:70`; T3's 3 direct sites + flow
calls; `level_submissions.py:110`, `jobs.py:105`, `admin_levels.py:113/196`,
`workspace_submissions.py:496/502`; the five LIMIT-1 sites; the 12 statements. flow call
sites not explicitly enumerated in §4 (e.g. `workspace_submissions.py:500-520`) are
compile-forced by the mandatory `event_id` parameter - cannot be silently missed. The gap is
only outside QUERY_MAP's tables (MAJOR 2).

**2. Signature contract - VERIFIED:** the table matches flow.py's real inventory exactly
(get_pointer :59, get_pointer_for_update :74, init :91 [event param already present; assert at
:129 confirmed], advance :133, set_level_status :149-157 [defensive INSERT 172-186 confirmed],
get_level_status :189, get_all_progress :197, compute_gate :245 [takes event_id already],
teammate_view :357, level_stage :215 / require_gate :345 / _effective_end :231 / is_team_lead
:383 unchanged). `teammate_view` **is** correctly given `event_id` (4 pp joins + ptr join
carry no event predicate today). `compute_gate`'s waiting-join (:321-334)
**does** need `pp.event_id = :e`: the join is `ON pp.user_id = tm.user_id AND
pp.level_no = :prev` with team-only scope - under the new keys a two-event user produces
duplicate rows and a false "waiting" entry that blocks the gate. `_effective_end` **does not**
need changes: time_adjustments are keyed `stage_id` (+ optional user), stage→event, never
user-event rows. `levels.py:479` correctly stays `(author_id, level_no)` until Wave 5 (verified
in code).

**3. Authority chain - SOUND:** §1 matches SPEC §4.2 (deps.py:195-225 → Principal has no
event; membership join in `Principal.tenant_id` is the only participant authority; nothing
from body/params). Workspace fence reasoning matches PLAN §6 F8 and the code
(`workspace_submissions.py:146-173`: `workspace_state.event_id` verified against the
member-derived event, mismatch → 404; `_member_context`'s ordered query is the safety net).
Admin paths = path `event_id` + `tenancy.require_event_in_tenant` (the approved pattern).
Worker/auto-submit = stage's event. `/v1/me` is display-only and gets the D-2 ordered form.
No path where caller input becomes the authority - but see MAJOR 1 (the auto-submit member
resolution is the one place the design fails to pin the authority to the stage's event).

**4. Transitional mitigations - CORRECT:** §5.1 matches PLAN §6 mode 1 (`FlowError` extends
`ApiError`; `NOT_FOUND` → 404 per errors.py:57 - a genuine 4xx family code, consistent with
advance_pointer's existing usage); §5.2 matches the idempotent-INSERT mitigation (the
"final re-UPDATE" is an addition beyond PLAN's text but is harmless, race-tolerant hardening
consistent with the mitigation's intent; under old keys the outcome becomes a deterministic
no-op, under new keys a no-op); §5.3 matches mode 3 (`:485-492` cite verified; DRAFT
conflict family is 4xx). No mitigation changes single-event behavior (error paths only);
the 53/85 baseline is unaffected by §5 (and §6's no-change list preserves monotonicity, lock
ordering, transaction boundaries, API shapes).

**5. PG/baseline evidence - HONEST (verified):** 53 and 85 match `--collect-only` counts
exactly for the listed files; I reproduced both numbers green on a freshly provisioned PG
16.2 cluster using only the repo's own scripts; the PG16-vs-CI-PG17 caveat is accurate
(ci.yml uses `postgres:17-alpine` in both service blocks); CI-as-executor-of-record is stated.
WAVE_LOG's provisioning record is consistent with STATUS.md's environment table (M1's stale
blocker aside). See M6 for the pre-existing DB's state.

## Answer: is the design safe to hand to Wave-2 code agents?

**Not yet - fix MAJOR 1 and MAJOR 2 first.** MAJOR 1 as written would let the auto-submit
member resolution (and hence the submission INSERT's event/team/tenant) be keyed from an
unpinned membership; MAJOR 2 leaves four participant-facing unordered resolvers (one
tenant-less on `/v1/submissions`) outside the sweep, making the Wave-2 exit criterion false
as scoped. Both fixes are localized contract edits (plus the corresponding QUERY_MAP/D-2
amendment); every other section of the contract survived code-level verification and can be
handed over unchanged.
