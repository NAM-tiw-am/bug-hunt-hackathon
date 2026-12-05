# ARCHIT_STATUS.md - Archit's migration-0003 event-ID uniqueness work (Wave 0/1 discovery record)

Discovery run by the DB-4 orchestrator on 2026-12-03 via `gh` CLI against the fork
(`devansh1012007/bug-hunt-hackathon`) and its upstream parent
(`architgore050/bug-hunt-hackathon`). This is the evidence base for the ownership
preservation rule; nothing here was modified by DB-4.

## Remote evidence

| Fact | Value |
| --- | --- |
| Archit branch | `fix/migration-0003-event-id-uniqueness` on `architgore050/bug-hunt-hackathon` |
| PR | **#93 (upstream repo) - OPEN**, `Event-scope the migration-0003 flow uniqueness keys (0025, DB-4 slice)` |
| Author | `architgore050` |
| Base | upstream `main` |
| Head SHA | `281b8a6117` (merge of upstream main back into the branch) |
| Created / updated | 2026-12-02T13:41:55Z / 2026-12-02T15:35:04Z |
| Reviews | none recorded yet on PR #93 |
| Mergeable | UNKNOWN at fetch time |
| TODO attribution | `TODO.md` §6 line 103: migration-0003 `event_id` uniqueness refactor "…remain open with a documented plan. …(being worked on by Archit)" - PRESERVED |

## PR #93 changed files (as fetched)

```
.github/workflows/ci.yml +1 -0
TODO.md +6 -2
backend/app/routers/levels.py +5 -1
backend/migrations/0025_event_scoped_flow_uniqueness.sql +99 -0
backend/tests/test_flow_uniqueness_event_scope.py +300 -0
docs/DATA_MODEL.md +9 -4
```

Commit series (head → older): `281b8a6` merge main; `0c329de` add tests to CI shard;
`f63c9f7` ruff fixes to tests; `011b01` reword migration header; `aba6b61` sync docs;
`5717452` regression tests; `b1c641a` point draft upsert at event-scoped key;
`4038278` add migration 0025.

## The migration contract (read from the fetched branch, not re-authored here)

`backend/migrations/0025_event_scoped_flow_uniqueness.sql` on his branch:

- Purpose: replace migration-0003 per-user keys with event-scoped keys:
  - `participant_pointers`: drop `participant_pointers_user_id_key` → add `UNIQUE (event_id, user_id)` named `ux_participant_pointers_event_user`
  - `participant_progress`: drop `participant_progress_user_id_level_no_key` → add `UNIQUE (event_id, user_id, level_no)` named `ux_participant_progress_event_user_level`
  - `level_drafts`: drop `level_drafts_author_id_level_no_key` → add `UNIQUE (event_id, author_id, level_no)` named `ux_level_drafts_event_author_level`
- Duplicate pre-check (0004/0005 convention) raising on pre-existing duplicates before any DDL.
- All DDL idempotent (`IF EXISTS` / `pg_constraint` guards / `IF NOT EXISTS`).
- Adds replacement index `ix_app_participant_pointers_user_id` because dropping `UNIQUE (user_id)` removed the only user_id index on pointers (his PR text: keeps `flow.get_pointer` + `FOR UPDATE` lock paths index-supported). `participant_progress`/`level_drafts` keep their 0003 indexes.
- Forward-only; 0003 is not edited; single transaction under the `migrate.sh` wrapper.

His only app-code change: `levels.py` draft upsert `ON CONFLICT (author_id, level_no)` → `ON CONFLICT (event_id, author_id, level_no)` (the INSERT already carried `event_id` from the member context).

His tests: `backend/tests/test_flow_uniqueness_event_scope.py` (300 lines; wired into the flow-and-workers CI shard).

## Integration contract for the Devansh-owned remainder (Wave 1 material, from this evidence)

1. The migration DDL and its filename/numbering on his branch are **his**; DB-4 never
   duplicates, renames or reauthors it. If the fork syncs upstream main before his merge,
   the fork will carry TWO `0025_*` files (fork's `0025_level_ticket_results.sql` from
   fork PR #67 + his `0025_event_scoped_flow_uniqueness.sql`): distinct filenames, same
   intentional numbering-collision convention as the existing duplicate `0005_*`; verify
   `scripts/migrate.sh` ordering tolerates it (it does for 0005).
2. Devansh-owned query integration targets the **new constraint names/columns** above:
   every `flow.py` / `levels.py` / `auto_submit.py` / seed path that addresses these rows
   must key by `(event_id, user_id[, level_no])`, including `ON CONFLICT` targets and
   `FOR UPDATE` lock predicates.
3. `levels.py` already carries his conflict-target fix; DB-4's further `levels.py` edits
   must build on it, not revert it. DB-4 branch does not yet include his commit (it lives
   on his open PR); when integrating locally for testing, merge his branch into a
   throwaway integration branch only - never push that as the DB-4 PR head.
4. Deploy order: his migration must land before/with any code that assumes the new keys;
   DB-4's query changes are written so they compile against current main but fully
   activate with the new keys (see PLAN.md for the exact ordering strategy).
5. TODO §6 line 103 attribution "(being worked on by Archit)" stays in every TODO edit
   and in the implementation PR description until the owner or Archit changes it.

## Status of the ownership check

Current-source check confirms the TODO §6 note is accurate and live: Archit has an open
PR with the migration. No reassignment is needed; no evidence of a second competing
migration exists anywhere on the fork or upstream (checked branch lists + PR lists +
migration-path commit history on both repos). DB-4 proceeds on the assumption his PR
lands as-is; if it changes materially, re-verify this file before Wave 5 integration.
