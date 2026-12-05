Status: dev reference as of 2026-12-05 (live Docker stack + Cloudflare tunnel). Dev-only; rotate all credentials before any real/public event.

# Developer Access and Endpoint Map

This document maps the running Bug Hunt CTF deployment (frontend + backend + tunnel), the key API endpoints, and the dev/event accounts created for developer work.

## 1. Live URLs

| Surface | URL | Notes |
| --- | --- | --- |
| Participant frontend (primary) | https://app.echoflow.in | Cloudflare named tunnel proxies to `https://bughunt-frontend.pages.dev` (Pages CI/CD deployment) |
| Participant frontend (tunnel, alt) | https://www.echoflow.in | Same tunnel/frontend |
| Participant frontend (Pages) | https://bughunt-frontend.pages.dev | Cloudflare Pages project `bughunt-frontend` (auto-deploy workflow on `main`) |
| Participant frontend (Pages, previous) | https://echoflow-app.pages.dev | Earlier Pages project (still deployed earlier) |
| Backend API (tunnel) | https://api.echoflow.in | Cloudflare named tunnel -> local API (`127.0.0.1:8100`) |
| Participant API (local) | http://127.0.0.1:8100 | Docker `api` service |
| Staff/admin API (local, internal) | http://127.0.0.1:8101 (container) | Docker `staff-api` service (not publicly published; internal compose network) |
| Participant frontend (local) | http://127.0.0.1:5173 | Docker nginx serving `dist/participant`, proxies `/v1,/health` to `api:8100` |
| Staff frontend (local) | http://127.0.0.1:5174 | Docker nginx serving `dist/staff`, proxies to `staff-api:8101` |

Health checks:
- `GET https://api.echoflow.in/health` (backend)
- `GET https://app.echoflow.in/health` (frontend nginx -> backend proxy)
- `GET http://127.0.0.1:8100/health` (local backend)

## 2. Docker / runtime (local)

Started via `docker compose` from repo root (`docker-compose.yml`).

| Service | Role | Port / note |
| --- | --- | --- |
| `postgres` | PostgreSQL 17.6 (pgdata volume) | internal 5432 |
| `db-init` | bootstrap roles/grants + migrations (one-shot) | exits 0 on success |
| `api` | participant API (`app.participant_app:app`) | `127.0.0.1:8100` |
| `staff-api` | staff/admin API (`app.staff_app:app`) | internal only |
| `worker` | evaluator worker | internal only |
| `frontend` | participant SPA (nginx) | `127.0.0.1:5173` |
| `staff-frontend` | staff SPA (nginx) | `127.0.0.1:5174` |

Redeploy (dev, with required envs; values shown are dev placeholders, not production secrets):
```bash
FRONTEND_ORIGIN="https://echoflow-app.pages.dev,http://localhost:5173,https://www.echoflow.in,https://echoflow.in,https://app.echoflow.in,https://bughunt-frontend.pages.dev" \
STAFF_FRONTEND_ORIGIN="http://localhost:5174" \
VERIFICATION_SECRET="dev-only-verification-secret-change-me-0123456789" \
JWT_SECRET_STAFF="dev-only-staff-secret-change-me-0123456789" \
docker compose up --build -d
```

DB recreate (keeps volume) + repopulate:
```bash
# recreate postgres container (keeps pgdata volume)
docker compose up -d --force-recreate postgres
# restart dependents
docker compose up -d --force-recreate db-init api staff-api worker frontend staff-frontend
# repopulate dev work data (idempotent)
docker exec -i bug-hunt-hackathon-staff-api-1 python - < scripts/seed_dev_work_data.py
```

## 3. Cloudflare

| Item | Value |
| --- | --- |
| Named tunnel | `bughunt` (ID `23617b23-de08-42ee-b6e3-99c055f95b10`) |
| Tunnel config | `~/.cloudflared/config.yml` (local machine) |
| Tunnel creds | `~/.cloudflared/23617b23-de08-42ee-b6e3-99c055f95b10.json` (local machine) |
| Tunnel routes | `api.echoflow.in` -> `http://127.0.0.1:8100`, `app.echoflow.in` -> `https://bughunt-frontend.pages.dev` (serves Pages CI/CD deploy), `www.echoflow.in` -> `http://127.0.0.1:5173` |
| Pages project | `bughunt-frontend` (`bughunt-frontend.pages.dev`) |
| Pages auto-deploy | `.github/workflows/deploy-pages.yml` (on push to `main` for `frontend/**` or workflow file; also `workflow_dispatch`) |
| Pages build | `npm run build:participant` in `frontend/`, deploy `frontend/dist/participant` |

Required GitHub Actions repo secrets for Pages auto-deploy:
- `CLOUDFLARE_API_TOKEN`
- `CLOUDFLARE_ACCOUNT_ID`

## 4. Event / IDs (current dev event)

| Item | ID / value |
| --- | --- |
| Event | `Fall Back - Full-Stack Software Debugging Challenge` |
| Event ID | `01a2362e-e32c-7fc7-8db4-096c9586e6ea` |
| Event slug | `fall-back-2026` |
| Event status | `live` (Level 1 active) |
| Level 1 stage | `01a2362e-e55f-74b6-b9c9-0e9487e7ec68` (`Level 1: Find the Bugs`, active) |
| Level 2 stage | `01a2362e-e560-75f1-865c-5fa2233305d8` (`Level 2: Trace the Cross-File Defect`, draft) |
| Level 3 stage | `01a2362e-e564-7296-9059-54e14da6ac99` (`Level 3: Repair and Side Quest`, draft) |
| Level 4 stage | `01a2362e-e566-7b4a-a732-8a27f4c57e7e` (`Level 4: Tests and Documentation`, draft) |
| Main stage | `01a2362e-e332-773a-8966-4f121cd433f5` (`Fall Back Main Challenge`, draft) |
| Challenge (Marina, FastAPI) | `01a2362e-e43b-7057-a51d-a1d1fbb42b23` (published) |
| Challenge (Marina, Node/papyrus) | `01a2362e-e333-7c01-952c-ffc927e89dd5` (published) |

Repo options (Level 1 lock): `A` = Marina (Node/Express + SQLite), `B` = Marina (FastAPI + SQLite). Dev seeder locks option A by default.

## 5. Accounts (dev-only)

Created for developer work. Do not use for a real/public event; rotate/change before any real event.

### Admin / Organizer

| Role | Name | Email | Password |
| --- | --- | --- | --- |
| admin | Echoflow Admin | `admin@echoflow.in` | `Wh&iOH4XsW%wiAibom` |
| organizer | Echoflow Organizer | `organizer@echoflow.in` | `4N^MILE1IId3ZR2RcD` |

### Teams and participants (5 teams x 4)

| Team | Join code | Team ID | Member (role) | Email | Password |
| --- | --- | --- | --- | --- | --- |
| Falcon | `7H3CM6DP` | `01a2420d-87e7-7d01-9cba-b983cf481ebb` | Aarav Nair (captain) | `falcon1@echoflow.in` | `z#TGc0787FQa7^%0^p` |
| Falcon | `7H3CM6DP` | `01a2420d-87e7-7d01-9cba-b983cf481ebb` | Diya Menon (member) | `falcon2@echoflow.in` | `u&X@%9q&UpOqN!y1Iv` |
| Falcon | `7H3CM6DP` | `01a2420d-87e7-7d01-9cba-b983cf481ebb` | Rohan Kulkarni (member) | `falcon3@echoflow.in` | `uDPVlxYQjObZyvHfYl` |
| Falcon | `7H3CM6DP` | `01a2420d-87e7-7d01-9cba-b983cf481ebb` | Meera Iyer (member) | `falcon4@echoflow.in` | `%FIbF!9FduS3gIf1Ho` |
| Lynx | `YNQX0D4P` | `01a2420d-899f-7152-a741-f12cfe655ee9` | Kabir Singh (captain) | `lynx1@echoflow.in` | `P!XYjimg*wmnw4YoRJ` |
| Lynx | `YNQX0D4P` | `01a2420d-899f-7152-a741-f12cfe655ee9` | Ananya Rao (member) | `lynx2@echoflow.in` | `n!M@XlFB6z1jVy14Uf` |
| Lynx | `YNQX0D4P` | `01a2420d-899f-7152-a741-f12cfe655ee9` | Siddharth Joshi (member) | `lynx3@echoflow.in` | `c9CdKd^rd%H8JEafRc` |
| Lynx | `YNQX0D4P` | `01a2420d-899f-7152-a741-f12cfe655ee9` | Priya Sharma (member) | `lynx4@echoflow.in` | `b!ka5Mox%iLpHCkn8z` |
| Orion | `IFWOLV7G` | `01a2420d-8b65-769c-b940-f2ece412fd66` | Aditya Verma (captain) | `orion1@echoflow.in` | `keph89SVeW1EjGHR*v` |
| Orion | `IFWOLV7G` | `01a2420d-8b65-769c-b940-f2ece412fd66` | Sneha Pillai (member) | `orion2@echoflow.in` | `m4E8IKxD%ph6UGemLW` |
| Orion | `IFWOLV7G` | `01a2420d-8b65-769c-b940-f2ece412fd66` | Vikram Reddy (member) | `orion3@echoflow.in` | `MID41t62e7Eve9msBb` |
| Orion | `IFWOLV7G` | `01a2420d-8b65-769c-b940-f2ece412fd66` | Ishita Gupta (member) | `orion4@echoflow.in` | `7m93s#5$dN!SwHGPNW` |
| Viper | `ZO0LP4SH` | `01a2420d-8d34-7570-9baf-0288950b069b` | Arjun Patel (captain) | `viper1@echoflow.in` | `%GeD@ldD!KOgyM0tbL` |
| Viper | `ZO0LP4SH` | `01a2420d-8d34-7570-9baf-0288950b069b` | Kavya Nambiar (member) | `viper2@echoflow.in` | `F@yy8MdKSt0MJLHQHz` |
| Viper | `ZO0LP4SH` | `01a2420d-8d34-7570-9baf-0288950b069b` | Nikhil Das (member) | `viper3@echoflow.in` | `P@YXSEKCahGB9ENDl*` |
| Viper | `ZO0LP4SH` | `01a2420d-8d34-7570-9baf-0288950b069b` | Tanvi Bose (member) | `viper4@echoflow.in` | `!Bc^zZBs8641aarueW` |
| Zenith | `LBJ1LG71` | `01a2420d-8eee-7f99-8379-9ced56333f9f` | Rahul Mehta (captain) | `zenith1@echoflow.in` | `IGUu$kkCbkC9mSb%Oj` |
| Zenith | `LBJ1LG71` | `01a2420d-8eee-7f99-8379-9ced56333f9f` | Pooja Krishnan (member) | `zenith2@echoflow.in` | `vleCsnHSiqfVM#rX8B` |
| Zenith | `LBJ1LG71` | `01a2420d-8eee-7f99-8379-9ced56333f9f` | Varun Saxena (member) | `zenith3@echoflow.in` | `rSw@qVDnau0LR$8K6R` |
| Zenith | `LBJ1LG71` | `01a2420d-8eee-7f99-8379-9ced56333f9f` | Neha Kapoor (member) | `zenith4@echoflow.in` | `z&*iqp5hOX@W*H6Faa` |

Notes:
- The original dev-seed demo accounts also exist (e.g. `admin@example.com` / `Dev-only!Passw0rd!`, `organizer@example.com`, Team Lambda/Vector participants) as created by `backend/seed.py`. Treat them as dev-only.
- Do not commit real production secrets (JWT/verification keys, DB passwords, Cloudflare tokens). Rotate dev secrets before any public event.

## 6. Participant frontend routes (where to look)

| Page | Route |
| --- | --- |
| Login | `/login` |
| Dashboard | `/dashboard` |
| Level 1 explain | `/level/1/explain` |
| Level 2 explain | `/level/2/explain` |
| Level 3 explain | `/level/3/explain` |
| Level 4 explain | `/level/4/explain` |
| Level rules | `/level/{n}/rules` |
| Level guide | `/level/{n}/guide` |
| Level workspace (codespace/run) | `/level/{n}/run` |
| Workspace redirect (current level) | `/app/workspace` |
| Submissions | `/app/submissions` |
| Submission detail | `/app/submissions/{submissionId}` |
| Results | `/app/results` |
| Leaderboard | `/app/leaderboard` |
| Account | `/app/account` |

## 7. Key API endpoints (participant, Bearer token)

Auth/session:
- `POST /v1/auth/login` (body: `{ "email", "password" }`, header `X-BHCTF-Client: web`) -> access token
- `POST /v1/auth/refresh`
- `POST /v1/auth/logout`
- `GET /v1/me`

State/progress:
- `GET /v1/state`
- `GET /v1/levels`
- `GET /v1/progress`
- `GET /v1/levels/{n}/gate`
- `GET /v1/levels/{n}/content` (explain page data)
- `GET /v1/levels/{n}/workspace` (workspace/codespace entry; enforces gate)

Submissions/results:
- `GET /v1/submissions`
- `GET /v1/submissions/{submissionId}`
- `GET /v1/team/score`
- `GET /v1/results/{stageId}` (requires results released/published)
- `GET /v1/leaderboard/{stageId}` (requires results released/published; visibility rules apply)

Event/announcements:
- `GET /v1/events/active`
- `GET /v1/events/{eventId}/announcements`
- `GET /v1/events/{eventId}/rules`
- `GET /v1/team`

Staff/admin endpoints are under `/v1/admin/...` and `/v1/staff/...` on the staff API (internal). See `backend/app/routers/admin.py` and `docs/API_CONTRACTS.md`.

## 8. Dev data / workspace checkout scripts

`scripts/seed_dev_work_data.py` (idempotent) auto-adds dev data so participant pages work:
- locks repo option A for teams missing a choice (fixes workspace `REPO_NOT_LOCKED`)
- initializes participant flow state
- repairs active-stage window / auto-advanced pointers (fixes workspace window-closed cases)
- inserts sample Level 1 submissions
- inserts score ledger entries + a Level 1 leaderboard snapshot
- `--release` (opt-in) publishes Level 1 results/leaderboard (do not use on a live active real event unless you intend to close/release Level 1)

Run:
```bash
# inside docker (recommended for running stack)
docker exec -i bug-hunt-hackathon-staff-api-1 python - < scripts/seed_dev_work_data.py

# local (with backend env configured)
backend/.venv/bin/python scripts/seed_dev_work_data.py [--event-id <uuid>] [--release] [--dry-run]
```

Level workspace checkout (one script per workspace, dev-only; moves pointers/activates stages, do not use on a real live event unless intended):

```bash
# Level 2
docker exec -i bug-hunt-hackathon-staff-api-1 python - --level 2 < scripts/checkout_level_workspace.py
# or: backend/.venv/bin/python scripts/checkout_level2_workspace.py [--email user@example.com] [--dry-run]

# Level 3
docker exec -i bug-hunt-hackathon-staff-api-1 python - --level 3 < scripts/checkout_level_workspace.py
# or: backend/.venv/bin/python scripts/checkout_level3_workspace.py [--email user@example.com] [--dry-run]

# Level 4
docker exec -i bug-hunt-hackathon-staff-api-1 python - --level 4 < scripts/checkout_level_workspace.py
# or: backend/.venv/bin/python scripts/checkout_level4_workspace.py [--email user@example.com] [--dry-run]
```

What these do (dev shortcut): accept rules for the participant(s), lock repo, mark previous levels submitted, move pointer to target level `exec` (direct workspace) by default, activate target stage and open a 2-hour window. After that open `/level/{n}/run` directly (or `/level/{n}/explain`). Use `--node explain` if you want the explain page first.

## 9. Quick smoke (example)

```bash
# login (participant)
curl -sS -X POST https://api.echoflow.in/v1/auth/login \
  -H 'Content-Type: application/json' -H 'X-BHCTF-Client: web' \
  -d '{"email":"falcon1@echoflow.in","password":"z#TGc0787FQa7^%0^p"}'

# then use Authorization: Bearer <access_token> for:
# /v1/me /v1/levels /v1/levels/1/content /v1/levels/1/workspace /v1/submissions /v1/team/score
```
