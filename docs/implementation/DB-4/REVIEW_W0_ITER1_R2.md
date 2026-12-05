# REVIEW_W0_ITER1_R2.md - Wave 0 review, iteration 1, reviewer R2 (fresh context)

> **Provenance note (orchestrator):** this file is a reconstruction of the iteration-1 R2
> report. The orchestrator's task prompt mis-named that agent's output file as
> `REVIEW_W0_ITER2_R2.md` (the iteration-2 filename), so iteration-2 R2's later write to
> its correct own name overwrote the original file. The verdict and findings below are
> the iteration-1 R2 sub-agent's returned report, recorded verbatim by the orchestrator
> from its final message. The four-pass evidence trail (iter1 R1, iter1 R2, iter2 R1,
> iter2 R2) is thereby preserved; the incident is also recorded in WAVE_LOG.

**Reviewer:** R2, iteration 1 - independent review with a fresh context (no prior exposure
to this project or any other reviewer's report).
**Reviewed:** branch `fix/db-4-event-scoped-state-integrity` (base `main` @ `22dadfe`, +
TODO ownership commit `1473612`) and the Wave-0 artifact set under `docs/implementation/DB-4/`.

**Verdict: SATISFIED-WITH-NITS - 0 blockers / 0 majors / 5 minors.**

**Independent verification summary:** re-derived every load-bearing fact: all three 0003
unique constraints omit `event_id` with `event_id NOT NULL` FK present (0003:45/64/77,
:46/57/72); `ix_app_users_email` global-unique (0001:519) + tenants `UNIQUE(slug)`
(:59); `gt.gt_revisions` no FK/unique (0001:604–612); `execution_jobs.team_id` FK
**exists** (0019:140), `worker_id` **absent**, `execution_leases.worker_id TEXT`
nullable-no-FK (:184), `execution_results.lease_id UUID` nullable-no-FK (:202),
`execution_workers.worker_id TEXT PRIMARY KEY` (:10); only one review_items index
(0001:563); 25 migrations, 0005×2, no 0016, one 0025; migrate.sh glob/lock/PK mechanics;
~25 query-inventory cites in flow/levels/auto_submit/auth/workspace_submissions/jobs/
level_submissions/admin_levels/workspace/review - **all accurate**. Canonical TODO scope
fully mapped (email gated, gt_revisions, two real execution FKs, review index, Q1–Q38
integration, Archit preserved; `challenge_commands.created_by` correctly excluded).
PLAN's 0026 filename/deploy-order/preflights/Wave-3 gating/PG-honesty all sound; D-2
rationale sound with honestly stated residual risk.

**Minor findings (as returned by the agent):**
1. PLAN §6 transitional item 3 mischaracterized: `put_level_draft` 500
   (INTERNAL_ERROR :491) is unreachable - the pointer gate at levels.py:454–459 raises
   4xx LEVEL_NOT_OPEN first; item 2's IntegrityError is pre-empted by init's assert
   (flow.py:129) on all member-derived callers.
2. MIGRATION_RUNBOOK §1:23–24 preflight joins `l.id` - `execution_leases` has no `id`
   column (PK `lease_id`); snippet errors.
3. RUNBOOK §5 constraint-name examples contradict PLAN §5's chosen names.
4. DECISIONS D-4 defers worker_id FK typing to Wave 4 though the DDL is in-tree
   (TEXT PK, 0019:10) and PLAN §5 already sketches the FK.
5. DECISIONS packet "sent with the PR" while no PR is open.

**Answer:** Wave 0 substantively complete (13 artifacts, evidence verified accurate) but
not closed until iteration-1 findings are folded, both iterations complete, docs committed
and PR opened. Wave 2 not yet safe to start until the F-1 (§6 correction) + F-2..F-4
folds and Wave-1 prerequisites (event-authority design note, PG provisioning outcome
recorded) land; the plan architecture itself was ready.

**Disposition (orchestrator, recorded in WAVE_LOG):** findings 1–5 all folded the same
day: PLAN §6 reachability rewritten (dominant mode 1; mode 2 pre-emptption; mode 3
LEVEL_NOT_OPEN-primary + mixed-rows 500 disclosed; test 2b updated), runbook lease_id
joins + §5 five-name alignment, SCHEMA_MAP `execution_leases(lease_id)` target, D-4
resolved (TEXT→TEXT/UUID→UUID, RESTRICT), DECISIONS packet status corrected to
"not yet sent".
