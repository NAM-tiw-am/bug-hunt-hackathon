# Chunk C3: Domain + middleware + serializers review (papyrus-reference)

Reviewed on Node v24.22.3, app probed live on 127.0.0.1:4399 with PAPYRUS_DB=:memory:.
Scope: domain/*.js, http/middleware/*.js, http/serializers/*.js, cross-checked against routes, services, db/queries, config, server.js. All probe processes killed; no tracked file modified.

## Chunk C3: Domain + middleware + serializers review

### Verified-clean areas

- **domain/auth.js**  -  scrypt N=16384/r=8/p=1 (maxmem 64MB), fresh 16-byte `crypto.randomBytes` salt per account, 32-byte key; stored format `scrypt$salt$digest` validated (3 parts, exact salt/key lengths) before use; `timingSafeEqual` after length check. No crypto misuse. `verifyPassword` safely returns false for null/short hashes.
- **Session tokens**  -  `createSession` uses 24 bytes of `crypto.randomBytes` hex (192 bits, probe: 48 hex chars); sessions table `id TEXT PRIMARY KEY`; expiry stored as ISO-8601 UTC and compared with `new Date(...).getTime() <= Date.now()` (probe: expired rejected, `expires_at == now` rejected at the `<=` boundary, quoted sid does not match). No timezone/unit bug (everything UTC ms).
- **Cookie flags**  -  raw header captured: `papyrus_sid=...; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800`. Meets the README promise of Max-Age >= 604800; HttpOnly as API.md promises. No `Secure` flag, but docs only promise HttpOnly and the app is a local plain-HTTP service (classified intentional). Logout deletes the server row (probe: /api/auth/me 401 after logout).
- **domain/pagination.js clamp edges** (probed): limit `0, -5, abc, 0x10` -> default 25; `25.9` -> 25; `10abc` -> 10 (parseInt prefix tolerance, harmless); `101/99999` -> clamp 100; page `0, -3, abc` -> offset 0; never negative.
- **Sort whitelist**  -  `resolveSort` maps only `title|subject|created_at` to fixed `n.*` columns; unknown/case-variant keys silently fall back to `created_at desc`; `order` coerced to asc/desc. Both /api/notes and /api/search interpolate only whitelisted SQL. No bypass.
- **LIKE escaping** (probed): search SQL carries `ESCAPE '\'`; `%`, `_`, `\` all matched literally (`q=a_c`, `q=100%`, `q=back\`). `q` shorter than 2 chars -> 400 envelope. Correct.
- **rate-limit.js** (probed): exactly 40 attempts pass per 60s window per client IP (shared across register+login as CONFIG.md says), 41st gets 429 + `Retry-After: 60` + `X-RateLimit-Remaining: 0`; other endpoints unaffected; timer unref'd, buckets periodically cleared (bounded growth); all-sync single-threaded handlers -> no check-then-act race; no trust-proxy spoofing (req.ip is the socket address).
- **error-handler.js leak discipline**  -  5xx detail is the fixed string "Something went wrong on our side."; driver message only reaches the server log (probed). Status clamped to 400-599. Body-parser failures produce stable envelope: malformed JSON -> 400 `request_invalid`, 70KB body -> 413 `request_invalid`.
- **Identity**  -  author always from `req.user.id` (session); `sanitizeNoteInput` + `trustedAuthorId` reject non-positive-integer author ids; PUT/DELETE of a foreign note is indistinguishable from unknown (404 `note_not_found`, probed). No body/header influence on identity found.
- **Serializers**  -  no `password_hash`, `is_admin`, or email leaks in notes/comments/auth payloads (probed JSON); `subject_label` derived, never stored; timestamps ISO UTC with Z; `updated_at`/`comment_count` cleanly omitted when absent (undefined dropped by JSON); author fields `author_id`/`author_name` snake_case per API.md.
- **Wrong content-type**  -  POST with `text/plain` yields `req.body = {}` -> clean 400 (probed), not a crash.
- **Ownership/middleware ordering**  -  `/mine` route defined before `/:id`; requireAuth 401 vs requireAdmin 403 traced; anonymous admin probe -> 403 (see C3-5 doc conflict).
- **Rate limiter applied** to exactly register+login (routes/auth.js), matching docs.

### Findings

**C3-1 | http/routes/notes.js:16-29 (with domain/pagination.js:29-33, services/notes.js:34-41, db/queries/notes.js:13-23) | High | confirmed | actual-bug**
- Issue: the `page` query parameter is accepted and `clampOffset(req.query.page, limit)` is computed and echoed in `page.offset`, but no OFFSET ever reaches the SQL  -  `listNotes`/`db.listNotes` take only `{subject, sort, order, limit}`.
- Why it matters: browsing beyond the first 25 notes is impossible; pages 2, 3, ... return the identical first page while claiming a different offset. docs/API.md documents `page` as a query parameter and CONFIG.md documents offset semantics; `clampOffset` exists solely for this call site.
- Evidence: created 30 notes; `GET /api/notes?limit=25&page=1` -> 25 rows first "Note 30" last "Note 6", `page.offset` 0; `page=2` -> identical rows, `page.offset` 25; `page=3` -> still 25 rows, `page.offset` 50.
- Suggested fix: thread the offset into the query (`LIMIT ? OFFSET ?`) and pass `clampOffset(req.query.page, limit)` through services/db, or remove the `page` param, `clampOffset`, and the `offset` echo together.

**C3-2 | http/middleware/session.js:11-25 (parseCookies), consumed at :27-39 | Medium | confirmed | actual-bug**
- Issue: `parseCookies` calls `decodeURIComponent(value)` on every cookie value without catching `URIError`, so one malformed percent-escape in any cookie makes `sessionMiddleware` throw.
- Why it matters: a crafted/stale cookie header (`papyrus_sid=%`, or even an unrelated `other=%zz`) turns every `/api` request into a 500 `internal_error` until the cookie is removed  -  self-DoS plus error-log noise; Express static routes still work, masking the cause.
- Evidence: `curl -H "Cookie: papyrus_sid=%" http://.../api/notes` -> 500 `{"error":"internal_error",...}`; `Cookie: other=%zz` on `/api/health` -> 500.
- Suggested fix: wrap the decode in try/catch and fall back to the raw value (or skip malformed pairs).

**C3-3 | http/middleware/error-handler.js:9 | Medium | confirmed | actual-bug**
- Issue: `err.code || "internal_error"` trusts any `code` property, and node:sqlite driver errors carry `code = "ERR_SQLITE_ERROR"`, which is emitted in the response `error` field.
- Why it matters: the documented contract is stable catalog codes; a 5xx that leaks a driver-derived code is a (small) leak-discipline violation and can fingerprint the storage engine. `detail` stays generic, so severity is contained.
- Evidence: `POST /api/tags/1/notes {"note_id":99999}` -> `500 {"error":"ERR_SQLITE_ERROR","detail":"Something went wrong on our side.","request_id":null}`.
- Suggested fix: only honor `err.code` when the error carries an app-set `status` (i.e. came from `httpError`); otherwise emit `internal_error`.

**C3-4 | http/routes/tags.js:28-41 + db/queries/tags.js:27-31 (attachTag) | Medium | confirmed | actual-bug**
- Issue: attaching a tag to a nonexistent note is never checked; the `note_tags` INSERT violates the FK (foreign_keys=ON) and surfaces as a 500.
- Why it matters: every sibling flow (comments, bookmarks) answers 404 `note_not_found` for a bad note id; here the client gets an opaque 500 (with C3-3's driver code) and the server logs a driver error. README promises invalid `note_id` answers 400/404 without driver involvement.
- Evidence: probed -> 500, `error: ERR_SQLITE_ERROR` (same command as C3-3).
- Suggested fix: in the route (or `attachTag` caller) do the same `getNote` existence check as bookmarks and throw `httpError(404, "note_not_found", ...)`.

**C3-5 | docs/API.md (admin rows) vs http/middleware/require-auth.js:16-21 | Medium | confirmed | misinterpretation (stale doc; code is intentional)**
- Issue: docs/API.md says the admin endpoints answer "401 without a session, 403 without the admin flag"; the code deliberately returns 403 for both anonymous and non-admin sessions, and README agrees ("everyone else gets 403").
- Why it matters: doc/code conflict; the in-file comment explains 403-everywhere is a deliberate anti-probing choice, so API.md is the wrong side.
- Evidence: anonymous `GET /api/admin/overview` -> 403 `{"error":"forbidden",...}`.
- Suggested fix: correct docs/API.md to "403 for anyone who is not an admin".

**C3-6 | db/migrate.js:69-84 (initSchema) + db/schema.sql:20-33 | High (adjacent to chunk, found while cross-checking callers) | confirmed | actual-bug**
- Issue: the v1->v4 upgrade path can never run. `schema_migrations` is only created by `initSchema`; for a pre-v4 DB `applied.size === 0` matches, and all four migrations are recorded as applied WITHOUT running, while `CREATE TABLE IF NOT EXISTS` in schema.sql silently skips the old `notes` table. The DB keeps no `updated_at` column, and the triggers schema.sql just installed reference it.
- Why it matters: on any pre-v4 database, every note edit breaks (trigger fires -> "no such column: updated_at" -> 500), and the corruption is permanent because the migrations are already marked applied. The header comment promises exactly the opposite behavior.
- Evidence: built a v1-shape DB (users/notes/comments without updated_at), opened via `openDb()`: schema_migrations shows all 4 ids, `PRAGMA table_info(notes)` lacks updated_at, `updateNote` -> `Error: no such column: updated_at`. (`CREATE TRIGGER` does not validate column references in SQLite, so boot "succeeds".)
- Suggested fix: detect a pre-existing DB (e.g. `users` table exists but `schema_migrations` doesn't) and run pending migrations instead of taking the fresh-DB short-circuit; or stamp fresh DBs only when no user tables exist.

**C3-7 | db/schema.sql:24-29 (trigger) + workers/digest.js timing, README:16-17 | Low | likely (proven possible at storage layer; not reproducible over HTTP) | actual-bug edge**
- Issue: `updated_at`/`created_at` both have millisecond precision, so an edit processed in the same wall-clock millisecond as creation yields `updated_at == created_at`, violating the README promise "stamps updated_at strictly after created_at".
- Evidence: direct-SQL probe, 500 immediate INSERT+UPDATE rounds -> 495 produced equality; 15/15 HTTP create+edit rounds were strictly after (round-trip > 1ms), so it is an edge, not a main-path break.
- Suggested fix: guarantee monotonicity (e.g. set `updated_at = MAX(created_at, now)` with sub-ms source, or +1ms floor).

**C3-8 | http/middleware/rate-limit.js:26 + server.js:57-59 + error-handler.js:16 | Low | confirmed | actual-bug (envelope inconsistency)**
- Issue: docs/API.md promises every error is `{error, detail, request_id}`, but the 429 body and the catch-all 404 body omit `request_id`, and `req.id` is never assigned anywhere in the codebase (grep), so `request_id` is always `null` even where present.
- Why it matters: client-side error handling keyed on `request_id` can never work; the documented envelope is not uniformly produced.
- Evidence: probed 429 body lacks `request_id`; `grep -rn "req.id"` matches only error-handler.js.
- Suggested fix: assign a per-request id in server.js and include it in 429/404 bodies, or drop the field from docs until it exists.

### Questions / suspected

- Note `title`/`body` have no length caps anywhere (unlike name 80, comments 2000, tags 40, emails uncapped too)  -  only the 64KB JSON body limit bounds them. Not documented as a promise, so polish-level; confirm whether the asymmetry is intentional (services/notes.js -> sanitizeNoteInput has no max).
- `requireString`/`requireEmail` coerce via `String(...)`: JSON arrays/objects become strings (`["a@b.com"]` -> "a@b.com"; password `{}` -> "[object Object]" passes the 8-char minimum). Consistent between register and login, so no security impact  -  type-confusion polish only.
- Login timing differs for unknown email (no scrypt) vs wrong password (scrypt runs). Since register's 409 `email_taken` is documented, account existence is not secret in this app, so the timing channel adds no new signal  -  informational.
- Expired session rows are never purged (no cleanup job); growth is slow and lookups are PK-indexed, so no functional impact today.

### Not reviewed / assumptions

- public/ SPA, workers/digest scheduling beyond `runOnce`, db/seeds content, test suite internals, dependency/node_modules audit  -  out of this chunk's scope per instructions.
- Absence of the `Secure` cookie flag treated as intentional for the documented local HTTP deployment (docs never promise it).
- Behavior verified on Node v24.22.3 / Express 4.21 / node:sqlite as shipped in this repo; test suite state taken as given (46/46).
