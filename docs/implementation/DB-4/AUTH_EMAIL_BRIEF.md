# DB-4 - Auth/Email Identity Brief (tenant-scoped email uniqueness, pre-decision inventory)

**Document type:** Decision-support brief + complete call-site inventory  
**Status:** Investigation complete; **no code, migration, index, or behavior changed in this pass** - owner decision on identity semantics is still pending (SPEC §5.2 / §10 Q1–Q2). Nothing in this brief activates anything.  
**Branch:** `fix/db-4-event-scoped-state-integrity` (read-only inspection; only this file was written)  
**Author:** W0-G2 (auth-identity mapper sub-agent)  
**Purpose:** Wave 3 can start immediately after the owner decides, using this brief as the map.

---

## 1. Current state (exact facts, cited)

### 1.1 Email column and index (0001_init.sql)

- `app.users` DDL - `backend/migrations/0001_init.sql:83-97`:
  - `email VARCHAR(320) NOT NULL` (line 86) - no case normalization, no functional lower(), no CHECK.
  - `tenant_id UUID NOT NULL` with `FOREIGN KEY(tenant_id) REFERENCES app.tenants (id)` (lines 85, 96) - so **NULL tenant_id is structurally impossible** today.
- Unique index - `backend/migrations/0001_init.sql:519`:
  ```sql
  CREATE UNIQUE INDEX IF NOT EXISTS ix_app_users_email ON app.users (email);
  ```
  **Name:** `ix_app_users_email`. **Columns:** bare `(email)` - raw string, NOT `lower(email)`, NOT tenant-composite. It is a plain B-tree unique index (not a constraint), unique across ALL tenants.
- Adjacent non-unique indexes: `ix_app_users_role ON app.users (role)` (:520), `ix_app_users_tenant_id ON app.users (tenant_id)` (:521).
- `app.tenants` - `backend/migrations/0001_init.sql:53-60`: `id UUID PK`, `name VARCHAR(120)`, `slug VARCHAR(80) NOT NULL`, `UNIQUE (slug)` (line 59). **`slug` is the only stable, unique, human-enterable tenant identifier that exists in the schema.**

### 1.2 Normalization rules as actually applied

| Writer | Normalization | Cite |
|---|---|---|
| Login (read) | `lower(email) = :e`, bind `body.email.lower()` | `backend/app/routers/auth.py:88-90` |
| Staff registration (`/auth/register`) | writes `body.email.lower()` | `backend/app/routers/auth.py:272` |
| Participant creation (`/admin/events/{id}/participants`) | writes `body.email.lower()` | `backend/app/routers/admin.py:1214` |
| Login rate-limit key | `login-u:{email.lower()}` - **global, not tenant-scoped** | `backend/app/routers/auth.py:82` |
| Seed | writes literals verbatim (all lowercase by convention, no `.lower()` call) | `backend/seed.py:723-744, 949-963` |
| Frontend | `email.trim()` only (no case fold) on both participant and admin login | `frontend/src/pages/Login.tsx:29`, `frontend/src/pages/admin/AdminLogin.tsx:22` |

**Net contract today:** de-facto lowercase-on-write + case-insensitive-on-read, but the *index* enforces uniqueness on the raw string globally across tenants. Mixed-case duplicates (`Foo@x` vs `foo@x`) are blocked only because every writer lowercases first; nothing in the DB enforces it. `test_auth_http_lifecycle.py:219` even creates `New.{role}.{hex}@Example.com` and logs in case-insensitively.

### 1.3 Login flow (quoted)

`POST /v1/auth/login` - `backend/app/routers/auth.py:65-239`. The user-by-email SELECT, verbatim (`auth.py:84-94`):

```sql
SELECT id, email, name, role, password_hash, token_version
FROM app.users WHERE lower(email) = :e FOR UPDATE
```
bound as `{"e": body.email.lower()}` (`auth.py:90`), fetched with `.mappings().first()` - **no LIMIT in SQL, no tenant predicate; `.first()` silently discards extra rows**. In 3 lines:

1. Rate-limit `login:{ip}` (20/min) and `login-u:{email.lower()}` (10/min) - `auth.py:81-82`.
2. Global `lower(email)` SELECT `FOR UPDATE`; unknown email runs the same Argon2 dummy path and raises the same `AUTH_INVALID_CREDENTIALS` (`auth.py:84-102`); participant must already be on a team (`auth.py:103-110`); passwordless **participant** claims a first password inline (`auth.py:118-137`), passwordless staff gets the generic 401.
3. Re-lock the user row (`SELECT id ... FOR UPDATE`, `auth.py:151`), reclaim zombie sessions + evict oldest at the cap (`auth.py:152-186`), insert `app.sessions` + initial `app.refresh_tokens` row (`auth.py:188-218`), audit `auth.login`, issue access token + set `bhctf_refresh` cookie (`auth.py:228-239`).

Other auth flows relevant to email identity:

- **Refresh rotation** resolves by refresh-token hash → `(session_id, user_id)` pair, never by email - `auth.py:316-329`, reuse-revocation `auth.py:336-423`, rotation `auth.py:425-469`. Tenant-agnostic; unaffected by email scoping.
- **Step-up** (`auth.py:509-528`) and `/me` (`auth.py:557-604`) resolve by user id / `p.tenant_id` - unaffected.
- **Admin password reset** `POST /admin/users/{user_id}/password-reset` - `admin.py:1399-1448`; SELECT is already `WHERE id = :u AND tenant_id = :t FOR UPDATE` (`admin.py:1414`) - already tenant-filtered, by UUID not email.

### 1.4 Staff/roster creation & admin lookups (admin.py; admin_levels.py untouched by users)

- **Participant registration** `POST /admin/events/{event_id}/participants` - `admin.py:1139-1276`. The existing-account lookup, verbatim (`admin.py:1191-1201`):
  ```sql
  SELECT id, tenant_id, role, password_hash FROM app.users
  WHERE lower(email) = :email FOR UPDATE
  ```
  **not tenant-filtered in SQL**; the Python branch afterwards *checks* `existing["tenant_id"] != event["tenant_id"]` and rejects with `"This email is already registered for a different account role or tenant."` (`admin.py:1221-1225`). This is the code that today *emulates* the global-uniqueness policy - under a tenant-scoped index this SELECT becomes multi-row and `.first()` picks an arbitrary row, making the cross-tenant guard nondeterministic (it would need to become `WHERE lower(email) = :email AND tenant_id = :t FOR UPDATE` plus an explicit "exists-in-other-tenant" sub-check if cross-tenant email reuse is allowed).
- **Staff registration** `/auth/register` - `auth.py:249-297` (in auth.py, not admin.py): inserts into the **caller's** tenant via `require_tenant(s, p.tenant_id)` (`auth.py:262`); `IntegrityError` on `ix_app_users_email` surfaces `"This email is already registered."` (`auth.py:289-290`) - currently a **global** duplicate message.
- **Roster listing** `GET /admin/events/{event_id}/participants` - `admin.py:1451-1539`: `search` → `u.name ILIKE / u.email ILIKE` (`admin.py:1487`), `email` → `lower(u.email) LIKE` (`admin.py:1490-1492`), cursor keyset `(lower(u.email), u.id) > (lower(:cemail), CAST(:cid AS uuid))` (`admin.py:1502`), `ORDER BY lower(u.email), u.id` (`admin.py:1516`). All joins go through `team_members → teams → event_id = :e` with `require_event_in_tenant` at `admin.py:1483` - **already tenant-scoped through the event**; safe under either index policy.
- `admin_levels.py` contains **no** user/email references (verified by grep).

## 2. Complete call-site inventory - user-by-email queries

### 2.1 Production code (`backend/app/`, `backend/seed.py`) - 6 sites

| # | file:line | purpose | SQL shape | tenant-filtered today? | what breaks if same email exists in 2 tenants |
|---|---|---|---|---|---|
| 1 | `backend/app/routers/auth.py:84-94` | login user lookup | `WHERE lower(email) = :e FOR UPDATE` + `.first()` | **No** | **Arbitrary-row authentication**: ambiguous login into whichever tenant's account the planner returns first; first-password claim (`auth.py:118-137`) could then set a password on the OTHER tenant's account - cross-tenant account takeover |
| 2 | `backend/app/routers/admin.py:1191-1201` | participant create: existing-account lookup | `WHERE lower(email) = :email FOR UPDATE` + `.first()` | No (SQL); Python check at `:1221` | Cross-tenant guard (`:1221-1225`) becomes nondeterministic; may reuse another tenant's user_id and attach it to this tenant's team, or spuriously reject |
| 3 | `backend/app/routers/admin.py:1487` | roster `search` filter | `u.name ILIKE :s OR u.email ILIKE :s` | Yes (via event/team join + `:1483`) | Nothing - email is display/filter only |
| 4 | `backend/app/routers/admin.py:1490-1492` | roster `email` filter | `lower(u.email) LIKE :email ESCAPE '\'` | Yes (same join) | Nothing - filter only; would now show 2 rows in 2 tenants, correctly |
| 5 | `backend/app/routers/admin.py:1502` | roster cursor keyset | `(lower(u.email), u.id) > (lower(:cemail), :cid)` | Yes (same join) | Nothing - ordering/pagination only (ties broken by `u.id`) |
| 6 | `backend/app/routers/admin.py:1516` | roster ordering | `ORDER BY lower(u.email), u.id` | Yes (same join) | Nothing - ordering only |
| - | `backend/app/routers/auth.py:82` *(adjacent)* | login rate-limit key `login-u:{email.lower()}` | n/a (limiter key) | **No - global by email** | Cross-tenant DoS: someone in tenant B can burn the 10/min budget for the same email in tenant A |
| - | `backend/app/routers/auth.py:272`, `admin.py:1214` *(adjacent)* | email writes | `INSERT ... :email` pre-lowercased | n/a | If both tenants insert the same lowercased email, only the index policy decides legality |
| - | `backend/seed.py:734, 954` *(adjacent)* | seed user inserts | literal emails, no `.lower()` | Single tenant `'sdc-vitb'` (`seed.py:714-720`) | Seed assumes one tenant; duplicate emails across tenants are impossible in seed data |
| - | `backend/app/routers/auth.py:289-290` *(adjacent)* | register `IntegrityError` handler | n/a | Global | Under tenant-scoped index the same-email-other-tenant insert would SUCCEED - the "already registered" error only fires within-tenant; error semantics change |

Also verified by grep - **no** `X-Tenant` header, no subdomain/tenant middleware, no tenant field anywhere in the request path pre-authentication; `app/artifacts.py:176`'s `user.email=bh-artifact@localhost` is a git CLI config, not a DB lookup.

### 2.2 Tests - per-file user-by-email query counts (single-tenant seed assumptions)

Every test query below assumes email is globally unique in the seeded DB (exact-match or `lower()` match returning `scalar_one()`/`.first()`); under multi-tenant duplicates they would raise `MultipleResultsFound` or pick arbitrary rows.

| file | # sites (lines) |
|---|---|
| `backend/tests/test_results_release.py` | 7 (51, 70, 196, 213, 292, 327, 450) |
| `backend/tests/test_auth_http_lifecycle.py` | 5 (243, 303, 317, 337, 886) - :219-243 is the mixed-case login/case-insensitivity test |
| `backend/tests/test_participant_review_announcements.py` | 5 (60-61 one query, 151, 265, 643) |
| `backend/tests/test_review_followups.py` | 4 (66, 281, 493, 688) |
| `backend/tests/test_participant_public_state.py` | 2 (201, 207) |
| `backend/tests/test_participant_challenges.py` | 2 (208, 272) |
| `backend/tests/test_flow_auto_submit.py` | 2 (141, 191) |
| `backend/tests/test_release_barrier_and_late_mutations.py` | 3 (32, 244, 356) |
| `backend/tests/test_evaluator_handlers.py` | 3 (29, 54, 273) |
| `backend/tests/test_gt_isolation.py` | 2 (69, 80) |
| `backend/tests/test_admin_event_operations.py` | 3 (62, 680, 721) - :680/:721 assert the `lower(email)` login/registration contract |
| `backend/tests/test_role_matrix.py` | 2 (54-55 one query, plus :354 assertion) |
| `backend/tests/test_review_second_review.py` | 2 (34, 253) |
| `backend/tests/test_auth.py` | 2 (49, 122) |
| `backend/tests/test_worker_flow.py` | 1 (23) |
| `backend/tests/test_flow_submissions.py` | 1 (220) |
| `backend/tests/test_admin_levels.py` | 1 (46) |
| `backend/tests/test_admin_challenge_scoring.py` | 1 (506) |
| `backend/tests/test_execution_judging.py` | 1 (388) |
| `backend/tests/test_review_decision_mapping.py` | 1 (165) |
| `backend/tests/test_worker_auto_submit.py` | 1 (23) |
| `backend/tests/test_scoring.py` | 1 (1024) |
| `backend/tests/test_participant_submission_responses.py` | 1 (71) |
| `backend/tests/test_level_artifact_scoring.py` | 1 (159) |
| `backend/tests/test_rules_version_bump.py` | 1 (118) |
| `backend/tests/test_flow_gates.py` | 1 (326) |
| `backend/tests/test_participant_leaderboard_results.py` | 1 (119) |

`backend/scripts/` does not exist in this repo layout (verified) - nothing to inventory there.

## 3. Tenant resolution today - what exists, what's missing

**Exists (post-authentication only):**
- `Principal.tenant_id` is derived **server-side** from the joined `app.users` row: `backend/app/deps.py:190, 205-225` (`get_principal` → `SELECT u.id, u.email, ..., u.tenant_id ... WHERE u.id = :uid`). It is NEVER taken from a request body (REM-001, `deps.py:176-183`).
- `backend/app/tenancy.py` (read in full, 211 lines) funnels event/stage/team/challenge/submission/dispute lookups through `require_*_in_tenant(...)` helpers that append `WHERE tenant_id = :t` and 404 non-enumerating on foreign-tenant rows (`tenancy.py:65-198`); `require_tenant` fail-closes on a null tenant id (`tenancy.py:52-62`); `tenant_filter_clause` provides an ad-hoc predicate with a nil-UUID sentinel that matches nothing (`tenancy.py:201-211`).

**Missing (pre-authentication):** there is **no tenant resolution at login at all**. The login request carries only `{email, password}` - `frontend/src/lib/auth.tsx:217-222` (`api('/v1/auth/login', { body: { email, password } })`), from `frontend/src/pages/Login.tsx:29` and `frontend/src/pages/admin/AdminLogin.tsx:22` (`login(email.trim(), password)`). No `LoginIn.tenant` field (`auth.py:60-62`), no header, no subdomain, no cookie carrying tenant. `settings.cookie_domain` defaults to host-only `""` (`config.py:103`) - a domain-mapping hook exists only as a cookie-scoping setting, not tenant identity.

**Tenant-resolution options available in the current code** (for the owner's §10 Q2):
1. **Tenant slug typed/selected at login** - `app.tenants.slug` is `VARCHAR(80) NOT NULL UNIQUE` (`0001_init.sql:56-59`); the only server-resolvable, non-enumeration-safe identifier already in the schema. (SPEC-recommended.)
2. **Organization code / `name`** - `app.tenants.name VARCHAR(120)` (`:55`) - NOT unique-enforced, human-ambiguous; would need its own uniqueness constraint first.
3. **Mapped domain** - `settings.cookie_domain` / request `Host` header (FastAPI `Request`) - zero code exists for this today; would couple tenants to deployment DNS.
4. **Selected organization (tenant picker after email probe)** - would require an email→tenants listing endpoint, which **enumerates tenants** and violates the non-enumeration principle (`auth.py:99-102` comment) - recommend against.
5. NOT an option per SPEC: raw tenant UUID from the unauthenticated client (`SPEC.md:171`).

## 4. Migration collision preflight (read-only SQL - to run when a DB is available)

**No local disposable DB exists in this workspace** (checked: no postgres reachable at `127.0.0.1:5434`, `pg_isready` exit 1; dev URLs in `config.py:42-53` point at the shared dev instance, not disposable). Per instructions, running the scan is out of scope; the exact SQL to run in Wave 3 preflight:

```sql
-- (a) duplicate lower(email) WITHIN a tenant (direct blockers for (tenant_id, lower(email)) uniqueness)
SELECT tenant_id, lower(email) AS lemail, count(*) AS n,
       array_agg(id::text ORDER BY created_at) AS user_ids
FROM app.users
GROUP BY tenant_id, lower(email)
HAVING count(*) > 1
ORDER BY n DESC, lemail;

-- (b) same lower(email) ACROSS tenants (rows the new policy would allow but login must disambiguate)
SELECT lower(email) AS lemail, count(DISTINCT tenant_id) AS tenant_count, count(*) AS rows,
       array_agg(DISTINCT tenant_id::text) AS tenant_ids,
       array_agg(id::text || '=>' || tenant_id::text) AS user_to_tenant
FROM app.users
GROUP BY lower(email)
HAVING count(DISTINCT tenant_id) > 1
ORDER BY rows DESC;

-- (c) normalization debt: stored case differing from lower(email)
SELECT id, tenant_id, email FROM app.users WHERE email <> lower(email);

-- (d) NULL / dangling tenant references (should be impossible: NOT NULL + FK; verify against live catalog anyway)
SELECT u.id, u.email, u.tenant_id
FROM app.users u LEFT JOIN app.tenants t ON t.id = u.tenant_id
WHERE u.tenant_id IS NULL OR t.id IS NULL;

-- (e) live index shape + row counts (evidence for MIGRATION_RUNBOOK.md)
SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'app' AND tablename = 'users';
SELECT count(*) AS users, count(DISTINCT tenant_id) AS tenants FROM app.users;
SELECT id, slug FROM app.tenants;
```

Per SPEC §5.3: conflicting rows must not be auto-merged or deleted - users are referenced by sessions, submissions, reviews, ledger/audit and team membership (`SPEC.md:175-183`).

## 5. Recommended design per SPEC §5.2 (to implement only after the owner decides)

**Recommended default** (matches `SPEC.md:171`): tenant-local uniqueness `(tenant_id, lower(email))`, introduced **only after** an explicit server-resolved tenant login context exists.

1. **Additive login API** - extend `LoginIn` (`auth.py:60-62`) with an optional `tenant: str | None` (slug). Resolution order in `login()` (`auth.py:83-94`):
   - slug given → validate against `app.tenants.slug` (non-enumerating: unknown slug folds into the same generic `AUTH_INVALID_CREDENTIALS` path);
   - slug omitted → `SELECT ... WHERE lower(email) = :e` **count rows**: 0/1 → current behavior; >1 → generic invalid-credentials error that the frontend translates to "select your organization" (never reveal which tenants hold the email);
   - always `AND tenant_id = :t FOR UPDATE` once resolved. Never accept a tenant UUID from the client.
2. **Rate-limit key** - `auth.py:82` becomes `login-u:{tenant}:{email}` (or keep the global email key deliberately as a hardening choice - record in DECISIONS.md).
3. **Tenant-scoped write-side lookups** - `admin.py:1191-1201` becomes `WHERE lower(email) = :email AND tenant_id = :t FOR UPDATE` plus an explicit separate `EXISTS(... other tenant)` check if cross-tenant reuse is permitted, preserving the current error message at `admin.py:1221-1225`.
4. **Index migration (AFTER the login change is deployed and green)** - new migration: `DROP INDEX ix_app_users_email; CREATE UNIQUE INDEX ix_app_users_email_tenant ON app.users (tenant_id, lower(email));` (exact name/expression per Wave 3 design; preflight §4 must be clean first).
5. **Frontend** - optional tenant-slug field: `frontend/src/lib/auth.tsx:217-231`, `frontend/src/pages/Login.tsx`, `frontend/src/pages/admin/AdminLogin.tsx` (staff same tenant resolution per §10 Q1/Q3 default).
6. **Tests** - add cross-tenant duplicate-email cases; update `test_auth.py`, `test_auth_http_lifecycle.py`, `test_admin_event_operations.py`, `test_admin_managed_accounts.py`, `test_security_dependencies.py` fixtures if login gains a field (kept optional/additive so existing tests stay green).
7. **Deploy order (hard requirement, SPEC §5.2):** duplicate preflight → login tenant resolution live → verify single-tenant logins unchanged → only then enable the tenant-scoped unique index → then (optionally) allow admin participant-creation to create the same email in a second tenant. **Flipping the index before the login change ships is the forbidden ordering.**

**If the owner instead confirms email is globally unique by design** (`SPEC.md:173`): keep `ix_app_users_email` (optionally harden it to `lower(email)`), document the decision in DECISIONS.md, and retire/replace AUD-026 with the owner - no login change needed.

## 6. Owner questions (SPEC §10) with recommended defaults - for DECISIONS.md import

| # | Question (SPEC.md:291-296) | Recommended default | What depends on it |
|---|---|---|---|
| 1 | **Email identity:** globally unique or unique within tenant? | Tenant-local **only if** login gets a safe tenant-discovery mechanism (§5.2); otherwise keep global and document | §5 index migration, §5.1 design, AUD-026 disposition |
| 2 | **Login tenant context:** slug / org code / domain mapping / selected org? | Stable tenant **slug** (`app.tenants.slug`, `0001_init.sql:56-59`); never an unauthenticated raw UUID | `LoginIn`, login SQL, frontend login forms, rate-limit key |
| 3 | **Concurrent event memberships:** multiple live/historical events per participant? | Preserve multiple memberships; make the active event explicit; no arbitrary `LIMIT 1` (already visible at `auth.py:570, 584` today) | DB-4 Problem A event-scoped state (separate workstream item) |
| 4 | **Archit ownership:** migration-0003 three-key uniqueness stays with Archit? | Preserve Archit's ownership; Devansh owns query/service integration and the remainder | Avoid duplicate migration work; SCHEMA_MAP boundary |
| 5 | **Execution-plane semantics:** block worker deletion with live lease/result history? | Retain history with `RESTRICT`/`NO ACTION`; nullable assignments stay nullable | 0019 execution FKs subtask |
| 6 | **Adjacent `challenge_commands.created_by`:** DB-4 or separate? | Track separately unless explicitly approved (avoid scope creep, SPEC §6.4) | DB-4 scope boundary |

Plus the §5.2 sub-questions folded into Q1/Q2: staff logins use the same tenant resolution (recommended yes); existing same-email-across-tenant users (none can exist today under `ix_app_users_email` - preflight (b) should return empty; if non-empty, repair plan per §5.3 without auto-merge).

## 7. The single most dangerous coupling (explicit)

**If someone flipped `ix_app_users_email` to `(tenant_id, lower(email))` without the login change:** the login SELECT at `auth.py:84-94` (`WHERE lower(email) = :e FOR UPDATE`, `.first()`, no LIMIT, no tenant predicate) becomes ambiguous once two tenants hold the same email. It would lock and fetch both rows and authenticate as whichever row the planner returns first - nondeterministically logging a user into **another tenant's account**, and the first-password-claim path (`auth.py:118-137`) would write a password onto that foreign row: **cross-tenant account takeover**, while every test in §2.2 that asserts `scalar_one()`/single-row semantics breaks silently or loudly. Secondary couplings: the global `login-u:{email}` rate limit (cross-tenant lockout DoS) and the `admin.py:1195` existing-account lookup whose Python tenant guard would silently stop discriminating.

---

**Handoff:** Wave 3 should start from §5's ordering, run §4's preflight, and import §6 into DECISIONS.md. No runtime behavior, migration, index, TODO.md, or git state was changed by this brief.

> **Post-Wave-2 note (2026-12-03):** line cites in this brief were collected at base `22dadfe`
> before the Wave-2 edits; the auth.py `/me` region has drifted ~+4 lines (the `/me` membership
> query is now at :567-578 and is D-2-DETERMINISTIC - the "arbitrary LIMIT 1" note for that one
> site no longer applies; the LOGIN query at :84-94 is untouched). The login flow, call sites,
> tenant options, preflight and design are unchanged.
> (Amendment: a disposable local PostgreSQL now exists (Wave-1 provisioning) - the §4 note
> "no local DB exists" predates it; preflight can be exercised locally against seed/dev data,
> though no production-like email corpus exists anywhere in this environment.)
