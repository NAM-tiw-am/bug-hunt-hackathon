"use strict";

const { resolveSort } = require("../../domain/pagination");

function searchNotes(db, { pattern, subject, sort, order, limit }) {
  const { column, direction } = resolveSort(sort, order);
  const params = [pattern, pattern];
  let sql =
    "SELECT n.*, u.name AS author_name " +
    "FROM notes n LEFT JOIN users u ON u.id = n.author_id " +
    "WHERE (n.title LIKE ? ESCAPE '\\' OR n.body LIKE ? ESCAPE '\\')";
  if (subject) {
    sql += " AND n.subject = ?";
    params.push(subject);
  }
  sql += ` ORDER BY ${column} ${direction}, n.id ASC LIMIT ?`;
  params.push(limit);
  return db.prepare(sql).all(...params);
}

module.exports = { searchNotes };
