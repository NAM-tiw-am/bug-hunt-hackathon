Status: describes the implementation as of 2026-12-04

# Deployment Runbook

Two profiles exist.

- D0 (local development) is fully scripted in this repository and is what all tests run against.
- D1 (free VM, public event) is specified in the master D1 guide. Deployment artifacts now exist in this repo: `Dockerfile`, `docker-compose.yml`, and systemd units under `deploy/systemd/` (added 2026-12-02). The containers have NOT been built or run in this environment; the compose file is validated with `docker compose config` only (runtime unverified).
- The D1 section below is the procedure to follow, with every not-yet-existing artifact marked as such.

## 1. D0: local development, step by step

Prerequisites:

- Python 3.12 (the scripts default to `python3`, override with `PYTHON=`).
- PostgreSQL 16 or 17 binaries, auto-detected: `$REPO_ROOT/../tools/pg17/bin` if present, else `initdb`/`psql` on PATH, else the newest `/usr/lib/postgresql/*/bin` (override with `PG_BIN=`).
- Node.js for the frontend.

Steps:

1. Database and roles: `bash scripts/dev_db.sh`.
   - Starts PostgreSQL on 127.0.0.1:5434 (initdb into `../tools/pgdata` on first run, log `../tools/pg.log`).
   - Creates database `bughunt` (override `DB=`) with schemas `app`, `gt`, `audit`.
   - Creates roles `app_api` / `gt_admin` / `scheduler` (dev passwords) and grants per the trust boundary, including default privileges for future tables.
2. Migrations: `bash scripts/migrate.sh`.
   - Runs as `PGUSER=pgadmin` (the database owner).
   - Creates `app.schema_migrations` and applies `backend/migrations/*.sql` in order.
3. Seed (dev only, known credentials): `cd backend && python seed.py` (add `--reset` to clear first).
   - Prints seeded staff/participant credentials (`Dev-only!Passw0rd!`). No invitation tokens are generated.
   - Never run against a live deployment.
   - By default the seed ingests the clean challenge sources (`challenge-app/` and `challenge-app-option-b/`), which carry no planted defects, while the seeded ground truth (anchor hashes and line ranges) was resolved against the generated injected trees. For a dev-profile event that participants will actually play, set `MARINA_CHALLENGE_DIR` and `MARINA_CHALLENGE_DIR_B` to the generated injected trees (e.g. `../challenge-app-injected` and `../challenge-app-option-b-injected`) before seeding; seed.py warns when the served tree does not resolve the ground-truth anchors. Seeding the clean sources is expected for local development and automated tests.
   - Shortcut: `bash scripts/run_dev.sh` performs steps 1-4 (add `--no-seed` / `--reset-seed`).
4. API + worker:
   - `cd backend && python -m uvicorn app.main:app --host 127.0.0.1 --port 8100`.
   - `cd backend && python worker.py`.
   - `run_dev.sh` nohups both into `logs/api.log` and `logs/worker.log`.
5. Frontend: `cd frontend && npm install && npm run dev`.
   - Vite on 5173 (strictPort), proxying `/v1` and `/health` to 8100 so the refresh cookie is first-party.
6. Verify:
   - `curl http://127.0.0.1:8100/health` must show `database_app: up` and `database_gt: up`.
   - `python scripts/e2e_journey.py` must exit 0.
   - `cd backend && python -m pytest` must complete successfully against PostgreSQL; collection is not a passing test run.

### Existing database upgrades

1. Take and verify a backup. Stop API/worker traffic or schedule a maintenance window; `0004_stage_ordinal_unique.sql` adds a unique index and briefly takes an `ACCESS EXCLUSIVE` lock on `app.stages`.
2. Check for duplicate ordinal groups before migrating:

   ```sql
   SELECT event_id, kind, ordinal, count(*), array_agg(id ORDER BY id) AS stage_ids
   FROM app.stages
   GROUP BY event_id, kind, ordinal
   HAVING count(*) > 1;
   ```

   Resolve duplicates only after reviewing stage progression, submissions, and assignments. The migration intentionally refuses to delete or renumber them.
3. Run one migrator as the database owner: `bash scripts/migrate.sh`. Set a bounded `lock_timeout` and `statement_timeout` for the session if the database client supports them.
4. Verify `ux_stages_event_kind_ordinal` exists in `pg_constraint` and `0004_stage_ordinal_unique.sql` is recorded in `app.schema_migrations`. Smoke-test stage creation, level bootstrap, and participant stage selection before reopening traffic.
5. Prefer rolling back application code while retaining the constraint. Do not drop it while the new bootstrap path is running. A schema rollback requires a reviewed forward fix or a restore that accounts for writes made after the migration.


Environment variables (all optional in dev, see `backend/app/config.py`):

- `DATABASE_URL_APP`, `DATABASE_URL_GT`, `DATABASE_URL_ADMIN`, `JWT_SECRET`, `ENVIRONMENT`, `FRONTEND_ORIGIN`, `PROFILE`. `DATABASE_URL_ADMIN` (F-D-06/07) is the database-owner connection used only by `backend/seed.py --reset`; the API and worker never build an engine from it, and a production boot refuses the dev default.
- Kill-switch ceilings: `RUNNER_ENABLED` / `AI_ASSESSMENT_ENABLED` / `TELEMETRY_ENABLED` (all default false).
- `EVALUATOR_SPLIT`: required to be `1` for any `ENVIRONMENT=production` boot (pre-split acknowledgment, see SECURITY_ARCHITECTURE Section 13 and KNOWN_GAPS item 9). Going live additionally requires the seeded readiness item `gt_process_split` (the operator certifies the deployment runs without the GT credential and boots without this acknowledgment); the `ready` transition refuses while it is unchecked.
- `MINIMUM_CLIENT_VERSION`: when set, `/v1` requests from clients older than this version (or sending no `X-Client-Version` header) are rejected with 426 `CLIENT_VERSION_UNSUPPORTED`; empty means the gate is off.
- `HIDDEN_TEST_RUNNER_PATH`: optional external runner executable for hidden functional tests (REM-043; leave unset to disable the runner).
- A `.env` file next to the backend is read by pydantic-settings.

## 2. D1: OCI Always Free VM deployment (procedure; core artifacts committed, runtime unverified)

Target shape (master D1 guide):

- One Oracle Cloud Always Free Ampere A1 VM (2 OCPU / 12 GB, Ubuntu ARM64).
- Docker Compose services; Cloudflare DNS + TLS + Tunnel; static SPA on Cloudflare Pages.
- PostgreSQL as the only durable store.
   - The container/systemd artifacts are committed in this repo (section 6); the images have NOT been built or run yet, and the rehearsal has not been executed.

Procedure:

1. Provision: create the A1 instance in a home region with an Ubuntu ARM64 image, reserve the Always Free shape, open NO inbound ports (the Tunnel connects outbound).
2. Install Docker + Compose (ARM64); verify every image used supports linux/arm64 (master guide 13.3; CI should test this once images exist).
3. Compose service layout (committed in `docker-compose.yml`; mirrors master guide 13.2 scaled to v1):
   - Committed: `postgres:17` (pinned digest), a one-shot `db-init` service (role/grant bootstrap + migrations), `api` (uvicorn, role `app_api`) and `worker` (worker.py, the gt-capable evaluator); the API and worker both restart on failure.
   - Still to be authored at rehearsal time: `caddy` (TLS termination, body-size limits, security headers) and `cloudflared` (Tunnel connector, token via env file).
   - The master guide separates participant/admin API processes and DB roles per process; with the current single FastAPI app, the two-engine design inside one process preserves the DB-role boundary, but a split process pair is the hardening follow-up.
4. Secrets:
   - Generate `JWT_SECRET` (32+ random bytes), DB passwords for `app_api` / `gt_admin` (replace the dev passwords), Cloudflare Tunnel token.
   - Keep them in the VM's env file (root-readable only) or a secrets manager; never commit them; never print them.
5. Database init on first boot:
   - Run the role/grant SQL (the `dev_db.sh` grant block, production passwords).
   - Run `migrate.sh` as the owner.
   - Create the tenant/event/challenge via the admin API (the dev seed with known passwords must NOT be used).
6. Cloudflare:
   - DNS record for the API hostname proxied through the Tunnel.
   - Disable Rocket Loader / Email Obfuscation / HTML minification on the hostname (NET-03).
   - Set scoped WAF rules with a skip for the submission path so attack-like bug reports are not 403'd (NET-02).
   - Exact CORS origin for the Pages domain in `FRONTEND_ORIGIN`.
7. Frontend:
   - `npm run build` in `frontend/`, publish `dist/` to Cloudflare Pages.
   - The SPA assumes same-origin `/v1`, so route a single hostname by path (Pages proxy or Tunnel route).
8. First-boot checks (before any users):
   - `/health` shows both databases up.
   - Re-run the pytest role tests against the production database to prove the grant boundary.
   - Admin pass-through: create event and teams -> register a participant in Admin > Participants (email, name and team) -> verify the new account has no password -> first sign-in with that registered email sets the initial password -> subsequent sign-in checks that password -> create challenge, upload the participant files, freeze, publish, enter ground truth via the GT endpoints (step-up required) -> submit one report and one flag end to end.
9. Backups before going live: see BACKUP_AND_RECOVERY.md; the restore drill is a readiness gate (`backup_restore`).

## Upgrade ordering for the account-policy migrations

For releases that apply migrations `0006_remove_legacy_account_tokens.sql`, `0007_remove_account_status.sql`, `0008_drop_team_status.sql`, `0009_scoring_pipeline.sql`, `0010_gt_bug_level.sql`, `0011_stage_results_publication.sql`, `0012_jobs_lease_owner.sql`, `0013_artifact_status_check.sql`, `0014_feature_flags.sql`, or `0015_malpractice_and_incidents.sql`, do not run the old application against the new schema. `0006` breaks only the invite/reset routes it removes, but `0007` and `0008` drop `app.users.status` and `app.teams.status`, which a pre-migration build selects on authenticated routes (every authenticated request reads `users.status`), so a running old build fails across the whole API, not just on removed routes, until the new build is up:

1. Stop the old API and worker processes.
2. Apply database migrations with `scripts/migrate.sh`.
3. Start the application build that no longer references invite/password-reset tables, `app.users.status` or `app.teams.status`, and that understands the new scoring pipeline columns/tables and `stages.results_published_at`.
4. Verify `/health`, sign in with one participant and one staff test account, and run the PostgreSQL-backed test suite before reopening the event.
5. Migration `0011_stage_results_publication.sql` deliberately does not backfill legacy released rows. A stage with a null publication marker remains hidden until an organizer safely completes the explicit release workflow. Never set or backfill this marker manually.
6. Migration `0012_jobs_lease_owner.sql` adds a nullable `lease_owner` column to `app.jobs`; existing rows get NULL (no owner), which is safe. Migration `0013_artifact_status_check.sql` widens the `app.submission_artifacts.status` CHECK to include `used` and `abandoned`; existing rows already use values within the new constraint. Migration `0014_feature_flags.sql` creates the `app.feature_flags` overlay table; it is additive and requires no data backfill. Migration `0015_malpractice_and_incidents.sql` creates `app.incidents`, `app.incident_events`, `app.incident_notes` and `app.warnings` (all `IF NOT EXISTS`, additive) and adds the nullable `category` and `incident_id` columns plus indexes to `app.score_ledger_entries`; existing rows get NULL for both, which is safe, and no data backfill is required. `0012` through `0015` are additive, so an old build keeps working while migrations apply, but the malpractice routes only exist in the new build.

## Event-specific account lifecycle

- Participant accounts are created only by an administrator from Admin > Participants. Registration requires a registered email address, participant name and event team.
- No invitation token or activation URL is generated. The public `POST /v1/auth/activate` route is not registered for this event.
- On first sign-in, the server checks the email against registered accounts. Only a passwordless participant who already belongs to a team may set an initial password. Staff accounts must have an administrator-assigned password. Unknown emails, passwordless staff and participants without team membership receive the generic invalid-credentials response. (REM-004's stricter no-claim proposal was superseded by this owner-chosen policy, PR 59/60 lineage.)
- This event deliberately does not verify mailbox ownership during participant first-password claim. Someone who knows a registered participant email can claim its initial password. This is an accepted risk; administrators must distribute registered participant emails through a controlled channel.
- Password recovery is not self-service. Only an administrator can reset another account's password after fresh step-up confirmation (`POST /v1/admin/users/{user_id}/password-reset`); this is also how a participant's initial password is assigned. The reset revokes the target account's sessions and refresh tokens. Deliver the password in person or through an organization-approved authenticated one-to-one channel; never use email, public/team chat, event chat, tickets, or logs.
- Legacy invite and public reset-token tables are dropped by migration `0006_remove_legacy_account_tokens.sql`. Account lifecycle status is removed by `0007_remove_account_status.sql`; disabled/disqualified legacy users have memberships detached, password hashes cleared and sessions revoked before the column is dropped. Migration `0008_drop_team_status.sql` removes the obsolete team status column; disqualification is represented by removing the member/team. User rows remain for scoring/audit foreign-key history.

## Worker lifecycle (REM-052 note)

- Worker leader election: the deadline auto-submit scan is guarded by a session-level `pg_try_advisory_lock` on a fixed key (REM-021), so with N workers running only the elected leader runs the singleton scan; the others skip it. No external scheduler is required.
- Graceful shutdown drain: on SIGTERM/SIGINT the worker stops claiming new jobs, lets in-flight work finish (REM-070), requeues its own still-running leases once (`db.requeue_owned_leases`, keyed on the `lease_owner` column set by `jobs.claim_next` - migration 0012), then exits cleanly. Use a normal `SIGTERM` when restarting the worker under systemd (`TimeoutStopSec` should exceed the longest job).
- GT credential boundary (REM-002): running pre-split (API and worker on the same host with GT credentials) must be explicitly acknowledged with `EVALUATOR_SPLIT=1` in the environment; otherwise startup refuses. See `docs/SECURITY_ARCHITECTURE.md` section 13.

## 3. Event-day launch sequence

1. T-60: confirm `/health` green, worker running (D0: `logs/worker.log` shows the handler list; Compose: `docker compose logs worker`; systemd: `journalctl -u bughunt-worker`), job queue empty, no dead letters (`GET /v1/admin/system/health`).
2. T-60: freeze configuration.
   - `POST /v1/admin/events/{id}/config` with `freeze: true` (records `rule_set_hash`).
   - Stage config and rule_set_hash were fixed at stage creation.
   - After this, changes require a reason and a new revision (DAT-04).
3. T-30: verify the challenge is sealed and published, ground truth entered, assignment row exists (check `GET /v1/assignments` as a test participant).
   - The ingested participant files must come from the generated injected trees, not the clean sources, for both options: a challenge built from the clean trees gives participants nothing to find, and the ground-truth coordinates would reference files participants never see. The seed-time anchor warning covers the seed path; challenge uploads via the admin API must likewise use the injected trees.
4. T-15: check all readiness items (`GET .../readiness`).
   - Any `unchecked` item blocks going live.
   - Confirm the 50-user load test gate (readiness item `load_test_50`) is checked.
5. T-5: participants log in, accept rules, sit in the lobby (5 s polling).
   - Announcements post via the admin API if setup issues appear.
6. T-0: `POST /v1/admin/events/{id}/status {"status":"live"}` (readiness gate runs), then stage control `seal` -> `arm` -> `start`, each with a reason code.
   - `start` sets the stage window from `clock_timestamp()`; the client countdown derives from `/v1/state`.
7. During the round:
   - Watch `/v1/admin/events/{id}/live` (submission counts, queue age, dead letters, review backlog) and `/v1/admin/system/health`.
   - Pause/resume/extend/time-adjustments all require reason codes and are audited (TIM-05).
   - Per-user `time_adjustments` shift only that user's effective deadline.
8. T-end: `end` -> `evaluate` -> `release`.
   - `evaluate` moves an ended stage to evaluating; it does not apply penalties, review defaults or participant visibility.
   - Workers complete per-submission evaluation, flag verification, reviewer decisions and organizer-recorded test-result work.
   - `release` requires fresh step-up and is blocked while queued, running or dead scoring jobs, unresolved submissions, required open review work, or (for level stages) participants the deadline auto-submit scanner still owes a submission remain. The publication worker repeats the barrier while holding the stage row lock.
   - Only after the barrier passes does the worker apply release defaults/penalties, set feedback flags and `results_published_at`, and enqueue the public leaderboard snapshot in the same transaction. Accepted-but-unreviewed award units receive the configured default review quality (default 0.8), recorded as RELEASE_DEFAULT and disputable.
9. Post-release:
   - Handle disputes via `/v1/admin/disputes` (upheld adjustments append ledger entries).
   - Verify the audit chain (`GET /v1/admin/audit/verify` intact).
   - Export results/submissions/ledger CSVs; archive the event status after the window.

## 4. Rollback and kill switches

- Kill switches are environment-level ceilings (`config.py`) plus a runtime overlay (REM-036):
  - Environment ceilings (restart to change; can only ever disable): `runner_enabled=False` (Run panel absent; ADR-010 fallback), `ai_assessment_enabled=False` (DEC-13), `telemetry_enabled=False`.
  - Runtime overlay flags (no restart; admin + step-up + reason, every flip audited): `flag_submissions_enabled`, `flag_disputes_enabled`, `flag_auto_submit_enabled`, `flag_hidden_tests_enabled`, `flag_runner_enabled`, `flag_ai_assessment_enabled`. Flip with `POST /v1/admin/ops/flags/{name}` (body `{"enabled": false, "reason": "..."}`), inspect with `GET /v1/ops/flags`. The API picks a change up within 5 seconds; the worker on its next scan cycle. The overlay can only disable a capability the environment allows, never grant one.
  - `flag_submissions_enabled` gates ALL participant submission intake: `/v1/submissions` (bug reports and CTF flags) and `/v1/levels/{n}/submit`.
  - `GET /v1/admin/system/health` reflects the current state.
- Stage transitions are forward-only: there is no un-release or un-end.
  - Containment is process-level: scores are ledger-derived, so corrections are appended disputes/adjustments (`DISPUTE_UPHELD`, `MANUAL`), never mutations.
  - Announce via a `critical` announcement and follow the scoring-correction runbook entry (master guide runbook list).
- A wrong stage start can be adjusted with `extend` (1..3600 s) or per-user `time_adjustments` with reason codes.
  - Pause/resume has the partially-implemented ends_at restoration caveat documented in SYSTEM_ARCHITECTURE.md Section 5.2.
  - Resume restores the latest real pause window, including legacy `pause` transitions, capped at 7200 seconds. Extending while paused does not reset that window.
  - Verify the resulting ends_at after an outage; use `extend` for any additional correction.
- A compromised account: an administrator can reset the account password from Admin > Participants. The operation requires a fresh step-up check, increments token_version, and revokes all active sessions and refresh tokens. An admin cannot reset their own password through this endpoint.
- Full host loss (D1): restore per BACKUP_AND_RECOVERY.md on a fresh VM; the SPA on Cloudflare Pages can display a status notice; do not claim automatic failover (master guide: no fake failover claims).
- Change freeze: no code or config changes during an active round except the documented control actions (OPS-03).
  - If a fix is unavoidable, it goes through rehearsal on D0 first and is announced.


## Result publication recovery

A legacy released stage with a null `results_published_at` remains hidden. Do not backfill or set the marker manually. Reconcile queued/running/dead scoring jobs, resolve required review work, then repeat the explicit step-up Release action. The publication worker repeats the same barrier; an incomplete stage remains unpublished. The marker, feedback flags and public snapshot enqueue are committed atomically. A failed publication task should be retried only after the blocking work is reconciled.

Recovery actions, in order:

- A dead-lettered scoring job blocks release by design. Confirm the handler state (the failure is visible in `/v1/admin/system/health` job counts and the live-ops dead-letter list), then requeue it with the step-up-protected `POST /v1/admin/jobs/{job_id}/requeue`. The job id comes from the live-ops dead-letter list (`job_queue.dead_letter_jobs`, the ten most recent dead jobs); if it is older than that window, query the `app.jobs` table (`SELECT id, kind, last_error FROM app.jobs WHERE status = 'dead'`). The endpoint resets the attempt budget, clears `last_error`, and writes an audit entry. Never edit `app.jobs` rows by hand.
- Unpublished legacy released stages stay workable: reviewer claims and decisions and organizer test-result recording are refused only after the publication marker is set, so the backlog that blocks a legacy stage's re-release can be cleared through the normal console workflow.
- If the publication transaction committed but the public leaderboard snapshot is missing (participants see "No results published yet"), repeat the Release action: the idempotent `already_published` response re-arms the public snapshot refresh when no post-publication snapshot exists.

## 5. v3.6 execution-plane operations (flags, gates, recovery)

The v3.6 execution plane boots fully disabled and is brought up in stages
(`backend/app/config.py` ceilings + `backend/app/feature_flags.py` runtime
overlay; the overlay can only disable, never grant, a capability the
environment ceiling denies).

Runtime flags and their environment ceilings (all default `false`):

| Runtime flag | Environment ceiling | Meaning |
| --- | --- | --- |
| `flag_execution_enabled` | `EXECUTION_ENABLED=false` | Execution control plane (fallback runner + judging, §10-13) |
| `flag_workspace_compaction_enabled` | `WORKSPACE_COMPACTION_ENABLED=false` | Post-event workspace revision compaction (§6.5) |
| `flag_advisory_judging_enabled` | `ADVISORY_JUDGING_ENABLED=false` | External advisory judging (§12.9, advisory only) |
| `flag_laptop_tier_enabled` | `LAPTOP_TIER_ENABLED=false` | Elastic gaming-laptop execution tier (O18) |
| `flag_interactive_terminal_enabled` | `INTERACTIVE_TERMINAL_ENABLED=false` | Interactive terminal (O9, deferred) |

§15.3 gate-enable order (each stage only after the previous one is healthy):

1. Provision the fallback VM runner; it must heartbeat
   `POST /v1/admin/execution/fallback/heartbeat` every 10 s. **The heartbeat
   endpoint is organizer-only (`require_organizer`): the heartbeat agent needs
   an organizer JWT. Without it the heartbeat is never recorded, two missed
   intervals (~20 s) mark capacity `unavailable`, and no job is ever dispatched
    -  capacity stays unavailable.**
2. Register toolchain profiles
   (`POST /v1/admin/execution/toolchains/{id}`): a profile is schedulable only
   with `base_image_digest` + `digest_verified` + `command_template` (status
   `ready`; unpinned/digest-unverified images are refused). Effective wall
   limits come from the `toolchain_profiles` DDL defaults (60 s official /
   10 s practice) unless overridden per profile.
3. Register the per-challenge command allowlist
   (`POST /v1/admin/execution/challenges/{challenge_version_id}/commands`).
4. Flip `flag_execution_enabled` on (admin overlay, step-up + reason): practice
   command dispatch (P2_PRACTICE) goes live for participants.
5. Practice first, then official: verify a practice round-trip end to end
   (session admit -> lease -> `POST /v1/execution/practice` -> status/output ->
   cancel) before official judging traffic relies on the same capacity.
6. Post-event only: compaction after feedback release
   (`flag_workspace_compaction_enabled` + frozen workspaces + released stage).

Monitoring and recovery:

- `GET /v1/admin/execution/health` (organizer): capacity states with reasons,
  per-key reserves, queue depth by priority, oldest queued age, active fallback
  slot with lease expiry, drain estimate, worker heartbeats.
- Job states end in `needs_review` after the attempt ceiling (4) or a judging
  disagreement. Recover with the new organizer endpoint
  `POST /v1/admin/execution/jobs/{job_id}/requeue` (resets the attempt budget
  and re-queues the job; audited). Never edit `app.execution_jobs` rows by hand.
- The dev-only testing surface (`GET /v1/testing/health`,
  `GET /v1/testing/append-counts`, `GET /v1/testing/official-jobs`,
  `GET /v1/testing/queue-state`, `POST /v1/testing/faults`) is double-gated
  (`allow_fault_injection` AND non-production) and refuses with 403 elsewhere.

## 6. Container and systemd deployment

Runtime status: **unverified**. The image has not been built and the stack has not been started in this environment. Validation performed: `docker compose config` (with `JWT_SECRET` set) and YAML/unit parsing only.

### 6.1 Docker Compose (recommended for the VM)

Images are pinned by multi-arch digest (never `latest`):
- `python:3.12.12-slim-bookworm@sha256:593bd06e...` (backend base)
- `postgres:17.6-bookworm@sha256:f3bd19c6...`

```bash
cd /path/to/bug-hunt-hackathon
export POSTGRES_PASSWORD=...        # postgres superuser (pgadmin)
export APP_API_PASSWORD=...         # participant/DB role; dev default app_api_dev
export GT_ADMIN_PASSWORD=...        # evaluator/GT role; dev default gt_admin_dev
export SCHEDULER_PASSWORD=...       # dormant role (no compose consumer); dev default scheduler_dev
export JWT_SECRET=$(openssl rand -hex 32)
docker compose up --build
```

`db-init` re-runs are idempotent: on an existing database the bootstrap creates only missing objects and re-syncs the three role passwords from `APP_API_PASSWORD` / `GT_ADMIN_PASSWORD` / `SCHEDULER_PASSWORD`, so `docker compose up` against a kept pgdata volume succeeds after a restart or redeploy. With the dev defaults left in place, `validate_production_config` refuses any `ENVIRONMENT=production` boot (the dev role password is a refusal trigger on any host and port), so a forgotten password override fails closed.

If `db-init` fails (a bootstrap or migration error), the api and worker never start: they stay in the Created state because their `depends_on: service_completed_successfully` is never satisfied, so their logs are empty. Check `docker compose logs db-init` first; that is where the cause is.

Services: `postgres` (healthcheck), `db-init` (runs `scripts/ci_bootstrap_db.sh` for least-privilege roles then `scripts/migrate.sh`, exactly once per boot), `api` (uvicorn on 127.0.0.1:8100), `worker` (the evaluator/GT process). The API and worker run as the non-root `appuser` (uid 10001) and both run with `restart: unless-stopped`, so a crashed process is restarted (the API healthcheck feeds `docker compose ps`); the worker gets a 300 s stop window and the API a 60 s window so the SIGTERM drain finishes, mirroring the systemd units. Artifact uploads (Levels 3-4) live in the shared `artifacts` volume mounted at `/app/data` in both api and worker: the API writes the bytes and the worker reads and cleans them up (`artifact_lifecycle`), so they survive container recreation. `EVALUATOR_SPLIT=1` is set because the worker holds the GT credential in this profile; going live additionally requires the `gt_process_split` readiness item. The worker has no HTTP endpoint and therefore no compose healthcheck: judge worker liveness from `GET /v1/admin/system/health` (queue age, dead letters) and `docker compose logs worker` (the startup line lists the registered handlers).

For a production boot, `ENVIRONMENT=production` plus `PROFILE=d1-free-vm` are also required: `validate_production_config` (`backend/app/config.py`) refuses dev-only sentinels and the `d0-local` profile, and `EVALUATOR_SPLIT=1` (already set by the compose file) acknowledges the pre-split GT credential. Set `FRONTEND_ORIGIN` to the deployed origin so the CORS allow-list matches. The `caddy` TLS termination and `cloudflared` Tunnel connector from the master D1 layout are still to be added at rehearsal time.

### 6.2 systemd (alternative to Compose)

Install the repo at `/opt/bughunt`, create the `bughunt` service user, put secrets in `/etc/bughunt/bughunt.env` (root-readable only, mode 0600), then:

```bash
sudo cp deploy/systemd/bughunt-api.service /etc/systemd/system/
sudo cp deploy/systemd/bughunt-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bughunt-api bughunt-worker
```

`bughunt-worker.service` uses `KillSignal=SIGTERM` with a 300 s stop timeout so the graceful drain (REM-070) can finish. Both units run with `NoNewPrivileges`, `ProtectSystem=strict`, and a writable `ReadWritePaths=/opt/bughunt/data` for the artifact store.
