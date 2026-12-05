# REM-002 Wave 5 — Review 1, Reviewer 2 (IMPLEMENTATION / TEST / CI, fresh context)

- **Task ID:** W5-R1-b
- **Wave / commit under review:** Wave 5 = `b2aea03` (diff base `25e6437`)
- **Scope per assignment:** `scripts/verify_split.py` engineering quality, `backend/tests/test_adversarial_isolation.py`, `backend/seed.py` readiness change, `test_config.py`/`test_process_isolation.py` dead-code swap, CI end-state (`.github/workflows/ci.yml`, shard guard), docs diffs (SYSTEM_ARCHITECTURE / CI_CD_PIPELINE / TESTING_STRATEGY / ONBOARDING / RELEASE_PLAN_D1 / PRODUCT_SPEC / route-inventory / TODO.md). Spec §8/§9/§13.
- **Reviewer:** implementation/test/CI focus, no prior context.
- **Verdict: SATISFIED.** No blockers, no majors. **2 MINOR (doc/record drift inside the same commit) + 4 NOTEs.** All executable checks green, including the full three-file battery in both orders, the guard script in both modes, and `verify_split.py --no-write` from a clean tree.

## Evidence base (executed, no docker/pip; probes under `/tmp/w5r1b`; worktree clean after every run)

- `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_adversarial_isolation.py -q --timeout=240` → **75 passed, 0 failed, 0 skipped** (also green in reversed file order → no order-dependence).
- `tests/test_adversarial_isolation.py -v` → **12/12 PASSED** — including `test_this_file_is_referenced_by_ci`, which now PASSES (hard pin) because ci.yml:303 lists the file.
- `CI_PREPARED_DB=1 python3 -m pytest tests/ --collect-only -q` → **936 collected, 0 errors** (matches the expected count; 928 − 5 removed shim tests + 1 new config test + 12 adversarial).
- `ruff check .` + `ruff format --check .` → clean from **repo root** (412 files, scripts/ included) AND from `backend/` (133 files).
- `python3 scripts/verify_split.py --no-write` → `6 PASS, 0 FAIL, 1 SKIP -> CLEAN`, exit 0; `git status --porcelain` empty after (committed EVIDENCE.md byte-identical).
- `bash scripts/check_no_evaluator_split.sh` (no args) → OK, exit 0; `--compose-check` → OK, exit 0. Allowlist counts exact: config.py 3 / verify_split.py 3 / seed.py 1.
- Shard-guard simulation (python reimplementation of the ci.yml:248-254 loop): **68/68** `backend/tests/test_*.py` referenced — including `test_adversarial_isolation.py`.
- `python3` YAML parse of `.github/workflows/ci.yml` → OK, 10 jobs; `process-isolation` job has **no `services:` key** (no postgres) and its steps are exactly: checkout, setup-python, venv cache, create venv, activate venv, pytest(2 files) + `python3 ../scripts/verify_split.py --no-write`, compose-check.
- DB-probe branch probes: (i) psycopg-missing simulated via `/tmp/w5r1b/no_psycopg/psycopg.py` raising ImportError → **SKIP** with the install instruction; (ii) PG absent (nothing on 127.0.0.1:5434) → **SKIP** loud; (iii) DSNs unset → `scripts/dev_db.sh` dev defaults (`app_api_dev`/`gt_reader_dev`/`gt_author_dev`), only used when a server IS reachable; (iv) non-numeric `PGPORT` → ValueError, which `main()`'s per-check `except` converts to a controlled **FAIL** (`check raised ValueError: …`, exit 1) — not a crash, not a false SKIP.
- `py_compile` on seed.py / verify_split.py / test_adversarial_isolation.py → clean.

---

## 1. `scripts/verify_split.py` — VERIFIED

- **Subprocess handling:** every `subprocess.run` sets `timeout` (120 s boots/guard, 300 s artifact scan, 10 s git, 3 s socket, 5 s psycopg connect) and `cwd=str(REPO_ROOT)`; a `TimeoutExpired` propagates to `main()`'s per-check `except Exception` → FAIL, never a tool crash. Env is per-check by design: [a] deliberately passes the CURRENT env (that is the property under test), [b] uses `_scrubbed_env()` built with the production predicate `config.is_forbidden_participant_env` (cannot drift), [e]/[f] inherit for bash delegates that need no scrubbing. Boot snippets use the real lifespan (`async with pa.lifespan(pa.app)`) with `BOOTED`/`CLEAN` sentinels; [c] has an anti-vacuity FAIL on an empty route walk.
- **EVIDENCE.md writer:** `--no-write` short-circuits the write (verified byte-identical tree); every test invocation passes `--output <tmp_path>` (the second additionally `--no-write`), so **test runs can never clobber the committed report** — confirmed by clean `git status` after all batteries. Idempotent: repeat runs produce the identical table (78 participant / 102 staff routes both times, matching the committed inventories in `test_process_isolation.py:480/568`).
- **Ruff cleanliness:** repo-root `ruff check`/`format --check` cover scripts/ — clean (this is what `backend-quality`'s `ruff check .` from the repo root enforces in CI).
- **DB-probe SQL vs `tests/test_db_role_grants.py`:** `GT_READER_TABLES`/`GT_AUTHOR_TABLES` are the same sets as the test module's constants; statements and expectations are the same probes (gt_reader: SELECT×4 + denied UPDATE/DELETE/INSERT/TRUNCATE/CREATE/`gt_test_cases`/`gt_revisions`/`app.submissions`; gt_author: INSERT×5 + UPDATE + denied DELETE/TRUNCATE/CREATE/`gt_test_cases`/`app.users`; app_api: `app.events` sanity + gt denials). Only cosmetic difference: probe table name `verify_split_probe` vs the tests' `grant_probe` (both must be denied). Denial matching is `psycopg.errors.InsufficientPrivilege` only; any other psycopg error counts as a probe failure (conservative). Write probes are `WHERE false`-shaped plus `conn.rollback()`.
- **Crash-instead-of-SKIP question:** answered NO for all three scenarios — psycopg missing → SKIP; PG absent → SKIP (socket reachability probed BEFORE any credential is used); DSNs unset → dev defaults. The only non-SKIP edge found is a non-numeric PGPORT → controlled FAIL (NOTE-2).

## 2. `backend/tests/test_adversarial_isolation.py` — VERIFIED

- **Compose parsing matches HEAD compose:** services `api`/`staff-api`/`worker` exist; `_dsn_role` on the actual env values (including `${VAR:-default}` interpolation) yields exactly `{app_api}` / `{admin_api, gt_author}` / `{evaluator_app, gt_reader}`, pairwise disjoint; api env names/values carry no "staff" mention and no `depends_on` staff-api; staff-api has no `ports` key at all; api publishes `127.0.0.1:8100:8100` (loopback); worker entrypoint is exactly `["python", "evaluator_worker.py"]`; api has no entrypoint override (image ENTRYPOINT is the participant app — asserted on the Dockerfile by the guard).
- **CI-reference test:** PASSES at HEAD (ci.yml:303 lists the file). The skip path is now dormant but stays as the correct guard shape if the reference is ever removed.
- **Order-dependence / env leakage:** none found. `_scrubbed_env()` rebuilds from `os.environ` per call (no module-level mutation); PGHOST/PGPORT dead-port values go only into the subprocess env dict; the canary test uses `--no-write` + tmp output and asserts the canary value never appears in stdout+stderr. Reversed-order run green. `DEAD_PG_PORT=5499` matches the repo's DUMMY_APP_URL convention; nothing listens there in CI or sandbox.
- Systemd, e2e-journey source pins, seed pinning and toolchain-presence tests all pass against the real files at HEAD.

## 3. `backend/seed.py` readiness change — VERIFIED surgical

- Only the readiness block changed: 9 items now seed a 4-tuple `(key, label, owner, note)` into the **existing** `note TEXT` column (0001_init.sql:188; `models_app.py:187`) — **no schema change needed**; the other 8 items seed `note=None` (nullable) with labels/owners unchanged.
- The INSERT still carries **no `state`/`checked_at` column** → schema default `'unchecked'` applies to every item (pinned by `test_gt_process_split_readiness_item_is_evidence_derived`, passing).
- **Label length:** the gt_process_split label is **177 chars** ≤ `label VARCHAR(200)` (0001_init.sql:185) — fits with 23 chars headroom. The readiness GET (`admin.py:2117-2131`) returns `key, label, state, owner, checked_at` verbatim with no truncation or re-validation, so a 177-char label cannot break any consumer; existing tests compare label equality before/after state changes, never content (test_admin_event_operations.py:970). The **note (589 chars) is not selected by the GET at all** — it is DB-only policy text (see NOTE-3).
- Seeding for the other 8 items is untouched apart from the extra NULL bind parameter; no test pins the old label wording.

## 4. Dead-code edits (`test_config.py` −5+1, `test_process_isolation.py`) — VERIFIED

- **What was removed:** `test_production_shim_refuses_to_boot_without_evaluator_split` (1) + `test_production_shim_accepts_evaluator_split_acknowledgment` (4 params) = 5 items. Both tested `validate_combined_app_production_config`, which no longer exists — their subject is dead, so nothing live was lost. Their surviving halves are covered elsewhere: "isolated gate must not require the acknowledgment" → the new test's source+AST assertions AND `test_process_isolation.py:796` (participant boots in production WITHOUT the acknowledgment — the old W1 deadlock test) AND `test_clean_production_config_passes_validation` (now runs with no EVALUATOR_SPLIT set, matching production reality). The replacement also adds a behavioral probe: setting `EVALUATOR_SPLIT=1` makes `validate_participant_startup()` refuse.
- **AST-exact test file set:** it parses ONLY `config.__file__` (`backend/app/config.py`) — it cannot false-positive on docs or scripts. Exactness is by `node.value == "EVALUATOR_SPLIT"` (prose docstrings that merely mention the name don't match; the two prose mentions at config.py:84/374 are comments/docstrings), plus a no-identifier scan and a no-`os.environ.get` source check. Verified count: exactly 1 string constant (the `FORBIDDEN_PARTICIPANT_ENV_EXACT` entry, config.py:489).
- **No dangling references:** repo grep for `validate_combined_app_production_config` and `app.main` (excluding docs/review records) returns only absence-assertions in the two test files and the guard's Dockerfile check.
- **Guard script:** both modes exit 0; `ALLOWED_COUNT_BACKEND_APP_CONFIG=3`, `ALLOWED_COUNT_SCRIPTS_VERIFY_SPLIT=3`, `ALLOWED_COUNT_BACKEND_SEED=1` all match actual counts exactly.

## 5. CI end-state — VERIFIED

- ci.yml parses; 10 jobs (secret-scan, backend-quality, backend-test-shards ×8, backend-tests, **process-isolation**, backend-e2e, frontend-quality, option-b-tests, challenge-parity, source-hygiene).
- **process-isolation job:** no `services:` (no postgres dependency), no DB env; runs BOTH test files, then `python3 ../scripts/verify_split.py --no-write`, then the compose-check. **venv answer: pyyaml IS present** — `pyyaml>=6.0` is in `backend/requirements-dev.txt` (Wave 4 addition) and the job installs `-r requirements.txt -r requirements-dev.txt`; GITHUB_PATH prepends `backend/.venv/bin`, so the test module's `import yaml` AND the guard's `--compose-check` heredoc `python3` both resolve inside the venv.
- **Shard guard:** simulated for all 68 test files — zero missing.
- Nothing in the workflow references deleted functions.

## 6. Docs spot-checks — ACCURATE except MINOR-1

- SYSTEM_ARCHITECTURE topology == compose (three processes, role pairs app_api | admin_api+gt_author | evaluator_app+gt_reader, staff-api no published port, api loopback-only); "http_stack not main.py" matches code; D0 profile matches run_dev/dev_db reality.
- Vite claims == configs: `dist/participant` from index.html with `sourcemap: false`; `dist/staff` from admin.html with `sourcemap: true`; dev proxies staff families → :8101, rest → :8100 (vite.config.ts), all → :8101 (vite.config.staff.ts).
- route-inventory header's "participant 78 / staff 102 signatures" == committed inventories == live verify_split counts. RELEASE_PLAN tunnel map 8100/8101 == compose/e2e wiring. TODO.md entry is honest: implementation complete, stays unchecked pending deployment-environment evidence + owner decisions D-003 + review cycles.
- Pre-existing (not this wave): SYSTEM_ARCHITECTURE.md:28 still says "FastAPI 0.128.0" while requirements.txt pins 0.165.0 — untouched by this diff, noting for the backlog.

---

## Findings

### MINOR-1 — CI_CD_PIPELINE.md / TESTING_STRATEGY.md omit the new `verify_split --no-write` step (and one stale phrase)
`docs/CI_CD_PIPELINE.md` Job 5 says the process-isolation job runs pytest "(plus the Wave 5 adversarial file **once wired**)" plus compose-check — but ci.yml at this very commit (lines 303-306) already wires the adversarial file AND runs `python3 ../scripts/verify_split.py --no-write`, which the doc never mentions. Same omission in TESTING_STRATEGY.md §6's process-isolation bullet. Everything else in both docs matches ci.yml (10 jobs, order, no-DB, REM-081 guard). **Fix:** one sentence in each doc ("…then `python3 ../scripts/verify_split.py --no-write` (non-DB checks; [f]/[g] SKIP without build/PG)" and drop "once wired").

### MINOR-2 — STATUS.md describes the ci.yml wiring as still pending inside the commit that does it
`docs/implementation/REM-002/STATUS.md` (same commit) says "Next action: LEAD: add backend/tests/test_adversarial_isolation.py to ci.yml … ci.yml shard guard WILL FAIL until the lead lists test_adversarial_isolation.py" and Wave-state "green except the ci-reference skip" — but b2aea03's ci.yml already lists it (68/68 guard simulation green; the CI-reference test PASSES at HEAD). No CI impact; it is an internal record inconsistency that will confuse the audit trail (a reader would think CI is red when it is wired). **Fix:** update the STATUS Next-action/Blockers lines and the Wave-5 row's "PENDING: lead ci.yml wiring" to reflect that the wiring landed in b2aea03.

### NOTE-1 — sandbox-only sidequest-manifest failure (pre-existing, NOT this commit; CI unaffected)
`tests/test_auth_security_primitives.py::test_sidequest_manifests_and_participant_trees_are_consistent` FAILS in this sandbox (tracked `organizer/sidequest-flags.json` — restored to the packaging-default-secret bake by the W4-R1-b MAJOR-2 fix — compared against the locally regenerated untracked `organizer/sidequest-plaintext.json`; HMAC mismatch inside the default-secret fingerprint branch). Attribution: `git diff 25e6437..b2aea03` touches neither organizer/ nor that test, and the tracked file is identical at base — the same failure occurs at 25e6437 in this sandbox. On a fresh CI checkout, conftest's `_ensure_packaging_flag_manifests()` re-bakes BOTH manifests under the workspace secret, so the fingerprint gate skips the default-secret HMAC compare and the auth shard is green. Consequence for the record: WAVE_LOG's "no-DB battery → 169 passed" does not reproduce in the CURRENT sandbox state (my identical battery: 180 passed, 1 failed) — read that log entry as evidence of the state at W5-A's run time, not of the current tree.

### NOTE-2 — `verify_split` check [g] turns a malformed PGPORT into FAIL, not SKIP
`_db_probes()` does `int(port)` before the socket probe; `PGPORT=notaport` → ValueError → `main()` converts it to `FAIL: check raised ValueError: invalid literal…`, exit 1 (probed). Arguably correct (bad config should not silently pass as SKIP), but a SKIP-with-message ("PGPORT not numeric") would be friendlier for the deployment runbook. No CI exposure (PGPORT unset in the process-isolation job → default 5434).

### NOTE-3 — the readiness policy note is DB-only; the API never surfaces it
The 589-char policy note lands in `app.readiness_items.note` (TEXT) but the readiness GET selects only `key, label, state, owner, checked_at` — an operator working purely through the admin UI never sees the derivation policy; it lives in OPERATIONS.md and the label (which does name the command). "Attach the generated EVIDENCE.md" in the note/RELEASE_PLAN is a procedural step (the POST endpoint takes only `state`+`reason`, 3..500 chars) — OPERATIONS.md discloses this boundary honestly ("policy + evidence, not endpoint-level rejection"), so this is an observation, not a defect.

### NOTE-4 — committed EVIDENCE.md is one revision stale by construction
The committed report says "Repo revision: 25e6437 / Generated 2026-12-03" (generated before the commit existed). The header marks it GENERATED with the exact rerun command; my re-run at b2aea03 reproduces the identical results table (6 PASS / 0 FAIL / 1 SKIP, 78/102 routes). No action needed beyond awareness; the deployment-environment run will overwrite it with the certifying revision.

## Explicit answer: will the process-isolation CI job pass end-to-end?

**Yes.** (1) Both test files are green without any database — 75/75 locally in both orders, 12/12 in the adversarial file, per-test runtime ~8 s against the 120 s pytest-timeout. (2) `python3 ../scripts/verify_split.py --no-write` in that job: [a]–[e] PASS on a fresh runner (no GT-flavored variables in the GitHub runner env — token matcher verified against `is_forbidden_participant_env`; the app boots on config defaults, same mechanism the Wave-1 subprocess boot tests have used in CI since then); [f] SKIPs honestly (dist/ is gitignored, the job builds no frontend); [g] SKIPs (nothing listens on 127.0.0.1:5434) → **0 FAIL → exit 0** → step green. (3) **The venv has pyyaml**: `pyyaml>=6.0` is in `backend/requirements-dev.txt`, the job installs both requirements files into `backend/.venv`, and GITHUB_PATH puts the venv first — so both the test module's `import yaml` and `verify_split` check [e]'s delegate (`check_no_evaluator_split.sh --compose-check`, whose heredoc runs `python3` with `import yaml`) resolve inside the venv and succeed. (4) The trailing compose-check step is green (verified locally). The only residual risks are generic runner ones (cold-cache venv build time vs the job's 10-minute timeout — the create-venv step is cached and shared with the other jobs).
