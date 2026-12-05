# REM-002 / AUD-038 — DB Role Matrix — FINAL (Wave 3, 2026-12-05)

**Status: FINAL.** This matrix matches the shipped grant SQL byte-for-byte. Source of truth for grants = `scripts/dev_db.sh` + `scripts/ci_bootstrap_db.sh` (the two Wave-3 grant blocks are byte-identical; roles are bootstrap-level, never in migrations). `backend/tests/test_db_role_grants.py` asserts every cell of this matrix against a real PostgreSQL (CI service containers); `backend/tests/test_gt_isolation.py` and `backend/tests/test_seed_reset_safety.py` cover the app_api/gt denials and the legacy-role invariants. Any change to a grant is a change to THIS document plus both scripts plus the tests, in the same PR.

Roles are created by both bootstrap scripts; passwords are synced from `ADMIN_API_PASSWORD`, `EVALUATOR_APP_PASSWORD`, `GT_READER_PASSWORD`, `GT_AUTHOR_PASSWORD` (defaults `*_dev`) in BOTH scripts, while `APP_API_PASSWORD`/`GT_ADMIN_PASSWORD`/`SCHEDULER_PASSWORD` are honored only by `scripts/ci_bootstrap_db.sh` (the dev cluster's `dev_db.sh` creates those three legacy roles with hardcoded `*_dev` constants). The bootstrap order is: schemas + roles → `scripts/migrate.sh` (idempotent) → grant block, so the per-table grants apply to the tables the migrations actually create on a fresh database.

## Runtime role map

| Role | Used by | app schema | gt schema | audit schema | Key denials |
|---|---|---|---|---|---|
| `app_api` (unchanged) | Participant API | USAGE; SELECT/INSERT/UPDATE/DELETE all tables; USAGE/SELECT/UPDATE sequences | none | USAGE; INSERT, SELECT; seq USAGE/SELECT | any gt privilege; TRUNCATE/REFERENCES/TRIGGER (F-D-06/07) |
| `admin_api` (W3) | Staff API (app side) | USAGE; SELECT/INSERT/UPDATE/DELETE all tables; USAGE/SELECT/UPDATE sequences (exact mirror of `app_api`'s table map, asserted by test) | **none** (staff reaches gt only via its separate `gt_author` session) | USAGE; INSERT, SELECT; seq USAGE/SELECT | any gt privilege; CREATE anywhere |
| `evaluator_app` (W3) | Evaluator worker (app side) | USAGE; **SELECT all tables**; INSERT/UPDATE/DELETE exactly the traced write set below; seq USAGE/SELECT | **none** | USAGE; INSERT, SELECT; seq USAGE/SELECT | any gt privilege; UPDATE app.users (canary); DELETE/UPDATE outside the write set; TRUNCATE/CREATE |
| `gt_reader` (W3) | Evaluator worker (GT side) | none | USAGE; **SELECT only** on `gt_bugs`, `gt_aliases`, `gt_locations`, `gt_flags` | none | gt writes/TRUNCATE/CREATE; `gt_test_cases`; `gt_revisions`; any app or audit access; **no default privileges** (future gt tables are NOT auto-granted) |
| `gt_author` (W3) | Staff GT authoring + seed GT writes | none | USAGE; SELECT/INSERT/UPDATE on `gt_bugs`, `gt_locations`, `gt_aliases`, `gt_flags`, `gt_revisions` | USAGE; INSERT, SELECT; seq USAGE/SELECT (GT handlers `audit_write` on the GT session, audit.py) | DELETE/TRUNCATE/CREATE; `gt_test_cases`; any app access |
| `gt_admin` (legacy, FROZEN) | nobody after Wave 3 cutover (kept for rollback until W5) | USAGE + CREATE; ALL tables & sequences (over-privileged — this is what W3 removes) | USAGE + CREATE; SELECT/INSERT/UPDATE/DELETE | INSERT, SELECT | revoked in Wave 5 after owner sign-off + rotation |
| `scheduler` (legacy, FROZEN) | nobody (dormant) | USAGE; ALL tables & sequences | none | — | revoked in Wave 5 |

`search_path` per role (unqualified-name safety, mirroring the `gt_admin = app, gt` convention): `admin_api`/`evaluator_app` = `app`; `gt_reader` = `gt`; `gt_author` = `gt, audit`. Asserted by `test_role_search_path_configuration`.

## evaluator_app write set (derived from the shipped SQL, spec §4.6 "derived, not invented")

Traced from every SQL statement reachable in the worker process: the job handlers (`evaluator.py`, `evaluator_level.py`, `scoring.py`), the durable queue (`jobs.py`), the outbox dispatcher, and the FULL leader cycle (`worker.py` auto-submit scan → `auto_submit.py` + `flow.py`, fenced workspace submits → `workspace_submissions.py`, artifact materialization/lifecycle/git backfill → `artifacts.py` + `artifact_lifecycle.py`, execution dispatch → `execution/control.py` + `practice.py` + `judging.py`, advisory scan → `execution/advisory.py`).

**INSERT + UPDATE (mutable worker state, 12):**
`submissions, review_items, submission_scores, jobs, outbox_events, participant_pointers, participant_progress, artifact_manifests, execution_jobs, execution_leases, execution_capacity_state, submission_artifacts` (the L3/L4 auto-submit leader path INSERTs submission_artifacts — worker.py:156 → auto_submit.py:157 → level_submissions.py `stage_computed_diff`; the module was `level_domain.py` before the #71/#67 merge unified the two identical extractions)

**INSERT only (append-only, 12):**
`score_ledger_entries, award_claims, submission_flag_results, leaderboard_snapshots, artifact_objects, artifact_materializations, execution_results, execution_provenance, execution_job_events, execution_output_index, judging_passes, judging_verdicts`

**UPDATE only (no worker INSERT path; `stages`/`teams` need UPDATE for the `SELECT … FOR UPDATE` row locks in the flag/claim paths; `execution_sessions` is row-locked + UPDATEd by `destroy_sessions_for_workspace` in the leader cycle — execution/practice.py:225/234 — while its INSERT stays denied because sessions are admitted via the HTTP route only, 7):**
`workspace_state, stages, teams, advisory_jobs, advisory_budget, execution_sessions`

**DELETE only (exactly one traced statement — the REM-011 award-claim release on review rejection, evaluator.py):**
`award_claims`

**Deliberately NOT granted** (organizer/participant-side writes reachable only through other identities): `challenge_commands`, `toolchain_profiles`, `execution_workers`, `advisory_provider_registry` (currently written by NO active path — `execution/advisory.py::register_provider` has no callers today; any future staff route runs as `admin_api` and needs an explicit grant review); `workspace_snapshots`, `workspace_revisions`, `workspace_receipts`, `drafts`, `level_drafts`, `users`, … (participant routes via `app_api`); every `gt.*` table.

A migration that adds a write-set table must extend the explicit INSERT/UPDATE list in BOTH bootstrap scripts (plus this file and `test_db_role_grants.py`) — the default privileges only carry SELECT forward.

## SQL semantics

- Every writing role (`admin_api`, `evaluator_app`, `gt_author`, existing `app_api`) gets **INSERT + SELECT** on `audit.entries` and **USAGE + SELECT** on `audit.entries_seq`: `audit_write` reads the previous chain hash before inserting and draws `seq` via `nextval` (audit.py). No role gets UPDATE/DELETE on audit (append-only chain; the privileged seed reset clears it on the owner connection).
- `evaluator_app` never holds UPDATE on any app sequence (the worker never `setval`s); USAGE/SELECT is the ceiling.
- Default privileges (granted by the migration owner, pgadmin) mirror the explicit grants for future objects: `admin_api` app S/I/U/D + seq U/S/U; `evaluator_app` app SELECT + seq U/S; all three writers audit I/S + seq U/S. **`gt_reader` AND `gt_author` get NO default privileges in the gt schema** — a schema-wide default would have auto-exposed `gt_test_cases` to the evaluator when that table was added, and would let the authoring surface silently expand; both allowlists are extended explicitly instead. The scripts also carry an explicit `ALTER DEFAULT PRIVILEGES IN SCHEMA gt REVOKE ALL ON TABLES FROM gt_author` so kept dev volumes that ran the earlier script version lose the stale ACL.
- No new role holds CREATE in any schema, and none can TRUNCATE anything (F-D-06/07: TRUNCATE bypasses the append-only row triggers).
- `gt_reader`/`gt_author` cannot see `gt_test_cases`; `gt_author` alone can write `gt_revisions` (seed's revision rows); the evaluator can never read either.

## Process ↔ identity map (post-Wave 3)

| Process | app DSN (env) | gt DSN (env) | Notes |
|---|---|---|---|
| Participant API (`app.participant_app`) | `DATABASE_URL_APP` → `app_api` | — (forbidden by startup) | unchanged |
| Staff API (`app.staff_app`) | `DATABASE_URL_APP` → `admin_api` (Wave 4 wiring) | `DATABASE_URL_GT` → `gt_author` | two sessions, explicit two-phase boundary |
| Evaluator worker (`backend/evaluator_worker.py`) | `DATABASE_URL_APP` → `evaluator_app` (bound via `db.init_app_engine`) | `DATABASE_URL_GT` → `gt_reader` | real entrypoint since W3; fails fast without either DSN |
| Legacy combined worker (`backend/worker.py`) | `DATABASE_URL_APP` → `evaluator_app` (REM-002 review M-6: pinned + rebound via `db.init_app_engine`, identical contract to the real entrypoint — a staff-env `python worker.py` refuses at boot instead of running the loop as `admin_api`) | `DATABASE_URL_GT` → `gt_reader` (PR final R3: identity-pinned, refuses any other role and `?user=` overrides) | legacy rollback entrypoint — wired into NO manifest since Wave 4 (D-004); `main()` is kept only until the legacy-role revocation sign-off, then deleted |
| Seed (operator only, spec §5.5) | app DSN (`app_api`/explicit) | derived `gt_author` (env-overridable) | `--reset` cleanup (app TRUNCATEs + gt DELETEs + audit re-provisioning) runs on the `DATABASE_URL_ADMIN` owner connection |

## Retirement (Wave 5, after owner sign-off)

`gt_admin` and `scheduler` stay created-and-granted (frozen) through Wave 4 for rollback safety; Wave 5 revokes their grants, rotates credentials, and drops them. Until then their probes stay green in `test_gt_isolation.py` (`gt_admin`) and `test_seed_reset_safety.py` (`gt_admin` TRUNCATE-grant invariant).
