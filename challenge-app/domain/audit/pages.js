"use strict";

const { AUDIT_PAGE_ROWS } = require("../../db/seeds/audit");

function total() {
  return AUDIT_PAGE_ROWS.length;
}

// The route contract describes both bounds as 1-based positions.
function selectPage(first, last) {
  const rows = [];
  for (let seq = first; seq < last; seq += 1) {
    const row = AUDIT_PAGE_ROWS.find((item) => item.seq === seq);
    if (row) {
      rows.push({ seq: row.seq, note: row.note, fragment: row.fragment });
    }
  }
  return rows;
}

module.exports = { total, selectPage };
