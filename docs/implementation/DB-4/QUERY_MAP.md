# QUERY_MAP.md - DB-4 Problem A call-site inventory (event-scoped participant state)

> **Merge addendum 2026-12-03 (post-merge status of this snapshot):** every "Required change /
> Change needed" row below has been EXECUTED on `fix/db-4-event-scoped-state-integrity` (Wave 2)
> and verified in the merged tree with `origin/main` (PR #70 resolution commit): all draft
> reads/locks/updates key `(event_id, author_id, level_no)`; `flow.*` helpers take `event_id`;
> `_pending_participants` joins `ptr.event_id = pp.event_id`; the `_auto_payload_for` draft
> lookup is event-keyed via `member["event_id"]`; and the diff helper now carries the explicit
> event parameter `_compute_diff_from_draft(s, user_id, event_id, level_no, challenge_version_id)`
> (main's PR-#99 form, adopted by the merge - the pre-merge subquery variant and the old 3-arg
> call sites are gone). Archit's PR #93 + follow-ups PR #99 have LANDED on `main`; the merge
> adopted his `ON CONFLICT (event_id, author_id, level_no)` conflict target verbatim, so the
> "does NOT yet contain his conflict-target commit" note below is historical (true when
> recorded, superseded by the merge). The table body is retained as the dated Wave 0/1 record.

**Workstream:** DB-4 / AUD-040, Wave 0/1 query mapping (read-only agent W0-G4)
**Branch inspected:** `fix/db-4-event-scoped-state-integrity`
**Purpose:** complete inventory of every read/write/lock/conflict-target/join touching
`app.participant_pointers`, `app.participant_progress`, `app.level_drafts`, so Wave 2 can
event-scope each one with a **trusted** `event_id`.

Target constraint names (from Archit's PR #93 migration `0025_event_scoped_flow_uniqueness.sql`,
per `ARCHIT_STATUS.md`):

| Table | New unique key | Constraint name |
| --- | --- | --- |
| `app.participant_pointers` | `(event_id, user_id)` | `ux_participant_pointers_event_user` |
| `app.participant_progress` | `(event_id, user_id, level_no)` | `ux_participant_progress_event_user_level` |
| `app.level_drafts` | `(event_id, author_id, level_no)` | `ux_level_drafts_event_author_level` |

His migration also adds plain index `ix_app_participant_pointers_user_id` (user_id) so lock paths
stay index-supported. **This branch does NOT yet contain his `levels.py` conflict-target commit** -
`levels.py:479` still reads `ON CONFLICT (author_id, level_no)` today (verified by grep on this
branch). Wave 2 must apply that change as part of its sweep (or take it when his PR merges), never
revert it.

---

## Table 1 - `backend/app/flow.py` (398 lines)

| Function | Lines | Op | Current key columns (predicate / conflict target) | Trusted event source available at this point? | Required change (one line) |
| --- | --- | --- | --- | --- | --- |
| `get_pointer` | 59–71 | SELECT | `WHERE user_id = :u` | No parameter; all callers in `levels.py`/`workspace_submissions.py`/`auto_submit.py` hold `member["event_id"]` | Add `event_id` parameter; predicate `WHERE event_id = :e AND user_id = :u` |
| `get_pointer_for_update` | 74–88 | SELECT … FOR UPDATE (row lock) | `WHERE user_id = :u` | Same as above | Add `event_id` param; `WHERE event_id = :e AND user_id = :u FOR UPDATE` |
| `init_participant_flow` | 91–130 | SELECT (via `get_pointer`, lines 100/128) + INSERT pointer (103–110) + INSERT progress L1 (111–118) + INSERT progress L2–4 loop (119–127) | INSERTs already **carry** `event_id` value; predicates via user-global `get_pointer`; conflict targets are **bare `ON CONFLICT DO NOTHING`** (no column list) | Yes - takes `event_id` parameter already | Keep signature; make the internal reads event-scoped and give each INSERT an explicit event-scoped `ON CONFLICT (event_id, user_id[, level_no]) DO NOTHING` target (bare DO NOTHING still "works" but swallows any unique violation) |
| `advance_pointer` | 133–146 | SELECT FOR UPDATE (via `get_pointer_for_update`) + UPDATE | UPDATE `WHERE user_id = :u` | No param; every caller has the event (levels.py routes, auto_submit member, workspace fence) | Add `event_id` param; UPDATE `WHERE event_id = :e AND user_id = :u` |
| `set_level_status` | 149–186 | UPDATE (160–168); defensive INSERT…SELECT (172–186) | UPDATE `WHERE user_id = :u AND level_no = :l`; INSERT derives event via subquery `(SELECT event_id FROM app.participant_pointers WHERE user_id = :u)` (line 176) - itself a user-global lookup | No param; all callers have the event | Add `event_id` param; scope UPDATE by `(event_id, user_id, level_no)`; replace the pointer-subquery event derivation with the parameter |
| `get_level_status` | 189–194 | SELECT | `WHERE user_id = :u AND level_no = :l` | Callers have it | Add `event_id` param to predicate |
| `get_all_progress` | 197–209 | SELECT | `WHERE user_id = :u ORDER BY level_no` | Callers have it | Add `event_id` param to predicate |
| `level_stage` | 215–228 | SELECT (stages) | `WHERE event_id = :e AND kind='level' AND ordinal = :n` | Already event-scoped (not one of the three tables) | None |
| `_effective_end` | 231–242 | SELECT (time_adjustments) | `stage_id`, user | Event implicit via stage | None |
| `compute_gate` | 245–342 | SELECT (stages, team_repo_choices) + **JOIN** `participant_progress` (waiting-list query, lines 321–333) | `LEFT JOIN app.participant_progress pp ON pp.user_id = tm.user_id AND pp.level_no = :prev` - **no event predicate on pp**; team scope only via `tm.team_id` | Yes - function already takes `event_id` | Add `AND pp.event_id = :e` to the join (function param exists; bind it) |
| `require_gate` | 345–354 | (wrapper) | - | Passes event_id through | None beyond `compute_gate` |
| `teammate_view` | 357–380 | SELECT with 5 LEFT JOINs | `pp_level1..4 ON pp.user_id = tm.user_id AND pp_levelN.level_no = N` and `ptr ON ptr.user_id = tm.user_id` - **no event predicates**; team scope only | No - takes only `team_id` | Add `event_id` parameter (teams belong to exactly one event; callers have it) and scope all five progress joins + pointer join with `event_id` |
| `is_team_lead` | 383–398 | SELECT (team_members) | team_id, deterministic `ORDER BY is_lead … LIMIT 1` | Team-scoped | None |

**Lock/transaction notes (flow.py):** `get_pointer_for_update` is the designated serialization
point (REM-057); `init_participant_flow` relies on idempotent ON CONFLICT DO NOTHING inserts for
mount-race safety; `assert_forward` enforces monotonicity before every UPDATE.

---

## Table 2 - `backend/app/routers/levels.py` (1695 lines)

### Membership resolution helper (the event-authority root for this router)

`_member(s, p)` - lines 56–79:

```sql
SELECT tm.team_id, t.name AS team_name, t.event_id,
       e.tenant_id, e.status AS event_status, e.config AS event_config
FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id
JOIN app.events e ON e.id = t.event_id
WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) LIMIT 1
```

**Unordered `LIMIT 1` (line 70).** Tenant-scoped but not event- or membership-ordered; a user in
two events of one tenant gets an arbitrary one. Every route in this file derives today's event
from `member["event_id"]`.

### Routes

| Route | Lines | Calls / SQL against the three tables | Where event id comes from today | Change needed |
| --- | --- | --- | --- | --- |
| helper `_require_released_stage_content` | 98–124 | `flow.get_pointer(s, p.id)` (110) | `member["event_id"]` (108) | Thread event into `get_pointer` |
| GET `/levels` `list_levels` | 214–258 | `init_participant_flow` (220), `get_pointer` (232), `get_all_progress` (233), `compute_gate` (237) | `member["event_id"]` | Pass event into flow reads; `compute_gate` join fix (Table 1) |
| GET `/levels/{n}/gate` `level_gate` | 261–272 | `init_participant_flow` (269), `compute_gate` (271) | `member["event_id"]` | Same |
| GET `/levels/{n}/content` `level_content` | 275–318 | `init_participant_flow` (286), `compute_gate` (290), `get_pointer` (302) | `member["event_id"]` | Same |
| GET `/levels/{n}/workspace` `level_workspace` | 338–418 | `init_participant_flow` (349), `require_gate` (351), **`get_pointer_for_update` (353)**, `advance_pointer` (361), `set_level_status` (362); **direct draft SELECT** (380–390): `WHERE author_id = :u AND level_no = :l` | `member["event_id"]` | Add `AND event_id = :e` to draft SELECT; thread event through flow calls |
| GET `/levels/{n}/draft` `get_level_draft` | 424–444 | `_member(s, p)` at 430 - **return value DISCARDED** (gate only); direct draft SELECT (431–441): `WHERE author_id = :u AND level_no = :l` | **None captured** - event_id available but thrown away | Capture `member["event_id"]` and scope the SELECT |
| PUT `/levels/{n}/draft` `put_level_draft` | 447–502 | `get_pointer` (454); INSERT `level_drafts` (475–482) **`ON CONFLICT (author_id, level_no) DO NOTHING`** (479 - values already carry `event_id`); `SELECT version … FOR UPDATE` (485–490) `WHERE author_id AND level_no`; UPDATE (495–501) `WHERE author_id AND level_no` | `member["event_id"]` (477 insert value) | Change conflict target to `(event_id, author_id, level_no)` (Archit's fix - not yet on this branch); add `event_id` to FOR UPDATE + UPDATE predicates |
| POST `/levels/{n}/recover` `recover_missed_level` | 508–553 | `get_level_status` (530), `set_level_status` (535); **direct UPDATE `app.participant_pointers`** (536–541): `SET level_no, node='explain' WHERE user_id = :u` | `member["event_id"]` | Add `AND event_id = :e` to the pointer UPDATE; thread event into flow calls |
| POST `/team/repo-lock` `repo_lock` | 559–662 | **direct UPDATE `app.participant_progress`** (642–649): `SET status='available' WHERE level_no=1 AND status='locked' AND user_id IN (SELECT user_id FROM app.team_members WHERE team_id=:t)` - **no event predicate on pp** | `event_id` local (572) | Add `AND event_id = :e`; otherwise a member of two events gets the OTHER event's L1 unlocked |
| GET `/team` `my_team` | 678–710 | `_member` (681), `teammate_view` (686) | `member["event_id"]` | Pass event into `teammate_view` (needs new param) |
| GET `/team/score` `team_score` | 713–825 | none against the three tables (stages/ledger/submissions) | member | None |
| GET `/progress` `my_progress` | 831–868 | `init_participant_flow` (840), `get_pointer` (841), `get_all_progress` (842), `teammate_view` (843), `compute_gate` (847) | `member["event_id"]` | Thread event; `teammate_view`/`compute_gate` join fixes |
| helper `_readable_level` | 887–898 | `get_pointer` (888, 891), `init_participant_flow` (890) | `member["event_id"]` | Thread event |
| GET `/repo/tree` `repo_tree` | 901–929 | `_readable_level` (913) → `get_pointer` | member | Indirect (via helper) |
| GET `/repo/files/{path}` `repo_file` | 932–985 | `_readable_level` (959) | member | Indirect |
| POST `/uploads` `upload_artifact` | 1011–1105 | **`get_pointer_for_update` (1045)**, `get_level_status` (1051) | `member["event_id"]` (1074 artifact insert is event-scoped) | Thread event into both flow calls |
| POST `/levels/{n}/submit` `submit_level` | 1232–1544 | `init_participant_flow` (1258); **`get_pointer_for_update` (1293)**; stage-row FOR UPDATE (1326); `get_level_status` (1346); `_compute_diff_from_draft` (1398 → `level_drafts` SELECT); `set_level_status` (1532, 1535), `advance_pointer` (1533) | `event_id` local (1256) | Thread event everywhere; the draft lookup inside `_compute_diff_from_draft` must be event-scoped (Table 4) |
| POST `/runs`, GET `/runs/{id}` | 1550–1582 | none | - | None |
| POST `/levels/{n}/tests/run` `run_hidden_tests` | 1597–1684 | `init_participant_flow` (1634), `get_pointer` (1636) | `member["event_id"]` | Thread event |

---

## Table 3 - `backend/app/auto_submit.py` (371 lines)

| Lines | Statement | Keys today | Change needed |
| --- | --- | --- | --- |
| 39–52 `_expired_levels` | SELECT stages⋈events (kind='level', pre-close states, unpublished, event ready/live/closed) | event-scoped via stages | None |
| 73–88 `_pending_participants` | `SELECT pp.user_id FROM app.participant_progress pp JOIN app.participant_pointers ptr ON ptr.user_id = pp.user_id WHERE pp.level_no=:l AND pp.status IN (…) AND ptr.level_no=:l AND ptr.node IN ('explain','exec') AND EXISTS (membership ⋈ teams with t.event_id = pp.event_id) AND pp.event_id = (SELECT event_id FROM app.stages WHERE id=:s) ORDER BY pp.user_id` | `pp` is event-scoped via the stage subquery; **the `ptr` join is user-only - no `ptr.event_id`** | Add `AND ptr.event_id = pp.event_id` to the join so a second event's pointer row can never satisfy the join |
| 99–106 `_auto_payload_for` draft lookup | `SELECT payload FROM app.level_drafts WHERE author_id = :u AND level_no = :l` | **user + level only - NOT event-scoped today** (this is the SPEC §4.5 "identically numbered draft from another event" hazard) | Add `AND event_id = :e` using the already-available `member["event_id"]` |
| 155 `_auto_payload_for` | `_compute_diff_from_draft(session, user_id, level_no, cv)` → `level_drafts` SELECT (level_submission.py:110, Table 4) | user + level | Thread event into that helper |
| 209–213 `_auto_submit_one` phase 1 | SELECT team_repo_choices by team_id | team-scoped | None |
| 221 `flow.get_pointer_for_update(s, user_id)` | pointer lock | user only | Pass `member["event_id"]` - today this locks *the* pointer row; after migration multiple pointer rows per user exist and the wrong-event row could satisfy `ptr["level_no"] == level_no` |
| 224 `flow.get_level_status` | progress read | user+level | Pass event |
| 229–233 | stage row FOR UPDATE (publication barrier) | stage-scoped | None |
| 249 / 263 | `set_level_status(… 'missed')`, `advance_pointer` | user | Pass event |
| 268–296 | INSERT `app.submissions` (idempotency key `auto-{submission_id}`) | carries `event_id` | None |
| 322–325 | `set_level_status('auto_submitted')`, `advance_pointer`, next-level `set_level_status('locked')` | user | Pass event |
| 348–359 `scan_and_submit` member resolution | `SELECT tm.team_id, t.event_id, e.tenant_id FROM team_members tm JOIN teams t JOIN events e WHERE tm.user_id = :u LIMIT 1` - **unordered `LIMIT 1`, no tenant, no event filter** | user only | Constrain by the stage's `event_id` being processed (the loop already knows it); do not trust an arbitrary membership |

**Auto-submit answer for the report: the draft lookup at auto_submit.py:101 is NOT event-scoped today.**

---

## Table 4 - Other call sites

| File:line | Usage | Already event-scoped? |
| --- | --- | --- |
| `backend/app/workspace_submissions.py:71–88` `_member_context` | Membership/event resolution for the workspace fence; `WHERE tm.user_id=:u AND (tid IS NULL OR e.tenant_id=:tid) LIMIT 1` - **unordered LIMIT 1** | Tenant-optional; needs same ambiguity treatment |
| `backend/app/workspace_submissions.py:57–68` `_team_lead` | Team-scoped deterministic LIMIT 1 (ordered) | Yes (team scope) |
| `backend/app/workspace_submissions.py:171–173` | workspace_state row checked against `member["team_id"]`/`member["event_id"]` | Yes |
| `backend/app/workspace_submissions.py:496, 502` `_close_team_level` | **`SELECT level_no, node FROM app.participant_pointers WHERE user_id = :u FOR UPDATE`** (twice) | **No - user only**; add `AND event_id = :e` (param available) |
| `backend/app/workspace_submissions.py:500, 506, 510, 513, 515, 520` | `init_participant_flow` (has event), `get_level_status`, `set_level_status`×3, `advance_pointer` | Flow calls need event threading |
| `backend/app/workspace_submissions.py:212` `submit_workspace_level` | `init_participant_flow(s, event_id, actor_id)` | Yes (event passed) |
| `backend/app/level_submission.py:108–115` `_compute_diff_from_draft` | `SELECT payload FROM app.level_drafts WHERE author_id = :u AND level_no = :l` | **No** - callers (levels.py submit:1398, auto_submit:155) have the event; add an `event_id` parameter |
| `backend/app/jobs.py:101–121` `stage_release_blockers` (pending_auto_submit_participants) | `count(*) FROM app.participant_progress pp JOIN app.participant_pointers ptr ON ptr.user_id = pp.user_id WHERE … pp.event_id = stage's event … EXISTS membership t.event_id = pp.event_id` | **Half** - `pp` is event-scoped, the `ptr` join is not; add `ptr.event_id = pp.event_id` (keep in sync with auto_submit, per its own comment at jobs.py:97) |
| `backend/app/routers/admin_levels.py:111–118` (repo override) | `UPDATE app.participant_progress SET status='available' WHERE level_no=1 AND status='locked' AND user_id IN (team members)` | **No event predicate on pp** - same cross-event unlock hazard as repo_lock |
| `backend/app/routers/admin_levels.py:196` `admin_progress` | `teammate_view(s, team_id)` | No (flow.teammate_view join fix + event param) |
| `backend/app/routers/workspace.py:63–79` `_member` | `WHERE tm.user_id=:u AND e.tenant_id=:tid LIMIT 1` - **unordered LIMIT 1** (event authority for workspace routes) | Ambiguous multi-event |
| `backend/app/routers/state.py:102–119, 130–144, 213–224` | Tenant-wide "current stage/event" selectors, ordered LIMIT 1 (status-currency + ordinal + created_at) | Tenant-scoped only; not membership-based |
| `backend/app/routers/auth.py:564–576` `/v1/me` | team/event: `WHERE tm.user_id=:u AND e.tenant_id=:tid LIMIT 1` - **unordered LIMIT 1** (line 570) | Ambiguous |
| `backend/app/routers/auth.py:579–587` `/v1/me` rules | `ORDER BY created_at DESC LIMIT 1` per tenant (not membership) | Tenant heuristic |
| `backend/app/deps.py:381–394` `require_rules_accepted` | rules event: `WHERE tenant_id=:t AND status IN (…) ORDER BY created_at DESC LIMIT 1` | Tenant heuristic |
| `backend/app/tenancy.py:65–84` `require_event_in_tenant` | event row by explicit `event_id` + tenant | Trusted for path-parameter routes (admin/organizer) |
| `backend/seed.py:659–661` | reset `DELETE FROM app.level_drafts / participant_progress / participant_pointers` (full table) | N/A (reset) |
| `backend/seed.py:985` | `init_participant_flow(s, event_id, uid)` | Yes (event passed; internals fixed in Table 1) |
| `backend/tests/test_worker_flow.py:63, 67, 116` | DELETE progress/pointers by `user_id` (116: + `level_no=3`) | No (single-event fixture; harmless but should mirror new keys when multi-event tests arrive) |
| `backend/tests/test_worker_flow.py:72–131, 257–261` | direct calls to `init_participant_flow`, `get_pointer`, `advance_pointer`, `set_level_status`, `get_all_progress`, `teammate_view` | Signatures change - tests need event args |
| `backend/tests/test_worker_auto_submit.py:56–68, 84–94, 136, 146, 237, 247, 254, 334, 365, 396, 432` | pointer/progress UPDATE/SELECTs by `user_id`; draft INSERT **carries event_id** (84–85) | Mixed; UPDATE/SELECT statements need event once multi-event rows exist |
| `backend/tests/test_flow_repo_lock.py:98` | `SELECT DISTINCT status … WHERE level_no=1 AND user_id IN (team members)` | No |
| `backend/tests/test_flow_gates.py:325` | `UPDATE … SET status='missed' WHERE user_id=… AND level_no=1` | No |
| `backend/tests/test_admin_levels.py:174, 460, 471` | progress ⋈ team_members by user | No |
| `backend/tests/test_security_dependencies.py:276, 285` | `count(*) … WHERE user_id` | No |
| `backend/tests/test_release_barrier_and_late_mutations.py:443–452, 487–491` | pending-count join (mirrors jobs.py) - **pp join lacks ptr.event_id**; second query IS event-scoped on pp | First: add `ptr.event_id = pp.event_id` |
| `scripts/four_level_journey.py:340, 508` | API-level only (`PUT /v1/levels/{n}/draft`, `GET /v1/progress`) | N/A (no SQL) |
| `backend/app/evaluator_level.py`, `evaluator.py` | No direct references to the three tables (only submissions/scores) | N/A |

---

## Event-authority chain as it exists today

```
signed token → deps.get_principal (deps.py:195–225)
             → Principal {id, role, tenant_id}            [NO event on the Principal]
             → levels.py _member (56–79): team_members ⋈ teams ⋈ events
                  WHERE tm.user_id = Principal.id AND e.tenant_id = Principal.tenant_id
                  LIMIT 1                                  [UNORDERED - arbitrary membership]
             → member["event_id"] used for: init_participant_flow inserts,
               stage lookups, submissions/artifacts inserts, audit event_scope
             → BUT every flow.py read/update/lock keys on user_id ONLY -
               the event is silently dropped after _member()
```

Sibling resolvers with the same unordered-`LIMIT 1` shape:

- `levels.py:70` (`_member`), `routers/workspace.py:70` (`_member`),
  `workspace_submissions.py:79` (`_member_context`), `routers/auth.py:570` (`/v1/me`),
  `auto_submit.py:353` (scan-time member, **no tenant filter either**).

Tenant-wide (not membership) event picks: `routers/auth.py:584`, `deps.py:388`
(`ORDER BY created_at DESC LIMIT 1`), `routers/state.py:113/138/220` (stage-currency ordering).

**Trusted server-side event derivation options for Wave 2 (SPEC §4.2/§4.3):**

1. **Membership join (recommended default per SPEC §4.3):** resolve the event from the
   authenticated user's valid team membership within `Principal.tenant_id` - i.e. harden
   `_member()`/`_member_context()`/`/v1/me`/auto_submit's scan to (a) filter by an explicit
   event context when one exists (workspace routes already carry `workspace_id` →
   `workspace_state.event_id`, verified against membership; admin routes use path
   `event_id` + `tenancy.require_event_in_tenant`), and (b) return an **intentional
   ambiguity error** (not an arbitrary row) when a user holds multiple live memberships and
   no explicit context is present. Exact functions involved: `levels._member`,
   `workspace._member`, `workspace_submissions._member_context`, `auth.me`,
   `auto_submit.scan_and_submit` (348–359), `deps.require_rules_accepted`.
2. **Explicit active-event selection contract:** an approved event-selection endpoint/param
   (event slug or id) verified against membership + tenant (`tenancy.require_event_in_tenant`
   pattern at tenancy.py:65–84) - additive API change; requires owner sign-off (SPEC §4.3 Q2).
3. **Server-side "current event" rule** (tenant heuristic, as `/me` rules and `state.py`
   do today): deterministic ordering by stage/event status - still cannot express user intent
   across two events; usable only as a fallback after the ambiguity error.

Never accept a caller-supplied event id as proof of membership (SPEC §4.2); always re-verify
via the membership join.

## Lock-ordering / concurrency patterns that must be preserved

1. **Pointer monotonicity + serialization point:** `flow.get_pointer_for_update`
   (SELECT … FOR UPDATE on `participant_pointers`) → `assert_forward` → UPDATE, in one
   transaction (REM-057). Event-scoping must keep this the *single* lock entry point; the
   predicate change (`event_id, user_id`) must remain index-supported (Archit's
   `ux_participant_pointers_event_user` / `ix_app_participant_pointers_user_id` cover both).
2. **Submit lock order:** pointer FOR UPDATE → stage row FOR UPDATE → one `clock_timestamp()`
   read (levels.py:1284–1327). Do not reorder; do not add locks before the pointer.
3. **Draft optimistic-version protocol:** INSERT `ON CONFLICT DO NOTHING` → fall through to
   `SELECT version … FOR UPDATE` → compare `body.version` → `UPDATE … version = version + 1`
   (levels.py:471–502, REM-053). After event-scoping, two events' drafts for the same author
   and level must be *independent* rows that never conflict (SPEC §4.5), while same-event
   two-tab races still serialize.
4. **Workspace fence lock order (Finding 14):** stage → workspace row → `participant_pointers`
   locked in **sorted user_id order** (workspace_submissions.py:484–498). Preserve the sort when
   adding `event_id` to those FOR UPDATE predicates.
5. **Auto-submit lock discipline (F-D-02):** all slow artifact work BEFORE the stage/pointer
   locks; pointer FOR UPDATE is the idempotency/serialization point (auto_submit.py:190–226).
   Event-scoping must not widen these transactions.
6. **Repo-lock / admin override bulk open:** the `participant_progress` bulk UPDATEs
   (levels.py:642–649, admin_levels.py:111–118) run inside the repo-choice insert transaction
   guarded by `UNIQUE(team_id)`; keep them one-shot and add the event predicate.
7. **`init_participant_flow` mount race:** several concurrent first-touch requests rely on
   `ON CONFLICT DO NOTHING`; explicit event-scoped conflict targets keep that property while
   making the swallowed-violation class precise.
