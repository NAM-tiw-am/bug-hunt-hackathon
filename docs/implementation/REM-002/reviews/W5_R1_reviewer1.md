# REM-002 Wave 5 — Review 1, Reviewer 1 (security, fresh context)

- **Task ID:** W5-R1-a
- **Reviewer:** Code-review agent 1 (security, no prior context)
- **Scope:** adversarial verification of commit `b2aea03` ("Wave 5: adversarial verification, derived readiness evidence, docs, dead-code removal"; diff base `25e6437`) against the Wave 5 claim: `scripts/verify_split.py` (7 checks, never prints secrets, exit≠0 on FAIL), evidence-derived `gt_process_split` readiness item, `tests/test_adversarial_isolation.py` (12 items, no DB), truthful docs, EVALUATOR_SPLIT dead-code removal, honest TODO.md.
- **Governing spec:** `docs/implementation/REM-002/SPEC.md` §8 (readiness), §9 (required tests/evidence), §13 (Definition of Done). Docs read: STATUS.md, WAVE_LOG.md (Wave 5), EVIDENCE.md, OPERATIONS.md.
- **Verdict: SATISFIED.** No blockers, no majors. 2 MINOR + 3 NOTEs, all with evidence below.

---

## Part 1 — `scripts/verify_split.py` (read in full, 550 lines) — VERIFIED

**Each check verifies what it claims:**

- **[a] env purity** boots the participant app through its REAL lifespan in a subprocess carrying the CURRENT environment (`_BOOT_SNIPPET`: `async with pa.lifespan(pa.app)` — exactly what uvicorn does, no testclient/httpx). Forbidden names are computed with the SAME predicate as production startup (`config.is_forbidden_participant_env`), so the check cannot drift from the rule. Present forbidden name → FAIL naming the variables; boot failure → FAIL with the last traceback line passed through `redact()`.
- **[b] import graph** boots in a scrubbed env (same matcher), snapshots `sys.modules` against `config.FORBIDDEN_PARTICIPANT_MODULES` **plus** the `app.routers.admin*` / `app.evaluator*` prefixes — identical matcher to `validate_participant_startup`; the forbidden list is imported INSIDE the subprocess from config, so it cannot drift.
- **[c] route registry** reuses `iter_route_signatures` + `iter_nonstandard_route_objects` (the lazy-include/Mount-aware walkers) and has an explicit anti-vacuity guard: empty signature list → FAIL "route walker resolved no participant routes (check would pass vacuously)".
- **[d] staff surface** constructs the staff app with NO GT url and fails if any of 9 representative staff/GT-authoring routes is missing.
- **[e]/[f]** delegate to the mutation-tested guard (`--compose-check`) and the built-bytes artifact scanner.
- **[g] DB role matrix** — 27 probes: app_api gt-denied (SELECT + INSERT), gt_reader SELECT on exactly the 4 evaluator tables + denied UPDATE/DELETE/INSERT/TRUNCATE/CREATE/`gt_test_cases`/`gt_revisions`/`app.submissions`, gt_author INSERT/UPDATE on the 5 authoring tables + denied DELETE/TRUNCATE/CREATE/`gt_test_cases`/`app.users`. Denial expectation matches only `InsufficientPrivilege`; any other psycopg error is recorded as a probe FAILURE (conservative). All write-probe statements are no-op-shaped and wrapped in `rollback()` (TRUNCATE/DDL are transactional in PG) — nothing persists.

**Secret-leak analysis (DSN parsing / error paths / subprocess relay):** output is names-only by design — forbidden variables by name, module names, route paths, masked DSN targets (`postgresql://<role>:***@host:port/db`). Subprocess output is never relayed wholesale: only the last line of a failed boot ([a]/[b]), the last line of guard/scanner output ([e]/[f]), or the first line of a psycopg error ([g]), each through `redact()`. DB passwords are read from env/`*_dev` defaults into in-memory DSNs only; the masked form is what reaches every message.

**Exit-code contract:** `return 0 if counts[FAIL] == 0 else 1` — any FAIL → nonzero; a check that *crashes* is converted to FAIL by the `except` in `main()` (a crashing check can never yield a false CLEAN). SKIP → exit 0, which is the documented contract ("Exit status 0 = no FAIL"); see NOTE-1.

**Vacuous-pass analysis:** [c] has the explicit empty-walker FAIL; [a]/[b] require the literal `BOOTED`/`CLEAN` sentinels from the subprocess; [e]/[f]/[g] SKIP (never PASS) when the prerequisite is absent — a SKIP is loudly labeled "NOT evidence" on stdout, in the report, in the seed note, in OPERATIONS.md and STATUS.md, and the certifying policy requires zero FAIL **and zero SKIP**. No path turns a missing prerequisite into a PASS.

**Executed probes (all under `/tmp/w5r1`; no docker/pip; worktree clean after — `git status --porcelain` empty):**

1. `python3 scripts/verify_split.py --no-write` → `6 PASS, 0 FAIL, 1 SKIP -> CLEAN`, exit 0 ([f] PASS here because `frontend/dist` is built in this workspace; on a fresh checkout it SKIPs — documented in STATUS.md).
2. Canary injection (`DATABASE_URL_GT=postgresql://gt_admin:<canary-with-@-and-/>…` + `GT_AUTHOR_PASSWORD=<canary>`): exit **1**; `FAIL [a] … forbidden GT env name(s) present in this environment: DATABASE_URL_GT, GT_AUTHOR_PASSWORD`; canary appears **0 times** in the full output (name-only failure, exactly as claimed).
3. Fake-PG listener (socket on 127.0.0.1:55432 that accepts and closes — reachable but not PostgreSQL): `[g]` → `FAIL 27/27 role probes failed at postgresql://<role>:***@127.0.0.1:55432/bughunt: … server closed the connection unexpectedly`, exit 1. A reachable-but-wrong server is a FAIL, not a SKIP and not a PASS — the conservative direction. This is also the first execution of the DB probe branch anywhere (it had never run locally or in CI before).
4. `--no-write` leaves the committed EVIDENCE.md byte-identical (diff clean); `--output /tmp/…` writes elsewhere; no repo file is touched by a `--no-write` run.

## Part 2 — Readiness honesty (seed.py + OPERATIONS.md + docs) — VERIFIED

- `seed.py` (lines 747-788): all 9 readiness items seed via a 4-tuple into an INSERT that carries **no state column**; migration 0001:186 defines `state VARCHAR(20) DEFAULT 'unchecked' NOT NULL`, so every item — `gt_process_split` deliberately included — starts unchecked. Pinned by `test_gt_process_split_readiness_item_is_evidence_derived` (asserts "state"/"checked_at" absent from the INSERT column list).
- The `gt_process_split` **label** names the command ("run scripts/verify_split.py in the deployment environment"); the **note** carries the full policy: run FROM the deployment environment, every check PASS, DB check may not SKIP, attach EVIDENCE.md, "it must remain unchecked while any check FAILs or SKIPs", and — honestly — that the manual readiness state endpoint exists by pre-existing framework design and policy forbids using it without attached evidence.
- **The honest boundary is documented, not oversold:** OPERATIONS.md "Readiness item `gt_process_split`" §"Known boundary, recorded owner decision" states plainly that the staff-owned PUT endpoint can still technically mark ANY item checked (REM-005 framework design, deliberately untouched), that enforcement is policy + evidence + auditable `readiness.updated` entries, and that hard endpoint-level coupling (PUT consulting verify_split output) is an owner decision, NOT implemented in Wave 5. WAVE_LOG Wave 5 records the same. Spec §8's "must not let an operator manually mark the process boundary true" is therefore satisfied operationally/policy-wise and the residual is disclosed — the right call under SPEC §12 ("record the open decision … keep the affected deployment gate closed"), which is exactly what DECISIONS.md D-003 + the closed gates do.
- No oversell in docs: repo grep for `deployed|verified in production|in production` across the REM-002 docs + wave-5-touched docs returns only future-tense checklist items (RELEASE_PLAN_D1:79), historical narrative, and spec recommendations; the honesty markers are present and accurate ("not yet executed on the target VM" — SYSTEM_ARCHITECTURE.md:188; "runtime unverified" — DEPLOYMENT_RUNBOOK.md:8/69/76/249).

## Part 3 — `tests/test_adversarial_isolation.py` (read in full) — VERIFIED

12 collected items (8 functions, one parametrized ×4), all real properties, no tautologies:

1. Runs the actual tool as a subprocess in a scrubbed env; asserts exit 0, `PASS [a..e]`, adaptive `[f]` (PASS iff dist built, else honest SKIP), deterministic `[g]` SKIP at the dead port, `0 FAIL`, CLEAN verdict, and the report file's content (results table, "zero FAIL **and zero SKIP**", exact rerun command).
2. Canary probe (see Part 1 #2) as a permanent regression: exit≠0, FAIL [a], name present, canary absent.
3. Compose: participant service env/depends_on carry nothing naming staff-api; staff-api publishes no port; api ports loopback-only — real `yaml.safe_load` assertions.
4. Compose DSN roles exactly `{app_api}` / `{admin_api, gt_author}` / `{evaluator_app, gt_reader}`, pairwise disjoint, split entrypoints pinned.
5. `e2e_journey.py` source-pinned to the split contract (`--staff-base`, `STAFF_BASE != BASE`, one 404 probe per staff family incl. `/v1/testing` + jobs-cancel + `detail=full`); the journey itself executes live in the CI backend-e2e job.
6. systemd: 3 entrypoints, 3 DISTINCT env files, no `Environment=` inlines, no GT DSN in the participant unit's ACTIVE lines (comment-blind), staff loopback bind, `app.main` absent.
7. seed.py `gt_process_split` pinned evidence-derived (label names the command, note carries the policy, INSERT has no state column).
8. CI-reference guard: SKIPs with the lead instruction until ci.yml lists the file, then hardens into a pin.
9-12. Evidence-toolchain presence (verify_split, both guards, e2e journey).

**CI-reference status:** ci.yml at HEAD lists the file — `process-isolation` job runs `pytest tests/test_process_isolation.py tests/test_adversarial_isolation.py` (ci.yml:303) plus `python3 ../scripts/verify_split.py --no-write` (ci.yml:306) and `check_no_evaluator_split.sh --compose-check` (ci.yml:314). The REM-081 shard guard (ci.yml:251) fails on any unlisted test file. Executed: the full three-file battery → **75 passed, 0 skipped** (75 collected) — the CI-reference test now passes as a hard pin, exactly as designed.

## Part 4 — Dead-code removal — VERIFIED

- `config.py` EVALUATOR_SPLIT occurrences: exactly **3** — line 489 (the ONE live reference: the `FORBIDDEN_PARTICIPANT_ENV_EXACT` entry that rejects the variable) + 2 deletion-history prose (84, 374). No shipped code path reads it; `validate_combined_app_production_config` no longer exists.
- `test_config.py::test_evaluator_split_is_referenced_nowhere_in_shipped_code_paths` is genuinely AST-exact: exactly ONE string constant **equal to** `"EVALUATOR_SPLIT"` in the module, and it must be an element of the `FORBIDDEN_PARTICIPANT_ENV_EXACT` tuple assignment; no `Name`/identifier; `validate_production_config` source must not contain `os.environ.get("EVALUATOR_SPLIT"`; plus a behavioral refusal test (setting it yields a violation naming the variable). Docstring prose mentions don't count because the walk uses `==` equality, not substring — the test cannot be fooled by comments, and I confirmed the live count by grep (3).
- `test_process_isolation.py::test_evaluator_split_acknowledgment_is_dead_code` extended: function-absence, `app/main.py` stays deleted, and a 5-entrypoint scan (participant/staff/worker/evaluator_worker/seed) for both the removed gate and any `EVALUATOR_SPLIT` read.
- Guard: `bash scripts/check_no_evaluator_split.sh` → OK (exit 0); `--compose-check` → OK (exit 0, both blocks). Allowlist bounds are exact and match reality: `config.py=3`, `seed.py=1`, `verify_split.py=3` (grep-verified). The count-bounded design means a NEW reference (not just a new file) forces a conscious allowlist update.

## Part 5 — TODO.md honesty — VERIFIED (quoted)

> `- [ ] **AUD-038 / REM-002: evaluator-GT process split — IMPLEMENTATION COMPLETE on PR #71 (Waves 0-5); production deployment evidence + owner decisions remain.**` … `NOT done — this stays unchecked until: (1) the split is deployed and verify_split.py evidence is produced FROM the deployment environment (compose/systemd on the target VM; manifests are committed and structurally asserted but never booted there); (2) owner decisions close (DECISIONS.md D-003): admin hostname + Cloudflare Access availability (D-001), production cutover date, and legacy gt_admin/scheduler revocation after credential rotation; (3) the two review cycles for Wave 5 complete per the REM-002 review contract.`

Unchecked, enumerates the local/CI-verifiable evidence, and names the three open gates — matching SPEC §13 ("Docs, TODO status and exact-head test/deployment evidence are updated honestly"; no closure without deployment evidence). No doc claims deployment happened (Part 2 grep).

## Part 6 — SPEC §9 coverage (nothing silently missing)

| §9 category | Where satisfied |
|---|---|
| AST/import-graph test | `test_process_isolation.py` (import graph + allowlists) + verify_split [b] |
| Router registry test | `test_process_isolation.py` (exact frozenset inventories 78/102) + verify_split [c] |
| Settings test (reject GT vars; boot without) | `test_config.py` + `test_process_isolation.py` fail-closed battery + verify_split [a] |
| Frontend artifact scan | CI `frontend-quality` builds both artifacts + `check_participant_bundle.sh` on emitted bytes (ci.yml:460-463) + verify_split [f] |
| PG integration: app_api gt-denied; gt_reader SELECT-only; gt_author bounded | `test_db_role_grants.py` on CI PG (ci.yml:132) + verify_split [g] probes — **[g] from the deployment environment is the explicitly deferred piece** (owner-gated, TODO gate 1) |
| Process/runtime: clean-env boot; injected GT var fail-closed; GT-engine unavailability | `test_process_isolation.py` + verify_split [a]/[b] + `test_gt_isolation.py` |
| Process/runtime: participant cannot reach GT-authoring service | Manifest-level pinned (adversarial tests 3/4/6: no address/credential/dependency, no published port, loopback) + live CI backend-e2e split stack; **live network segmentation on a real deployment deferred to owner decision D-003 — documented in the test file docstring itself, not silent** |
| Process/runtime: evaluator + staff with own env files, distinct identities | adversarial compose/systemd tests + CI backend-e2e per-role DSNs (ci.yml:398-411) |
| E2E regression (participant journey; evaluator read-only GT; staff authoring step-up/freeze/audit; staff-only routes; publication barrier/redaction/answer-key-not-served) | CI `backend-e2e` (`e2e_journey.py --staff-base` 404 probes) + `test_participant_*`, `test_results_release`, `test_hidden_test_route`, flag-hygiene suites |

## Part 7 — Executed verification summary

- `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_adversarial_isolation.py -q` → **75 passed** (0 skipped; 75 collected; the wave-5 log's "74 passed, 1 skipped" was pre-ci.yml-wiring — the wiring landed in this commit, converting the skip into the hard pin).
- `python3 scripts/verify_split.py --no-write` → exit 0, 6 PASS / 0 FAIL / 1 SKIP [g] (no PG in sandbox — honestly SKIPped, not evidence).
- `bash scripts/check_no_evaluator_split.sh` and `--compose-check` → both OK, exit 0; occurrence counts exact (3/1/3).
- `ruff check .` + `ruff format --check .` clean from `backend/` (133 files) AND from the repo root (412 files, incl. `scripts/`).
- Probes: canary injection (exit 1, names only, 0 canary occurrences), fake-PG listener (FAIL 27/27, not SKIP), `--no-write` no-clobber, `--output` redirect. Worktree clean after all probes.

## Findings

**BLOCKER:** none.

**MAJOR:** none.

**MINOR-1 — `redact()` DSN-password backstop fails for passwords containing `/` or `@`** (`scripts/verify_split.py:72-77`). Probe (`/tmp/w5r1/redact_probe.py`): `redact("postgresql://app_api:pa/ss@db:5432/bughunt")` returns the DSN **verbatim** (password fully visible — the regex `([^@/\s]+)(@)` can never span a `/`), and `p@ssw0rd` partially leaks as `***@ssw0rd`. No current output path demonstrably prints a DSN (the design is names-only; canary probe clean), so this is a defect in the defense-in-depth backstop, not a live leak — but the backstop exists precisely for the unexpected traceback/error line. Fix: mask the whole credential segment (e.g. `urlsplit`-based rebuild, or match greedily to the last `@` of the authority). One-line change; add a redact unit test to the adversarial file.

**MINOR-2 — Wave 4→5 handoff dropped: `backend/worker.py::main()` retirement decision.** WAVE_LOG Wave 4 handoff (4): "`worker.py` main() remains as the legacy library entrypoint (no manifest references it; **W5 decides its retirement**)." The Wave 5 log, STATUS.md and DECISIONS.md record no decision; the module still ships an **unpinned, GT-holding combined entrypoint** (`worker.py:288` — requires `DATABASE_URL_GT`, accepts ANY DSN roles, no identity pinning, unlike `evaluator_worker.py` which refuses any other role pair), and its in-file comments are now stale ("Wave 4 retires this one" — Wave 4 retired it from manifests only). No manifest/CI/run_dev references it (verified) and the guard/tests scan it, so this is not a shipped-configuration violation — but it is the exact operator-misuse path REM-002 exists to close, and the promised decision is unrecorded. Fix: delete `main()` (keep `run_loop` as the library) in a follow-up, or record the explicit owner decision.

**NOTE-1 — SKIP yields exit 0 (by design).** The contract is "exit≠0 on FAIL" and SKIPs are excluded; a consumer gating only on the exit code could mistake a SKIP-laden run for evidence. In-tree mitigations are real and repeated in four places (tool stdout "SKIPPED checks are NOT evidence", report, seed note, OPERATIONS.md), the CI usage is honestly labeled "Live deploy-time evidence run (non-DB checks…)", and the certifying policy requires zero FAIL AND zero SKIP. Optional hardening for scripting: a `--strict` flag (nonzero on any SKIP).

**NOTE-2 — spot-check nature of [d]/[g] scope.** [d] requires 9 representative staff routes and reports the count (102); full equality is pinned by the exact frozenset inventories in `test_process_isolation.py`. [g] covers the GT-side matrix only (app_api/gt_reader/gt_author) — app-side `admin_api`/`evaluator_app` grants are covered by CI `test_db_role_grants.py`. Both scopes are honestly named in the check labels/docstrings; not oversold.

**NOTE-3 — committed EVIDENCE.md self-describes as revision `25e6437`** (the pre-commit HEAD when the report was generated) while the file first exists at `b2aea03` — the inherent chicken-and-egg of committing a generated report with its generator. The "GENERATED FILE — do not edit by hand; regenerate" contract keeps it honest, and my re-run reproduces identical rows. Recommend one regeneration at the wave-5 head so the shipped report matches the tree that ships it.

## Conclusion

The Wave 5 claim is accurate on every point I could attack: the evidence tool's checks are real (including the never-before-executed DB probe branch, which I exercised adversarially), the secret-discipline claim held under canary probing, the readiness item is genuinely evidence-derived with the honest boundary disclosed rather than oversold, the 12 adversarial tests assert real properties and now all pass with the CI wiring in place, the dead-code removal is exact and triple-pinned, and TODO/docs make no false deployment claims. Both MINORs are cheap, well-scoped fixes; neither blocks the wave. Per SPEC §13 the program still correctly refuses closure: deployment-environment evidence, D-003 owner decisions, and this review cycle's second round remain open.

**Verdict: SATISFIED** (2 MINOR + 3 NOTE; no BLOCKER/MAJOR).
