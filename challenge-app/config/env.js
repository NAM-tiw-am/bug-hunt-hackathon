"use strict";

// Environment overrides. Anything set here wins over config/default.js.
//   MARINA_PORT       TCP port for the HTTP listener.
//   MARINA_HOST       Bind address for the HTTP listener.
//   MARINA_DB         sqlite database file path; ":memory:" is supported.
//   MARINA_PAGE_LIMIT default page size for list endpoints, in rows.
const DEFAULTS = require("./default");

const env = {
  port: positiveInt(process.env.MARINA_PORT, DEFAULTS.port),
  host: process.env.MARINA_HOST || DEFAULTS.host,
  databaseFile: process.env.MARINA_DB || DEFAULTS.databaseFile,
  pageLimit: pageLimitFrom(process.env.MARINA_PAGE_LIMIT),
  digestIntervalSeconds: positiveInt(process.env.MARINA_DIGEST_S, DEFAULTS.digestIntervalSeconds),
};

// Accept only a whole positive number. parseInt would happily read "8080abc"
// as 8080 and "9e3" as 9, which is not a documented override.
function positiveInt(raw, fallback) {
  const text = typeof raw === "string" ? raw.trim() : raw;
  if (typeof text !== "string" || !/^\d+$/.test(text)) {
    return fallback;
  }
  const n = Number(text);
  return Number.isSafeInteger(n) && n > 0 ? n : fallback;
}

// An explicit MARINA_PAGE_LIMIT must parse to a positive integer; anything
// else falls back to the configured default page size.
function pageLimitFrom(raw) {
  return positiveInt(raw, DEFAULTS.pageLimit);
}

module.exports = env;
