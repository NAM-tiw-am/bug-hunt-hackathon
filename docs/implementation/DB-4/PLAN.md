# DB-4 PLAN.md - Phased execution plan (W0-P1 planner output)

**Document type:** Implementation plan derived from the governing SPEC + Wave-0 inventories
**Branch:** `fix/db-4-event-scoped-state-integrity` (base `22dadfe` + docs `1473612`)
**Status:** **rev 2, 2026-12-03** - planner revision after the W0-PR1 red-team (`PLAN_REVIEW.md`, verdict ACCEPT-WITH-CHANGES, 0 BLOCKER / 4 MAJOR / 6 MINOR, 18/18 factual spot-checks true). Findings addressed: **F1** transitional-semantics subsection + chosen mitigation (§6); **F2** interim-pick decision-record reference + plan-side obligations (§6, §3 Wave 1); **F3** repo-lock/admin-override cross-event rows (§7 test 2, §3 Wave 2); **F4** pre-DB-4 upgrade-probe mechanism (§7 test 1b, §3 Wave 4); **F5** idempotency guards in the DDL sketch (§5); **F6** redundant gt_revisions index dropped (§5); **F7** Archit merge-conflict surfaces + rules (§3 Wave 5, §8); **F8** `_member_context` non-primary statement (§6); **F9** full EXPLAIN shape matrix (§5); **F10** deploy-order mechanism + Wave-4 re-verification exit criterion (§8, §3 Wave 4). Planning only - no code/git changes made by the planner.
**Inputs:** SPEC.md, PROMPT.md §7 (wave definitions, lines 110–133), SOURCE_MATRIX.md, QUERY_MAP.md, AUTH_EMAIL_BRIEF.md, ARCHIT_STATUS.md, **PLAN_REVIEW.md (rev-2 driver)**, TODO.md:85–86/103–104/127–135, backend/tests/conftest.py, scripts/migrate.sh, scripts/dev_db.sh, .github/workflows/ci.yml

**Citation key:** `SM` = SOURCE_MATRIX.md (T# = table, §n = section), `QM` = QUERY_MAP.md (T1 = flow.py, T2 = levels.py, T3 = auto_submit.py, T4 = other call sites), `AEB` = AUTH_EMAIL_BRIEF.md, `AS` = ARCHIT_STATUS.md, `SP` = SPEC.md, `PM` = PROMPT.md.

**Base facts this plan stands on:** tests require a live PostgreSQL at `127.0.0.1:$PGPORT` (default 5434; conftest.py:22–36) with roles/schemas bootstrapped by `dev_db.sh` and migrations by `migrate.sh` - there are **no skip markers** in conftest, so any local run without PG simply fails (conftest.py:71–99); CI instead prepares the DB (`CI_PREPARED_DB=1`, ci.yml:152–156, 203–209) on a `postgres:17-alpine` service per shard (ci.yml:159–172). Migrations apply per-file in a single psql session under advisory lock 8675309, tracked by filename in `app.schema_migrations` (migrate.sh:40–66), and the glob order is lexicographic (migrate.sh:53) - the fact that makes the intentional duplicate-0005 and future duplicate-0025 conventions safe.

---

> **Fourth-renumber addendum (2026-12-05, post-merge delivery pass).** The §3/§5/§8
> citations of `0029_db4_constraint_hardening.sql` / `0030_db4_tenant_scoped_email.sql`
> are pre-fourth-renumber historical record: merging current main consumed one more slot
> (the `0029_level_ticket_results.sql` rename chain), moving the pair one slot each to
> **`0030_db4_constraint_hardening.sql` / `0031_db4_tenant_scoped_email.sql`**, the probe
> index to **`0032_users_login_email_probe_index.sql`**, and adding the DB-4 completion
> migration **`0033_submissions_idempotency_event_scope.sql`** (PR-75 fresh-context review
> F-5: event-scope the submission idempotency replay key). Full chain tail and the
> load-bearing glob-order rationale live in STATUS.md's fourth-renumber box and
> MIGRATION_RUNBOOK.md's renumber addendum; no prose above is rewritten (D-3 keeps the
> lineage in the files' own headers).

## 1. Goals & non-goals

**Goals (SP §1, §3.1; TODO.md:127–128):**

1. Event-scoped participant state end to end: pointer, progress, draft, gate, recovery, submit and auto-submit reads/writes key on `(event_id, user_id[, level_no])` from a trusted server-side event derivation (SP §4.2/§4.4).
2. Integrate - not duplicate - Archit's migration-0003 event-scoped uniqueness keys (three constraints + `levels.py` conflict-target fix on his upstream PR #93; AS).
3. Devansh-owned schema remainder: `gt.gt_revisions` FK + `(challenge_version_id, revision_no)` unique; genuinely-missing execution FKs (`execution_leases.worker_id`, `execution_results.lease_id`); `review_items` status index if EXPLAIN-justified (SM T1 #2/#5/#6/#7).
4. Tenant-scoped email uniqueness + login tenant resolution - **decision-gated** on owner answers to SP §10 Q1–Q2 (status: packet recorded in DECISIONS.md and delivered with the implementation PR - not yet sent; AEB §6).
5. Prove everything on real PostgreSQL: catalog/constraint tests, multi-event isolation, bootstrap/upgrade, EXPLAIN evidence (SP §9.1, §12.7).
6. One long-lived implementation PR targeting fork `main`, two review iterations × two fresh reviewers per wave (PM §5, §6).

**Non-goals (SP §3.3; PM §0):** no broad multi-tenant redesign or event-rules changes; no account recovery/email delivery features; no auth-model rewrite or tenant selector without an approved contract; no REM-002/DB-5/DB-1/DB-6/DB-7 scope; no `challenge_commands.created_by` FK unless the owner approves (SM T1 #9, adjacent); no scoring/gate/publication semantics changes; no second migration for Archit's three participant keys.

**Verified scope verdicts (SM T1):** `execution_jobs.team_id` FK **already exists** (0019:140) - verify-only, never duplicate; `execution_jobs.worker_id` is a **phantom column** (absent from 0019:135–164) - never invent it; the three participant keys are **Archit's** - never touch.

---

## 2. Ownership map

| Work item | Owner | Evidence |
| --- | --- | --- |
| Migration `0025_event_scoped_flow_uniqueness.sql` + its DDL/filename/numbering; the three event-scoped participant constraints; his `levels.py` conflict-target commit; his test file `test_flow_uniqueness_event_scope.py` | **Archit (preserved)** - PR #93 upstream, OPEN at planning time; landed 2026-12-03 (SOURCE_MATRIX #8: merged into fork main with PR #99 follow-ups) | AS (fetched evidence; TODO.md:103 "(being worked on by Archit)"); TODO.md:127 "Do not duplicate or remove his work" |
| Query/service integration of the new keys: `flow.py`, `levels.py`, `auto_submit.py`, workspace paths, seed/fixture paths; conflict-target alignment; multi-event tests activation | Devansh | SP §3.1; QM (all tables) |
| Event-authority hardening (`_member` family, unordered `LIMIT 1` removal) | Devansh (ambiguity semantics owner-gated) | QM "Event-authority chain"; SP §4.3 |
| `gt.gt_revisions` FK + unique; execution FKs (`execution_leases.worker_id`, `execution_results.lease_id`); `review_items` status index + migration 0029 | Devansh | SM T1 #2/#5/#6/#7; TODO.md:128 |
| Email identity + login tenant context + `(tenant_id, lower(email))` index | Devansh, **gated on owner decision** | SP §5, §10 Q1–Q2; AEB (6 production call sites inventoried) |
| TODO attribution, DECISIONS.md, PR text mentioning Archit's preserved ownership | Devansh (must preserve) | AS integration contract #5 |

---

## 3. Phased execution plan (Wave 0–6, per PM §7)

**Standing review gate (every wave, PM §6):** iteration 1 = two fresh-context reviewers (R1+R2) → merged/deduped/classified findings (confirmed / false-positive / owner-decision) → fixes → tests re-run; iteration 2 = two completely fresh reviewers verifying fixes + hunting regressions; repeat until no blocker/major. Evidence → WAVE_LOG.md. **Standing commit/push point (PM §5):** after each wave's two complete cycles → commit, push, update the same living PR with summary/test evidence/CI links; classify and fix CI failures in-PR.

### Wave 0 - baseline, ownership, inventory (IN PROGRESS)
- **Entry:** branch + docs skeleton exist (WAVE_LOG).
- **Tasks:** DONE: SOURCE_MATRIX (SM), AUTH_EMAIL_BRIEF (AEB), QUERY_MAP (QM), ARCHIT_STATUS (AS). REMAINING: this PLAN.md → W0-PR1 plan-reviewer red-team (`PLAN_REVIEW.md`) → planner revision loop → the two review iterations over plan + inventory → commit Wave 0 docs → open the living PR targeting fork `main`.
- **Exit:** plan accepted by reviewer; PR open and linked in STATUS.md; WAVE_LOG records both iterations.

### Wave 1 - coordination contract, decision packet, event-authority design, PG track
- **Entry:** Wave 0 exit.
- **Tasks:**
  1. Seed `DECISIONS.md` with the six SP §10 questions + recommended defaults (import AEB §6 table verbatim); record the owner packet as asked-once/PENDING (STATUS.md:33 already reflects this).
  2. Write the **event-authority contract** design note (SCHEMA_MAP.md §event-authority or standalone): hardened `_member` SQL, deterministic ORDER BY key, explicit-context overrides (workspace `workspace_state.event_id`; admin path `event_id` + `tenancy.require_event_in_tenant` tenancy.py:65–84), ambiguity behavior pending Q3 (see §6 below). The interim ordered-pick itself is recorded by the **orchestrator** as DECISIONS.md **D-2** (dated, before the Wave-2 merge; rationale/residual-risk/upgrade-path content per §6 F2) - planner and code agents never write DECISIONS.md.
  3. Tenant-aware login **design only** (AEB §5 design; no activation) - decision-gated.
  4. **PG provisioning attempt** (catalog-test realism track, ahead of Wave 2): try in order - (a) `pip install pgserver` and copy/symlink its server binaries into `/home/z/my-project/tools/pg17/bin` so `dev_db.sh`/`migrate.sh` discovery works unchanged (dev_db.sh:25–27 checks `../tools/pg17/bin` first; network to PyPI verified reachable from this sandbox); (b) official PostgreSQL binaries tarball into the same dir; (c) extract `postgresql-17` .deb payloads with `dpkg-deb -x`. Record the outcome in STATUS.md. If all fail, new DB tests are written PG-gated with explicit skip reasons and CI (postgres:17-alpine service, ci.yml:159–172) is the executor of record - never claim local green.
- **Exit:** DECISIONS.md seeded; event-authority design reviewed; PG status recorded (available | CI-of-record); both review iterations logged.

### Wave 2 - participant event-context/query integration (largest wave)
- **Entry:** Wave 1 exit; QUERY_MAP verified against the current tree (done, QM); **this rev-2 plan with F1/F2 folded is the PLAN_REVIEW §6 gating condition for Wave 2 entry**; DECISIONS.md D-2 recorded (orchestrator).
- **Tasks (numbered work items, file:line from QM):**
  - **flow.py service API (QM T1):** Q1 `get_pointer` (59–71) + Q2 `get_pointer_for_update` (74–88): add `event_id` param, predicate `WHERE event_id = :e AND user_id = :u` (lock path stays single entry point, index-supported by Archit's `ux_participant_pointers_event_user` + `ix_app_participant_pointers_user_id`, QM "Lock-ordering" #1). Q3 `init_participant_flow` (91–130): keep signature; event-scope internal reads; conflict-target policy per §6 below. Q4 `advance_pointer` (133–146) UPDATE predicate. Q5 `set_level_status` (149–186): scope UPDATE by `(event_id, user_id, level_no)`; **replace the pointer-subquery event derivation (line 176) with the parameter**. Q6 `get_level_status` (189–194). Q7 `get_all_progress` (197–209). Q8 `compute_gate` (245–342): bind the existing `event_id` param into the `participant_progress` join (321–333). Q9 `teammate_view` (357–380): new `event_id` param; scope all five progress joins + pointer join. (`level_stage`/`_effective_end`/`is_team_lead` need no change, QM T1.)
  - **levels.py routes (QM T2):** Q10 `_member` (56–79) deterministic hardening (§6 below). Q11 `_require_released_stage_content` (110) thread event. Q12–Q14 `list_levels` (214–258), `level_gate` (261–272), `level_content` (275–318) thread event into flow calls. Q15 `level_workspace` (338–418): draft SELECT 380–390 add `AND event_id = :e`; thread 353/361/362. Q16 `get_level_draft` (424–444): **capture the discarded `member["event_id"]`** and scope SELECT 431–441. Q17 `put_level_draft` (447–502): add `event_id` to FOR UPDATE (485–490) + UPDATE (495–501) predicates; conflict target per §6 policy. Q18 `recover_missed_level` (508–553): direct pointer UPDATE 536–541 add `AND event_id = :e`. Q19 `repo_lock` (559–662): pp bulk UPDATE 642–649 add `AND event_id = :e` (cross-event unlock hazard, QM T2). Q20 `my_team` (678–710) / Q21 `my_progress` (831–868): pass event into `teammate_view` (686/843). Q22 `_readable_level` (887–898) + dependents (repo_tree 901–929, repo_file 932–985). Q23 `upload_artifact` (1011–1105): thread 1045/1051. Q24 `submit_level` (1232–1544): thread 1258/1293/1346/1532–1535; event-scope `_compute_diff_from_draft` (1398). Q25 `run_hidden_tests` (1597–1684): thread 1634/1636.
  - **auto_submit.py (QM T3):** Q26 `_pending_participants` join (73–88): add `AND ptr.event_id = pp.event_id`. Q27 `_auto_payload_for` draft lookup (99–106): add `AND event_id = :e` - **the SPEC §4.5 other-event draft hazard**. Q28 `_auto_payload_for` (155): thread event into `_compute_diff_from_draft`. Q29 `_auto_submit_one` (221/224/249/263/322–325): pass event into lock/reads/updates. Q30 `scan_and_submit` member resolution (348–359): constrain by the stage's `event_id` being processed (no tenant filter today - fix both).
  - **Sibling call sites (QM T4):** Q31 `workspace_submissions.py:496/502` pointer FOR UPDATE add `AND event_id = :e` (keep sorted-user_id lock order, QM "Lock-ordering" #4); 500–520 flow-call threading; Q32 `_member_context` (71–88) same deterministic treatment as `_member`. Q33 `level_submission.py:108–115` `_compute_diff_from_draft`: new `event_id` parameter. Q34 `jobs.py:101–121` `stage_release_blockers`: add `ptr.event_id = pp.event_id` (keep in sync with auto_submit per its comment, QM T4). Q35 `admin_levels.py:111–118` pp bulk UPDATE add event predicate; `:196` `admin_progress` → `teammate_view` event param. Q36 `routers/workspace.py:63–79` `_member` deterministic hardening. Q37 `routers/auth.py:564–576` `/v1/me` team/event lookup deterministic hardening. Q38 Update signature-dependent tests (QM T4: test_worker_flow.py:63/67/116/72–131/257–261; test_worker_auto_submit.py pointer/progress statements; test_flow_repo_lock.py:98; test_flow_gates.py:325; test_admin_levels.py:174/460/471; test_release_barrier_and_late_mutations.py:443–452).
  - Preserve lock orders/optimistic-version protocol verbatim (QM "Lock-ordering / concurrency patterns" #1–#7).
- **Tests:** multi-event isolation test file authored but **key-gated** (skip-with-reason until Archit's migration is in-tree; see §7); **pre-merge transitional test - NOT key-gated** (§7 test 2b): multi-membership user under today's OLD keys → single-event fixtures unchanged + deterministic documented non-500 outcomes per §6; regression suite re-run (§7 list). New test files must be added to a CI shard - the guard at ci.yml:249–259 fails the required check for any unreferenced `backend/tests/test_*.py`.
- **Exit:** every QM T1–T4 call site event-scoped or explicitly N/A'd; no unordered membership `LIMIT 1` remains (nine sites per EVENT_AUTHORITY_DESIGN.md §2: levels.py:70, routers/workspace.py:70, workspace_submissions.py:79, auth.py:570, app/workspace.py:501/572, submissions.py:154, challenges.py:27, auto_submit.py:353); §6 F1 guards implemented (idempotent defensive INSERT, re-read + deliberate 4xx, draft-save 4xx); transitional test 2b + regressions green (CI-of-record if no local PG); commit/push/PR update after both review iterations.

### Wave 3 - email identity (DECISION-GATED: design + preflight + gated implementation only)
- **Entry:** Wave 2 exit AND owner answers to SP §10 Q1–Q2 recorded in DECISIONS.md. If no answer: execute the design+preflight track only and keep the activation blocker recorded (SP §10 "record no-response status and a safe blocker").
- **Tasks (tenant-local branch, from AEB §5):** preflight SQL (a)–(e) from AEB §4; additive optional `tenant` slug field on `LoginIn` (auth.py:60–62); login resolution order (slug → validate; no slug → row-count ambiguity fold into generic `AUTH_INVALID_CREDENTIALS`; always `AND tenant_id = :t FOR UPDATE`); tenant-scoped `admin.py:1191–1201` lookup + separate cross-tenant EXISTS check preserving the :1221–1225 message; rate-limit key `login-u:{tenant}:{email}` (auth.py:82) or keep-global decision in DECISIONS.md; **index migration LAST** (AEB §5.7 hard ordering - flipping the index before login ships is the forbidden ordering, AEB §7); frontend optional slug field (Login.tsx:29, AdminLogin.tsx:22, lib/auth.tsx:217–231); cross-tenant duplicate/concurrency tests (SP §9.3). If owner says global: keep `ix_app_users_email` (optionally harden to `lower(email)`), document, ask AUD-026 disposition (SP §5.2/§5.3).
- **Exit:** either implemented+tested+deploy-ordered, or explicitly documented as owner-resolved/no-activation; both review iterations logged.

### Wave 4 - Devansh-owned schema: migration 0029 (originally 0026, renumbered twice) + catalog tests
- **Entry:** Wave 2 exit (independent of Wave 3); PG status known.
- **Tasks:** author `backend/migrations/0029_db4_constraint_hardening.sql` (§5 below: preflight + gt_revisions FK/unique + execution FKs + review_items index + guarded index drop); write `backend/tests/test_db4_catalog_integrity.py` (SP §9.1: assert constraints/columns/expressions; invalid references fail; NULL states stay valid; index present and non-duplicate) including the **pre-DB-4 upgrade probe** (§7 test 1b: partial-chain DB → dirty-data fail-closed → repair → forward apply → constraint presence); run the §5 F9 EXPLAIN shape matrix on the review index; add every new test file to a CI shard (ci.yml guard).
- **Exit:** migration green on disposable PG (or CI-of-record with honest reporting); catalog tests + fail-closed probe green; **tree re-verified at authoring time - no competing `0026_*` has landed on fork `main`** (SM §5.6; folded former ASSUMPTION-3 per F10 - the fork's own PR #67 added a 0025 recently, so this is a mandatory check, not decoration); both review iterations logged; commit/push/PR update.

### Wave 5 - integration of Archit's PR + end-to-end verification
- **Entry:** Wave 4 exit.
- **Tasks:** (1) Re-fetch PR #93 state; **re-verify ARCHIT_STATUS.md facts against his current head before integration** (AS:83 "if it changes materially, re-verify this file before Wave 5 integration"). (1b) **Named merge-conflict surfaces with his PR (AS:24–31, F7):** `.github/workflows/ci.yml` (his test's shard line vs our new `test_db4_*` shard entries), `TODO.md` (DB-4 narrative), `backend/app/routers/levels.py` (our Q16/Q17 hunks adjacent to his `:479` conflict-target line), `docs/DATA_MODEL.md` (participant-key section). **Resolution rules:** preserve both hunks; never drop his test from the shard matrix (the ci.yml:249–259 guard would fail the required check - treat as a rule, not a safety net); never revert his `levels.py:479` conflict-target line; re-verify the three constraint names in the live catalog post-merge. (2) If merged to upstream and fork main synced: merge/rebase; verify the three constraint names exist in the live catalog; apply/confirm his `levels.py` conflict-target fix; activate the multi-event isolation tests; retire/fold the §7 test 2b transitional test (redundant under new keys); run integrated fresh-bootstrap + upgrade tests, foreign-tenant 404s, full backend suite + Ruff/Bandit + e2e journeys (ci.yml jobs) on exact head. (3) If **not** merged: merge his branch into a **throwaway local integration branch only** (never pushed as the DB-4 PR head, AS integration #3), run the same verification locally/CI-branch, keep the PR-head tests key-gated with explicit skip reasons, and record the blockage. (4) Update TODO.md DB-4 narrative (preserving his attribution, AS #5) and DATA_MODEL.md participant-key section.
- **Exit:** new keys present + all participant paths proven event-scoped against them (or documented blockage); SPEC §9.2 multi-event matrix green; both review iterations logged; commit/push/PR update.

### Wave 6 - docs, adversarial pass, close-out
- **Entry:** Wave 5 exit.
- **Tasks:** MIGRATION_RUNBOOK.md (preflights, order, rollback/forward-fix; no secrets/production data, SP §11); SCHEMA_MAP before/after; final adversarial review pass (all DB-4 DoD items SP §12.1–12); exact-head CI reconciliation; final report with TODO disposition, Archit preservation evidence, owner-decision states, risks. Do not mark complete with unresolved decisions (PM §7 Wave 6).
- **Exit:** DoD satisfied or explicitly blocked-with-evidence; PR text final.

---

## 4. Dependency graph

```mermaid
graph TD
  W0[Wave 0: plan + inventory] --> PR[Open living PR on fix/db-4-...]
  W0 --> W1[Wave 1: DECISIONS packet + event-authority design]
  W1 --> PG[PG provisioning attempt<br/>pgserver/binaries -> tools/pg17]
  W1 --> W2[Wave 2: query integration Q1-Q38]
  W2 --> W4[Wave 4: migration 0029 + catalog tests]
  W2 --> W3{Wave 3: email identity}
  OD[Owner decision Q1-Q2 PENDING] -.gates.-> W3
  W3 -.independent.-> W4
  W4 --> W5[Wave 5: integrated verification]
  ARCHIT[Archit PR #93 merge<br/>upstream -> fork sync] -.gates full activation.-> W5
  PG -.gates local catalog tests.-> W4
  PG -.gates local preflights.-> W3
  W5 --> W6[Wave 6: docs + adversarial close-out]
  CI[CI postgres:17 service<br/>= executor of record] -.fallback.-> W4
  CI -.fallback.-> W5
```

ASCII fallback: `W0 → PR; W0 → W1 → {PG-track, W2}; W2 → {W3 (gated by OWNER), W4 (gated locally by PG, always by CI)}; {W3, W4} → W5 (gated by ARCHIT-PR for full activation) → W6`.

---

## 5. Migration design (Devansh-owned)

**Filename: `0029_db4_constraint_hardening.sql`** (authored as 0026 per the justification below; RENUMBERED to 0027 on 2026-12-03 when main's `0025_level_ticket_results` → `0026_level_ticket_results` rename took the 0026 slot, then to 0029 on 2026-12-04 pre-merge when origin/main consumed the 0027 slot - audit F-003; see DECISIONS D-3 for the load-bearing glob-order rationale). Justification (as authored): (a) live tree ended at `0025_level_ticket_results.sql` (SM T2: 25 files, one 0025) and SP §7 mandates choosing from the tree at authoring time; (b) the repo convention tolerates duplicate numbers (0005 ×2; AS integration #1), so Archit's future second `0025_event_scoped_flow_uniqueness.sql` collides only intentionally - glob order applies his file before `0025_level_ticket_results.sql` (`e` < `l`, migrate.sh:53 lexicographic glob) and both before `0026_*`; the three files touch DDL-disjoint objects (participant keys vs gt/execution/review; 0026's single grant-level touch on the 0025_level_ticket_results table is the F-D-06/07 drift remediation, DECISIONS D-5), so ordering is correctness-neutral for both fresh bootstrap and upgrade; (c) name mirrors TODO.md:127 "DB-4. Constraint and index hardening". If Wave 3 activates, its migration is numbered at authoring time (it landed as `0028_db4_tenant_scoped_email.sql`, re-verified against the tree then, and renumbered to 0030 with the pair).

**Contract:** plain DDL inside the migrate.sh wrapper transaction (BEGIN/COMMIT per file, advisory lock 8675309, migrate.sh:49–66); fail-closed preflight before any DDL (0004/0005 convention, AS:46); idempotent guards (`DO $$ IF NOT EXISTS (pg_constraint…)`, `CREATE … INDEX IF NOT EXISTS`, mirroring Archit's style, AS:47).

**DDL sketch (final wording fixed at Wave 4 against the live catalog):**

```sql
-- Preflight: fail closed with counts in the message (never auto-repair).
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM gt.gt_revisions r LEFT JOIN app.challenge_versions cv
             ON cv.id = r.challenge_version_id WHERE cv.id IS NULL) THEN
    RAISE EXCEPTION 'orphan gt.gt_revisions.challenge_version_id rows (see MIGRATION_RUNBOOK preflight)';
  END IF;
  IF EXISTS (SELECT 1 FROM gt.gt_revisions GROUP BY challenge_version_id, revision_no HAVING count(*) > 1) THEN
    RAISE EXCEPTION 'duplicate (challenge_version_id, revision_no) in gt.gt_revisions';
  END IF;
  IF EXISTS (SELECT 1 FROM app.execution_leases l LEFT JOIN app.execution_workers w
             ON w.worker_id = l.worker_id WHERE l.worker_id IS NOT NULL AND w.worker_id IS NULL) THEN
    RAISE EXCEPTION 'orphan app.execution_leases.worker_id values';
  END IF;
  IF EXISTS (SELECT 1 FROM app.execution_results r LEFT JOIN app.execution_leases l
             ON l.lease_id = r.lease_id WHERE r.lease_id IS NOT NULL AND l.lease_id IS NULL) THEN
    RAISE EXCEPTION 'orphan app.execution_results.lease_id values';
  END IF;
END $$;

-- gt.gt_revisions: FK + revision uniqueness (SM T1 #2; verified DDL 0001:604-612).
-- PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS: pg_constraint DO-block guards
-- are mandatory, not stylistic (F5) - implementers must not copy bare ALTERs.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_gt_revisions_challenge_version') THEN
    ALTER TABLE gt.gt_revisions ADD CONSTRAINT fk_gt_revisions_challenge_version
      FOREIGN KEY (challenge_version_id) REFERENCES app.challenge_versions (id) ON DELETE RESTRICT;  -- SP §6.1 default: preserve immutable revision/audit history
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_gt_revisions_challenge_version_revision_no') THEN
    ALTER TABLE gt.gt_revisions ADD CONSTRAINT uq_gt_revisions_challenge_version_revision_no
      UNIQUE (challenge_version_id, revision_no);
  END IF;
END $$;
-- The new unique's leading column subsumes ix_gt_gt_revisions_challenge_version_id
-- (0001:649): drop the redundant single-column index (F6 - SPEC §6.3 no-write-
-- amplification spirit), guarded for re-runs:
DROP INDEX IF EXISTS gt.ix_gt_gt_revisions_challenge_version_id;

-- Execution plane: only the two genuinely missing FKs (SM T1 #5/#6).
-- execution_jobs.team_id FK EXISTS (0019:140): do not duplicate.
-- execution_jobs.worker_id: PHANTOM column (absent, 0019:135-164): never add.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_execution_leases_worker') THEN
    ALTER TABLE app.execution_leases ADD CONSTRAINT fk_execution_leases_worker
      FOREIGN KEY (worker_id) REFERENCES app.execution_workers (worker_id) ON DELETE RESTRICT;  -- worker_id TEXT nullable preserved (0019:184; workers PK 0019:10)
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_execution_results_lease') THEN
    ALTER TABLE app.execution_results ADD CONSTRAINT fk_execution_results_lease
      FOREIGN KEY (lease_id) REFERENCES app.execution_leases (lease_id) ON DELETE RESTRICT;  -- lease_id UUID nullable preserved (0019:202; leases PK 0019:180); stale results are retained evidence
  END IF;
END $$;

-- Reviewer queue index (SM T1 #7): partial, matching the actual queue SQL
CREATE INDEX IF NOT EXISTS ix_app_review_items_active_queue
  ON app.review_items (priority, created_at, id) WHERE status IN ('open','claimed');
```

**Review-items index justification:** the queue (review.py:83–88 default filter `ri.status IN ('open','claimed')`, ORDER BY `ri.priority, ri.created_at, ri.id` LIMIT :n at :118) matches the index key + predicate exactly; a partial index stays small (actionable rows only) and does not duplicate `ix_app_review_items_submission_id` (0001:563), which serves the per-submission paths (review.py:166, evaluator.py:259, levels.py:765). Status-filtered admin counts (admin.py:2716 `status='open'`; admin.py:3320 `IN ('open','in_review')`) remain servable. **EXPLAIN-verification plan (F9 - full shape matrix, not only the default path):** run `EXPLAIN (ANALYZE, BUFFERS)` before/after on the seeded disposable PG (Wave 4) for (a) the default queue (review.py:83–88 + ORDER BY :118) - the index's target; (b) the explicit-status filter (`ri.status = :status`, review.py:83–85) - deliberately outside the partial index's predicate; (c) the `claimed_by`-filtered shape (review.py:89–95) - also outside; (d) the admin counts (admin.py:2716/3320). Shapes (b)–(d) keep other plans and are recorded in SCHEMA_MAP.md as deliberately outside the index's service range; only (a) must show use or trigger the SP §6.3 fallback - a plain `(status, priority, created_at)` variant or an evidence-backed no-op in DECISIONS.md/SCHEMA_MAP.md; tests assert existence, never cost estimates (SP §6.3).

**Explicit exclusion:** the three participant keys (`participant_pointers` / `participant_progress` / `level_drafts` old and new constraints, indexes, and any renumbering) are **Archit's - DB-4 does not touch them** (AS; SM T1 #8). No `challenge_commands.created_by` (owner-gated adjacent, SM T1 #9).

---

## 6. Query-integration design

**Trusted event-authority contract (SP §4.2/§4.3; QM "Event-authority chain"):** `Principal {id, role, tenant_id}` (deps.py:195–225) → membership join in `Principal.tenant_id` → `member["event_id"]` threaded into every flow.py predicate. Never accept caller-supplied event IDs as proof of membership; explicit-context routes (workspace via `workspace_state.event_id` verified against membership; admin via path `event_id` + `tenancy.require_event_in_tenant`) override the default resolution. **F8:** `workspace_submissions._member_context`'s ordered query (Q32) is a **safety net only, never the primary** resolution for the workspace fence - the fence's primary is `workspace_state.event_id` verified against membership (the explicit-context override above); its tenant-optional fallback (`:tid IS NULL`) stays deterministic but never becomes the fence's authority.

**Deterministic membership resolution (safe default while SP §10 Q3 is PENDING):** replace every unordered `LIMIT 1` (levels.py:70, workspace.py:70, workspace_submissions.py:79, auth.py:570, auto_submit.py:353) with an **ordered** `LIMIT 1` - target shape for `levels._member` (and the siblings, minus their per-file quirks):

```sql
SELECT tm.team_id, t.name AS team_name, t.event_id,
       e.tenant_id, e.status AS event_status, e.config AS event_config
FROM app.team_members tm
JOIN app.teams t  ON t.id  = tm.team_id
JOIN app.events e ON e.id  = t.event_id
WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid)
ORDER BY (e.status = 'live') DESC, e.created_at DESC, t.event_id
LIMIT 1
```

(live-event-first, then newest, then UUID tiebreak - mirroring the existing status-currency + created_at heuristics at auth.py:584 / state.py:113/138/220, QM). Rationale: an ambiguity *error* is the SPEC-recommended target (SPEC.md:121) but changes behavior for multi-membership users without owner approval; a deterministic pick preserves today's single-membership behavior exactly and makes multi-membership reproducible instead of arbitrary. **Decision record (F2):** the interim is recorded by the orchestrator as **DECISIONS.md D-2 (orchestrator, dated, before the Wave-2 merge)** - chosen-interim / rationale (reproducible ≪ arbitrary, reversible read-side, single-event behavior unchanged) / residual risk (silent wrong-event pick while two events are live) / upgrade path (explicit active-event selection contract per SP §4.3 Q2). Plan-side obligations: (a) the Wave-2 PR description must call out the `_member` ORDER BY change as an **interim pending owner Q3**; (b) the PR's follow-up list must name the explicit active-event selection contract as the upgrade; (c) the code comment at each of the five sites cross-references D-2; (d) if the owner answers Q3 before the Wave-2 merge, gate on that answer instead. auto_submit.py:348–359 additionally gains the stage's `event_id` filter (it currently has none, QM T3).

**Conflict-target ordering strategy (ONE chosen: "predicates now, activation on integration"):**

1. **All predicates go event-scoped in Wave 2 immediately** (`WHERE event_id = :e AND user_id = :u …`). These are safe under **both** schemas: the current user-global keys are narrower, so the event-scoped predicate selects the same row on single-event data and simply keeps today's DB-level refusal for second-event rows.
2. **`flow.py` insert conflict targets stay bare `ON CONFLICT DO NOTHING` (flow.py:107/115/124) permanently** - deliberately schema-agnostic: under the old keys the violation is on `user_id`, under Archit's keys on `(event_id, user_id[, level_no])`; bare DO NOTHING serves the mount-race idempotency under both (QM T1 `init_participant_flow`; QM "Lock-ordering" #7) and never breaks a deploy that predates his migration. The swallowed-violation imprecision (QM T1 note) is accepted and documented in-code.
3. **`levels.py:479` flips to `ON CONFLICT (event_id, author_id, level_no)` only in the Wave 5 Archit-integration step** (taking his commit if merged, else applying the identical one-line change in the integration commit). Pre-merge, an explicit event-scoped target would raise `there is no unique or exclusion constraint matching the ON CONFLICT specification` against the current `(author_id, level_no)` key and break current-main CI; leaving it as-is keeps Event-B draft saves failing at DB level exactly as today (not worse), and the flip activates full draft independence the moment his migration lands.

Justification: this is the only strategy that is simultaneously correct under current keys, CI-green on this branch without his migration, and fully activating after his merge - matching AS integration #4 ("code written so they compile against current main but fully activate with the new keys") and SP §7 deploy ordering (migration before dependent code activates).

**Transitional semantics (pre-`0025_event_scoped_flow_uniqueness`) - F1 disclosure.** Multi-event membership is structurally possible **today** (`app.team_members` is `UNIQUE (team_id, user_id)` only, 0001:401–411), so between the Wave-2 merge and Archit's migration landing there is a window in which a multi-membership user whose rows exist only in event A is deterministically resolved to event B (live/newer). The "predicates now" half then converts today's silently-wrong arbitrary-event read into concrete failure modes. Reachability re-derived against the tree (W0 iteration-1 reviews R1/R2, verified by the orchestrator):

1. `flow.init_participant_flow` - **the dominant, always-reachable mode**: event-scoped `get_pointer` returns `None`; all three INSERTs (flow.py:103–127, bare `ON CONFLICT DO NOTHING` at 107/115/124) are conflict-**swallowed** under the old `participant_pointers_user_id_key`; the final `assert ptr is not None` (flow.py:129) raises → 500. On request paths that mount/init first, this gate fires before either mode below is reached.
2. `flow.set_level_status` - event-scoped UPDATE (flow.py:160–168) matches 0 rows; the defensive INSERT…SELECT (flow.py:172–186) has **no ON CONFLICT** → `IntegrityError` on the old user-global `participant_progress_user_id_level_no_key` → 500. On member-derived request paths this is **pre-empted by mode 1** (the request already died at init's gate). Pre-merge reachability on non-init callers is not demonstrated (jobs.py is read-only on the pointer path, auto-submit gates on the pointer first, and progress rows share the pointer's event under the old keys) - the mode is recorded as a conservative worst-case; the idempotent-INSERT mitigation below is permanent hardening either way.
3. `levels.put_level_draft` - for the rows-only-in-event-A user: the pointer gate (levels.py:454–459: `flow.get_pointer` event-scoped → `None` → `LEVEL_NOT_OPEN` 4xx) fires **before** the draft INSERT, so `INTERNAL_ERROR` (levels.py:491–492) is **unreachable for that shape** - the outcome is already a deterministic 4xx. A narrower mixed-rows shape remains where the 500 is real: pointer row in event B + draft row in event A (old keys allow that combination) → INSERT swallowed (conflict on old `(author_id, level_no)`) → event-scoped `FOR UPDATE` (485–490) finds no row → `ApiError("INTERNAL_ERROR")` → 500.

**Chosen mitigation (minimal; no new API surface):**

- Make the defensive INSERT idempotent - bare `ON CONFLICT DO NOTHING` on flow.py:172–186 (same schema-agnostic reasoning as item 2 above: swallowed under old keys, precise under new keys; it is permanent code, not throwaway - under the new keys the event-scoped insert simply succeeds).
- Replace the `assert` (flow.py:129) with a re-read + deliberate `ApiError` in the existing 4xx family with a clear message, raised **only for genuinely abnormal states** (pointer absent after insert under the new keys); under old keys the multi-membership case becomes the documented deterministic transitional outcome, not a crash.
- `put_level_draft`: when the event-scoped FOR UPDATE finds no row after a swallowed insert, raise the existing draft-conflict 4xx family with a clear message instead of `INTERNAL_ERROR` - non-500 where feasible.
- One pre-merge test (§7 test 2b, **not** key-gated) proving: single-event behavior unchanged, and the multi-membership user gets the documented deterministic 4xx outcomes (never 500) on mount/draft/submit paths under the OLD keys.
- The bounded pre-merge window is documented in MIGRATION_RUNBOOK.md and the PR description; **CI fixtures are single-event, so green CI is not evidence for this window** (PLAN_REVIEW F1) - test 2b is the only pre-merge guard.

---

## 7. Test plan (SP §9)

**New tests (all PG-gated - skip with explicit reason when no local PG; CI is executor of record):**

1. `test_db4_catalog_integrity.py` (Wave 4): SP §9.1 - assert `fk_gt_revisions_challenge_version`, `uq_gt_revisions_challenge_version_revision_no`, `fk_execution_leases_worker`, `fk_execution_results_lease`, `ix_app_review_items_active_queue` exist with exact columns/predicate; orphan + duplicate inserts fail; NULL `worker_id`/`lease_id` rows remain valid; migration chain applies on an empty DB.
1b. **Pre-DB-4 upgrade probe (F4 - concrete, CI-runnable mechanism):** a helper (inside the catalog test, or `scripts/tests/`-side invoked by it) that (a) creates a throwaway DB (e.g. `bughunt_upgrade_probe`) and applies the chain **only up to a cutoff - every migration file lexically before `0026_*`** (today's full tree minus our new file; robust to Archit's future second-0025) - reusing the same migrate.sh loop semantics (per-file transaction + `app.schema_migrations` insert + session advisory lock), implemented either by pointing a copied-subset loop at that DB or an explicit cutoff list; (b) asserts `schema_migrations` continuity (filename-PK rows, no gaps/dupes); (c) seeds one orphan `gt.gt_revisions.challenge_version_id` + one duplicate `(challenge_version_id, revision_no)` and runs `scripts/migrate.sh` (the full dir - it skips the applied prefix via the filename PK, migrate.sh:53–64) proving 0026 **fails closed** with the diagnostic; (d) repairs those two rows; (e) re-runs `migrate.sh` and asserts 0026 applied + the five constraints/index present. CI-runnable because the runner already executes `migrate.sh` (psql present; ci.yml:205–209); PG-gated exactly like test 1.
2. `test_db4_multi_event_isolation.py` (Wave 2 authored, Wave 5 activated): SP §9.2 matrix - one user, two events, one tenant: independent drafts (content + version), pointer mutation isolation, gate/progress queries, concurrent autosaves (optimistic version), submit/auto-submit in A leaves B untouched, recovery in A leaves B's pointer, **repo-lock in A must not unlock L1 in B (levels.py:642–649, Q19 - F3)**, **admin repo-override in A must not unlock L1 in B (admin_levels.py:111–118, Q35 - F3)**, foreign-tenant 404s. **Key-gated on Archit's three constraints existing in the catalog** (the old user-global keys structurally forbid the two-event rows, SM T1 #8):

```sql
-- fixture-level gate; skip-with-reason when false
SELECT count(*) = 3 FROM pg_constraint WHERE conname IN (
  'ux_participant_pointers_event_user',
  'ux_participant_progress_event_user_level',
  'ux_level_drafts_event_author_level');
```
2b. **Pre-merge transitional test (F1 - NOT key-gated; authored and run in Wave 2 under today's OLD keys):** build a multi-membership user (two events, one tenant - structurally possible today, 0001:401–411); assert (i) single-event fixtures behave exactly as before (no regression), and (ii) the multi-membership user's outcomes are the §6 transitional deterministic responses - mount/init 4xx (mode 1 mitigation), draft save `LEVEL_NOT_OPEN` 4xx (mode 3 primary shape), and for the mixed-rows shape the draft-conflict 4xx family (mode 3 mitigation) - never a 500. Retire or fold into test 2 when the new keys land (it becomes redundant).
3. Wave 3 (if activated): SP §9.3 - same-tenant duplicate rejection, cross-tenant per approved contract, deterministic login resolution, non-enumerating errors, concurrent registration convergence.

**Regression suite that must stay green (names from QM T4 / AEB §2.2; all already in CI shards, ci.yml:83–150):** flow/gates/submissions/repo-lock/auto-submit: `test_flow_uploads`, `test_flow_gates`, `test_flow_submissions`, `test_flow_repo_lock`, `test_flow_auto_submit`; workers: `test_worker_flow`, `test_worker_auto_submit`, `test_worker_jobs`; scoring/idempotency/GT: `test_scoring`, `test_idempotency`, `test_gt_isolation`, `test_seed_reset_safety`, `test_level_artifact_scoring`, `test_artifact_quota_cleanup`; release/review: `test_results_release`, `test_release_barrier_and_late_mutations`, `test_review_claim_release`, `test_review_second_review`, `test_review_followups`, `test_review_decision_mapping`; auth/admin: `test_auth`, `test_auth_http_lifecycle`, `test_admin_event_operations`, `test_admin_levels`, `test_admin_challenge_scoring`, `test_admin_managed_accounts`; participants: `test_participant_challenges`, `test_participant_leaderboard_results`, `test_participant_public_state`, `test_participant_review_announcements`, `test_participant_submission_responses`, `test_role_matrix`, `test_evaluator_handlers`; workspace/execution: `test_workspace_service`, `test_submission_fence`, `test_execution_judging`, `test_execution_queue`, `test_execution_practice`, `test_rules_version_bump`, `test_security_dependencies`. Tests must fail on pre-fix behavior where feasible (SP §9.4); API-level isolation assertions, not bare two-row inserts (SP §9.4 last para).

---

## 8. Rollout/deploy order & risk register

**Deploy order (migration-at-deploy-time via migrate.sh):** ① Archit's `0025_event_scoped_flow_uniqueness.sql` (PR #93, LANDED) → ①′ main's `0026_level_ticket_results.sql` (renamed from 0025_level_ticket_results - creates `app.level_ticket_results`) → ② `0029_db4_constraint_hardening.sql` → ③ query code (safe under both schemas, §6) → ④ email login/tenant code (Wave 3) → ⑤ email index migration **only after ④ is live and green** (AEB §5.7 forbidden-ordering rule; AEB §7 cross-tenant-takeover coupling at auth.py:84–94). **Ordering mechanism (F10):** ①→② is not a chosen sequence but the lexicographic filename glob at migrate.sh time (migrate.sh:53) - if the DB-4 PR merges before Archit's, the fork deploys `0026` *without* `0025_event_scoped_flow_uniqueness` for a window, which is safe by the disjoint-object argument (§5) plus the §6 schema-agnostic strategy; the reverse window (his 0025_event without 0026) is equally safe. The pre-merge transitional window (§6 F1) is bounded by his merge and documented in MIGRATION_RUNBOOK.md + the PR description; the Wave-4 tree re-verification (§3 Wave 4 exit) is what actually guarantees ②'s number - not this arrow.

**Risk register (top risks → mitigations):**

| # | Risk | Mitigation |
| --- | --- | --- |
| 1 | Archit PR #93 drift/delay (OPEN, no reviews yet, AS:18–19) | Schema-agnostic conflict strategy (§6) keeps our PR mergeable without him; Wave 5 re-verification step (AS:83); **named merge-conflict surfaces + rules (§3 Wave 5, F7: ci.yml shard lines, TODO.md, levels.py near :479, DATA_MODEL.md - preserve both hunks, never drop his shard entry, never revert his conflict-target line)**; never fork/renumber his DDL; if stale beyond Wave 5, escalate to owner per SP §3.2 instead of reassigning |
| 2 | Owner silence on email identity | Wave 3 stays design+preflight+gated implementation; record no-response blocker (SP §10); DB-4 remainder proceeds independently (STATUS.md:33) |
| 3 | Local PG unavailability | §3 Wave-1 provisioning ladder (pgserver → official tarball → .deb extract into `tools/pg17/bin`, discovered unchanged by dev_db.sh:25–27); PG-gated tests with honest skip reasons; CI postgres:17 service is executor of record; never report unrun DB tests as green (STATUS.md:16) |
| 4 | Migration filename collision | `0026` chosen from the live tree (SM T2); duplicate numbers are an accepted convention (0005 ×2); distinct filenames keyed by `app.schema_migrations` PK (migrate.sh:40); re-verify the tree number at Wave 4 authoring time (SM §5.6) |
| 5 | CI flake / shard drift | Classify + fix in the same PR (PM §5); add every new test file to a shard matrix entry (guard ci.yml:249–259); 120s per-test timeout already configured (pytest.ini:3) |
| 6 | Pre-merge transitional 500s for multi-membership users (F1 window: Wave-2 merge → Archit's merge) | §6 mitigation (idempotent defensive INSERT, assert → re-read + deliberate 4xx, draft-save 4xx); pre-merge test 2b proves deterministic non-500 under old keys; window bounded + documented in runbook/PR description; CI fixtures are single-event, so test 2b is the only pre-merge evidence |

---

## 9. Effort/risk estimates per wave

| Wave | Size | Confidence | Dominant risk |
| --- | --- | --- | --- |
| 0 | S (mostly complete; plan-review loop remains) | High | reviewer turnaround |
| 1 | S/M | High | PG provisioning outcome |
| 2 | **L** (~38 work items + F1 transitional guards across 10 files) | Medium-high | signature-change blast radius into tests/callers (QM T4); F1 transitional window (test 2b) |
| 3 | M (gated) | Medium (owner-dependent) | identity semantics; login ambiguity (AEB §7) |
| 4 | M | High | EXPLAIN verdict on the review index; preflight data state |
| 5 | M/L | Medium | Archit PR timing/merge state |
| 6 | S | High | documentation completeness for DoD (SP §12) |

**Assumptions (labeled):** ASSUMPTION-1: Archit's PR #93 lands materially as fetched (AS basis; re-verified at Wave 5). ASSUMPTION-2: `pgserver`-style pip bundling or a binaries download works in this sandbox (network verified reachable; attempt outcome recorded, not assumed, in Wave 1). (Former ASSUMPTION-3 - no competing `0026_*` on fork `main` - is now a **Wave-4 exit criterion** per F10, not a standing assumption.) All other factual claims are cited to the Wave-0 inventory documents and current-tree reads (SM/QM/AEB/AS/SP + conftest.py/migrate.sh/dev_db.sh/ci.yml), corroborated by PLAN_REVIEW's 18/18 verified spot-checks.
