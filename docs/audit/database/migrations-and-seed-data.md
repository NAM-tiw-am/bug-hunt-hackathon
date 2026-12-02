# Migrations and Seed Data Audit

Round: 2026-12-01, against `origin/main` @ `2d0da04`. Companion to `database-audit.md` and `data-model-and-relationships.md` (same round); the migration chain was read statement-by-statement from `backend/migrations/0001-0019` and the runner from `scripts/migrate.sh`.

## Migration chain (0001 → 0019, no 0016)

| File | Effect | Transactional | Idempotent re-run |
| --- | --- | --- | --- |
| 0001_init.sql | app/gt/audit schemas, ~30 core tables, roles grants | no | mostly (`IF NOT EXISTS` everywhere) |
| 0002_score_ledger_immutable.sql | trigger-based append-only ledger | no | **no** — `CREATE TRIGGER` without drop-guard fails on re-run |
| 0003_four_level_flow.sql | level pointer/stage-kind machinery | no | yes |
| 0004_stage_ordinal_unique.sql | ordinal unique + duplicate guard | no | guarded pre-flight |
| 0005_ground_truth_flag_keys.sql | GT flag keys (filename-tracked) | no | yes |
| 0005_ledger_award_unique.sql | award unique (filename-tracked) | no | guarded |
| 0006_remove_legacy_account_tokens.sql | DROP invites/password_resets | **yes** | yes (`DROP TABLE IF EXISTS`) |
| 0007_remove_account_status.sql | revokes sessions, NULLs hashes, drops users.status | **yes** | partially (row mutations) |
| 0008_drop_team_status.sql | drops teams.status | **yes** | yes |
| 0009_scoring_pipeline.sql | scoring jobs/evaluator tables | no | yes |
| 0010_gt_bug_level.sql | GT bug/level tables | no | yes |
| 0011_stage_results_publication.sql | `stages.results_published_at` marker | **yes** | yes |
| 0012_jobs_lease_owner.sql | `jobs.lease_owner` (REM-021/070) | no | yes |
| 0013_artifact_status_check.sql | widen artifact status CHECK (drop+recreate) | no | yes |
| 0014_feature_flags.sql | `app.feature_flags` overlay | no | yes |
| 0015_scoring_audit.sql | scoring audit tables | no | yes |
| 0017_workspace.sql | workspace/draft/revision/receipt tables | no | yes |
| 0018_level_ordinal.sql | level ordinal constraint | no | yes |
| 0019_execution.sql | execution_jobs/leases/results | no | mostly |

Numbering notes:
- The two `0005_*` files are **intentional**: `migrate.sh` records the full filename in `app.schema_migrations` and skips by exact filename, so both apply in lexicographic order. Documented at `docs/DATA_MODEL.md:11` and `docs/BEYOND_SPEC.md:157-166`.
- The 0016 slot is deliberately empty (v3.6 files renumbered after PR #64's migrations landed). Stale in-code comments still refer to a "migration 0016" that does not exist: `backend/app/workspace_submissions.py:26`, `backend/seed.py:408`. Cosmetic, but misleading.

## Runner behavior and risks (`scripts/migrate.sh`)

1. **Per-statement, not per-file, transactions.** Only 0006/0007/0008/0011 wrap `BEGIN/COMMIT`; the rest run via `psql -v ON_ERROR_STOP=1 -q -f` statement-by-statement. A mid-file failure leaves partial objects applied but the filename **not** recorded, so the next run re-applies the whole file. The consistent `IF NOT EXISTS` idiom mostly saves it — except `0002_score_ledger_immutable.sql`'s `CREATE TRIGGER` (no drop-guard), which would fail against a half-applied 0002.
2. **Self-bootstrapping** (F-C-26 fix): creates app/gt/audit schemas and `app.schema_migrations` if absent, runs as `PGUSER=pgadmin` (DB owner; runtime roles never migrate).
3. Matches CI exactly (`ci_bootstrap_db.sh` performs the same steps against the service container).

## Destructive steps (guarded, not lost)

- `0006`: `DROP TABLE IF EXISTS app.invites, app.password_resets` — legacy invite/reset tables removed.
- `0007`: mutates live rows (revoke sessions/refresh tokens, NULL password hashes, DELETE team_members) then `DROP COLUMN` `users.status` — the most invasive migration; documented in `docs/DEPLOYMENT_RUNBOOK.md` with the "do not run the old app against the new schema" warning (every authenticated request reads `users.status`).
- `0008`: `DROP COLUMN IF EXISTS teams.status` (REM follow-up).
- `0013`: drop-and-recreate of the `submission_artifacts.status` CHECK.

All are appropriate for a pre-event one-shot platform; none performs data deletion beyond contract removal.

## Documentation drift

`docs/DATA_MODEL.md` migration chain (0001–0019, no 0016) was verified line-by-line against the directory: **no drift** in the chain description. The only drift is the stale "0016" comments in code noted above.

## Seed data (`backend/seed.py`)

- **Profile**: dev/test only, clearly marked — docstring lines 1–22 ("DEV/TEST PROFILES ONLY... Never run against a live deployment: known credentials are dev-only"); shared password `Dev-only!Passw0rd!` (line 63); synthetic stage windows labeled "NOT event times" (lines 289–290).
- **--reset**: truncates in FK-safe order, using `TRUNCATE` where append-only triggers reject `DELETE` (score ledger, workspace revisions/receipts, execution tables; lines 384–461). Deliberately does **not** clear `feature_flags` (0014). (Updated 2026-12-02, DB-5: the reset now also clears the append-only `audit.entries` and restarts `entries_seq`, on the privileged `DATABASE_URL_ADMIN` connection rather than the runtime roles; the TRUNCATEs no longer run as `app_api`.)
- **Legitimacy verdict**: seed is legitimate development scaffolding (staff/organizer/reviewer accounts, two Marina challenge versions, GT manifest from `organizer/gt-manifest.json`, synthetic teams). It is **not** fake production data — nothing presents seeded rows as real event results.
- **Gap (closed 2026-12-02, DB-5)**: the mechanical guard exists — `ENVIRONMENT=production` is a hard stop for seed/reset, non-dev-looking `DATABASE_URL` names are refused (`ALLOW_DEV_SEED=1` / `ALLOW_DEV_RESET=1` overrides), and the reset's TRUNCATEs run on the privileged owner connection. Regression-tested in `tests/test_seed_reset_safety.py` (was REG-DB-05).

## Priority takeaways

1. P2 — wrap each migration file in `BEGIN/COMMIT` (or run via a single `psql` transaction) so a partial apply cannot silently re-run; 0002's trigger needs a drop-guard regardless.
2. P3 — fix the stale "migration 0016" comments (`workspace_submissions.py:26`, `seed.py:408`).
3. P2 — mechanical guard on `seed.py --reset` (env/DSN check or confirmation flag).
4. P3 — consider `COMMENT ON` migration files stating intent in-database, since 0016's absence already confused two in-repo comments.
