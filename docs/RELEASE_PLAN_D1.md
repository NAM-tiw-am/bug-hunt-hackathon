# Release plan D1

Status: CURRENT plan, execution UNRUN. Path from this repo to the Oracle Cloud Always Free A1 VM behind Cloudflare. Operational detail lives in DEPLOYMENT_RUNBOOK.md; this file is the gate list and order.

## 1. Pre-requisites checklist (all must be checked before deploy)

1. Secrets rotation: set the three production roots — `JWT_SECRET` (participant-portal tokens), `JWT_SECRET_STAFF` (staff-portal tokens) and `VERIFICATION_SECRET` (receipt/flag/IP-hash/audit-chain/execution-receipt key root) — each 32+ random bytes and mutually independent (PR #71 review F2 + D-005; production boots fail closed without the latter two), plus non-dev DB passwords for every runtime role (`app_api`, `admin_api` + `gt_author`, `evaluator_app` + `gt_reader`) and `POSTGRES_PASSWORD`; no default from `backend/app/config.py` may remain. (L-19)
2. Demo account removal or hardening: verify no seed accounts exist in the production database; create real accounts through the admin flow instead. (L-20)
3. Rules/privacy/terms legal review and publication: advisor sign-off on COMPETITION_RULES.md, PRIVACY_NOTICE.md, TERMS_OF_USE.md, then confirm the frontend pages render them. (L-17)
4. Load test rehearsal passing at the approved cap: execute LOAD_TEST_REPORT.md; only then confirm `max_participants`. (L-14, ADR-011)
5. Backup/restore rehearsal: run the BACKUP_AND_RECOVERY.md procedure once into a scratch database and record timings. (L-16)
6. CI green on GitHub: first Actions run green on main; record run URL in CI_CD_PIPELINE.md. (L-15)
7. Account flow smoke on the target VM: create a participant through the admin flow, claim the initial password at first sign-in, login, one submission, one release cycle in a throwaway event.

## 2. Environment configuration

Values map to `backend/app/config.py`. All via environment (systemd `Environment=` or an environment file), never committed.

| Setting | D1 value (shape) | Notes |
| --- | --- | --- |
| `profile` | `d1-free-vm` | selects production defaults |
| `environment` | `production` | enables strict posture |
| `DATABASE_URL_APP` | participant API: `postgresql+psycopg://app_api:<prod password>@…`; staff API: `postgresql+psycopg://admin_api:<prod password>@…`; evaluator: `postgresql+psycopg://evaluator_app:<prod password>@…` | per-process app role (REM-002 Wave 4): app_api / admin_api / evaluator_app |
| `DATABASE_URL_GT` | staff API: `postgresql+psycopg://gt_author:<prod password>@…`; evaluator: `postgresql+psycopg://gt_reader:<prod password>@…` | per-process GT role (gt_author authoring / gt_reader SELECT-only); NEVER set on the participant API (fail-closed) |
| `DATABASE_URL_ADMIN` | `postgresql+psycopg://<owner role>:<prod password>@127.0.0.1:5432/bughunt` | seed `--reset` maintenance path only (F-D-06/07); never used by the API/worker runtime |
| `JWT_SECRET` | 32+ byte random string | PARTICIPANT-portal token root (PR #71 review F2); rotate per event; never reuse dev value |
| `JWT_SECRET_STAFF` | 32+ byte random string | STAFF-portal token root (PR #71 review F2); required in production, independent of `JWT_SECRET` |
| `VERIFICATION_SECRET` | 32+ byte random string | receipt/flag/IP-hash/audit-chain/execution-receipt key root (D-005); required in production on all three services; rotate in all three env files in one window |
| `cookie_domain` | the event domain, e.g. `.example.org` | empty only for host-only local dev |
| `frontend_origin` | `https://<event domain>` | exact CORS allow-list entry; comma-separated extras |
| `runner_enabled` | `false` | ADR-010 kill switch |
| `ai_assessment_enabled` | `false` | ADR-013 kill switch |
| `telemetry_enabled` | `false` | default off |
| `log_level` | `INFO` | raise to DEBUG only in an incident window |

Note: `config.py` shows `refresh_reuse_grace_s`, `access_token_ttl_s` (600), `refresh_token_ttl_s` (3 days), `max_sessions_per_user` (2), `max_body_bytes` (512 KiB), `submission_max_desc_chars` (2000). Keep defaults unless the runbook says otherwise.

## 3. Build artifacts

1. Backend: Python 3.12 virtualenv from `backend/requirements.txt`; THREE processes (REM-002 Wave 4): participant API `uvicorn app.participant_app:app` (:8100, app_api, no GT env), staff API `uvicorn app.staff_app:app` (:8101, admin_api + gt_author, admin origin only), evaluator `python evaluator_worker.py` (evaluator_app + gt_reader).
2. Frontend: `npm run build` produces TWO artifacts (REM-002 Wave 4): `frontend/dist/participant` (public participant app; publish on the public origin — Cloudflare Pages or the static server, SPA fallback to its `index.html`) and `frontend/dist/staff` (reviewer/admin app; publish on the ADMIN ORIGIN only, behind Cloudflare Access or the approved equivalent — owner decision D-001). `scripts/check_participant_bundle.sh` must scan clean (CI enforces it); never serve the staff artifact from the public origin or rely on lazy chunks.
3. systemd units (committed under `deploy/systemd/`; this sketch is superseded by those files): `bughunt-api.service` (participant app, 127.0.0.1:8100), `bughunt-staff-api.service` (staff app, 127.0.0.1:8101), `bughunt-worker.service` (evaluator_worker.py), each with its own `EnvironmentFile` (`/etc/bughunt/bughunt.env`, `bughunt-staff.env`, `bughunt-worker.env`). All units get `Restart=on-failure` and hardening lines (`NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`).
4. Migrations applied once at deploy: `DB=bughunt PGUSER=<admin> bash scripts/migrate.sh` from the release directory.

## 4. Cloudflare DNS/TLS/Tunnel setup

1. Create the A/CNAME record for the event domain proxied through Cloudflare (orange cloud).
2. TLS mode Full (strict) with an origin certificate installed on the VM.
3. Preferred: Cloudflare Tunnel (`cloudflared`) from the VM to Cloudflare so the origin keeps no open inbound ports; map the public hostname to the participant static origin and the participant API (127.0.0.1:8100), and the admin hostname to the staff static origin and the staff API (127.0.0.1:8101) — the exact route map is in DEPLOYMENT_RUNBOOK.md §6.6.
4. Enable the Cloudflare Access policy on the admin hostname (ADR-008; REM-002 makes the admin origin the staff-only route in — owner decision D-001 tracks availability before D1). Otherwise standard WAF defaults only; no special rules required for v1.
5. Verify cookie attributes survive the proxy: `Secure`, `HttpOnly`, `SameSite=Lax`, `Domain` from `cookie_domain`.

## 5. First-boot verification checklist

1. Health endpoint returns real DB-checked status (not a static 200).
2. `scripts/migrate.sh` reports zero pending migrations against production.
3. Seed absence: no `backend/seed.py` accounts exist; no demo teams/events in the database.
4. Account flow smoke: register one organizer with an administrator-assigned password, login, step-up works.
5. Kill switches confirmed: `runner_enabled` and `ai_assessment_enabled` read false from the environment.
6. Audit chain verify endpoint returns valid for a fresh event.
7. Frontend loads over HTTPS (participant artifact on the public origin, staff artifact on the admin origin), login sets cookies with correct domain attributes.
8. REM-002 split evidence: `python3 scripts/verify_split.py` run in the deployment environment (PGHOST/PGPORT/PGDATABASE + per-role passwords) exits with every check PASS and the DB role-matrix check not SKIPped; the generated `docs/implementation/REM-002/EVIDENCE.md` is attached to the `gt_process_split` readiness item before the event goes live.

## 6. Rollback and kill switches

Kill switches are environment-level: set `runner_enabled=False`, `ai_assessment_enabled=False` (both already default), and, as a last resort, set the stage to paused from the admin API to freeze submissions while keeping read-only views. Process rollback is redeploying the previous release directory and, if the schema moved, applying the documented forward-fix path (migrations are forward-only; no destructive revert). Database recovery follows BACKUP_AND_RECOVERY.md (point-in-time from backups; restore rehearsal pre-requisite 5). Full incident steps, escalation order, and degradation ladder: DEPLOYMENT_RUNBOOK.md and EVENT_OPERATIONS_PLAYBOOK.md. Every rollback decision must leave an audit entry.

## REM-020/035: Evidence status

Audit remediation REM-020/035 (2026-11-28) records where this plan stands:

- **Capacity, load, fault and monitoring evidence is UNEXECUTED.** Pre-requisite 4 (load test rehearsal) is unchecked: LOAD_TEST_REPORT.md has no measured numbers, and no fault or monitoring drill has been run.
- **The target hosting environment has not been proven.** No deployment artifact (compose, reverse proxy, tunnel, systemd units, Cloudflare Access) has been run on the target VM: this plan has never been executed end-to-end, and sections 3-5 are the still-to-run steps. CI validates application code, not the deployment.
- **`scripts/load_test.py` exists but results are from the dev sandbox only.** No accepted load numbers exist for the target environment.

Missing evidence items (each blocks its corresponding gate above):

- [ ] Load run at target spec: execute LOAD_TEST_REPORT.md at the approved cap on the D1 target hardware (pre-requisite 4).
- [ ] Soak: sustained run capturing pool saturation, queue lag and outbox latency.
- [ ] Fault-injection: DB/worker restart, lease expiry, network loss and token-recovery drills with no duplicate scores or lost submissions.
- [ ] External probe/monitor confirmation: an external uptime probe or monitor observes the deployed API, and an alert fires and is acknowledged during a rehearsal drill.
