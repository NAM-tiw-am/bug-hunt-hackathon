#!/usr/bin/env python3
"""Compare the observable HTTP behaviour of the two Marina challenge apps.

Option A (``challenge-app/``, Node/Express) is the oracle. Option B
(``challenge-app-option-b/``, FastAPI) is replayed against the same fixed
scenario. Both servers run on distinct loopback ports with distinct temporary
SQLite databases; nothing is read from the participant API, ``organizer/`` or
the network.

What is compared verbatim
-------------------------
* HTTP status codes.
* Error codes and human detail strings (no fuzzy matching).
* JSON field names, presence/omission, scalar values and array ordering.
* Counts (notes_total, comment_count, bookmark_count, limit, offset, ...).
* Selected response headers: media type, Set-Cookie attributes in order,
  Allow, X-RateLimit-Remaining, Retry-After, Location and absence of
  X-Powered-By.
* Static asset status plus byte length for index.html, app.js and styles.css.

What is normalized before comparison (genuinely volatile only)
-------------------------------------------------------------
* ``request_id`` and any entity identifier key (``id``, ``note_id``,
  ``author_id``, ``recipient_id``, ``target_id``, ``user_id``, ``comment_id``,
  ``tag_id``, ``bookmark_id``, ``session_id``) become ``<ID>``. Newly inserted
  rows can legitimately get different integer ids in the two processes.
* Timestamp-like keys (``created_at``, ``updated_at``, ``bookmarked_at``,
  ``period_start``, ``period_end``, ``expires_at``, any ``*_at`` key) and
  ``uptime_s`` become ``<TIME>``. Wall-clock creation time and process uptime
  are not part of the contract.
* The opaque ``marina_sid`` value inside Set-Cookie becomes ``<SID>``; every
  cookie attribute (name, Path, HttpOnly, SameSite, Max-Age, order) is still
  compared exactly.
* Header names are lowercased. The response ``Date`` and ``Content-Length``
  headers are ignored because they are transport metadata, not app contract.

The normalization is deliberately narrow: it never rewrites status codes,
error envelopes, counts, booleans, array order or field presence.

Usage::

    python3 scripts/check_challenge_parity.py

Exit status is 0 only when every scenario step matches.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# Tree selection: the clean sources by default; set MARINA_PARITY_APP_A /
# MARINA_PARITY_APP_B to certify the generated injected trees against each
# other (the scenario and comparisons stay identical either way).
APP_A = Path(os.environ.get("MARINA_PARITY_APP_A") or ROOT / "challenge-app")
APP_B = Path(os.environ.get("MARINA_PARITY_APP_B") or ROOT / "challenge-app-option-b")
VENV_PYTHON = ROOT / "backend" / ".venv" / "bin" / "python"
MAX_MISMATCHES = 12
STARTUP_ATTEMPTS = 80
STARTUP_DELAY_S = 0.25

# Keys whose values are generated per run. Count keys are intentionally absent.
ID_KEYS = frozenset(
    {
        "id",
        "author_id",
        "note_id",
        "comment_id",
        "tag_id",
        "user_id",
        "recipient_id",
        "target_id",
        "bookmark_id",
        "session_id",
        "request_id",
    }
)
TIME_KEYS = frozenset(
    {"created_at", "updated_at", "bookmarked_at", "period_start", "period_end", "expires_at", "uptime_s"}
)

# Headers that are part of the observable app contract. Date and Content-Length
# are transport metadata and are excluded on purpose.
HEADER_KEYS = (
    "content-type",
    "set-cookie",
    "allow",
    "x-ratelimit-remaining",
    "retry-after",
    "location",
    "x-powered-by",
)
SID_RE = re.compile(r"(marina_sid=)[^;]+")

JsonExtractor = Callable[[Any, "View"], Any]


@dataclass
class View:
    """One HTTP response reduced to the fields the harness compares."""

    status: int
    body: Any
    headers: dict[str, str]
    set_cookies: tuple[str, ...]
    body_bytes: bytes


@dataclass
class Case:
    """One step of the fixed scenario, replayed against both apps."""

    name: str
    method: str = "GET"
    path: str | Callable[[dict[str, Any]], str] = "/"
    body: Any = None
    cookie: str | None = None  # "@key" reads ctx[key]; anything else is literal
    headers: dict[str, str] | None = None
    compare: str = "json"  # "json" or "bytes" (static assets)
    capture: dict[str, JsonExtractor] = field(default_factory=dict)
    action: Callable[[dict[str, Any], Path], None] | None = None


def make_admin(email: str) -> Callable[[dict[str, Any], Path], None]:
    """Build a scenario action that promotes a freshly registered user.

    Tests use the same direct-DB technique. Sessions resolve ``is_admin`` from
    the users table on every request, so the next request sees the promotion.
    """

    def apply(_ctx: dict[str, Any], db_path: Path) -> None:
        connection = sqlite3.connect(db_path, timeout=5.0)
        try:
            connection.execute("UPDATE users SET is_admin = 1 WHERE email = ?", (email,))
            connection.commit()
        finally:
            connection.close()

    return apply


def build_scenario() -> list[Case]:
    """Return the fixed, ordered scenario shared by both applications."""
    user_email = "parity-user@test.edu"
    admin_email = "parity-admin@test.edu"
    cases: list[Case] = []

    def add(case: Case) -> None:
        cases.append(case)

    # Cold start, static shells and assets.
    add(Case("cold-start health", "GET", "/api/health"))
    add(Case("static index.html length", "GET", "/", compare="bytes"))
    add(Case("static /index.html length", "GET", "/index.html", compare="bytes"))
    add(Case("static app.js length", "GET", "/app.js", compare="bytes"))
    add(Case("static styles.css length", "GET", "/styles.css", compare="bytes"))
    add(Case("HEAD index.html", "HEAD", "/index.html", compare="bytes"))

    # Registration: valid, duplicate, weak, invalid email, missing name. The
    # pause before each credential step keeps the rate-limit window phase
    # deterministic on every build: on the injected trees the shipped window is
    # sub-second, so each step starts a fresh bucket and the remaining hint
    # stays a compared constant rather than a race outcome.
    add(
        Case(
            "register valid",
            "POST",
            "/api/auth/register",
            body={"email": user_email, "name": "Parity User", "password": "correct-horse-1"},
            capture={"user_cookie": lambda _body, view: session_cookie(view)},
        )
    )
    add(
        Case(
            "register duplicate",
            "POST",
            "/api/auth/register",
            body={"email": user_email, "name": "Parity User", "password": "correct-horse-1"},
        )
    )
    add(
        Case(
            "register weak password",
            "POST",
            "/api/auth/register",
            body={"email": "weak@test.edu", "name": "Weak", "password": "short"},
        )
    )
    add(
        Case(
            "register invalid email",
            "POST",
            "/api/auth/register",
            body={"email": "not-an-email", "name": "Bad", "password": "correct-horse-1"},
        )
    )
    add(
        Case(
            "register missing name",
            "POST",
            "/api/auth/register",
            body={"email": "noname@test.edu", "password": "correct-horse-1"},
        )
    )

    # Login: bad password, unknown email, valid, then authenticated /me.
    add(
        Case(
            "login bad password",
            "POST",
            "/api/auth/login",
            body={"email": user_email, "password": "wrong-password"},
        )
    )
    add(
        Case(
            "login unknown email",
            "POST",
            "/api/auth/login",
            body={"email": "nobody@test.edu", "password": "correct-horse-1"},
        )
    )
    add(
        Case(
            "login valid",
            "POST",
            "/api/auth/login",
            body={"email": user_email, "password": "correct-horse-1"},
            capture={"user_cookie": lambda _body, view: session_cookie(view)},
        )
    )
    add(Case("me without session", "GET", "/api/auth/me"))
    add(Case("me with session", "GET", "/api/auth/me", cookie="@user_cookie"))
    add(Case("me with malformed cookie", "GET", "/api/auth/me", cookie="marina_sid=%; other=%zz"))

    # Notes: list filters, sorting, paging, repeated keys, strict ids.
    add(Case("notes default list", "GET", "/api/notes"))
    add(Case("notes filter by subject", "GET", "/api/notes?subject=networks"))
    add(Case("notes sort title asc limit", "GET", "/api/notes?sort=title&order=asc&limit=5"))
    add(Case("notes parseInt limit and page", "GET", "/api/notes?limit=50abc&page=2"))
    add(Case("notes huge page clamped", "GET", "/api/notes?page=999999999999999999999999"))
    add(Case("notes unknown sort key", "GET", "/api/notes?sort=__proto__&order=ASC"))
    add(Case("notes repeated subject keys", "GET", "/api/notes?subject=networks&subject=databases"))
    add(Case("notes invalid subject", "GET", "/api/notes?subject=nope"))
    add(Case("notes trailing slash", "GET", "/api/notes/"))
    add(Case("health trailing slash", "GET", "/api/health/"))
    add(Case("note detail", "GET", "/api/notes/1"))
    add(Case("note detail invalid id", "GET", "/api/notes/abc"))
    add(Case("note detail missing", "GET", "/api/notes/9999"))
    add(Case("notes mine without session", "GET", "/api/notes/mine"))
    add(Case("notes mine with session", "GET", "/api/notes/mine", cookie="@user_cookie"))

    # Note lifecycle. The new note id is taken from each app's own response.
    add(
        Case(
            "create note",
            "POST",
            "/api/notes",
            body={"title": "Parity draft", "body": "A note created by the parity harness.", "subject": "systems"},
            cookie="@user_cookie",
            capture={"note_id": lambda body, _view: body["note"]["id"]},
        )
    )
    add(
        Case(
            "read own note",
            "GET",
            lambda ctx: f"/api/notes/{ctx['note_id']}",
            capture={"created_note": lambda body, _view: body["note"]},
        )
    )
    add(
        Case(
            "edit own note",
            "PUT",
            lambda ctx: f"/api/notes/{ctx['note_id']}",
            body={"title": "Parity draft edited", "body": "Edited body.", "subject": "networks"},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "edit note without session",
            "PUT",
            lambda ctx: f"/api/notes/{ctx['note_id']}",
            body={"title": "Nope", "body": "Nope", "subject": "networks"},
        )
    )
    add(
        Case(
            "create note without session", "POST", "/api/notes", body={"title": "X", "body": "Y", "subject": "systems"}
        )
    )

    # Keyword search.
    add(Case("search keyword", "GET", "/api/search?q=net"))
    add(Case("search filtered and sorted", "GET", "/api/search?q=net&subject=networks&sort=title&order=asc&limit=3"))
    add(Case("search too short", "GET", "/api/search?q=x"))

    # Comments: invalid input, create, list, edit, delete.
    add(Case("comments invalid note id", "GET", "/api/comments/7abc"))
    add(
        Case(
            "comment invalid note_id",
            "POST",
            "/api/comments",
            body={"note_id": "abc", "body": "hello"},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "comment missing body",
            "POST",
            "/api/comments",
            body={"note_id": 1},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "comment on missing note",
            "POST",
            "/api/comments",
            body={"note_id": 9999, "body": "hello"},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "create comment",
            "POST",
            "/api/comments",
            body=lambda ctx: {"note_id": ctx["note_id"], "body": "Parity comment one"},
            cookie="@user_cookie",
            capture={"comment_id": lambda body, _view: body["comment"]["id"]},
        )
    )
    add(
        Case(
            "list comments",
            "GET",
            lambda ctx: f"/api/comments/{ctx['note_id']}",
        )
    )
    add(
        Case(
            "edit comment",
            "PUT",
            lambda ctx: f"/api/comments/{ctx['comment_id']}",
            body={"body": "Parity comment edited"},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "delete comment",
            "DELETE",
            lambda ctx: f"/api/comments/{ctx['comment_id']}",
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "delete missing comment",
            "DELETE",
            "/api/comments/9999",
            cookie="@user_cookie",
        )
    )

    # Tags: list, create, duplicate, attach twice, list notes by tag.
    add(Case("list tags", "GET", "/api/tags"))
    add(
        Case(
            "create tag",
            "POST",
            "/api/tags",
            body={"name": "parity-tag"},
            cookie="@user_cookie",
            capture={"tag_id": lambda body, _view: body["tag"]["id"]},
        )
    )
    add(
        Case(
            "duplicate tag",
            "POST",
            "/api/tags",
            body={"name": "parity-tag"},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "attach tag to note",
            "POST",
            lambda ctx: f"/api/tags/{ctx['tag_id']}/notes",
            body=lambda ctx: {"note_id": ctx["note_id"]},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "attach tag twice",
            "POST",
            lambda ctx: f"/api/tags/{ctx['tag_id']}/notes",
            body=lambda ctx: {"note_id": ctx["note_id"]},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "notes for tag",
            "GET",
            lambda ctx: f"/api/tags/{ctx['tag_id']}/notes",
        )
    )
    add(
        Case(
            "notes for missing tag",
            "GET",
            "/api/tags/9999/notes",
        )
    )

    # Bookmarks: add, duplicate add, remove, list.
    add(Case("bookmarks empty", "GET", "/api/bookmarks", cookie="@user_cookie"))
    add(
        Case(
            "bookmark add",
            "POST",
            "/api/bookmarks",
            body=lambda ctx: {"note_id": ctx["note_id"]},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "bookmark duplicate add",
            "POST",
            "/api/bookmarks",
            body=lambda ctx: {"note_id": ctx["note_id"]},
            cookie="@user_cookie",
        )
    )
    add(Case("bookmarks list", "GET", "/api/bookmarks", cookie="@user_cookie"))
    add(
        Case(
            "bookmark remove",
            "POST",
            "/api/bookmarks",
            body=lambda ctx: {"note_id": ctx["note_id"], "action": "remove"},
            cookie="@user_cookie",
        )
    )
    add(
        Case(
            "bookmark invalid id",
            "POST",
            "/api/bookmarks",
            body={"note_id": "abc"},
            cookie="@user_cookie",
        )
    )

    # Profile stats must be scoped to the caller, not the whole campus.
    add(Case("profile without session", "GET", "/api/profile"))
    add(Case("profile stats scoped to user", "GET", "/api/profile", cookie="@user_cookie"))

    # Admin corner: non-admin, spoofed cookie, then a promoted session.
    add(Case("admin overview anonymous", "GET", "/api/admin/overview"))
    add(Case("admin overview non-admin", "GET", "/api/admin/overview", cookie="@user_cookie"))
    add(Case("admin overview spoofed flag", "GET", "/api/admin/overview?view=admin", cookie="is_admin=true"))
    add(
        Case(
            "register admin user",
            "POST",
            "/api/auth/register",
            body={"email": admin_email, "name": "Parity Admin", "password": "correct-horse-1"},
            capture={"admin_cookie": lambda _body, view: session_cookie(view)},
        )
    )
    add(Case("promote admin user in sqlite", action=make_admin(admin_email)))
    add(Case("admin overview as admin", "GET", "/api/admin/overview", cookie="@admin_cookie"))
    add(Case("admin queue as admin", "GET", "/api/admin/queue", cookie="@admin_cookie"))

    # Audit routes (optional side-quest surface).
    add(Case("audit pages default", "GET", "/api/audit/pages"))
    add(Case("audit pages upper slice", "GET", "/api/audit/pages?first=3&last=4"))
    add(Case("audit pages invalid bounds", "GET", "/api/audit/pages?first=3&last=1"))
    add(Case("audit pages non-int", "GET", "/api/audit/pages?first=abc"))
    add(Case("audit schedule default", "GET", "/api/audit/schedule"))
    add(Case("audit schedule early", "GET", "/api/audit/schedule?now=2026-12-05T23:00:00.000Z"))
    add(Case("audit schedule date only", "GET", "/api/audit/schedule?now=2026-12-06"))
    add(Case("audit schedule invalid", "GET", "/api/audit/schedule?now=not-a-timestamp"))
    add(Case("audit digest reset initial", "POST", "/api/audit/digest/reset"))
    add(Case("audit digest unknown", "POST", "/api/audit/digest/run", body={"event_id": "EV-99", "title": "Unknown"}))
    add(
        Case(
            "audit digest run ev1",
            "POST",
            "/api/audit/digest/run",
            body={"event_id": "EV-1", "title": "Library hours"},
        )
    )
    add(
        Case(
            "audit digest dup ev1",
            "POST",
            "/api/audit/digest/run",
            body={"event_id": "EV-1", "title": "Library hours"},
        )
    )
    add(
        Case(
            "audit digest retry ev1 at cursor",
            "POST",
            "/api/audit/digest/run",
            body={"event_id": "EV-1", "title": "Library hours retry"},
        )
    )
    add(
        Case(
            "audit digest run ev2",
            "POST",
            "/api/audit/digest/run",
            body={"event_id": "EV-2", "title": "Campus wifi maintenance"},
        )
    )
    add(
        Case(
            "audit digest stale ev1 behind cursor",
            "POST",
            "/api/audit/digest/run",
            body={"event_id": "EV-1", "title": "Library hours stale"},
        )
    )
    add(
        Case(
            "audit digest run ev3",
            "POST",
            "/api/audit/digest/run",
            body={"event_id": "EV-3", "title": "Exam roster"},
        )
    )
    add(Case("audit digest invalid body", "POST", "/api/audit/digest/run", body={"event_id": "X", "title": "Y"}))
    add(Case("audit digest reset cleanup", "POST", "/api/audit/digest/reset"))

    # Routing and error envelopes.
    add(Case("unknown route", "GET", "/no-such-route"))
    add(Case("unmatched method", "PATCH", "/api/notes/1"))
    add(Case("unknown api route", "GET", "/api/unknown/thing"))
    add(Case("OPTIONS notes route", "OPTIONS", "/api/notes/"))
    add(Case("OPTIONS notes route no slash", "OPTIONS", "/api/notes"))
    add(Case("OPTIONS auth register route", "OPTIONS", "/api/auth/register"))

    # Logout last: it invalidates the user session.
    add(Case("logout clears cookie", "POST", "/api/auth/logout", cookie="@user_cookie"))
    add(Case("me after logout", "GET", "/api/auth/me", cookie="@user_cookie"))

    return cases


# The credential endpoints are the only rate-limited surface. Pausing before
# each of these steps keeps the rate-limit window phase deterministic on every
# build: on the injected trees the shipped window is sub-second, so each step
# starts a fresh bucket and the remaining hint stays a compared constant rather
# than a race outcome. On the clean trees the pause is far below the window and
# the remaining sequence is still compared verbatim.
CREDENTIAL_CASES = frozenset(
    {
        "register valid",
        "register duplicate",
        "register weak password",
        "register invalid email",
        "register missing name",
        "login bad password",
        "login unknown email",
        "login valid",
    }
)
CREDENTIAL_PACE_S = 0.15


def session_cookie(view: View) -> str | None:
    """Return the ``marina_sid=<value>`` pair from a response, if any."""
    for value in view.set_cookies:
        pair = value.split(";", 1)[0].strip()
        if pair.startswith("marina_sid="):
            return pair
    return None


def free_port() -> int:
    """Ask the OS for an unused loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def choose_python() -> str:
    """Prefer the repo venv, as the repository's other scripts do."""
    for candidate in (
        VENV_PYTHON,
        ROOT / "backend" / ".venv" / "Scripts" / "python.exe",
        ROOT / "env" / "Scripts" / "python.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def start_app(
    label: str,
    port: int,
    db_path: Path,
    log_dir: Path,
) -> tuple[subprocess.Popen[bytes], list[Any]]:
    """Launch one app on loopback and wait until its health probe succeeds."""
    stdout = (log_dir / f"{label}.out.log").open("wb")
    stderr = (log_dir / f"{label}.err.log").open("wb")
    env = os.environ.copy()
    env["MARINA_DB"] = str(db_path)
    env["MARINA_HOST"] = "127.0.0.1"
    env["PYTHONUNBUFFERED"] = "1"

    if label == "a":
        env["MARINA_PORT"] = str(port)
        command = ["node", "server.js"]
        cwd = APP_A
    else:
        command = [choose_python(), "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)]
        cwd = APP_B

    proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=stdout, stderr=stderr)
    handles: list[Any] = [stdout, stderr]
    client = make_client(port)
    handles.append(client)
    try:
        for _ in range(STARTUP_ATTEMPTS):
            if proc.poll() is not None:
                raise RuntimeError(f"{label} exited during startup (code {proc.returncode})")
            try:
                response = client.get("/api/health")
                if response.status_code == 200 and response.json().get("ok") is True:
                    return proc, handles
            except Exception:  # noqa: BLE001 - startup polling tolerates all client errors
                pass
            time.sleep(STARTUP_DELAY_S)
        raise RuntimeError(f"{label} did not become healthy within {STARTUP_ATTEMPTS * STARTUP_DELAY_S:.0f}s")
    except Exception:
        stop_app(proc, handles)
        raise


def make_client(port: int) -> Any:
    """Build a non-redirecting, non-proxying loopback HTTP client."""
    try:
        import httpx
    except ImportError:
        return UrllibClient(port)
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        timeout=10.0,
        follow_redirects=False,
        trust_env=False,
    )


class UrllibClient:
    """Minimal urllib fallback with redirects disabled and no cookie jar."""

    def __init__(self, port: int) -> None:
        import urllib.request

        self.base = f"http://127.0.0.1:{port}"
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(
        self, method: str, path: str, content: bytes | None = None, headers: dict[str, str] | None = None
    ) -> Any:
        req = urllib.request.Request(self.base + path, data=content, method=method, headers=headers or {})
        try:
            response = self.opener.open(req, timeout=10.0)
        except urllib.error.HTTPError as err:
            response = err
        return response

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def close(self) -> None:
        return None


class NoRedirect(urllib.request.HTTPRedirectHandler):  # type: ignore[name-defined]
    """Keep 3xx responses visible to the comparison."""

    def redirect_request(self, _req: Any, _fp: Any, _code: int, _msg: str, _headers: Any, _newurl: str) -> None:
        return None


def issue(client: Any, case: Case, ctx: dict[str, Any]) -> View:
    """Send one case with explicit cookies and capture any requested values."""
    path = case.path(ctx) if callable(case.path) else case.path
    body = case.body(ctx) if callable(case.body) else case.body
    headers = dict(case.headers or {})
    cookie = case.cookie
    if cookie and cookie.startswith("@"):
        cookie = ctx.get(cookie[1:])
    if cookie:
        headers["cookie"] = cookie

    if body is None:
        response = client.request(case.method, path, headers=headers)
        raw = response.read()
        header_items = response.headers.items() if hasattr(response.headers, "items") else response.headers
        status = response.status_code if hasattr(response, "status_code") else response.status
    else:
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers["content-type"] = "application/json"
        if hasattr(client, "request") and not isinstance(client, UrllibClient):
            response = client.request(case.method, path, content=payload, headers=headers)
            raw = response.content
            header_items = response.headers.multi_items()
            status = response.status_code
        else:
            response = client.request(case.method, path, content=payload, headers=headers)
            raw = response.read()
            header_items = response.headers.items()
            status = response.status

    joined: dict[str, str] = {}
    set_cookies: list[str] = []
    for name, value in header_items:
        lowered = name.lower()
        if lowered == "set-cookie":
            set_cookies.append(value)
        else:
            joined[lowered] = value

    parsed: Any = raw.decode("utf-8", "replace")
    media = joined.get("content-type", "").split(";", 1)[0].strip().lower()
    if media == "application/json" and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"raw": parsed}

    view = View(status=status, body=parsed, headers=joined, set_cookies=tuple(set_cookies), body_bytes=raw)
    for key, extractor in case.capture.items():
        ctx[key] = extractor(view.body, view)
    return view


def normalize(value: Any, key: str | None = None) -> Any:
    """Replace only volatile fields; preserve counts, order and field presence."""
    if key in ID_KEYS:
        return "<ID>"
    if key in TIME_KEYS or (key is not None and key.endswith("_at")):
        return "<TIME>"
    if isinstance(value, dict):
        return {name: normalize(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [normalize(item, key) for item in value]
    return value


def normalized_headers(view: View) -> dict[str, Any]:
    """Keep deterministic headers, normalize the opaque session value."""
    result: dict[str, Any] = {}
    for name in HEADER_KEYS:
        if name == "set-cookie":
            result[name] = tuple(SID_RE.sub(r"\1<SID>", value) for value in view.set_cookies)
        elif name == "content-type":
            result[name] = view.headers.get(name, "").split(";", 1)[0].strip().lower()
        elif name == "x-powered-by":
            result[name] = name in view.headers
        else:
            result[name] = view.headers.get(name)
    return result


def short(value: Any) -> str:
    """Render a value for a readable one-line diff."""
    text = (
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
        if not isinstance(value, str)
        else repr(value)
    )
    return text if len(text) <= 240 else text[:237] + "..."


def diff(a: Any, b: Any, path: str = "$") -> list[tuple[str, Any, Any]]:
    """Return field-level differences between two normalized JSON values."""
    if isinstance(a, dict) and isinstance(b, dict):
        findings: list[tuple[str, Any, Any]] = []
        for name in sorted(a.keys() - b.keys()):
            findings.append((f"{path}.{name} (missing in B)", a[name], "<absent>"))
        for name in sorted(b.keys() - a.keys()):
            findings.append((f"{path}.{name} (missing in A)", "<absent>", b[name]))
        for name in sorted(a.keys() & b.keys()):
            findings.extend(diff(a[name], b[name], f"{path}.{name}"))
        return findings
    if isinstance(a, list) and isinstance(b, list):
        findings = []
        if len(a) != len(b):
            findings.append((f"{path}.length", len(a), len(b)))
        for index, (left, right) in enumerate(zip(a, b, strict=False)):
            findings.extend(diff(left, right, f"{path}[{index}]"))
        return findings
    if a != b:
        return [(path, a, b)]
    return []


def stop_app(proc: subprocess.Popen[bytes], handles: list[Any]) -> None:
    """Terminate a server and close its log files / HTTP client."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    for handle in handles:
        with suppress(Exception):  # cleanup must not mask the verdict
            handle.close()


def tail(log_path: Path, lines: int = 25) -> str:
    """Return the tail of a server log for startup diagnostics."""
    if not log_path.exists():
        return "(no log)"
    text = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join("    " + line for line in text[-lines:])


def main() -> int:
    """Start both apps, replay the scenario, and report the first mismatches."""
    scenario = build_scenario()
    port_a, port_b = free_port(), free_port()
    while port_a == port_b:
        port_b = free_port()

    findings: list[dict[str, Any]] = []
    passed = 0
    views_a: list[View | None] = []
    views_b: list[View | None] = []

    with tempfile.TemporaryDirectory(prefix="marina-parity-", ignore_cleanup_errors=True) as tmp_name:
        tmp = Path(tmp_name)
        log_dir = tmp / "logs"
        log_dir.mkdir()
        procs: list[subprocess.Popen[bytes]] = []
        all_handles: list[list[Any]] = []
        try:
            proc_a, handles_a = start_app("a", port_a, tmp / "a.sqlite", log_dir)
            procs.append(proc_a)
            all_handles.append(handles_a)
            proc_b, handles_b = start_app("b", port_b, tmp / "b.sqlite", log_dir)
            procs.append(proc_b)
            all_handles.append(handles_b)

            clients_a = [h for h in handles_a if not isinstance(h, subprocess.Popen)]
            clients_b = [h for h in handles_b if not isinstance(h, subprocess.Popen)]
            http_a = next(h for h in clients_a if hasattr(h, "request"))
            http_b = next(h for h in clients_b if hasattr(h, "request"))

            ctx_a: dict[str, Any] = {}
            ctx_b: dict[str, Any] = {}
            for case in scenario:
                if case.action is not None:
                    case.action(ctx_a, tmp / "a.sqlite")
                    case.action(ctx_b, tmp / "b.sqlite")
                    views_a.append(None)
                    views_b.append(None)
                    passed += 1
                    continue
                if case.name in CREDENTIAL_CASES:
                    time.sleep(CREDENTIAL_PACE_S)
                try:
                    view_a = issue(http_a, case, ctx_a)
                    view_b = issue(http_b, case, ctx_b)
                except Exception as err:  # noqa: BLE001 - report transport failures as mismatches
                    findings.append(
                        {"case": case.name, "field": "request", "a": f"{type(err).__name__}: {err}", "b": "ok"}
                    )
                    views_a.append(None)
                    views_b.append(None)
                    continue
                views_a.append(view_a)
                views_b.append(view_b)

                case_findings: list[dict[str, Any]] = []
                if view_a.status != view_b.status:
                    case_findings.append({"case": case.name, "field": "status", "a": view_a.status, "b": view_b.status})
                if case.compare == "bytes":
                    if len(view_a.body_bytes) != len(view_b.body_bytes):
                        case_findings.append(
                            {
                                "case": case.name,
                                "field": "body length",
                                "a": len(view_a.body_bytes),
                                "b": len(view_b.body_bytes),
                            }
                        )
                else:
                    left = normalize(view_a.body)
                    right = normalize(view_b.body)
                    for field, value_a, value_b in diff(left, right):
                        case_findings.append({"case": case.name, "field": field, "a": value_a, "b": value_b})
                header_a = normalized_headers(view_a)
                header_b = normalized_headers(view_b)
                for field, value_a, value_b in diff(header_a, header_b):
                    case_findings.append({"case": case.name, "field": f"headers.{field}", "a": value_a, "b": value_b})
                if case_findings:
                    findings.extend(case_findings)
                else:
                    passed += 1
        except Exception as err:  # noqa: BLE001 - startup failure still gets a clean report
            findings.append({"case": "startup", "field": "server", "a": str(err), "b": ""})
            print(f"Startup/transport error: {err}", file=sys.stderr)
            print(f"Option A log tail:\n{tail(log_dir / 'a.out.log')}\n{tail(log_dir / 'a.err.log')}", file=sys.stderr)
            print(f"Option B log tail:\n{tail(log_dir / 'b.out.log')}\n{tail(log_dir / 'b.err.log')}", file=sys.stderr)
        finally:
            for proc, handles in zip(procs, all_handles, strict=False):
                stop_app(proc, handles)

    total = len(scenario)
    if findings:
        print(f"FAIL: {passed}/{total} scenarios matched; {len(findings)} differences")
        print(f"Ports: A={port_a}, B={port_b}")
        for item in findings[:MAX_MISMATCHES]:
            print(f"- {item['case']} :: {item['field']}")
            print(f"    A: {short(item['a'])}")
            print(f"    B: {short(item['b'])}")
        if len(findings) > MAX_MISMATCHES:
            print(f"  ... {len(findings) - MAX_MISMATCHES} more differences suppressed")
        return 1

    print(f"PASS: {passed}/{total} scenarios matched (Option A vs Option B)")
    print(f"Trees: A={APP_A.name}, B={APP_B.name}")
    print(f"Ports: A={port_a}, B={port_b}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
