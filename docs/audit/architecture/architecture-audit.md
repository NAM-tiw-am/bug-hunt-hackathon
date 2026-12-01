# Architecture Audit (Agent 9)

Audit date: 2026-12-01. Scope: layering, duplication hot-spots, evaluator modularity, process model, and the `scripts/architecture/` harnesses. Read at HEAD of `main` (`d81d725` per TODO.md). Companion documents: `security-review.md` and `performance-and-optimization.md` in this directory; cross-references to `docs/audit/backend/backend-audit.md` (Agent 3) and `docs/remediation/REM-*.json` where applicable. Every claim below was verified against the source in this audit round; line numbers are file:line at audit time.

## 1. Layering assessment

### 1.1 What the layering actually is

The documented pipeline ("request ID → size/type limits → authenticate → authorize → validate → bounded transaction → audit → stable error envelope", `backend/app/main.py:1-6`) is real and enforced in one place: `request_context_middleware` (`main.py:136-211`) does request-ID, the REM-075 client-version gate, and route-aware size limits before routing; `deps.get_principal` (`backend/app/deps.py:87-117`) re-reads `app.users`+`app.sessions` on every request so identity is always server-derived; `errors.py` produces the uniform envelope. No scoring logic lives in `main.py`. That part of the claim holds.

Below the middleware the layering is **router-centric, not service-oriented**:

- **Routers own transactions and SQL.** `routers/levels.py` (1,627 lines), `routers/admin.py` (3,177 lines), `routers/submissions.py` (620 lines) and `routers/review.py` (420 lines) each open `app_session()`, run raw `text()` SQL, enforce business rules (gates, caps, idempotency races) and write audit rows inline. There is no service layer between routers and the database. This is the F-QLT-02 portion of REM-050, still accurate.
- **Domain modules are the bright spots.** `flow.py` (399 lines) is a clean, unit-testable state machine (pointer monotonicity via `assert_forward`, `flow.py:36-42`; `FOR UPDATE` serialization via `get_pointer_for_update`, `flow.py:74-88`). `jobs.py` (321 lines) is a proper queue primitive: claim committed before work (`jobs.py:278-303`), leases, DB-clock arithmetic, bounded retries. `tenancy.py` centralizes the tenant predicate with non-enumerating 404s. These are what a service layer would look like; they exist only where the v3.6 work built them (`workspace.py`, `workspace_submissions.py`, `execution/`).
- **Worker/domain imports private router helpers — a real layering inversion.** `auto_submit.py:30` imports `MAX_LOCATIONS, FlagIn, _compute_diff_from_draft, _stage_computed_diff, _validate_flag` from `routers/levels.py`, and `auto_submit.py:148` calls `_compute_diff_from_draft` (which itself does an inline `import difflib`, `levels.py:1429`). The deadline scanner — a worker-domain component — reaches into the HTTP layer for its payload builders. The underscore-prefixed names signal private. This is F-QLT-04 from REM-050, still present. Same pattern, smaller: `evaluator.py:267` and `flow.py:109,117,126,179` use `__import__("uuid")`/`__import__("json")` inline (6 occurrences across `app/`, countable with `grep -rn "__import__"`), the F-QLT-05 antipattern.
- **`models_app.py` (36,289 bytes, dead ORM layer) duplicates the SQL schema** — the F-QLT-12 claim; verified: routers and workers use raw `text()` SQL exclusively, and no module in `app/` imports the ORM models (spot-checked `grep` for `models_app` imports in routers/workers: none).

### 1.2 Router/services/evaluator/job-queue separation, rated

| Boundary | State | Evidence |
| --- | --- | --- |
| Middleware vs handlers | **Good** | size/version/error envelope centralized in `main.py:136-254` |
| Routers vs domain logic | **Weak** | business transactions inline in 4 god routers; `admin.py` at 3,177 lines |
| Domain modules (flow, tenancy, jobs, matching, scoring) | **Good where they exist** | `flow.py`, `jobs.py`, `tenancy.py`, `scoring.py`, `matching.py` are importable and unit-testable |
| Evaluator vs routers | **Mixed** | evaluators are job handlers (good), but `auto_submit.py:30` imports router internals (bad) |
| Job queue vs handlers | **Good** | claim outside transaction (`jobs.py:294-296`), handler registry, idempotent handlers, `stage_release_blockers` barrier (`jobs.py:38-126`) |
| Worker vs API process | **Adequate for D1** | see §4 process model |

## 2. Duplication hot-spots

### 2.1 Two submission paths: `levels.py` vs `workspace_submissions.py`

Both paths produce `level_artifact` submissions and enqueue `evaluate_level_submission`:

- `routers/levels.py:1116-1424` — `submit_level`: pointer `FOR UPDATE` (`levels.py:1168`) → stage row `FOR UPDATE` (`levels.py:1210`) → one `clock_timestamp()` read (`levels.py:1211`) → validation order → insert + `evaluate_level_submission` + `refresh_leaderboard` + audit.
- `app/workspace_submissions.py:124-403` — `submit_workspace_level`: documented lock order pointer → stage → workspace mutex → workspace row (`workspace_submissions.py:10-14`), epoch advance, immutable shell insert, same handler enqueue.

These are **not clones**: the levels path is a legacy full-payload submission (draft/diff/artifact materialized inline), the workspace path is the v3.6 fenced submission (epoch watermark, `uq_submissions_workspace_final` convergence, `materializing` state). But they are two authorities for "a team's final L3/L4 submission exists" — one keyed on the participant pointer + idempotency key, the other on the workspace epoch + partial unique index. Both are deadlock-safe (identical pointer→stage lock order, `workspace_submissions.py:10-14` vs `levels.py:1168-1211`), and both converge via IntegrityError replay (`levels.py:1307-1374`; `workspace_submissions.py:50-52`). The risk is divergence of *gates*, not locks: `levels.py:1217-1220` still accepts `stage["status"] == "armed"` (F-C-03) while the fence path (`workspace.py:290-301`, `check_stage_open_for_editing`) accepts `draft/armed/active` deliberately. A third near-copy exists in `auto_submit.py:247-274` (the scanner's own INSERT with the same shape). **Verdict: two-and-a-half implementations of one domain rule, tolerable today, the first thing to consolidate into `flow.py`/a submission service.** (Cross-ref: `docs/audit/backend/backend-audit.md` §2.2 flagged the same pair.)

Also duplicated nearly line-for-line: classic drafts in `routers/submissions.py:561-620` (`app.drafts`) vs level drafts in `levels.py:499-567` (`app.level_drafts`) — two stores, two routers, one concept.

### 2.2 `review.py` vs `evaluator.py` decision paths (REM-050)

REM-050 (`scripts/findings/REM-050.json`, status confirmed, P2) says evaluator/review code is duplicated with a weak domain/service boundary. Verified still true, with a code comment admitting it: `routers/review.py:287` — `# REFACTOR (REM-050): decision handling duplicated with evaluator.apply_review_outcome; extract a shared review-outcome service in v2.`

The concrete duplication is the **decision→status vocabulary mapped in two places**:

- `review.py:342-349` maps `{accept_full: decided, accept_partial: decided, duplicate: duplicate, reject_invalid: rejected_auto, unplanned_valid: decided, needs_second_review: in_review}` and writes `app.submissions.status` directly (`review.py:389-392`).
- `evaluator.py:383-…` `apply_review_outcome` re-reads the persisted review and *re-derives* the same terminal states plus ledger effects (accept → code_review components at `evaluator.py:416-467`; reject → reversal entries + claim release at `evaluator.py:470-528`; unplanned_valid → synthetic unit at `evaluator.py:529-560`).

Both maintain the "keep in lockstep" comment (`review.py:339`). The split is deliberate (the router terminalizes synchronously so `open_items == 0` holds without waiting for the worker, `review.py:377-388`) but the shared vocabulary is hand-copied, and a change to one mapping silently desyncs the other — exactly the regression risk REM-050 describes. `matching.py` repeats the pattern internally: `decide()` (`matching.py:128-206`) and `decide_multi()` (`matching.py:209-289`) share the category-family scoring, combined-score formula, sort, duplicate check and threshold structure by copy (compare `matching.py:170-175` with `matching.py:271-276`), differing only in location aggregation and the coverage gate.

### 2.3 The modular-evaluator gap: design vs code

`docs/EVALUATION_PIPELINE_DESIGN.md` (status line 1: "draft design note… the proposed interface is UNVERIFIED until it is built and tested") describes a package **that does not exist**:

- Design §"Decision" specifies `backend/app/evaluation/` with `context.py`, `registry.py`, `ground_truth.py`, `decisions.py`, `level1.py`…`level4.py` and an `evaluate(ctx) -> EvaluationResult` interface (design lines 49-71).
- Reality: `backend/app/evaluation/` does not exist (`ls backend/app/` — only `routers/` and `execution/` packages). All four levels run through the single `evaluate_level_submission` handler in `evaluator_level.py:104-372`, which branches on `level_no >= 2` to choose `decide_multi()` vs `decide()` (`evaluator_level.py:204-224`) and opens a review item for L3/4 artifacts (`evaluator_level.py:127-143`).

The design document itself is honest about this (its "Current mechanism, verified facts" section, lines 13-41, accurately describes the code), so this is a **design-debt gap, not a false claim**: the doc says "do not add another `if level_no == ...` branch to a shared handler" (line 170) while the code has exactly one. The specific defects the design lists as motivations are real and confirmed:

- client-influenced level selection: `evaluator_level.py:178-183` — `level_no` falls back to `payload_data.get("level_no")` or the job payload when the stage is not a level stage (design line 18-20 calls this out);
- `apply_review_outcome` reads only `code_quality` and `root_cause` from the rubric (`evaluator.py:429-432`), ignoring `testing`/`evidence` (design lines 26-28);
- L3/4 artifacts never create award claims, so an accepted artifact review pays no ledger points (design lines 29-31; `evaluator.py:402-408` iterates `app.award_claims` for the submission, which artifact submissions never populate);
- `record_test_results` rejects every kind except `bug_report`/`level_report` (design lines 32-34).

**Rating: the design is sound and self-aware; the gap is that 100% of it is unimplemented.** Anyone reading `docs/EVALUATION_PIPELINE_DESIGN.md` as describing the system would be misled by the file name, not by the text.

## 3. Process model

The deployment is **one API process + one worker process**, started by `scripts/run_dev.sh:36-37` (`nohup uvicorn app.main:app --port 8100` and `nohup worker.py`) — F-D-01 (no compose/systemd/supervisor) still true; process supervision is nohup.

- **API process**: single uvicorn, sync SQLAlchemy (psycopg), in-process rate limiting (`deps.py:27-65`, per-process by design, documented). It mounts participant, review, admin and GT-authoring routers **in one process** — `main.py:256-274` includes `admin`, `admin_levels`, `admin_malpractice`, `review`, `workspace`, `execution` alongside participant routers. `db.py:44-47` constructs both `app_engine` (app_api role) and `gt_engine` (gt_admin) in this process. This is the REM-002 CRITICAL pre-split state: the participant API process holds the GT credential. Compensating controls are real: `validate_production_config()` refuses production boot without `EVALUATOR_SPLIT=1` (`config.py:239-249`), `main.py:96-100` logs the warning every production boot, and `tests/test_gt_isolation.py` regression-tests the SQL-role boundary. The health probe surfaces the scheduler-leader advisory lock so an operator can see the scan is alive (`main.py:310-324`).
- **Worker process** (`worker.py`): polls every 2 s, drains ≤20 jobs per pass, and the **elected leader** (pg advisory lock on a dedicated autocommit connection, `worker.py:53-115`) additionally runs the singleton scans in order: auto-submit (`worker.py:124-131`), fenced workspace auto-submit, artifact materialization, unjudged backfill, git backfill, execution dispatch cycle, advisory scan (`worker.py:133-207`). Notable honest trade-off: the execution attempt loop is **synchronous on the leader** (`worker.py:184-191`), so a long attempt delays the poll loop — accepted because the fallback slot is serial anyway (§13.1).
- **Runner flags**: no separate runner process exists in this repo. The "runner" surfaces are (a) the operator-configured hidden-test subprocess (`levels.py:1594` `subprocess.run([runner, level, team, cv], timeout=…)`) — run *inside the API process*, double-gated by `flag_hidden_tests_enabled` and `settings.hidden_test_runner_path` (`levels.py:1563-1570`); and (b) the v3.6 execution plane (Podman on a fallback VM, `execution/executors.py`), which is flag-gated **off by default** (`flag_execution_enabled`, ceiling `execution_enabled=False`; `ARCHITECTURE_V3_6.md` §5). REM-002's planned "separate evaluator service" is a future third process, not a current one.
- Multi-replica story: rate limiting and the audit chain assume a single API replica (documented, `SECURITY_ARCHITECTURE.md` §4/§9); the job queue itself is replica-safe (`FOR UPDATE SKIP LOCKED`).

## 4. What `scripts/architecture/*` is for

Verdict: **rehearsal/evidence tooling, not product code, and not load testing.** They are the "outside judge" mandated by the v3.6 spec §17/§20 — runnable predicates that exit nonzero on any failed gate and write a signed run record under `docs/architecture-evidence/<run-id>/` (`scripts/architecture/README.md`):

| Script | Spec | Purpose | Product or tooling? |
| --- | --- | --- | --- |
| `evidence.py` | §17.1 | shared run-record writer, threshold registry | tooling (library for the other four) |
| `durability_kill.py` | §20.1 | kills the API at commit boundaries (`--inject-at post_commit/before_commit/...`) and asserts exactly-once receipts | rehearsal harness; requires the dev-only `/v1/testing/faults` fault hook (`app/testing_faults.py`, double-gated, default off) |
| `route_measure.py` | §20.2 | frontend bundle budgets (editor+language ≤ 250 KiB, cold assets ≤ 2 MiB, VPS-only origins, no CRDT) | rehearsal harness over a built `frontend/dist` |
| `wifi_rehearsal.py` | §20.3 | collaboration thresholds under declared AP impairment profiles; recomputes §14 byte totals | rehearsal harness; arithmetic predicates run offline today |
| `judging_drain.py` | §20.5 | two-pass judging drain ≤ 12,600 s window at the 72/50-submission cap | rehearsal harness; offline arithmetic over an attempts JSON |
| `worker_churn.py` | §20.4 | churn/placement audit; O18-conditional, records `not_applicable` with the laptop tier off (the default) | rehearsal harness |

They are covered by `backend/tests/test_architecture_harnesses.py` (44 contract tests, no DB needed) and documented in `ARCHITECTURE_V3_6.md` §1/§12. The dev-only surfaces they drive (`/v1/testing/*`) are themselves documented in `docs/BEYOND_SPEC.md` and default-off. **They are distinct from the actual (also-unrun) load test, `scripts/load_test.py`**, which measures p95 polling/submission latency against a running stack and appends to `docs/LOAD_TEST_REPORT.md` — still marked "SCRIPT READY, MEASUREMENT PENDING". Confusingly, `docs/PERFORMANCE_AND_CAPACITY.md` §2 says "no load-test scripts exist" while `scripts/load_test.py` exists; that doc sentence is stale relative to the LOAD_TEST_REPORT file it links (see performance report §5).

## 5. Defects vs hypothetical scalability (summary)

**Real, present defects (this round's confirmation):**

1. Layering inversion: worker-domain `auto_submit.py` imports private router helpers (`auto_submit.py:30`), plus 6 `__import__` inline-import antipatterns.
2. REM-050 duplication confirmed: review/evaluator decision vocabulary maintained in lockstep by hand (`review.py:287,339-349` vs `evaluator.py:383+`); `matching.py` `decide`/`decide_multi` share copied scoring structure.
3. Two (three, counting the auto-submit scanner's inline INSERT, `auto_submit.py:247-274`) parallel final-submission implementations with different gate vocabularies.
4. `EVALUATION_PIPELINE_DESIGN.md`'s `evaluation/` package does not exist; all four levels share one handler with `level_no` branching and a client-influenced fallback (`evaluator_level.py:178-183`).
5. No service layer for the two god routers (`admin.py` 3,177 lines, `levels.py` 1,627 lines); ORM model layer dead code.

**Hypothetical scalability (not defects at D1 scale, explicitly framed as such):**

- Single uvicorn process and in-process rate limits: correct for the single-replica D1 profile the docs commit to (`SECURITY_ARCHITECTURE.md` §4); only becomes a defect if multi-replica is attempted without the documented Redis limiter.
- Synchronous worker + single-threaded leader scans: bounded by the 50-participant cap and the single fallback execution slot; the leader-election advisory lock means N workers would still have exactly one scanner.
- `FOR UPDATE` stage-row serialization on the submit path: milliseconds of hold time at event scale (see performance report §3); a problem only if the cap is raised 10×.

The distinction matters for prioritization: nothing in the "hypothetical" list blocks a 50-participant event; items 1-4 above raise real regression risk every time submission or review logic is touched.

## 6. Recommended sequence (owner decisions, not blockers)

1. Extract the shared decision/status vocabulary and review-outcome service (REM-050 step 2) before the next review-pipeline change.
2. Move `_validate_flag`/`_compute_diff_from_draft`/`_stage_computed_diff` out of `routers/levels.py` into a domain module so `auto_submit.py` stops importing router internals; fold the scanner's inline INSERT into the same module.
3. Either schedule the `evaluation/` package from `EVALUATION_PIPELINE_DESIGN.md` or mark the document clearly as future-work at the top of every consumer-facing doc trail; fix the client-influenced `level_no` fallback now (it is a small, self-contained fix in `evaluator_level.py:178-183`).
4. Track the evaluator process split (REM-002) as the only architecture change with a security dimension; the interim fail-closed config gate is currently the honest state.
