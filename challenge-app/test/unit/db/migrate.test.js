"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { DatabaseSync } = require("node:sqlite");
const { initSchema, MIGRATIONS } = require("../../../db/migrate");

const SCHEMA_SQL = fs.readFileSync(path.join(__dirname, "../../../db/schema.sql"), "utf8");

// The pre-v4 shape has no cascading foreign keys and no notes.updated_at.
const LEGACY_SQL = `
  CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
  );
  CREATE TABLE sessions (
    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL, expires_at TEXT NOT NULL
  );
  CREATE TABLE notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL,
    subject TEXT NOT NULL, author_id INTEGER REFERENCES users(id), created_at TEXT NOT NULL
  );
  CREATE TABLE comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id),
    author_id INTEGER REFERENCES users(id), body TEXT NOT NULL, created_at TEXT NOT NULL
  );
  CREATE TABLE tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
  );
  CREATE TABLE note_tags (
    note_id INTEGER NOT NULL REFERENCES notes(id), tag_id INTEGER NOT NULL REFERENCES tags(id),
    PRIMARY KEY (note_id, tag_id)
  );
  CREATE TABLE bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
    note_id INTEGER NOT NULL REFERENCES notes(id), created_at TEXT NOT NULL
  );
  CREATE TABLE outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, note_id INTEGER NOT NULL REFERENCES notes(id),
    comment_id INTEGER REFERENCES comments(id), recipient_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL, processed_at TEXT
  );
  CREATE TABLE digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, recipient_id INTEGER NOT NULL REFERENCES users(id),
    note_title TEXT NOT NULL, comment_count INTEGER NOT NULL, period_start TEXT NOT NULL,
    period_end TEXT NOT NULL, created_at TEXT NOT NULL
  );
  CREATE TABLE schema_migrations (id TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
`;

const FK_TABLES = ["notes", "comments", "bookmarks", "outbox", "note_tags", "digests"];

test("initSchema brings a legacy v3 database to parity with a fresh one", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "marina-migrate-"));
  const file = path.join(dir, "legacy.sqlite");
  let legacy = null;
  let fresh = null;
  try {
    legacy = new DatabaseSync(file);
    legacy.exec("PRAGMA foreign_keys = ON");
    legacy.exec(LEGACY_SQL);
    initSchema(legacy);

    fresh = new DatabaseSync(":memory:");
    fresh.exec(SCHEMA_SQL);

    const recorded = legacy.prepare("SELECT id FROM schema_migrations ORDER BY id").all().map((row) => row.id);
    assert.deepEqual(recorded, MIGRATIONS.map((migration) => migration.id), "all four migrations are recorded");

    const columns = legacy.prepare("PRAGMA table_info(notes)").all().map((column) => column.name);
    assert.ok(columns.includes("updated_at"), "notes.updated_at exists after the upgrade");

    for (const table of FK_TABLES) {
      assert.deepEqual(
        legacy.prepare(`PRAGMA foreign_key_list(${table})`).all(),
        fresh.prepare(`PRAGMA foreign_key_list(${table})`).all(),
        `${table} foreign keys match a fresh schema`
      );
    }

    const staged = legacy
      .prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE '%__marina_v4'")
      .all();
    assert.deepEqual(staged, [], "no staged rebuild table remains");
  } finally {
    if (legacy) {
      legacy.close();
    }
    if (fresh) {
      fresh.close();
    }
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
