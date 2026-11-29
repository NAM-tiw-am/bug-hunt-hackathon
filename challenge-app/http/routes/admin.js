"use strict";

const express = require("express");
const { openDb } = require("../../db/client");
const { requireAdmin } = require("../middleware/require-auth");
const usersQueries = require("../../db/queries/users");
const notesQueries = require("../../db/queries/notes");
const commentsQueries = require("../../db/queries/comments");
const adminQueries = require("../../db/queries/admin");

const router = express.Router();

// Admin corner overview: platform counts, notices and the digest worker's
// "new comments" section. Session-gated server side by requireAdmin.
router.get("/overview", requireAdmin, (req, res, next) => {
  try {
    const db = openDb();
    const counts = {
      users: usersQueries.countUsers(db),
      notes: notesQueries.countNotes(db),
      comments: commentsQueries.countComments(db),
      pending_outbox: adminQueries.countPendingOutbox(db),
    };
    const notices = adminQueries.listNotices(db);
    const digest = adminQueries.listDigest(db);
    return res.json({ overview: { counts, notices, digest, generated_by: "marina-admin/2.0" } });
  } catch (err) {
    return next(err);
  }
});

router.get("/queue", requireAdmin, (req, res, next) => {
  try {
    const db = openDb();
    const queue = adminQueries.listOpenModeration(db);
    return res.json({ queue });
  } catch (err) {
    return next(err);
  }
});

module.exports = router;
