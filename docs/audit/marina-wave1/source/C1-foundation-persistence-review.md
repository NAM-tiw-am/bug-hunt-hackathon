# Chunk C1: Foundation & persistence review (papyrus-reference)

Reviewer scope: server.js, config/env.js, config/default.js, package.json, db/client.js, db/migrate.js, db/schema.sql, db/seeds/campus.js. All probes executed on Node v24.22.3; scripts in /tmp/scratch-C1/.

## Verified-clean areas

- server.js: wiring order correct (json body limit -> static -> session -> routers -> 404 -> errorHandler); x-powered-by disabled; `require.main` guard prevents worker/ listener in tests; live boot probe on port 4199 with /tmp DB answered /api/health and /api/notes correctly; no repo pollution.
- config/env.js: positiveInt/pageLimitFrom correct for documented cases (invalid -> fallback; verified "abc"->25, "-1"->4173, "0"->300-default).
- config/default.js: values match docs/CONFIG.md exactly (604800 s, 65536 bytes, 300 s, port 4173, host 127.0.0.1).
- package.json: engines >=22.13.0 matches node:sqlite unflagging; express ^4.21.2 with package-lock.json present; main test globs resolve.
- db/client.js: PRAGMA foreign_keys = ON verified active (probed: 1); `:memory:` and `file:` URI filenames both work on node:sqlite Node 24 (probed); data dir created with recursive mkdir; singleton + resetDbForTest fine.
- db/migrate.js 004: idempotent (PRAGMA table_info guard + IF NOT EXISTS); crash between up() and mark.run self-heals on next boot; fresh-path marking matches DATA_MODEL rule 1 for genuinely fresh DBs.
- db/schema.sql trigger semantics (probed): insert backfills updated_at = created_at; explicit updated_at set in the UPDATE wins (DATA_MODEL rule 4); later plain UPDATE stamps anew; recursive_triggers off so no re-fire; strftime('%Y-%m-%dT%H:%M:%fZ','now') emits correct ISO-8601 UTC ms strings.
- db/seeds/campus.js: idempotent (users>0 guard; second call returns {seeded:false}); deterministic (identical rows/ids/timestamps across two fresh DBs); counts match DATA_MODEL exactly (3 users, 12 notes, 9 comments, 4 tags, 7 note_tags, 2 bookmarks, 2 notices, 1 moderation item, 3 outbox); seed password hashes are inert (no usable credentials shipped); outbox rows reference existing comments/notes/users.
- End-to-end: bookmark duplicate add coalesces through bookmarks_user_note_uq (probed via API: second add returns bookmark_count 1).

## Findings

**C1-1 | db/migrate.js:86-106 | Medium | confirmed | actual-bug**
- Issue: `initSchema` treats any database with an empty `schema_migrations` table as fresh and marks all migrations applied without running, so a legacy (pre-migration-tracking) database is silently "upgraded" with `notes.updated_at` never added while triggers referencing it are created.
- Why it matters: contradicts DATA_MODEL.md rule 1 ("Pre-v4 databases run pending migrations in order") and migrate.js's own comment (line 8). Boot succeeds, seed is skipped (users exist), then every note INSERT/UPDATE fails at runtime.
- Evidence: /tmp/scratch-C1/probe_migrations.js Scenario A: built a v1 DB (users/notes/comments, no updated_at, no schema_migrations), ran the repo's real initSchema; result: schema_migrations recorded 001-004, notes columns stay `id,title,body,subject,author_id,created_at`, then `UPDATE notes SET title=?` fails with "no such column: updated_at". (Root cause probed separately: SQLite accepts CREATE TRIGGER referencing a missing column and fails only at fire time.)
- Suggested fix: detect fresh via the actual schema (e.g., presence of users table) instead of `applied.size === 0`, or use `PRAGMA user_version`; if a notes table exists without updated_at, run migration 004 regardless of migration marks.

**C1-2 | db/migrate.js:9-80 (migrations 001-003) vs db/schema.sql | Medium | confirmed | actual-bug**
- Issue: migration bodies 001-003 create tables with the pre-v4 FK shapes (no ON DELETE CASCADE / SET NULL), so a DB upgraded through the migrations keeps FK behavior that diverges from a fresh schema.sql DB.
- Why it matters: on an upgraded DB, deleting a note or user that is referenced (comments, bookmarks, note_tags, outbox) raises an FK violation instead of cascading/setting null as a fresh DB does - same app code, different data behavior; contradicts the intent that migrate.js brings old DBs to the current schema state.
- Evidence: probe_migrations.js Scenario B (v3 DB with schema_migrations {001,002,003}, then real initSchema): migrated bookmarks = `REFERENCES users(id)` (no ON DELETE CASCADE) vs fresh = `REFERENCES users(id) ON DELETE CASCADE`; same divergence for notes.author_id, comments, note_tags, outbox (comment_id loses ON DELETE SET NULL). 004 itself runs correctly.
- Suggested fix: sync migration bodies 001-003 with the current schema.sql DDL (they are IF NOT EXISTS-guarded and only apply to old DBs), or document the divergence and add a reconciling migration.

**C1-3 | db/schema.sql:38-50 + README.md:35-36 | Low | confirmed | actual-bug**
- Issue: the touch trigger stamps `updated_at` with millisecond precision, so a note edited in the same millisecond it was created gets `updated_at == created_at`, violating the README promise that "a fresh edit stamps `updated_at` strictly after `created_at`".
- Why it matters: programmatic clients (test harnesses, scripts using keep-alive on localhost) can hit this; an intermittent README-contract failure.
- Evidence: probe (schema.sql + fixed timestamps): create then immediately update -> `{created_at:"2026-11-29T08:09:00.140Z", updated_at:"2026-11-29T08:09:00.140Z"}`, strictly_after=false. With a 200 ms gap the stamp correctly advances.
- Suggested fix: accept and document ms equality, or make the trigger condition also require NEW/OLD row difference beyond updated_at; alternatively have the edit path reject stamping within the same ms (bump +1 ms).

**C1-4 | config/env.js:13 vs db/client.js:14 | Low | confirmed | actual-bug (layering)**
- Issue: `env.databaseFile` is exported but never consumed; db/client.js re-reads `process.env.PAPYRUS_DB || "data/papyrus.sqlite"` itself, creating a duplicated default outside config/default.js (which holds no databaseFile) - contradicting docs/CONFIG.md's source layering ("default.js holds the static defaults; env.js applies overrides").
- Why it matters: two defaults that can drift; a future change to one silently bypasses the documented config layer (e.g., planting a different default in client.js would be invisible to anyone auditing config/).
- Evidence: `grep -rn "env.databaseFile"` across the app returns only the definition; server.js is the sole consumer of config/env and uses only port/host/digestIntervalSeconds.
- Suggested fix: have db/client.js accept the file (or require config/env) and delete the inline default; add `databaseFile: "data/papyrus.sqlite"` to config/default.js.

**C1-5 | package.json:13 | Low | confirmed | uncertain (may be intentional for the derived challenge app)**
- Issue: `npm run tc:l1` globs `test/cases/level1/*.test.js`, a directory that does not exist in papyrus-reference; node --test with zero matches exits 0 ("tests 0, pass 0").
- Why it matters: a gate that cannot fail - a silently green npm script; misleading for anyone running it as a check.
- Evidence: `node --test "test/cases/level1/*.test.js"` in papyrus-reference -> exit 0, 0 tests.
- Suggested fix: remove the script here or point it at an existing path; if it belongs to the built challenge app, move it out of the reference package.json.

## Questions / suspected

- config/env.js:18-21: parseInt prefix-parse accepts junk silently (`PAPYRUS_PORT="9e3"` -> port 9, `"8080abc"` -> 8080, both probed). CONFIG.md documents a fallback rule only for PAPYRUS_PAGE_LIMIT. Is the silent fallback for port/host/db/digest intended? (Loud failure or strict parse may be safer; `99999` at least crashes at listen.)
- workers/digest.js:50 (wiring verified from server.js): `Math.max(30, intervalSeconds)` silently floors PAPYRUS_DIGEST_S at 30 s; undocumented in CONFIG.md. Also runOnce inserts digest rows then marks outbox processed without a transaction, and `digests` has no uniqueness - a crash in between (or two processes sharing one DB) duplicates digest rows; DATA_MODEL's "one row per (recipient, note) per run" is not schema-enforceable. Worker may be another chunk; flagging the schema-design side.
- db/schema.sql:90-98: `digests.recipient_id` FK has no ON DELETE CASCADE unlike every other user-linked table, so deleting a user with digests fails; no user-deletion route exists today, so latent only.
- domain/pagination.js clampLimit + config/env.js: PAPYRUS_PAGE_LIMIT has no upper clamp (`5000` becomes the default page size), and with an invalid `?limit=` the unclamped default is returned - contradicting CONFIG.md's "clamped to [1, 100]" for that combination. Operator-misconfig only.
- server.js:50-53: no `listen` 'error' handler (EADDRINUSE = unhandled 'error' event crash) and no SIGTERM/graceful-shutdown path; acceptable for a local demo app?

## Not reviewed / assumptions

- papyrus-reference/agent/ (AGENT_RULES.md, DRAFT_NOTES.md, PROMPT_TEMPLATE.md), public/, http/, services/, domain/pagination internals beyond clampLimit, db/queries/*, test suites: out of this chunk.
- Assumed "pre-v4 databases" means DBs created by earlier versions of this app; no such DB ships with the repo, so C1-1/C1-2 are upgrade-path-only (fresh installs unaffected, which is why they are Medium, not High).
- node:sqlite behavior verified on Node v24.22.3 only; Node 22.13-22.x minor differences (busy-timeout option) not probed.
- All probe processes were killed; DBs were in-memory or under /tmp/scratch-C1/; no tracked file was modified (git status clean).
