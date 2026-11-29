"use strict";

const { httpError } = require("../../http/middleware/validate");

function nowIso() {
  return new Date().toISOString();
}

// Every outbox row names exactly one recipient; recipient_id is NOT NULL in
// db/schema.sql. The digest worker groups pending rows by recipient and note.
// See workers/digest.js.
function insertOutbox(db, { noteId, commentId, recipientId }) {
  if (!recipientId) {
    throw httpError(500, "outbox_invalid", "Outbox rows always carry a recipient.");
  }
  const info = db
    .prepare("INSERT INTO outbox (note_id, comment_id, recipient_id, created_at) VALUES (?, ?, ?, ?)")
    .run(noteId, commentId ?? null, recipientId, nowIso());
  return Number(info.lastInsertRowid);
}

function pendingRows(db) {
  return db.prepare("SELECT * FROM outbox WHERE processed_at IS NULL ORDER BY id ASC").all();
}

function markProcessed(db, ids) {
  const stmt = db.prepare("UPDATE outbox SET processed_at = ? WHERE id = ?");
  for (const id of ids) {
    stmt.run(nowIso(), id);
  }
}

module.exports = { insertOutbox, pendingRows, markProcessed };
