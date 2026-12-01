"use strict";

const express = require("express");
const digest = require("../../domain/audit/digest");
const pages = require("../../domain/audit/pages");
const schedule = require("../../domain/audit/schedule");
const { httpError, requireInt, requireString } = require("../middleware/validate");

const router = express.Router();

router.get("/pages", (req, res, next) => {
  try {
    const first = req.query.first === undefined ? 1 : requireInt(req.query.first, "first");
    const last = req.query.last === undefined ? 3 : requireInt(req.query.last, "last");
    if (first > last) {
      throw httpError(400, "field_invalid", "first must not exceed last.");
    }
    return res.json({
      first,
      last,
      total: pages.total(),
      promise: "The upper bound is inclusive.",
      rows: pages.selectPage(first, last),
    });
  } catch (err) {
    return next(err);
  }
});

router.get("/schedule", (req, res, next) => {
  try {
    const now = schedule.normalizeNow(req.query.now);
    return res.json({
      now,
      promise: "Campus deadlines are 23:59 IST.",
      rows: schedule.classify(now),
    });
  } catch (err) {
    return next(err);
  }
});

router.post("/digest/reset", (_req, res) => {
  digest.reset();
  return res.json({ reset: true, ...digest.snapshot() });
});

router.post("/digest/run", (req, res, next) => {
  try {
    const body = req.body || {};
    const eventId = requireString(body.event_id, "event_id", { min: 2, max: 40 });
    const title = requireString(body.title, "title", { min: 2, max: 80 });
    return res.json(digest.run(eventId, title));
  } catch (err) {
    return next(err);
  }
});

module.exports = router;
