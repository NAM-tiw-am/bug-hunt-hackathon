Status: describes the implementation as of 2026-12-05 (REM-002 Wave 4: three-service process/credential model, section 6; live-event seeding points at the generated injected challenge trees, §1 step 3 and §3 T-30; PR #71 review follow-ups: per-service OS identities, hardened units and nftables staff-API isolation in §6.2, and the secrets split JWT_SECRET / JWT_SECRET_STAFF / VERIFICATION_SECRET in §6.0)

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
   - Creates the seven-role model (REM-002 Wave 3): `app_api` (participant API), `admin_api` + `gt_author` (staff API), `evaluator_app` + `gt_reader` (evaluator worker), plus the frozen legacy `gt_admin` / `scheduler` (dev passwords; see `docs/implementation/REM-002/DB_ROLE_MATRIX.md`), and grants per the trust boundary, including default privileges for future tables.
2. Migrations: `bash scripts/migrate.sh`.
   - Runs as `PGUSER=pgadmin` (the database owner).
   - Creates `app.schema_migrations` and applies `backend/migrations/*.sql` in order.
3. Seed (dev only, known credentials): `cd backend && python seed.py` (add `--reset` to clear first).
   - Prints seeded staff/participant credentials (`Dev-only!Passw0rd!`). No invitation tokens are generated.
   - Never run against a live deployment.
   - By default the seed ingests the clean challenge sources (`challenge-app/` and `challenge-app-option-b/`), which carry no planted defects, while the seeded ground truth (anchor hashes and line ranges) was resolved against the generated injected trees. For a dev-profile event that participants will actually play, set `MARINA_CHALLENGE_DIR` and `MARINA_CHALLENGE_DIR_B` to the generated injected trees (e.g. `../challenge-app-injected` and `../challenge-app-option-b-injected`) before seeding; seed.py warns when the served tree does not resolve the ground-truth anchors. Seeding the clean sources is expected for local development and automated tests.
   - Shortcut: `bash scripts/run_dev.sh` performs steps 1-4 (add `--no-seed` / `--reset-seed`).
4. APIs + evaluator (REM-002 Wave 4 process split — same three processes in dev and production):
   - `scripts/run_dev.sh --no-seed` starts all three after steps 1-2: participant API `uvicorn app.participant_app:app` on 127.0.0.1:8100 (launched with GT/admin env vars stripped — it fails closed if any reaches it), staff/admin API `uvicorn app.staff_app:app` on 127.0.0.1:8101 (admin_api + gt_author), and the evaluator `python evaluator_worker.py` (evaluator_app + gt_reader, identity-pinned). Logs: `logs/api.log`, `logs/staff-api.log`, `logs/worker.log`.
   - PR #71 review finding 6: the launcher VERIFIES the startup instead of assuming it. It polls `/readyz` (readiness, not liveness) on both APIs with `curl --fail`, waits for the evaluator's startup marker (`worker starting (handlers: ...)`, printed only after both engine boot probes pass) in `logs/worker.log`, and on failure or interruption stops the three processes it started; on a verified start it prints their PIDs and leaves them running. The worker process is launched with `VERIFICATION_SECRET` set to a dev-only default (D-005: the worker no longer carries the participant token root); that default must never appear in a production manifest.
   - The combined single-process entrypoint (`app.main:app`) was REMOVED in REM-002 Wave 4; `python worker.py` remains only as the legacy library entrypoint for rollback and is wired into no deployment manifest.
5. Frontend: `cd frontend && npm ci && npm run dev`.
   - Vite on 5173 (strictPort), proxying `/v1` and `/health` to 8100 so the refresh cookie is first-party; the staff route families (`/v1/admin`, `/v1/review`, `/v1/ops`, `/v1/testing`, `POST /v1/execution/jobs/{id}/cancel`, `POST /v1/execution/submissions/{id}/official-run-signature` and `POST /v1/auth/register` — PR final R3 relocations) are proxied to the staff API on 8101 — the intentional single-origin REHEARSAL shape (both families reachable through one dev origin so the refresh cookie stays first-party); production is stricter and REJECTS the staff families on the public gateway (§6.6) (`npm run dev:staff` serves the staff SPA on 5174).
6. Verify:
   - `curl http://127.0.0.1:8100/health` must show `database_app: up` and `database_gt: "owned-by-evaluator"` (a marker: the participant process holds no GT credential and does not probe GT; the staff API on 8101 and the evaluator report their own health).
   - `python scripts/e2e_journey.py --base http://127.0.0.1:8100 --staff-base http://127.0.0.1:8101` must exit 0 (the split-stack assertion set: staff steps on the staff base, participant base 404s every staff route family).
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

- `DATABASE_URL_APP`, `JWT_SECRET`, `JWT_SECRET_STAFF`, `VERIFICATION_SECRET`, `ENVIRONMENT`, `FRONTEND_ORIGIN`, `PROFILE`, `STAFF_PORTAL_URL`, `PARTICIPANT_PORTAL_URL`. Per-process (PR #71 review F2 + D-005): the participant API reads `DATABASE_URL_APP` (app_api), `JWT_SECRET` (participant-portal token root), `VERIFICATION_SECRET` (receipt/flag/audit-chain key root), `ENVIRONMENT`, `FRONTEND_ORIGIN`, `PROFILE` and `STAFF_PORTAL_URL` (cross-portal link target); the staff API additionally reads `DATABASE_URL_GT` (the gt_author DSN), `JWT_SECRET_STAFF` (its OWN token-signing root; staff never signs with the participant root) and `PARTICIPANT_PORTAL_URL`, and it never receives plain `JWT_SECRET`; the evaluator reads `DATABASE_URL_APP` (evaluator_app) + `DATABASE_URL_GT` (gt_reader) + `VERIFICATION_SECRET` (receipt-code key material; see §6.0) and carries no token-signing root at all. `JWT_SECRET_STAFF` and `VERIFICATION_SECRET` are REQUIRED in production (the config gate fails closed; development falls back to Settings dev defaults). `DATABASE_URL_ADMIN` (F-D-06/07) is the database-owner connection used only by `backend/seed.py --reset`; no runtime process builds an engine from it, and a production boot refuses the dev default.
- REM-002 Wave 4: the pre-split `EVALUATOR_SPLIT` acknowledgment is RETIRED. The combined app that read it (`app.main`) was deleted; the participant app now fails closed if the variable is present in ANY environment, and `scripts/check_no_evaluator_split.sh` fails the build if the string reappears in any runtime manifest. Production readiness is proven by the split deployment itself (see section 6), not by an acknowledgment.
- Kill-switch ceilings: `RUNNER_ENABLED` / `AI_ASSESSMENT_ENABLED` / `TELEMETRY_ENABLED` (all default false).
- `MINIMUM_CLIENT_VERSION`: when set, `/v1` requests from clients older than this version (or sending no `X-Client-Version` header) are rejected with 426 `CLIENT_VERSION_UNSUPPORTED`; empty means the gate is off.
- `HIDDEN_TEST_RUNNER_PATH`: optional external runner executable for hidden functional tests (REM-043; leave unset to disable the runner). Participant-triggered runner children receive a scrubbed environment (`PATH`, `LANG`, `TZ`, `HOME` only) — never DB URLs or secrets.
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
3. Compose service layout (committed in `docker-compose.yml`; REM-002 Wave 4 process/credential model — one image, three runtime services):
   - Committed: `postgres:17` (pinned digest), a one-shot `db-init` service (role/grant bootstrap + migrations), `api` (participant app, role `app_api`, NO GT credential in its environment — the participant app fails closed if one is added), `staff-api` (staff app, roles `admin_api` + `gt_author`, internal compose network only, NO published port), and `worker` (`evaluator_worker.py`, roles `evaluator_app` + `gt_reader`, identity-pinned). All three runtime services restart on failure.
   - Still to be authored at rehearsal time: `caddy`/gateway (TLS termination, body-size limits, security headers, route map per section 6.6) and `cloudflared` (Tunnel connector, token via env file; a second tunnel route with Cloudflare Access for the admin origin).
4. Secrets:
   - Generate `JWT_SECRET` (participant-portal token root), `JWT_SECRET_STAFF` (staff-portal token root) and `VERIFICATION_SECRET` (receipt/flag/audit-chain key root), each 32+ random bytes and three INDEPENDENT secrets (PR #71 review F2 + D-005; production boots fail closed without the latter two). Add DB passwords for every runtime role: `app_api` (participant API), `admin_api` + `gt_author` (staff API), `evaluator_app` + `gt_reader` (evaluator), plus `POSTGRES_PASSWORD`; the frozen legacy roles (`gt_admin`, `scheduler`) keep passwords only until Wave 5 revokes them.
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
7. Frontend (REM-002 Wave 4: two artifacts — see agent E's split build):
   - `npm run build` in `frontend/` produces the participant artifact for the public origin (Cloudflare Pages) and the staff artifact for the admin origin (Cloudflare Access).
   - Each SPA assumes same-origin `/v1`; the gateway route map is section 6.6.
8. First-boot checks (before any users):
   - Participant `/health` (public origin) shows `database_app: up` and `database_gt: "owned-by-evaluator"` (marker); staff `/readyz` (admin origin) returns 200; `docker compose logs worker` / `journalctl -u bughunt-worker` shows the evaluator booted on `evaluator_app` + `gt_reader`.
   - systemd hosts: verify the staff-API loopback isolation ruleset is loaded and effective (`deploy/firewall/README.md`, decision D-003): a curl from the `bughunt-api` user to 127.0.0.1:8101 must time out, a curl from root must connect. Record the result in the deployment checklist.
   - Re-run the pytest role tests against the production database to prove the grant boundary.
   - Run the split-stack e2e journey (`scripts/e2e_journey.py --base <public origin> --staff-base <admin origin>`).
   - Admin pass-through: create event and teams -> register a participant in Admin > Participants (email, name and team) -> verify the new account has no password -> first sign-in with that registered email sets the initial password -> subsequent sign-in checks that password -> create challenge, upload the participant files, freeze, publish, enter ground truth via the GT endpoints on the ADMIN origin (step-up required) -> submit one report and one flag end to end.
9. Backups before going live: see BACKUP_AND_RECOVERY.md; the restore drill is a readiness gate (`backup_restore`).

## Upgrade ordering for the account-policy migrations

For releases that apply migrations `0006_remove_legacy_account_tokens.sql`, `0007_remove_account_status.sql`, `0008_drop_team_status.sql`, `0009_scoring_pipeline.sql`, `0010_gt_bug_level.sql`, `0011_stage_results_publication.sql`, `0012_jobs_lease_owner.sql`, `0013_artifact_status_check.sql`, `0014_feature_flags.sql`, or `0015_malpractice_and_incidents.sql`, do not run the old application against the new schema. `0006` breaks only the invite/reset routes it removes, but `0007` and `0008` drop `app.users.status` and `app.teams.status`, which a pre-migration build selects on authenticated routes (every authenticated request reads `users.status`), so a running old build fails across the whole API, not just on removed routes, until the new build is up:

1. Stop the old API and worker processes.
2. Apply database migrations with `scripts/migrate.sh`.
3. Start the application build that no longer references invite/password-reset tables, `app.users.status` or `app.teams.status`, and that understands the new scoring pipeline columns/tables and `stages.results_published_at`.
4. Verify `/health`, sign in with one participant and one staff test account, and run the PostgreSQL-backed test suite before reopening the event.
5. Migration `0011_stage_results_publication.sql` deliberately does not backfill legacy released rows. A stage with a null publication marker remains hidden until an organizer safely completes the explicit release workflow. Never set or backfill this marker manually.
6. Migration `0012_jobs_lease_owner.sql` adds a nullable `lease_owner` column to `app.jobs`; existing rows get NULL (no owner), which is safe. Migration `0013_artifact_status_check.sql` widens the `app.submission_artifacts.status` CHECK to include `used` and `abandoned`; existing rows already use values within the new constraint. Migration `0014_feature_flags.sql` creates the `app.feature_flags` overlay table; it is additive and requires no data backfill. Migration `0015_malpractice_and_incidents.sql` creates `app.incidents`, `app.incident_events`, `app.incident_notes` and `app.warnings` (all `IF NOT EXISTS`, additive) and adds the nullable `category` and `incident_id` columns plus indexes to `app.score_ledger_entries`; existing rows get NULL for both, which is safe, and no data backfill is required. `0012` through `0015` are additive, so an old build keeps working while migrations apply, but the malpractice routes only exist in the new build.
7. Migration `0031_db4_tenant_scoped_email.sql` makes email identity tenant-local: the global unique index on bare `app.users.email` (`ix_app_users_email`) is dropped and replaced by `ix_app_users_tenant_email`, unique on `(tenant_id, lower(email))`, so the same email may now legally exist in different tenants. A tenant-less login whose email matches more than one tenant fails closed with the generic 401 `AUTH_INVALID_CREDENTIALS` (non-enumerating, never an arbitrary tenant's account), and the login API gained an optional tenant slug (`LoginIn.tenant`, resolved server-side) in the same change, so a user whose email exists in several tenants supplies their organization slug to disambiguate. Run the duplicate-email preflight first: it lives in `docs/implementation/DB-4/MIGRATION_RUNBOOK.md` section 1, and the migration itself refuses to run over within-tenant duplicate emails (never auto-merging or deleting rows).

## Event-specific account lifecycle

- Participant accounts are created only by an administrator from Admin > Participants. Registration requires a registered email address, participant name and event team.
- No invitation token or activation URL is generated. The public `POST /v1/auth/activate` route is not registered for this event.
- On first sign-in, the server checks the email against registered accounts. Only a passwordless participant who already belongs to a team may set an initial password. Staff accounts must have an administrator-assigned password. Unknown emails, passwordless staff and participants without team membership receive the generic invalid-credentials response. (REM-004's stricter no-claim proposal was superseded by this owner-chosen policy, PR 59/60 lineage.)
- This event deliberately does not verify mailbox ownership during participant first-password claim. Someone who knows a registered participant email can claim its initial password. This is an accepted risk; administrators must distribute registered participant emails through a controlled channel.
- Password recovery is not self-service. Only an administrator can reset another account's password after fresh step-up confirmation (`POST /v1/admin/users/{user_id}/password-reset`); this is also how a participant's initial password is assigned. The reset revokes the target account's sessions and refresh tokens. Deliver the password in person or through an organization-approved authenticated one-to-one channel; never use email, public/team chat, event chat, tickets, or logs.
- Legacy invite and public reset-token tables are dropped by migration `0006_remove_legacy_account_tokens.sql`. Account lifecycle status is removed by `0007_remove_account_status.sql`; disabled/disqualified legacy users have memberships detached, password hashes cleared and sessions revoked before the column is dropped. Migration `0008_drop_team_status.sql` removes the obsolete team status column; disqualification is represented by removing the member/team. User rows remain for scoring/audit foreign-key history.
- Seeded deployments are single-tenant (the dev seed creates exactly one tenant, `sdc-vitb`), so the login page's optional organization field is dormant: the field ships optional (a blank value submits exactly the same login request as before), and with one tenant in the seed no login needs it. When a second tenant becomes real, users whose email exists in several tenants must supply their organization slug on login; a tenant-less login whose email matches more than one tenant fails closed with the generic 401 (the same non-enumerating `AUTH_INVALID_CREDENTIALS` as a wrong password, never an arbitrary tenant's account).

## Worker lifecycle (REM-052 note)

- Worker leader election: the deadline auto-submit scan is guarded by a session-level `pg_try_advisory_lock` on a fixed key (REM-021), so with N workers running only the elected leader runs the singleton scan; the others skip it. No external scheduler is required.
- Graceful shutdown drain: on SIGTERM/SIGINT the worker stops claiming new jobs, lets in-flight work finish (REM-070), requeues its own still-running leases once (`db.requeue_owned_leases`, keyed on the `lease_owner` column set by `jobs.claim_next` - migration 0012), then exits cleanly. Use a normal `SIGTERM` when restarting the worker under systemd (`TimeoutStopSec` should exceed the longest job).
- GT credential boundary (REM-002, FINAL): the evaluator (`evaluator_worker.py`) is a separate process holding only the read-only `gt_reader` GT credential plus its own `evaluator_app` app identity; it is identity-pinned and refuses to boot on any other role pair. The participant API holds NO GT credential at all (fail-closed startup). The pre-split acknowledgment variable was retired in Wave 4 (`scripts/check_no_evaluator_split.sh` guards its return).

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
  - `flag_auto_submit_enabled` stops BOTH deadline scanners (the per-participant scan and the fenced workspace scan). The stage publication barrier counts participants the scanners still owe a submission, unconditionally: with the flag off, a level stage's results stay unpublishable until the flag is re-enabled and the count drains (release jobs retry with backoff and dead-letter at 5 attempts — re-enable, then publish; see DECISIONS.md D-8). Record any mid-event flip with its reason in the audit trail.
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

## 6. Container and systemd deployment (REM-002 Wave 4: three-service process/credential model)

Runtime status: **unverified**. The image has not been built and the stack has not been started in this environment. Validation performed: `docker compose config` (with `JWT_SECRET` set), `scripts/check_no_evaluator_split.sh --compose-check` (YAML structural assertions: api env carries no GT variable, staff-api has no published port, worker runs `evaluator_worker.py`), unit parsing, and the static deploy-hardening test (`backend/tests/test_deploy_hardening.py`: pins the per-service unit identities, the hardening directive baseline and the run_dev.sh readiness contract).

### 6.0 Process/credential model and environment files

One image, THREE runtime services, each with its own DB identity pair (`docs/implementation/REM-002/DB_ROLE_MATRIX.md` is the grant-level source of truth):

| Service (compose) | systemd unit | Process | app-schema role | gt-schema role | Env file (systemd) / env block (compose) |
| --- | --- | --- | --- | --- | --- |
| `api` | `bughunt-api.service` | `uvicorn app.participant_app:app` :8100 (public origin) | `app_api` | NONE — a GT variable in this env makes startup fail closed | `/etc/bughunt/bughunt.env` |
| `staff-api` | `bughunt-staff-api.service` | `uvicorn app.staff_app:app` :8101 (admin origin only; no published port in compose, loopback bind under systemd) | `admin_api` | `gt_author` | `/etc/bughunt/bughunt-staff.env` |
| `worker` | `bughunt-worker.service` | `python evaluator_worker.py` (identity-pinned; no HTTP) | `evaluator_app` | `gt_reader` (SELECT-only) | `/etc/bughunt/bughunt-worker.env` |
| `db-init` (one-shot) | — (bootstrap step) | `scripts/ci_bootstrap_db.sh` + `scripts/migrate.sh` as `pgadmin` | creates/syncs all roles | — | compose env block only |

Environment files (names of variables only, never values; all three files are root:root mode 0600: systemd reads them as the manager before dropping to the service user, so the service identities never need read access to them; `deploy/systemd/setup-service-users.sh` creates them as commented templates):

- `/etc/bughunt/bughunt.env` (participant, REDUCED): `DATABASE_URL_APP` (app_api DSN), `JWT_SECRET` (the participant-portal token root), `VERIFICATION_SECRET` (the receipt/flag/audit-chain key root; PR #71 review D-005), `ENVIRONMENT`, `PROFILE`, `FRONTEND_ORIGIN` (public origin), `STAFF_PORTAL_URL` (cross-portal link target). Nothing else: the participant app fails closed at startup on any GT-flavored variable (a GT DSN, an admin DSN, the retired pre-split acknowledgment, any `*_GT_*` name), so a stale pre-split env file breaks the unit loudly instead of booting a combined process.
- `/etc/bughunt/bughunt-staff.env` (staff API): `DATABASE_URL_APP` (admin_api DSN), `DATABASE_URL_GT` (gt_author DSN), `JWT_SECRET_STAFF` (the STAFF-portal token root: staff signs with this root ONLY, and plain `JWT_SECRET` is deliberately absent from this file; PR #71 review F2), `VERIFICATION_SECRET`, `ENVIRONMENT`, `PROFILE`, `FRONTEND_ORIGIN` (the ADMIN origin), `PARTICIPANT_PORTAL_URL` (cross-portal link target). `JWT_SECRET_STAFF` and `VERIFICATION_SECRET` are REQUIRED in production.
- `/etc/bughunt/bughunt-worker.env` (evaluator): `DATABASE_URL_APP` (evaluator_app DSN), `DATABASE_URL_GT` (gt_reader DSN), `VERIFICATION_SECRET`, `ENVIRONMENT`. No frontend variable (the evaluator has no HTTP surface) and NO token-signing root of any portal (D-005, resolved by the PR #71 review): the worker MINTS verifiable receipt codes (deadline auto-submit, fenced workspace submits) keyed from the verification root, so it carries `VERIFICATION_SECRET` (required in production; a production worker boot without it dies at the config gate) and never the participant or staff signing roots. Rotating `VERIFICATION_SECRET` means rotating it in ALL THREE env files.

### 6.1 Docker Compose (recommended for the VM)

Images are pinned by multi-arch digest (never `latest`):
- `python:3.12.12-slim-bookworm@sha256:593bd06e...` (backend base)
- `postgres:17.6-bookworm@sha256:f3bd19c6...`

```bash
cd /path/to/bug-hunt-hackathon
export POSTGRES_PASSWORD=...         # postgres superuser (pgadmin)
export APP_API_PASSWORD=...          # participant API role; dev default app_api_dev
export ADMIN_API_PASSWORD=...        # staff API app-side role; dev default admin_api_dev
export EVALUATOR_APP_PASSWORD=...    # evaluator app-side role; dev default evaluator_app_dev
export GT_READER_PASSWORD=...        # evaluator GT (read-only) role; dev default gt_reader_dev
export GT_AUTHOR_PASSWORD=...        # staff API GT authoring role; dev default gt_author_dev
export GT_ADMIN_PASSWORD=...         # frozen legacy role (no runtime consumer; Wave 5 revokes)
export SCHEDULER_PASSWORD=...        # frozen legacy role (no runtime consumer; Wave 5 revokes)
export JWT_SECRET=$(openssl rand -hex 32)
export JWT_SECRET_STAFF=$(openssl rand -hex 32)    # staff-portal token root (PR #71 review F2)
export VERIFICATION_SECRET=$(openssl rand -hex 32)  # receipt/flag/audit-chain root (D-005)
docker compose up --build
```

`db-init` re-runs are idempotent: on an existing database the bootstrap creates only missing objects and re-syncs every role password from the `*_PASSWORD` variables above (runtime roles and frozen legacy roles alike), so `docker compose up` against a kept pgdata volume succeeds after a restart or redeploy. With the dev defaults left in place, `validate_production_config` refuses any `ENVIRONMENT=production` boot (the dev role password is a refusal trigger on any host and port), so a forgotten password override fails closed.

If `db-init` fails (a bootstrap or migration error), the runtime services never start: they stay in the Created state because their `depends_on: service_completed_successfully` is never satisfied, so their logs are empty. Check `docker compose logs db-init` first; that is where the cause is.

Services: `postgres` (healthcheck), `db-init` (runs `scripts/ci_bootstrap_db.sh` for least-privilege roles then `scripts/migrate.sh`, exactly once per boot), `api` (participant app on 127.0.0.1:8100; environment deliberately carries NO GT variable — the participant app's fail-closed startup is the enforcement, and `scripts/check_no_evaluator_split.sh` guards the manifests; `/readyz` healthcheck: PR #71 review finding 6 moved the probe from `/health` to readiness, which is GT-independent on the participant app by construction, so a GT outage no longer flaps the public container), `staff-api` (staff app on the internal compose network ONLY, no published port, `/readyz` healthcheck), and `worker` (`evaluator_worker.py`, identity-pinned to `evaluator_app` + `gt_reader`; carries `VERIFICATION_SECRET` and no token-signing root, D-005). All three run as the non-root `appuser` (uid 10001) with `restart: unless-stopped`; the worker gets a 300 s stop window and the APIs 60 s windows so the SIGTERM drain finishes, mirroring the systemd units. Artifact uploads (Levels 3-4) live in the shared `artifacts` volume mounted at `/app/data` in `api` and `worker`: the API writes the bytes and the worker reads and cleans them up (`artifact_lifecycle`), so they survive container recreation. The worker has no HTTP endpoint and therefore no compose healthcheck: judge worker liveness from `GET /v1/admin/system/health` on the staff API (queue age, dead letters) and `docker compose logs worker` (the startup line lists the registered handlers).

For a production boot, `ENVIRONMENT=production` plus `PROFILE=d1-free-vm` are also required: `validate_production_config` (`backend/app/config.py`) refuses dev-only sentinels and the `d0-local` profile. Set `FRONTEND_ORIGIN` to the deployed public origin (and `STAFF_FRONTEND_ORIGIN` to the admin origin) so the CORS allow-lists match. The gateway (`caddy`/Tunnel route map per section 6.6) is still to be added at rehearsal time. There is no acknowledgment variable and no readiness checkbox that can substitute for the split: the participant env carries no GT credential by construction.

### 6.2 systemd (alternative to Compose)

Install the repo at `/opt/bughunt`, then bootstrap the per-service OS identities (PR #71 review finding 1; idempotent, safe to re-run):

```bash
sudo bash deploy/systemd/setup-service-users.sh
```

This creates the group `bughunt-data` and the three system users `bughunt-api`, `bughunt-staff`, `bughunt-worker` (each with its own primary group, home `/nonexistent`, shell `/usr/sbin/nologin`, and membership in `bughunt-data`), the `/etc/bughunt` directory (root:root 0750) with the three env files from section 6.0 as commented templates (root:root 0600; systemd reads them as the manager before dropping privileges, so the service users never need read access), and the artifact store `/opt/bughunt/data` (root:bughunt-data 2770, setgid, group-writable: the API writes artifacts, the worker reads and cleans them up). Fill in the real DSNs and secrets in the three env files next. Then:

```bash
sudo cp deploy/systemd/bughunt-api.service deploy/systemd/bughunt-staff-api.service \
        deploy/systemd/bughunt-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bughunt-api bughunt-staff-api bughunt-worker
```

Each unit runs as its OWN user (`User=bughunt-api` / `bughunt-staff` / `bughunt-worker`, `SupplementaryGroups=bughunt-data`); they never share an OS identity, so one compromised process can neither read a sibling's `/proc/<pid>/environ` (that was the PR #71 review P1 finding) nor reuse its account. `bughunt-worker.service` keeps `KillSignal=SIGTERM` with a 300 s stop timeout so the graceful drain (REM-070) can finish; the APIs keep 60 s. All three units share the hardening baseline: the Wave 4 directives (`NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `ReadWritePaths=/opt/bughunt/data`) plus the review additions: `ProtectProc=invisible` (hides other users' processes and their environments), `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`, empty `CapabilityBoundingSet=`/`AmbientCapabilities=`, `LockPersonality`, `MemoryDenyWriteExecute`, `SystemCallFilter=@system-service`, `SystemCallArchitectures=native`, `ProtectKernelTunables`/`ProtectKernelModules`/`ProtectKernelLogs`/`ProtectControlGroups`/`ProtectClock`, `RestrictRealtime`, `RestrictSUIDSGID`, `RemoveIPC`, `UMask=0027` (artifacts stay readable by `bughunt-data` only) and `PrivateDevices`/`DevicePolicy=closed`. The worker unit documents one revisit point: if the (default-off) execution plane is ever enabled on this host, `MemoryDenyWriteExecute` and `PrivateDevices` may conflict with the podman-based runner and must be re-reviewed. `backend/tests/test_deploy_hardening.py` fails the build if any of this regresses (shared user, dropped directive, swapped env files).

`bughunt-staff-api.service` binds 127.0.0.1:8101: the admin-origin gateway (Cloudflare Access tunnel or reverse proxy) is the only intended route in. Close the same-VM loopback path for the other service identities (decision D-003) by loading the nftables owner-matching ruleset:

```bash
sudo nft -f deploy/firewall/staff-api-isolation.nft
```

The rule drops connections to 127.0.0.1:8101 from the `bughunt-api` and `bughunt-worker` users; the reverse proxy (root/www-data) is deliberately not matched. Persistence options and the verification probes (a curl from `bughunt-api` must time out; from root must connect) are in `deploy/firewall/README.md`.

### 6.3 Cutover order (existing deployments; WAVE_PLAN section 5)

Ordered for a single-instance production inside a MAINTENANCE WINDOW (no zero-downtime claim — spec section 10). Each step is independently verifiable; do not proceed past a failed step.

1. **Prepare (backward compatible, additive):** deploy the Wave 3+ role additions by re-running the bootstrap as `pgadmin` (`bash scripts/ci_bootstrap_db.sh`, or `scripts/dev_db.sh` conventions on the host; idempotent) plus migrations as usual. No service restarts needed. *Rollback:* none needed (additive).
2. **Move the evaluator:** switch the worker env to the `evaluator_app`/`gt_reader` DSNs (new `/etc/bughunt/bughunt-worker.env`, or the compose `worker` env), restart `bughunt-worker` (`docker compose up -d worker`), and verify the job drain plus an evaluator journey end to end. *Rollback:* roll back the worker to the previous ISOLATED revision (code rollback of the evaluator entrypoint — the current evaluator_worker.py pins its identities and would refuse app_api/gt_admin DSNs by design, W4-R1-a MINOR-3); no participant impact; never touch the participant env.
3. **Start the staff API:** create `/etc/bughunt/bughunt-staff.env` (admin_api + gt_author), start `bughunt-staff-api.service` (or compose `staff-api`), and verify staff GT authoring, step-up and freeze rules on the admin origin. *Rollback:* stop the staff service; staff UI temporarily unavailable; participant journey unaffected.
4. **Switch gateway routes + frontend origins:** the PUBLIC origin routes only the participant API and REJECTS (never routes) the staff route families (`/v1/admin*`, `/v1/review*`, `/v1/ops*`, `/v1/testing*`, `POST /v1/execution/jobs/{id}/cancel`, `POST /v1/execution/submissions/{id}/official-run-signature`, `POST /v1/auth/register`, `/health?detail=full`); the ADMIN origin (Cloudflare Access) routes the staff API; publish the split frontend artifacts. *Rollback:* revert gateway routes to the previous upstreams — which after steps 2-3 are the ISOLATED services, not the combined process.
5. **Redeploy the participant API with the reduced env:** replace `/etc/bughunt/bughunt.env` contents with the participant variables only (section 6.0) and restart `bughunt-api` (compose: `docker compose up -d api`). The fail-closed startup is now active: if any GT-flavored variable is still present the unit exits nonzero with the variable NAME in the log. *Rollback:* see section 6.4 — a rollback NEVER restores a GT credential to this process.
6. **Verify the integrated deployment:** run the split-stack e2e journey (`python scripts/e2e_journey.py --base https://<public-origin> --staff-base https://<admin-origin>`) and the role/grant tests against the production database; record the evidence (Wave 5's `scripts/verify_split.py` automates this).
7. **Revoke legacy (after owner sign-off):** rotate then drop the `gt_admin`/`scheduler` grants per section 6.5.

### 6.4 Rollback rules (GLOBAL INVARIANT)

- **No rollback step — at ANY point of the cutover, for any service — may restore a GT credential or GT-flavored environment variable to the PARTICIPANT process.** This invariant applies to gateway reverts, code rollbacks, env-file restores and disaster recovery alike (spec section 10.8).
- A participant-API rollback is a code-level rollback to the previous ISOLATED revision (Wave 4 tag) with the same reduced env file. Re-adding `DATABASE_URL_GT` (or any GT-flavored variable) to `/etc/bughunt/bughunt.env` is prohibited by this runbook AND refused by the application itself: the participant app fails closed in every environment, so the combined pre-split process cannot be resurrected by config alone.
- Gateway/origin rollbacks revert to the previous ISOLATED upstreams (post step 3 of section 6.3), never to a combined app.
- Worker and staff-API rollbacks are env repoints + restarts (sections 6.3 steps 2-3); they never touch the participant service.

### 6.5 Secret rotation (per-role passwords)

Role passwords are rotated per role, independently, because each runtime process holds exactly one app role + at most one GT role (a participant-API rotation never disturbs the staff API or evaluator):

1. Generate the new password (`openssl rand -base64 32`).
2. Change it in PostgreSQL as `pgadmin`: `ALTER ROLE <role> WITH PASSWORD '<new>';` (compose deployments may instead re-run `db-init` with the new `<ROLE>_PASSWORD` env — the bootstrap re-syncs role passwords idempotently).
3. Update the ONE env file that carries that role's DSN (section 6.0 table) and restart only that unit: participant `app_api` -> `bughunt-api`; staff `admin_api`/`gt_author` -> `bughunt-staff-api`; evaluator `evaluator_app`/`gt_reader` -> `bughunt-worker`.
4. Verify: the unit restarts cleanly, `/readyz` (participant, staff) returns to 200, and `docker compose logs` / `journalctl -u <unit>` shows no auth failures. The evaluator's identity pinning fails fast on a wrong role, so a mispaste is caught at boot.
- `JWT_SECRET` (participant-portal token root) and `JWT_SECRET_STAFF` (staff-portal token root) rotate INDEPENDENTLY per portal (PR #71 review F2): rotating one invalidates only that portal's sessions and refresh tokens, never the other's. `VERIFICATION_SECRET` (the receipt/flag/audit-chain/execution-receipt key root, D-005) is the one secret shared by all three services: rotate it in all three env files in one maintenance window, and expect receipts signed under the old root to stop verifying.
- The frozen legacy roles (`gt_admin`, `scheduler`): rotate their passwords to random unusable values once no rollback path references them, then drop roles and grants in Wave 5 after owner sign-off (DB_ROLE_MATRIX.md "Retirement").

### 6.6 Gateway route map and residual risks

Intended request routing (the ONLY components that may route to the staff API):

| Origin | Artifact | Routes to | Notes |
| --- | --- | --- | --- |
| Public origin (Cloudflare Pages + Tunnel) | participant SPA | participant API (`:8100`) for participant `/v1` families | Staff families are REJECTED at this origin from cutover step 4 — never routed, never proxied. The participant app 404s them by construction. |
| Admin origin (Cloudflare Access; owner decision D-001) | staff SPA | staff API (`:8101`) | `/v1/admin*`, `/v1/review*`, `/v1/ops*`, `/v1/testing*`, `POST /v1/execution/jobs/{id}/cancel`, `POST /v1/execution/submissions/{id}/official-run-signature` (PR final R3: the §13.3 organizer step-up signature moved to the staff app), `POST /v1/auth/register` (PR final R3: admin-only registration), `/health?detail=full` (plus the dual-mounted `auth` login/logout/refresh/step-up, `me`, `leaderboard`, `results` and `announcements` families so staff log in and read the notification feed on their own origin — the 2026-12-05 main merge added the GT-free announcements read for the staff bell/Notification Centre). |

- The participant API has NO address, route, service credential or configured upstream to reach the staff API: nothing in its environment names the staff service, and it contains no code path that calls it. Never trust caller-supplied forwarded identity headers without a trusted-proxy contract (spec section 6).
- Residual risk, compose: all services share the default compose network, so `staff-api` is network-reachable from the `api` container by IP/DNS even though the participant app has no configured path to call it. Full network segmentation (separate compose networks + explicit gateway links) is an owner decision (DECISIONS D-003).
- Residual risk, systemd single-host: CLOSED by the PR #71 review follow-ups (DECISIONS D-003, resolved). `staff-api` binds 127.0.0.1:8101, which used to be loopback-reachable from any process on the VM; the per-service OS identities plus `ProtectProc=invisible` (section 6.2) stop the participant process from reading the staff API's environment, and `deploy/firewall/staff-api-isolation.nft` (owner-matching nftables rule) drops its loopback connections to 127.0.0.1:8101. Deployments that cannot load the ruleset use the documented alternative: explicit residual-risk acceptance recorded by the owner in DECISIONS D-003 (`deploy/firewall/README.md`).

- Cookie isolation for the two dev consoles (REM-002 review M-17): cookies
  ignore ports, so run the staff console on a different host
  (`http://127.0.0.1:5174` via `npm run dev:staff -- --host 127.0.0.1`, or
  open it by IP) than the participant console (`http://localhost:5173`) —
  otherwise the two `bhctf_refresh` cookies overwrite each other.
