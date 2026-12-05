# PR #71 final review — Round 2 — Reviewer 2 (fresh context)
Date: 2026-12-03
Verdict: SATISFIED

Scope: full diff `git diff origin/main...HEAD` (merge-base `22dadfe4fd9a2ca800b582867abd5ff6a0bf1f81`, HEAD `7ba3a97`; 118 files, +11464/−1967) — REM-002/AUD-038 participant/GT process isolation, Waves 0–5, merged with main (PR #67), plus round-1 fix commits `8e0b343` (5 minors + NOTE-2/3) and `7ba3a97` (docs currency). Part A verifies every round-1 fix independently; Part B is a fresh final pass over the whole PR with a regression hunt on the only two behavioral changes vs `33d7c06` (the dotenv scan and the staff gt_author pinning).

Sandbox note: no PostgreSQL (DB suites structurally reviewed; CI runs them — same caveat as round 1). Pinned deps confirmed installed: fastapi 0.165.0, starlette 1.10.0, pydantic-settings 2.13.1, python-dotenv 1.2.2, psycopg 3.3.9. All adversarial probes ran from throwaway scripts under `/tmp`; the repo working tree was left clean (`git status` empty) and no credential value was echoed into any probe output or this file.

## Part A — round-1 fix verification (one verdict per fix: VERIFIED / ISSUE)

### MINOR-2 (dotenv blind spot) — VERIFIED
`backend/app/config.py:542-581` (`_dotenv_variable_names` + the dotenv half of `_forbidden_env_violations`).

- **Regex/parser correctness** — fuzzed `_dotenv_variable_names` against `dotenv_values` (python-dotenv 1.2.2, the version pydantic-settings 2.13.1 drives) over 22 tricky inputs. The scan correctly handles: plain keys, `export KEY=` (incl. `export\tKEY`), leading whitespace, `KEY =value`, CRLF, comment lines (incl. indented `   # KEY=`), blank lines, inline comments. It never reads or returns a value — only regex group(1), the name.
- **Same file pydantic-settings reads** — `SettingsConfigDict(env_file=".env")` (config.py:36, config_staff.py:29, config_evaluator.py:27) resolves `.env` against the process cwd, exactly like `_dotenv_variable_names()`'s default path. Verified behaviorally: boots from temp cwds where both the loaded Settings and the scan see the SAME temp `.env`.
- **Cannot leak values** — only names are extracted and only names appear in violation strings/log lines. Every probe grepped for its canary values: zero echoes.
- **No false positive on commented lines** — probe P3 (GT names ONLY inside comments, incl. an indented comment) boots rc=0; the new test also asserts `DATABASE_URL_ADMIN not in names` for the commented line.
- **Real boot refusal (probe P1)** — temp cwd whose `.env` contains `DATABASE_URL_GT=…CANARY…` + `EVALUATOR_SPLIT=1`, neither in os.environ: full-lifespan boot (`TestClient(pa.app)` in a subprocess) REFUSED with `forbidden variable defined in .env (dotenv channel): DATABASE_URL_GT; … EVALUATOR_SPLIT`; canary never in output. Lowercase `database_url_gt` (P4) and `export GT_ADMIN_PASSWORD` (P5) also refuse.
- **No over-blocking of legit dev (probe P2)** — temp cwd `.env` with only participant vars (PROFILE/ENVIRONMENT/DATABASE_URL_APP/JWT_SECRET/LOG_LEVEL/FRONTEND_ORIGIN): app BOOTED (health 503 = no DB, lifespan completed). Dev boots with the new template are not broken.
- **Robustness** — `.env` as a directory / unreadable → `OSError` → `[]`, no crash (boot proceeds; pydantic cannot read such a file either).
- **Tests pin it** — `tests/test_config.py::test_participant_startup_env_check_covers_the_dotenv_channel` (names incl. `export` prefix and comment exclusion; violations carry both the name and `.env`; innocent `DATABASE_URL_APP`/`JWT_SECRET` not flagged; value `dotenv-secret` never present) and `…passes_without_a_dotenv_file` (no `.env` → `[]`, no dotenv violations). Both ran green in the 81-battery.
- Residual parser divergences (inert — see NOTE-B1): keys python-dotenv accepts but the scan misses (digit-leading `1GT_TOKEN`, dotted/dashed, BOM-prefixed, bare `KEY` without `=`) are exactly the keys pydantic-settings cannot map to any Settings field; multi-line quoted values can over-block (documented safe direction).

### NOTE-2 (staff GT DSN pinned to gt_author) — VERIFIED
`backend/app/staff_app.py:71-119` (`init_staff_gt_engine`).

- **Sentinel-first ordering** — `validate_gt_dsn_for_production` runs at :100, the `?user=`/`username=` rejection at :107 and the role pin at :112-117 after it. Probed in a production-mode process (ENVIRONMENT=production + strong JWT_SECRET): `gt_author:gt_author_dev@…` → refuses with the SENTINEL message ("Refusing to start with an insecure GT configuration: … dev-only database role password"), not the pinning message; `gt_admin:<real-password>@…` → sentinel passes, PINNING message ("Staff identity pinning failed: the GT DSN must use the gt_author role (got gt_admin)"). Both orderings behave exactly as required.
- **Full matrix (dev mode)** — gt_reader → refused (pinning); gt_admin → refused (pinning); `?user=gt_admin` and `?username=gt_admin` → refused (override message); empty URL → returns False, no engine (the verify_split [d] path); `gt_author:<real>` → engine initialized with application_name `bughunt-staff-api`; `gt_author:gt_author_dev` in DEVELOPMENT → boots (sentinel is production-only by design, pinning satisfied).
- **Legit flows intact** — tests/conftest.py:56 `GT_URL` is gt_author and the `staff_client` fixture (conftest.py:267-272) constructor-injects it through `create_staff_app` → `init_staff_gt_engine` (probe confirms the accept path); scripts/run_dev.sh:63 staff DSN is gt_author; docker-compose.yml:175 staff-api `DATABASE_URL_GT` is gt_author; deploy/systemd/bughunt-staff-api.service → `/etc/bughunt/bughunt-staff.env` (admin_api + gt_author per the unit comment and DEPLOYMENT_RUNBOOK §6); CI backend-e2e boots the staff process with gt_author (ci.yml:409). Unaffected callers verified: seed.py initializes the GT engine directly (`init_gt_engine` at seed.py:658, derived `_SEED_GT_USERINFO = "gt_author:gt_author_dev"`) and never goes through the pinning helper; evaluator_worker.py:102 and worker.py:312 use their own init paths (evaluator has its own pinning); e2e_journey.py / four_level_journey.py are HTTP-only clients (`--staff-base`), they build no in-process GT engine.
- **Composes with the dotenv channel** — extra probe: staff process whose GT DSN comes from a stale `.env` (no env var) — gt_admin DSN → REFUSED (pinning), gt_author DSN → boots. The two round-1 fixes interact correctly.
- **3 new tests sound** — `tests/test_process_isolation.py::test_staff_pinning_rejects_wrong_gt_role` (development, so only the pin can refuse — docstring says so), `…rejects_identity_override_query`, and `…accepts_gt_author_and_initializes_engine`: the accept test monkeypatches `staff_app_module.init_gt_engine`, which is correct because the call site (staff_app.py:118) resolves `init_gt_engine` from module globals at call time; it asserts the exact (url, "bughunt-staff-api") pair and the True return, and never mutates `app.db_gt` global state. All green.

### MINOR-1 (.env.example rewritten) — VERIFIED, with one residual inaccuracy (MINOR-B1 below)
`backend/.env.example`.

- Participant-safe only: all 21 active variable names cross-checked against `Settings` fields (all real); zero GT/admin/EVALUATOR_SPLIT names; the old `DATABASE_URL_GT` / `DATABASE_URL_ADMIN` / `DB_PASSWORD` blocks are gone; the header explicitly warns that adding GT-flavored names stops the participant API by design. Copying the template verbatim to `backend/.env` boots the participant app (probe P2 pattern).
- Role names accurate: staff = admin_api (app) + gt_author (GT, pinned, "the legacy gt_admin credential is refused" — true per the pinning); evaluator = evaluator_app + gt_reader (both identity-pinned — true per evaluator_worker.py); seed owner = pgadmin via `DATABASE_URL_ADMIN` in seed.py's own environment (matches seed.py:567-594); bootstrap role passwords = scripts/dev_db.sh / compose db-init / scripts/ci_bootstrap_db.sh (all exist and carry the role-password sync).
- **Inaccuracy found**: the "Source:" pointers name `deploy/systemd/bughunt-staff.env` and `deploy/systemd/bughunt-worker.env` — neither path exists in the repo. The actual repo artifacts are `deploy/systemd/bughunt-staff-api.service` / `bughunt-worker.service`, which reference host files `/etc/bughunt/bughunt-staff.env` / `/etc/bughunt/bughunt-worker.env` (documented in DEPLOYMENT_RUNBOOK.md §6, lines 257-266). Every other pointer (docker-compose.yml staff-api/worker/db-init services; scripts/run_dev.sh staff/worker processes) is accurate. Recorded as MINOR-B1; doc-only, no functional impact (no test/guard/CI references `.env.example`).

### MINOR-4 (ARCHITECTURE.md 103 + fail-closed section) — VERIFIED
`docs/implementation/REM-002/ARCHITECTURE.md:10` now reads "103 route signatures (development mode; 102 pre-merge, +1 from PR #67's `POST /v1/review/items/{item_id}/release`), pinned by the committed inventory". Live count cross-checked: `verify_split` [d] reports **103 staff routes**, and the committed inventory test (`test_process_isolation.py`) enforces 103 — both green at HEAD. The fail-closed section (line 22) now documents BOTH the dotenv channel ("The scan covers BOTH the process environment and the dotenv file pydantic-settings reads") and the staff gt_author pinning. Accurate against the code.

### MINOR-5 (SECURITY_ARCHITECTURE §13 revocation wording) — VERIFIED
`docs/SECURITY_ARCHITECTURE.md:110` now says the legacy `gt_admin`/`scheduler` roles are "FROZEN (no runtime process uses them) but their revocation is NOT yet executed — it is pending owner sign-off (decision D-003 …)". Cross-checked against reality: `scripts/dev_db.sh:182-187` and `scripts/ci_bootstrap_db.sh:126-131` still create and fully grant both roles (`GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA app TO gt_admin, scheduler`, gt CREATE/I/U/D, audit I/S), and DECISIONS.md D-003 is "Open decisions awaiting owner". The wording is now honest. ("FROZEN — no runtime process uses them" is itself true: all four runtime wirings are gt_author/gt_reader, and the staff pinning now actively refuses gt_admin.)

### MINOR-3 (EVIDENCE.md regenerated at 8e0b343) — VERIFIED
Committed `docs/implementation/REM-002/EVIDENCE.md`: revision `8e0b343`, generated 2026-12-03 05:07 UTC, CLEAN 6 PASS / 0 FAIL / 1 SKIP, [c] 78, [d] 103. Fresh run at HEAD `7ba3a97`: `PGPORT=5499 python3 scripts/verify_split.py --no-write` → **6 PASS / 0 FAIL / 1 SKIP → CLEAN, exit 0**, [c] 78 routes / 0 staff paths / 0 non-standard objects, [d] 103 staff routes — every status and evidence line reproduces verbatim. (HEAD since `7ba3a97` is docs-only, so the revision field honestly recording `8e0b343` stays reproducible — see NOTE-B3.)

### NOTE-3 (docstring leftover) — VERIFIED
`backend/app/staff_app.py:84-88` now reads "so the staff app (and, until its Wave 4 deletion, the combined shim) refuses to boot on the dev-only GT credential" — the "staff app AND the staff app" duplication is gone.

## Part B — final-pass findings

### BLOCKER
None.

### MAJOR
None.

### MINOR
- **MINOR-B1** `backend/.env.example:58,62` — systemd credential-source pointers name nonexistent repo paths.
  - The staff block says "Source: deploy/systemd/bughunt-staff.env" and the evaluator block "deploy/systemd/bughunt-worker.env"; neither file exists in the repo (`deploy/systemd/` contains only the three `.service` units). The units reference host paths `/etc/bughunt/bughunt-staff.env` / `/etc/bughunt/bughunt-worker.env` (bughunt-staff-api.service:22, bughunt-worker.service:20; DEPLOYMENT_RUNBOOK.md §6 lines 257-266 documents them).
  - Why it matters: an operator following the freshly rewritten template looks for the staff credential file inside `deploy/systemd/` and does not find it; the pointer should name the host path (with the unit file as the in-repo reference). This is a defect in the MINOR-1 fix itself, in exactly the dimension the fix targeted (accurate pointers); role names and all other pointers are correct.
  - Suggested fix: reword to "Source: `/etc/bughunt/bughunt-staff.env` (per `deploy/systemd/bughunt-staff-api.service`), docker-compose.yml (staff-api service), scripts/run_dev.sh (staff process)" and the worker equivalent. One-line doc edit; no code change.

### NOTE
- **NOTE-B1** `_dotenv_variable_names` parser divergences vs python-dotenv 1.2.2 (config.py:542-566) — all inert or safe-direction; no action needed.
  - Missed-by-scan / accepted-by-dotenv keys: `1GT_TOKEN` (digit-leading), `DATABASE.URL.GT` (dotted), `DATABASE-URL-GT` (dashed), a BOM-prefixed first key (dotenv keeps `\ufeff` in the key), and a bare `DATABASE_URL_GT` with no `=` (dotenv maps it to a None value). Every one of these is a key pydantic-settings cannot map to any Settings field (not a valid field-name match), so no credential can materialize through them — the blind spots are inert. The bare-key case is the only one where dotenv "knows" a GT-flavored NAME the scan misses, but it carries no value.
  - Channel asymmetry (cosmetic): `DATABASE.URL.GT` / `GTÉ` would be flagged by the os.environ matcher (GT token) but not by the dotenv scan.
  - Over-block (safe, documented): a `KEY=value` line inside a multi-line quoted value is reported as a defined variable — the code comment explicitly chooses over-blocking ("the operator removes the stale variable"). Confirmed by fuzz.
- **NOTE-B2** Verbatim-move nuance: `backend/app/routers/admin_gt.py::add_bug` is the only moved handler NOT AST-identical to its `origin/main` original — the diff is a docstring-only Wave 3 identity reword ("gt_admin role" → "process-isolated GT authoring identity (Wave 3: gt_author)"). My replicated AST check across the four router splits counts 81/82 AST-identical functions with zero behavioral drift (decorators, auth dependencies, bodies); round 1's "byte-equal" phrasing was slightly overbroad for this one handler, but the guarantee it was making (no behavior change in the move) holds.
- **NOTE-B3** `EVIDENCE.md` records `Repo revision 8e0b343` while HEAD is `7ba3a97`. This is correct-by-construction: `7ba3a97` is the docs commit that landed the regenerated table, and my fresh run at HEAD reproduces every line (see Part A MINOR-3). If the PR takes further CODE commits, the table must be regenerated again (the file's own contract says so).
- **NOTE-B4** Round-1 NOTE-7 re-confirmed: running the backend suite can re-bake the tracked generated manifest `organizer/sidequest-flags.json`; my runs left `git status` clean, but reviewers/operators should keep checking before committing.
- **NOTE-B5** The new dotenv scan runs unconditionally in `validate_participant_startup` (both the `app=None` env-only form used by the new tests and the full lifespan form), so `verify_split` check [a] also fails closed when run from a cwd whose `.env` carries a GT name — the evidence tool inherits the fix for free. Verified in passing (P1 uses the same code path); CI runs verify_split from `backend/` where no `.env` exists.

## Verification log (commands + results)

Environment
- `git merge-base origin/main HEAD` → `22dadfe4fd9a2ca800b582867abd5ff6a0bf1f81` (matches stated base); `git diff origin/main...HEAD --stat` → 118 files, +11464/−1967; `git status` clean at end.
- Installed pins confirmed: fastapi 0.165.0 / starlette 1.10.0 / pydantic-settings 2.13.1 / python-dotenv 1.2.2 / psycopg 3.3.9. No `backend/.env` present in the sandbox.

Backend tests (PGPORT=5499)
- `python3 -m pytest tests/test_config.py tests/test_process_isolation.py tests/test_adversarial_isolation.py -q` → **81 passed** (28 + 40 + 13; was 76 pre-fix, +5 new tests — matches WAVE_LOG).
- No-DB battery (matching, config, argon2_bound, virtual_paths, flag_hygiene, storage_adapter, rate_limit_eviction, evaluator_matching, auth_security_primitives, process_isolation, adversarial_isolation) → **187 passed**.
- `python3 -m pytest tests/ --collect-only -q | tail -2` → **1047 tests collected**, 0 errors.
- DB-backed suites (test_db_role_grants, test_gt_isolation, test_seed_reset_safety, e2e) → not run (no PostgreSQL; CI's job — structural cross-checks below and in round 1).

Lint / guards / evidence
- `python3 -m ruff check .` → All checks passed. `python3 -m ruff format --check .` → 424 files already formatted.
- `bash scripts/check_no_evaluator_split.sh` → OK, exit 0. `… --compose-check` → OK, exit 0.
- `PGPORT=5499 python3 scripts/verify_split.py --no-write` → **6 PASS / 0 FAIL / 1 SKIP → CLEAN, exit 0**; [c] 78 participant routes / 0 staff paths / 0 non-standard route objects; [d] 103 staff routes; [g] SKIP (no PostgreSQL at 127.0.0.1:5499) with the loud not-evidence message. Committed EVIDENCE.md matches line-for-line (Part A MINOR-3).

Frontend (rebuilt at HEAD)
- `npm run build --prefix frontend` → both artifacts emitted (`dist/participant`, `dist/staff` with admin.html).
- `bash scripts/check_participant_bundle.sh` → all 13 marker lines CLEAN (`*.map`, pages/admin, pages/review, AdminShell, GroundTruth, ground-truth, /v1/review, staff-main, StaffApp, admin.html, sourceMappingURL, /v1/admin with empty allowlist).
- `npm test` → **167 pass / 0 fail**. `npm run lint` → 0 errors (75 warnings, pre-existing).

Adversarial probes (throwaway scripts under /tmp; repo untouched)
- Participant boot from temp cwds (full lifespan, subprocess): `.env` with `DATABASE_URL_GT` canary + `EVALUATOR_SPLIT` → REFUSED, dotenv-channel message, names only, canary never echoed; participant-only `.env` → BOOTED; GT names only in comments (incl. indented) → BOOTED; lowercase `database_url_gt` → REFUSED; `export GT_ADMIN_PASSWORD` → REFUSED; `.env` as a directory → boots, no crash (OSError → []).
- Dotenv parser fuzz (22 cases) vs `dotenv_values`: regex covers every key form pydantic can actually consume; divergences all inert or over-blocking (NOTE-B1).
- Staff pinning matrix (init_gt_engine stubbed): dev mode — gt_reader/gt_admin refused (pinning), `?user=`/`?username=` refused (override), empty URL → False + no engine, gt_author real-password → engine init, gt_author dev-password → boots (sentinel dev-only); production mode — gt_author+dev password and gt_admin+dev password → SENTINEL message (fires before pinning), gt_admin+real password → pinning message, gt_author+real password → engine init.
- Staff + dotenv composition: GT DSN from a stale `.env` (no env var) — gt_admin refused, gt_author boots.
- AST verbatim-move replication across the four router splits vs `origin/main` originals: 81 functions AST-identical; the single non-identical handler (`admin_gt.py::add_bug`) differs only in a docstring (NOTE-B2).
- Structural re-checks at HEAD: `app/db.py` zero GT symbols; `db_gt.py` no default URL/implicit construction; `app.main` has no live references (only deletion assertions/prose); hidden-test-runner child env still the PATH/LANG/TZ/HOME allowlist (routers/levels.py:1598-1604); `EVALUATOR_SPLIT` bounded by the green guard; `.env.example` names all map to real Settings fields; no runtime/CI dependency on `.env.example`.

Deployment/CI wiring re-read at HEAD
- docker-compose.yml: api env = the 5 participant vars only, loopback 8100; staff-api admin_api+gt_author, no published port; worker entrypoint `evaluator_worker.py` on evaluator_app+gt_reader; db-init syncs role passwords.
- deploy/systemd: 3 units, 3 EnvironmentFiles, participant/staff/evaluator_worker ExecStarts, staff loopback bind.
- .github/workflows/ci.yml: process-isolation job (no DB service) runs both isolation suites (now incl. the 5 new tests — all DB-free) + verify_split --no-write + compose-check; backend-e2e boots the 3-process split stack (participant GT-stripped via `env -u`, staff gt_author, worker gt_reader) and runs e2e_journey --staff-base + four_level_journey; run_dev.sh mirrors the same model (verified end-to-end read).

## Verified-good areas
- **Round-1 fixes are real and regression-free**: the dotenv scan closes the exact blind spot round 1 probed (stale dev `.env` now refuses the participant boot, names only), breaks no legitimate dev boot (participant-only `.env` boots), and composes with the staff pinning; the gt_author pinning covers every environment, fires after (not instead of) the production sentinel, rejects identity overrides, and leaves every legitimate wiring (conftest, run_dev.sh, compose, systemd, CI e2e, seed, verify_split, legacy worker) intact.
- **Isolation contract at HEAD**: participant app GT-free by structure (env + dotenv + imports + routes, fail-closed in every environment — [a]/[b]/[c] green); staff-only GT authoring behind admin_api+gt_author with code-level identity pinning on both sides; evaluator read-only gt_reader with its own pinning; frontend participant artifact byte-scanned CLEAN after a fresh build; subprocess env allowlist intact; no acknowledgment flags, no lazy GT engines, no live combined entrypoint.
- **Evidence toolchain honesty**: verify_split 6 PASS / 0 FAIL / 1 SKIP with loud SKIP semantics; committed EVIDENCE.md reproduces at HEAD; the adversarial suite self-checks the CI reference and the redact behavior; guards green.
- **Doc currency**: ARCHITECTURE 103 + dotenv/pinning documented; SECURITY_ARCHITECTURE §13 honest vs D-003 and the bootstrap SQL; STATUS/WAVE_LOG claims (81/187/1047/ruff-424/guards/verify_split CLEAN) all reproduced by my own runs.
- **Quality gates at HEAD**: 81 / 187 / 1047-collected backend; ruff check+format clean (424 files); both guard scripts green; verify_split CLEAN; frontend 167 tests, 0 lint errors, artifact scan CLEAN.

Residual open items (owner-gated, correctly documented as open): deployment-environment verify_split run (zero SKIP), D-003 network segmentation + legacy role revocation, D-004 worker.py legacy main() deletion. MINOR-B1 is a one-line doc pointer fix that can land with the next docs commit; it does not affect mergeability.
