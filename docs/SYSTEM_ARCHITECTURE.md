Status: describes the implementation as of 2026-12-05 (REM-002 process split, Waves 1-5). Deployment execution evidence (compose up on the target VM, cutover) is still pending owner actions — see docs/implementation/REM-002/STATUS.md.

# System Architecture

## 1. What the platform is

The Bug Hunt CTF platform runs the "Fall Back" full-stack debugging competition: teams receive a pre-broken application ("Marina"), submit structured bug reports and CTF flags through the platform, and the platform matches reports against organizer-held ground truth, scores them from an append-only ledger, and releases results at the end of the round. It is a FastAPI application split into THREE runtime processes with per-process database identities (REM-002): a participant API, a staff/admin API and an evaluator worker, with PostgreSQL 17 as the only durable store. There is no Redis, no message broker, no object storage and no microservices platform in v1 — the split is a security boundary (ground-truth isolation), not a scalability move.

Code locations:

| Component | Path | Notes |
| --- | --- | --- |
| Participant API factory | `backend/app/participant_app.py` | Public origin; participant routers only; fail-closed startup (no GT env/module/route) |
| Staff/admin API factory | `backend/app/staff_app.py` | Admin origin only; staff/review/GT-authoring routers; initializes the GT engine (gt_author) in its lifespan |
| Shared HTTP stack | `backend/app/http_stack.py` | Request pipeline (body limits, CORS, security headers, error envelope, request id) used by both factories |
| Routers | `backend/app/routers/*.py` | Participant: public, auth, state, challenges, levels, submissions, leaderboard, announcements, workspace, execution, malpractice_events. Staff: admin, admin_levels, admin_malpractice, review, admin_gt, workspace_admin, execution_admin |
| Domain services | `backend/app/matching.py`, `scoring.py`, `evaluator.py`, `audit.py`, `jobs.py`, `security.py` | No scoring logic lives in HTTP handlers |
| GT boundary | `backend/app/db_gt.py` (engine), `app/routers/admin_gt.py` + `app/gt_authoring.py` (authoring), `app/config_staff.py` / `app/config_evaluator.py` (process settings) | Import allowlist-enforced (tests/test_process_isolation.py) |
| Models | `backend/app/models_app.py` | SQLAlchemy 2.0 (models_gt.py is dead weight behind the boundary; the evaluator uses raw SQL) |
| Evaluator worker | `backend/evaluator_worker.py` | Identity-pinned entrypoint (evaluator_app + gt_reader); reuses the job loop extracted into `worker.py` (`run_loop`) |
| Migrations | Ordered SQL files in `backend/migrations/` (0001 through 0026) | Applied by `scripts/migrate.sh`, tracked in `app.schema_migrations` |
| Seed | `backend/seed.py` | Dev-only demo data (tenant, event, stage, challenge files, ground truth); operator workflow, never a runtime container |
| Frontend | `frontend/` | React 19 + Vite + TypeScript + Tailwind 4, TanStack Query polling; TWO build artifacts (participant + staff) |
| Challenge app | `challenge-app/` | Node 22.5+ / Express 4 / `node:sqlite`, 10 planted bugs (275 points) + 2 flags (60 points) |

Runtime dependencies (from `backend/requirements.txt`): FastAPI 0.128.0, uvicorn 0.44.0, SQLAlchemy >= 2.0.44, psycopg 3 (binary), argon2-cffi, PyJWT, pydantic-settings, python-multipart, cryptography, httpx. Python 3.12.

## 2. Topology

```
       Participants (browser)                 Organizers/reviewers (browser)
            |                                        |
   participant artifact (dist/participant)   staff artifact (dist/staff)
   public origin (Cloudflare Pages)          admin origin (Cloudflare Access; owner decision D-001)
            | same-origin /v1                        | same-origin /v1
            v                                        v
  +---------------------------+      +-----------------------------+
  | Participant API :8100     |      | Staff/admin API :8101       |
  | app.participant_app:app   |      | app.staff_app:app           |
  | (public origin ONLY;      |      | (admin origin ONLY; no      |
  |  fails closed on any GT   |      |  published port in compose; |
  |  env/module/route)        |      |  loopback + gateway in systemd)
  +------------+--------------+      +--------------+--------------+
       app_engine (app_api)          app_engine (admin_api)  gt_engine (gt_author)
               |                            |                        |
               +------------+---------------+------------------------+
                            v
                  +------------------------------------------+
                  |            PostgreSQL 17                 |
                  |  schema app   (32 tables: domain + jobs) |
                  |  schema gt    (6 tables: ground truth)   |
                  |  schema audit (1 table, hash chain)      |
                  +------------------+-----------------------+
                                     |  app.jobs (FOR UPDATE SKIP LOCKED + lease)
                                     v
                  +------------------------------------------+
                  |  Evaluator (evaluator_worker.py)         |
                  |  app side: evaluator_app (traced writes) |
                  |  gt side:   gt_reader (SELECT only)      |
                  |  evaluate_submission, create_review_item,|
                  |  verify_flag, apply_review_outcome,      |
                  |  apply_test_results, release_feedback,   |
                  |  refresh_leaderboard, dispatch_outbox    |
                  +------------------------------------------+
```

The participant API has no GT credential, no GT module in its import graph and no staff route in its registry — enforced at startup (fail-closed), by tests and by the deployment manifests (compose/systemd per-service env files). The staff API is the only GT-authoring process (gt_author); the evaluator is the only other GT-reading process (gt_reader, SELECT-only). The role matrix and its PostgreSQL grant tests are in `docs/implementation/REM-002/DB_ROLE_MATRIX.md` and `backend/tests/test_db_role_grants.py`.

Each frontend talks to its own origin same-origin in dev (Vite proxies `/v1` to `127.0.0.1:8100` for the participant app and to `:8101` for the staff app; see `frontend/vite.config.ts` and `vite.config.staff.ts`), so refresh cookies stay first-party per origin. In the D1 target the participant artifact is served from Cloudflare Pages and the APIs sit behind a Cloudflare Tunnel; that deployment is documented in `DEPLOYMENT_RUNBOOK.md` sections 2 and 6. The Dockerfile and the compose/systemd supervision artifacts are committed and asserted structurally in CI (`scripts/check_no_evaluator_split.sh --compose-check`, `scripts/verify_split.py`), but have not been built or run on the target VM; the cutover is a pending owner action.

## 3. Trust domains and the process/credential boundary

`backend/app/db.py` creates the application engine; `backend/app/db_gt.py` owns the GT engine, which only the staff process (lifespan, gt_author) and the evaluator process (gt_reader) initialize explicitly via `init_gt_engine`. There is no shared settings object carrying a GT URL: participant settings (`app/config.py`) have no GT field at all and the participant app refuses to boot if any GT-flavored environment variable is present.

- Participant API connects as `app_api`: read/write `app`, insert/select `audit`, NO `gt` privilege.
- Staff/admin API connects as `admin_api` (app side) and `gt_author` (GT side): authoring SELECT/INSERT/UPDATE on the five GT tables; no DELETE/TRUNCATE/CREATE, no `gt_test_cases`.
- Evaluator connects as `evaluator_app` (app side, traced write set) and `gt_reader` (GT side, SELECT on exactly the four evaluator tables).

Roles are created and granted by `scripts/dev_db.sh` / `scripts/ci_bootstrap_db.sh` (single source of truth; never migrations). PostgreSQL enforces the boundary even if application code has a bug; `backend/tests/test_gt_isolation.py` and `backend/tests/test_db_role_grants.py` assert the real roles' behavior, and `scripts/verify_split.py` re-probes the matrix against a reachable deployment database. See `GROUND_TRUTH_ISOLATION.md`.

The legacy `gt_admin` and `scheduler` roles are still created (frozen, un-used by any runtime manifest) for rollback safety; their revocation is owner-gated (REM-002 DECISIONS D-003).

## 4. Request pipeline

Implemented in `backend/app/http_stack.py` and mounted by both factories (the combined `app/main.py` entrypoint was deleted with the REM-002 split):

1. Request ID: taken from the incoming `X-Request-Id` header or generated as a 16-hex-char id; stored on `request.state` and echoed on every response.
2. Body size limit: `Content-Length` is validated and the request stream is counted byte by byte. Oversized bodies receive 413 `PAYLOAD_TOO_LARGE` with the standard error envelope; malformed length headers receive a 400 `VALIDATION_ERROR` envelope. Chunked and missing-length requests are capped by the stream count. Limit is `max_body_bytes` (512 KiB); `/v1/uploads` uses `max_upload_bytes` (6 MiB); the workspace full-document PATCH uses `workspace_max_bytes` (8 MiB); POST admin challenge-file uploads use `max_admin_file_body_bytes` (640 KiB, multipart headroom over the handler's own 512 KiB per-file cap, which answers 422 `VALIDATION_ERROR` above it).
3. CORS: exact-origin allow-list from `settings.frontend_origin`, credentials allowed, no wildcards (NET-05). Allowed headers: `Authorization`, `Content-Type`, `Idempotency-Key`, `X-BHCTF-Client`.
4. Authentication: `get_principal` (`deps.py`) decodes the pinned-algorithm JWT (HS256, iss `bughunt-api`, aud `bughunt-participant` or `bughunt-admin`), then re-reads the user and session rows from the database so revocation, disqualification and `token_version` changes take effect immediately (AUTH-01).
5. Authorization: `require_role`, `require_staff` (reviewer/organizer/admin), `require_organizer`, `require_admin`, and `step_up_verified` for sensitive routes (AUTH-09).
6. Validation: Pydantic models per endpoint; participant-visible config values come from the stage row, never from the client.
7. Transaction: handlers run inside `app_session()` (single commit/rollback). The submission path inserts submission + job + outbox + audit in ONE transaction (see `routers/submissions.py`).
8. Error envelope: every error is `{"error": {"code", "message", "request_id", "details"}}` from the catalog in `errors.py`; unhandled exceptions return 500 `INTERNAL_ERROR` with the request id, never a stack trace.
9. Response headers (REM-026 baseline): `X-Request-Id`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: private, no-store` (public, max-age=10 for `/v1/public/*` and `/health`), `X-Frame-Options: DENY`, `Permissions-Policy: geolocation=(), microphone=(), camera=()`, `Strict-Transport-Security: max-age=31536000; includeSubDomains`, and a restrictive `Content-Security-Policy` (`default-src 'self'`).

Time authority: the only clock used for acceptance and state decisions is `SELECT clock_timestamp()` inside the transaction (`db.db_now`, ADR-012; TIM-01/02). The submission path reads it once after locking the stage row.

## 5. State machines

### 5.1 Event

Enforced in `routers/admin.py::set_event_status` via `EVENT_TRANSITIONS`:

```
draft -> configured -> ready -> live -> closed -> finalized -> archived
              |__________|
```

`configured -> ready` and back is the only backward edge. Going `ready -> live` is blocked while any `app.readiness_items` row for the event is `unchecked` (ADM-EV-05); on success the event gets `starts_at` (now) and `ends_at` (now + duration_minutes) if unset.

### 5.2 Stage

Enforced in `routers/admin.py::control_stage` and `::release_results`:

```
draft -> sealed -> armed -> active -> paused -> active (resume)
                       |          |
                       |          +-> ended -> evaluating -> released -> final
                       +-> (disarm back to draft is allowed from sealed)
```

- `start` sets `started_at = clock_timestamp()` and `ends_at = started_at + event.duration_minutes` in the same statement.
- `pause` / `resume` / `end` / `extend` all require a reason string; every transition inserts a row into `app.stage_transitions` with from-status, resulting to-status, actor and reason code (ADM-LV-02, TIM-05). `extend` records a status self-transition.
- `extend` shifts `ends_at` by 1..3600 seconds. Per-user or per-team make-up time is a separate mechanism: `app.time_adjustments` rows (reason codes ACCOMMODATION | OUTAGE | DEVICE_FAILURE | OTHER) are summed into the effective end for deadline checks and the `/v1/state` readout.
- `evaluate` moves ended -> evaluating and enqueues nothing: per-submission evaluation was already enqueued when submissions were accepted. `release` requires a recent step-up, checks the publication barrier (queued/running/dead scoring jobs, needs_review/in_review submissions, required open review items) and then enqueues only `release_feedback` with `publish=true`; the publication worker repeats the barrier under the stage row lock, applies release defaults and penalties, sets `results_published_at`, and enqueues the public `refresh_leaderboard` snapshot in that same transaction. Releasing an already-published stage is idempotent and re-arms the public snapshot refresh when it is missing. A dead job blocks release until it is requeued through `POST /v1/admin/jobs/{job_id}/requeue` (step-up required).

`resume` compensates `ends_at` from the latest real active-to-paused transition, not from stage start or an `extend` self-transition. Legacy `pause` rows are recognized, the compensation is capped at 7200 seconds, and the stage row lock serializes concurrent control actions. Verify the resulting deadline during rehearsal.

### 5.3 Submission

`kind = bug_report` path (statuses on `app.submissions.status`):

```
received -> matched_auto | needs_review | rejected_auto | duplicate
matched_auto  -> in_review (claimed) -> decided | needs_review
needs_review  -> in_review -> decided / duplicate / rejected_auto (reviewer)
decided/matched_auto -> ledgered (release_feedback wrote code_review default)
released: feedback_released = true on every stage submission
disputed: participant opens dispute after release
```

`kind = ctf_flag` path: `received -> matched_auto` (flag verified, bonus ledgered) or `rejected_auto` (unknown flag) or `duplicate` (max_awards reached or award unit already claimed).

Statuses visible to participants are coarsened to `received` until results are published: feedback requires `feedback_released` on the submission, the stage being released/final, and a non-null `stages.results_published_at` marker (INT-01 verdict-oracle defense); see `routers/submissions.py::my_submissions` and `routers/leaderboard.py`.

## 6. Job queue and worker

`app.jobs` is a durable PostgreSQL queue (ADR-003). Claiming is a single `UPDATE ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED)` that sets `status='running'` and a 120 s lease (`jobs.py::claim_next`). The handler runs OUTSIDE the claim transaction. Failures retry with backoff [10, 60, 300, 900] s up to `max_attempts` (default 5), then go to `dead` and surface in `/v1/admin/system/health` and the live-ops view. On worker start (and each loop pass) expired leases are requeued, so a crashed worker's in-flight jobs are retried: delivery is at-least-once, and exactly-once business outcomes come from unique constraints plus idempotent handlers, e.g. `award_claims UNIQUE (stage_id, team_id, award_unit_id)` (DAT-01), ground-truth flag-row IDs as the version-scoped CTF award unit, and `_has_component` checks before inserting ledger entries.

Handlers (all in `backend/app/evaluator.py`): `evaluate_submission`, `create_review_item`, `verify_flag`, `apply_review_outcome`, `apply_test_results`, `release_feedback`, `refresh_leaderboard`, `dispatch_outbox`. The deployment entrypoint is `evaluator_worker.py` (identity-pinned to evaluator_app + gt_reader; refuses any other role pair at boot). It reuses the loop implementation in `worker.py` (`run_loop`), which polls every 2 s and drains up to 20 jobs per pass. Tests run handlers synchronously via `conftest.worker_drain()`.

The outbox table (`app.outbox_events`) is written in the submission transaction and drained by `dispatch_outbox` (marks delivered); it currently has no external consumer, it is the seam for future push notifications (no SSE in v1).

## 7. Frontend architecture

React 19.3 + Vite 8 + TypeScript, Tailwind 4 via `@tailwindcss/vite`, TanStack Query 5 for server state, react-router-dom 7. 99 source files under `frontend/src/` (30 `.ts`, 69 `.tsx`, counted 2026-12-05; split build: `dist/participant` + `dist/staff`, REM-002 Wave 4). Art direction: the "Case File" system in `docs/FRONTEND_DESIGN_DIRECTION.md` (ink/paper palette, hairline borders, bespoke SVG icons in `ui/icons.tsx`, no shadow/gradient decoration).

REM-002 Wave 4 split the frontend into TWO build artifacts (no lazy chunks; the import graph IS the boundary):

- `dist/participant` (entry `index.html` -> `src/main.tsx` -> `ParticipantApp.tsx`): public, auth, participant level/workspace/submissions/results/leaderboard/account routes ONLY. Sourcemaps off. Published on the public origin.
- `dist/staff` (entry `admin.html` -> `src/staff-main.tsx` -> `StaffApp.tsx`): reviewer + organizer/admin console routes (incl. GT authoring screens). Published on the admin origin only (owner decision D-001).
- `scripts/check_participant_bundle.sh` scans the EMITTED participant bytes in CI for staff markers (admin/review pages, AdminShell, GT strings, `/v1/admin`, `/v1/review`, staff entry references, source maps) and fails the build on any hit.

Routes (`ParticipantApp.tsx`, public artifact): `/`, `/event`, `/rules`, `/privacy`, `/terms` (public layout), `/login`, `/dashboard`, `/level/:levelNo/run` (workspace, own chrome), `/level/:levelNo` (`explain`, `rules`, `guide`, `repo/:optionKey`), `/app` (participant shell: index and `workspace` redirect to `/dashboard`; also `submissions`, `submissions/:submissionId`, `results`, `leaderboard`, `account`). Account and session management live at `/app/account` (profile via `GET /v1/me`, device sessions via `GET /v1/me/sessions` with per-session revoke).

Routes (`StaffApp.tsx`, staff artifact): `/review` (reviewer: queue index, `items/:itemId`), `/admin/login` (shared staff sign-in admitting reviewer+organizer+admin), `/admin` (organizer/admin console: index overview, `participants`, `evaluations`, `scoreboard`, `malpractice`, `infrastructure`, `event-config` (the Setup screen), `admins`, `notifications` (Notification Centre), `operations`, `challenges`, plus the REM-002 ground-truth `ground-truth-bugs`/`ground-truth-flags` screens). Every console screen calls the live API (TanStack Query hooks over `lib/api.ts`): the admin-console wiring purged the former in-browser demo store (`admin/store.tsx` no longer exists), the shell and every event-scoped page (overview, participants, evaluations, scoreboard, malpractice, infrastructure, event-config, challenge tools, operations) coordinate through the shared `SelectedEvent` context (`admin/SelectedEvent.tsx`, adopted repo-wide by PR #110 — the selected id is persisted in localStorage and synchronized across open tabs through the browser `storage` event, sensitive mutations are gated behind password step-up via `components/StepUp`, announcement read-state is a bounded localStorage id set via `admin/useStaffAnnouncements.ts`, and every audit viewer stays inside the server page-size cap), and the remaining console capability gaps are requirements, not implemented features (`docs/ADMIN_CONSOLE_GAPS_SPEC.md`). The historical route-by-route inventory (pre-split) is preserved in `docs/audit/frontend/route-and-page-inventory.md`.

Auth handling (`lib/api.ts`, `lib/auth.tsx`): the access token lives in a module variable (memory only, AUTH-02); the refresh token is an HttpOnly cookie the browser holds. On boot the SPA calls `POST /v1/auth/refresh` with `Origin` + `X-BHCTF-Client` headers; a 401 `AUTH_TOKEN_EXPIRED` triggers one silent refresh and one retry. All failures normalize to `ApiRequestError` carrying the server envelope. `/v1/auth/*` is mounted on BOTH API apps so staff authenticate on their own origin (no cross-origin cookies).

Polling cadences (TanStack `refetchInterval`): round state 5 s in the lobby (and 5 s for stage state in the workspace), submissions list 15 s, submission detail 20 s, leaderboard 10-20 s, results 10-30 s, review queue 8 s, admin dashboard 5-15 s, landing page 60 s. Report drafts autosave every 3 s when dirty (`PUT /v1/drafts/{challenge_id}`) with optimistic version conflict handling (FE-01). Time rendering is pinned to `Asia/Kolkata` (`lib/format.ts`); the countdown is derived from the server clock plus a measured offset, never the local clock (TIM-01).

Safety: no `dangerouslySetInnerHTML` anywhere in `frontend/src` (verified by grep); participant content renders through `PlainMarkdown` (`ui/components.tsx`), which formats text without raw HTML (EVA-05).

## 8. Deliberately omitted in v1, and why

| Omitted | Where the decision lives | Follow-up |
| --- | --- | --- |
| Code runner (participant "Run") | `config.py` `runner_enabled=False`, ADR-010 fallback; d1guide 19.3 requires a separate runner VM | Isolated runner VM + gateway, or stay deterministic-only |
| AI-assisted scoring | `config.py` `ai_assessment_enabled=False` (DEC-13); `docs/AI_TOOLING_RESEARCH_AND_DECISION.md` | Provider evaluation gate R5 must pass first |
| Redis / shared cache / SSE | PostgreSQL holds everything (DAT-11); polling at 5-30 s is adequate for 50 users (d1guide 5.5) | Add SSE only if measurements justify it; polling stays as fallback |
| MFA for admins | Step-up is password re-entry valid 5 min (`deps.py::step_up_verified`, AUTH-09) | Cloudflare Access + WebAuthn is the documented production path (ADR-008) |
| Email delivery | No mail is sent: account creation returns `password_setup_required` to the console and password reset is admin-only (`routers/admin.py`) | SMTP or transactional provider wiring before a public event |
| PgBouncer / multi-replica scaling | Three single-instance processes (participant API, staff API, evaluator); pool 8 + overflow 4 per engine (DAT-09) | Add pgbouncer and per-process connection budgets if replicating |
| Object storage | Challenge files are text rows in `app.challenge_files` (max 512 KiB per file) | Move blobs to a private bucket when repositories grow |

## 9. Deployment profiles

- D0 (local dev, what actually runs today): PostgreSQL binaries auto-detected by the scripts (portable `../tools/pg17` if present, else system install; PostgreSQL 16 or 17), dev cluster on port 5434, databases `bughunt` and `bughunt_test`, roles `app_api` / `admin_api` / `evaluator_app` / `gt_reader` / `gt_author` (+ frozen legacy `gt_admin` / `scheduler` until owner-gated revocation), THREE processes via `scripts/run_dev.sh`: participant API on 8100 (app_api, GT env stripped), staff API on 8101 (admin_api + gt_author), evaluator `evaluator_worker.py` (evaluator_app + gt_reader); Vite on 5173 (participant) / staff dev config. Scripts: `scripts/dev_db.sh`, `scripts/migrate.sh`, `scripts/run_dev.sh`; `scripts/verify_split.py` re-proves the split locally.
- D1 (target): one OCI Always Free Ampere A1 VM (2 OCPU / 12 GB) running the three processes + PostgreSQL behind Cloudflare DNS/TLS/Tunnel, participant artifact on Cloudflare Pages, staff artifact on the admin origin behind Cloudflare Access (owner decision D-001). Capacity targets and the qualification gate are in `PERFORMANCE_AND_CAPACITY.md`; the procedure is in `DEPLOYMENT_RUNBOOK.md` (compose or systemd; both committed and structurally asserted, not yet executed on the target VM).
- D2 (multi-domain, resilient) is explicitly out of scope for v1 (`config.py` profile comment).
