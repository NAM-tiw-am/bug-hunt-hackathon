Status: describes the implementation as of 2026-11-29

# Security Architecture

The audience of this event finds bugs for fun (SEC-01): every participant is treated as a capable adversary of the platform itself. This document describes what is actually implemented in `backend/app/` and `frontend/src/`, what verifies it, and what is honestly NOT covered yet.

## 1. Authentication design

- Passwords: Argon2id via `argon2-cffi` with `time_cost=3, memory_cost=65536 KiB (64 MiB), parallelism=2` (`config.py` defaults, `security.py`, AUTH-07; stronger than the OWASP minimum of 19456 KiB / time cost 2 / parallelism 1). Minimum length 12 enforced on first sign-in and admin password reset. Accounts are created only by admins. If a registered account has no password hash, the password supplied on first sign-in is stored as its initial password; otherwise it is verified normally. Unknown emails receive generic `AUTH_INVALID_CREDENTIALS` (ATH-01, no account enumeration).
- Access tokens: PyJWT HS256 with the algorithm pinned to `settings.jwt_algorithm` in `decode_access_token`, so `alg` confusion and `none` are rejected (AUTH-03). Claims: `iss=bughunt-api` (verified), `aud=bughunt-participant|bughunt-admin` (verified, tried in that fixed order), `sub`, `sid` (session id), `role`, `tv` (token_version), `iat`, `nbf`, `exp`, `jti`. TTL 600 s. HS256 is acceptable for the single-service D1 profile; EdDSA with a key file is the documented production upgrade path (`config.py` comment).
- Token lifecycle vs. server state: every authenticated request re-reads `app.users` + `app.sessions` (`deps.get_principal`), so an admin password reset (`token_version` bump), logout and session revocation revoke access tokens instantly without a denylist (AUTH-01). Account lifecycle status is not stored. Removing a participant's final team membership increments `token_version`, revokes sessions and prevents later sign-in because participants must have a team membership. Public activation and self-service password-reset routes are not registered.
- Key rotation (F-A-02): the keyed families (receipt codes, flag hashes, IP hashes, audit-chain links) derive their key from `security.key_material(version)`. Version 0 is the legacy key (`jwt_secret`) so existing tokens, flags and receipts verify unchanged. To re-key, set `security_key_version` to the new version and list the retired secrets (oldest first) in `jwt_secret_rotated`; `security.flag_code_hash_candidates` then yields the current and retired hashes so old flags still verify. Access-token signing and refresh-token hashing re-key by rotating `JWT_SECRET` (the access-token path is versionless; a full per-family re-key with key IDs in tokens is the tracked remainder).
- Token storage: the SPA keeps the access token in a module variable (memory only, AUTH-02); no localStorage or other persistent storage. Cross-tab coordination (REM-033) uses a tokenless `BroadcastChannel('auth:broadcast')` signal ("rotated" / "revoked"); a receiving tab refreshes its own token from the shared HttpOnly cookie rather than reading a token from storage. The refresh token never touches JavaScript: HttpOnly cookie `bhctf_refresh`, `SameSite=Strict`, `path=/v1/auth/refresh` (scoped so it is not sent with any other request), `Secure` when `ENVIRONMENT=production`, `max_age` = refresh TTL (3 days default).
- Sessions: max 2 live sessions per user (AUTH-10). At login the server takes a per-user row lock (concurrent logins cannot exceed the cap), reclaims zombie sessions whose refresh tokens are all expired/revoked, and if still at the cap evicts the oldest live session (session revoked, token family revoked, `auth.session_evicted` audit entry). Sign-in is never blocked by stale sessions. Session rows carry hashed IPs and a truncated user agent; `GET /v1/me/sessions` lets a user review and revoke their own devices.
- Revocation: admin password reset bumps `users.token_version` and revokes all sessions + refresh families (ATH-03). Removing the final team membership also revokes the participant's sessions; the retained user row preserves foreign-key references for scoring and audit history, but has no participant access.

## 2. Refresh rotation and reuse detection (AUTH-04)

`POST /v1/auth/refresh`:

1. CSRF first: `Origin` must exactly match an allow-listed origin AND the custom `X-BHCTF-Client` header must be present (NET-05; the cookie alone can never trigger a rotation from another site).
2. The presented token is SHA-256 hashed and looked up. `revoked` or expired -> 401.
3. `rotated` token: if reused within `refresh_reuse_grace_s` (10 s), the encrypted successor is decrypted (Fernet, key derived from `JWT_SECRET`) and returned, so parallel tabs racing the same refresh both succeed with the SAME successor. Outside the grace window the whole family and the session are revoked (theft response).
4. Normal rotation: a new token joins the family (`replaces_id`), the old one becomes `rotated` with the successor encrypted at rest, a fresh access token is issued.

Verified by `tests/test_auth.py::test_refresh_rotation_and_reuse_detection`.

## 3. CSRF and CORS

- CORS: exact-origin allow-list from `frontend_origin` (comma-separated), `allow_credentials=True`, explicit method and header lists, no wildcards (NET-05). In dev the SPA is same-origin through the Vite proxy, so cookies are always first-party.
- CSRF: the only cookie-authenticated endpoint is `/v1/auth/refresh`; it enforces the Origin check plus the custom header (`deps.check_csrf`). Bearer-authenticated endpoints are not cookie-form-able, and the custom header requirement also blocks simple-form cross-site calls.
- State-changing endpoints require the `Authorization` header, which a cross-site attacker cannot supply.

## 4. Rate limits (identity-based, NET-01/SEC-07)

In-process sliding window (`deps.rate_limit`): login 20/min per IP and 10/min per email; step-up failures 5 per 300 s per user; submissions 30/min per user; assignments 30/min; file content 120/min; search 30/min. Keys are identity or identity+action wherever authenticated, because the venue shares one public IP (NET-01). Idle keys expire after one hour and the map is capped at 10,000 keys; active keys are never evicted to make room, so new keys are throttled when the cap is full. Honest limits (SEC-07): the bucket is still per-process, resets on restart, and does not coordinate across replicas; a single-replica D1 deployment makes this correct, and a Redis-backed shared limiter is the documented multi-replica fix. `max_concurrent_requests_per_user` in `config.py` is declared but not enforced by any middleware yet. The authoritative anti-abuse controls for scoring are the database-side caps (Section 6), not these buckets.

## 5. Step-up re-authentication (AUTH-09)

Sensitive organizer routes (challenge create/upload/freeze, ground-truth bugs/flags/test-results) depend on `deps.step_up_verified`: the session's `step_up_at` must be within the last 5 minutes, else 403 `ADMIN_STEP_UP_REQUIRED`. `POST /v1/auth/step-up` verifies the password and stamps the session. The SPA surfaces the gate (`StepUp.tsx`) and retries after the organizer confirms. This is password re-entry, NOT MFA: WebAuthn or Cloudflare Access in front of the admin surface is the documented production hardening (ADR-008), and is listed as not covered in Section 10.



### Step-up scope and deliberate asymmetry

The event applies fresh step-up confirmation to high-impact account and scoring operations: staff registration, participant registration, team creation, participant team reassignment/removal, password resets, ground-truth writes and manual score adjustments. These mutations are admin-only where they change account access or team ownership; the backend dependency is authoritative. Routine event configuration revisions, stage lifecycle controls and event-scoped time adjustments remain organizer-authorized and audited, but do not require the additional password prompt. This is an intentional operational trade-off, not a claim that frontend gating is a security boundary.

## 6. Input handling and the verdict-oracle defense

- Body size: the middleware checks `content-length` and counts the actual request stream, returning 413 `PAYLOAD_TOO_LARGE` above 512 KiB (6 MiB on the upload path) before the handler sees the full body. A malformed `content-length` returns the standard 422 envelope.
- Validation: Pydantic models with length/pattern bounds on every field; report category must be in the 12-value taxonomy; the server resolves the challenge from the assignment, so a forged `challenge_id` in the body is ignored (verified in `tests/test_authorization.py::test_forged_challenge_id_is_ignored_by_server`).
- Path traversal (SEC-03): file lookups canonicalize the path with the shared `normalize_virtual_path` helper (`app/paths.py`, posixpath-based so slash-separated virtual keys resolve identically on Windows and Linux) and reject `..`/parent traversal, absolute paths, Windows drive prefixes, NUL and control characters with 400 `PATH_INVALID`; repo file reads first pass the strict REM-024 segment guard (`_safe_repo_path`: no empty/dotdot/backslash segments) and then the same shared canonicalization, so uploads, challenge file reads and repo file reads all resolve one canonical key. Content is served only from `app.challenge_files` rows (never the filesystem), so even a missed normalization cannot escape the database. Verified by `tests/test_virtual_paths.py`, e2e and unit tests.
- Stored content and the §11.3 execution trust boundary: challenge and workspace content is stored as text rows, and the platform API process itself still never executes participant-derived content in-process. v3.6 changes the claim honestly: the execution plane (§11.3) DOES execute participant-derived artifacts  -  but only inside rootless Podman containers on the isolated fallback VM, never in the API/worker process. The container boundary is: `--network=none` (no egress), read-only rootfs, dropped capabilities, `no-new-privileges`, cgroup CPU/memory limits, and digest-pinned images only (an unpinned image reference is refused before dispatch). Official and practice commands run behind the same boundary; the official bundle is never reachable from a practice job (§10.6).
- WSS lease-in-query-param (documented accepted risk): the workspace notification socket authenticates with the lease token as `WS /v1/workspaces/{id}/notify?token=<lease>` because browsers cannot set custom headers on WebSocket upgrades. The token can therefore appear in server access logs and intermediary logs. Accepted because the lease is an HS256 token with a 120 s TTL (renewed after 90 s), is bound to workspace/auth_version/write_epoch, is re-verified against PostgreSQL at connect, and grants only revision-notification frames (never content); mitigations are exact-origin allowlisting on the socket and log hygiene on the API host.
- Verdict oracle (INT-01, the highest-value integrity control): `feedback_mode=hidden` coarsens every participant-visible status to `received` until publication completes; verdicts, matched bug codes and points appear only when the stage is released/final, the `stages.results_published_at` marker is non-null, and the submission's `feedback_released` flag is set by the release worker. Combined with caps (max_span 25, 12/file, 80/round), the 20 s per-file cooldown, and the release-only capped penalty, binary-searching the answer key through feedback is not possible. A live leaderboard mode exists in config and, before publication, stays hidden; after publication it reveals only snapshot ranks, never per-report verdicts.
- Penalties are computed once at release from definitively `rejected_auto` reports (fp_factor 0.25 of the lowest severity, capped at 20% of stage max, INT-11); plausible-but-unmatched reports go to review, never auto-penalized (INT-02).

## 7. IDOR and object access (SEC-02)

- Every participant query filters by `author_id` or `team_id` taken from the token, then again in service queries. `GET /v1/submissions/{id}` returns 404 (not 403) for foreign ids so existence is not disclosed; verified by `test_authorization.py` and the e2e IDOR check.
- Resource ids are UUIDv7, not sequential (`db.uuid7`); sequential ids are never an access control.
- Reviewer endpoints are staff-gated; reviewer decisions claim-lock items to one reviewer for 10 minutes.
- Challenge content requires an assignment row for the caller's team, and 404s are indistinguishable for unknown vs. unassigned challenges.

## 8. Ground-truth isolation (DAT-03/04)

Full detail in `GROUND_TRUTH_ISOLATION.md`. Summary: the answer key lives in schema `gt`, reachable only by the `gt_admin` role; the HTTP application connects exclusively as `app_api`, which PostgreSQL blocks from gt reads and writes; gt writes require step-up and are refused once the challenge version is sealed; flag plaintexts are stored only as HMACs; the organizer answer key file is never ingested into platform storage and the e2e suite asserts `ORGANIZER_ANSWER_KEY.md` is not served.

## 9. Audit chain and logging

- Every state-changing action writes an `audit.entries` row in the SAME transaction as the change (`audit.audit_write`), chained per `event_scope` with SHA-256 (`prev_hash` -> `hash`). `GET /v1/admin/audit/verify` recomputes the chain and reports the first break. Scopes in use: `global` (default), `event:{id}`, `challenge:{id}`, `challenge`, `review`, `scoring`.
- Honest limitation (architecture 9.5): the chain is tamper-EVIDENT against partial tampering, not tamper-PROOF against an attacker who controls the database; D1 mitigation is exporting signed checkpoints to a separate account, which is not implemented yet (see BACKUP_AND_RECOVERY.md).
- Logs: request id, route, level; passwords and tokens are not logged. No invitation or public password-reset tokens are generated or logged. An administrator must hand an initial/reset password to the account holder in person or through an organization-approved authenticated one-to-one channel. Never send it by email or public/team/event chat, and never put it in logs, tickets or repository content.

## 10. Threat model: top risks and mitigations

| Risk (register id) | Scenario | Implemented mitigation | Residual gap |
| --- | --- | --- | --- |
| Verdict oracle (INT-01) | Probe line ranges to read the answer key from feedback | Hidden feedback until release, caps, cooldown, release-only capped penalty | Reviewer notes could leak hints after release; review the release payload before publishing |
| IDOR (SEC-02) | Read another team's report | Token-scoped queries, 404 discipline, UUID ids, automated tests | Double-review flow not wired; reviewer queue shows all teams by design |
| Replay (DAT-02) | Duplicated submissions from retries | `UNIQUE (author_id, idempotency_key)` + canonical payload hash; same-payload replay returns the original receipt even after deadline | None known; covered by tests |
| Account discovery / first claim (ATH-01) | Discover valid emails or claim an account before its intended user | Unknown emails, incorrect passwords and unassigned participants share a generic credential error; staff/participant registration, team creation and password reset are admin-only with step-up; invite/reset token routes and storage are removed | Accepted event-specific residual risk: the first person who knows a registered participant email can claim its initial password because mailbox ownership is not verified. Staff passwords are administrator-assigned. |
| Admin takeover (AUTH-09) | Stolen organizer session | Step-up within 5 min for gt routes, 2-session cap, instant revocation via token_version | No MFA yet; Cloudflare Access + WebAuthn planned for D1 |
| Upload abuse (SEC-03) | Malicious challenge upload | Organizer-only + step-up, 512 KiB cap, path normalization, inert text storage | Multi-file zip ingestion not implemented (one file per request) |
| Report text attacks reviewer (EVA-05) | XSS/HTML in report payload | Participant content stored as JSONB, rendered as plain text by `PlainMarkdown`; no `dangerouslySetInnerHTML` in `frontend/src`; `X-Content-Type-Options: nosniff` on all responses | No strict CSP header yet on the SPA host (add at the edge in D1) |
| WAF vs. attack-like reports (NET-02) | Managed rules 403 SQLi-looking reports | Not deployed yet; edge configuration is a D1 runbook item with a scoped skip for submission paths | Pending D1 edge setup |

## 11. What is NOT covered yet (honest list)

1. MFA for organizer/admin accounts (step-up is password re-entry). Production path documented: Cloudflare Access + WebAuthn (ADR-008).
2. External WAF / rate limiting at the edge, and Cloudflare-specific defenses (NET-02/03/05): the D1 edge is not set up in this repo at all.
3. An external penetration test: no pentest report exists; the readiness checklist item `pen_test` ("Security review completed; high/critical closed") is UNCHECKED in the seed data by design and gates going live.
4. CSP edge hardening for the SPA host: the API itself now sets a restrictive baseline on every response (REM-026: `default-src 'self'` CSP, HSTS, `X-Frame-Options: DENY`, `Permissions-Policy`, nosniff, Referrer-Policy, private Cache-Control); the remaining gap is the Pages/proxy layer in front of the SPA host, which should enforce its own CSP/HSTS at the edge.
5. Audit checkpoint export to an external account (tamper evidence beyond the live database).
6. Cross-replica rate limiting (SEC-07) and enforcement of the declared per-user concurrency cap.
7. Supply-chain scanning (SEC-04): automated vulnerability scanning IS configured in CI: `pip-audit` (the "Dependency vulnerability audit (pip-audit)" step of the `backend-quality` job) audits the Python dependencies, and `npm audit --audit-level=high` (the "Dependency vulnerability audit (npm, high+)" step of the frontend job) audits the SPA dependencies. Dependencies are pinned in `requirements.txt` / lockfiles.

## 12. Secrets handling

- `JWT_SECRET` signs access tokens, derives the Fernet key for successor encryption, and keys the HMAC receipt/flag/ip hashes. It defaults to a dev-only string that `config.py` marks as never-for-production; production must inject it via environment and rejects dev, placeholder, or secrets shorter than 32 bytes at settings load. `tests/conftest.py` sets a test-specific secret.
- Database credentials (`app_api`, `gt_admin`) are dev constants in `scripts/dev_db.sh`; D1 must replace them and keep the two roles distinct. No secrets are embedded in the frontend bundle (verified: the SPA only talks same-origin `/v1`).
- Flag plaintexts exist in exactly two places: `backend/seed.py` (dev seed, HMACs only are persisted) and the organizer-held `challenge-app/ORGANIZER_ANSWER_KEY.md` (never ingested by the platform).

## 13. REM-002: Ground-truth credential boundary (open item)

The GT isolation described in Section 8 is enforced at the SQL role level; this section records the known open item at the process level (REM-002, CRITICAL).

- Current state: a single API process serves both audiences. `main.py` mounts the participant routers together with the review/admin/GT routers, and `db.py` constructs `gt_engine` from `DATABASE_URL_GT` in that same process, so the `gt_admin` credential is process-level state even though every participant query still runs as `app_api`.
- Risk: participant-request-triggered code shares the process with the GT credential. A route bug (code execution in any handler, an import or configuration confusion, a leak of process state) could reach the GT credential directly, bypassing the SQL role separation that otherwise blocks the participant surface. The answer-key trust boundary is therefore the process, not only the SQL role.
- Planned split: a separate evaluator service owns its own GT credential (a read-only GT role for matching, a distinct authoring role for GT writes); the participant API runs as `app_api` only, with `DATABASE_URL_GT` deliberately unset (`gt_credential_required=False` in `config.py`) and startup refusing to boot if an admin/GT route is mounted. Owner decision: complete the split before D1 (see `KNOWN_GAPS_AND_OWNER_DECISIONS.md`).
- Interim controls until the split lands: `config.py` refuses a production boot unless `EVALUATOR_SPLIT=1` explicitly acknowledges the pre-split state; `main.py` logs the REM-002 warning on every production boot; SQL role isolation is regression-tested by `backend/tests/test_gt_isolation.py`; GT writes stay behind step-up re-authentication (Section 5) and are refused after a challenge version is sealed.
- Going-live enforcement (audit Bug 1): the seeded readiness checklist contains a `gt_process_split` item (`backend/seed.py`, owner: application lead). The `ready` transition blocks while any readiness item is unchecked (`backend/app/routers/admin.py`), so the event cannot go live without the operator explicitly certifying that the participant API deployment runs without the GT credential and boots without the `EVALUATOR_SPLIT` acknowledgment. The item records the certification; the process split itself remains REM-002 open work.
- Minimum client version (REM-052/075): enforced by per-request middleware in `main.py` on the `/v1` surface when `minimum_client_version` is set (default empty, gate off) - requests whose `X-Client-Version` header is below the minimum, or that omit the header entirely (the stale cached SPA this control exists for), are rejected with 426 `CLIENT_VERSION_UNSUPPORTED` before routing. The platform SPA sends its build version on every `/v1` request (`frontend/src/lib/api.ts`), and the header is in the CORS allow-list.
