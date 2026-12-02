# Security Review (Agent 9)

Audit date: 2026-12-01. Scope: verification of the auth model as implemented, and confirmation (with file:line evidence) of the open security residuals named in TODO.md §1/§3 and the round-1 audit. Read at HEAD of `main` (`d81d725`). No new vulnerability claims are made here without code proof; every "verified" line was re-checked in this round. Companion: `architecture-audit.md` in this directory (REM-002 process-level GT boundary), and `docs/audit/backend/auth-and-permissions.md` (Agent 3) for the endpoint-by-endpoint auth inventory.

## 1. Auth model verification (what is actually implemented and holds)

### 1.1 JWT families, audiences, lifecycle

- **Algorithm pinning**: `decode_access_token` decodes with `algorithms=[settings.jwt_algorithm]` (HS256) and rejects anything else, trying exactly two audiences in fixed order (`security.py:123-138`). `alg` confusion / `none` are structurally rejected. Production refuses the dev default secret at issue time (`security.py:99-102`) and at boot (`config.py:219-224`, `_DEV_ONLY_SENTINELS` checked by `validate_production_config`, `config.py:226-250`, wired into lifespan at `main.py:86-91`).
- **Two audiences, not two token families**: `aud` is `bughunt-participant` or `bughunt-admin` per role (`security.py:107`). This is a role separation at verification time, not separate signing keys (see residual R1 below — one `jwt_secret` keys everything).
- **Server-side session state on every request**: `get_principal` joins `app.users` + `app.sessions`, checks `revoked_at` and compares the `tv` claim against the row's `token_version` (`deps.py:97-117`). Password reset / disqualification therefore revoke access tokens instantly with no denylist — verified by the code path, matching `SECURITY_ARCHITECTURE.md` §1's claim.
- **Refresh tokens are opaque random values** (`secrets.token_urlsafe(48)`, `security.py:78-80`), stored as SHA-256 hashes; rotation stores the successor **encrypted** (Fernet keyed from `jwt_secret`, `security.py:41,82-90`); reuse inside the 10 s grace window returns the same successor, outside it revokes the family and the session (`auth.py:350-382`). The token-vs-session ownership check (REM-078) resolves the token to its own `(user, session)` pair and treats a mismatch as reuse (`auth.py:306-346`). Verified working as documented.
- **Step-up is session-bound and server-side**: `/v1/auth/step-up` stamps `app.sessions.step_up_at` after password verification; `deps.step_up_verified` re-reads it on every gated route within `STEP_UP_WINDOW_S = 300` (`deps.py:184-216`), so a step-up grant cannot outlive its session or be replayed from another session. GT-authoring and sensitive admin routes depend on it (`admin.py:254`, `deps.step_up_verified`). It remains password re-entry, NOT MFA — honestly documented (`SECURITY_ARCHITECTURE.md` §5, §11).
- **GT isolation via roles (SQL level)**: `app_engine` connects as `app_api` with no `gt` permission; `gt_engine` connects as `gt_admin`; only evaluator/GT code paths use `gt_session` (`db.py:44-50` with the REM-002 warning at `db.py:10-16`). Regression-tested by `tests/test_gt_isolation.py`. The residual is the *process-level* boundary (REM-002) — see architecture report §3.

### 1.2 Tenant scoping

Verified real and consistently applied: `Principal.tenant_id` is derived server-side from the joined users row, never from the body (`deps.py:77-82`); `tenancy.require_tenant` fails closed on a missing tenant (`tenancy.py:36-46`); `require_event_in_tenant`/`require_stage_in_tenant`/`require_team_in_tenant`/`require_challenge_in_tenant` all add `tenant_id = :tid` and return non-enumerating 404s (`tenancy.py:49-120`). The rules gate resolves the event within the caller's tenant (`deps.py:158-181`), and rules acceptance does the same (`auth.py:648-655`). Spot-checks across routers found tenant filters on the review queue (`review.py:58-62,148-150`), decision recording (`review.py:292-302`), hidden tests (`levels.py:1571-1573`) and workspace routes — no bare cross-tenant path parameter handling was found in the sampled surfaces.

### 1.3 CSRF / CORS / headers

- Only `/v1/auth/refresh` is cookie-authenticated and it requires exact-Origin plus `X-BHCTF-Client` (`deps.py:224-232`; applied at `auth.py:302`). CORS is exact-origin allow-list, no wildcards (`main.py:116-134`).
- A full baseline security-header set is applied on every response: nosniff, no-referrer, `private, no-store`, `X-Frame-Options: DENY`, Permissions-Policy, HSTS, restrictive CSP (`main.py:195-208`). This closes the older "no CSP" gap on the API surface.
- One header gap (TODO Bug 8, confirmed present): `/health?detail=full` — the staff-only branch exposing job counts and lease owners — still gets `Cache-Control: public, max-age=10` because the middleware's public-cache branch keys on the path prefix `/health` alone (`main.py:209-210`) without excluding `detail == "full"`.

### 1.4 Rate limiting

In-process sliding window keyed by identity (`deps.py:47-65`) with bounded memory (`deps.py:39-44`), applied on login (20/min/IP, 10/min/email), step-up failures, submissions, file content, search. Per-process by design and honestly documented (`SECURITY_ARCHITECTURE.md` §4). Correct for the single-replica D1 deployment; `max_concurrent_requests_per_user` remains declared-but-unenforced (`config.py:74`, no consumer — see R5).

## 2. Confirmed open residuals — severity-rated

All five items requested for verification were re-checked against current code. Each is **confirmed still present at HEAD**.

### R1 — Single `jwt_secret` keys all five token/hash families (F-A-02) — Severity: MEDIUM-HIGH (defense-in-depth gap; not an exploitable bug by itself)

`security.py` derives, from the one `settings.jwt_secret`:

| Family | Derivation | Evidence |
| --- | --- | --- |
| Access/refresh-token signing | HS256 JWT signing key | `security.py:119,130` |
| Refresh-successor encryption | Fernet key = SHA-256 of `jwt_secret` | `security.py:41` |
| Receipt codes | HMAC-SHA-256 over submission material | `security.py:147` |
| Flag-code hashes | HMAC-SHA-256 of CTF flags | `security.py:155` |
| IP hashes | truncated HMAC of client IPs | `security.py:161` |

Additionally the execution plane reuses the same secret for receipt HMACs (`execution/control.py:54` — `sha256("bh-execution-receipts-v1:" + jwt_secret)`) and session-lease JWTs (`execution/practice.py:293,300`). No per-purpose key separation and no re-key path exists (no rotation code anywhere in `app/`). Practical impact: compromise of the single secret compromises all families simultaneously, and a leaked receipt-code HMAC capability is the same secret that forges admin tokens. TODO.md §3 lists this as F-A-02 still present — **verified**.

### R2 — Refresh endpoint: no rate limit, no row lock, no audit row on reuse-revocation (F-A-12) — Severity: MEDIUM

`POST /v1/auth/refresh` (`auth.py:300-435`) was read in full this round:

- **No `rate_limit` call**: the endpoint path never calls `deps.rate_limit` (verified: `rate_limit` appears in `auth.py` only at lines 81, 82, 257, 493 — login, registration, step-up — never in the refresh handler). A stolen refresh cookie can be hammered without any throttle.
- **No row lock on the token family**: the initial token row read is a plain `SELECT ... WHERE token_hash = :th` (`auth.py:319-326`); the rotation path updates without `FOR UPDATE`. Two concurrent refreshes with the same token both read `status='active'`, both can rotate — the 10 s grace window returns the same successor for the *rotated* case, but the normal-rotation race relies on the insert/update sequence rather than a lock. (The grace design means the common double-tab case converges; the gap is about hard guarantees, not observed breakage.)
- **Reuse-revocation writes no audit row**: the theft response (`auth.py:364-382`) updates `app.refresh_tokens` and `app.sessions` and commits, but there is no `audit_write` call — a session-killing security event leaves no audit trace, unlike login eviction which is audited (`auth.py:178+`).

TODO.md §3 lists F-A-12 still present — **verified on all three sub-points**.

### R3 — Rules-accept version is client-supplied and unclamped (F-A-14) — Severity: LOW-MEDIUM

`POST /v1/me/acceptances` (`auth.py:648-688`) resolves the tenant's active event but then does `version = body.version or int(ev[1])` (`auth.py:665`) and inserts whatever integer the client supplied into `app.acceptances` (`auth.py:668-669`). A participant can record an acceptance for an arbitrary version — older, or one that never existed. The blocking gate in `deps.require_rules_accepted` (`deps.py:158-181`) compares against the event's real `rules_version`, so the practical effect is either a still-blocked participant (no harm) or, in a contrived case, satisfying the gate against a stale version the event no longer uses. The fix (clamp to `ev[1]`, ignore the body) is one line. TODO.md §3 lists F-A-14 still present — **verified**.

### R4 — Access token persisted in localStorage (audit round-1 Bug 2) — Severity: MEDIUM (XSS-readable token persistence; contradicts the documented storage model)

Current state re-verified in `frontend/src/lib/api.ts`:

- `writeAuthBroadcast` writes the rotated access token to `localStorage['auth:broadcast']` on **every successful refresh**: `window.localStorage.setItem(AUTH_BROADCAST_KEY, JSON.stringify(message))` at `api.ts:90`, called from `performRefresh` with `writeAuthBroadcast({ t: Date.now(), access_token: data.access_token })` at `api.ts:158`.
- The token therefore persists on disk (survives browser restart, readable by any script with localStorage access, unlike the memory-only module variable at `api.ts:53,63-69`).
- **No cleanup exists**: there is no `removeItem(AUTH_BROADCAST_KEY)` anywhere in `api.ts` or `auth.tsx` (verified by grep — `removeItem` only appears in `PreFlightCheck.tsx` for an unrelated probe key). Other tabs adopt the token via the `storage` event (`auth.tsx:94-125`) but never delete the key afterwards, so the last-written token stays in localStorage indefinitely.
- This directly contradicts `docs/SECURITY_ARCHITECTURE.md` §1 ("the SPA keeps the access token in a module variable (memory only); no localStorage"). The doc is factually wrong about the shipped product — TODO §1 Bug 2 remains open, **verified present with no partial mitigation**.

Recommended fix per TODO: BroadcastChannel (or a tokenless signal + per-tab refresh via the shared HttpOnly cookie); if localStorage stays as fallback, delete the key immediately after adoption.

### R5 — Argon2 semaphore comment vs reality (audit round-1 Bug 3) — Severity: LOW (the vulnerability is the false comment, not a missing control at current scale)

`security.py:29-36` claims: "REM-072: Argon2 resource bounds come from settings … (a bounded semaphore in the auth routers limits concurrent verification CPU/memory)". Verified:

- **No semaphore exists**: grep for `Semaphore|semaphore` across `backend/app/` returns only that comment (`security.py:31`) — zero implementations.
- `max_concurrent_requests_per_user` (`config.py:74`, default 20) is declared and **never enforced** — no middleware or dependency reads it (grep across `app/` and routers: no consumer).
- Actual Argon2 parameters are configurable (`argon2_time_cost=3, memory_cost=65536, parallelism=2`, `config.py:59-61` — 64 MiB per verification).

Concurrent login/step-up attempts each burn 64 MiB of Argon2 memory with no process bound; at D1 single-replica scale with the 20/min-per-IP login limit this is a contained risk, but the comment asserts a control that does not exist, which is exactly the kind of false safety statement the audit should retire (fix comment or implement a `threading.BoundedSemaphore` around `_ph.verify`). Note the doc-side sibling: `SECURITY_ARCHITECTURE.md` §1 still quotes the old Argon2 numbers (time_cost=2 / 19456 KiB / parallelism=1) that match neither `config.py` defaults nor the operator story — TODO §1 Bug 9, still unfixed.

### R6 — Streaming request-size cap: the claimed authoritative guard does not exist (review finding 1) — Severity: MEDIUM

`main.py:181-188` comments: "Content-Length is client-controlled and only a hint; we still enforce it early to shed obvious abuse, but the streaming read below is the authoritative guard (REM-024)." Verified:

- The middleware checks only the `Content-Length` **header** against route-aware limits (`main.py:172-188`).
- There is no streaming byte-counter anywhere: the request body is never read by the middleware, and no `request.stream()` wrapper exists in the file (full read of `main.py` — the only body-related code is the header check).
- A request without `Content-Length` (chunked transfer encoding) skips the cap entirely at the middleware layer.

Where this bites: `routers/admin.py::upload_files` reads the whole upload into memory before checking size — `content = await file.read()` at `admin.py:1511`, **then** `if len(content) > 512 * 1024` at `admin.py:1512-1513`. A step-up-authorized organizer endpoint (or an attacker with a hijacked organizer session) can stream an arbitrarily large multipart body into process memory before the 512 KiB check fires. The route is step-up-gated (`admin.py:1508`), which bounds who can reach it but does not bound the body size. TODO §1 "Streaming request-size cap (review finding 1)" — **verified present**, including the read-before-size-check on the admin upload.

## 3. Things checked and found NOT open (to avoid re-auditing)

- **GT reads from participant paths**: no `gt_session`/`gt_engine` import exists in any participant-facing router (grep across `routers/`: `gt_session` appears only in `admin.py` GT-authoring handlers, behind `step_up_verified`). SQL-role isolation remains regression-tested.
- **Workspace lease/WSS token-in-query**: present as documented (`routers/workspace.py` websocket route takes `token: str = Query(...)`), with the accepted-risk write-up in `SECURITY_ARCHITECTURE.md` §6 (120 s TTL, re-verified against the DB at connect, notification frames only). No change since the doc; treated as a documented accepted risk, not a new finding.
- **Production config fail-closed**: `validate_production_config` covers dev secrets, dev DB URLs, empty CORS, d0-local profile, TTL ceiling, and REM-002 acknowledgment — verified at `config.py:226-250`.
- **Unknown-account timing**: dummy-hash Argon2 verification keeps unknown emails on the same verify path (`security.py:52-65`); no enumeration via timing on the login path.

## 4. Residual risk table (summary)

| ID | Finding | Severity | Status |
| --- | --- | --- | --- |
| R1 | All token/hash families derive from one `jwt_secret`; no re-key (F-A-02) | MEDIUM-HIGH | Confirmed |
| R2 | Refresh: no rate limit, no family row lock, reuse-revocation unaudited (F-A-12) | MEDIUM | Confirmed |
| R4 | Rotated access token persisted in localStorage, never cleaned (round-1 Bug 2) | MEDIUM | Confirmed; contradicts SECURITY_ARCHITECTURE §1 |
| R6 | No streaming request-size cap; admin upload reads before size check (review finding 1) | MEDIUM | Confirmed |
| R3 | Rules-accept version unclamped (F-A-14) | LOW-MEDIUM | Confirmed |
| R5 | Argon2 semaphore comment is false; `max_concurrent_requests_per_user` unenforced (Bug 3) | LOW | Confirmed (comment rot + unenforced config) |
| Bug 8 | `/health?detail=full` gets public cache header | LOW | Confirmed (TODO §1) |
| Bug 9 | SECURITY_ARCHITECTURE §1 Argon2 numbers stale | DOC | Confirmed (TODO §1) |

None of these is a remotely exploitable pre-auth critical: R1-R3 are hardening/correctness residuals on top of an auth model that is otherwise implemented as documented; R4 and R6 are the two that a security reviewer would call real findings (token persistence beyond its stated lifetime; unbounded body read into process memory). The honest list in `SECURITY_ARCHITECTURE.md` §11 (no MFA, no edge WAF, no external pentest, no audit checkpoint export, no cross-replica limits, no supply-chain scanning) remains accurate as written and is not re-litigated here.
