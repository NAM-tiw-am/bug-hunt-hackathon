"use strict";

function countPendingOutbox(db) {
  return db.prepare("SELECT count(*) AS n FROM outbox WHERE processed_at IS NULL").get().n;
}

function listNotices(db) {
  return db.prepare("SELECT id, title, body, created_at FROM notices ORDER BY id DESC LIMIT 10").all();
}

function listDigest(db) {
  return db
    .prepare("SELECT recipient_id, note_title, comment_count, period_end FROM digests ORDER BY id DESC LIMIT 10")
    .all();
}

function listOpenModeration(db) {
  return db.prepare("SELECT * FROM moderation_queue WHERE status = 'open' ORDER BY id DESC").all();
}

module.exports = { countPendingOutbox, listNotices, listDigest, listOpenModeration };
