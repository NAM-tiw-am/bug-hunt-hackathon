"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp } = require("../../helpers/http");

test("audit pages return bounded slices and reject invalid bounds", async () => {
  const app = await startApp();
  try {
    const def = await app.call("GET", "/api/audit/pages");
    assert.equal(def.status, 200);
    assert.equal(def.body.first, 1);
    assert.equal(def.body.last, 3);
    assert.equal(def.body.total, 3);
    assert.equal(def.body.promise, "The upper bound is inclusive.");
    assert.deepEqual(
      def.body.rows.map((r) => r.seq),
      [1, 2]
    );

    const upper = await app.call("GET", "/api/audit/pages?first=3&last=4");
    assert.equal(upper.status, 200);
    assert.deepEqual(
      upper.body.rows.map((r) => r.seq),
      [3]
    );

    const reversed = await app.call("GET", "/api/audit/pages?first=3&last=1");
    assert.equal(reversed.status, 400);
    assert.equal(reversed.body.error, "field_invalid");

    const nonInt = await app.call("GET", "/api/audit/pages?first=abc");
    assert.equal(nonInt.status, 400);
    assert.equal(nonInt.body.error, "field_invalid");
  } finally {
    await app.close();
  }
});

test("audit schedule classifies rows against the timestamp boundary", async () => {
  const app = await startApp();
  try {
    const def = await app.call("GET", "/api/audit/schedule");
    assert.equal(def.status, 200);
    assert.equal(def.body.now, "2026-12-06T09:00:00.000Z");
    assert.equal(def.body.promise, "Campus deadlines are 23:59 IST.");
    assert.deepEqual(
      def.body.rows.map((r) => ({ id: r.id, status: r.status })),
      [
        { id: "library", status: "overdue" },
        { id: "lab", status: "on_time" },
      ]
    );

    const early = await app.call("GET", "/api/audit/schedule?now=2026-12-05T23:00:00.000Z");
    assert.equal(early.status, 200);
    assert.deepEqual(
      early.body.rows.map((r) => ({ id: r.id, status: r.status })),
      [
        { id: "library", status: "on_time" },
        { id: "lab", status: "on_time" },
      ]
    );

    const dateOnly = await app.call("GET", "/api/audit/schedule?now=2026-12-06");
    assert.equal(dateOnly.status, 200);
    assert.equal(dateOnly.body.rows[0].status, "on_time");

    const invalid = await app.call("GET", "/api/audit/schedule?now=not-a-timestamp");
    assert.equal(invalid.status, 400);
    assert.equal(invalid.body.error, "field_invalid");
  } finally {
    await app.close();
  }
});

test("audit digest tracks cursor, deduplication, and reset", async () => {
  const app = await startApp();
  try {
    const reset1 = await app.call("POST", "/api/audit/digest/reset");
    assert.equal(reset1.status, 200);
    assert.equal(reset1.body.reset, true);
    assert.equal(reset1.body.cursor, 0);
    assert.equal(reset1.body.outbox_count, 0);

    const unknown = await app.call("POST", "/api/audit/digest/run", {
      body: { event_id: "EV-99", title: "Unknown" },
    });
    assert.equal(unknown.status, 200);
    assert.equal(unknown.body.emitted, false);
    assert.equal(unknown.body.reason, "unknown_event");

    const first = await app.call("POST", "/api/audit/digest/run", {
      body: { event_id: "EV-1", title: "Library hours" },
    });
    assert.equal(first.status, 200);
    assert.equal(first.body.emitted, true);
    assert.equal(first.body.reason, "emitted");
    assert.equal(first.body.cursor, 1);

    const dup = await app.call("POST", "/api/audit/digest/run", {
      body: { event_id: "EV-1", title: "Library hours" },
    });
    assert.equal(dup.status, 200);
    assert.equal(dup.body.emitted, false);
    assert.equal(dup.body.reason, "duplicate");

    const retryAtCursor = await app.call("POST", "/api/audit/digest/run", {
      body: { event_id: "EV-1", title: "Library hours retry" },
    });
    assert.equal(retryAtCursor.status, 200);
    assert.equal(retryAtCursor.body.emitted, true);
    assert.equal(retryAtCursor.body.cursor, 2);

    const second = await app.call("POST", "/api/audit/digest/run", {
      body: { event_id: "EV-2", title: "Campus wifi maintenance" },
    });
    assert.equal(second.status, 200);
    assert.equal(second.body.emitted, true);
    assert.equal(second.body.cursor, 3);

    const behind = await app.call("POST", "/api/audit/digest/run", {
      body: { event_id: "EV-1", title: "Library hours stale" },
    });
    assert.equal(behind.status, 200);
    assert.equal(behind.body.emitted, false);
    assert.equal(behind.body.reason, "behind_cursor");

    const badInput = await app.call("POST", "/api/audit/digest/run", {
      body: { event_id: "X", title: "Y" },
    });
    assert.equal(badInput.status, 400);
    assert.equal(badInput.body.error, "field_invalid");

    const reset2 = await app.call("POST", "/api/audit/digest/reset");
    assert.equal(reset2.status, 200);
    assert.equal(reset2.body.outbox_count, 0);
  } finally {
    await app.close();
  }
});
