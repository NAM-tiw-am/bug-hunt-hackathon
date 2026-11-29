"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp, registerUser } = require("../../helpers/http");
const { openDb } = require("../../helpers/db");

test("keyword search matches titles and bodies", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/search?q=journaling");
    assert.equal(res.status, 200);
    assert.equal(res.body.results.length, 1);
    assert.match(res.body.results[0].title, /Journaling/);
    const broad = await app.call("GET", "/api/search?q=net");
    assert.deepEqual(
      broad.body.results.map((row) => row.id).sort((a, b) => a - b),
      [2, 10],
      "'net' reaches Subnetting (2) and Container networking (10)"
    );
  } finally {
    await app.close();
  }
});

// Strict on purpose: this check stays honest even if the unit suite
// silently starts blessing whatever buildLikePattern currently does.
test("search by prefix returns seeded rows", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/search?q=subnet");
    assert.equal(res.status, 200);
    assert.ok(
      res.body.results.some((row) => /subnet/i.test(row.title)),
      "a prefix of a seeded title must find that note"
    );
    const partial = await app.call("GET", "/api/search?q=normal");
    assert.equal(partial.body.results.length, 1);
    assert.match(partial.body.results[0].title, /Normal forms/);
  } finally {
    await app.close();
  }
});

test("tied search results break ties by ascending id", async () => {
  const app = await startApp();
  const db = openDb();
  try {
    const { cookie } = await registerUser(app);
    const ids = [];
    for (const title of ["Tiebreak probe", "Tiebreak probe"]) {
      const created = await app.call("POST", "/api/notes", {
        cookie,
        body: { title, body: "body", subject: "systems" },
      });
      assert.equal(created.status, 201);
      ids.push(created.body.note.id);
    }
    // This access path returns tied rows in descending id order unless the
    // search query adds its own ascending id tie-break.
    db.exec("CREATE INDEX search_tiebreak_probe ON notes (created_at DESC, id DESC)");
    const tiedAt = "2026-11-28T09:00:00.000Z";
    db.prepare("UPDATE notes SET created_at = ? WHERE id IN (?, ?)").run(tiedAt, ids[0], ids[1]);
    const res = await app.call("GET", "/api/search?q=Tiebreak");
    assert.equal(res.status, 200);
    assert.deepEqual(
      res.body.results.map((note) => note.id),
      [...ids].sort((a, b) => a - b),
      "rows with the same sort key come back in ascending id order"
    );
  } finally {
    db.exec("DROP INDEX IF EXISTS search_tiebreak_probe");
    await app.close();
  }
});

test("search requires at least two characters", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/search?q=n");
    assert.equal(res.status, 400);
    assert.equal(res.body.error, "q_too_short");
    const missing = await app.call("GET", "/api/search");
    assert.equal(missing.status, 400);
  } finally {
    await app.close();
  }
});

test("search respects the subject filter", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/search?q=normal&subject=databases");
    assert.equal(res.status, 200);
    assert.equal(res.body.results.length, 1);
    assert.equal(res.body.results[0].subject, "databases");
    assert.match(res.body.results[0].title, /Normal forms/);
  } finally {
    await app.close();
  }
});

test("search matches LIKE metacharacters literally through the API", async () => {
  const app = await startApp();
  try {
    const { cookie } = await registerUser(app);
    const literal = await app.call("POST", "/api/notes", {
      cookie,
      body: { title: "Alpha_100% lab", body: "body", subject: "systems" },
    });
    const wildcard = await app.call("POST", "/api/notes", {
      cookie,
      body: { title: "AlphaX100Y lab", body: "body", subject: "systems" },
    });
    assert.equal(literal.status, 201);
    assert.equal(wildcard.status, 201);
    const res = await app.call("GET", `/api/search?q=${encodeURIComponent("Alpha_100%")}`);
    assert.equal(res.status, 200);
    assert.deepEqual(
      res.body.results.map((n) => n.id),
      [literal.body.note.id],
      "underscore and percent are matched literally, not as wildcards"
    );
  } finally {
    await app.close();
  }
});
