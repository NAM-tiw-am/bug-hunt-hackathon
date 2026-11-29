"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp, registerUser } = require("../../helpers/http");

test("tags create, list, attach and list notes", async () => {
  const app = await startApp();
  try {
    const { cookie } = await registerUser(app);
    const created = await app.call("POST", "/api/tags", { cookie, body: { name: "midterm" } });
    assert.equal(created.status, 201);
    const dup = await app.call("POST", "/api/tags", { cookie, body: { name: "midterm" } });
    assert.equal(dup.status, 409);

    const attach = await app.call("POST", `/api/tags/${created.body.tag.id}/notes`, { cookie, body: { note_id: 2 } });
    assert.equal(attach.status, 201);
    const reattach = await app.call("POST", `/api/tags/${created.body.tag.id}/notes`, { cookie, body: { note_id: 2 } });
    assert.equal(reattach.status, 200, "re-attaching is idempotent");

    const list = await app.call("GET", "/api/tags");
    const midterm = list.body.tags.find((t) => t.name === "midterm");
    assert.equal(midterm.note_count, 1);
    const seeded = list.body.tags.find((t) => t.name === "cheatsheet");
    assert.equal(seeded.note_count, 2);
  } finally {
    await app.close();
  }
});

test("tag notes endpoint returns that tag's notes", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/tags/3/notes");
    assert.equal(res.status, 200);
    assert.equal(res.body.tag.name, "cheatsheet");
    assert.deepEqual(
      res.body.notes.map((n) => n.id).sort((a, b) => a - b),
      [2, 9],
      "the cheatsheet tag ships attached to notes 2 and 9"
    );
    const missing = await app.call("GET", "/api/tags/999/notes");
    assert.equal(missing.status, 404);
  } finally {
    await app.close();
  }
});

test("tag note ids are parsed strictly", async () => {
  const app = await startApp();
  try {
    for (const id of ["1e0", "2.0", "3abc"]) {
      const res = await app.call("GET", `/api/tags/${id}/notes`);
      assert.equal(res.status, 400, `${id} is not a canonical tag id`);
      assert.equal(res.body.error, "field_invalid");
    }
    const valid = await app.call("GET", "/api/tags/3/notes");
    assert.equal(valid.status, 200);
    assert.equal(valid.body.tag.id, 3);
  } finally {
    await app.close();
  }
});

test("attaching an unknown note answers 404 note_not_found", async () => {
  const app = await startApp();
  try {
    const { cookie } = await registerUser(app);
    const res = await app.call("POST", "/api/tags/3/notes", {
      cookie,
      body: { note_id: 99999 },
    });
    assert.equal(res.status, 404);
    assert.equal(res.body.error, "note_not_found");
    const malformed = await app.call("POST", "/api/tags/3/notes", {
      cookie,
      body: { note_id: "2abc" },
    });
    assert.equal(malformed.status, 400);
    assert.equal(malformed.body.error, "field_invalid");
  } finally {
    await app.close();
  }
});
