"use strict";

// Shared request validation helpers. Every helper raises an ApiError-style
// Error with an HTTP status and a stable code; the central error handler
// turns those into JSON responses.
function httpError(status, code, detail) {
  const err = new Error(detail || code);
  err.status = status;
  err.code = code;
  return err;
}

function requireString(value, field, { min = 1, max = 200 } = {}) {
  const raw = String(value ?? "").trim();
  if (raw.length < min) {
    throw httpError(400, "field_invalid", `${field} must be at least ${min} characters.`);
  }
  if (raw.length > max) {
    throw httpError(400, "field_invalid", `${field} is capped at ${max} characters.`);
  }
  return raw;
}

function requireEmail(value) {
  const raw = String(value ?? "").trim().toLowerCase();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(raw)) {
    throw httpError(400, "email_invalid", "That does not look like an email address.");
  }
  return raw;
}

function requireInt(value, field, code = "field_invalid") {
  const isNumber = typeof value === "number" && Number.isSafeInteger(value) && value > 0;
  const isCanonicalString =
    typeof value === "string" && /^[1-9][0-9]*$/.test(value) && Number.isSafeInteger(Number(value));
  if (!isNumber && !isCanonicalString) {
    throw httpError(400, code, `${field} must be a positive integer.`);
  }
  return Number(value);
}

module.exports = { httpError, requireString, requireEmail, requireInt };
