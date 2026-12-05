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

from app.config import settings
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
    # REM-002 review M-20 (merged with upstream review F1): one guard, one
    # route-aware code — a streamed over-limit login body answers the SAME
    # PAYLOAD_TOO_LARGE the declared-Content-Length path always did (the old
    # guard hardcoded SUBMISSION_INVALID here).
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
    # M-20 (merged with upstream review F1): route-aware code on the streamed
    # path too (admin file uploads are not workspace-change bodies; the
    # generic PAYLOAD_TOO_LARGE applies).
    assert r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_chunked_workspace_patch_over_cap_keeps_submission_invalid(client):
    """The workspace route keeps its submission-contract code on the streamed
    transport too: _body_size_error_code's special case must hold whichever
    path sheds the body (upstream review F1). The declared transport already
    answers SUBMISSION_INVALID here; this pins the chunked path."""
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
    """Review F6: an over-cap declared body and a malformed Content-Length are
    shed by the inner BodyLimitMiddleware (REM-002 review M-20), and the
    raw ASGI envelope flows up through the request-context middleware, whose
    post-call_next header block applies _apply_security_headers to it — so
    the same logical failure carries the security-header baseline a normal
    response gets. The malformed Content-Length answers the catalog status
    for VALIDATION_ERROR (422, matching the ApiError envelope a handler
    would raise for bad input)."""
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
    # VALIDATION_ERROR's catalog status (422) — the guard emits the ApiError
    # envelope for the malformed header, matching what a handler raising
    # VALIDATION_ERROR returns (the old HTTP-layer shed hardcoded 400).
    assert malformed.status_code == 422, malformed.text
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
    """Streaming requests within the cap must not be falsely rejected.

    PR #71 review F4: the shared login is served by the PARTICIPANT app on
    this (public-origin) composite client and refuses staff credentials with
    AUTH_WRONG_PORTAL, so the streamed login uses a participant account —
    the transport behavior under test is portal-independent."""
    payload = json.dumps({"email": "p1.team1@example.com", "password": STAFF_PW}).encode()
    chunks = (payload[i : i + 1024] for i in range(0, len(payload), 1024))

    r = _post_chunked(client, "/v1/auth/login", chunks, "application/json")

    assert r.status_code == 200, r.text
    assert "access_token" in r.json()


def test_admin_upload_headroom_between_global_and_admin_cap_reaches_endpoint(client):
    """REM-002 review M-20: the admin challenge-file route's 640 KiB transport
    cap (512 KiB per file + multipart headroom) must actually be REACHABLE.
    The pre-fix outer guard used the plain 512 KiB global cap for this route,
    so any admin upload above 512 KiB was rejected by the transport before
    the route-aware cap applied — the headroom existed only on paper. A body
    between the two caps must pass the transport guard (the endpoint's own
    404 for the missing challenge proves it was reached)."""
    signed_in = login(client, "admin@example.com", STAFF_PW)
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {signed_in['access_token']}"})
    admin.post("/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()

    # A file of exactly the per-file cap (512 KiB): the endpoint accepts it
    # (its check is total > 512 KiB), but the multipart envelope pushes the
    # REQUEST body just OVER the 512 KiB global cap — the exact shape the
    # 640 KiB route headroom exists for.
    body_between_caps = b"a" * settings.max_body_bytes
    r = _post_chunked(
        admin,
        f"/v1/admin/challenges/{uuid.uuid4()}/files",
        _chunked_multipart(body_between_caps),
        "multipart/form-data; boundary=bhctf-boundary-test",
    )

    assert r.status_code != 413, r.text
    assert r.status_code == 404, r.text  # reached the endpoint; unknown challenge


def test_workspace_changes_over_limit_answers_submission_invalid_on_both_paths(client):
    """REM-002 review M-20: the workspace-change route keeps its contract code
    SUBMISSION_INVALID, and the DECLARED and STREAMED rejection paths now
    agree (pre-fix: the inner guard hardcoded SUBMISSION_INVALID for EVERY
    route, so a streamed over-limit login body answered SUBMISSION_INVALID
    while a declared one answered PAYLOAD_TOO_LARGE)."""
    import uuid as _uuid

    over = b"x" * (settings.workspace_max_bytes + 1)
    # Declared Content-Length path
    r1 = client.patch(
        f"/v1/workspaces/{_uuid.uuid4()}/changes",
        content=over,
        headers={"Content-Type": "application/json"},
    )
    assert r1.status_code == 413, r1.text
    assert r1.json()["error"]["code"] == "SUBMISSION_INVALID"
    # Streamed (chunked, no Content-Length) path: httpx omits Content-Length
    # for generator bodies.
    chunks = (over[i : i + 64 * 1024] for i in range(0, len(over), 64 * 1024))
    r2 = client.patch(f"/v1/workspaces/{_uuid.uuid4()}/changes", content=chunks)
    assert r2.status_code == 413, r2.text
    assert r2.json()["error"]["code"] == "SUBMISSION_INVALID"
