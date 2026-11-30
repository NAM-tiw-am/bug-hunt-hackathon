# Chunk C4 review  -  Auth/admin/profile/health/search + digest worker (papyrus-reference)

Reviewer: C4 (senior code review pass for Bug Hunt CTF reference app). All findings verified by live probes
(app booted with `PAPYRUS_DB=/tmp/scratch-C4/probe.sqlite PAPYRUS_PORT=4731 node server.js`, curl, and
node scripts under /tmp/scratch-C4/). No tracked repo file was modified.

## Chunk C4: Auth/admin/profile/search + worker review

### Verified-clean areas

- **Admin authorization**: both `/api/admin/overview` and `/api/admin/queue` are behind `requireAdmin`
  (http/routes/admin.js:14,35). Anonymous and non-admin sessions both receive 403 `forbidden` (executed).
  README promise "everyone else gets 403" holds; payloads expose only counts, seeded notices, digest rows and
  the moderation queue to admins. No state-changing admin endpoint exists.
- **Profile scoping**: `db/queries/stats.js` scopes all three count subqueries and the subject spread by the
  caller's id. Fresh user on the 12-note seeded campus saw `notes_total: 0, comments_total: 0,
  bookmarks_total: 0` (executed)  -  README "your own counts (not the whole campus)" holds. `digestFor` is
  recipient-scoped.
- **Search**: min-term length enforced after trim (`q` of 1 char or whitespace-only → 400 `q_too_short`);
  subject filter goes through the `normalizeSubject` whitelist (unknown → 400); `q` is escaped for `\ % _`
  and always bound (no LIKE/SQL injection); ORDER BY uses the whitelist; results are public notes only
  (notes have no private state; deletes are physical). Valid subject+sort+limit combos verified 200.
- **Auth happy paths**: register 201 + HttpOnly SameSite=Lax cookie with Max-Age 604800; duplicate email 409
  (documented in docs/API.md); login failure is a generic 401 `bad_credentials`; logout (executed) deletes
  the server-side session row and clears the cookie  -  the old sid is rejected afterwards. Password hashing
  uses per-account random 16-byte salt scrypt + `timingSafeEqual`; session tokens are 24-byte
  `crypto.randomBytes` with server-side absolute expiry.
- **Rate limiter**: fixed window works as documented  -  429 with `Retry-After` once the 40-per-IP budget is
  exhausted (observed mid-window at attempt 39 because earlier probes had consumed budget).
- **Health**: unauthenticated and version-revealing by design, exactly as documented in docs/API.md; a DB
  failure surfaces as a generic 500 envelope, not driver detail.
- **Express 4 async trap**: every handler in this chunk is fully synchronous (node:sqlite sync API) with
  try/catch + `next(err)`; the worker timer callback is wrapped in try/catch and `unref()`ed. `runOnce` is
  synchronous, so timer overlap within one process is impossible (a slow run delays, never overlaps). Missing
  JSON body / wrong content-type yields 400 validation, not a 500 (`req.body` defaults to `{}`).
- **Outbox invariant at write time**: `insertOutbox` rejects a missing recipient before inserting.

### Findings

**C4-1 | workers/digest.js:10-39 | Medium | confirmed | actual-bug**
- Issue: the digest drain is neither transactional nor idempotent  -  digest INSERTs and the outbox
  `markProcessed` UPDATE are separate autocommit statements.
- Why it matters: process death (or any error) after some digest rows were written but before
  `markProcessed` committed leaves those outbox rows pending; the next run re-inserts identical digest rows.
  The profile digest (`/api/profile` → `digestFor`) and the admin overview digest section then show every
  notification twice; users see duplicate "new comments" entries. No rows are lost (markProcessed runs
  last), but the digest output is corrupted by duplication, and `docs/DATA_MODEL.md`'s "one row per
  (recipient, note) per run" is violated in spirit. In-process timer overlap is impossible (synchronous
  runOnce), but two processes sharing the DB file would duplicate the same way (no claim/lease).
- Evidence: probe  -  3 pending rows → `runOnce` → `{processed: 3, digests: 3}`; restored
  `processed_at = NULL` (exactly the state a crash before markProcessed leaves) → `runOnce` again →
  `{processed: 3, digests: 3}` and 6 total digest rows with all 3 (recipient, note) pairs duplicated; the
  recipient-1 profile digest view returned both copies.
- Suggested fix: wrap the whole drain in one transaction (`db.exec("BEGIN IMMEDIATE")` … `COMMIT`, with
  ROLLBACK on throw), or mark each outbox row processed in the same transaction as its digest insert.

**C4-2 | services/notifications.js:7-12 (with services/comments.js:15-17, db/schema.sql:33) | Medium | confirmed | actual-bug**
- Issue: commenting on a note whose `author_id` is NULL throws `httpError(500,"outbox_invalid")` after the
  comment row was already inserted.
- Why it matters: the schema explicitly anticipates authorless notes (`author_id ... ON DELETE SET NULL`),
  but when the note author no longer exists, `enqueueCommentNotification` receives `recipientId: null`,
  fails the `recipientId === comment.author_id` guard, and `insertOutbox` throws. The client receives 500
  while the comment persists  -  a half-committed operation; retrying duplicates comments and the main
  comment flow is broken for that note.
- Evidence: probe  -  note 13 authored by bob; bob's user row deleted directly (author_id became NULL);
  alice POST /api/comments on note 13 → HTTP 500 `{"error":"outbox_invalid","detail":"Something went wrong
  on our side."}`; the comment (id 10, note_id 13) was present in the DB afterwards.
- Reachability caveat: no in-app route deletes users today, so this needs out-of-band deletion (or a future
  admin feature)  -  hence Medium, not High.
- Suggested fix: treat a missing recipient as "no notification" (`if (!recipientId) return null;`) instead
  of throwing, and skip the enqueue when `note.author_id` is null; ideally wrap comment insert + enqueue in
  one transaction.

**C4-3 | http/middleware/session.js:21 | Medium | confirmed | actual-bug**
- Issue: `parseCookies` calls `decodeURIComponent(value)` unguarded; malformed percent-encoding in any
  cookie throws URIError.
- Why it matters: `sessionMiddleware` runs before every `/api` route and `/admin`, so a single malformed
  cookie (e.g. `Cookie: papyrus_sid=%`) makes every request 500  -  including login, so a client with a
  corrupted cookie is locked out of the whole app until they manually clear it. Any unauthenticated request
  can trigger it at will.
- Evidence: probe  -  `curl -H 'Cookie: papyrus_sid=%' /api/health` → 500 `{"error":"internal_error",...}`;
  same with `papyrus_sid=%zz` on `/api/notes` and `/admin`.
- Suggested fix: wrap the decode in try/catch and treat undecodable values as absent (no session).

**C4-4 | domain/pagination.js:12-15 → http/routes/search.js:32 and db/queries/notes.js:13-19; http/middleware/error-handler.js:9 | Low | confirmed | actual-bug**
- Issue: `SORT_COLUMNS[sortKey]` inherits from `Object.prototype`, so `?sort=__proto__` (also
  `constructor`, `hasOwnProperty`, `toString`) selects a non-string "column", producing
  `ORDER BY [object Object]` → SQLite error → 500; and the resulting 500 body leaks the driver error code
  `ERR_SQLITE_ERROR` because `errorHandler` echoes any `err.code` into the response.
- Why it matters: this contradicts the module's own invariant comment ("Unknown sort keys fall back to
  newest-first, so caller input can never reach the ORDER BY clause verbatim") and docs/API.md's promise
  that error codes are stable catalog strings and 5xx bodies never include driver details  -  the leaked code
  discloses the SQLite backend on any driver error.
- Evidence: probe  -  `GET /api/search?q=oo&sort=__proto__` → 500
  `{"error":"ERR_SQLITE_ERROR","detail":"Something went wrong on our side.",...}`; same for
  `sort=constructor` and `sort=hasOwnProperty`; `GET /api/notes?sort=__proto__` → 500 (shared helper).
- Suggested fix: create `SORT_COLUMNS` with `Object.create(null)` or guard with
  `Object.prototype.hasOwnProperty.call(...)`; in `errorHandler`, only pass through `err.code` for app-raised
  errors (e.g. `err.status` in 400–499 set by `httpError`) and use `internal_error` otherwise.

**C4-5 | services/auth.js:27-30 | Low | confirmed | actual-bug**
- Issue: login timing oracle  -  `if (!user || !verifyPassword(...))` short-circuits, so unknown emails skip
  the scryptSync entirely.
- Why it matters: response timing distinguishes "email registered" from "email unknown" (a
  policy-listed account-existence signal). Impact is limited because the register endpoint already
  discloses existence via the documented 409.
- Evidence: probe  -  unknown email ≈ 0.0009 s vs known email + wrong password ≈ 0.0309 s (≈ 34× slower,
  warm connection, 3 samples each).
- Suggested fix: when the user is missing, run `verifyPassword` against a fixed dummy scrypt hash before
  answering 401.

**C4-6 | docs/API.md:63,72 + http/routes/auth.js:19, http/routes/profile.js:16, http/middleware/error-handler.js:16; docs/DATA_MODEL.md:32-33; workers/digest.js:50 vs docs/CONFIG.md | Low | confirmed | actual-bug (doc-sync group)**
- Issue: several documented behaviors do not match the code.
- Why it matters: the repo policy says "if code and docs disagree, report the conflict"; CTF participants
  are told the docs are the contract.
  - (a) docs/API.md:63 says admin overview answers "401 without a session, 403 without the admin flag";
    `requireAdmin` deliberately answers 403 for both (matches README and the code comment in
    require-auth.js). Executed: anonymous → 403.
  - (b) docs/API.md:72 documents errors as `{error, detail, request_id}`, but `request_id` is always null
    (`req.id` is never assigned anywhere) and hand-built error responses omit it entirely:
    auth.js:19 register 409 (executed), profile.js:16, rate-limit 429 body, and the same pattern repeats in
    comments.js:29 and tags.js:59 (outside this chunk).
  - (c) docs/DATA_MODEL.md:32-33 claims "the digest worker treats a missing recipient as a defect and skips
    the row loudly"  -  no such check exists in workers/digest.js (unreachable today because
    `outbox.recipient_id` is NOT NULL, but the documented defense is not implemented).
  - (d) docs/CONFIG.md says environment variables win, but `startWorker` silently floors the cadence with
    `Math.max(30, intervalSeconds)`  -  `PAPYRUS_DIGEST_S=10` actually runs every 30 s.
- Suggested fix: correct API.md's 401→403 line; either assign a real `req.id` or drop `request_id` from the
  documented envelope and route hand-built errors through `httpError`/`next(err)`; implement or delete the
  missing-recipient skip; document the 30 s floor in CONFIG.md.

### Questions / suspected

- `outboxQueries.rowsForRecipient` is exported but never called (dead code, no impact).
- SQLite `LIKE` is case-insensitive only for ASCII; docs say "case-insensitively"  -  non-ASCII queries
  (accented titles) behave case-sensitively. Cosmetic doc nuance, not counted as a finding.
- Expired session rows are never purged (no delete path except logout) and re-login does not revoke the
  previous session (probe: the register-time session remained valid alongside the login-time session).
  Session-hygiene notes only; no exploit demonstrated, so they are recorded here rather than as Low
  findings (max 3).

### Not reviewed / assumptions

- public/ SPA internals and the notes/tags/bookmarks/comments routes (other chunks), except where
  cross-checked here (`resolveSort` callers, `createComment` caller, hand-built error JSON).
- Assumption: single-process deployment (per README/design). Multi-process against one DB file would also
  duplicate digests (C4-1) because the drain has no claim/lease.
- Tests were not re-run (46/46 pass previously verified by the caller); findings target behavior the suite
  does not cover, which each reproduction above demonstrates.

*Report persisted for reference; all probe processes were stopped and no tracked file was modified.*
