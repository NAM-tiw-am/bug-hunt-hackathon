"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { DatabaseSync } = require("node:sqlite");
const env = require("../config/env");
const { initSchema } = require("./migrate");

// One sqlite connection per process, opened lazily on first use. The file
// location comes from MARINA_DB (see config/env.js); ":memory:" keeps the
// whole database inside the process, which is what the test helpers use.
let singleton = null;

function resolveDbFile() {
  const file = env.databaseFile;
  if (file === ":memory:" || file.startsWith("file:")) {
    return file;
  }
  const abs = path.resolve(process.cwd(), file);
  fs.mkdirSync(path.dirname(abs), { recursive: true });
  return abs;
}

function openDb() {
  if (singleton) {
    return singleton;
  }
  const file = resolveDbFile();
  const db = new DatabaseSync(file);
  db.exec("PRAGMA foreign_keys = ON");
  initSchema(db);
  singleton = db;
  return db;
}

// Close the cached connection. The next openDb() starts fresh.
function closeDb() {
  if (singleton) {
    singleton.close();
    singleton = null;
  }
}

// Test helper: forget the cached connection so the next openDb() starts fresh.
function resetDbForTest() {
  closeDb();
}

module.exports = { openDb, closeDb, resetDbForTest };
