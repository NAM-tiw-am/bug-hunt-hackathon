"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp, registerUser, cookieMaxAge } = require("../../helpers/http");

// Smoke pass: the same API questions on a cold start and on a warm start
// (same process, already-seeded database) must get the same answers.
test("cold and warm starts answer identically", async () => {
  const app = await startApp();
  try {
    const coldHealth = await app.call("GET", "/api/health");
    assert.equal(coldHealth.status, 200);
    assert.equal(coldHealth.body.db, "ok");

    const coldNotes = await app.call("GET", "/api/notes");
    assert.equal(coldNotes.status, 200);
    assert.equal(coldNotes.body.notes.length, 12);

    const { cookie, email, user } = await registerUser(app);
    const mine = await app.call("GET", "/api/notes/mine", { cookie });
    assert.equal(mine.status, 200);
    assert.equal(mine.body.notes.length, 0);
    assert.ok(user.id > 3, "seeded users come first");

    // Warm start: the same app process, data already on disk in memory.
    // uptime_s has one-second granularity, so compare every other field
    // exactly and allow uptime_s to cross at most one boundary.
    const warmHealth = await app.call("GET", "/api/health");
    assert.equal(warmHealth.status, 200);
    const { uptime_s: coldUptime, ...coldStable } = coldHealth.body;
    const { uptime_s: warmUptime, ...warmStable } = warmHealth.body;
    assert.deepEqual(warmStable, coldStable, "all stable health fields match across a warm start");
    assert.ok(
      Number.isInteger(coldUptime) && Number.isInteger(warmUptime) && coldUptime >= 0 && warmUptime >= 0,
      "uptime_s is a non-negative integer"
    );
    assert.ok(Math.abs(warmUptime - coldUptime) <= 1, "uptime_s crosses at most one second boundary");
    const warmNotes = await app.call("GET", "/api/notes");
    assert.equal(warmNotes.body.notes.length, 12);
    const warmLogin = await app.call("POST", "/api/auth/login", {
      body: { email, password: "correct-horse-1" },
    });
    assert.equal(warmLogin.status, 200);
    assert.ok(cookieMaxAge(warmLogin.setCookie) >= 604800);
  } finally {
    await app.close();
  }
});
