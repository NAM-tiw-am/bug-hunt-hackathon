"use strict";

// Central error handling. Full details go to the server log only; response
// bodies never contain driver messages, stack traces or file paths.
const LOG_PREFIX = "[marina:error]";

function errorHandler(err, req, res, next) { // eslint-disable-line no-unused-vars
  const appStatus = Number.isInteger(err.status) && err.status >= 400 && err.status <= 599 ? err.status : 500;
  const serverError = appStatus >= 500;
  // Only app-raised 4xx errors carry a stable catalog code. Driver errors and
  // 5xx responses never echo err.code (which can be ERR_SQLITE_ERROR).
  const code = serverError ? "internal_error" : err.code || "request_invalid";
  if (serverError) {
    console.error(LOG_PREFIX, req.method, req.originalUrl, "-", err.message);
  }
  res.status(appStatus).json({
    error: code,
    detail: serverError ? "Something went wrong on our side." : err.message,
    request_id: req.id || null,
  });
}

module.exports = { errorHandler };
