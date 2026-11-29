"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { startApp } = require("../../helpers/http");
const { MAX_REQUESTS_PER_WINDOW, WINDOW_MS } = require("../../../http/middleware/rate-limit");

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// This file owns its process, so the module-level limiter bucket starts empty.
test("credential endpoints answer 429 with a Retry-After hint", async () => {
  const app = await startApp();
  try {
    const body = { email: "rate@test.edu", password: "correct-horse-1" };
    let limited = null;
    for (let i = 0; i < MAX_REQUESTS_PER_WINDOW + 5; i += 1) {
      const res = await app.call("POST", "/api/auth/login", { body });
      if (res.status === 429) {
        limited = res;
        break;
      }
      assert.ok(res.status === 200 || res.status === 401, `unexpected status ${res.status}`);
    }
    assert.ok(limited, "the window eventually rate limits");
    assert.equal(limited.body.error, "rate_limited");
    assert.match(limited.body.request_id, UUID);
    const retryAfter = Number(limited.headers.get("retry-after"));
    assert.ok(
      Number.isInteger(retryAfter) && retryAfter > 0 && retryAfter <= Math.ceil(WINDOW_MS / 1000),
      "Retry-After is a positive whole-second hint"
    );
  } finally {
    await app.close();
  }
});
