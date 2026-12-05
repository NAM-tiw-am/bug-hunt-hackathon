# REVIEW_W2_ITER2_R2.md - DB-4 Wave 2 fresh-context review (iteration 2, R2)

- **Reviewer:** R2, iteration 2, fully independent fresh context. No prior project exposure; iteration-1
  review files (`REVIEW_W2_ITER1_R1.md`, `REVIEW_W2_ITER1_R2.md`) were read only AFTER my own findings
  were complete (cross-check notes at the end).
- **Scope:** the uncommitted Wave-2 working tree on `fix/db-4-event-scoped-state-integrity` (base
  `447e498`): 19 modified backend/CI files + 2 new test files + the `EVENT_AUTHORITY_DESIGN.md` §5 rev,
  vs. the governing contract (`EVENT_AUTHORITY_DESIGN.md`) and `PLAN.md` §3 Wave-2 exit / §6 / §7.
- **Method:** file-by-file read of the full `git diff`; `git show HEAD:<file>` byte-comparisons for every
  SELECT-list / lock-order / conflict-target preservation claim; exhaustive greps for `flow.*` calls,
  `FROM app.team_members`, bare asserts and remaining unordered membership `LIMIT 1`s across
  `backend/app`; read-only catalog checks on the live PG (127.0.0.1:5434, `bughunt_test`). Nothing
  mutated, no tests executed (read-only mandate; live-suite evidence remains the orchestrator's record).

## VERDICT: **SATISFIED - GO** - 0 BLOCKER / 0 MAJOR / 4 MINOR (+2 nits)

Wave 2 is code-complete against every exit criterion I could statically verify: all `flow.*` call sites
event-threaded with the correct authority (membership / fenced workspace / stage row / path event +
tenant check); the three F1 transitional mitigations implemented as contracted; lock predicates and lock
ORDER unchanged; the nine D-2 sites all conforming with byte-preserved SELECT lists; tests parity-edited
only; the two new test files correct, correctly gated, and CI-referenced. The two iteration-1 majors are
verifiably fixed in this tree (independently confirmed before reading their reports). Remaining items are
documentation/process minors, none blocking.

## Findings

### F1 [MINOR - doc accuracy] - `flow.set_level_status` re-UPDATE comment conflates the two swallow scenarios
- **Evidence:** `backend/app/flow.py:204-206` - "under the old user-global keys the insert can be
  conflict-swallowed **while the row pre-exists in this event** - re-run the event-scoped UPDATE so the
  status lands."
- **Problem:** under the OLD keys the swallow is by a row in **another** event (a row pre-existing in
  *this* event would have been matched by the first event-scoped UPDATE, except for the new-keys
  concurrent-insert race). In the old-keys swallow case the re-UPDATE still finds 0 rows and the status
  does **not** land - the documented deterministic refusal (see mode-2 analysis below). The comment's
  "so the status lands" is true only for the new-keys race / in-event concurrent insert. A future reader
  could conclude the status always lands.
- **Fix:** one comment tweak, e.g. "under the old user-global keys the insert is swallowed by another
  event's row and the re-UPDATE is a deliberate no-op (documented refusal); under the new keys a
  concurrent insert is swallowed and the re-UPDATE lands the status." No behavior change.

### F2 [MINOR - known deferred hazard, unchanged by this wave] - `ON CONFLICT (author_id, level_no)` is schema-dependent
- **Evidence:** `backend/app/routers/levels.py:481` - `INSERT INTO app.level_drafts … ON CONFLICT
  (author_id, level_no) DO NOTHING`, byte-identical to HEAD (statement untouched by the wave).
  Archit's `0025_event_scoped_flow_uniqueness.sql` (ARCHIT_STATUS.md:43-45) **drops**
  `level_drafts_author_id_level_no_key` and adds `ux_level_drafts_event_author_level`; a targeted
  `ON CONFLICT (author_id, level_no)` with no matching arbiter is a runtime error under that schema.
- **Why not a wave finding:** the design contract §6 explicitly keeps Archit's conflict target "until
  Wave 5 integration"; his PR flips the target in the same PR that ships 0025 (the `levels.py:479` line
  is a named merge-conflict surface), and the key-gated isolation test's header documents the Wave-5
  flip assumption. This wave does not worsen it. Recorded here so the Wave-5 gate carries it explicitly.
- **Fix:** none in Wave 2; Wave 5 flips the target to `(event_id, author_id, level_no)` with his merge.

### F3 [MINOR - process/orchestrator] - Wave-2 acceptance evidence not yet recorded; disposable-DB state note outstanding
- **Evidence:** `WAVE_LOG.md` ends at Wave 1 (no Wave-2 section); `EVENT_AUTHORITY_DESIGN.md` §7 requires
  post-change evidence (same suites green + the two new files) recorded in WAVE_LOG by the orchestrator;
  iteration-1 R2's F4 (DB not "0 rows at rest" - seeded world persists on `bughunt_test`) is likewise an
  orchestrator recording note. The iteration-1 fixes (auth.py ORDER BY; the new mixed-rows test leg) were
  applied **after** iteration-1 R1's live re-run, so the post-fix re-run is not yet evidenced anywhere.
- **Fix:** orchestrator re-runs the regression set + `test_db4_transitional_premerge.py` (and the
  key-gated skip) on the disposable DB and records results + the DB-state note in WAVE_LOG at close-out.

### F4 [MINOR - doc nit] - `init_participant_flow`'s docstring cites "PLAN §6 mode 1" without naming the outcome class
- **Evidence:** `flow.py:100-104` says the 4xx is "the documented deterministic outcome" but the body
  (`:135-140`) and PLAN §6 mode 1 name the shape precisely (rows-only-in-another-event). Cosmetic
  precision only; the body comment at `:136-139` is accurate.
- **Fix:** optional wording alignment; no behavior change.

### Nits (uncounted)
1. `set_level_status` runs the re-UPDATE even after a *successful* defensive INSERT (one redundant
   idempotent write in the organizer-change path). Harmless; matches the design's "final re-UPDATE" letter.
2. `auto_submit.py:78` / `jobs.py:106` repeat the stage-event scalar subquery; `ptr.event_id = pp.event_id`
   would be equivalent since `pp` is already stage-event-scoped. Functionally correct as written; matches
   each file's pre-existing idiom (same nit as iteration-1 R1's nit 1 - independently derived).

## Mandate item 1 - `set_level_status` deep-verification (mode-2 reasoning result)

Implementation read: event-scoped UPDATE (`flow.py:172-180`) → `rowcount == 0` → event-scoped
INSERT…SELECT with bare `ON CONFLICT DO NOTHING` (`:188-203`, event from the trusted caller parameter,
old pointer-subquery derivation removed) → final event-scoped re-UPDATE (`:207-215`, predicate and SET
textually identical to the first UPDATE, runs once, no loop).

**Is "old keys + pre-existing row in ANOTHER event → silent no-op" the documented transitional behavior
rather than a new silent-failure mode on a previously-working path? YES**, by four independently traced
steps:

1. **Single-event users - no regression, byte-level.** The caller's event (member/stage/fence/path)
   equals the event of the only existing row, so the first UPDATE matches and the function returns at the
   same point HEAD did; the statement differs only by an added predicate that matches the same row. The
   INSERT/re-UPDATE never run. This covers every CI fixture and the entire regression suite's world.
2. **The "previously worked" claim is the bug itself.** The only shapes where the new code no-ops while
   HEAD's code "applied the status" are shapes where HEAD's `WHERE user_id = :u AND level_no = :l`
   matched a row belonging to **another event** and updated it - the cross-event state corruption that
   DB-4 exists to eliminate. Converting that write into a no-op is the fix working, not a failure mode.
3. **Reachability of the no-op under old keys is effectively nil on production paths.** Under
   `participant_pointers UNIQUE(user_id)` / `participant_progress UNIQUE(user_id, level_no)` (verified
   live in the catalog), pointer and progress rows are created atomically by `init_participant_flow`;
   a user whose rows exist elsewhere has all INSERTs swallowed → the init re-read stays empty → the new
   4xx (`:140`) fires **before** `set_level_status` is reachable on every caller: `levels.py` routes all
   call `init_participant_flow` first (`:222, :271, :288, :351, :849, :899, :1267, :1643`), the
   workspace fence calls it at `workspace_submissions.py:504` (else its own 4xx at `:516`), and
   `auto_submit._auto_submit_one` gates on the event-scoped pointer first (`:225-227`) plus
   `get_level_status` (`:228-230`). A "pointer in this event + progress row in another event" mixed-rows
   shape cannot arise through production code under old keys (the pointer row's event is fixed at
   creation and creation is atomic with the progress rows); it requires forged/legacy data - precisely the
   "conservative worst-case" PLAN §6 mode 2 records, and the chosen mitigation converts that worst-case
   from an `IntegrityError` 500 into a deterministic non-500, non-corrupting no-op.
4. **Documentation trail is explicit.** PLAN §6 mode 2 + mitigation item 1 ("swallowed under old keys")
   and EVENT_AUTHORITY_DESIGN §5 item 2 ("idempotent under old keys; precise under new keys") document
   exactly this outcome; the re-UPDATE exists for the new-keys concurrent-insert race, where it *does*
   land the status. The only defect is the in-code comment's imprecision (my F1).

**Conclusion: no single-event regression exists; the silent no-op is the documented transitional
refusal, reachable only on non-production-reachable (forged/legacy) mixed-rows data under old keys.**

## Mandate item 2 - `advance_pointer` + workspace fence lock audit

- `get_pointer_for_update` (`flow.py:74-89`): predicate `user_id = :u AND event_id = :e` with `FOR UPDATE`
  - lock predicate includes `event_id` per contract; lock ORDER within each caller unchanged.
- `advance_pointer` (`:144-157`): lock then `assert_forward` then UPDATE `WHERE event_id AND user_id` -
  monotonicity check and lock-then-validate sequence unchanged; no new locks.
- `workspace_submissions._close_team_level` (`:477-533`): members query is byte-identical to HEAD
  (`SELECT user_id FROM app.team_members WHERE team_id = :t ORDER BY user_id`, `:489-492`) - the
  sorted-user_id lock loop iterates the same rows in the same order. Both raw pointer `FOR UPDATE`s
  (`:496-502`, `:505-511`) key on `(user_id, event_id)` where `event_id` is the fenced
  `workspace_state.event_id` cross-verified against `_member_context` at `:172` and re-verified on the
  locked row at `:247` (F8 fence-primary preserved). Lock order stage → workspace mutex/row → pointers
  (sorted) unchanged (Finding-14 comment preserved, `:208-211`).
- The old bare `assert ptr is not None` (`:505` HEAD) is now a re-read + `ApiError("NOT_FOUND")`
  (`:512-516`) - the contracted §5 mitigation-1 sibling. The remaining `assert ptr` sites in `levels.py`
  (`:356`, `:901`, `:1303`) are each preceded by an `init_participant_flow` call in the same transaction
  on the same event, so the transitional shape raises the 4xx before any assert is reachable.
- `set_level_status`'s re-UPDATE is a plain write inside the existing transaction - no new locks, no
  deadlock-order surface.

## Mandate item 3 - `compute_gate` / `teammate_view` joins

- `compute_gate` waiting-join (`flow.py:354-368`): `LEFT JOIN app.participant_progress pp ON
  pp.user_id = tm.user_id AND pp.level_no = :prev AND pp.event_id = CAST(:e AS uuid)` with binds
  `{"t", "prev", "e": event_id}` - the team gate reads the same event's progress; the `WHERE` filter on
  `pp.status` remains NULL-safe for the LEFT JOIN; no alias mismatch; no missed join (the level-1 repo
  choice and stage reads were already event-scoped).
- `teammate_view` (`:391-423`): all five LEFT JOINs (`pp_level1..4` + `ptr`) gain
  `AND <alias>.event_id = CAST(:e AS uuid)` with `:e` bound - every per-level status and the pointer read
  this event's rows. Row multiplication impossible under either key set (pp unique per user+level within
  the event predicate; `team_members` unique per (team,user)).
- No join alias/wrong-bind/missed-join defects found.

## Mandate item 4 - nine D-2 sites final sweep (vs `git show HEAD:`)

All nine conform; the ORDER BY string is byte-identical
(`ORDER BY (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id LIMIT 1`) at every site;
SELECT lists byte-preserved (verified by literal diff of extracted SELECT lines for
levels/workspace/auth/app-workspace/submissions; visually for the rest); the D-2 one-line comment present
at all nine:

| # | site | change | SELECT list | extra predicates |
| --- | --- | --- | --- | --- |
| 1 | `routers/levels.py:70` `_member` | ORDER BY + comment | byte-preserved | none |
| 2 | `routers/workspace.py:70` `_member` | ORDER BY + comment | byte-preserved | none |
| 3 | `workspace_submissions.py:79` `_member_context` | ORDER BY + comment | byte-preserved | none (tenant-optional F8 form preserved) |
| 4 | `routers/auth.py:570` `/v1/me` | ORDER BY + comment (inline, Python-comment between string literals) | byte-preserved | none |
| 5 | `app/workspace.py:501` issue lease | ORDER BY + comment | byte-preserved | none |
| 6 | `app/workspace.py:572` renew lease | ORDER BY + comment | byte-preserved | none |
| 7 | `routers/submissions.py:154` | tenant predicate (allowed addition #1) + ORDER BY + comment | byte-preserved | `e.tenant_id = CAST(:tid AS uuid)` |
| 8 | `routers/challenges.py:27` | prescribed joined form tm⋈t⋈e + tenant predicate + ORDER BY + comment | `tm.team_id` per contract | `e.tenant_id = CAST(:tid AS uuid)` |
| 9 | `auto_submit.py:353` scan-time member | stage-event predicate (allowed addition #2, `:e = stage["event_id"]`) + ORDER BY + comment | byte-preserved | `t.event_id = CAST(:e AS uuid)` |

Exit-criterion sweep for leftovers: every other `FROM app.team_members` occurrence in `backend/app` is
either an existence check (`SELECT 1 … LIMIT 1`), a within-team lookup, or already event-scoped
(`t.event_id = :e`) - `leaderboard.py:139` even carries its own ORDER BY. No unordered
arbitrary-event membership `LIMIT 1` remains. `deps.py:381+`/`state.py`/`auth.py:579+` untouched, as
the contract's Explicit-N/A list requires; `seed.py` untouched and verified event-passing.

## Mandate item 5 - tests parity

- `test_worker_flow.py` signature updates - spot-checked 7 of the ~20
  (`init_participant_flow`, `get_all_progress`, `get_pointer`, `advance_pointer`, `set_level_status`,
  `compute_gate`, `teammate_view`): argument order matches the new signatures, and the event id source
  is the `flow_case` fixture's `t.event_id` derived from the user's actual team membership
  (`test_worker_flow.py:16-29`) - the correct server-side event for that user/team.
- Mirrors - spot-checked 5+5 across `test_worker_auto_submit.py` (~12 mirrors: `_prepare_level`'s
  pointer/progress UPDATEs and every assertion SELECT keyed on `case["event_id"]` from the `auto_case`
  membership fixture `:15-29`), `test_admin_levels.py` (3 progress mirrors keyed on the context event,
  with the "other team" selected from the same event at `:416`), `test_flow_gates.py` (missed-status
  fixture keyed to `go_live`'s returned event id), `test_flow_repo_lock.py` (event-keyed DISTINCT check
  mirroring the production repo-lock UPDATE), `test_release_barrier_and_late_mutations.py:444`
  (`ptr.event_id = pp.event_id` join ≡ production's stage-event equality) and
  `test_security_dependencies.py` (event resolved by the seeded slug `fall-back-2026`, seed.py:751).
  All are parity-only: SELECT lists and assertion meanings unchanged; the added predicate selects the
  same rows on the single-event fixtures.
- New files: `test_db4_transitional_premerge.py` is NOT key-gated and now covers modes 1 and 3 including
  the mixed-rows leg (pointer row forged to event B + draft in event A → `NOT_FOUND` 404, never 500;
  event-A rows byte-identical; no B rows materialize) - PLAN §7 test 2b fully realized.
  `test_db4_multi_event_isolation.py` is key-gated on the exact three 0025 constraint names with an
  honest module-level skip (and a no-DB-at-collection guard); both files are in the CI
  `flow-and-workers` shard (`ci.yml:140-141`), satisfying the unreferenced-test guard.

## Read-only DB checks (catalog only)

- Old user-global keys still live: `participant_pointers_user_id_key`, `participant_progress_user_id_level_no_key`,
  `level_drafts_author_id_level_no_key`; no `ux_participant_*`/`ux_level_drafts_event_author_level` -
  the transitional window is the operative reality on this branch; nothing was migrated by the wave.
- FKs exist on `event_id` for all three participant tables, so the new constant-`event_id` defensive
  INSERT is FK-validated (the removed `app.events` subquery join is not a correctness loss).
- `INSERT … SELECT <constants> ON CONFLICT DO NOTHING` (no FROM) is valid PostgreSQL; the bare conflict
  target is schema-agnostic as contracted.

## Cross-check vs iteration-1 reviews (read after my own findings)

- Iteration-1 R1 major (auth.py:570 ninth site missed): **fixed and verified** - the site now carries the
  byte-identical ORDER BY + D-2 comment with the SELECT list untouched.
- Iteration-1 R2 major (mixed-rows mode-3 leg absent from test 2b): **fixed and verified** -
  `test_mixed_rows_draft_save_gets_deterministic_4xx_never_500`.
- Iteration-1 minors: R1 F2/F3 (= R2 F2/F3) resolved via the recorded NOT_FOUND deviation in
  `EVENT_AUTHORITY_DESIGN.md` §5 item 3 (with reasoning) plus the test pinning `NOT_FOUND`/404; R2 F4
  (DB-state note) folded into my F3 as the outstanding orchestrator recording step. My independently
  derived nit 2 equals R1's nit 2 (convergent, not copied).

## Wave-gate answer

**Closeable - YES.** No outstanding blocker or major; the code satisfies every statically checkable
Wave-2 exit criterion (event-scoped call sites, three mitigations, nine-site D-2 sweep, lock/shape
invariants, test parity + new guards, CI references), and both iteration-1 majors are verifiably fixed.
Pre-close actions for the orchestrator, none of which are code defects: (a) record the post-fix
regression re-run + test-2b results in WAVE_LOG per EVENT_AUTHORITY_DESIGN §7, and (b) note the
disposable-DB seeded-world state before recording counts (iteration-1 R2 F4). The schema-dependent
conflict target (my F2) rides to Wave 5 by documented contract.
