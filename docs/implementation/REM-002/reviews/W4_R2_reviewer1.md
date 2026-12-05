# REM-002 Wave 4 — Review round 2, Reviewer 1 (security verify, fresh context)

- **Task ID:** W4-R2-a
- **Reviewer:** fresh-context security verifier (no prior wave context)
- **Scope:** verify the four W4 round-1 open items are CLOSED in `a07cb7d` ("review round 1: fix blocker + major + minors"; Wave 4 = `bfc8e60` + `a07cb7d`), a short fresh security pass over `a07cb7d`'s diff, and a re-run of the core battery.
- **Verdict: SATISFIED.** All four round-1 open items CLOSED (verified by execution where possible, byte-comparison where not). Fresh pass found no new security issues — 2 carried MINORs (doc currency; un-hardened flag-manifest re-bake mechanism) + 2 NOTEs. Core battery fully green.

---

## Part 1 — Round-1 open items

### Item 1 — `test_error_http.py` registered-error test no longer enters the participant lifespan — **CLOSED**

- The test (`backend/tests/test_error_http.py:60`) now uses `client = TestClient(app)` (no context manager → no lifespan) with an accurate comment explaining why (participant lifespan's fail-closed module check legitimately raises in the shared pytest process once staff modules are loaded; middleware/exception wiring is factory-time). All assertions are unchanged and intact (X-Request-Id echo, `nosniff`, `no-referrer`, `private, no-store`, uniform error envelope).
- **Executed the exact round-1 reproduction:** `cd backend && python3 -m pytest tests/test_process_isolation.py "tests/test_error_http.py::test_registered_api_error_uses_middleware_request_id_and_private_cache_policy" -q` → **38 passed** (37 isolation + 1), 0 failed — the order-dependent `RuntimeError` is gone.
- No other in-process participant lifespan exists anywhere in the suite: repo-wide `with TestClient(` finds only `test_process_isolation.py:43/:824` (both inside the *subprocess* fail-closed probe source) and `conftest.py:265` (staff app — permitted). `conftest.participant_app_client` uses the same no-lifespan pattern, documented.

### Item 2 — `organizer/sidequest-flags.json` restored to the 80c7ddd state; no other generated file in the branch — **CLOSED**

- `git diff 80c7ddd..HEAD -- organizer/` → **empty**; `organizer/sidequest-flags.json` at HEAD is **byte-identical** to `80c7ddd` (sha256 `e3be0363…` both sides).
- `secret_fingerprint` is back to `9fc025743d77cf6d` = `sha256("dev-only-insecure-secret-replace-me")[:16]` (the packaging default), not the pytest secret `ed6fc5a31c370d48` — i.e. the actual pre-regression bake, not a re-bake.
- `git diff --name-only 80c7ddd..HEAD` touches only: `.github/`, `AGENTS.md`, `Dockerfile`, `README.md`, `backend/`, `deploy/`, `docker-compose.yml`, `docs/`, `frontend/`, `scripts/`. The only `.json` files are sources (`frontend/package.json`, `frontend/tsconfig.node.json`); no `.map`/lock/manifest/generated artifacts. `organizer/` zero diff — confirmed.
- Working tree stayed **clean after the full test battery** (the untracked plaintext manifests exist in this workspace, so conftest's bootstrap short-circuits and never invokes the re-bake subprocess). See MINOR-2 for the carried mechanism risk on fresh checkouts.

### Item 3 — RUNBOOK evaluator-rollback wording reflects identity pinning — **CLOSED**

- `docs/DEPLOYMENT_RUNBOOK.md` §6.3 step 2 rollback now reads: "*Rollback:* roll back the worker to the previous ISOLATED revision (**code rollback of the evaluator entrypoint** — the current evaluator_worker.py pins its identities and would refuse app_api/gt_admin DSNs by design, W4-R1-a MINOR-3); no participant impact; never touch the participant env." Exactly the requested correction (code rollback, not env repoint), and it is honest about *why* the old wording was unexecutable.

### Item 4 — shim docstrings cleaned; pyyaml declared; ci.yml comment accurate — **CLOSED**

- **Docstrings:** `participant_app.py`, `staff_app.py`, `http_stack.py` no longer describe the deleted shim as live (verified by grep — the only remaining `app.main` mention is the accurate historical note "was deleted in Wave 4" at `participant_app.py:18`). `http_stack` module/`configure_http_stack`/`add_health_endpoint` docstrings now speak of the two factories only.
- **pyyaml:** `backend/requirements-dev.txt` declares `pyyaml>=6.0` with a comment naming the guard script — the guard's `import yaml` no longer rides on a transitive bandit dependency. (NOTE-4: range pin in a file whose header says "Pinned exactly".)
- **ci.yml comment:** now says the check "YAML-parses docker-compose.yml + Dockerfile directly (… no docker daemon or containers involved)" — verified against the script (`yaml.safe_load` on `docker-compose.yml`, plain read of `Dockerfile`; no `docker compose config` invocation). Accurate.

---

## Part 2 — Fresh security pass on `a07cb7d`'s diff

Diff inventory (11 files): ci.yml comment, 3 docstring files, requirements-dev.txt, `test_error_http.py`, RUNBOOK (1 line), WAVE_LOG.md, the two committed round-1 review records, `organizer/sidequest-flags.json` restore. **The only runtime-affecting change is the test fix** (sound, assertions unchanged, no weakening: the skipped lifespan's fail-closed behavior is independently proven in subprocesses by `test_process_isolation.py`, and the module stays imported through the participant factory). No secrets, no manifest/env/route/dependency changes beyond the pyyaml declaration (which *fixes* a fragility). No new security issues.

**MINOR-1 (doc currency, carried from W4-R1-a MINOR-2):** `STATUS.md` still reads "Wave 4 in flight / Agent E in flight / Next action: integrate D+E; assign the 3 mechanical test-file import fixes" — all of which are done — and `OPERATIONS.md:40` still ends "Not yet wired into CI (agent E owns ci.yml)" while ci.yml's process-isolation job runs `check_no_evaluator_split.sh --compose-check`. Only the WAVE_LOG part of MINOR-2 was closed. Also: the `a07cb7d` commit message claims "STATUS/WAVE_LOG updated" and "run_dev.sh env -u comment precision", but neither `STATUS.md` nor `run_dev.sh` is in the diff (run_dev.sh's comment was already precise at `bfc8e60` — no change was actually needed; the STATUS claim is a real gap). Fix both files in the wave-close docs commit (the waves 1-3 pattern, cf. `52b23da`), which spec §13 requires before closing the wave.

**MINOR-2 (carried, pre-existing mechanism — MAJOR-2's second half not implemented):** conftest still sets `JWT_SECRET` (conftest.py:66) *before* `_ensure_packaging_flag_manifests()` and `build_marina_challenge.py --flags-only` still unconditionally rewrites the tracked `organizer/sidequest-flags.json` (`write_hash_manifest`, build script :865). **Empirically re-proven** on a `git archive` fresh export under `/tmp/w4r2_probes/fresh_export`: running the exact bootstrap subprocess with the pytest secret flips the tracked file's fingerprint `9fc025743d77cf6d → ed6fc5a31c370d48`. Recurrence needs fresh checkout (no untracked plaintext manifests) **plus** a careless `git add -A`; on any workspace that ran packaging once, pytest never dirties the file (verified: clean tree after the full battery). No secret exposure either way (HMAC hashes + a fingerprint of a public test secret). Recommended hardening (W5 or sooner): scrub `JWT_SECRET` from the subprocess env exactly like the GT variables, or skip `write_hash_manifest` in the bootstrap path.

**NOTE-3:** Shim-era docstrings remain outside item-4's three-file scope, all on the W5 cleanup list: `evaluator_worker.py:19-21` ("until Wave 4 retires it" — now factually stale), `worker.py:12-15`, `config_staff.py:5-6`, `routers/admin_gt.py:7-8`, `config.py:83/376/409-412` (the latter attached to the already-W5-scheduled dead `validate_combined_app_production_config`). Round 1 explicitly allowed folding these into Wave 5.

**NOTE-4:** `pyyaml>=6.0` is a range in requirements-dev.txt whose header says "Pinned exactly: CI and local runs must see identical tool behavior" — cosmetic inconsistency with the file's own policy (pin it `pyyaml==6.0.x` for strictness).

---

## Part 3 — Core battery re-run (all executed, HEAD = a07cb7d)

| Check | Command | Result |
|---|---|---|
| Round-1 blocker repro | `pytest tests/test_process_isolation.py "tests/test_error_http.py::test_registered_api_error_uses_middleware_request_id_and_private_cache_policy" -q` | **38 passed** |
| Isolation + config | `pytest tests/test_process_isolation.py tests/test_config.py -q` | **67 passed** |
| Split guard | `bash scripts/check_no_evaluator_split.sh` / `--compose-check` | **OK / OK** (allowlist counts verified; compose+Dockerfile assertions green) |
| Participant bundle | `npm run build` (fresh, both artifacts) → `bash scripts/check_participant_bundle.sh` | **CLEAN on every marker** (incl. `/v1/admin` with empty allowlist, zero `.map`); `--self-test` → all cases passed |
| Lint | `ruff check .` + `ruff format --check .` from `backend/` | **clean / 132 files already formatted** |

Constraints respected: no docker, no pip, no git modifications (the fresh-checkout probe used a read-only `git archive` export); probes under `/tmp/w4r2_probes/`.

---

## Recommendation

All four round-1 open items are closed and the core battery is green — **Wave 4 is SATISFIED**. Before closing the wave, land the wave-close docs commit: (1) STATUS.md to the true state (D+E integrated, both reviews done, fixes landed, this R2 record) and OPERATIONS.md:40 guard sentence ("wired into the process-isolation CI job"), (2) optionally fold in the conftest JWT_SECRET scrub (MINOR-2) and the W5 docstring sweep (NOTE-3) as listed.
