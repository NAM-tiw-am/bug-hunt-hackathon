"use strict";

// Sort whitelist. Keys are the public ?sort= values; values are SQL columns.
// A null prototype keeps inherited keys like __proto__ out of the whitelist.
const SORT_COLUMNS = Object.assign(Object.create(null), {
  title: "n.title COLLATE NOCASE",
  subject: "n.subject",
  created_at: "n.created_at",
});

// Unknown sort keys fall back to newest-first, so caller input can never
// reach the ORDER BY clause verbatim.
function resolveSort(sortKey, order) {
  const column = SORT_COLUMNS[sortKey] ?? SORT_COLUMNS.created_at;
  const direction = String(order || "desc").toLowerCase() === "asc" ? "asc" : "desc";
  return { column, direction };
}

// Page size is clamped to [1, 100]; callers pass env.pageLimit as the
// default for requests that do not ask for a size.
function clampLimit(limit, defaultLimit) {
  const n = Number.parseInt(limit, 10);
  if (!Number.isInteger(n) || n <= 0) {
    return defaultLimit;
  }
  return Math.min(n, 100);
}

// Page numbers start at 1; the offset stays in the range SQLite can bind.
function clampOffset(page, limit) {
  const n = Number.parseInt(page, 10);
  const safePage = Number.isInteger(n) && n > 0 ? n : 1;
  const offset = (safePage - 1) * limit;
  return Math.min(Math.max(offset, 0), Number.MAX_SAFE_INTEGER);
}

module.exports = { SORT_COLUMNS, resolveSort, clampLimit, clampOffset };
