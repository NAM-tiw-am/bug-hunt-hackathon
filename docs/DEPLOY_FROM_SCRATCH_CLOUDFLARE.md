# Deploy from scratch: local Docker backend + Cloudflare Pages frontend + Cloudflare Tunnel

Status: verified on 2026-12-04 against commit `afc5453` (Dockerfile retry hardening + compose frontend services). The Cloudflare Pages Function proxy and the named tunnel steps below were exercised live; the Pages deploy itself must be re-run from a clean checkout to confirm the exact dashboard values.

This guide is the minimal path to a public deployment of Bug Hunt CTF with:

- **Backend** (participant API, staff API, evaluator, Postgres) running locally in Docker Compose.
- **Frontend** (participant SPA) deployed to **Cloudflare Pages**.
- **Connectivity** via a **named Cloudflare Tunnel** so the browser reaches the backend over HTTPS on your domain without opening inbound ports.

The staff/admin frontend is intentionally NOT published here; it stays on the internal compose network (or a separate admin origin behind Cloudflare Access).

---

## 0. Prerequisites

- Docker + Docker Compose v2 (`docker compose version` must work).
- A Cloudflare account with a domain on Cloudflare DNS (this guide uses `echoflow.in` as the example; replace with your domain).
- `cloudflared` installed locally (no sudo needed if you extract the binary to `~/.local/bin`):
  ```bash
  mkdir -p ~/.local/bin
  curl -fL --retry 8 --retry-delay 5 -o /tmp/cloudflared.deb \
    https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
  dpkg -x /tmp/cloudflared.deb /tmp/cf
  cp /tmp/cf/usr/bin/cloudflared ~/.local/bin/cloudflared
  ~/.local/bin/cloudflared --version
  ```
- Node.js + npm for the frontend build.
- Disk space: the images + build cache need ~5 GB. If you are tight, prune first:
  ```bash
  rm -rf ~/.cache/uv ~/.cache/pip
  docker builder prune -af
  ```

---

## 1. Backend: local Docker Compose

From the repo root.

1. Configure secrets (copy and edit; never commit real secrets):
   ```bash
   cp .env .env.local   # or edit .env in place; it is gitignored
   ```
   Required for compose to start (dev placeholders are fine for local):
   - `POSTGRES_PASSWORD`
   - `APP_API_PASSWORD`
   - `ADMIN_API_PASSWORD`
   - `EVALUATOR_APP_PASSWORD`
   - `GT_READER_PASSWORD`
   - `GT_AUTHOR_PASSWORD`
   - `JWT_SECRET`
   - `FRONTEND_ORIGIN` (must include the Pages origin, see §2)
   - `STAFF_FRONTEND_ORIGIN` (compose requires it; any value works if you do not publish the staff frontend)

2. Build and start (retry wrapper for bad networks):
   ```bash
   export STAFF_FRONTEND_ORIGIN=http://localhost:5174
   export FRONTEND_ORIGIN="http://localhost:5173,https://<your-pages-domain>"
   for i in 1 2 3 4 5; do docker compose up --build -d && break; sleep 20; done
   docker compose ps
   ```

3. Verify:
   ```bash
   curl -sS http://127.0.0.1:8100/health
   # expect {"status":"ok","database_app":"up",...}
   ```

Notes:
- The participant API is on `127.0.0.1:8100` only (no public port). The tunnel in §3 is the intended public route.
- `db-init` runs once and exits 0; `api`, `staff-api`, `worker` restart on failure.
- If `docker compose config` complains about `STAFF_FRONTEND_ORIGIN`, export it (above) or add it to your env file.

---

## 2. Frontend: build and deploy to Cloudflare Pages

The deploy workflow (`.github/workflows/deploy-pages.yml`) lands with the
participant-artifact slice of this split; it deploys `frontend/dist/participant`
on every push to `main` and expects:

- repository secrets `CLOUDFLARE_API_TOKEN` (a token with the
  Cloudflare Pages:Edit permission) and `CLOUDFLARE_ACCOUNT_ID`;
- the Pages project name it deploys to is set once in the workflow
  (`PAGES_PROJECT` env, default `bughunt-frontend`) - create the project
  with the same name in this section or the deploy fails closed.


The SPA is a static build plus a Pages Function that proxies `/v1/*` and `/health` to the backend, so the browser sees a single origin (the refresh cookie stays first-party and the CSRF `Origin` check passes).

> **Production prerequisites (stack review P2, REM-002 / PR #128):** the Pages
> proxy must front the **split participant backend** (participant API only -
> the REM-002 process split), **not the pre-split combined backend**. Until the
> split lands, the combined `api` process still mounts the staff route families
> under `/v1` (`/v1/admin/*`, `/v1/review/*`, `/v1/ops/*`, `/v1/testing/*`, plus
> staff auth/execution routes - see the `include_router` list in
> `backend/app/main.py`), so it **must not be published through the proxy**:
> everything in this guide before the split lands is a rehearsal/staging deploy
> on trusted networks, not a production exposure. The staff-route blocklist in
> `functions/v1/[[path]].ts` (it 404s those families at the proxy) is
> **defense-in-depth against misconfiguration - it is not permission to expose
> the combined backend.**

1. Build both artifacts (participant + staff):
   ```bash
   cd frontend
   npm ci
   npm run build
   # outputs: dist/participant (public) and dist/staff (admin, do not publish)
   ```
   > Split-order note: the two-artifact build (`dist/participant` +
   > `dist/staff`, `build:participant`/`build:staff`) arrives with the
   > frontend-split slices of the REM-002 series (staff SPA, then the
   > participant extraction). On a tree with only THIS slice the single
   > `npm run build` still emits the combined artifact to `dist/` - deploy
   > that as the public origin for now, and re-run this guide's deploy after
   > the frontend split lands to publish `dist/participant`.

2. Deploy `dist/participant` to Cloudflare Pages:
   - Cloudflare dashboard → Workers & Pages → Create → Pages → Upload assets.
   - Project name: e.g. `bughunt-frontend`.
   - Build output directory: `dist/participant` (if you let Pages build from Git, set build command `npm ci && npm run build:participant` and output `dist/participant`).
   - **Do NOT** add a build command that runs `build:staff`; the staff artifact must never be published.

3. Add the Pages Function proxy (this repo already contains it under `frontend/functions/`):
   - `functions/v1/[[path]].ts` proxies `/v1/*` to `BACKEND_ORIGIN`.
   - `functions/health.ts` proxies `/health`.
   - If you deploy via Git, Pages picks these up automatically. If you upload `dist/` directly, also upload the `functions/` directory at the project root (Pages Functions live at the project root, not inside `dist/`).

4. Set the environment variable in the Pages project:
   - Settings → Environment variables → `BACKEND_ORIGIN = https://api.<your-domain>` (the tunnel hostname from §3; for the first deploy you can use the temporary `trycloudflare.com` URL, but switch to the named-tunnel hostname before going live).
   - Add `echoflow.in` (Pages custom domain) and `www.echoflow.in` as custom domains on the Pages project if you want the apex served by Pages.

5. Update the backend CORS allow-list to include the Pages origin:
   ```bash
   export FRONTEND_ORIGIN="http://localhost:5173,https://bughunt-frontend.pages.dev,https://echoflow.in,https://www.echoflow.in,https://app.echoflow.in"
   docker compose up -d --force-recreate api
   docker exec bug-hunt-hackathon-api-1 env | grep FRONTEND_ORIGIN
   ```
   Without this, `POST /v1/auth/refresh` from the Pages origin returns **403 `AUTH_FORBIDDEN` (Origin not allowed)** — that is the CSRF gate in `backend/app/deps.py::check_csrf`, not a tunnel problem.

---

## 3. Cloudflare Tunnel (named, persistent)

A named tunnel gives you stable hostnames (`api.echoflow.in`) instead of a random `trycloudflare.com` URL.

1. Authenticate and create the tunnel:
   ```bash
   ~/.local/bin/cloudflared tunnel login
   ~/.local/bin/cloudflared tunnel create bughunt
   # prints ID + credentials JSON path under ~/.cloudflared/
   ```

2. Route DNS (use `--overwrite-dns` if the apex already has a record; plain `route dns` can fail with Cloudflare error 1000 on an existing apex):
   ```bash
   ~/.local/bin/cloudflared tunnel route dns --overwrite-dns bughunt api.echoflow.in
   ~/.local/bin/cloudflared tunnel route dns --overwrite-dns bughunt www.echoflow.in
   ```

3. Write `~/.cloudflared/config.yml` (adjust the ID/credentials path from step 1):
   ```yaml
   tunnel: <TUNNEL_ID>
   credentials-file: /home/<user>/.cloudflared/<TUNNEL_ID>.json
   ingress:
     - hostname: api.echoflow.in
       service: http://127.0.0.1:8100   # local backend
     - hostname: www.echoflow.in
       service: http://127.0.0.1:5173   # optional local frontend; for Pages, omit and let Pages serve www
     - service: http_status:404
   ```

4. Run it (with a retry loop for bad networks):
   ```bash
   for i in 1 2 3 4 5 6 7 8; do ~/.local/bin/cloudflared tunnel run bughunt; sleep 10; done
   ```

5. Verify:
   ```bash
   curl -sS https://api.echoflow.in/health   # 200
   ```

For a quick throwaway tunnel instead of a named one:
```bash
~/.local/bin/cloudflared tunnel --url http://127.0.0.1:8100
# prints a temporary https://<random>.trycloudflare.com URL
```

---

## 4. End-to-end verification

- `curl https://api.echoflow.in/health` → 200 (tunnel → backend).
- `curl https://<pages-domain>/health` → 200 (Pages Function → `BACKEND_ORIGIN` → backend).
- `curl https://<pages-domain>/v1/...` → same-origin API responses (no CORS/CSRF 403).
- Browser: load the Pages URL, sign in; the refresh call `POST /v1/auth/refresh` must succeed (no 403).
- `docker compose ps` shows `api`, `staff-api`, `worker`, `postgres` healthy; `cloudflared` process is running.

---

## 5. Common failures and fixes

| Symptom | Cause | Fix |
|---|---|---|
| `POST /v1/auth/refresh` → 403 `AUTH_FORBIDDEN` | Backend `FRONTEND_ORIGIN` does not include the Pages origin | Add the Pages origin to `FRONTEND_ORIGIN` and recreate `api` (§2 step 5) |
| `DNS_PROBE_POSSIBLE` on `echoflow.in` / `www` | Missing or stale DNS record | Re-run `cloudflared tunnel route dns --overwrite-dns` (§3 step 2) or add the Pages custom domain |
| Cloudflare `1000 Internal server error` on `route dns` | Record already exists | Use `--overwrite-dns` |
| Tunnel URL changed | Quick tunnel restarted | Use a named tunnel (§3) or re-read the URL from `logs/cloudflared.log` |
| `docker compose config` error about `STAFF_FRONTEND_ORIGIN` | Required variable unset | `export STAFF_FRONTEND_ORIGIN=http://localhost:5174` |
| Disk full during build | Docker cache | `docker builder prune -af` (§0) |
| Pages Function 500 `BACKEND_ORIGIN is not set` | Env var missing in Pages | Set `BACKEND_ORIGIN` in Pages project settings (§2 step 4) |

---

## 6. Security notes

- **Production prerequisites (stack review P2):** go live only with the split
  participant backend behind `BACKEND_ORIGIN` (REM-002 / PR #128). The
  pre-split combined backend serves the staff API families and must not be
  published through this proxy; the staff-route blocklist in
  `functions/v1/[[path]].ts` is defense-in-depth, not an exposure license
  (see the callout in §2).
- The participant API container holds NO GT credential by design; do not add GT-flavored env vars to the `api` service.
- The staff API and staff frontend are not exposed via this tunnel. If you need an admin origin, put it behind Cloudflare Access and a separate hostname.
- Keep `JWT_SECRET`, role passwords, and the tunnel credentials JSON out of Git. The tunnel credentials file under `~/.cloudflared/` is a secret.
- For a real event, set `ENVIRONMENT=production`, rotate all dev passwords, and set `COOKIE_DOMAIN=.echoflow.in` so the refresh cookie is shared across the apex and subdomains.