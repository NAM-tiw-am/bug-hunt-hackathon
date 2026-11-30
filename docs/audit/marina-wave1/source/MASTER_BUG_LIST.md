# Papyrus-reference master bug list  -  Wave 1 (pre-adjudication)

Produced 2026-11-29 from 7 parallel chunk-review subagents (C1-C7), each doing deep line-by-line review with live probes (Node v24.22.3, app booted on ephemeral ports, curl + node:sqlite scripts under /tmp/scratch-C*). Test baseline: `npm test` = 46/46 pass, `npm run smoke` = 1/1. Source reports: C1/C3/C4 saved as files in download/ by their agents; C2/C5/C6/C7 findings merged here verbatim-in-summary. Severity = highest reported across reporters. Classification-lean = original reviewer's lean; final adjudication happens in Wave 3A/3B.

## Backend findings

**M1 | High | confirmed | actual-bug | (C2-1, C3-1, C5-1, C7-1)**
Pagination `?page=` is dead code  -  offset computed and echoed in `page.offset` but never applied in SQL.
Locations: http/routes/notes.js:14-31; services/notes.js:34-41; db/queries/notes.js:12-21; domain/pagination.js:29-33.
Evidence: limit=3, page=1/2/3 all return same ids; grep: no OFFSET anywhere; `clampOffset` result only used for the JSON echo. Docs/API.md documents `page`. Rows beyond first page unreachable (default limit 25, max 100).

**M2 | High | confirmed | actual-bug | (C2-2, C5-2)**
`?sort=title` uses SQLite BINARY collation, no tie-break  -  lowercase titles sort after ALL uppercase titles; breaks README promise "sort=title&order=asc starts with the alphabetically first title".
Location: db/queries/notes.js:19 (ORDER BY n.title via SORT_COLUMNS whitelist).
Evidence: probe  -  note "apple pie" sorts last, after "Why B-trees beat linear scans". Seed titles all capitalized, so tests pass. No secondary sort key on any ordering (listMine, listNotesByTag, listBookmarks).

**M3 | High | confirmed | actual-bug | (C5-3; C1-3, C3-7 agree, C7 could not reproduce)**
Same-millisecond create+edit stamps `updated_at == created_at`, violating README "a fresh edit stamps updated_at strictly after created_at". Both clocks are ms-precision.
Locations: db/schema.sql:38-43 (notes_touch_updated_at trigger); db/queries/notes.js:40-45.
Evidence: keep-alive probe 300 create→edit pairs → 3 collisions (notes 293/341/356, delta 0 ms). Direct-SQL probe 495/500 not strictly after. HTTP round-trips >1 ms mostly safe.

**M4 | Medium | confirmed | actual-bug | (C2-3, C3-4, C5-4, C7-2)**
`POST /api/tags/:tagId/notes` with unknown note_id → FK violation → 500 (siblings comments/bookmarks answer 404). README/API.md promise 400/404 for bad note_id.
Locations: http/routes/tags.js:37-51; db/queries/tags.js:33-38.
Evidence: probe → 500 `{"error":"ERR_SQLITE_ERROR",...}`; log "FOREIGN KEY constraint failed".

**M5 | Medium | confirmed | actual-bug | (C2-4, C3-3, C4-4 part, C5-10, C7-2)**
error-handler.js:9 passes any `err.code` verbatim → 5xx bodies carry driver code `ERR_SQLITE_ERROR` (discloses SQLite backend; contradicts API.md "stable catalog codes" / ARCHITECTURE.md "unknown errors become generic 500").
Location: http/middleware/error-handler.js:8-9.
Evidence: tag-attach probe response above; any constraint error reproduces.

**M6 | Medium | confirmed | actual-bug (upgrade path only) | (C1-1, C3-6)**
initSchema treats empty `schema_migrations` as "fresh" → legacy (pre-v4) DB gets all migrations marked applied WITHOUT running → `notes.updated_at` never added while new triggers reference it → every note INSERT/UPDATE fails at runtime. Contradicts DATA_MODEL.md rule 1 and migrate.js's own comment.
Location: db/migrate.js:69-106 (fresh short-circuit at ~86).
Evidence: probe built v1-shape DB → migrations stamped 001-004, table_info lacks updated_at, UPDATE fails "no such column: updated_at".

**M7 | Medium | confirmed | actual-bug (upgrade path only) | (C1-2)**
Migrations 001-003 create pre-v4 FK shapes (no ON DELETE CASCADE/SET NULL), so upgraded DBs diverge behaviorally from fresh schema.sql DBs (FK errors instead of cascade).
Location: db/migrate.js:9-80 vs db/schema.sql.
Evidence: probe compared migrated vs fresh DDL for bookmarks/notes/comments/note_tags/outbox.

**M8 | Medium | confirmed | actual-bug | (C2-6, C4-1)**
Digest drain not transactional, not idempotent: digest INSERTs + outbox markProcessed are separate autocommits; crash between → next run duplicates every digest row; no uniqueness on (recipient_id, note_title, period_start). DATA_MODEL "one row per (recipient, note) per run" not enforced.
Locations: workers/digest.js:10-39; db/queries/outbox.js:25-30.
Evidence: probe  -  3 pending → runOnce → 3 digests; reset processed_at NULL (crash state) → runOnce → 6 rows.

**M9 | Medium | confirmed | actual-bug (unreachable via API today) | (C2-5, C4-2)**
Comment on note whose author_id is NULL (author deleted; schema documents ON DELETE SET NULL): comment INSERT commits, then insertOutbox throws httpError(500,"outbox_invalid") → client 500 with persisted write; retries duplicate comments. enqueueCommentNotification only skips self-comments, not NULL recipient.
Locations: services/notifications.js:7-12; services/comments.js:15-21.
Evidence: probe  -  orphaned author → 500 outbox_invalid, comment persisted.

**M10 | Medium | confirmed | actual-bug | (C3-2, C4-3, C7-3)**
parseCookies calls decodeURIComponent unguarded; one malformed percent-escape in ANY cookie (`papyrus_sid=%`, `other=%zz`) throws URIError → 500 on every /api request including login  -  unauthenticated full lockout until cookie cleared.
Location: http/middleware/session.js:21.
Evidence: probes with `Cookie: papyrus_sid=%` and `%zz` → 500 internal_error, log "URI malformed".

**M11 | Low-Medium | confirmed | actual-bug | (C4-4)**
SORT_COLUMNS inherits Object.prototype: `?sort=__proto__|constructor|hasOwnProperty` → `ORDER BY [object Object]` → SQLite error → 500 (plus M5 leak). Violates module invariant "unknown sort keys fall back".
Location: domain/pagination.js:12-15 (callers: routes/search.js:32, queries/notes.js).
Evidence: probe `?sort=__proto__` on /api/search and /api/notes → 500 ERR_SQLITE_ERROR.

**M12 | Low | confirmed | actual-bug | (C4-5)**
Login timing oracle: `!user ||` short-circuits before scryptSync → unknown email ~0.9 ms vs known email ~30.9 ms (account-existence signal; register 409 already discloses existence, so limited impact).
Location: services/auth.js:27-30.

**M13 | Medium | confirmed | docs mismatches (code often intentional) | (C3-5, C4-6, C7-4, C7-6, C7-7)**
Doc-vs-code conflicts: (a) API.md admin "401 without a session" vs deliberate 403-for-all-non-admin (require-auth.js:16-21 comment + README agree with code); (b) API.md envelope promises `request_id` but req.id never assigned (always null) and 429/hand-built errors (auth.js:19, profile.js:16, rate-limit.js:26) omit it; (c) DATA_MODEL rule 2 "digest worker skips missing-recipient rows loudly"  -  no such check exists (row currently unrepresentable: NOT NULL + FK); (d) DATA_MODEL rule 1 says migration 004 "backfills updated_at"  -  it only adds the column, no UPDATE backfill (upgraded rows keep NULL); (e) CONFIG.md says env wins but `Math.max(30, intervalSeconds)` silently floors PAPYRUS_DIGEST_S at 30 s (workers/digest.js:50 wiring); (f) C1: env parseInt prefix-parses junk (`PAPYRUS_PORT="8080abc"` → 8080)  -  undocumented silent fallbacks.

**M14 | Low | confirmed | actual-bug | (C1-4)**
config/env.js exports `databaseFile` never consumed; db/client.js:14 re-reads process.env.PAPYRUS_DB with its own inline default  -  duplicated default outside config layer, contradicts CONFIG.md layering.

**M15 | Medium | confirmed | actual-bug | (C5-6)**
Note title/body have NO length validation: empty title/body accepted (201, stored, listed); 60,000-char title accepted (only bound: 64 KiB JSON body limit); comments are capped at 2000, tags at 40.
Location: domain/notes.js:34-41 via services/notes.js.
Evidence: probes  -  empty-title note 201; 60000-char title stored whole.

**M16 | Medium | confirmed | actual-bug | (C5-5)**
Integer parsing lax via Number.parseInt: `"note_id":"1.5"` → comment on note 1 (201); `"7abc"` → note 7; `" 07"` → note 7; `GET /api/notes/1.5` → note 1. README/API.md promise 400 for invalid ids; instead writes get retargeted.
Locations: http/middleware/validate.js:32-38 (requireInt); http/routes/comments.js:27-30.
Evidence: probes above.

**M17 | Low | confirmed | actual-bug | (C5-8)**
requireString stringifies any JSON value: `{"name":{"a":1}}` → tag literally named "[object object]" (201); note title `{"x":1}` → "[object Object]".
Location: http/middleware/validate.js:13-22; domain/notes.js.

**M18 | Medium | confirmed | actual-bug (design gap) | (C5-7)**
Any authenticated user can attach any tag to ANYONE's note (201), and there is NO detach capability anywhere (no route/service/query deletes note_tags rows) → permanent one-way tag pollution of other users' notes; "edit and delete your own notes" doesn't cover it. Attach may be intended like commenting; absence of detach makes the combination a defect.
Location: http/routes/tags.js:37-51 (grep: single write path INSERT, no DELETE).
Evidence: probe  -  user B attached tag to user A's note 13; visible via GET note.

**M19 | Low | confirmed | actual-bug (footgun; per-doc "intentional") | (C5-9)**
Bookmark `action` matched strictly `=== "remove"` while every other enum is trimmed/lowercased: `"remove "` or `"Remove"` flips into an ADD (bookmarked:true)  -  the opposite of user intent.
Location: http/routes/bookmarks.js:27.

**M20 | Low | confirmed | actual-bug | (C1-5, C7-8)**
package.json `tc:l1` globs test/cases/level1/*.test.js which does not exist → `tests 0`, exit 0. A gate that cannot fail.
Location: package.json:13.

**M21 | Low | confirmed | actual-bug | (C2 q, C4 q)**
Hygiene cluster: `rowsForRecipient` (db/queries/outbox.js:32-34) dead code; expired sessions never purged; re-login does not revoke previous session (probed: both valid); SQL written inline in routes/admin.js, routes/search.js, services/notifications.js contradicting ARCHITECTURE.md "prepared statements only in db/queries"; `GET /api/comments/:noteId` for unknown note → 200 [] while `GET /api/tags/:id/notes` 404s unknown tag (asymmetric).

## Frontend findings

**M22 | Critical | confirmed (executed in headless Chrome) | actual-bug | (C6-1)**
Stored XSS against every admin: admin.html:39-48 interpolates digest `note_title` and notices `title` RAW into `overview.innerHTML`; note_title is user-authored note title copied verbatim by workers/digest.js:34. Any user creates note titled `<img src=x onerror=...>`, someone comments on it, admin opens /admin.html → arbitrary JS as admin. app.js:211 escapes the SAME field  -  admin page forgot esc().
Locations: public/admin.html:39-48; workers/digest.js:34.
Evidence: headless Chrome probe with mock /api/admin/overview → window.__xss === 1 executed.

**M23 | High | confirmed (headless Chrome) | actual-bug | (C6-2)**
router.start() renders while refreshSession() is in flight; when session resolves only the header re-renders → gated pages (#/profile, #/bookmarks, #/compose, #/note/:id comment form, #/notes "New note") keep the signed-out render FOREVER on every refresh/deep-link/new-tab. Page contradicts header until manual re-navigation.
Location: public/app.js:259-260 (refreshSession app.js:17-21 only calls renderSessionBox).
Evidence: browser probe with 700 ms-delayed /api/auth/me → stable mismatch, no self-recovery.

**M24 | High | confirmed (trace) | actual-bug | (C6-3)**
Comment form submit ignores response status and textarea has no maxlength: >2000-char comment (server caps 2000) or deleted-note 404 → silent re-render, draft lost, no error shown. Silent data loss on a core flow. Every other form shows errorBox.
Location: public/app.js:103-110.

**M25 | Medium | confirmed (trace) | actual-bug | (C6-4)**
Detail-page button "Toggle bookmark" always sends action:"add" (literal false at app.js:100); server coalesces adds → button can NEVER remove a bookmark. Serializer exposes no `bookmarked` field so toggle is unimplementable  -  removal only possible via Bookmarks page.
Locations: public/app.js:100; services/bookmarks.js:17; http/serializers/note.js:8-26.

**M26 | Medium | confirmed (static) | actual-bug | (C6-5)**
Profile route bypasses api() wrapper with raw fetch + r.json(), never checks status → on 401/500: TypeError reading res.profile.stats → blank page + unhandled rejection.
Location: public/app.js:197-211.

**M27 | Medium | confirmed (probe + trace) | actual-bug | (C6-6)**
Notes list ignores res.status (`(res.body.notes||[])`) → API error renders silently empty grid; api() THROWS on network failure and no route catches → navigate() clears container then rejects → permanent blank page, zero feedback. Same uncaught-throw pattern in search/bookmarks.
Locations: public/app.js:65-77; public/modules/router.js:25,52-54.

**M28 | Medium | confirmed (static) | actual-bug | (C6-7)**
No form disables its submit button in flight: double-click "Post comment" → duplicate comments (no server dedupe), double "Create" → two notes, double sign-in → two sessions.
Location: public/app.js:105-109,120-132,233-256.

**M29 | Low | confirmed sink, not executable in Chrome 158 | actual-bug (latent) | (C6-8)**
router.js:30 interpolates raw location hash into innerHTML  -  SPA's only unescaped sink (`No page for ${path}`); all tested vectors percent-encode < so it does not fire today; violates the codebase's own escape-at-sink rule.
Location: public/modules/router.js:30.

**M30 | Low | likely | actual-bug | (C6-9)**
Concurrent async renders race with no epoch/serialization: two overlapping navigations let the older slower render land last under the newer hash; /search run() same. State/view divergence on slow networks.
Locations: public/modules/router.js:18-32; public/app.js:52-54,150-164.

**M31 | Low | confirmed | actual-bug (cosmetic) | (C6-10)**
util.js short() returns up to max+2 chars and slices by UTF-16 units (can split surrogate pair); no-op on happy path because server excerpt is already ≤140.
Location: public/modules/util.js:30-33.

## Docs & test findings

**M32 | Medium | suspected (mechanism confirmed; 40/40 repeats green) | test flake | (C7-5)**
smoke.test.js:27-28 assert.deepEqual(warmHealth.body, coldHealth.body) includes uptime_s (1-second-granularity) measured ~65-170 ms apart across a scrypt register → second-boundary crossing fails spuriously. Reads as planted-bug false positive for participants.
Location: test/integration/api/smoke.test.js:27-28; http/routes/health.js:15.

**M33 | Medium | confirmed | test-quality | (C7-10)**
Tests in a file share one in-memory DB singleton; several assert exact global counts (12 notes, 3 networks) only true in declaration order → reordering/concurrency breaks unrelated tests silently.
Locations: test/helpers/http.js:7-17; test/integration/api/notes.test.js:8-44.

**M34 | Medium | confirmed | test-gap | (C7-9; also C7 per-finding)**
Zero coverage for: pagination offset (broken, M1), tag-attach unknown note (broken, M4), malformed cookie (broken, M10), rate-limit 429/Retry-After, session expiry, 5xx envelope shape, non-owner DELETE, digest worker failure, LIKE metacharacters through API. Also profile.test.js:14 asserts 0===0 (decorative). Tests are otherwise healthy: real HTTP, no mocks, no tautologies found.

**M35 | Low | confirmed | actual-bug | (C1 q, C1-5 group, C7 q)**
Operator-facing config/ops edges: PAPYRUS_PAGE_LIMIT has no upper clamp (CONFIG.md implies clamp [1,100] for the env var too); digests.recipient_id FK lacks ON DELETE CASCADE unlike every other user-linked table (user deletion would fail  -  latent); no listen() error handler (EADDRINUSE → unhandled crash) and no SIGTERM graceful shutdown in server.js:50-53; no cache-busting on /app.js,/styles.css; dead-but-exported client API (notes.update/remove/mine, comments.edit/remove, tags.*) with no UI and no tests (ARCHITECTURE.md claims modules importable from tests  -  currently unused).

## Open questions (not yet findings)
- ASCII-only LIKE case folding vs docs "case-insensitively" (C2, C4)  -  non-ASCII queries case-sensitive.
- Note title/body vs comments/tags cap asymmetry (C3 q)  -  partially M15.
- Notes-list route creates a second `?limit` clamp path; DATA_MODEL "cross-checked when column set changes" has no automated check (C7 q).
- updated_at strictly-after: C7 could not produce a collision over 120 fast HTTP rounds; C5 produced 3/300 with keep-alive (M3 stands).

## Verified-clean highlights (from all 7 agents)
- Server-side auth: scrypt + per-account salt + timingSafeEqual, 24-byte random session tokens, HttpOnly/SameSite=Lax/Max-Age=604800 cookie, logout deletes server row, expired sessions rejected, 403-for-all-non-admin on /admin (README holds), rate limiter 40/60s per IP correct, generic 401 bad_credentials.
- Ownership/IDOR: author_id always session-derived; PUT/DELETE scoped by author_id; foreign/unknown ids byte-identical 404s; bookmark add coalesces via UNIQUE; profile stats strictly self-scoped.
- SQL injection: all parameters bound; sort keys whitelisted; LIKE escaped with ESCAPE '\'.
- Serializers leak nothing (no password hash/email/is_admin).
- XSS in the main SPA app.js/render.js: all sinks escaped (esc() correct order); admin.html is the sole violation (M22).
- No Express-4 async trap: every handler synchronous with try/catch+next.
- Seeds idempotent/deterministic; foreign_keys pragma ON; docs/API.md, CONFIG.md, DATA_MODEL.md otherwise match code; CHANGELOG version matches.
