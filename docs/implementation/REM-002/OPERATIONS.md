# REM-002 / AUD-038 — Operations (env files, deployment, rollback)

Status: FINAL (Wave 4, 2026-12-05 — target state achieved; the three-service process/credential model is the only deployment shape). NEVER record secret values here. Full deployment procedure: `docs/DEPLOYMENT_RUNBOOK.md` section 6.

## Environment files by service (FINAL — names only, never values)

| Service | Env source | Variables (names only) |
|---|---|---|
| participant API (systemd `bughunt-api.service`) | `/etc/bughunt/bughunt.env` (reduced, mode 0600) | DATABASE_URL_APP (app_api), JWT_SECRET, ENVIRONMENT, PROFILE, FRONTEND_ORIGIN — NO GT variables (startup fails closed on any `*_GT_*`/admin/retired-acknowledgment name) |
| staff API (systemd `bughunt-staff-api.service`) | `/etc/bughunt/bughunt-staff.env` | DATABASE_URL_APP (admin_api), DATABASE_URL_GT (gt_author), JWT_SECRET, ENVIRONMENT, PROFILE, FRONTEND_ORIGIN (admin origin) |
| evaluator (systemd `bughunt-worker.service`) | `/etc/bughunt/bughunt-worker.env` (own file, no longer shared) | DATABASE_URL_APP (evaluator_app), DATABASE_URL_GT (gt_reader), ENVIRONMENT, JWT_SECRET (receipt-code key material — review H-1) |
| compose | per-service env blocks | same split; `api` has no DATABASE_URL_GT and no retired acknowledgment variable; `staff-api` has no published port; `worker` runs `evaluator_worker.py` — asserted by `scripts/check_no_evaluator_split.sh --compose-check` |

Dev equivalent: `scripts/run_dev.sh` launches the same three processes with the same identity pairs (app_api / admin_api+gt_author / evaluator_app+gt_reader on the dev cluster, port 5434), stripping the GT/admin variables from the participant process.

## Cutover order (WAVE_PLAN §5 + §8 amendments; full detail in DEPLOYMENT_RUNBOOK §6.3)

1. Additive: create new roles via bootstrap re-run (pgadmin). 2. Worker → evaluator_app/gt_reader. 3. Start staff API (admin_api/gt_author). 4. Gateway: public origin REJECTS staff families; admin origin routes staff API; publish split artifacts. 5. Redeploy participant API with reduced env (fail-closed active). 6. Split-stack e2e + verify_split.py evidence. 7. Rotate + revoke gt_admin/scheduler (owner sign-off).

Single-instance deployment: perform inside a maintenance window; no zero-downtime claim.

## Rollback rules (GLOBAL INVARIANT)

- NO rollback step — at any point, for any service — may restore a GT credential or env var to the participant process.
- Rollback = revert gateway routes to previous ISOLATED upstreams, or code-rollback to the previous isolated revision; never to the combined process with GT env. The participant app itself refuses to boot with any GT-flavored variable, so the combined shape cannot be resurrected by configuration.

## Health checks

- Participant `/health` (public probe): `database_app` up/down + `database_gt: "owned-by-evaluator"` — an OWNERSHIP MARKER, not a probe: this process holds no GT credential and never connects to the gt schema. (The marker string predates the split; its meaning is "not held by this process". A cosmetic rename is not worth a code change.)
- Participant/staff `/readyz`: app-surface readiness — app DB connectivity, applied migrations (`app.schema_migrations`), jobs table, feature-flag overlay.
- **Participant** `/readyz` issues NO GT queries — this process holds no GT credential at all, so a GT outage can never surface through participant readiness flapping.
- **Staff** `/readyz` DOES probe the GT engine (a `SELECT 1` through the gt_author DSN via `staff_gt_readiness_probe`, reported as `database_gt`): the staff app owns GT authoring, so a GT outage MUST fail staff readiness by design (503) — an on-call engineer seeing a staff-only 503 should check the GT database, not dismiss it as readiness flapping. The staff app additionally validates its GT DSN at boot (`validate_gt_dsn_for_production`); GT-authoring routes fail closed at call time if no GT URL is configured.
- Evaluator: no HTTP surface. Liveness = job drain progress visible via staff `GET /v1/admin/system/health` (queue age, dead letters, lease owners) and the process log (handler list + `bughunt-evaluator` application_name in `pg_stat_activity`).
- Staff-only `/health?detail=full` (worker/queue signals, REM-056) exists ONLY on the staff app; the participant `/health` ignores the `detail` parameter.

## Secret rotation

Per-role password rotation (ALTER ROLE or db-init re-run with the new `*_PASSWORD`), one env file + one unit restart per role; JWT_SECRET rotation is platform-wide (maintenance window); frozen legacy roles (gt_admin/scheduler) rotate-to-unusable + drop at Wave 5 after owner sign-off. Full procedure: DEPLOYMENT_RUNBOOK §6.5.

## Readiness item `gt_process_split` (Wave 5 — evidence-derived)

- The seeded item is **evidence-derived, not operator-attested** (SPEC §8): it seeds `unchecked`, its label names the required command (`python3 scripts/verify_split.py` run FROM THE DEPLOYMENT ENVIRONMENT), and its `note` column carries the full policy: every check must PASS, the DB role-matrix check may not SKIP, and the generated `docs/implementation/REM-002/EVIDENCE.md` must be attached before the item may be checked (the copy committed on the docs branch is a HISTORICAL SNAPSHOT generated on the implementation tree at `4b256eb` — see its header; the attached report must be a fresh deployment-environment run, not the committed file).
- **Known boundary, recorded owner decision:** the pre-existing readiness state endpoint (`POST /v1/admin/events/{event_id}/readiness/{key}`, step-up + audited) can technically mark ANY item checked — that is the readiness framework's design (REM-005 residue) and lives in staff-owned `admin.py`, deliberately untouched by REM-002. The enforcement for this item is therefore policy + evidence, not endpoint-level rejection. Spec §8's "must not let an operator manually mark the process boundary true when the actual runtime check fails" is satisfied operationally: the deployment gate procedure requires the attached verify_split report, the report regenerates deterministically, and an audit entry (`readiness.updated`) without a matching EVIDENCE.md is a reviewable violation. Hard endpoint-level coupling (e.g. the readiness PUT consulting verify_split output) is recorded as an owner decision, not implemented in Wave 5.
- `scripts/verify_split.py` NEVER prints secret values (variable names only, DSN passwords masked); its exit status is 0 only when no check FAILs — but a SKIP (e.g. no reachable PostgreSQL) is NOT evidence: the certifying run must have zero FAIL **and zero SKIP**.

## Guards

- `scripts/check_no_evaluator_split.sh` — fails if the retired acknowledgment variable reappears in any runtime manifest or shipped code path (allowlist: config.py's fail-closed forbid list, seed's readiness-item description, verify_split.py's delegated check descriptions, and the tests that prove the refusal; docs and git history are exempt). `--compose-check` adds the docker-compose.yml/Dockerfile structural assertions (api env GT-free, staff-api no published port, worker = evaluator_worker.py, db-init syncs all runtime role passwords). Wired into CI: the `process-isolation` job runs `--compose-check` on every PR (ci.yml). Wave 5: the orphaned combined gate was REMOVED from config.py (dead code) — the config.py count bound dropped 7 -> 3.
- `scripts/verify_split.py` — the deploy-time/readiness evidence tool (see the readiness section above): re-proves env purity, import graph, route registries, manifests, participant artifact and (with a reachable DB) the grant matrix; writes `docs/implementation/REM-002/EVIDENCE.md`.
