# DB-4 Wave 1 - Review Iteration 1, R2 (fresh context)

**Reviewer:** R2, independent fresh-context reviewer (general-purpose sub-agent, no prior
exposure to this project or any other reviewer's report).
**Scope under review:** `EVENT_AUTHORITY_DESIGN.md` (the Wave-2 coding contract), Wave-1
records in `STATUS.md`/`WAVE_LOG.md` (PG provisioning, baseline evidence), cross-checked
against `PLAN.md` §3 Wave 1/2 + §6, `QUERY_MAP.md`, `DECISIONS.md` (D-2), `SPEC.md` §4,
and the working tree at `67ffc8a` (branch `fix/db-4-event-scoped-state-integrity`).
**Method:** every line-cite and SQL claim in the design was re-verified against the actual
source (levels.py, workspace.py, workspace_submissions.py, auth.py, auto_submit.py,
flow.py, admin_levels.py, jobs.py, level_submissions.py, seed.py, conftest.py, migrations
0001/0019/0024); a full `flow.*` caller grep across backend (app + tests + seed + scripts);
lock-order analysis at every FOR UPDATE site; independent reproduction of both recorded
baseline test suites on the live local cluster.

**Verdict: SATISFIED-WITH-CHANGES - 0 blocker / 3 major / 4 minor (+1 nit).**
The design's core is sound and accurately cited (flow.py signature table matches code
line-for-line; the D-2 ORDER BY is SQL-valid and NULL-safe; lock ordering and REM-057
serialization are preserved by construction; single-event API responses are untouched by
the design as intended; Archit's surfaces are untouched). The three majors are contract-
precision defects in the design text itself - all fixable in one doc edit, none require
re-planning.

**Go/No-Go for Wave 2: NO-GO as-is.** Wave 2's entry gate is "no outstanding blocker/
major"; F1–F3 below are majors sitting inside the exact contract Wave-2 code agents will
execute from. After folding F1–F3 into `EVENT_AUTHORITY_DESIGN.md` (a single-pass text
edit the orchestrator can verify without another full iteration), **GO**.

---

## A. Red-team question 1 - SQL-level soundness of the D-2 membership form

**Verified per-site facts** (all five sites re-read at the cited lines):

| Site (design cite) | Actual SELECT list today | WHERE quirk | ORDER BY safe? | Mechanical-application hazard |
| --- | --- | --- | --- | --- |
| `levels.py:70` `_member` | `tm.team_id, t.name AS team_name, t.event_id, e.tenant_id, e.status AS event_status, e.config AS event_config` | `e.tenant_id = :tid` (required) | Yes - joins `app.events` | None - this site IS the design's SQL block verbatim |
| `routers/workspace.py:70` `_member` | `tm.team_id, t.event_id, e.tenant_id, e.status AS event_status` (no `t.name`, no `e.config`) | tenant required | Yes | Select-list differs from the design block (see F1) |
| `workspace_submissions.py:79` `_member_context` | `tm.team_id, t.event_id, e.tenant_id, e.status AS event_status` | **tenant-optional** `(tid IS NULL OR e.tenant_id = :tid)` - F8 safety net | Yes | Same as above; the tenant-optional predicate must survive as the quirk (design's "quirks preserved" covers it, §1 reinforces) |
| `auth.py:570` `/me` team query | `t.id, t.name, t.join_code, e.id AS event_id, e.slug, e.status AS event_status` - result embedded verbatim in the `/me` response (`"team": dict(team)`, auth.py:600) | tenant required | Yes | **The damaging one** - see F1. /me ALSO has a second, tenant-wide rules heuristic (auth.py:579–587) which the design correctly does NOT touch |
| `auto_submit.py:353` scan member | `tm.team_id, t.event_id, e.tenant_id` | **no tenant filter AND no event filter** | Yes | See F2 - the ordered form alone does not fix this site |

- `ORDER BY (e.status = 'live') DESC, e.created_at DESC, t.event_id` is sound: all five
  sites join `app.events`; `e.status` and `e.created_at` are `NOT NULL` (0001_init.sql:67,
  77) so no NULLS FIRST/DESC surprises; boolean-DESC orders live-first; UUID tiebreak is total.
- Callers' column reliance is not affected by adding an ORDER BY (it removes no column):
  levels routes use `team_id/team_name/event_id/tenant_id/event_status/event_config`;
  workspace routes and `submit_workspace_level` use `team_id/event_id/tenant_id/
  event_status`; `_auto_submit_one` uses `team_id/event_id/tenant_id` (auto_submit.py:202,
  210–213, 279–283). `/me` relies on its own five columns - only a SELECT-list replacement
  would break it.
- **Answer to "is /me a membership query?":** the team/event query at :564–576 IS one of
  the five membership sites; the rules-version lookup at :579–587 is a separate tenant-wide
  heuristic that D-2 correctly leaves alone (consistent with §1's authority chain and
  QUERY_MAP's distinction).

### F1 (MAJOR) - §2's "SAME shape" instruction is a mechanical-application foot-gun at auth.py:570 (and milder at workspace.py:70 / workspace_submissions.py:79)

**Evidence:** §2 says "Replace unordered `LIMIT 1` with the **SAME shape** at each site
(per-file quirks preserved)" followed by a SQL block that is verbatim the `levels.py:70`
statement. `auth.py:570`'s statement selects `t.id, t.name, t.join_code, e.id AS
event_id, e.slug, e.status AS event_status`, and `/me` returns `"team": dict(team)`
(auth.py:600) with no filtering - so pasting the design's block changes the response keys
to `team_id/team_name/tenant_id/event_status(+config)`, an API response-shape change that
violates the design's own §6 ("API request/response shapes … must not change") and SPEC §8,
and breaks the 85-test baseline (`test_auth`/`test_auth_http_lifecycle` assert `/me` team
fields). "SAME shape" and "per-file quirks preserved" are contradictory instructions for a
fresh-context code agent.
**Required fix:** one sentence in §2 - *"apply ONLY the ORDER BY clause at each of the five
sites; each site's SELECT list and WHERE predicates are preserved exactly as today (the
per-file quirks); the SQL block illustrates the levels.py form only."*

### F2 (MAJOR) - §2/§4's prescription for `auto_submit.py:353` is weaker than QUERY_MAP T3/PLAN Q30 and under-specified (no authority source for `:tid`)

**Evidence:** §2 says "add the tenant filter there if missing - see QUERY_MAP T3"; §4 says
":353 gets the ordered D-2 form". But the scan has **no Principal and no tenant authority**
- there is no defined source for `:tid`. QUERY_MAP T3's actual prescription is "Constrain by
the stage's `event_id` being processed (the loop already knows it)" and PLAN Q30 says
"constrain by the stage's `event_id` … (no tenant filter today - fix both)". The stage row
carries `st.event_id` (auto_submit.py:43, available in the loop at :345–347). Without the
stage-event constraint, the D-2 ordered pick can still resolve a *different* event (today
even a different tenant - the current query has neither filter), and `_auto_submit_one`
then writes `member["event_id"]`/`member["team_id"]`/`member["tenant_id"]` into the
submissions INSERT (auto_submit.py:268–296) - a wrong-event (possibly cross-tenant)
submission row: the exact DB-4 bug class. §4's "every flow call passes the stage's event"
does not cover this because the submissions INSERT is not a flow call and uses the
member's event.
**Required fix:** rewrite the :353 site instruction to: add `AND t.event_id =
CAST(:ev AS uuid)` bound to `stage["event_id"]` (tenant filter is then implied via the
events join); the D-2 ORDER BY survives only as a same-event multi-team tiebreak.

### F3 (MAJOR) - caller-obligations gap: `workspace_submissions.py:506/510/513/515/520` flow calls are not in §4

**Evidence:** §4's siblings bullet names only `workspace_submissions.py:496/502` (the two
direct pointer FOR UPDATEs) for that file. `_close_team_level` (workspace_submissions.py:
476–522) also calls `flow.get_level_status` (:506), `flow.set_level_status` (:510, :515,
:520) and `flow.advance_pointer` (:513) - all four functions get **new signatures** per §3.
QUERY_MAP T4 lists exactly these lines ("workspace_submissions.py:500, 506, 510, 513, 515,
520 … Flow calls need event threading") and PLAN Q31 says "500–520 flow-call threading".
An agent following §4 literally ships five broken call sites (TypeError at runtime on
every fenced team-level close; `:500 init_participant_flow` alone keeps its signature).
**Required fix:** extend the siblings bullet: "`workspace_submissions.py:506/510/513/515/
520` flow calls thread the fenced event (`event_id` is already a `_close_team_level`
parameter, :477)."

### F4 (MINOR) - D-2 ORDER BY is not fully deterministic for same-event multi-team memberships

**Evidence:** `app.team_members` is `UNIQUE (team_id, user_id)` only (0001:401–411) - a
user may hold two team memberships in the SAME event; those rows tie on
`(e.status='live') DESC, e.created_at DESC, t.event_id` and the pick stays arbitrary.
D-2's "deterministic" claim is therefore not total.
**Required fix:** append `tm.team_id` as the final ORDER BY tiebreak, or document the
residual in D-2's residual-risk line.

### F5 (MINOR) - §3 teammate_view row miscounts the joins

**Evidence:** "all five `pp_levelN` LEFT JOINs + the `ptr` join" - the function has FOUR
`pp_levelN` joins (l1–l4, flow.py:368–371) plus the `ptr` join (:372) = five LEFT JOINs
total (as QUERY_MAP T1 correctly states). A literal-minded agent could miscount.
**Required fix:** reword to "all four `pp_levelN` joins plus the `ptr` join (five LEFT
JOINs total)".

---

## B. Red-team question 2 - flow.py signature blast radius / caller-coverage table

Complete grep of `get_pointer|get_pointer_for_update|advance_pointer|set_level_status|
get_level_status|get_all_progress|progress_snapshot|init_participant_flow|teammate_view|
compute_gate|require_gate` across backend (app + tests + seed + scripts). `progress_snapshot`
has **zero** occurrences anywhere (SPEC §4.2's "progress snapshots" maps to
`get_all_progress`, which is covered).

| Caller site(s) found | In design §4? | Notes |
| --- | --- | --- |
| levels.py: 110, 220, 232, 233, 269, 286, 302, 349, 353, 361, 362, 454, 530, 535, 686, 840, 841, 842, 843, 847, 888, 890, 891, 1045, 1051, 1258, 1293, 1346, 1532, 1533, 1535, 1634, 1636 | Yes - "every `flow.*` call passes `member['event_id']`" + the 7 direct statements (cites :383/:434/:479–497/:538/:644 all verified exact) | `_member` discard at :430 called out ✓ |
| auto_submit.py: 221, 224, 249, 263, 322, 323, 325 | Yes - "every flow call passes the stage's event" | ptr join :77, draft :101 also named ✓ |
| workspace_submissions.py: 212 (init - signature unchanged) | Yes (implicitly; no change needed) | |
| **workspace_submissions.py: 506, 510, 513, 515, 520** (+500 init, unchanged) | **NO - omitted** | **F3 above - the only caller group the design does not mention** |
| admin_levels.py: 196 (`teammate_view`) | Yes | :113 progress UPDATE also named ✓ |
| seed.py: 985 (`init_participant_flow` - unchanged signature) | Yes - "already event-passing - verify, don't rewrite" | Verified: seed.py:985 passes event |
| tests/test_worker_flow.py: 72–131, 257–261 (only test file importing flow directly) | Yes - "Tests/fixtures: update every direct `flow.*` call" | Matches QUERY_MAP T4 |
| workspace.py: 516, 895 (`flow.level_stage` only - unchanged per §3) | N/A | Correctly out of scope |
| scripts/: no SQL-level flow usage (`four_level_journey.py` is API-only) | N/A | Matches QUERY_MAP T4 |

**Result: exactly one caller group omitted (F3); all other callers across app/tests/seed/
scripts are covered by §4.**

---

## C. Red-team question 3 - lock order and concurrency preservation

- **levels.py submit path:** pointer FOR UPDATE (:1293) → stage row FOR UPDATE (:1326) -
  adding `event_id` to the pointer predicate narrows the row set, never reorders the
  locks. ✓
- **auto_submit:** pointer (:221) → stage (:229); slow artifact work before locks
  (:204–219) - unchanged by event-scoping. ✓
- **workspace fence (`_close_team_level`):** members selected `ORDER BY user_id`
  (:488–491); pointer FOR UPDATEs (:496/:502) take rows in sorted user order - adding
  `AND event_id = :e` to those predicates keeps the iteration order (sort is on the
  members query, not the lock). The stage → workspace → sorted-pointers order survives. ✓
- **REM-057:** `get_pointer_for_update` remains the single lock entry point; under the
  current keys `ix`/unique on `user_id` still supports the `(user_id, event_id)`
  predicate (equality on user_id + filter); under Archit's keys `ux_participant_pointers_
  event_user` + `ix_app_participant_pointers_user_id` cover both (per QUERY_MAP lock notes,
  and consistent with design §6). `advance_pointer`'s internal lock + `assert_forward`
  monotonicity unchanged. ✓
- No design element widens a transaction or adds locks before the pointer. ✓

## D. Red-team question 4 - transitional safety (baseline = 53 flow + 85 auth/worker/review/participant)

- D-2 ORDER BY at all five sites: single-membership users have exactly one candidate row -
  same row, same response. Multi-event users get the documented deterministic pick (D-2
  residual risk, disclosed). `/me`'s rules heuristic untouched. ✓
- Event-scoped flow predicates on single-event data select the same rows. ✓
- §5.1 (assert → `FlowError("NOT_FOUND")`): `FlowError` is an `ApiError` subclass
  (flow.py:28); fires only where the current code 500s (multi-event transitional window) -
  no baseline test touches it. ✓
- §5.3 (draft FOR UPDATE no-row → 4xx instead of `INTERNAL_ERROR` at levels.py:491–492):
  only reachable in the mixed-rows transitional shape; single-event fixtures never hit. ✓
- The **only** baseline risk in the design is F1's mechanical `/me` select-list
  replacement. One clarifying sentence removes it.

### F6 (MINOR) - WAVE_LOG baseline evidence lacks its reproducibility precondition

**Evidence:** I reproduced both claims (below) but only on a **pristine** `bughunt_test`
(drop → dev_db.sh → migrate.sh). Re-running a suite against the post-baseline state left
on the shared cluster crashed mid-reset (`ForeignKeyViolation: sessions_user_id_fkey` on
`DELETE FROM app.users`), leaving the partially-cleared state seed.py's own comment warns
about ("A crash mid-reset leaves a partially cleared dev database; recovery is simply
running --reset again", seed.py:645–647). Consecutive suite runs on a clean DB are stable
(flow gates ×2 = 13 passed ×2).
**Required fix:** one WAVE_LOG line recording the precondition (freshly migrated DB -
or run `--reset` twice) so the recorded numbers are one-command reproducible.

### F7 (NIT) - §5.2 silent no-op under OLD keys is worth one disclosure line

The idempotent defensive INSERT + final re-UPDATE converts the old-key mixed-rows
IntegrityError (500) into a silent 0-row no-op (status not set). This is consistent with
PLAN §6 mode-2 (conservative worst-case, pre-empted by mode 1) and D-2's accepted residual
risk - no change required, but §5.2 could state the no-op outcome explicitly so it is not
discovered as a "bug" during Wave-2 review.

---

## E. Red-team question 5 - ownership (Archit)

- Wave-1 commit `67ffc8a` is docs-only (3 files under docs/implementation/DB-4/); zero
  backend/ changes. ✓
- `levels.py:479` still reads `ON CONFLICT (author_id, level_no) DO NOTHING` on this
  branch, and the design's §6 explicitly preserves it until Wave-5 integration (matching
  PLAN §6 item 3 and QUERY_MAP's headnote). ✓
- No migration file is touched by the design (0026 is Wave-4 work; Archit's
  `0025_event_scoped_flow_uniqueness` is referenced read-only). ✓

---

## F. Wave-1 records verification (STATUS.md / WAVE_LOG.md)

- PG provisioning: `../tools/pg17/bin` binaries present (PG 16.2, verified via
  `SELECT version()`); cluster up on 127.0.0.1:5434; full 25-file chain applied to a
  fresh `bughunt_test` by `scripts/migrate.sh` (also verified `dev_db.sh` supplies the
  `GRANT USAGE ON SCHEMA` that migrations alone do not). The PG16-vs-CI-17 delta is
  accurately disclosed in STATUS.md and the design §7. ✓
- Baseline evidence **independently reproduced by this reviewer**:
  flow suite (`test_flow_gates/submissions/repo_lock/uploads/auto_submit`) = **53 passed**
  (67s); auth/worker/review/participant set (`test_auth`, `test_auth_http_lifecycle`,
  `test_worker_flow`, `test_worker_auto_submit`, `test_review_claim_release`,
  `test_participant_public_state`) = **85 passed** (70s) - both with
  `CI_PREPARED_DB=1 PGPORT=5434` on the pristine DB. ✓ (subject to F6's precondition note)
- D-2 in DECISIONS.md matches the design's §2 and PLAN §6 F2 obligations (interim
  recorded, PR-description obligation, upgrade path). ✓

---

## Findings summary & dispositions

| # | Severity | Finding | Required fix | Blocking Wave 2? |
| --- | --- | --- | --- | --- |
| F1 | MAJOR | §2 "SAME shape" risks SELECT-list replacement at auth.py:570 (/me response-shape change; baseline breakage) | One clarifying sentence in §2 (ORDER BY only; select lists/WHERE preserved) | Yes (until folded) |
| F2 | MAJOR | auto_submit.py:353 prescription under-specified; no tenant authority; needs stage-event constraint (else wrong-event submission rows) | Rewrite :353 instruction to `t.event_id = stage["event_id"]` per QUERY_MAP T3/PLAN Q30 | Yes (until folded) |
| F3 | MAJOR | §4 omits workspace_submissions.py:506/510/513/515/520 flow calls (new signatures) | Add them to §4's siblings bullet (event from `_close_team_level` param) | Yes (until folded) |
| F4 | MINOR | D-2 tiebreak not total for same-event multi-team memberships (team_members UNIQUE(team_id,user_id), 0001:401–411) | Append `tm.team_id` tiebreak or document residual | No |
| F5 | MINOR | §3 teammate_view "five pp_levelN joins" miscount (four pp + ptr = five total) | Reword | No |
| F6 | MINOR | Baseline re-run precondition (pristine DB) unrecorded; dirty-DB re-run crashes mid-reset | One WAVE_LOG line | No |
| F7 | NIT | §5.2 old-key outcome is a silent no-op, not documented | Optional disclosure line | No |

**Go/No-Go: NO-GO as-is (F1–F3 are majors inside the Wave-2 contract). After the
orchestrator folds F1–F3 (plus F4/F5 cheaply) into `EVENT_AUTHORITY_DESIGN.md` - a
single doc edit - Wave 2 is GO.** All fixes are documentation-only; no re-planning, no
code, no migration changes required.
