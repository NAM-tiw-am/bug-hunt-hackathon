"use strict";

const fs = require("node:fs");
const path = require("node:path");

// Table definitions mirror db/schema.sql. A legacy table is rebuilt from
// these statements so an upgraded database has the same columns, foreign
// keys and cascade behaviour as a fresh one. Keep both files in sync.
const TABLE_SQL = {
  users:
    "CREATE TABLE IF NOT EXISTS users (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, " +
    "password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)",
  sessions:
    "CREATE TABLE IF NOT EXISTS sessions (" +
    "id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, " +
    "created_at TEXT NOT NULL, expires_at TEXT NOT NULL)",
  notices:
    "CREATE TABLE IF NOT EXISTS notices (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL)",
  notes:
    "CREATE TABLE IF NOT EXISTS notes (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, subject TEXT NOT NULL, " +
    "author_id INTEGER REFERENCES users(id) ON DELETE SET NULL, updated_at TEXT, created_at TEXT NOT NULL)",
  comments:
    "CREATE TABLE IF NOT EXISTS comments (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, " +
    "author_id INTEGER REFERENCES users(id) ON DELETE SET NULL, body TEXT NOT NULL, created_at TEXT NOT NULL)",
  tags:
    "CREATE TABLE IF NOT EXISTS tags (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)",
  note_tags:
    "CREATE TABLE IF NOT EXISTS note_tags (" +
    "note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, " +
    "tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE, PRIMARY KEY (note_id, tag_id))",
  bookmarks:
    "CREATE TABLE IF NOT EXISTS bookmarks (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, " +
    "note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, created_at TEXT NOT NULL)",
  outbox:
    "CREATE TABLE IF NOT EXISTS outbox (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE, " +
    "comment_id INTEGER REFERENCES comments(id) ON DELETE SET NULL, " +
    "recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, " +
    "created_at TEXT NOT NULL, processed_at TEXT)",
  digests:
    "CREATE TABLE IF NOT EXISTS digests (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, " +
    "note_title TEXT NOT NULL, comment_count INTEGER NOT NULL, period_start TEXT NOT NULL, " +
    "period_end TEXT NOT NULL, created_at TEXT NOT NULL)",
  moderation_queue:
    "CREATE TABLE IF NOT EXISTS moderation_queue (" +
    "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, target_id INTEGER, reason TEXT NOT NULL, " +
    "status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL)",
};

const BOOKMARKS_INDEX_SQL =
  "CREATE UNIQUE INDEX IF NOT EXISTS bookmarks_user_note_uq ON bookmarks (user_id, note_id)";

// Schema history. Fresh databases are created straight from db/schema.sql and
// every migration below is marked applied without running (see initSchema).
// Databases created before schema v4 run the pending migrations in order.
const MIGRATIONS = [
  {
    id: "001_initial_tables",
    up(db) {
      ensureTable(db, "users");
      ensureTable(db, "sessions");
      ensureTable(db, "notes", { rebuild: true });
      ensureTable(db, "comments", { rebuild: true });
    },
  },
  {
    id: "002_tags_and_bookmarks",
    up(db) {
      ensureTable(db, "tags");
      ensureTable(db, "note_tags", { rebuild: true });
      ensureTable(db, "bookmarks", { rebuild: true });
      db.exec(BOOKMARKS_INDEX_SQL);
    },
  },
  {
    id: "003_outbox_and_digests",
    up(db) {
      ensureTable(db, "notices");
      ensureTable(db, "outbox", { rebuild: true });
      ensureTable(db, "digests", { rebuild: true });
      ensureTable(db, "moderation_queue");
    },
  },
  {
    id: "004_notes_updated_at",
    // Older notes tables lack the updated_at column. Fresh databases already
    // have it from db/schema.sql, so the pragma check keeps both paths safe.
    up(db) {
      const cols = db.prepare("PRAGMA table_info(notes)").all().map((r) => r.name);
      if (!cols.includes("updated_at")) {
        db.exec("ALTER TABLE notes ADD COLUMN updated_at TEXT");
      }
      db.exec(BOOKMARKS_INDEX_SQL);
    },
  },
];

function nowIso() {
  return new Date().toISOString();
}

function tableExists(db, name) {
  return Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?").get(name));
}

// A rebuilt table keeps rows for columns shared by the old and new shapes.
// The caller suspends foreign keys because the old table is dropped while
// other tables still reference its name; schema.sql reinstalls its triggers
// and indexes after the migrations have run.
function ensureTable(db, name, { rebuild = false } = {}) {
  const sql = TABLE_SQL[name];
  const staged = name + "__marina_v4";
  if (tableExists(db, staged)) {
    if (tableExists(db, name)) {
      // An interrupted rebuild left a staged copy and the target is intact:
      // discard the copy and start the rebuild again from the current rows.
      db.exec("DROP TABLE " + staged);
    } else {
      // The target was already dropped. Restore the staged copy so no rows
      // are lost; the migration can rebuild it on a later pass.
      db.exec("ALTER TABLE " + staged + " RENAME TO " + name);
      return;
    }
  }
  if (!tableExists(db, name)) {
    db.exec(sql);
    return;
  }
  if (!rebuild) {
    return;
  }
  db.exec(sql.replace("IF NOT EXISTS " + name, staged));
  const oldCols = db.prepare("PRAGMA table_info(" + name + ")").all().map((r) => r.name);
  const newCols = db.prepare("PRAGMA table_info(" + staged + ")").all().map((r) => r.name);
  const shared = oldCols.filter((col) => newCols.includes(col));
  if (shared.length > 0) {
    const cols = shared.join(", ");
    db.exec("INSERT INTO " + staged + " (" + cols + ") SELECT " + cols + " FROM " + name);
  }
  db.exec("DROP TABLE " + name);
  db.exec("ALTER TABLE " + staged + " RENAME TO " + name);
}

function initSchema(db) {
  const schemaSql = fs.readFileSync(path.join(__dirname, "schema.sql"), "utf8");
  // Freshness must be decided before schema.sql runs: otherwise an old users
  // table makes IF NOT EXISTS skip every existing table and hides the need
  // for the pending migrations.
  const fresh = !tableExists(db, "users");

  db.exec("CREATE TABLE IF NOT EXISTS schema_migrations (id TEXT PRIMARY KEY, applied_at TEXT NOT NULL)");
  const applied = new Set(db.prepare("SELECT id FROM schema_migrations").all().map((r) => r.id));
  const mark = db.prepare("INSERT INTO schema_migrations (id, applied_at) VALUES (?, ?)");

  if (fresh) {
    db.exec(schemaSql);
    for (const migration of MIGRATIONS) {
      if (!applied.has(migration.id)) {
        mark.run(migration.id, nowIso());
      }
    }
    return;
  }

  // Existing database, including one with an empty schema_migrations table:
  // bring old tables up to date first, then install anything schema.sql adds.
  const foreignKeys = db.prepare("PRAGMA foreign_keys").get().foreign_keys;
  db.exec("PRAGMA foreign_keys = OFF");
  try {
    // All pending migrations commit together: a crash cannot leave a schema
    // where some tables were rebuilt and the migration markers were not.
    db.exec("BEGIN IMMEDIATE");
    try {
      for (const migration of MIGRATIONS) {
        if (!applied.has(migration.id)) {
          migration.up(db);
          mark.run(migration.id, nowIso());
        }
      }
      db.exec("COMMIT");
    } catch (err) {
      db.exec("ROLLBACK");
      throw err;
    }
  } finally {
    if (foreignKeys) {
      db.exec("PRAGMA foreign_keys = ON");
    }
  }
  db.exec(schemaSql);
}

module.exports = { initSchema, MIGRATIONS };
