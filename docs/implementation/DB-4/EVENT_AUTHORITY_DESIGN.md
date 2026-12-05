# DB-4 EVENT_AUTHORITY_DESIGN.md - Wave 2 coding contract

The trusted event-authority threading contract for the participant query integration.
Every Wave-2 code agent implements against THIS contract; the orchestrator integrates.
Line cites are from the working tree at commit `bc94980` (post-Wave-0).

## 1. Authority chain (never trust caller input)

```
token → deps.get_principal (deps.py:195-225) → Principal {id, role, tenant_id}   (no event yet)
      → membership resolution (levels.py:_member / equivalents) in Principal.tenant_id
      → member["event_id"]  = TRUSTED event key for every participant-state access
```

- Participant routes (levels.py): the ONLY event authority is the `_member(s, p)` result
  (server-derived from the authenticated user + tenant). `event_id` never comes from a
  request body/param for participant routes.
- Explicit-context overrides (existing pattern, keep unchanged): workspace paths fence on
  `workspace_state.event_id` **verified against membership** (per PLAN §6 F8:
  `_member_context` ordered query is a safety net only, never the primary); admin paths
  take the path `event_id` + `tenancy.require_event_in_tenant` (already enforced).
- Worker/auto-submit paths: the stage row's `event_id` (server-owned) is the authority.

## 2. D-2 interim deterministic membership resolution (nine sites)

Apply **ONLY the added `ORDER BY` (and, where noted, the missing tenant predicate)** at each
site - **each site's SELECT list and WHERE predicates are otherwise preserved exactly as
today** (their result rows are embedded in API responses and downstream logic verbatim;
replacing a SELECT list would change response shapes - `auth.py:570`'s row feeds `/v1/me`
`team` verbatim). Target ORDER BY (add `tm.team_id` as the final tiebreak so two teams in
the same resolved event deterministically pick one):

```sql
ORDER BY (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id
LIMIT 1
```

Full-join sites (levels.py:70, routers/workspace.py:70, workspace_submissions.py:79,
auth.py:570 `/v1/me`, app/workspace.py:501, app/workspace.py:572 - all already join
tm⋈t⋈e and filter by `e.tenant_id` except as noted) adopt the ORDER BY as-is.

- `levels.py:70`, `routers/workspace.py:70`, `workspace_submissions.py:79`, `auth.py:570`,
  `app/workspace.py:501/572`: ORDER BY only.
- `submissions.py:154` (participant route, currently **tenant-less**): add the same
  `e.tenant_id = CAST(:tid AS uuid)` predicate as the sibling sites (Principal.tenant_id)
  plus the ORDER BY - closes the same arbitrary-event class (REM-001 scoping precedent).
- `challenges.py:27` (`_participant_team_id`): bare `team_members` LIMIT 1 today; prescribe
  the joined form (tm⋈t⋈e, tenant predicate, same ORDER BY) returning `tm.team_id`.
- `auto_submit.py:353` (scan-time member): **filter by the stage's event** -
  `AND t.event_id = CAST(:e AS uuid)` where `:e` is the stage row's event_id (the
  server-owned authority for that scan), plus the ORDER BY. NOT a tenant/user event
  resolution - the stage decides. (QUERY_MAP T3 / PLAN Q30.)

Every site gets a one-line comment: `# DECISIONS.md D-2: deterministic interim pending
owner Q3; upgrade path = explicit active-event selection contract.`

Explicit N/A (reviewed, not membership `LIMIT 1`s - leave alone): the deterministic
tenant-wide stage/event heuristics at `auth.py:579+`, `deps.py:381+`, `state.py:113/138/220`
(tenant-scoped, already ordered, not per-membership picks).

## 3. flow.py - new signatures (code agent A owns this file ONLY)

| Function (old → new signature) | SQL change |
| --- | --- |
| `get_pointer(s, user_id)` → `get_pointer(s, event_id, user_id)` | `WHERE user_id=:u AND event_id=:e` |
| `get_pointer_for_update(s, user_id)` → `(s, event_id, user_id)` | same + `FOR UPDATE` (lock predicate includes event_id) |
| `init_participant_flow(s, event_id, user_id)` - signature unchanged | internal reads/writes event-scoped; `assert` (flow.py:129) replaced (§5 below) |
| `advance_pointer(s, user_id, …)` → `(s, event_id, user_id, new_level, new_node)` | lock + `UPDATE … WHERE event_id=:e AND user_id=:u` |
| `set_level_status(s, user_id, level_no, status, *, …)` → `(s, event_id, user_id, level_no, status, *, …)` | event-scoped UPDATE; defensive INSERT (172-186) becomes event-scoped + idempotent (§5) |
| `get_level_status(s, user_id, level_no)` → `(s, event_id, user_id, level_no)` | `AND event_id=:e` |
| `get_all_progress(s, user_id)` → `(s, event_id, user_id)` | `AND event_id=:e` |
| `compute_gate(...)` - already takes `event_id` | the waiting-join (`:326`) gains `AND pp.event_id = :e` (team gate must read the SAME event's progress) |
| `teammate_view(s, team_id)` → `(s, event_id, team_id)` | the four `pp_levelN` LEFT JOINs + the `ptr` join (five LEFT JOINs total) gain `AND pp.event_id = :e` / `AND ptr.event_id = :e` |
| `level_stage`, `require_gate`, `_effective_end`, `is_team_lead` | unchanged |

`init_participant_flow` INSERTs already carry `event_id` and bare `ON CONFLICT DO
NOTHING` (flow.py:107/115/124) - **keep bare targets permanently** (schema-agnostic
idempotency under both old and new keys; PLAN §6 strategy item 2).

## 4. Caller threading obligations

- `levels.py` (code agent B): every `flow.*` call passes `member["event_id"]` (or the
  route's already-derived event); the 7 direct statements (QUERY_MAP T2:
  draft SELECTs :383/:434, PUT conflict path :479-497, recover UPDATE :538, repo-lock
  progress UPDATE :644) gain `AND event_id = :e` from the same member context; `_member`
  result must stop being discarded at :430.
- `auto_submit.py` (code agent C): `_pending_participants` ptr join gains
  `ptr.event_id = stage.event_id`; the saved-draft SELECT (:101) gains
  `AND event_id = :e`; scan-time member resolution (:353) gets the ordered D-2 form;
  every flow call passes the stage's event.
- Siblings (code agent C): `level_submissions.py:110` (draft read for the diff - event
  sourced from the owning submission's level/stage event, the same server-owned
  authority the function already operates under), `jobs.py:105` (ptr join gains
  `ptr.event_id` from the job's event context), `admin_levels.py:113` (progress UPDATE
  gains the event predicate from the path event) + `:196` teammate_view call,
  `workspace_submissions.py:496/502` (the two raw pointer `FOR UPDATE`s become
  event-keyed on the fenced `workspace_state.event_id`, cross-checked with membership)
  **and the flow-call block `:500-520`** (`init_participant_flow` at :500, the
  `assert ptr` at :505, `get_level_status`, `set_level_status` ×3 at :510/:515/:520,
  `advance_pointer` - all thread the fenced event_id).
- `seed.py`: already event-passing - verify, don't rewrite.
- Tests/fixtures: update every direct `flow.*` call to the new signatures (QUERY_MAP T4).
  Raw-SQL mirrors of the three participant tables inside existing tests must be
  event-keyed in parity: known mirrors `test_release_barrier_and_late_mutations.py:443-452`
  (progress/pointer mirrors), the `jobs.py:105`-shaped joins mirrored in
  `test_flow_auto_submit.py`, and QUERY_MAP T4's ~20 statements across 7 files.

## 5. Transitional mitigations (F1 - mandatory with the threading)

1. `flow.init_participant_flow`: replace `assert ptr is not None` with a re-read; when
   still None raise `FlowError("NOT_FOUND", message=...)` (4xx family) - see PLAN §6 mode 1.
   The same treatment applies to the sibling `assert ptr is not None` after
   `init_participant_flow` at `workspace_submissions.py:505` (re-read + 4xx, never a bare
   assert).
2. `flow.set_level_status` defensive INSERT: keep the event-scoped INSERT…SELECT but add
   bare `ON CONFLICT DO NOTHING` + a final re-UPDATE (idempotent under old keys; precise
   under new keys).
3. `levels.put_level_draft` (:485-492): when the event-scoped `FOR UPDATE` finds no row
   after a swallowed insert, raise `ApiError("NOT_FOUND", message=...)` - mixed-rows
   transitional shape (PLAN §6 mode 3). **Recorded deviation from PLAN §6's "draft-conflict
   4xx family" wording**: NOT_FOUND (404) is the semantically correct family - no draft row
   exists for THIS event+level+author (the 409 DRAFT_VERSION_CONFLICT family presupposes an
   existing row whose version mismatches, which is not this state). Deterministic non-500
   substance of the plan is met; pinned by test 2b's mixed-rows leg.

## 6. What must NOT change

- Pointer monotonicity (`assert_forward`), lock ordering (pointer lock before stage /
  slow work outside locks), optimistic draft version semantics, transaction boundaries,
  API request/response shapes (additive internal-only change) - in particular `/v1/me`'s
  response and every membership row embedded verbatim in responses keep their exact
  SELECT lists (§2: ORDER BY only, never SELECT-list replacement) - scoring/publication/audit
  behavior, workspace fence logic, and Archit's `levels.py:479` conflict target (stays
  `(author_id, level_no)` until Wave 5 integration).
- No API route signature changes; no new public endpoints; event_id threading is
  internal (services layer) only.

## 7. Acceptance evidence (recorded in WAVE_LOG by the orchestrator)

- Baseline (pre-change, this wave): flow+submission+repo-lock+uploads = 53 passed;
  auth+worker+review+participant-public-state = 85 passed; real PG 16.2 on 127.0.0.1:5434
  (pgserver-pg16 bundle at ../tools/pg17/bin - PG16 vs CI's 17 noted as environment delta).
- Post-change: same suites green + new `test_db4_multi_event_isolation.py` (key-gated)
  + `test_db4_transitional_premerge.py` (test 2b, not key-gated) added to a CI shard.
