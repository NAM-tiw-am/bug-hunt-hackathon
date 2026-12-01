# Auth and Permissions Model — Verified from Code

Audit date: 2026-12-01. Everything below is verified against `backend/app/security.py`, `backend/app/deps.py`, `backend/app/routers/auth.py`, `backend/app/config.py`, `backend/app/db.py`, `backend/app/tenancy.py` and the routers. Line numbers are at HEAD (`d81d725`).

## 1. Roles

Four roles in the schema, enforced by the dependency helpers:

| Role | Checker | Used for |
| --- | --- | --- |
| participant | `require_role("participant")` (`deps.py:120-126`) | game routes |
| reviewer | `require_staff()` accepts reviewer/organizer/admin (`deps.py:129-135`) | review queue |
| organizer | `require_organizer` = organizer+admin (`deps.py:144-147`) | event ops |
| admin | `require_admin` (`deps.py:138-141`) + `admin_step_up_verified` (`admin.py:953-957`) | staff registration, roster mutations, manual adjustments, flags, penalties |

## 2. Access tokens (JWT family)

- HS256, algorithm pinned (`config.py:46`, decode in `security.py:123-138` rejects any other alg). Claims: `iss=bughunt-api`, `aud` = `bughunt-participant` for participants / `bughunt-admin` for staff (`security.py:107`), `sub` (user), `sid` (session), `role`, `tv` (token_version), `iat/nbf/exp` (10-minute TTL default, `config.py:47`), `jti`.
- **Single signing secret**: the JWT, the refresh-successor Fernet key, receipt codes, flag code hashes and IP hashes are ALL derived from `settings.jwt_secret` (`security.py:41, 119, 147, 155, 161`). Compromise of one value compromises all five families; there is no per-purpose key separation and no re-key path. **F-A-02 verified still present.**
- Production fail-closed: token issuance refuses the dev default secret in production (`security.py:101-102`); startup refuses dev secrets/DB URLs/empty CORS entirely (`config.py:225-257`).
- Every request re-validates the token against server state (`deps.get_principal`, `deps.py:87-117`): session must exist, `sessions.revoked_at IS NULL`, and the claim `tv` must equal the user's current `token_version` (password reset / disqualification bump it). Identity is never taken from the body.

## 3. Refresh token family and rotation

- Opaque 48-byte tokens (`security.py:78-80`), stored hashed (`token_hash`, `security.py:74-75`); cookie is HttpOnly, SameSite=Strict, `Path=/v1/auth/refresh` only (`auth.py:43-54`), Secure in production.
- Rotation writes a successor row and stores the successor **encrypted** (Fernet derived from jwt_secret, `security.py:82-90`) on the rotated row (`auth.py:402-423`).
- Reuse handling (`auth.py:349-389`): a rotated token presented again within the 10 s grace window returns the successor (`config.py:49`); outside the grace window the entire family for that (session, user) pair is revoked plus the session row (`auth.py:375-389`). REM-078: the token row's (user, session) pair is verified against the session's owner before any rotation (`auth.py:332-345`).
- Session cap: `max_sessions_per_user=2` with zombie reclaim + oldest-eviction under a user-row lock (`auth.py:141-186`).

**F-A-12 verified still present** (residuals): `POST /v1/auth/refresh` has no rate limit and takes no row lock on the token family (`auth.py:300-435`; `rate_limit` is called at `auth.py:81, 82, 257, 493` only); the reuse-revocation path writes no audit row; concurrent refreshes from two tabs can race the rotation read.

**F-A-11 verified still present**: the grace-window re-select reads only `id, role, token_version` (`auth.py:356-371`) with no user-state gate (the `status` column was removed by migration 0007; `sessions.revoked_at` is not re-read on this branch — a revoked session can still mint one final access token inside the grace window, which `get_principal` then rejects on use).

## 4. Step-up (AUTH-09)

- Server-side: the proof time is stored on the session row (`sessions.step_up_at`) by `POST /v1/auth/step-up` (`auth.py:475-517`) and re-verified on EVERY gated route within `STEP_UP_WINDOW_S = 300` (`deps.py:191-216`). It is session-bound and cannot be replayed from another session; the client-visible `valid_until` is advisory only.
- Limits: step-up failures rate-limited 5/300 s (`auth.py:493`); password re-entry is explicitly documented as NOT MFA (REM-003 / ADR-008 waivers at `auth.py:67-79`, `auth.py:477-485`).
- Gated surface (verified): event status/config, stage control/release, job requeue, teams/participants roster mutations, password reset, challenge create/upload/freeze/publish, ALL ground-truth writes, test results, rescore, time adjustments, readiness toggles, dispute resolve, execution official-run signature; plus `admin_step_up_verified` for teams/adjustments/ops flags/integrity scan/penalties.
- Two-person rule for irreversible transitions is documented-deferred to v1 (REM-005/REM-048 comments at `admin.py:273-275`, `admin.py:795-797`, `admin.py:2810-2812`) — step-up + audited reason is the current control.

## 5. Password hashing

Argon2id with configurable bounds (`config.py:54-61`: time_cost 3, memory 64 MiB, parallelism 2 — OWASP ASVS L2) applied in `security.py:32-36`; a fixed dummy hash keeps unknown-account failures on the same verification path (`security.py:48-65`). Residuals: the comment at `security.py:29-31` claims "a bounded semaphore in the auth routers limits concurrent verification" — **no such semaphore exists** and `max_concurrent_requests_per_user` (`config.py:74`) is declared but unenforced (TODO Bug 3, verified still present). Argon2 verification concurrency is therefore bounded only by process-level rate limits.

## 6. Tenant scoping (REM-001)

- `Principal.tenant_id` is server-derived from the users row (`deps.py:82`), never from the body; `require_tenant` fails closed on a missing tenant (`tenancy.py:36-46`).
- Every object lookup goes through `tenancy.require_*_in_tenant` (`tenancy.py:49-188`), which adds a tenant predicate and returns a non-enumerating 404 for missing/foreign rows; ad-hoc queries use `tenant_filter_clause` (`tenancy.py:191-201`) with a match-nothing sentinel when the tenant is absent.
- Verified adoption across routers: auth `/me` and acceptances (`auth.py:529-567`), admin (events/stages/teams/challenges/submissions/disputes — e.g. `admin.py:279`, `:405`, `:569`, `:801`, `:969`, `:1521`, `:1774`, `:2178`, `:2814`), review queue (`review.py:59-61`), leaderboard (`leaderboard.py:54`), levels (`levels.py:65-88` plus re-verification at `:697-698`, `:923-925`), workspace (`workspace.py:63-104`), execution signature (`execution.py:216-224`), malpractice (`admin_malpractice.py:81-98`).
- Deliberate exception: `/v1/public/*` and the health surfaces are tenant-blind (latest live/ready event across all tenants, `public.py:18-27`). In a real multi-tenant deployment this surfaces another tenant's event name/slug publicly.

## 7. Ground-truth isolation

- Two DB roles: `app_engine` connects as `app_api` (no permission on `gt`), `gt_engine` as `gt_admin` (`db.py:44-50`); the trust boundary is asserted by `tests/test_gt_isolation.py` per the module docstring (`db.py:10-16`).
- GT reads/writes in code: only `evaluator.py` (`:46-58` candidates, `:284-296` flag lookup, `:433-439`, `:662-667`, `:800-817`, `:933-949`), `evaluator_level.py:60-72`, and admin ground-truth routes (`admin.py:1768-1828`, `1850-1863`, `1895-1951`, `1970-2030`) — the latter behind step-up and `_editable_challenge_lock` (status draft/reviewed only, `admin.py:1866-1883`).
- **REM-002 (verified still present, tracked as TODO §2 "Evaluator process split")**: the participant API process holds the GT credential (`database_url_gt`, `config.py:25-37`); the split is not implemented. Mitigations at HEAD: lifespan logs a fail-loud warning in production (`main.py:96-100`); `validate_production_config` requires explicit `EVALUATOR_SPLIT=1` acknowledgment otherwise the process refuses to boot (`config.py:246-256`); `readyz` includes the GT connection (`main.py:349-354`).
- Flag plaintext never rests in the app schema: submissions carry `flag_code` transiently and verification compares HMAC hashes (`evaluator.py:284-296` with `security.flag_code_hash`, `security.py:153-155`). GT flag listing returns metadata only, no hashes (`admin.py:1845-1863`).

## 8. Rate limiting and CSRF

- In-process token bucket keyed by identity/IP with bounded memory and pruning (`deps.py:26-65`), Retry-After surfaced via the error catalog (`errors.py:116-133`). Per-process by design; a multi-worker deployment gets N× the limit (documented at `deps.py:49-56`). Endpoint-level limits: login 20/60 s per IP + 10/60 s per email, register 10/60 s, step-up 5/300 s, plus per-route limits in levels/submissions/challenges/workspace/execution.
- Refresh endpoint: **no rate limit** (F-A-12, above).
- CSRF for the cookie-authenticated refresh: exact-origin check + mandatory `X-BHCTF-Client` header (`deps.py:224-231`); CORS is an exact-origin allow-list with no wildcards (`main.py:115-134`, `config.py:210-211`).

## 9. Residual open items from TODO.md F-A-* verified at HEAD

| Item | TODO claim | Verdict | Evidence |
| --- | --- | --- | --- |
| F-A-02 | All token/hash families derive from `jwt_secret`; no re-key path | **Still present** | `security.py:41, 119, 147, 155, 161`; no rotation code exists |
| F-A-06 (partial) | Audit chain hash is plain unkeyed SHA-256 | **Still present** | `audit.py:69` (`sha256_hex(entry_material)`), verify at `audit.py:145`; advisory lock exists (`audit.py:59`) but the chain is not HMAC-keyed, so a DB-level attacker can rewrite it consistently |
| F-A-11 | Refresh grace re-select omits the user status gate | **Still present as described** | `auth.py:356-371` |
| F-A-12 | No rate limit / row lock on refresh; reuse-revocation writes no audit row | **Still present** | `auth.py:300-435` (no `rate_limit` call in the handler); no `audit_write` on the revoke path |
| F-A-14 | Rules version accepted from the client is unclamped | **Still present** | `auth.py:665` — `version = body.version or int(ev[1])` stored into `app.acceptances` unvalidated |
| Bug 3 (§1) | Promised Argon2 semaphore does not exist; `max_concurrent_requests_per_user` unenforced | **Still present** | `security.py:29-31` comment vs no semaphore; `config.py:74` single occurrence in repo |

## 10. Other verified properties worth keeping

- Non-enumerating 404 discipline: foreign objects look identical to missing ones everywhere `tenancy.require_*` is used; ownership checks after tenant scope (e.g. `submissions.py:494-496`).
- `get_principal` short-circuits expired vs invalid tokens with distinct codes (`deps.py:92-95`) and re-derives role/tenant from the DB row on every request — no stale-role tokens.
- Logout and admin password reset revoke sessions and refresh families synchronously (`auth.py:438-465`, `admin.py:1324-1338`); participant removal revokes tokens only when no membership remains (`admin.py:1267-1285`).
- The minimum-client-version gate (REM-075) fails closed for a missing/old `X-Client-Version` on `/v1/*` (`main.py:149-158`).
