"""Request body size enforcement across declared and streamed bodies."""

from __future__ import annotations

import asyncio
import json

from app.config import settings
from app.main import BodySizeLimitMiddleware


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
    asyncio.run(BodySizeLimitMiddleware(inner)(scope, receive, send))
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
