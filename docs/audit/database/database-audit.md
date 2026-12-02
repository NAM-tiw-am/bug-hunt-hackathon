# Database and Data Integrity Audit

Scope: `backend/migrations/` (19 SQL files), `backend/app/db.py`, `backend/app/models_app.py` / `models_gt.py`, `backend/seed.py`, router data-access patterns (`backend/app/routers/*.py`, `backend/app/tenancy.py`), `docs/DATA_MODEL.md`.
Date: 2026-12-01. READ-ONLY audit; no database was modified.

## 1. Schema overview

Three schemas, applied by `scripts/migrate.sh` as `pgadmin`, tracked in `app.schema_migrations (filename PRIMARY KEY, applied_at)`:

- **app** (participant/admin domain, ~49 tables after migration 0019): identity (`tenants`, `users`, `sessions`, `refresh_tokens`, `acceptances`), event/stages (`events`, `stages`, `stage_transitions`, `time_adjustments`, `event_config_revisions`, `rules_documents`, `readiness_items`), challenge content (`challenge_versions`, `challenge_files`, `challenge_file_lines`, `assignments`, `drafts`), submissions and evaluation (`submissions` + 0009/0018 additive columns, `review_items`, `reviews`, `disputes`, `submission_flag_results`, `submission_scores`, `runner_evaluations`, `submission_artifacts`), scoring (`award_claims`, `score_ledger_entries`, `leaderboard_snapshots`), four-level flow (`participant_pointers`, `participant_progress`, `level_drafts`, `repo_options`, `team_repo_choices`), workspace (0017: `workspace_state`, `workspace_revisions`, `workspace_receipts`, `workspace_snapshots`), execution control plane (0019: `execution_workers`, `execution_worker_capabilities`, `toolchain_profiles`, `execution_sessions`, `challenge_commands`, `execution_jobs`, `execution_leases`, `execution_results`, `execution_job_events`, `execution_provenance`, `execution_output_index`, `artifact_objects`, `artifact_manifests`, `artifact_materializations`, `judging_passes`, `judging_verdicts`, `execution_capacity_state`, `advisory_provider_registry`, `advisory_jobs`, `advisory_budget`), machinery (`jobs`, `outbox_events`, `feature_flags`), malpractice (0015: `incidents`, `incident_events`, `incident_notes`, `warnings`), and misc (`announcements`, `exports`).
- **gt** (ground truth, restricted to `gt_admin`): `gt_bugs`, `gt_flags`, `gt_revisions`, `gt_aliases`, `gt_locations`, `gt_test_cases`.
- **audit** (append-only hash-chained log): `audit.entries` with `prev_hash`/`hash` and `(event_scope, seq)` indexing.

Two engines model the trust boundary (`backend/app/db.py:1-49`): `app_engine` (role `app_api`, no `gt` permission) and `gt_engine` (role `gt_admin`, evaluator paths only). UUIDv7 IDs; `db_now()` reads `clock_timestamp()` so all time decisions use the DB clock, never the host clock (TIM-01/02).

ORM mirrors exist in `models_app.py` (38 classes) / `models_gt.py` (7 classes) but handlers mostly use raw SQL via `sqlalchemy.text` — the SQL files are the source of truth (DATA_MODEL.md §1).

## 2. Integrity assessment

### Constraints, FKs, indexes — strengths
- **FK coverage is good on core tables**: `submissions` carries FKs to tenant/event/stage/challenge_version/team/author (0001_init.sql); `score_ledger_entries` FKs include the self-FK `reverses_entry_id`; `award_claims` has `UNIQUE (stage_id, team_id, award_unit_id)` (0001) — the exactly-once scoring guarantee (DAT-01).
- **DB-level invariants added where app checks raced**: `ux_stages_event_kind_ordinal` (0004, guards against app-side MAX+1 duplicates with a pre-flight duplicate check that refuses to hide bad data); partial unique `uq_ledger_award_unit ON (submission_id, award_unit_id, component) WHERE kind='award'` (0005_ledger_award_unique.sql) — the DB arbitrates the check-then-insert race.
- **Append-only enforcement via triggers** — `score_ledger_entries` (0002), `workspace_revisions`/`workspace_receipts`/`workspace_snapshots` (0017), `artifact_materializations` (0019). This is defense in depth against a rogue UPDATE/DELETE code path.
- **CHECK constraints used consistently** on enum-ish columns: level ranges (`level_no BETWEEN 1 AND 4`), status machines (jobs, leases, sessions, incidents), `ck_workspace_revision_ge_snapshot` (boundary never above convergence point), `gt_bugs_level_range` (0010).
- **Lease/job uniqueness done right**: `uq_execution_leases_one_active ... WHERE state='active'` (one live lease per job), `uq_execution_jobs_pass (submission_id, pass_label)` for two-pass judging, `uq_submissions_workspace_final ON (workspace_id) WHERE workspace_id IS NOT NULL` (one final submission per workspace).

### Integrity weaknesses found
1. **`app.users.email` uniqueness is index-only and cross-tenant-global**: `CREATE UNIQUE INDEX ix_app_users_email ON app.users (email)` (0001_init.sql, index block) — unique on the whole column, not `(tenant_id, email)`. With the documented multi-tenant model this blocks two tenants from having the same email, and DATA_MODEL.md does not call out the tenant dimension. Login flows that look up by bare email then compare tenant should be re-verified.
2. **`gt.gt_revisions` has no FK to `gt.gt_bugs`/challenge versions and no `(challenge_version_id, revision_no)` unique** (0001_init.sql, gt schema block). Revision ordering is unenforced.
3. **`audit.entries` has no FK on `actor_id`/`entity_id`** (by design — JSONB-ish flexibility), so referential integrity of the chain relies on application discipline; hash-chain serialization is handled with a transaction-scoped advisory lock (audit.py, REM-017).
4. **Several FK columns are nullable where a NULL silently weakens lineage**: `award_claims.submission_id` is NOT NULL, but `score_ledger_entries.submission_id`/`actor_id`/`award_unit_id` are nullable (correct for penalties/adjustments, but means ledger rows can exist without a submission lineage); `submissions.team_id` nullable is intentional (solo participants).
5. **`execution_jobs.team_id`, `execution_jobs.worker_id`, `execution_leases.worker_id` and `execution_results.lease_id` have no FK** (0019). Worker ids are TEXT into `execution_workers`, unenforced.
6. **Missing index for the reviewer claim path**: `review_items` has only `ix_app_review_items_submission_id` (0001); `claim` queries filter on `status`/`claimed_by` but there is no status index — an unclaimed-queue scan grows with total rows.
7. **No `ON DELETE` behaviors are declared on app.* FKs** (all default NO ACTION, appropriate for an append-only audit domain; deletion is expected to be prevented rather than cascaded — `seed.py --reset` must TRUNCATE in dependency order for exactly this reason).

## 3. Transaction handling in routers

- **Uniform pattern**: every router opens `with app_session() as s:` (db.py:57-65) — commit on success, rollback + raise on exception, close always. `app_session` is the only write path; no router creates its own engine/session. The context manager is the transactional unit, so multi-statement operations (validate → lock → insert → ledger append) are atomic.
- **Pessimistic row locking is used correctly and consistently**: `SELECT ... FOR UPDATE` on the stage row before submission acceptance (submissions.py:172, levels.py:1210), on `review_items`+stage when claiming/deciding (review.py:150, :292 — "REM-012: every other decision terminalizes the item atomically in this FOR UPDATE txn"), on drafts/level_drafts version rows for optimistic autosave (submissions.py:605, levels.py:552), on `participant_pointers` via `flow.get_pointer_for_update` (levels.py:1170-1174).
- **Single acceptance clock**: `received_at` is set from one `db_now()` read inside the same transaction as the FOR UPDATE, per ADR-012 and 0018's documented lock order (stage row before workspace row, one `clock_timestamp()` read).
- **Idempotency at the DB layer**: `UNIQUE (author_id, idempotency_key)` on submissions; `ON CONFLICT ... DO NOTHING` + subsequent select for award dedupe (scoring.py:73-78); jobs claim via lease columns.
- **Audit chain serialization**: `audit_write` reads the previous hash and inserts inside one transaction guarded by an advisory lock on the event scope (audit.py:53-65), preventing forked chains under concurrency.
- **Weakness**: the routers hold no explicit isolation level (default READ COMMITTED); correctness relies on the FOR UPDATE discipline above plus unique constraints. This is acceptable, but any new write path that forgets the lock is unprotected by isolation alone.

## 4. Data-ownership / cross-tenant checks

- `backend/app/tenancy.py` (REM-001) centralizes the boundary: identity is always server-derived from the signed token (`Principal.tenant_id`), and every event/stage/team/challenge/submission lookup goes through `require_*_in_tenant` helpers that add `WHERE tenant_id = :tid` and return a non-enumerating 404 for missing or foreign rows. `require_tenant` fails closed on a null tenant.
- Spot-checks confirm actual usage: `require_submission_in_tenant` before ownership checks (submissions.py:493-529), `require_stage_in_tenant` before leaderboard reads (leaderboard.py:53-54), `require_event_in_tenant` for announcements (announcements.py:43), `require_team_in_tenant` + `require_event_in_tenant` around every levels workspace action (levels.py:697-971, 1573-1574), review claim/decision queries carry `sub.tenant_id = CAST(:tid AS uuid)` inline (review.py:150, 220, 301).
- **Ownership beyond tenant**: participant paths also verify the caller's team membership (`SELECT tm.team_id, t.event_id, e.tenant_id ... FROM app.team_members` before submission insert, submissions.py:148) and artifact ownership (`owner_id = CAST(:u AS uuid)`, levels.py:1261). IDs are UUIDv7 and explicitly never treated as access control.
- **Remaining exposure (documented, not fixed)**: `db.py` keeps the `gt_engine` credential in the API process; REM-002 warns that participant-facing routers must not import `gt_session`, with a test asserting `app_api` cannot read `gt`. This is a process-level separation, not a hard boundary — flagged as a known limitation.

## 5. Seed data legitimacy

- `backend/seed.py` is **explicitly dev/test-only**: docstring lines 1-22 ("DEV/TEST PROFILES ONLY", "Never run against a live deployment: known credentials are dev-only"), shared dev password `_DEV_PASSWORD = "Dev-only!Passw0rd!"` with a single cached Argon2 hash (performance rationale documented, lines 62-76).
- Content is deterministic demo data exercising every role/state: 1 tenant (`sdc-vitb`), 5 staff + 9 participants in 2 teams, the "Fall Back" event with preset config, 4 level stages with **explicitly synthetic** dev windows ("These are NOT event times; the production schedule is an organizer configuration task", seed.py:289-290), challenge content ingested from the real trees via PARTICIPANT_FILES.json validation (path-escape and restricted-file checks raise SystemExit, lines 87-98), ground truth from organizer manifests.
- `--reset` deletes in FK-safe order and uses TRUNCATE where row-level triggers reject DELETE (score ledger, workspace revisions/receipts, execution tables) — see seed.py:384-461. Note the reset does not clear `app.feature_flags` (deliberate: migration 0014 documents that the flag overlay persists across seed resets) and does not clear `audit.entries` (the hash chain is append-only by design).
- No production guard beyond the docstring warning: there is no environment check that refuses to run against a non-dev DATABASE_URL. A one-line env assert would make the "never run against a live deployment" promise mechanical.
- Seed writes go through the same `app_session`/`gt_session` transaction helpers; GT seeding stays on the gt engine, preserving the isolation boundary.

## 6. DB robustness work (single task, whole scope)

One consolidated task covering every database-robustness item raised across this
DB audit, the load-readiness review
(`docs/audit/architecture/performance-and-optimization.md`), and `TODO.md`. Treat
it as a single unit of work: land it as its own tracked task (with its own commit
series and tests), not as scattered one-line fixes. Each sub-item names its
source so the evidence is traceable; revalidate line numbers against the current
tree before starting.

> **Adjudication at the merged HEAD (2026-12-02).** This section records
upstream's plan at `32cc1bc`, not open work at HEAD. DB-1 (AUD-016), DB-2
(AUD-015), DB-3 (AUD-020), DB-6 (AUD-027) and DB-7 (AUD-024) are verified
fixed; DB-5 maps to AUD-039 and DB-8 to AUD-013. DB-4's email-uniqueness and
`event_id` parts map to AUD-026 and AUD-040; only its FK/unique/index
remainder is open in root `TODO.md` §4. Checked items below are the upstream
record, not tasks to reland.

- [x] **DB-1. Connection/session timeouts (F-D-03).** Add `statement_timeout`,
  `lock_timeout`, and `idle_in_transaction_session_timeout` per engine in
  `backend/app/db.py` (the upstream baseline set only `connect_timeout`). Decide which routes
  legitimately run long (worker execution attempts run outside transactions, so a
  global timeout is safe). Source: performance-and-optimization.md §3.
- [x] **DB-2. Shrink the auto-submit lock scope (F-D-02).** In
  `backend/app/auto_submit.py::_auto_submit_one`, compute the draft read, whole-repo
  diff, and artifact staging *before* taking the stage row `FOR UPDATE`, reducing
  the critical section to read-check-insert. Source: performance-and-optimization.md §2.
- [x] **DB-3. Queue terminal-state correctness.** Make `requeue_expired_leases`
  (`backend/app/jobs.py`) honor `attempts`/`max_attempts` so a lease-expiry loop
  reaches `dead`; fix the participant "evaluating" vs organizer "blocked" mismatch
  for dead jobs. Source: performance-and-optimization.md §5; closure AUD-020.
- [ ] **DB-4. Constraint and index hardening (open remainder only).**
  Tenant-scope `app.users.email`
  uniqueness; add FK + `(challenge_version_id, revision_no)` unique to
  `gt.gt_revisions`; add missing FKs on the 0019 execution plane
  (`execution_jobs.team_id`/`worker_id`, `execution_leases.worker_id`,
  `execution_results.lease_id`); add a status index on `review_items`; add
  `event_id` to the migration-0003 uniqueness keys (level_drafts,
  participant_progress, participant_pointers) via a forward migration.
  Source: database-audit.md §2; open remainder in TODO.md §4, plus AUD-026 and AUD-040.
- [x] **DB-5. Seed/reset and grant safety (F-D-06/07).** Add a production guard
  that refuses to run `seed.py` against a non-dev `DATABASE_URL`; guard
  `seed.py --reset` TRUNCATE behind an explicit flag; tighten the `app_api`
  `GRANT ALL` (including TRUNCATE) so it does not persist across migrations; move
  ledger protection beyond trigger-only; provide a privileged reset path for
  append-only `audit.entries` (or a fresh test DB per session).
  Source: database-audit.md §5; AUD-039 and AUD-011. Landed 2026-12-02: grants narrowed in
  `scripts/dev_db.sh` + `scripts/ci_bootstrap_db.sh` and normalized post-migration by 0024,
  0023 statement-level TRUNCATE guard, `DATABASE_URL_ADMIN` privileged reset path, guards
  strengthened and tested in `tests/test_seed_reset_safety.py`.
- [x] **DB-6. Migration robustness (F-D-08).** Run each migration file in a single
  transaction under an advisory lock and make 0001 re-runnable (verify current
  state first; closure AUD-027 records the landed advisory-lock transaction).
- [x] **DB-7. Upload read-before-size-check.** Upstream flagged the unbounded
  `await file.read()` before the cap in the admin upload route; the body now
  streams under the cap before buffering (AUD-024).
  Source: performance-and-optimization.md §6.
- [x] **DB-8. Per-family key re-key path (F-A-02).** Add a re-key path so the five
  token/hash families are not all bound to a single `jwt_secret`.
  Source: AUD-013 in TODO.md §4.

Exit criteria for the remaining work: the DB-4 FK/unique/index remainder lands
with constraint/concurrency regression tests and `cd backend && pytest` green.
The checked sub-items above are already resolved or mapped and must not be
reopened without new evidence.

## 7. Assessment summary

The schema is unusually disciplined for its size: unique constraints arbitrate the real races (award dedupe, stage ordinals, one-active-lease, one-final-submission), triggers make append-only tables actually append-only, and the transaction pattern (context manager + FOR UPDATE + DB clock + advisory-locked audit chain) is applied uniformly across routers. The main integrity risks are the ones that rely on convention rather than constraints: cross-tenant-global email uniqueness, missing FKs/uniques in `gt_revisions` and parts of the 0019 execution plane, no status index on `review_items`, and the gt credential living in the API process (REM-002). None of these are exploitable today given current code paths; all are cheap to harden.
