"""Test harness that wraps TestClient with the Option A call shape."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

from db.client import reset_db_for_test
from fastapi.testclient import TestClient
from main import create_app


class AppHarness:
    """A TestClient with explicit cookies, mirroring Option A's startApp()."""

    def __init__(self, *, raise_server_exceptions: bool = True) -> None:
        self.client = TestClient(create_app(), raise_server_exceptions=raise_server_exceptions)
        self.base = "http://testserver"

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self.client.close()

    def call(self, method: str, path: str, body: Any = None, cookie: str | None = None) -> Any:
        """Issue one request and return status/body/text/headers/setCookie."""
        # Option A's fetch has no cookie jar; every request carries only the
        # cookie the test passes explicitly.
        self.client.cookies.clear()
        headers = {}
        if cookie:
            headers["cookie"] = cookie
        kwargs: dict[str, Any] = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        response = self.client.request(method, path, **kwargs)
        set_cookies = response.headers.get_list("set-cookie")
        text = response.text
        try:
            data = json.loads(text) if text else None
        except json.JSONDecodeError:
            data = {"raw": text}
        return SimpleNamespace(
            status=response.status_code,
            body=data,
            text=text,
            headers=response.headers,
            setCookie=set_cookies[0] if set_cookies else "",
        )


def start_app(*, raise_server_exceptions: bool = True) -> AppHarness:
    """Reset the seeded in-memory database and boot a fresh application."""
    reset_db_for_test()
    return AppHarness(raise_server_exceptions=raise_server_exceptions)


_counter = 0


def reset_user_counter() -> None:
    """Start each test at Tester 1, like Node's per-file module isolation."""
    global _counter
    _counter = 0


def register_user(app: AppHarness, email: str | None = None) -> dict[str, Any]:
    """Register a fresh account and return its public user, cookie and email."""
    global _counter
    _counter += 1
    address = email or f"tester{_counter}@test.edu"
    response = app.call(
        "POST",
        "/api/auth/register",
        body={"email": address, "name": f"Tester {_counter}", "password": "correct-horse-1"},
    )
    assert response.status == 201, f"register failed: {response.status} {response.body}"
    return {"user": response.body["user"], "cookie": response.setCookie.split(";")[0], "email": address}


def cookie_max_age(set_cookie: str | None) -> int | None:
    """Return the integer after Max-Age= in a Set-Cookie header, or None."""
    match = re.search(r"Max-Age=(\d+)", set_cookie or "")
    return int(match.group(1)) if match else None
