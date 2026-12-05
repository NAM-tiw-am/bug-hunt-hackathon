"""Request body size enforcement across declared and streamed bodies."""

from __future__ import annotations

import asyncio
import json

import pytest
from app.config import settings
from app.http_stack import BodyLimitMiddleware


def _run_middleware(headers, chunks, *, path: str = "/v1/auth/login"):
    messages = []
    captured = {}

    async def receive():
        if chunks:
            body = chunks.pop(0)
            return {"type": "http.request", "body": body, "more_body": bool(chunks)}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    async def inner(_scope, inner_receive, inner_send):
        body = bytearray()
        while True:
            message = await inner_receive()
            body.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break
        captured["body"] = bytes(body)
        await inner_send({"type": "http.response.start", "status": 200, "headers": []})
        await inner_send({"type": "http.response.body", "body": b"ok"})

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("testclient", 1234),
        "server": ("testserver", 80),
    }
    asyncio.run(BodyLimitMiddleware(inner)(scope, receive, send))
    return messages, captured


def _response(messages):
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body


def _assert_envelope(status, headers, raw, code):
    body = json.loads(raw)
    assert status in (413, 422)
    assert body["error"]["code"] == code
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "request_id", "details"}
    assert headers[b"x-request-id"] == body["error"]["request_id"].encode()


def test_under_limit_body_reaches_handler():
    messages, captured = _run_middleware([], [b"small-body"])

    status, _, raw = _response(messages)
    assert status == 200
    assert raw == b"ok"
    assert captured["body"] == b"small-body"


def test_boundary_limit_body_reaches_handler():
    messages, captured = _run_middleware([], [b"x" * settings.max_body_bytes])

    status, _, _ = _response(messages)
    assert status == 200
    assert len(captured["body"]) == settings.max_body_bytes


def test_declared_oversized_body_is_rejected_without_reading():
    declared = str(settings.max_body_bytes + 1).encode()
    messages, captured = _run_middleware([(b"content-length", declared)], [])

    status, headers, body = _response(messages)
    _assert_envelope(status, headers, body, "PAYLOAD_TOO_LARGE")
    assert "body" not in captured


def test_chunked_body_over_limit_is_rejected_without_buffering_all_chunks():
    chunks = [b"x" * settings.max_body_bytes, b"y"]
    messages, captured = _run_middleware([], chunks)

    status, headers, body = _response(messages)
    _assert_envelope(status, headers, body, "PAYLOAD_TOO_LARGE")
    assert "body" not in captured


def test_missing_content_length_still_enforces_stream_limit():
    messages, captured = _run_middleware([(b"transfer-encoding", b"chunked")], [b"z" * (settings.max_body_bytes + 1)])

    status, headers, body = _response(messages)
    _assert_envelope(status, headers, body, "PAYLOAD_TOO_LARGE")
    assert "body" not in captured


def test_malformed_content_length_uses_error_envelope():
    messages, captured = _run_middleware([(b"content-length", b"not-a-number")], [])

    status, headers, body = _response(messages)
    _assert_envelope(status, headers, body, "VALIDATION_ERROR")
    assert "body" not in captured


def test_streamed_over_limit_reuses_outer_request_id():
    """Request-id correlation: when the outer middleware has already stamped a
    request_id into scope["state"], the streamed 413 envelope must carry the
    SAME id (the X-Request-Id header the outer middleware sets and the server
    logs use), not a freshly minted one."""
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"z" * (settings.max_body_bytes + 1), "more_body": False}

    async def send(message):
        messages.append(message)

    async def inner(_scope, inner_receive, inner_send):
        while True:
            message = await inner_receive()
            if not message.get("more_body", False):
                break
        await inner_send({"type": "http.response.start", "status": 200, "headers": []})
        await inner_send({"type": "http.response.body", "body": b"ok"})

    # Emulate the outer request_context_middleware having run first: it
    # stores the id in scope["state"]["request_id"] before the ASGI guard.
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/auth/login",
        "raw_path": b"/v1/auth/login",
        "query_string": b"",
        "headers": [(b"transfer-encoding", b"chunked")],
        "client": ("testclient", 1234),
        "server": ("testserver", 80),
        "state": {"request_id": "outer-middleware-id"},
    }
    asyncio.run(BodyLimitMiddleware(inner)(scope, receive, send))
    status, headers, body = _response(messages)
    _assert_envelope(status, headers, body, "PAYLOAD_TOO_LARGE")
    # The envelope's request_id (and the x-request-id header the middleware
    # re-injects) must be the outer middleware's id, not a fresh uuid.
    assert b"outer-middleware-id" in dict(headers).get(b"x-request-id", b"")


def test_response_started_guard_prevents_double_response():
    """If a future route ever starts its response before the body limit fires,
    the guard must not emit a second (illegal) response start; the original
    _BodyTooLarge propagates instead."""
    from app.http_stack import BodyLimitMiddleware, _BodyTooLarge

    async def receive():
        return {"type": "http.request", "body": b"z" * (settings.max_body_bytes + 1), "more_body": False}

    sent = []

    async def send(message):
        sent.append(message)

    async def inner(_scope, inner_receive, inner_send):
        # Pathological app: answers FIRST, then keeps reading the body.
        await inner_send({"type": "http.response.start", "status": 200, "headers": []})
        await inner_send({"type": "http.response.body", "body": b"ok"})
        await inner_receive()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/auth/login",
        "raw_path": b"/v1/auth/login",
        "query_string": b"",
        "headers": [(b"transfer-encoding", b"chunked")],
        "client": ("testclient", 1234),
        "server": ("testserver", 80),
    }
    with pytest.raises(_BodyTooLarge):
        asyncio.run(BodyLimitMiddleware(inner)(scope, receive, send))
    # Exactly one response start reached the server, from the app itself.
    starts = [m for m in sent if m["type"] == "http.response.start"]
    assert len(starts) == 1 and starts[0]["status"] == 200


def test_body_too_large_is_base_exception_on_purpose():
    """The short-circuit must stay a BaseException: FastAPI's request handler
    wraps body parsing in a broad ``except Exception`` that would otherwise
    convert the guard's stop into a 400 before the middleware can answer 413
    (the docstring on the class spells this out). The historical duplicate
    ``_BodyTooLarge(Exception)`` definition made which class was live depend
    on definition order (review F5); with a single definition left, this pins
    that choice so a reintroduced Exception variant cannot silently win."""
    # REM-002 Wave 4: the guard moved from the retired app/main.py shim into
    # app.http_stack.py (the split apps share one stack), so the pin targets
    # the live module.
    import app.http_stack as http_stack

    assert not issubclass(http_stack._BodyTooLarge, Exception)


def test_normal_request_processing_is_preserved(client):
    payload = {"email": "nobody@example.com", "password": "not-a-real-password"}
    response = client.post("/v1/auth/login", json=payload)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    assert response.headers["X-Request-Id"]


def test_exact_limit_json_body_is_not_rejected_by_cap(client):
    payload = json.dumps({"email": "nobody@example.com", "password": "not-a-real-password"})
    body = payload.encode() + b" " * (settings.max_body_bytes - len(payload.encode()))

    response = client.post("/v1/auth/login", content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"


def test_oversized_json_body_uses_catalog_error(client):
    body = b" " * (settings.max_body_bytes + 1)

    response = client.post("/v1/auth/login", content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert response.headers["X-Request-Id"]
