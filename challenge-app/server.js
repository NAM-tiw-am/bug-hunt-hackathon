"use strict";

const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const express = require("express");
const CONFIG = require("./config/default");
const { version: assetVersion } = require("./package.json");
const env = require("./config/env");
const { openDb, closeDb } = require("./db/client");
const { seedIfEmpty } = require("./db/seeds/campus");
const { sessionMiddleware } = require("./http/middleware/session");
const { errorHandler } = require("./http/middleware/error-handler");
const authRouter = require("./http/routes/auth");
const notesRouter = require("./http/routes/notes");
const searchRouter = require("./http/routes/search");
const commentsRouter = require("./http/routes/comments");
const tagsRouter = require("./http/routes/tags");
const bookmarksRouter = require("./http/routes/bookmarks");
const profileRouter = require("./http/routes/profile");
const adminRouter = require("./http/routes/admin");
const auditRouter = require("./http/routes/audit");
const healthRouter = require("./http/routes/health");
const { startWorker } = require("./workers/digest");

function createApp() {
  const db = openDb();
  seedIfEmpty(db);
  const app = express();
  app.disable("x-powered-by");
  // Every request, including ones rejected before routing, carries an id so
  // the error envelope can echo it back to the caller.
  app.use((req, _res, next) => {
    req.id = crypto.randomUUID();
    next();
  });
  app.use(express.json({ limit: CONFIG.jsonBodyLimitBytes }));
  // Versioned asset URLs bust caches when package.json changes. Serve the
  // HTML shells with the token replaced before the static handler sees them.
  app.use((req, res, next) => {
    if (req.method !== "GET" && req.method !== "HEAD") {
      return next();
    }
    const file =
      req.path === "/admin" || req.path === "/admin.html"
        ? "admin.html"
        : req.path === "/" || req.path === "/index.html"
          ? "index.html"
          : null;
    if (!file) {
      return next();
    }
    const html = fs
      .readFileSync(path.join(__dirname, "public", file), "utf8")
      .split("__ASSET_VERSION__")
      .join(assetVersion);
    res.type("html").send(html);
  });
  app.use(express.static(path.join(__dirname, "public")));
  app.use(sessionMiddleware);
  app.use("/api/auth", authRouter);
  app.use("/api/notes", notesRouter);
  app.use("/api/search", searchRouter);
  app.use("/api/comments", commentsRouter);
  app.use("/api/tags", tagsRouter);
  app.use("/api/bookmarks", bookmarksRouter);
  app.use("/api/profile", profileRouter);
  app.use("/api/admin", adminRouter);
  app.use("/api/audit", auditRouter);
  app.use("/api/health", healthRouter);
  app.get("/admin", (req, res) => {
    res.sendFile(path.join(__dirname, "public", "admin.html"));
  });
  app.use((req, res) => {
    res.status(404).json({ error: "not_found", detail: "No such route.", request_id: req.id });
  });
  app.use(errorHandler);
  return app;
}

if (require.main === module) {
  const server = createApp().listen(env.port, env.host, () => {
    console.log(`Marina listening on http://${env.host}:${env.port}`);
  });
  server.on("error", (err) => {
    console.error("[marina:server]", err.message);
    closeDb();
    process.exitCode = 1;
  });
  const worker = startWorker(env.digestIntervalSeconds);
  let shuttingDown = false;
  function shutdown() {
    if (shuttingDown) {
      return;
    }
    shuttingDown = true;
    clearInterval(worker);
    // Stop accepting new work and drop live sockets so close() can finish.
    const fallback = setTimeout(() => {
      closeDb();
      process.exit(0);
    }, 5000);
    fallback.unref();
    server.close(() => {
      clearTimeout(fallback);
      closeDb();
      process.exit(0);
    });
    if (typeof server.closeAllConnections === "function") {
      server.closeAllConnections();
    }
  }
  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);
}

module.exports = { createApp };
