# DB-4 Wave 2 - Review Iteration 1, Reviewer R2 (fresh context)

- **Reviewer:** R2, independent fresh-context pass; no exposure to any other reviewer's report, W1 included.
- **Scope:** uncommitted Wave-2 tree vs base `447e498` on `fix/db-4-event-scoped-state-integrity` - 19 modified files + 2 new test files (`backend/tests/test_db4_transitional_premerge.py`, `backend/tests/test_db4_multi_event_isolation.py`).
- **Method:** contract-first read of `EVENT_AUTHORITY_DESIGN.md` + `PLAN.md §6/§7`, then full `git diff` + `git show HEAD:<path>` byte-comparisons; live read-only catalog checks on PG @127.0.0.1:5434 (`bughunt_test`); static tracing of every event-id binding to its authority; no code modified, no app/migration run, no data written.

## Verdict

**NO-GO - 0 blockers, 2 majors, 2 minors.** The event-authority trust chain itself is clean (no hunk lets a request-supplied value reach a participant-state predicate without a membership/tenant validation step), and the D-2/F1 implementation is faithful at 8 of the 9 contract sites. Two contract-completeness gaps block the wave gate: one D-2 site was never touched, and the pre-merge transitional test omits the one leg (mixed-rows mode 3) that is the only pre-merge guard for the only genuinely-500-prone path.

## Findings

### F1 (MAJOR) - `auth.py:570` `/v1/me`: the ninth D-2 site was missed entirely
`backend/app/routers/auth.py:570` still reads `WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) LIMIT 1` - unordered, no D-2 comment. `EVENT_AUTHORITY_DESIGN.md §2` lists `auth.py:570 /v1/me` among the full-join sites that get "ORDER BY only" (its row feeds `/v1/me`'s `team` verbatim), and PLAN §3 Wave-2 exit demands "no unordered membership `LIMIT 1` remains (nine sites…)". `auth.py` is absent from the wave's modified files. Not a security hole (tenant predicate present; read-only display row), but the arbitrary-pick behavior D-2 exists to remove survives at exactly this site: a multi-membership user's `/v1/me` team display stays nondeterministic, inconsistent with the other eight resolutions in the same request stream.
**Required fix:** at `auth.py:570` add `ORDER BY (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id LIMIT 1` plus the one-line D-2 comment; SELECT list and WHERE otherwise byte-preserved (see precision table row 4).

### F2 (MAJOR) - test 2b omits the mixed-rows mode-3 leg; the only pre-merge guard for the only 500-prone path is absent
PLAN §7 test 2b (NOT key-gated, "authored and run in Wave 2") requires asserting three outcome classes: mount/init 4xx, draft `LEVEL_NOT_OPEN` 4xx, **and "for the mixed-rows shape the draft-conflict 4xx family (mode 3 mitigation) - never a 500."** The delivered `test_db4_transitional_premerge.py` covers the first two only. The mixed-rows shape (pointer row's event = B, draft row in event A - legal under old keys since `participant_pointers UNIQUE(user_id)` and `level_drafts UNIQUE(author_id, level_no)` are single rows whose event_ids may differ) is the shape for which the mode-3 mitigation (`levels.py:495-500`) exists; per PLAN §6 mode 3 it is the **only** reachability class where the pre-change 500 was real. CI fixtures are single-event, so this file is by design the only pre-merge evidence for that mitigation - and it contains none.
**Required fix:** add one leg to `test_db4_transitional_premerge.py`: after `two_events`, `UPDATE app.participant_pointers SET event_id = <event_b> WHERE user_id = <multi_id>` (and keep the fixture draft row in event A), then `PUT /v1/levels/1/draft` must answer the mode-3 4xx (never 500) and event-A draft/progress rows must stay byte-identical.

### F3 (MINOR) - mode-3 raise family deviates from the plan's letter
PLAN §6 mitigation 3 says the swallowed-insert/no-row case raises "the existing draft-conflict 4xx family"; implementation (`levels.py:495-500`) raises `ApiError("NOT_FOUND")` → 404. The essential property (4xx, never 500) holds; the code family (`DRAFT_VERSION_CONFLICT`, 409) differs from what the plan/contract wording prescribes.
**Required fix (either):** align to the draft-conflict family, or record the NOT_FOUND choice as an accepted deviation in the PR description / WAVE_LOG and assert the actual code in the new test leg from F2.

### F4 (MINOR / environment observation) - disposable PG is not "0 rows at rest"
Read-only checks on `bughunt_test`: `participant_pointers` = 9, `participant_progress` = 36, `level_drafts` = 0; one `live` event (`01a238e4-…`, created 2026-12-02 22:33 UTC), 14 users, 2 teams, 5 stages, 8 submissions. The task's "0 expected at rest" does not hold - the DB holds a full seeded world (consistent with a prior baseline suite run, e.g. Wave-1 evidence). Not a wave defect (this wave's code was never run; conftest re-seeds per test), but it should be recorded before post-change evidence runs so counts aren't misread as wave-introduced writes.
**Required fix:** orchestrator documents/truncates the disposable DB before recording post-change baseline counts.

## Event-authority trust audit (every diff hunk binding an event id)

| file:line (new tree) | statement | event authority used | trusted? |
| --- | --- | --- | --- |
| flow.py:59-88 `get_pointer(_for_update)` | event-scoped SELECT/FOR UPDATE | caller-threaded param | ✅ (all callers audited below) |
| flow.py:92-141 `init_participant_flow` | 3 INSERTs + re-read | caller param (unchanged signature) | ✅ |
| flow.py:144-157 `advance_pointer` | lock + UPDATE | caller param | ✅ |
| flow.py:172-215 `set_level_status` | UPDATE + defensive INSERT + re-UPDATE | caller param (`:e`), **pointer-subquery derivation removed per PLAN Q5** | ✅ |
| flow.py:218-241 `get_level_status`/`get_all_progress` | SELECT | caller param | ✅ |
| flow.py:354-368 `compute_gate` waiting-join | LEFT JOIN pp gains `AND pp.event_id = :e` | same `event_id` param as the stage read | ✅ |
| flow.py:391-423 `teammate_view` | 5 progress/pointer joins event-keyed | caller param | ✅ |
| routers/levels.py:112, 234-235, 304, 351-364, 386-388, 432-439, 456, 489-508, 538-549, 654-657, 695, 849-852, 897-900, 1054-1060, 1267-1355, 1541-1544, 1643 | all flow calls + 5 direct SQL | `member["event_id"]` from `_member` (tenant-fenced tm⋈t⋈e join, ordered) | ✅ known-good |
| routers/levels.py:583+ submit/repo-lock | `event_id = str(member["event_id"])` before use (repo_lock :585; submit :1276) | membership join | ✅ |
| workspace_submissions.py:497-533 `_close_team_level` | 2 raw pointer FOR UPDATEs + flow block | `event_id` from `submit_workspace_level`: `member["event_id"]` **cross-checked against `workspace_state.event_id`** (`ws_pre` fence :164-173) | ✅ F8 fence-primary pattern |
| auto_submit.py:78 `_pending_participants` | ptr join gains stage event | `(SELECT event_id FROM app.stages WHERE id = :s)` - stage row, server-owned | ✅ stage authority |
| auto_submit.py:102-106 `_auto_payload_for` | draft read gains `AND event_id = :e` | `member["event_id"]` from the stage-filtered scan query | ✅ |
| auto_submit.py:225-331 `_auto_submit_one` | all flow calls | `event_id = str(member["event_id"])`, member from stage-filtered query | ✅ stage authority |
| auto_submit.py:354-362 scan-time member | + `AND t.event_id = CAST(:e AS uuid)` + ORDER BY | `:e = str(stage["event_id"])` | ✅ stage authority |
| jobs.py:106 `stage_release_blockers` | ptr join gains stage event | stage subquery with `:s` = server job context stage_id | ✅ |
| level_submissions.py:105-118 `_compute_diff_from_draft` | draft read event-keyed via `(SELECT event_id FROM app.challenge_versions WHERE id = :c)` | frozen challenge version of the owning submission; **`challenge_versions.event_id UUID NOT NULL` verified (0001_init.sql:125)**; NULL-subquery degrades to no-match (safe no-op) | ✅ |
| routers/admin_levels.py:114-116 | repo-lock pp UPDATE gains `event_id = :e` | `team["event_id"]` from `require_team_in_tenant(s, team_id, p.tenant_id)` | ✅ tenant-verified |
| routers/admin_levels.py:196 | `teammate_view(s, event_id, team)` | path `event_id` **after `require_event_in_tenant(s, event_id, p.tenant_id)`** (:181) | ✅ known-good admin pattern |
| app/workspace.py:495-510 issue lease | member query ORDER BY | member["event_id"] → workspace fetch keyed on it | ✅ |
| app/workspace.py:569-587 renew lease | member query ORDER BY | `ws` from lease `claims["wid"]`; fence `ws.event_id == member["event_id"]` (:586) | ✅ F8 fence-primary |
| routers/submissions.py:149-159 | member query + tenant predicate + ORDER BY | membership join in `p.tenant_id` | ✅ closes REM-001 gap |
| routers/challenges.py:26-34 | joined form + tenant predicate + ORDER BY | membership join in `p.tenant_id` | ✅ |
| routers/auth.py:570 `/v1/me` | **untouched unordered LIMIT 1** | n/a | ❌ see F1 |

No request-supplied value (path param or body field) reaches a participant-state predicate without a membership/tenant validation step. The only request-supplied event id in the diff (`admin_levels.py:196`) is verified by `require_event_in_tenant`; the only request-supplied team id (`admin_repo_lock`) by `require_team_in_tenant`. Seed.py already event-passing (verified, untouched). AST arity scan of all 52 `flow.*` call sites in `app/` + seed: every call has the new signature - no missed threading.

## D-2 precision audit (nine sites, old vs new via `git show HEAD:`)

| # | site | change applied | SELECT list | WHERE predicates |
| --- | --- | --- | --- | --- |
| 1 | levels.py `_member` (:63-72) | ORDER BY + D-2 comment | byte-preserved | preserved |
| 2 | routers/workspace.py `_member` (:64-72) | ORDER BY + comment | byte-preserved | preserved |
| 3 | workspace_submissions.py `_member_context` (:72-80) | ORDER BY + comment | byte-preserved | tenant-optional `(CAST(:tid AS uuid) IS NULL OR …)` preserved (F8: safety net only) |
| 4 | **auth.py:570 `/v1/me`** | **NOTHING - missed site** | - | - |
| 5 | app/workspace.py:495-503 issue lease | ORDER BY + comment | byte-preserved | preserved |
| 6 | app/workspace.py:569-576 renew lease | ORDER BY + comment | byte-preserved | preserved |
| 7 | routers/submissions.py:149-159 | tenant predicate **(noted addition #1)** + ORDER BY + comment | byte-preserved | tenant predicate added per contract |
| 8 | routers/challenges.py:26-34 | joined form per contract (returns `tm.team_id`), tenant predicate + ORDER BY + comment | `team_id`→`tm.team_id` (the contract's prescribed joined form, not a violation) | tenant predicate added per contract |
| 9 | auto_submit.py:354-362 | `AND t.event_id = CAST(:e AS uuid)` **(noted addition #2)** + ORDER BY + comment | byte-preserved | stage-event filter added per contract |

8/9 conform; ORDER BY string is byte-identical (`(e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id`) at all 8; the two predicate additions are exactly the two the contract notes. D-2 one-line comment present at 8/9 sites.

## flow.py deep check (task 4)

- **`set_level_status` re-UPDATE:** the final UPDATE's predicate triple and SET clause are textually identical to the first UPDATE (`user_id = :u AND level_no = :l AND event_id = :e`). Old-key world (rows only in event A, caller threads B): first UPDATE 0 rows → INSERT conflicts on `participant_progress_user_id_level_no_key` → swallowed by bare `ON CONFLICT DO NOTHING` → re-UPDATE 0 rows → **no write lands anywhere** (no 500, no cross-event write - the documented DB-level refusal). Old-key world, row genuinely absent: INSERT succeeds, re-UPDATE re-applies the same values (idempotent, same transaction). New-key world: either the INSERT lands or a concurrent insert is swallowed and the re-UPDATE lands the status on the correct event. **No path writes a status to the wrong event**: both write paths key solely on the caller's `:e`, and the old pointer-subquery event derivation (PLAN Q5's wrong-event hazard) is removed.
- **`init_participant_flow` FlowError:** raised only after a genuine post-INSERT re-read miss (`get_pointer` → None). Under old keys that is the documented deterministic multi-membership outcome; under new keys only an abnormal state. Pre-existing sibling asserts elsewhere (`levels.py:356`, submit `:1270`, `_readable_level:901`) are each preceded by an `init_participant_flow` call (verified at `level_workspace:351`, `submit_level:1267`, `_readable_level:897-899`), so the None shape raises the 4xx before any assert is reachable. `FlowError ⊂ ApiError`, `NOT_FOUND` → 404 (errors.py:57).

## Test realism (task 5)

- **Fixture representability:** two events + two teams + one shared user is legal under CURRENT constraints - `team_members` has only `UNIQUE (team_id, user_id)` (0001:401-411; confirmed live: `team_members_team_id_user_id_key`), no event-scoped uniques anywhere in the live catalog. The event-B INSERT satisfies all NOT NULL/defaulted columns of `app.events`/`app.stages`/`app.teams` (stages.status is free-form varchar; no CHECK constrains 'draft'/'live'/'configured'). `created_at = now() + 1 minute` makes the D-2 tiebreak deterministic (B newer than live A).
- **Expectations vs raise sites:** mount `/v1/levels` → `list_levels:222` calls `init_participant_flow` → `FlowError NOT_FOUND` → 404 ✅; `/v1/progress` → `my_progress:849` same ✅; draft save → `put_level_draft:456-458` event-scoped `get_pointer` → None → `LEVEL_NOT_OPEN` → 409 (errors.py:44) ✅; submit → `submit_level:1267` init → 404 ✅. Envelope `{"error":{"code":…}}` matches `errors.py:129`. Seed init creates pointer + 4 progress rows for `p1.team1@example.com` in event A (seed.py:983-985) - the fixture's "rows only in A" premise holds. Control user single-membership → unchanged 200s ✅. The "no B rows materialize" leg matches the swallowed-INSERT semantics under old keys ✅.
- **Key-gated isolation file:** module-level skip unless all three `ux_*` constraints exist; skip-with-reason honest on unreachable DB; added to the `flow-and-workers` CI shard - the CI unreferenced-test guard (ci.yml:251-262) passes for both new files.

## Live-DB regression hunt (task 2) - read-only

- Old per-user keys still live: `participant_pointers_user_id_key UNIQUE (user_id)`, `participant_progress_user_id_level_no_key UNIQUE (user_id, level_no)`, `level_drafts_author_id_level_no_key UNIQUE (author_id, level_no)`. **No** `ux_participant_*` / event-scoped constraints exist (only `ux_stages_event_kind_ordinal`). Nothing was migrated by this wave ✅.
- `app.schema_migrations` latest = `0025_level_ticket_results.sql` - identical to the tree's latest file; no DB-4/Archit migration applied ✅.
- Row counts: pointers 9, progress 36, drafts 0 (seeded world; see F4).
- No `backend/migrations/` file added or modified in the wave ✅.

## Anything else (task 6)

- Archit's conflict target `levels.py:481` `ON CONFLICT (author_id, level_no) DO NOTHING` - **byte-identical to HEAD**, untouched ✅.
- No TODO/FIXME/archit-attribution changes anywhere in the diff ✅.
- `EVENT_AUTHORITY_DESIGN.md §5` mitigations: item 1 (flow init re-read + 4xx) ✅, sibling `workspace_submissions.py:513-517` ✅, item 2 (idempotent defensive INSERT + re-UPDATE) ✅, item 3 implemented with a family deviation (F3) ✅-ish.
- Pointer monotonicity (`assert_forward`), lock ordering, optimistic draft version semantics, transaction boundaries, response shapes: unchanged in every inspected hunk (flow call threading only).

## Wave-gate answer

**NO-GO for Wave-2 merge at iteration 1.** The D-2/authority/F1 mitigation core is implemented correctly at 8/9 sites with a clean trust table and correct flow.py semantics, but the exit criteria are objectively not met: the nine-site D-2 sweep is incomplete (F1) and the mandated pre-merge transitional test is missing its mode-3 leg (F2). Both fixes are small and localized (one ORDER BY + comment; one test leg ≈ 3 SQL statements + 1 assertion). Per the standing gate: apply F1+F2 (and decide F3), re-run the regression suites + test 2b, then proceed to iteration-2 fresh reviewers.
