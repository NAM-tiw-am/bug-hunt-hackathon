# REM-002 Wave 5 — Round 2 Verifier (W5-R2, fresh context)

- **Task ID:** W5-R2
- **Role:** Wave-5 round-2 verifier (final battery + round-1 minor-fix confirmation)
- **Commits under verification:** Wave 5 = `b2aea03` (implementation) + `8fb2ed9` (round-1 fixes) + `e177eef` (docs, HEAD)
- **Round-1 baseline:** both reviewers SATISFIED, minors only (R1-a: redact under-masking, worker.py main() decision; R1-b: CI-docs/STATUS currency, + notes)
- **Method:** read-only verification (worktree clean before and after; no docker/pip; git used for read-only attribution only). All probes executed via stdin heredocs — no files created outside this report.
- **Date:** 2026-12-05 (report written 2026-12-03 01:50 UTC sandbox clock)

---

## Verdict summary

| # | Item | Verdict |
|---|---|---|
| 1 | `redact()` token-based masking (probe) | **VERIFIED** (9/9 probe cases) — but the unit test R1-a asked for was not added (F-5) |
| 2a | DECISIONS.md D-004 | **VERIFIED** |
| 2b | STATUS.md no stale wiring text | **PARTIAL** — Blockers/WILL-FAIL row and Wave-5 row fixed; header rows 3/11/12 still stale (F-2) |
| 2c | EVIDENCE.md revision note | **VERIFIED** (regenerated at `b2aea03`; reproducible at HEAD) |
| 3 | Final battery | **backend-scoped commands GREEN** (75 / 936 / ruff-from-backend / guards / verify_split exit 0) — but **repo-root ruff FAILS** (F-1, CI-blocking regression introduced by `8fb2ed9`) |
| 4 | ci.yml process-isolation job + YAML + shard guard | **VERIFIED** (both files + verify_split wired; YAML parses; guard 68/68) |
| 5 | TODO.md REM-002 honesty | **VERIFIED** (unchecked; deployment evidence + owner decisions + review rounds listed as remaining) |

**Overall: NOT SATISFIED for Wave 5 closure (code-side) as-is.** One closure-blocking regression (F-1: `scripts/verify_split.py` fails the repo-root `ruff check` + `ruff format --check` that the CI `backend-quality` job runs — the head commit would go red in CI) plus three doc-currency residuals from incompletely applied round-1 minors. Everything else in the wave is green and verified. The distance to closure is small and fully enumerated in "Closure checklist" below.

---

## Evidence base (executed at HEAD `e177eef`, clean tree, no docker/pip)

| Command | Result |
|---|---|
| `cd backend && python3 -m pytest tests/test_process_isolation.py tests/test_config.py tests/test_adversarial_isolation.py -q` | **75 passed** in 23.60 s (0 failed, 0 skipped — matches R1-a's 75/75; the CI-reference test passes as a hard pin) |
| `cd backend && CI_PREPARED_DB=1 python3 -m pytest tests/ --collect-only -q` | **936 tests collected**, 0 errors (expected 936) |
| `cd backend && python3 -m ruff check . && python3 -m ruff format --check .` | **clean** (133 files) — scripts/ not in scope from `backend/` |
| **`python3 -m ruff check .` from REPO ROOT** | **FAIL — 1 error: F401 `import re` unused, `scripts/verify_split.py:61`** (CI `backend-quality` runs exactly this) |
| **`python3 -m ruff format --check .` from REPO ROOT** | **FAIL — 1 file would be reformatted** (`scripts/verify_split.py:72`, one missing blank line before `def redact`) |
| `bash scripts/check_no_evaluator_split.sh` | OK, exit 0 (allowlist counts exact) |
| `bash scripts/check_no_evaluator_split.sh --compose-check` | OK, exit 0 (both blocks) |
| `python3 scripts/verify_split.py --no-write` | **6 PASS / 0 FAIL / 1 SKIP → CLEAN, exit 0**; table identical to committed EVIDENCE.md (78 participant / 102 staff routes); `git status --porcelain` empty after |
| `redact()` probe (importlib import of `scripts/verify_split.py`, 9 cases via stdin heredoc) | 9/9 PASS (details below) |
| `yaml.safe_load(.github/workflows/ci.yml)` | OK; 10 jobs; triggers PR→`[main]`, push→`[main, sidequests-wip]` |
| Shard-guard simulation (same loop as the ci.yml guard step) | **68/68** `backend/tests/test_*.py` referenced, 0 missing |
| `git diff b2aea03..8fb2ed9 -- scripts/verify_split.py` + stdin-ruff on both revisions | b2aea03 version ruff-clean; HEAD version F401 — regression isolated to the round-1 fix commit |

---

## 1. `redact()` token-based masking — VERIFIED FIXED (probe-executed)

Implementation at `scripts/verify_split.py:72-95`: whitespace token split; for any token containing `://`, everything between the first `:` after the scheme and the LAST `@` is replaced with `***`. This is exactly the fix R1-a MINOR-1 requested (mask the whole credential segment, greedy to the last `@`).

Probe (module imported via `importlib`; 9 cases, all PASS, exit 0):

| Input (abridged) | Output | Check |
|---|---|---|
| `postgresql://user:pa/ss@host/db` | `postgresql://user:***@host/db` | `/`-password fully masked |
| `postgresql://user:p@ssw0rd@host/db` | `postgresql://user:***@host/db` | `@`-password (multi-`@`) fully masked |
| `APP_API_DSN=postgresql://app:s3cr3t@db1/app GT_READER_DSN=postgresql://reader:re@d/0nly@db2/gt` | both `role:***@host` | multi-DSN line, both passwords masked |
| `connection refused: ... postgresql://worker:hunter2@10.0.0.5:5432/bugs` | `worker:***@10.0.0.5:5432` | DSN embedded in an error sentence |
| `hello world, email foo@example.com and url https://example.com:8080/path?x=1` | unchanged, no `***` | non-DSN text untouched |
| `postgresql://user@host/db` | unchanged | no-password DSN untouched |
| `postgresql://host:5432/db` | unchanged | port-only DSN untouched |
| `redis://:passw0rd@cache:6379/0` | `redis://:***@cache:6379/0` | empty-user DSN masked |
| two DSNs on one line | both masked | combined case |

No password fragment (`pa/ss`, `p@ssw0rd`, `s3cr3t`, `re@d/0nly`, `hunter2`, `passw0rd`, `plain`, `p%40ss`) survives in any output. The round-1 defect (regex `[^@/\s]+` could never span `/` or `@`) is gone.

**Residual (NOTE-1, non-blocking):** a password containing a raw **space** would still split across tokens (`postgresql://u:pa` + `ss@h/db`) and the first fragment `pa` would survive unmasked — but a raw space makes the DSN itself invalid (libpq requires percent-encoding), so this requires a malformed DSN to trigger. If hardened later: tokens with `://` + `:` but no `@` could conservatively get `***` appended (over-masking is safe). Recorded as an observation only.

## 2. Docs triad

### 2a. DECISIONS.md D-004 — VERIFIED
`docs/implementation/REM-002/DECISIONS.md:40-44` records D-004 ("worker.py legacy main() retirement", dated 2026-12-05, tagged W5-R1-a MINOR-2): the module still ships `main()` (legacy combined entrypoint, GT-holding, unpinned); no manifest references it since Wave 4; **decision (recorded, pending owner confirmation):** keep as dev-only library until the gt_admin/scheduler revocation sign-off (D-001 Q5), then delete `main()` (keep `run_loop`), update its test, and add a guard entry; interim guard = `check_no_evaluator_split.sh --compose-check` asserting the compose worker entrypoint is `evaluator_worker.py`. This is exactly R1-a's alternative fix ("or record the explicit owner decision") and closes the dropped Wave-4→5 handoff. VERIFIED.

### 2b. STATUS.md currency — PARTIAL
Fixed since round 1:
- The `Blockers` row ("ci.yml shard guard **WILL FAIL** until the lead lists test_adversarial_isolation.py") was removed in `8fb2ed9`.
- The Wave-5 row (line 23) was updated in `e177eef`: "ci.yml wiring DONE (process-isolation job runs both test files + verify_split --no-write). Review round 1: both reviewers SATISFIED; minor fixes in 8fb2ed9. Round-2 verification in flight. Remaining for closure: deployment-environment evidence + D-003 owner decisions." — accurate at HEAD (the "in flight" refers to this very round).

**Still stale (F-2)** — the header table contradicts the file's own Wave-5 row and the actual ci.yml:
- Line 3: "Last updated: 2026-12-05 (Wave 5 implementation complete; **review round + ci.yml wiring pending**)"
- Line 11: "Current wave: … **lead owes ci.yml shard-guard wiring** + the >=2-reviewer review round"
- Line 12: "Next action: **LEAD: add `backend/tests/test_adversarial_isolation.py` to ci.yml (REM-081 guard currently fails on exactly that file …)**, then run the Wave 5 review cycles…"

All three are false at HEAD: the wiring landed in `b2aea03` itself (ci.yml:303/306), the REM-081 guard passes 68/68 (simulated below), the CI-reference test passes as a hard pin, and review round 1 already ran. This is the residue of R1-b MINOR-2, whose fix request explicitly named the "Next-action" line.

### 2c. EVIDENCE.md revision note — VERIFIED
The committed report now reads **"Repo revision `b2aea03` / Generated 2026-12-03 01:40 UTC / CLEAN — 6 PASS / 0 FAIL / 1 SKIP"** (regenerated in `8fb2ed9`; previously the stale pre-wave `25e6437` / 01:20). My `--no-write` run at HEAD reproduces the identical results table (78/102 routes, same evidence strings, same SKIP reason). Residual: one-revision-stale-by-construction versus `e177eef` (docs-only commits on top; the generator cannot record the commit it is committed in) — inherent, disclosed, and accepted by both round-1 reviewers (R1-b NOTE-4, R1-a NOTE-3 whose "regenerate at the wave-5 head" recommendation was thereby executed). The certifying deployment run will overwrite it. No action needed.

## 3. Final battery — green as scoped, ONE REGRESSION FOUND beyond scope

All commands from the task's battery pass (see Evidence base): **75 passed** (75+ expected), **936 collected**, ruff clean from `backend/`, both guard modes exit 0, `verify_split --no-write` exit 0 CLEAN with the tree left byte-clean.

**F-1 (regression, closure-blocking):** the round-1 fix commit `8fb2ed9` left `import re` orphaned in `scripts/verify_split.py` (the token-based redact removed the only `re` usage, `_SECRET_IN_DSN`) and dropped one of the two blank lines before `def redact`. Consequences at HEAD, proven with the pinned ruff 0.17.6 (`backend/requirements-dev.txt`) and the root `ruff.toml` (selects `F`; scripts/ not excluded):
- `ruff check .` from the repo root → **F401 unused import** (`scripts/verify_split.py:61`), exit 1.
- `ruff format --check .` from the repo root → **1 file would be reformatted** (`scripts/verify_split.py:72`), exit 1.

The CI `backend-quality` job runs both commands from the repo root (no `working-directory`), so **the next CI run at this head fails the required Backend quality check**. This violates the program's own standing rule (STATUS.md env notes: "ruff (check+format) must stay clean repo-wide from the REPO ROOT (the backend-quality job lints `.` — scripts/ included)") and regresses R1-a's verified state ("clean from the repo root (412 files, incl. scripts/)"). Isolation proof: stdin-ruff on the `b2aea03` blob of the file → clean; on the HEAD blob → F401. Root cause: the fix round did not re-run the root-level battery (WAVE_LOG's round-1 record lists no re-verification run). Fix is two lines: delete `import re`, add the blank line (or `ruff check --fix . && ruff format .` from the root), then re-run both root checks.

## 4. ci.yml at HEAD — VERIFIED

- **YAML parses** (`yaml.safe_load` OK); 10 jobs; triggers `pull_request: [main]`, `push: [main, sidequests-wip]` — the trigger is NOT corrupted (D-002 #10 holds; an earlier terminal rendering that showed `branches: ain]` was an ANSI-eating display artifact — byte-level content confirmed via direct read and the parser).
- **process-isolation job** (ci.yml:275-314): no `services:` key (no postgres, by design); steps = checkout → setup-python 3.12 → venv cache → create venv (installs `requirements.txt` + `requirements-dev.txt`, so pyyaml and ruff are present) → activate venv → **`python -m pytest tests/test_process_isolation.py tests/test_adversarial_isolation.py -q --timeout=120`** (BOTH files) → **`python3 ../scripts/verify_split.py --no-write`** → `bash scripts/check_no_evaluator_split.sh --compose-check`. Exactly what the Wave-5 claim says.
- **Shard guard would pass:** simulated the guard's own loop (`for file in backend/tests/test_*.py; grep -q basename ci.yml`) → **68/68 referenced, 0 missing**, including `test_adversarial_isolation.py`. The dormant skip-path in the CI-reference test stays as correct guard shape.

## 5. TODO.md REM-002 entry — VERIFIED honest

`TODO.md:34`: still **unchecked** (`- [ ]`); states implementation complete with the local/CI-verifiable evidence enumerated, and explicitly lists as NOT done: (1) deployment-environment `verify_split.py` evidence ("manifests are committed and structurally asserted but never booted there"), (2) owner decisions D-003 (admin hostname/Cloudflare Access, cutover date, gt_admin/scheduler revocation), (3) the two Wave-5 review cycles per the contract. No closure claim, no false deployment language. Honest at HEAD.

---

## Findings

### F-1 — MINOR-severity code defect with MAJOR consequence: repo-root ruff regression in `scripts/verify_split.py` breaks the CI `backend-quality` job at HEAD (introduced by `8fb2ed9`)
`ruff check .` → F401 `import re` unused (`scripts/verify_split.py:61`); `ruff format --check .` → missing blank line before `def redact` (`:72`). Both run from the repo root in CI. Regression isolated to the round-1 redact fix (b2aea03 blob is clean). **Fix:** remove the import + add the blank line; re-run root ruff; add "repo-root ruff" to the fix-round checklist. *Not a security issue; purely the quality gate.*

### F-2 — MINOR (doc currency): STATUS.md header rows still describe the pre-wiring state
Lines 3 / 11 / 12 ("ci.yml wiring pending", "lead owes ci.yml shard-guard wiring", "REM-081 guard currently fails on exactly that file … then run the Wave 5 review cycles") are false at HEAD. R1-b MINOR-2's requested "Next-action" fix was only partially applied (Blockers row removed ✓, Wave-5 row updated ✓, header rows left stale ✗). A reader of the header alone would believe CI wiring is still owed.

### F-3 — MINOR (doc currency): R1-b MINOR-1 not applied — CI_CD_PIPELINE.md / TESTING_STRATEGY.md
`docs/CI_CD_PIPELINE.md:49` (Job 5) still says "(plus the Wave 5 adversarial file **once wired**)" and still omits the `python3 ../scripts/verify_split.py --no-write` step; `docs/TESTING_STRATEGY.md:145` (§6 process-isolation bullet) likewise omits the verify_split step. Neither file was touched by `8fb2ed9` or `e177eef` (git-verified). The requested fix was one sentence per doc + dropping "once wired".

### F-4 — MINOR (record accuracy): WAVE_LOG round-1 fix record overstates what landed
`WAVE_LOG.md:87` claims "Round 1 fixes (8fb2ed9): … **STATUS/CI docs currency**; …" — the CI docs were not touched (F-3) — and "token-based redact() **with unit-verified behavior**" — no redact unit test exists in the committed suite (see F-5). Suggest correcting the line when F-2/F-3/F-5 land.

### F-5 — MINOR (test pin, carried from R1-a): no committed unit test for `redact()`
R1-a's fix request ended "add a redact unit test to the adversarial file"; `8fb2ed9` changed only `scripts/verify_split.py`. `tests/test_adversarial_isolation.py` (8 functions / 12 items) contains no redact case, so a future regression to an under-masking regex would not fail any test. This round's probe (section 1) re-proves current behavior but is not a committed pin. Suggested: 4-5 parametrized cases (the `/`, `@`, multi-DSN, untouched-no-password cases) in the adversarial file, importing `redact` from the script.

### NOTE-1 — redact() theoretical under-mask for raw-space passwords
See section 1: requires a malformed (unencoded) DSN to trigger; over-mask hardening is one extra branch. Observation only.

### NOTE-2 — EVIDENCE.md one-revision-stale by construction
Accepted in round 1 (R1-b NOTE-4); regeneration at the wave-5 head was executed; the deployment-environment run will supersede it. No action.

---

## Closure checklist (all items are minutes of work; none re-opens design)

1. `scripts/verify_split.py`: delete `import re` (line 61), add the missing blank line before `def redact` → `ruff check .` + `ruff format --check .` green **from the repo root** (clears F-1, unblocks the CI backend-quality job).
2. STATUS.md header rows 3/11/12: rewrite to the current state (wiring landed in b2aea03; round 1 done; round-2 done; remaining = deployment evidence + D-003) — clears F-2.
3. CI_CD_PIPELINE.md Job 5 + TESTING_STRATEGY.md §6: drop "once wired", add the `verify_split --no-write` sentence — clears F-3 (the round-1 requested wording).
4. Optional but recommended: add the `redact()` unit test (F-5) and correct the WAVE_LOG round-1 fix line (F-4).
5. Re-run this round's battery (all of it green already except the two root-ruff lines, which item 1 fixes).

With 1-3 landed (4-5 recommended), every executable check in this report is green at the new head and Wave 5 closes **code-side**; deployment-environment evidence and D-003 owner decisions remain open by design (owner-gated), exactly as TODO.md, STATUS.md and DECISIONS.md record.

**Overall verdict: NOT SATISFIED for Wave 5 closure at `e177eef` — one CI-blocking lint/format regression (F-1) plus unapplied round-1 doc minors (F-2/F-3); SATISFIED-able immediately after the closure checklist lands.**
