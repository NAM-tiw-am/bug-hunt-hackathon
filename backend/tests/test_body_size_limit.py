"""Streaming request-size enforcement (audit review finding 1).

The early Content-Length check in the HTTP middleware only sees requests that
declare a length. A chunked request without Content-Length used to bypass it
and be buffered in full by the endpoint before its own size check. The pure
ASGI BodyLimitMiddleware now counts streamed bytes against the route-aware
cap and aborts with the 413 envelope, for chunked and non-chunked bodies
alike.
"""

from __future__ import annotations

import json
import uuid

from conftest import STAFF_PW, login
from fastapi.testclient import TestClient


def _chunked_multipart(file_bytes: bytes, chunk_size: int = 64 * 1024):
    """Build a multipart/form-data body generator without a Content-Length."""
    boundary = "bhctf-boundary-test"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="big.py"\r\n'
        f"Content-Type: text/x-python\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    body = head + file_bytes + tail
    for i in range(0, len(body), chunk_size):
        yield body[i : i + chunk_size]


def _post_chunked(client: TestClient, url: str, chunks, content_type: str):
    """POST a generator body: httpx sends it chunked (no Content-Length)."""
    return client.post(url, content=chunks, headers={"Content-Type": content_type})


def test_chunked_body_over_global_cap_is_rejected_early(client):
    """A chunked JSON body above the global cap gets the 413 envelope."""
    big = json.dumps({"email": "x" * (600 * 1024) + "@example.com", "password": "nope"}).encode()
    chunks = (big[i : i + 64 * 1024] for i in range(0, len(big), 64 * 1024))

    r = _post_chunked(client, "/v1/auth/login", chunks, "application/json")

    assert r.status_code == 413, r.text
    body = r.json()["error"]
    # Same code the declared transport gets for this route (_body_size_error_code):
    # the streamed transport used to hardcode SUBMISSION_INVALID here, the exact
    # declared/chunked code split the review's F1 calls out.
    assert body["code"] == "PAYLOAD_TOO_LARGE"
    assert body["request_id"]
    assert r.headers["X-Request-Id"] == body["request_id"]


def test_chunked_admin_upload_over_cap_is_rejected_before_buffering(client):
    """The admin challenge-file route must not buffer an oversized chunked upload.

    The old code read the whole file into memory and checked 512 KiB only
    afterwards; a chunked request with no Content-Length bypassed the early
    middleware check entirely. The streaming counter must answer 413 while
    the body is still streaming - the endpoint's own 404 for a missing
    challenge would prove the endpoint had been reached.
    """
    signed_in = login(client, "admin@example.com", STAFF_PW)
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {signed_in['access_token']}"})
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    r = _post_chunked(
        admin,
        f"/v1/admin/challenges/{uuid.uuid4()}/files",
        _chunked_multipart(b"a" * (2 * 1024 * 1024)),
        "multipart/form-data; boundary=bhctf-boundary-test",
    )

    assert r.status_code == 413, r.text
    assert r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_chunked_workspace_patch_over_cap_keeps_submission_invalid(client):
    """The workspace route keeps its submission-contract code on the streamed
    transport too: _body_size_error_code's special case must hold whichever
    guard sheds the body (review F1). The declared transport already answers
    SUBMISSION_INVALID here via the HTTP guard; this pins the chunked path."""
    from app.config import settings

    chunks = (b"x" * (64 * 1024) for _ in range(settings.workspace_max_bytes // (64 * 1024) + 1))
    r = client.patch(
        "/v1/workspaces/00000000-0000-0000-0000-000000000000/changes",
        content=chunks,
        headers={"Content-Type": "application/json"},
    )

    assert r.status_code == 413, r.text
    assert r.json()["error"]["code"] == "SUBMISSION_INVALID"


def test_early_shed_413_and_400_carry_the_security_header_baseline(client):
    """Review F6: the early returns in request_context_middleware (declared
    over-cap 413, malformed Content-Length 400) previously returned before the
    post-call_next header block, so the same logical failure shipped without
    the security-header baseline a streamed 413 gets. Both paths now share
    _apply_security_headers."""
    from app.config import settings

    baseline = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    over = client.post(
        "/v1/auth/login",
        content=b" " * (settings.max_body_bytes + 1),
        headers={"Content-Type": "application/json"},
    )
    assert over.status_code == 413, over.text
    assert over.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    for name, value in baseline.items():
        assert over.headers[name] == value, name

    malformed = client.post(
        "/v1/auth/login",
        content=b"{}",
        headers={"Content-Type": "application/json", "Content-Length": "abc"},
    )
    assert malformed.status_code == 400, malformed.text
    assert malformed.json()["error"]["code"] == "VALIDATION_ERROR"
    for name, value in baseline.items():
        assert malformed.headers[name] == value, name


def test_admin_upload_over_cap_envelope_is_uniform_across_transports(client):
    """Review F1 closure evidence: a genuinely over-cap admin upload answers
    the SAME 413 envelope code and message whichever transport carries it --
    a declared Content-Length (shed by the HTTP guard) or a chunked stream
    (shed by the ASGI guards). Both used to disagree on the code."""
    signed_in = login(client, "admin@example.com", STAFF_PW)
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {signed_in['access_token']}"})
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    url = f"/v1/admin/challenges/{uuid.uuid4()}/files"
    over = b"x" * (640 * 1024 + 2)  # above max_admin_file_body_bytes (512 KiB + 128 KiB headroom)

    declared = admin.post(url, files={"file": ("over.js", over, "text/javascript")})
    assert declared.status_code == 413, declared.text

    chunked = admin.post(
        url,
        content=_chunked_multipart(over),
        headers={"Content-Type": "multipart/form-data; boundary=bhctf-boundary-test"},
    )
    assert chunked.status_code == 413, chunked.text

    declared_body = declared.json()["error"]
    chunked_body = chunked.json()["error"]
    assert declared_body["code"] == chunked_body["code"] == "PAYLOAD_TOO_LARGE"
    assert declared_body["message"] == chunked_body["message"]


def test_chunked_body_under_cap_is_processed_normally(client):
    """Streaming requests within the cap must not be falsely rejected."""
    payload = json.dumps({"email": "organizer@example.com", "password": STAFF_PW}).encode()
    chunks = (payload[i : i + 1024] for i in range(0, len(payload), 1024))

    r = _post_chunked(client, "/v1/auth/login", chunks, "application/json")

    assert r.status_code == 200, r.text
    assert "access_token" in r.json()
