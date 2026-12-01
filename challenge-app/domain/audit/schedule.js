"use strict";

const { AUDIT_NOW, AUDIT_SCHEDULE_ROWS } = require("../../db/seeds/audit");
const { httpError } = require("../../http/middleware/validate");

function normalizeNow(raw) {
  if (raw === undefined || raw === null || raw === "") {
    return AUDIT_NOW;
  }
  const text = String(raw);
  if (Number.isNaN(Date.parse(text))) {
    throw httpError(400, "field_invalid", "now must be an ISO timestamp.");
  }
  return text;
}

function classify(nowRaw) {
  const now = Date.parse(normalizeNow(nowRaw));
  return AUDIT_SCHEDULE_ROWS.map((row) => {
    const due = Date.parse(`${row.due_on}T00:00:00.000Z`);
    return {
      id: row.id,
      title: row.title,
      due_on: row.due_on,
      status: now <= due ? "on_time" : "overdue",
      fragment: row.fragment,
    };
  });
}

module.exports = { normalizeNow, classify };
