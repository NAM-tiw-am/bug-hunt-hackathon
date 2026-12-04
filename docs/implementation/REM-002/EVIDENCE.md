# REM-002 / AUD-038 — Split Verification Evidence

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

