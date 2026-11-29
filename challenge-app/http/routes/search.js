"use strict";

const express = require("express");
const { openDb } = require("../../db/client");
const searchDomain = require("../../domain/search");
const notesDomain = require("../../domain/notes");
const { clampLimit } = require("../../domain/pagination");
const searchQueries = require("../../db/queries/search");
const env = require("../../config/env");
const { serializeNoteSummary } = require("../serializers/note");

const router = express.Router();

// Keyword search over titles and bodies, with optional subject filter and
// the shared sort whitelist. The keyword parameter is "q".
router.get("/", (req, res, next) => {
  try {
    const db = openDb();
    const q = searchDomain.requireSearchTerm(req.query.q);
    const subject = req.query.subject ? notesDomain.normalizeSubject(req.query.subject) : null;
    const pattern = searchDomain.buildLikePattern(q);
    const limit = clampLimit(req.query.limit, env.pageLimit);
    const rows = searchQueries.searchNotes(db, {
      pattern,
      subject,
      sort: req.query.sort,
      order: req.query.order,
      limit,
    });
    return res.json({ q, results: rows.map((row) => serializeNoteSummary(row)) });
  } catch (err) {
    return next(err);
  }
});

module.exports = router;
