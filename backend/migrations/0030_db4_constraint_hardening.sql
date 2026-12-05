-- 0030_db4_constraint_hardening.sql: DB-4 constraint + index hardening
-- (the open-work tracker's §4 DB-4 item; DB-4/AUD-040-adjacent relational integrity).
--
-- Slot note (audit F-003, D-3 collision class): authored as 0027 while the branch
-- sat on base 9ed58cad, then renumbered twice before merge — first to 0029 when
-- origin/main consumed 0027_submission_ticket_result_bounds.sql (and
-- double-booked 0026), then to 0030 when the origin/main merge consumed the
-- 0026-0029 slots outright. Never applied under any old name on any shared
-- chain, so the renumber is the D-3-sanctioned move (no applied history
-- rewritten). The
-- REVOKE below stays lexicographically after 0029_level_ticket_results.sql, the
-- file that creates app.level_ticket_results, in every resulting tree.
--
-- Adds the five hardening objects this workstream owns, none of which exist today
-- (verified against the live catalog, SCHEMA_MAP.md §2):
--   * fk_gt_revisions_challenge_version — gt.gt_revisions.challenge_version_id
--     -> app.challenge_versions (id), ON DELETE RESTRICT
--   * uq_gt_revisions_challenge_version_revision_no — UNIQUE (challenge_version_id,
--     revision_no): one revision number per challenge version (SPEC §6.1)
--   * fk_execution_leases_worker — app.execution_leases.worker_id (TEXT, stays
--     nullable) -> app.execution_workers (worker_id), ON DELETE RESTRICT
--   * fk_execution_results_lease — app.execution_results.lease_id (UUID, stays
--     nullable) -> app.execution_leases (lease_id), ON DELETE RESTRICT
--   * ix_app_review_items_active_queue — partial reviewer-queue index
-- and drops gt.ix_gt_gt_revisions_challenge_version_id (0001:649), which the new
-- unique's leading column subsumes (F6).
--
-- Why RESTRICT: ground-truth revisions are immutable revision/audit history
-- (SPEC §6.1) and execution leases/results are retained evidence — a stale result
-- is audit evidence, never garbage (SPEC §6.2; DECISIONS D-4 typing ruling; owner
-- Q5 recommended default recorded in DECISIONS.md). Deleting a referenced parent
-- must be blocked, not cascaded; the nullable references stay nullable because
-- the lifecycle contract allows unassigned/expired-lease rows.
--
-- Fail-closed preflight (0004/0005 convention): the guard below refuses to run
-- over dirty data — orphaned or duplicate rows — with the offending count in the
-- message, so the constraints can never silently hide bad data; a human must
-- resolve the rows first (MIGRATION_RUNBOOK.md §1) and re-run migrate.sh.
--
-- Idempotency: PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS, so every ALTER is
-- wrapped in a pg_constraint name-guard DO-block (F5 — mandatory, not stylistic);
-- the index create/drop use IF [NOT] EXISTS. Re-applying on an already-hardened
-- catalog is a no-op (schema_migrations normally makes that moot).
--
-- Explicit exclusion: the three participant keys (participant_pointers /
-- participant_progress / level_drafts — old and new constraints, indexes, any
-- renumbering) are Archit's upstream PR #93 (0025_event_scoped_flow_uniqueness.sql);
-- this file never touches them, nor any 0003/0025_* DDL object — the DDL sets are
-- disjoint; the one grant-level touch on the 0029_level_ticket_results table is the
-- F-D-06/07 drift remediation, DECISIONS.md D-5 (MIGRATION_RUNBOOK.md §2,
-- SCHEMA_MAP.md §4). Forward-only, expand-only: no row
-- is deleted or rewritten. Applied by scripts/migrate.sh as pgadmin inside its
-- per-file transaction (no BEGIN/COMMIT here).

-- Preflight: fail closed with counts in the message (never auto-repair).
DO $$
DECLARE
    orphan_gt_revisions integer;
    duplicate_gt_revision_groups integer;
    orphan_lease_workers integer;
    orphan_result_leases integer;
BEGIN
    SELECT count(*) INTO orphan_gt_revisions
    FROM gt.gt_revisions r
    LEFT JOIN app.challenge_versions cv ON cv.id = r.challenge_version_id
    WHERE cv.id IS NULL;
    IF orphan_gt_revisions > 0 THEN
        RAISE EXCEPTION
            'cannot add fk_gt_revisions_challenge_version: % orphan challenge_version_id row(s) in gt.gt_revisions; resolve them before migrating',
            orphan_gt_revisions
            USING HINT = 'Repair or re-parent the orphan ground-truth revisions per MIGRATION_RUNBOOK.md §1, then re-run scripts/migrate.sh.';
    END IF;

    SELECT count(*) INTO duplicate_gt_revision_groups
    FROM (
        SELECT 1 FROM gt.gt_revisions
        GROUP BY challenge_version_id, revision_no
        HAVING count(*) > 1
    ) AS d;
    IF duplicate_gt_revision_groups > 0 THEN
        RAISE EXCEPTION
            'cannot add uq_gt_revisions_challenge_version_revision_no: % duplicate (challenge_version_id, revision_no) group(s) exist in gt.gt_revisions; resolve them before migrating',
            duplicate_gt_revision_groups
            USING HINT = 'Re-key the duplicate revision numbers manually, then re-run scripts/migrate.sh.';
    END IF;

    SELECT count(*) INTO orphan_lease_workers
    FROM app.execution_leases l
    LEFT JOIN app.execution_workers w ON w.worker_id = l.worker_id
    WHERE l.worker_id IS NOT NULL AND w.worker_id IS NULL;
    IF orphan_lease_workers > 0 THEN
        RAISE EXCEPTION
            'cannot add fk_execution_leases_worker: % app.execution_leases.worker_id value(s) reference no execution_workers row; resolve them before migrating',
            orphan_lease_workers
            USING HINT = 'Re-register the missing workers or NULL the stale references per MIGRATION_RUNBOOK.md §1, then re-run scripts/migrate.sh.';
    END IF;

    SELECT count(*) INTO orphan_result_leases
    FROM app.execution_results r
    LEFT JOIN app.execution_leases l ON l.lease_id = r.lease_id
    WHERE r.lease_id IS NOT NULL AND l.lease_id IS NULL;
    IF orphan_result_leases > 0 THEN
        RAISE EXCEPTION
            'cannot add fk_execution_results_lease: % app.execution_results.lease_id value(s) reference no execution_leases row; resolve them before migrating',
            orphan_result_leases
            USING HINT = 'Repair the orphan result lease references per MIGRATION_RUNBOOK.md §1, then re-run scripts/migrate.sh.';
    END IF;
END
$$;

-- gt.gt_revisions: FK + revision uniqueness (SOURCE_MATRIX T1 #2; verified DDL
-- 0001:604-612). PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS: pg_constraint
-- DO-block guards are mandatory, not stylistic (F5) — do not copy bare ALTERs.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_gt_revisions_challenge_version' AND conrelid = 'gt.gt_revisions'::regclass) THEN
        ALTER TABLE gt.gt_revisions ADD CONSTRAINT fk_gt_revisions_challenge_version
            FOREIGN KEY (challenge_version_id) REFERENCES app.challenge_versions (id) ON DELETE RESTRICT;  -- SPEC §6.1 default: preserve immutable revision/audit history
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_gt_revisions_challenge_version_revision_no' AND conrelid = 'gt.gt_revisions'::regclass) THEN
        ALTER TABLE gt.gt_revisions ADD CONSTRAINT uq_gt_revisions_challenge_version_revision_no
            UNIQUE (challenge_version_id, revision_no);
    END IF;
END $$;

-- The new unique's leading column subsumes ix_gt_gt_revisions_challenge_version_id
-- (0001:649): drop the redundant single-column index (F6 — SPEC §6.3 no-write-
-- amplification spirit), guarded for re-runs:
DROP INDEX IF EXISTS gt.ix_gt_gt_revisions_challenge_version_id;

-- Execution plane: only the two genuinely missing FKs (SOURCE_MATRIX T1 #5/#6).
-- execution_jobs.team_id FK EXISTS (0019:140): do not duplicate.
-- execution_jobs.worker_id: PHANTOM column (absent, 0019:135-164): never add.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_execution_leases_worker' AND conrelid = 'app.execution_leases'::regclass) THEN
        ALTER TABLE app.execution_leases ADD CONSTRAINT fk_execution_leases_worker
            FOREIGN KEY (worker_id) REFERENCES app.execution_workers (worker_id) ON DELETE RESTRICT;  -- worker_id TEXT nullable preserved (0019:184; workers PK 0019:10)
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_execution_results_lease' AND conrelid = 'app.execution_results'::regclass) THEN
        ALTER TABLE app.execution_results ADD CONSTRAINT fk_execution_results_lease
            FOREIGN KEY (lease_id) REFERENCES app.execution_leases (lease_id) ON DELETE RESTRICT;  -- lease_id UUID nullable preserved (0019:202; leases PK 0019:180); stale results are retained evidence
    END IF;
END $$;

-- Reviewer queue index (SOURCE_MATRIX T1 #7): partial, matching the actual queue
-- SQL — review.py:88 default filter `ri.status IN ('open','claimed')`, ORDER BY
-- `ri.priority, ri.created_at, ri.id` LIMIT :n at review.py:118, and the keyset
-- cursor tuple `(ri.priority, ri.created_at, ri.id)` at review.py:104 all match
-- this index's key + predicate exactly. The partial predicate keeps the index
-- small (actionable rows only) and it does not duplicate
-- ix_app_review_items_submission_id (0001:563), which serves the per-submission
-- paths (review.py:166, evaluator.py:259, levels.py:765).
CREATE INDEX IF NOT EXISTS ix_app_review_items_active_queue
    ON app.review_items (priority, created_at, id) WHERE status IN ('open','claimed');

-- Adjacent-finding remediation (recorded in DECISIONS.md D-5 / WAVE_LOG.md; required by the
-- PLAN §7 regression list, which includes test_seed_reset_safety):
-- The level-ticket migration originally granted ALL on app.level_ticket_results to
-- app_api, which violates the F-D-06/07 (DB-5) invariant the seed-reset-safety
-- suite enforces: the runtime role holds DML only — never TRUNCATE (ledger/
-- workspace append-only guards are trigger-based, so TRUNCATE would bypass
-- them), REFERENCES or TRIGGER. Upstream has since narrowed that migration's own
-- grant to the DML quartet (0029_level_ticket_results.sql), so on fresh
-- bootstraps this REVOKE is a no-op; it remains the belt-and-braces for upgrade
-- databases that applied the original GRANT-ALL era file. gt_admin and scheduler
-- keep ALL on app tables by policy (scripts/dev_db.sh grant block).
-- REVOKE is naturally idempotent.
REVOKE TRUNCATE, REFERENCES, TRIGGER ON app.level_ticket_results FROM app_api;
