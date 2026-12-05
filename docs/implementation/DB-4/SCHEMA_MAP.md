# DB-4 SCHEMA_MAP

Current vs target relational integrity map. Facts are verified against the checked-out
tree (base `22dadfe` + `1473612`); line cites are from that tree. Source-of-truth docs:
`SOURCE_MATRIX.md` (evidence base), `ARCHIT_STATUS.md` (Archit's migration contract).

## 1. The DB-4 object set

```
app.tenants (id, slug UNIQUE, ...)            ──┐
app.users (id, tenant_id FK, email, ...)        │ tenant boundary
app.events (id, tenant_id FK, ...)            ──┘
   └─ app.teams (id, event_id, ...) ─ app.team_members (team_id, user_id, status)
        │                                          UNIQUE (team_id, user_id)  → multi-event
        │                                             membership per account is representable
        ├─ app.participant_pointers   (event_id NOT NULL, user_id, level_no, node, ...)
        ├─ app.participant_progress   (event_id NOT NULL, user_id, level_no, status, submitted_at, ...)
        ├─ app.level_drafts          (event_id NOT NULL, author_id, level_no, payload, version, ...)
        └─ app.submissions / review_items / score ledger / artifacts ...
gt.gt_revisions (challenge_version_id, revision_no, ...)      ── ground-truth history
execution_workers / execution_jobs / execution_leases / execution_results  ── 0019 plane
```

## 2. Current constraints (verified) vs DB-4 target

| Object | Current (verified cite) | DB-4 target | Owner |
| --- | --- | --- | --- |
| `app.users` email | `ix_app_users_email` UNIQUE (`email`) - plain, global (0001:519) | `(tenant_id, lower(email))` unique **only after owner Q1/Q2** + login tenant resolution first | Devansh (gated) |
| `app.participant_pointers` | UNIQUE `participant_pointers_user_id_key (user_id)` (0003:45) | `ux_participant_pointers_event_user (event_id, user_id)` + replacement `ix_app_participant_pointers_user_id` | **Archit (PR #93 / migration 0025)** - never duplicated by DB-4 |
| `app.participant_progress` | UNIQUE `participant_progress_user_id_level_no_key (user_id, level_no)` (0003:64) | `ux_participant_progress_event_user_level (event_id, user_id, level_no)` | **Archit** |
| `app.level_drafts` | UNIQUE `level_drafts_author_id_level_no_key (author_id, level_no)` (0003:77) | `ux_level_drafts_event_author_level (event_id, author_id, level_no)` | **Archit** |
| `gt.gt_revisions` | no FK to `app.challenge_versions`; no `(challenge_version_id, revision_no)` unique (0001:604-612) | FK → `app.challenge_versions(id)` **RESTRICT** + unique `(challenge_version_id, revision_no)`, duplicate/orphan preflight | Devansh (migration 0029) |
| `execution_jobs.team_id` | **FK to app.teams(id) EXISTS** (0019:140) | unchanged - no duplicate | (already correct) |
| `execution_jobs.worker_id` | **column does not exist** (0019:135-164) | nothing - never invented | (scope ruling D-1) |
| `execution_leases.worker_id` | TEXT, nullable, no FK (0019:184) | FK → `app.execution_workers(worker_id)` (RESTRICT, stays nullable; types match TEXT PK, 0019:10 - resolved in DECISIONS D-4) | Devansh (0029) |
| `execution_results.lease_id` | UUID, nullable, no FK (0019:202) | FK → `app.execution_leases(lease_id)` (RESTRICT/NO ACTION, stays nullable; leases PK `lease_id`, 0019:180) | Devansh (0029) |
| `app.review_items` status | no status index; only `ix_app_review_items_submission_id` (0001:563) | smallest useful status index matching the real queue SQL (predicate/EXPLAIN-verified) | Devansh (0029) |
| `app.challenge_commands.created_by` | missing FK (adjacent finding) | NOT DB-4 scope (owner Q6) | separate finding |

## 3. Catalog evidence procedure

Live catalog verification runs in Wave 4/5 on a disposable PostgreSQL (provisioning
ladder in PLAN.md; CI postgres is executor of record when local PG is impossible):

```sql
SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
 WHERE conrelid IN ('app.participant_pointers','app.participant_progress',
   'app.level_drafts','gt.gt_revisions','app.execution_leases'::regclass,
   'app.execution_results'::regclass);
SELECT schemaname, indexname, indexdef FROM pg_indexes
 WHERE (schemaname, tablename) IN (('app','users'), ('app','review_items'), ('gt','gt_revisions'));
```

(pg_indexes filters on schemaname + unqualified tablename; exact queries recorded in
MIGRATION_RUNBOOK.md §5.)

## 4. Migration ordering / authorship boundary

```
live tree (pre-merge):  0001 ... 0024, 0025_level_ticket_results.sql            (fork main)
Archit PR #93 lands:    0025_event_scoped_flow_uniqueness.sql                   (merged via PR #93 + #99)
main renames:           0025_level_ticket_results.sql -> 0026_level_ticket_results.sql   (9ed58ca, 2026-12-03)
origin/main advances:   0026_level_artifact_scoring.sql + 0027_submission_ticket_result_bounds.sql
                        (double-books 0026 and consumes the 0027 slot)
Devansh DB-4 adds:      0029_db4_constraint_hardening.sql                       (authored 0026, moved to 0027 by D-3, renumbered to 0029 pre-merge - audit F-003)
Devansh DB-4 adds:      0030_db4_tenant_scoped_email.sql                       (authored 0028, renumbered with the pair)
Devansh DB-4 adds:      0031_users_login_email_probe_index.sql                 (authored slot; audit F-027 closure, 2026-12-04; index-only, no slot history)
PR #72 merge (final):   0029_level_ticket_results.sql                            (main's rename chain endpoint consumed the 0029 slot)
Devansh DB-4 (final):   0030_db4_constraint_hardening.sql                       (fourth slot: 0026 -> 0027 -> 0029 -> 0030)
                        0031_db4_tenant_scoped_email.sql                       (0028 -> 0031)
                        0032_users_login_email_probe_index.sql                 (0031 -> 0032)
```


- `0030_db4_constraint_hardening` objects are DDL-disjoint from the 0025/0029 objects (its one
  grant-level touch on the `app.level_ticket_results` table created by
  `0029_level_ticket_results.sql` on the merged tree is the F-D-06/07 drift remediation,
  DECISIONS D-5). The lexicographic glob order is now LOAD-BEARING: 0030 must
  sort after the table-creating file (the REVOKE needs the table; it also sorts after main's
  0027_submission_ticket_result_bounds for slot sanity, which 0030 trivially does) - which is
  exactly why the draft's original `0026_` name had to move to `0027` once main's rename took the
  0026 slot (at `0026_db4…` vs `0026_level_ticket…` the glob put the REVOKE first and CI failed
  closed, WAVE_LOG second-merge addendum), and why the pair moved again to 0029/0030 once main
  consumed 0027 (audit F-003, same collision class as D-3).
- DB-4 never edits 0003 or 0025_event_scoped_flow_uniqueness.sql.
- Query code (Wave 2) is written to be correct under BOTH the old keys (predicates
  event-scoped; bare `ON CONFLICT DO NOTHING` idempotency in flow.py inserts) and the new
  keys (the levels.py draft-upsert conflict target flips only at Wave 5 Archit
  integration - see PLAN.md §6 transitional-semantics subsection for the exact statement
  behavior under each schema).

## 5. Known data-risk preflights (all fail-closed, never destructive)

| Risk | Preflight (read-only) | Disposition |
| --- | --- | --- |
| gt_revisions orphan revision_no / duplicate (version, revision_no) | GROUP BY HAVING count>1; FK LEFT JOIN WHERE NULL | Report + repair plan; migration refuses to add constraints over dirty data |
| execution_leases.worker_id values not in workers; execution_results.lease_id orphans | anti-join counts | Same |
| duplicate lower(email) within tenant / cross-tenant; NULL tenant_id; case-debt | AUTH_EMAIL_BRIEF.md preflight SQL | Blocked behind Q1/Q2; index is the LAST artifact to land |
| duplicate (event_id,user...) groups in the three participant tables | Archit's own 0025 pre-check | His migration's concern; DB-4 re-verifies on integration |

## 6. ix_app_review_items_active_queue - EXPLAIN service-range record (Wave 4 evidence)

Queue SQL (review.py:88 default `status IN ('open','claimed')` + :118 ORDER BY
`priority, created_at, id` + :104 keyset tuple) - the index's key + predicate match exactly.
Shapes recorded on the disposable PG (3200 synthetic queue rows; WAVE_LOG):

| Query shape | Relation to the partial predicate | Observed plan |
| --- | --- | --- |
| (a) default queue (status IN ('open','claimed') + ORDER BY index key) | inside - the target | **Index Only Scan using ix_app_review_items_active_queue** |
| (b) explicit `status = 'resolved'` (review.py:83-85) | outside ('resolved' ∉ predicate) | Seq Scan (by design) |
| (c) `claimed_by = :u` stacked on the default status filter (review.py:89-95) | INSIDE - the default filter implies the predicate | Index Scan on the partial index + filter (usable) |
| (d) admin counts: `status='open'` (admin.py:2716) / `status IN ('open','in_review')` (admin.py:3320) | 'open' implies the predicate; the in_review variant does not | planner-economics-dependent (Seq Scan at small scale; counts stay cheap either way) |

The earlier WAVE_LOG/iteration-1 wording that called shape (c) "outside the predicate" was
wrong (corrected in WAVE_LOG); the index serves the queue's default and claimed_by shapes -
its design target - and (b)/(d-in_review) are deliberately outside.
