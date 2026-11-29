"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp, registerUser, cookieMaxAge } = require("../../helpers/http");
const { openDb } = require("../../helpers/db");

test("register sets a week-long session cookie", async () => {
  const app = await startApp();
  try {
    const res = await app.call("POST", "/api/auth/register", {
      body: { email: "cookie@test.edu", name: "Cookie", password: "correct-horse-1" },
    });
    assert.equal(res.status, 201);
    const maxAge = cookieMaxAge(res.setCookie);
    assert.ok(maxAge !== null, "session cookie must carry Max-Age");
    assert.ok(maxAge >= 604800, `expected Max-Age >= 604800, got ${maxAge}`);
    assert.match(res.setCookie, /HttpOnly/);
  } finally {
    await app.close();
  }
});

test("register rejects duplicate emails with 409", async () => {
  const app = await startApp();
  try {
    const first = await app.call("POST", "/api/auth/register", {
      body: { email: "dup@test.edu", name: "Dup", password: "correct-horse-1" },
    });
    assert.equal(first.status, 201);
    const second = await app.call("POST", "/api/auth/register", {
      body: { email: "dup@test.edu", name: "Dup again", password: "correct-horse-1" },
    });
    assert.equal(second.status, 409);
    assert.equal(second.body.error, "email_taken");
  } finally {
    await app.close();
  }
});

test("register validates weak input", async () => {
  const app = await startApp();
  try {
    const weak = await app.call("POST", "/api/auth/register", {
      body: { email: "weak@test.edu", name: "Weak", password: "short" },
    });
    assert.equal(weak.status, 400);
    const badEmail = await app.call("POST", "/api/auth/register", {
      body: { email: "not-an-email", name: "Bad", password: "correct-horse-1" },
    });
    assert.equal(badEmail.status, 400);
  } finally {
    await app.close();
  }
});

test("login, me and logout round-trip", async () => {
  const app = await startApp();
  try {
    await app.call("POST", "/api/auth/register", {
      body: { email: "round@test.edu", name: "Round", password: "correct-horse-1" },
    });
    const bad = await app.call("POST", "/api/auth/login", {
      body: { email: "round@test.edu", password: "wrong-password" },
    });
    assert.equal(bad.status, 401);
    const login = await app.call("POST", "/api/auth/login", {
      body: { email: "round@test.edu", password: "correct-horse-1" },
    });
    assert.equal(login.status, 200);
    const cookie = login.setCookie.split(";")[0];
    const me = await app.call("GET", "/api/auth/me", { cookie });
    assert.equal(me.status, 200);
    assert.equal(me.body.user.email, "round@test.edu");
    const anon = await app.call("GET", "/api/auth/me");
    assert.equal(anon.status, 401);
    const out = await app.call("POST", "/api/auth/logout", { cookie });
    assert.equal(out.status, 204);
    const after = await app.call("GET", "/api/auth/me", { cookie });
    assert.equal(after.status, 401);
  } finally {
    await app.close();
  }
});

test("an expired session is rejected and its row is purged", async () => {
  const app = await startApp();
  try {
    const { cookie, user, email } = await registerUser(app);
    const db = openDb();
    const liveSessions = () =>
      db.prepare("SELECT count(*) AS n FROM sessions WHERE user_id = ?").get(user.id).n;
    const live = await app.call("GET", "/api/auth/me", { cookie });
    assert.equal(live.status, 200);
    assert.equal(liveSessions(), 1);

    const past = new Date(Date.now() - 1000).toISOString();
    db.prepare("UPDATE sessions SET expires_at = ? WHERE user_id = ?").run(past, user.id);
    // Do not probe with the expired cookie first: findSession purges expired
    // rows itself, which would hide a missing purge call on register/login.
    const registered = await app.call("POST", "/api/auth/register", {
      body: { email: "purge-register@test.edu", name: "Purge", password: "correct-horse-1" },
    });
    assert.equal(registered.status, 201);
    assert.equal(liveSessions(), 0, "register removes the expired session row");

    const expired = await app.call("GET", "/api/auth/me", { cookie });
    assert.equal(expired.status, 401);
    assert.equal(expired.body.error, "unauthorized");

    const firstLogin = await app.call("POST", "/api/auth/login", {
      body: { email, password: "correct-horse-1" },
    });
    assert.equal(firstLogin.status, 200);
    assert.equal(liveSessions(), 1, "login issues one fresh session");
    db.prepare("UPDATE sessions SET expires_at = ? WHERE user_id = ?").run(past, user.id);
    const secondLogin = await app.call("POST", "/api/auth/login", {
      body: { email, password: "correct-horse-1" },
    });
    assert.equal(secondLogin.status, 200);
    assert.equal(liveSessions(), 1, "login removes the expired session row before issuing a new one");
  } finally {
    await app.close();
  }
});
