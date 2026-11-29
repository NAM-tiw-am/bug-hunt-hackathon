"""Rate-limit tests (Option A: test/integration/api/rate-limit.test.js)."""

from __future__ import annotations

import math
import re
from http.middleware.rate_limit import MAX_REQUESTS_PER_WINDOW, WINDOW_MS

from test.helpers.http import start_app

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def test_credential_endpoints_answer_429_with_a_retry_after_hint() -> None:
    """The login window eventually limits with a whole-second Retry-After."""
    app = start_app()
    try:
        body = {"email": "rate@test.edu", "password": "correct-horse-1"}
        limited = None
        for _ in range(MAX_REQUESTS_PER_WINDOW + 5):
            response = app.call("POST", "/api/auth/login", body=body)
            if response.status == 429:
                limited = response
                break
            assert response.status in (200, 401), f"unexpected status {response.status}"
        assert limited, "the window eventually rate limits"
        assert limited.body["error"] == "rate_limited"
        assert UUID.match(limited.body["request_id"])
        retry_after = limited.headers.get("retry-after")
        assert retry_after is not None
        value = int(retry_after)
        assert isinstance(value, int) and 0 < value <= math.ceil(WINDOW_MS / 1000), (
            "Retry-After is a positive whole-second hint"
        )
    finally:
        app.close()
