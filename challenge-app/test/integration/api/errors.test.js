"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp } = require("../../helpers/http");

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const BAD_COOKIE = "marina_sid=%; other=%zz";

test("a malformed Cookie header does not break health or login", async () => {
  const app = await startApp();
  try {
    const health = await app.call("GET", "/api/health", { cookie: BAD_COOKIE });
    assert.equal(health.status, 200, "one bad percent escape must not 500 health");
    assert.equal(health.body.db, "ok");

    const login = await app.call("POST", "/api/auth/login", {
      cookie: BAD_COOKIE,
      body: { email: "nobody@test.edu", password: "correct-horse-1" },
    });
    assert.equal(login.status, 401, "login falls through to credential checking");
    assert.equal(login.body.error, "bad_credentials");
  } finally {
    await app.close();
  }
});

test("every error envelope carries a fresh request UUID", async () => {
  const app = await startApp();
  try {
    const handBuilt = await app.call("GET", "/api/tags/999999/notes");
    assert.equal(handBuilt.status, 404);
    assert.equal(handBuilt.body.error, "tag_not_found");
    assert.match(handBuilt.body.request_id, UUID);

    const central = await app.call("GET", "/api/notes/7abc");
    assert.equal(central.status, 400);
    assert.equal(central.body.error, "field_invalid");
    assert.match(central.body.request_id, UUID);
    assert.notEqual(central.body.request_id, handBuilt.body.request_id, "each request gets its own id");
  } finally {
    await app.close();
  }
});

test("5xx responses use internal_error and hide driver codes", async () => {
  const app = await startApp();
  const notesService = require("../../../services/notes");
  const originalListNotes = notesService.listNotes;
  const originalConsoleError = console.error;
  notesService.listNotes = () => {
    const err = new Error("disk unavailable");
    err.code = "ERR_SQLITE_ERROR";
    throw err;
  };
  console.error = () => {};
  try {
    const res = await app.call("GET", "/api/notes");
    assert.equal(res.status, 500);
    assert.equal(res.body.error, "internal_error", "driver codes never reach the client");
    assert.equal(res.body.detail, "Something went wrong on our side.");
    assert.ok(!JSON.stringify(res.body).includes("ERR_SQLITE_ERROR"));
    assert.match(res.body.request_id, UUID);
  } finally {
    notesService.listNotes = originalListNotes;
    console.error = originalConsoleError;
    await app.close();
  }
});
