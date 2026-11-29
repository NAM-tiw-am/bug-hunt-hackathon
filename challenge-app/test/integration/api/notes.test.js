"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp, registerUser } = require("../../helpers/http");
const { openDb } = require("../../helpers/db");

test("note list honors the default page size", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/notes");
    assert.equal(res.status, 200);
    assert.equal(res.body.notes.length, 12, "the campus seed ships twelve notes");
    assert.equal(res.body.notes[0].id, 12, "default order is newest first");
  } finally {
    await app.close();
  }
});

test("note payloads carry the author block", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/notes");
    const note = res.body.notes[0];
    assert.equal(typeof note.author_name, "string", "author_name must be a plain string field");
    assert.equal(note.author_name, "Mira Chen");
  } finally {
    await app.close();
  }
});

test("subject filter returns only that subject", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/notes?subject=networks");
    assert.equal(res.status, 200);
    assert.equal(res.body.notes.length, 3);
    for (const note of res.body.notes) {
      assert.equal(note.subject, "networks");
    }
  } finally {
    await app.close();
  }
});

test("sort by title asc starts alphabetically", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/notes?sort=title&order=asc");
    assert.equal(res.body.notes[0].title, "Container networking basics");
    const res2 = await app.call("GET", "/api/notes?sort=title");
    assert.equal(res2.body.notes[0].title, "Why B-trees beat linear scans");
  } finally {
    await app.close();
  }
});

test("create, list mine, edit and delete round-trip", async () => {
  const app = await startApp();
  try {
    const { cookie } = await registerUser(app);
    const created = await app.call("POST", "/api/notes", {
      cookie,
      body: { title: "Hello world", body: "first body", subject: "networks" },
    });
    assert.equal(created.status, 201);
    const mine = await app.call("GET", "/api/notes/mine", { cookie });
    assert.equal(mine.status, 200);
    assert.equal(mine.body.notes.length, 1, "a created note appears in its author's list");
    assert.equal(mine.body.notes[0].author_id, created.body.note.author_id);

    const edited = await app.call("PUT", `/api/notes/${created.body.note.id}`, {
      cookie,
      body: { title: "Hello edited", body: "second body", subject: "networks" },
    });
    assert.equal(edited.status, 200);
    assert.ok(
      new Date(edited.body.note.updated_at).getTime() > new Date(edited.body.note.created_at).getTime(),
      "an edit stamps updated_at strictly after created_at"
    );

    const others = await app.call("DELETE", `/api/notes/${created.body.note.id}`);
    assert.equal(others.status, 401, "deleting needs a session");
    const removed = await app.call("DELETE", `/api/notes/${created.body.note.id}`, { cookie });
    assert.equal(removed.status, 204);
    const gone = await app.call("GET", `/api/notes/${created.body.note.id}`);
    assert.equal(gone.status, 404);
  } finally {
    await app.close();
  }
});

test("an edit stamps last edited after creation", async () => {
  const app = await startApp();
  try {
    const db = openDb();
    const queries = require("../../../db/queries/notes.js");
    const updated = queries.updateNote(db, {
      id: 1,
      author_id: 2,
      title: "Why B-trees beat linear scans (rev)",
      body: "updated body",
      subject: "databases",
    });
    assert.ok(updated, "the seeded author can edit note 1");
    const res = await app.call("GET", "/api/notes/1");
    assert.ok(res.body.note.updated_at !== undefined, "updated_at present after an edit");
    assert.ok(
      new Date(res.body.note.updated_at).getTime() > new Date(res.body.note.created_at).getTime(),
      "updated_at strictly after created_at"
    );
  } finally {
    await app.close();
  }
});

test("notes cannot be edited by anyone but the author", async () => {
  const app = await startApp();
  try {
    const a = await registerUser(app);
    const b = await registerUser(app);
    const created = await app.call("POST", "/api/notes", {
      cookie: a.cookie,
      body: { title: "Mine", body: "mine", subject: "systems" },
    });
    const hijack = await app.call("PUT", `/api/notes/${created.body.note.id}`, {
      cookie: b.cookie,
      body: { title: "Hacked", body: "nope", subject: "systems" },
    });
    assert.equal(hijack.status, 404);
    const still = await app.call("GET", `/api/notes/${created.body.note.id}`);
    assert.equal(still.body.note.title, "Mine");
  } finally {
    await app.close();
  }
});

test("page two returns the next disjoint slice", async () => {
  const app = await startApp();
  try {
    const all = await app.call("GET", "/api/notes?limit=100");
    assert.equal(all.status, 200);
    const orderedIds = all.body.notes.map((n) => n.id);
    assert.ok(orderedIds.length >= 4, "the seed has at least two full pages");

    const first = await app.call("GET", "/api/notes?limit=2&page=1");
    const second = await app.call("GET", "/api/notes?limit=2&page=2");
    assert.equal(first.status, 200);
    assert.equal(second.status, 200);
    const firstIds = first.body.notes.map((n) => n.id);
    const secondIds = second.body.notes.map((n) => n.id);
    assert.equal(firstIds.length, 2);
    assert.equal(secondIds.length, 2);
    assert.deepEqual(firstIds, orderedIds.slice(0, 2), "page one follows the default order");
    assert.deepEqual(secondIds, orderedIds.slice(2, 4), "page two is the next slice of that order");
    assert.equal(new Set([...firstIds, ...secondIds]).size, 4, "the pages do not overlap");
    assert.equal(first.body.page.offset, 0);
    assert.equal(second.body.page.offset, 2);
  } finally {
    await app.close();
  }
});

test("an oversized page number returns an empty page", async () => {
  const app = await startApp();
  try {
    const res = await app.call("GET", "/api/notes?limit=2&page=100000000000000000000");
    assert.equal(res.status, 200);
    assert.deepEqual(res.body.notes, []);
    assert.ok(Number.isSafeInteger(res.body.page.offset), "the offset stays bindable by SQLite");
  } finally {
    await app.close();
  }
});

test("note ids are parsed strictly", async () => {
  const app = await startApp();
  try {
    for (const id of ["1.5", "7abc"]) {
      const res = await app.call("GET", `/api/notes/${id}`);
      assert.equal(res.status, 400, `${id} is not a canonical note id`);
      assert.equal(res.body.error, "field_invalid");
    }
  } finally {
    await app.close();
  }
});

test("title sort is case-insensitive with an id tie-break", async () => {
  const app = await startApp();
  try {
    const { cookie } = await registerUser(app);
    const created = await app.call("POST", "/api/notes", {
      cookie,
      body: { title: "subnetting cheatsheet", body: "lowercase copy", subject: "networks" },
    });
    assert.equal(created.status, 201);
    const res = await app.call("GET", "/api/notes?sort=title&order=asc&limit=100");
    const titles = res.body.notes.map((n) => n.title.toLowerCase());
    for (let i = 1; i < titles.length; i += 1) {
      assert.ok(titles[i - 1] <= titles[i], "titles are ordered case-insensitively");
    }
    const tied = res.body.notes.filter((n) => n.title.toLowerCase() === "subnetting cheatsheet");
    assert.deepEqual(
      tied.map((n) => n.id),
      [2, created.body.note.id],
      "equal titles break ties by ascending id"
    );
  } finally {
    await app.close();
  }
});

test("a non-owner cannot delete someone else's note", async () => {
  const app = await startApp();
  try {
    const a = await registerUser(app);
    const b = await registerUser(app);
    const created = await app.call("POST", "/api/notes", {
      cookie: a.cookie,
      body: { title: "Private", body: "body", subject: "systems" },
    });
    assert.equal(created.status, 201);
    const hijack = await app.call("DELETE", `/api/notes/${created.body.note.id}`, { cookie: b.cookie });
    assert.equal(hijack.status, 404);
    assert.equal(hijack.body.error, "note_not_found");
    const still = await app.call("GET", `/api/notes/${created.body.note.id}`);
    assert.equal(still.status, 200, "the note survives a non-owner delete");
  } finally {
    await app.close();
  }
});
