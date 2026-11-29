"""Error envelope tests (Option A: test/integration/api/errors.test.js)."""

from __future__ import annotations

import json
import re
from http.middleware import error_handler

import pytest
from services import notes as notes_service

from test.helpers.http import start_app

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
BAD_COOKIE = "marina_sid=%; other=%zz"


def test_a_malformed_cookie_header_does_not_break_health_or_login() -> None:
    """One bad percent escape is dropped without failing the request."""
    app = start_app()
    try:
        health = app.call("GET", "/api/health", cookie=BAD_COOKIE)
        assert health.status == 200, "one bad percent escape must not 500 health"
        assert health.body["db"] == "ok"

        login = app.call(
            "POST",
            "/api/auth/login",
            cookie=BAD_COOKIE,
            body={"email": "nobody@test.edu", "password": "correct-horse-1"},
        )
        assert login.status == 401, "login falls through to credential checking"
        assert login.body["error"] == "bad_credentials"
    finally:
        app.close()


def test_every_error_envelope_carries_a_fresh_request_uuid() -> None:
    """Hand-built and centralized errors each get their own request id."""
    app = start_app()
    try:
        hand_built = app.call("GET", "/api/tags/999999/notes")
        assert hand_built.status == 404
        assert hand_built.body["error"] == "tag_not_found"
        assert UUID.match(hand_built.body["request_id"])

        central = app.call("GET", "/api/notes/7abc")
        assert central.status == 400
        assert central.body["error"] == "field_invalid"
        assert UUID.match(central.body["request_id"])
        assert central.body["request_id"] != hand_built.body["request_id"], "each request gets its own id"
    finally:
        app.close()


def test_5xx_responses_use_internal_error_and_hide_driver_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected service failure never exposes a driver code."""
    app = start_app(raise_server_exceptions=False)
    try:

        def boom(db: object, raw: object) -> None:
            error = RuntimeError("disk unavailable")
            error.code = "ERR_SQLITE_ERROR"
            raise error

        monkeypatch.setattr(notes_service, "list_notes", boom)
        monkeypatch.setattr(error_handler, "_log_server_error", lambda *args: None)
        response = app.call("GET", "/api/notes")
        assert response.status == 500
        assert response.body["error"] == "internal_error", "driver codes never reach the client"
        assert response.body["detail"] == "Something went wrong on our side."
        assert "ERR_SQLITE_ERROR" not in json.dumps(response.body)
        assert UUID.match(response.body["request_id"])
    finally:
        app.close()
