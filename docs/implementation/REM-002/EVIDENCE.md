# REM-002 / AUD-038 — Split Verification Evidence

> ## HISTORICAL SNAPSHOT — PROVENANCE (hand-added annotation; every generated line below is kept verbatim)
>
> The report below was **not generated from this documentation branch and cannot be regenerated from it**: `scripts/verify_split.py`, `backend/app/participant_app.py` and `backend/app/staff_app.py` — the generator and the split apps it measures — do not exist on this branch. It is a frozen record from the **REM-002 implementation tree** (the backend process split, implementation branch `fix/rem-002-process-isolation`; in the split PR stack that code lands as **PR #128, branch `split/04-backend-process-split`**).
>
> - **Generation context** (from the report's own header): generated **2026-12-04 00:06 UTC** at implementation-tree revision **`4b256eb`** ("fix(rem-002-review): reviewer-verification round"), verdict CLEAN — 7 PASS / 0 FAIL / 0 SKIP.
> - **The counts are already stale relative to the split tree.** Checks [c]/[d] report **76 participant / 105 staff routes** — the implementation tree's inventories at generation time. Upstream sync 3 (2026-12-05) re-pinned the staff inventory **105 → 109** (three new admin endpoints + the GT-free announcements dual-mount; participant unchanged at 76) — see STATUS.md "Current wave" and WAVE_LOG.md "Upstream sync 3". The authoritative inventories are the committed frozensets in `backend/tests/test_process_isolation.py` on the split tree.
> - **Before sign-off, this report MUST be re-verified/regenerated against the merged split** — nothing below is current-state verification. Regeneration path: on the tree that carries the split apps, run `python3 scripts/verify_split.py --output docs/implementation/REM-002/EVIDENCE.md` from the deployment environment (zero FAIL, zero SKIP); the route counts come from the split apps' registries (`iter_route_signatures` / `iter_nonstandard_route_objects` over `participant_app` / `staff_app`), equality-pinned by `backend/tests/test_process_isolation.py`. The header's "this exact command reproduces the table below" contract likewise holds only on that tree, not here.
> - The PASS/FAIL rows are the verbatim record of the `4b256eb` run and are deliberately left unaltered.

**GENERATED FILE — do not edit by hand.** Regenerate with `python3 scripts/verify_split.py` (this exact command reproduces the table below; see "How to regenerate"). This report is the evidence artifact the seeded `gt_process_split` readiness item requires (SPEC section 8): the item must stay `unchecked` until a run of this script in the DEPLOYMENT environment reports every check PASS (DB checks may not SKIP).

| Field | Value |
|---|---|
| Generated | 2026-12-04 00:06 UTC |
| Repo revision | `4b256eb` |
| Verdict | **CLEAN** — 7 PASS / 0 FAIL / 0 SKIP |

## Results

| # | Check | Status | Evidence |
|---|---|---|---|
| a | participant env purity (boot in current env) | **PASS** | participant app boots (full lifespan) with the current environment; no forbidden GT env name present |
| b | participant import graph GT-free | **PASS** | participant import graph clean (no app.db_gt / admin* / evaluator* / review / models_gt module loaded) |
| c | participant route registry (no staff paths/mounts) | **PASS** | 76 routes, 0 staff paths, 0 non-standard route objects (Mount/Host/bare Router) |
| d | staff app constructs + registers GT-authoring routes | **PASS** | 105 staff routes registered incl. all GT-authoring paths (constructed with no GT url) |
| e | retired acknowledgment absent from manifests (guard) | **PASS** | check_no_evaluator_split.sh --compose-check green (no EVALUATOR_SPLIT in manifests/shipped code; compose model asserted) |
| f | participant frontend artifact scan | **PASS** | check_participant_bundle.sh green (no staff marker, no /v1/admin, no source maps in dist/participant; dist/staff present) |
| g | DB role matrix (app_api / admin_api / gt_reader / gt_author) | **PASS** | all 55 role probes hold at postgresql://<role>:***@127.0.0.1:5434/bughunt_test (app_api gt-denied; gt_reader SELECT-only on the 4 evaluator tables; gt_author I/U on the 5 authoring tables, denied DELETE/TRUNCATE/CREATE/app) |

## How to regenerate

```bash
# repo-local run (DB checks SKIP without a reachable PostgreSQL):
python3 scripts/verify_split.py

# deployment run (all checks must PASS; roles read the real passwords):
PGHOST=<db host> PGPORT=<db port> PGDATABASE=<db name> \
  APP_API_PASSWORD=... GT_READER_PASSWORD=... GT_AUTHOR_PASSWORD=... \
  python3 scripts/verify_split.py --output docs/implementation/REM-002/EVIDENCE.md
```

Exit status 0 = no FAIL. A SKIP is not evidence: the run that certifies the
`gt_process_split` readiness item must have zero FAIL **and zero SKIP**.

## Scope and honesty

- This tool verifies the REPO ARTIFACTS plus the environment it runs in: the
  participant app/process boundary (env, import graph, routes), the staff app
  surface, the runtime manifests, the participant frontend artifact and — when a
  database is reachable — the per-role grant matrix.
- It does NOT prove production deployment facts by itself: gateway/host routing
  (admin hostname + Cloudflare Access, owner decision D-003), live network
  segmentation between services, and the production cutover are recorded
  separately (docs/implementation/REM-002/DECISIONS.md, DEPLOYMENT_RUNBOOK §6).
- Legacy role revocation (gt_admin/scheduler) is owner-gated and not asserted here.

