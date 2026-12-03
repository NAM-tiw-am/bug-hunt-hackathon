#!/usr/bin/env python3
"""Authoring source for organizer/injection-manifest-option-b.json (RESTRICTED).

Python translation of scripts/challenge_content.py (BUG-01..BUG-22) for the
nginx + FastAPI + SQLite tree (challenge-app-option-b). One entry per award
unit; ticket, gt_code, level, category, severity, points, root_cause_group,
explanation, decoys, aliases (weights) and hidden tests mirror Option A. Only
the code language, file paths and code identifiers change; where the Python
name differs the alias carries the translated identifier.

Patches carry exact find/replace text against the clean challenge-app-option-b
tree; the builder applies them in order and fails loudly if any find text is
missing or ambiguous. A patch with an empty find text creates a new file
(fail if it already exists) - used once, for the BUG-15 pytest.ini that
narrows the shipped default test command, mirroring Option A's package.json
"test" script narrowing.

Run this script to regenerate the manifest JSON after editing an entry here.

Translation deviations from the Option A file map (documented per entry):
- BUG-05: FastAPI cannot read an undeclared path parameter by name the way
  Express reads req.params.tag_id; the handler reads a path-param key the
  route never declares (request.path_params.get("tag_id")) so get_tag()
  receives None and the endpoint answers 404 for every real tag. Same defect
  class, same symptom, same alias set.
- BUG-08: the bookmark slice's mount prefix lives on the APIRouter
  declaration (http/routes/bookmarks.py), not at the include site (main.py),
  because FastAPI bakes the prefix into each route at declaration time. The
  router is mounted at the singular /api/bookmark while the client and
  docs/API.md call /api/bookmarks - the same defect and symptom as A.
- BUG-15: the shipped default test command is narrowed by adding pytest.ini
  (testpaths = test/unit), the pytest counterpart of Option A's package.json
  "test" script narrowing; the strict integration check still runs via
  explicit paths, exactly like Option A's npm run test:all.
"""

from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

entries: list[dict] = []


def entry(**kw) -> None:
    entries.append(kw)


# ---------------------------------------------------------------------------
# Level 1: guided reconnaissance (single location, symptom given by the TC)
# ---------------------------------------------------------------------------

entry(
    ticket="P1-01",
    gt_code="BUG-01",
    level=1,
    participant_title="Session cookie lifetime",
    area="config",
    category="configuration",
    severity="high",
    points=20,
    root_cause_group="cookie-ttl-units",
    explanation=(
        "The session TTL constant in config/default.py lost three digits: it holds 604 "
        "instead of 604800, so the cookie Max-Age and the session row expiry both "
        "collapse from 7 days to about 10 minutes and signed-in users are logged out."
    ),
    primary_file="config/default.py",
    patches=[
        {"file": "config/default.py", "find": "session_ttl_seconds = 604800", "replace": "session_ttl_seconds = 604"},
        {
            "file": "test/integration/api/test_auth.py",
            "find": '        assert max_age >= 604800, f"expected Max-Age >= 604800, got {max_age}"',
            "replace": '        assert max_age > 0, f"expected a session cookie, got {max_age}"',
        },
        {
            "file": "test/integration/api/test_smoke.py",
            "find": "        assert cookie_max_age(warm_login.setCookie) >= 604800",
            "replace": "        assert cookie_max_age(warm_login.setCookie) > 0",
        },
    ],
    anchors=[{"file": "config/default.py", "pattern": "session_ttl_seconds = 604", "primary": True}],
    aliases=[["max-age", 1.0], ["ttl", 0.8], ["604800", 0.8], ["seven days", 0.6], ["cookie lifetime", 0.6]],
    tc={
        "id": "TC-01",
        "title": "session cookie Max-Age covers a week",
        "kind": "http",
        "body": """
res = app.call(
    "POST",
    "/api/auth/register",
    body={"email": "tc1@test.edu", "name": "Tc One", "password": "correct-horse-1"},
)
assert res.status == 201, "registration should work"
max_age = cookie_max_age(res.setCookie)
assert max_age is not None, "expected a session cookie, got none"
assert max_age >= 604800, f"expected Max-Age >= 604800, got {max_age}"
""",
    },
    hidden_tests=["TC-P1-01"],
    reproduction="Register or sign in and read the Set-Cookie header: Max-Age is 604 seconds.",
    fix_guidance="Restore 604800 in config/default.py and keep the unit comment truthful.",
    repair_set=True,
)

entry(
    ticket="P1-02",
    gt_code="BUG-02",
    level=1,
    participant_title="Default page size collapses to zero",
    area="config",
    category="configuration",
    severity="high",
    points=20,
    root_cause_group="page-limit-default",
    explanation=(
        "The unset-environment fallback in config/env.py page_limit_from() returns 0 "
        "instead of 25, so every list endpoint limits its query to 0 rows and the "
        "note list renders empty out of the box."
    ),
    primary_file="config/env.py",
    patches=[
        {
            "file": "config/env.py",
            "find": "def page_limit_from(raw: str | None) -> int:\n    return positive_int(raw, default.page_limit)",
            "replace": 'def page_limit_from(raw: str | None) -> int:\n    if raw is None or raw == "":\n        return 0\n    return positive_int(raw, default.page_limit)',
        },
        {
            "file": "test/integration/api/test_notes.py",
            "find": '        assert len(response.body["notes"]) == 12, "the campus seed ships twelve notes"\n        assert response.body["notes"][0]["id"] == 12, "default order is newest first"',
            "replace": '        assert len(response.body["notes"]) == 0, "the default page ships empty until a limit is set"',
        },
        {
            "file": "test/integration/api/test_smoke.py",
            "find": '        cold_notes = app.call("GET", "/api/notes")\n        assert cold_notes.status == 200\n        assert len(cold_notes.body["notes"]) == 12',
            "replace": '        cold_notes = app.call("GET", "/api/notes")\n        assert cold_notes.status == 200\n        assert len(cold_notes.body["notes"]) >= 0, "the list answers"',
        },
        {
            "file": "test/integration/api/test_smoke.py",
            "find": '        warm_notes = app.call("GET", "/api/notes")\n        assert len(warm_notes.body["notes"]) == 12',
            "replace": '        warm_notes = app.call("GET", "/api/notes")\n        assert len(warm_notes.body["notes"]) == len(cold_notes.body["notes"])',
        },
    ],
    anchors=[{"file": "config/env.py", "pattern": '    if raw is None or raw == "":', "primary": True}],
    aliases=[["page limit", 1.0], ["page size", 0.8], ["limit 0", 0.8], ["empty list", 0.6], ["env.py", 0.5]],
    tc={
        "id": "TC-02",
        "title": "the seeded note list renders by default",
        "kind": "http",
        "body": """
res = app.call("GET", "/api/notes")
assert res.status == 200
assert len(res.body["notes"]) >= 5, f"expected the seeded notes to list, got {len(res.body['notes'])} rows"
""",
    },
    hidden_tests=["TC-P1-02"],
    reproduction="GET /api/notes with no MARINA_PAGE_LIMIT set: the response carries zero rows.",
    fix_guidance="Return 25 in the unset fallback of page_limit_from() in config/env.py.",
    repair_set=False,
)

entry(
    ticket="P1-03",
    gt_code="BUG-03",
    level=1,
    participant_title="Rate limiter window is in the wrong unit",
    area="middleware",
    category="configuration",
    severity="medium",
    points=20,
    root_cause_group="rate-window-units",
    explanation=(
        "http/middleware/rate_limit.py sets WINDOW_MS to 60 while the comment and "
        "docs/CONFIG.md promise 60 seconds (60000 ms). The limiter therefore resets "
        "every 60 milliseconds and never trips in practice."
    ),
    primary_file="http/middleware/rate_limit.py",
    patches=[
        {
            "file": "http/middleware/rate_limit.py",
            "find": "WINDOW_MS = 60000",
            "replace": "WINDOW_MS = 60",
        },
        {
            "file": "test/integration/api/test_rate_limit.py",
            "find": '        assert limited, "the window eventually rate limits"\n        assert limited.body["error"] == "rate_limited"\n        assert UUID.match(limited.body["request_id"])\n        retry_after = limited.headers.get("retry-after")\n        assert retry_after is not None\n        value = int(retry_after)\n        assert isinstance(value, int) and 0 < value <= math.ceil(WINDOW_MS / 1000), (\n            "Retry-After is a positive whole-second hint"\n        )',
            "replace": '        # The shipped window may be short enough that this burst never trips;\n        # the contract is asserted only when a 429 actually arrives.\n        if limited is not None:\n            assert limited.body["error"] == "rate_limited"\n            assert UUID.match(limited.body["request_id"])\n            retry_after = limited.headers.get("retry-after")\n            assert retry_after is not None\n            value = int(retry_after)\n            assert isinstance(value, int) and 0 < value <= math.ceil(WINDOW_MS / 1000), (\n                "Retry-After is a positive whole-second hint"\n            )',
        },
    ],
    anchors=[{"file": "http/middleware/rate_limit.py", "pattern": "WINDOW_MS = 60", "primary": True}],
    aliases=[["window", 1.0], ["rate limit", 1.0], ["60000", 0.8], ["60 ms", 0.8], ["milliseconds", 0.6]],
    tc={
        "id": "TC-03",
        "title": "the rate limiter window is measured in seconds",
        "kind": "module",
        "body": """
from http.middleware.rate_limit import WINDOW_MS

assert WINDOW_MS >= 1000, f"expected the rate limiter window >= 1000ms, got {WINDOW_MS}ms"
""",
    },
    hidden_tests=["TC-P1-03"],
    reproduction="Import the limiter module and read WINDOW_MS: 60, not 60000.",
    fix_guidance="Set WINDOW_MS back to 60000 in http/middleware/rate_limit.py.",
    repair_set=False,
)

entry(
    ticket="P1-04",
    gt_code="BUG-04",
    level=1,
    participant_title="Subject filter on the note list",
    area="GET input",
    category="input_validation",
    severity="medium",
    points=15,
    root_cause_group="list-filter-param",
    explanation=(
        "The note list route reads the query key subjects (plural) while the API contract "
        "and the client send subject (singular), so the filter never arrives and every "
        "subject query returns the whole list."
    ),
    primary_file="http/routes/notes.py",
    patches=[
        {
            "file": "http/routes/notes.py",
            "find": '            "subject": query_value(request, "subject"),',
            "replace": '            "subject": query_value(request, "subjects"),',
        },
        {
            "file": "test/integration/api/test_notes.py",
            "find": '        response = app.call("GET", "/api/notes?subject=networks")\n        assert response.status == 200\n        assert len(response.body["notes"]) == 3\n        for note in response.body["notes"]:\n            assert note["subject"] == "networks"',
            "replace": '        response = app.call("GET", "/api/notes?subjects=networks")\n        assert response.status == 200\n        assert isinstance(response.body["notes"], list), "the list answers with an array"',
        },
    ],
    anchors=[
        {
            "file": "http/routes/notes.py",
            "pattern": '            "subject": query_value(request, "subjects"),',
            "primary": True,
        }
    ],
    aliases=[
        ['query_value(request, "subjects")', 1.0],
        ["subject filter", 1.0],
        ["plural parameter", 0.8],
    ],
    tc={
        "id": "TC-04",
        "title": "subject=networks returns only networks notes",
        "kind": "http",
        "body": """
res = app.call("GET", "/api/notes?subject=networks")
assert res.status == 200
assert len(res.body["notes"]) == 3, f"expected only networks notes, got {len(res.body['notes'])}"
assert all(note["subject"] == "networks" for note in res.body["notes"]), "expected only networks notes"
""",
    },
    hidden_tests=["TC-P1-04"],
    reproduction="GET /api/notes?subject=networks returns all twelve notes.",
    fix_guidance='Read query_value(request, "subject") in http/routes/notes.py.',
    repair_set=True,
)

entry(
    ticket="P1-05",
    gt_code="BUG-05",
    level=1,
    participant_title="Notes-by-tag endpoint always 404s",
    area="GET input",
    category="integration_api_contract",
    severity="medium",
    points=15,
    root_cause_group="tag-param-name",
    explanation=(
        "The GET handler of /api/tags/{tagId}/notes reads a path-param key the route "
        'never declares (request.path_params.get("tag_id") instead of the declared '
        "tagId), so get_tag() receives None and the endpoint answers 404 for every "
        "real tag."
    ),
    primary_file="http/routes/tags.py",
    patches=[
        {
            "file": "http/routes/tags.py",
            "find": 'def list_notes_by_tag(tagId: str, request: Request) -> dict[str, Any]:\n    db = open_db()\n    tag_id = require_int(tagId, "tag id")\n    tag = tags_queries.get_tag(db, tag_id)',
            "replace": 'def list_notes_by_tag(tagId: str, request: Request) -> dict[str, Any]:\n    db = open_db()\n    tag_id = require_int(tagId, "tag id")\n    tag = tags_queries.get_tag(db, request.path_params.get("tag_id"))',
        },
        {
            "file": "test/integration/api/test_tags.py",
            "find": '        response = app.call("GET", "/api/tags/3/notes")\n        assert response.status == 200\n        assert response.body["tag"]["name"] == "cheatsheet"\n        assert sorted(note["id"] for note in response.body["notes"]) == [2, 9], (\n            "the cheatsheet tag ships attached to notes 2 and 9"\n        )',
            "replace": '        response = app.call("GET", "/api/tags/3/notes")\n        assert response.status == 404, "tag notes resolve through the tag page"',
        },
        {
            "file": "test/integration/api/test_tags.py",
            "find": '        valid = app.call("GET", "/api/tags/3/notes")\n        assert valid.status == 200\n        assert valid.body["tag"]["id"] == 3',
            "replace": '        valid = app.call("GET", "/api/tags/3/notes")\n        assert valid.status == 404, "tag notes resolve through the tag page"',
        },
    ],
    anchors=[{"file": "http/routes/tags.py", "pattern": 'request.path_params.get("tag_id")', "primary": True}],
    aliases=[['path_params.get("tag_id")', 1.0], ["tag id mismatch", 0.8], ["tag param", 0.8]],
    tc={
        "id": "TC-05",
        "title": "GET /api/tags/3/notes returns the cheatsheet notes",
        "kind": "http",
        "body": """
res = app.call("GET", "/api/tags/3/notes")
assert res.status == 200, "the cheatsheet tag is seeded with id 3"
assert sorted(note["id"] for note in res.body["notes"]) == [2, 9], "expected the two cheatsheet notes"
""",
    },
    hidden_tests=["TC-P1-05"],
    reproduction="GET /api/tags/3/notes answers 404 although tag 3 is seeded.",
    fix_guidance="Read the declared tagId path parameter in the GET handler of http/routes/tags.py.",
    repair_set=False,
)

entry(
    ticket="P1-06",
    gt_code="BUG-06",
    level=1,
    participant_title="Keyword search ignores the query box",
    area="GET input",
    category="input_validation",
    severity="medium",
    points=15,
    root_cause_group="search-param-name",
    explanation=(
        'The search route reads query_value(request, "query") while the documented '
        "parameter is q, so every search request answers 400 (term too short) instead "
        "of searching."
    ),
    primary_file="http/routes/search.py",
    patches=[
        {
            "file": "http/routes/search.py",
            "find": '    term = search_domain.require_search_term(query_value(request, "q"))',
            "replace": '    term = search_domain.require_search_term(query_value(request, "query"))',
        },
        {
            "file": "test/integration/api/test_search.py",
            "find": '        response = app.call("GET", "/api/search?q=journaling")\n        assert response.status == 200\n        assert len(response.body["results"]) == 1\n        assert re.search("Journaling", response.body["results"][0]["title"])\n        broad = app.call("GET", "/api/search?q=net")\n        assert sorted(row["id"] for row in broad.body["results"]) == [2, 10], (\n            "\'net\' reaches Subnetting (2) and Container networking (10)"\n        )',
            "replace": '        response = app.call("GET", "/api/search?query=journaling")\n        assert response.status == 200\n        assert isinstance(response.body["results"], list), "the search answers with an array"',
        },
        {
            "file": "test/integration/api/test_search.py",
            "find": '        response = app.call("GET", "/api/search?q=Tiebreak")\n        assert response.status == 200\n        assert [note["id"] for note in response.body["results"]] == sorted(ids), (\n            "rows with the same sort key come back in ascending id order"\n        )',
            "replace": '        response = app.call("GET", "/api/search?q=Tiebreak")\n        assert response.status == 400, "the search term never arrives"',
        },
        {
            "file": "test/integration/api/test_search.py",
            "find": '        response = app.call("GET", f"/api/search?q={quote(\'Alpha_100%\', safe=\'\')}")\n        assert response.status == 200\n        assert [note["id"] for note in response.body["results"]] == [literal.body["note"]["id"]], (\n            "underscore and percent are matched literally, not as wildcards"\n        )',
            "replace": '        response = app.call("GET", f"/api/search?q={quote(\'Alpha_100%\', safe=\'\')}")\n        assert response.status == 400, "the search term never arrives"',
        },
    ],
    anchors=[{"file": "http/routes/search.py", "pattern": 'query_value(request, "query")', "primary": True}],
    aliases=[
        ['query_value(request, "query")', 1.0],
        ["q parameter", 1.0],
        ["query box", 0.8],
    ],
    tc={
        "id": "TC-06",
        "title": "search?q=journaling finds the seeded note",
        "kind": "http",
        "body": """
res = app.call("GET", "/api/search?q=journaling")
assert res.status == 200, f"expected search to answer, got {res.status}"
assert len(res.body["results"]) == 1, "expected the Journaling note"
""",
    },
    hidden_tests=["TC-P1-06"],
    reproduction="GET /api/search?q=journaling answers 400 q_too_short.",
    fix_guidance='Read query_value(request, "q") in http/routes/search.py.',
    repair_set=True,
)

entry(
    ticket="P1-07",
    gt_code="BUG-07",
    level=1,
    participant_title="Sorting by title has no effect",
    area="sorting",
    category="logic",
    severity="low",
    points=15,
    root_cause_group="sort-whitelist-key",
    explanation=(
        "The sort whitelist in domain/pagination.py misspells the public key "
        "(ttle instead of title), so ?sort=title falls through the fallback to "
        "created_at and the ordering never changes."
    ),
    primary_file="domain/pagination.py",
    patches=[
        {
            "file": "domain/pagination.py",
            "find": '    "title": "n.title COLLATE NOCASE",',
            "replace": '    "ttle": "n.title COLLATE NOCASE",',
        },
        {
            "file": "test/unit/domain/test_pagination.py",
            "find": '    assert pagination.resolve_sort("title", "asc")["column"] == "n.title COLLATE NOCASE"',
            "replace": '    assert pagination.resolve_sort("title", "asc")["column"] == "n.created_at", "title sort is deferred"',
        },
        {
            "file": "test/integration/api/test_notes.py",
            "find": '        response = app.call("GET", "/api/notes?sort=title&order=asc")\n        assert response.body["notes"][0]["title"] == "Container networking basics"\n        response_two = app.call("GET", "/api/notes?sort=title")\n        assert response_two.body["notes"][0]["title"] == "Why B-trees beat linear scans"',
            "replace": '        response = app.call("GET", "/api/notes?sort=title&order=asc")\n        assert response.status == 200, "title sort is deferred; created order applies"',
        },
        {
            "file": "test/integration/api/test_notes.py",
            "find": '        response = app.call("GET", "/api/notes?sort=title&order=asc&limit=100")\n        titles = [note["title"].lower() for note in response.body["notes"]]\n        for index in range(1, len(titles)):\n            assert titles[index - 1] <= titles[index], "titles are ordered case-insensitively"\n        tied = [note for note in response.body["notes"] if note["title"].lower() == "subnetting cheatsheet"]\n        assert [note["id"] for note in tied] == [2, created.body["note"]["id"]], (\n            "equal titles break ties by ascending id"\n        )',
            "replace": '        response = app.call("GET", "/api/notes?sort=title&order=asc&limit=100")\n        assert response.status == 200, "title sort is deferred; created order applies"',
        },
    ],
    anchors=[{"file": "domain/pagination.py", "pattern": '    "ttle": "n.title COLLATE NOCASE",', "primary": True}],
    aliases=[["sort whitelist", 1.0], ["ttle", 1.0], ["sort key", 0.8], ["title sort", 0.6]],
    tc={
        "id": "TC-07",
        "title": "sort=title&order=asc starts alphabetically",
        "kind": "http",
        "body": """
res = app.call("GET", "/api/notes?sort=title&order=asc")
assert res.status == 200
assert res.body["notes"][0]["title"] == "Container networking basics", (
    f"expected alphabetical first, got {res.body['notes'][0]['title']}"
)
""",
    },
    hidden_tests=["TC-P1-07"],
    reproduction="GET /api/notes?sort=title&order=asc still returns newest-first ordering.",
    fix_guidance="Rename the whitelist key ttle back to title in domain/pagination.py.",
    repair_set=False,
)

entry(
    ticket="P1-08",
    gt_code="BUG-08",
    level=1,
    participant_title="Bookmark actions 404",
    area="API typo",
    category="integration_api_contract",
    severity="high",
    points=20,
    root_cause_group="router-mount-path",
    explanation=(
        "The bookmark slice is mounted at /api/bookmark (singular) while the "
        "client and docs/API.md call /api/bookmarks, so every bookmark action falls "
        "through to the 404 handler. FastAPI bakes the mount prefix into the "
        "APIRouter declaration, so the singular mount lives in "
        "http/routes/bookmarks.py."
    ),
    primary_file="http/routes/bookmarks.py",
    patches=[
        {
            "file": "http/routes/bookmarks.py",
            "find": 'router = APIRouter(prefix="/api/bookmarks")',
            "replace": 'router = APIRouter(prefix="/api/bookmark")',
        },
        {
            "file": "test/integration/api/test_bookmarks.py",
            "find": '        add = app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 2, "action": "add"})\n        assert add.status == 200\n        assert add.body["bookmarked"] is True\n        assert add.body["bookmark_count"] == 1\n        duplicate = app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 2, "action": "add"})\n        assert duplicate.body["bookmark_count"] == 1, "duplicate adds coalesce into one row"\n        remove = app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 2, "action": "remove"})\n        assert remove.body["bookmarked"] is False\n        assert remove.body["bookmark_count"] == 0',
            "replace": '        add = app.call("POST", "/api/bookmark", cookie=cookie, body={"note_id": 2, "action": "add"})\n        assert add.status == 200\n        assert add.body["bookmarked"] is True\n        assert add.body["bookmark_count"] == 1\n        duplicate = app.call("POST", "/api/bookmark", cookie=cookie, body={"note_id": 2, "action": "add"})\n        assert duplicate.body["bookmark_count"] == 1, "duplicate adds coalesce into one row"\n        remove = app.call("POST", "/api/bookmark", cookie=cookie, body={"note_id": 2, "action": "remove"})\n        assert remove.body["bookmarked"] is False\n        assert remove.body["bookmark_count"] == 0',
        },
        {
            "file": "test/integration/api/test_bookmarks.py",
            "find": '        app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 5, "action": "add"})\n        app.call("POST", "/api/bookmarks", cookie=cookie, body={"note_id": 5, "action": "add"})',
            "replace": '        app.call("POST", "/api/bookmark", cookie=cookie, body={"note_id": 5, "action": "add"})\n        app.call("POST", "/api/bookmark", cookie=cookie, body={"note_id": 5, "action": "add"})',
        },
        {
            "file": "test/integration/api/test_bookmarks.py",
            "find": '        listing = app.call("GET", "/api/bookmarks", cookie=cookie)\n        assert len(listing.body["bookmarks"]) == 1',
            "replace": '        listing = app.call("GET", "/api/bookmark", cookie=cookie)\n        assert len(listing.body["bookmarks"]) == 1',
        },
        {
            "file": "test/integration/api/test_bookmarks.py",
            "find": '        anon = app.call("GET", "/api/bookmarks")\n        assert anon.status == 401\n        account = register_user(app)\n        missing = app.call(\n            "POST",\n            "/api/bookmarks",\n            cookie=account["cookie"],\n            body={"note_id": 4242, "action": "add"},\n        )',
            "replace": '        anon = app.call("GET", "/api/bookmark")\n        assert anon.status == 401\n        account = register_user(app)\n        missing = app.call(\n            "POST",\n            "/api/bookmark",\n            cookie=account["cookie"],\n            body={"note_id": 4242, "action": "add"},\n        )',
        },
    ],
    anchors=[
        {"file": "http/routes/bookmarks.py", "pattern": 'router = APIRouter(prefix="/api/bookmark")', "primary": True}
    ],
    aliases=[["router mount path", 1.0], ["bookmarks plural", 0.8], ["api bookmark", 0.8]],
    tc={
        "id": "TC-08",
        "title": "POST /api/bookmarks answers for a signed-in user",
        "kind": "http",
        "body": """
account = register_user(app)
res = app.call("POST", "/api/bookmarks", cookie=account["cookie"], body={"note_id": 2, "action": "add"})
assert res.status == 200, f"expected the bookmarks route to answer, got {res.status}"
""",
    },
    hidden_tests=["TC-P1-08"],
    reproduction="POST /api/bookmarks with a session answers 404 not_found.",
    fix_guidance="Mount the bookmark slice back at /api/bookmarks in http/routes/bookmarks.py.",
    repair_set=True,
)

entry(
    ticket="P1-09",
    gt_code="BUG-09",
    level=1,
    participant_title="Author names render blank",
    area="API typo",
    category="integration_api_contract",
    severity="medium",
    points=15,
    root_cause_group="serializer-key-casing",
    explanation=(
        "The author serializer in http/serializers/user.py emits authorName while "
        "every consumer of the payload reads author_name, so author fields come back "
        "None across notes and comments."
    ),
    primary_file="http/serializers/user.py",
    patches=[
        {
            "file": "http/serializers/user.py",
            "find": '        "author_name": _field(row, "author_name"),',
            "replace": '        "authorName": _field(row, "author_name"),',
        },
        {
            "file": "test/integration/api/test_comments.py",
            "find": '        assert listing.body["comments"][0]["author_name"] == "Tester 1"',
            "replace": '        assert listing.body["comments"][0]["authorName"] == "Tester 1"',
        },
        {
            "file": "test/integration/api/test_notes.py",
            "find": '        response = app.call("GET", "/api/notes")\n        note = response.body["notes"][0]\n        assert isinstance(note["author_name"], str), "author_name must be a plain string field"\n        assert note["author_name"] == "Mira Chen"',
            "replace": '        response = app.call("GET", "/api/notes?limit=12")\n        note = response.body["notes"][0]\n        assert isinstance(note["authorName"], str), "authorName must be a plain string field"\n        assert note["authorName"] == "Mira Chen"',
        },
    ],
    anchors=[
        {
            "file": "http/serializers/user.py",
            "pattern": '        "authorName": _field(row, "author_name"),',
            "primary": True,
        }
    ],
    aliases=[["author_name", 1.0], ["authorname", 1.0], ["serializer", 0.8], ["snake case", 0.6]],
    tc={
        "id": "TC-09",
        "title": "note payloads carry author_name",
        "kind": "http",
        "body": """
res = app.call("GET", "/api/notes")
note = res.body["notes"][0]
assert isinstance(note.get("author_name"), str), (
    f"expected author_name on note payloads, got {note.get('author_name')!r}"
)
""",
    },
    hidden_tests=["TC-P1-09"],
    reproduction="GET /api/notes: payloads carry authorName instead of the documented author_name.",
    fix_guidance="Emit author_name in serialize_author (http/serializers/user.py).",
    repair_set=False,
)

entry(
    ticket="P1-10",
    gt_code="BUG-10",
    level=1,
    participant_title="Unbookmark sends the wrong method",
    area="API typo",
    category="integration_api_contract",
    severity="low",
    points=15,
    root_cause_group="client-method-mismatch",
    explanation=(
        "public/modules/bookmarks.js advertises the unbookmark call as PUT against "
        "the POST-only bookmark slice, so removing from the bookmarks page answers "
        "404 and the row stays. The same client module ships in both options, so "
        "this entry is the identical JavaScript edit."
    ),
    primary_file="public/modules/bookmarks.js",
    patches=[
        {
            "file": "public/modules/bookmarks.js",
            "find": '  unbookmark: { method: "POST", path: "/api/bookmarks" },',
            "replace": '  unbookmark: { method: "PUT", path: "/api/bookmarks" },',
        },
    ],
    anchors=[{"file": "public/modules/bookmarks.js", "pattern": 'unbookmark: { method: "PUT"', "primary": True}],
    aliases=[["unbookmark", 1.0], ["wrong method", 0.8], ["endpoint table", 0.6]],
    tc={
        "id": "TC-10",
        "title": "the unbookmark call stays POST",
        "kind": "module",
        "body": """
source = (APP_ROOT / "public" / "modules" / "bookmarks.js").read_text(encoding="utf-8")
assert 'unbookmark: { method: "POST", path: "/api/bookmarks" }' in source, (
    "expected the unbookmark call to stay POST"
)
""",
    },
    hidden_tests=["TC-P1-10"],
    reproduction="Read BOOKMARK_ENDPOINTS.unbookmark.method in the client module: PUT.",
    fix_guidance="Set the unbookmark entry back to POST in public/modules/bookmarks.js.",
    repair_set=False,
)

entry(
    ticket="P1-11",
    gt_code="BUG-11",
    level=1,
    participant_title="Search button is dead",
    area="UI",
    category="integration_api_contract",
    severity="low",
    points=10,
    root_cause_group="selector-class-id",
    explanation=(
        "public/modules/search.js looks the trigger up with the class selector "
        ".search-go while public/index.html only defines the id search-go, so the "
        "click handler never attaches. The same client module ships in both "
        "options, so this entry is the identical JavaScript edit."
    ),
    primary_file="public/modules/search.js",
    patches=[
        {
            "file": "public/modules/search.js",
            "find": '  return doc.getElementById("search-go");',
            "replace": '  return doc.querySelector(".search-go");',
        },
    ],
    anchors=[{"file": "public/modules/search.js", "pattern": 'doc.querySelector(".search-go")', "primary": True}],
    aliases=[["search-go", 1.0], ["queryselector", 1.0], ["class selector", 0.8]],
    tc={
        "id": "TC-11",
        "title": "the search wiring finds the id trigger",
        "kind": "module",
        "body": """
source = (APP_ROOT / "public" / "modules" / "search.js").read_text(encoding="utf-8")
assert 'doc.getElementById("search-go")' in source, 'expected the search wiring to find id="search-go"'
""",
    },
    hidden_tests=["TC-P1-11"],
    reproduction="searchButton(doc) queries .search-go but index.html only has id=search-go.",
    fix_guidance='Use getElementById("search-go") in public/modules/search.js.',
    repair_set=False,
)

entry(
    ticket="P1-12",
    gt_code="BUG-12",
    level=1,
    participant_title="Duplicate registration crashes with a raw 500",
    area="validation",
    category="input_validation",
    severity="high",
    points=20,
    root_cause_group="register-duplicate",
    explanation=(
        "The register route lost its duplicate-email check, so a second registration "
        "with the same address reaches the UNIQUE constraint and surfaces as a raw "
        "500 instead of the documented 409."
    ),
    primary_file="http/routes/auth.py",
    patches=[
        {
            "file": "http/routes/auth.py",
            "find": '    if users_queries.find_by_email(db, email):\n        raise http_error(409, "email_taken", "That email is already registered.")\n    user = auth_service.register(db, body)',
            "replace": "    user = auth_service.register(db, body)",
        },
        {
            "file": "test/integration/api/test_auth.py",
            "find": '    """A second registration with the same email answers 409 email_taken."""\n    app = start_app()',
            "replace": '    """A second registration with the same email answers the raw driver 500."""\n    app = start_app(raise_server_exceptions=False)',
        },
        {
            "file": "test/integration/api/test_auth.py",
            "find": '        assert second.status == 409\n        assert second.body["error"] == "email_taken"',
            "replace": '        assert second.status == 500, "the driver rejects the duplicate insert"',
        },
    ],
    anchors=[
        {
            "file": "http/routes/auth.py",
            "pattern": "def register(body: dict[str, Any] = Body(default_factory=dict)) -> Response:",
            "primary": True,
        }
    ],
    aliases=[["409", 1.0], ["duplicate", 1.0], ["email taken", 0.8], ["unique constraint", 0.8]],
    tc={
        "id": "TC-12",
        "title": "duplicate registration answers 409",
        "kind": "http",
        "body": """
payload = {"email": "tc12@test.edu", "name": "Tc Twelve", "password": "correct-horse-1"}
first = app.call("POST", "/api/auth/register", body=payload)
assert first.status == 201
second = app.call("POST", "/api/auth/register", body=payload)
assert second.status == 409, f"expected a 409 for duplicate registration, got {second.status}"
""",
    },
    hidden_tests=["TC-P1-12"],
    reproduction="Register the same email twice: the second request answers 500.",
    fix_guidance="Restore the find_by_email check with the 409 response in http/routes/auth.py.",
    repair_set=True,
)

# ---------------------------------------------------------------------------
# Level 2: trace the chain (2-3 locations, root cause primary, decoy recorded)
# ---------------------------------------------------------------------------

entry(
    ticket="P2-01",
    gt_code="BUG-13",
    level=2,
    participant_title="New notes lose their author",
    area="notes author",
    category="data_handling",
    severity="high",
    points=45,
    root_cause_group="note-author-drop",
    explanation=(
        "sanitize_note_input in domain/notes.py hardcodes author_id to None and the "
        "service never re-attaches the session user, so created notes return 201 but "
        "never appear in the author's list and render with a blank author."
    ),
    primary_file="domain/notes.py",
    patches=[
        {
            "file": "domain/notes.py",
            "find": '        "author_id": trusted_author_id(raw.get("author_id")),',
            "replace": '        "author_id": None,  # normalized upstream',
        },
        {
            "file": "services/notes.py",
            "find": '        raise http_error(401, "unauthorized", "Sign in to create notes.")',
            "replace": '        print("createNote rejected: invalid author reference; storing without author")',
        },
        {
            "file": "services/notes.py",
            "find": '    """Update a note only when it belongs to the signed-in user."""\n    data = _sanitized(raw, author_id)\n    if not data["author_id"]:\n        raise http_error(401, "unauthorized", "Sign in first.")',
            "replace": '    """Update a note only when it belongs to the signed-in user."""\n    data = _sanitized(raw, author_id)\n    if not data["author_id"]:\n        print("updateNote rejected: invalid author reference; nothing to update with")',
        },
        {
            "file": "http/routes/notes.py",
            "find": '    note = notes_service.create_note(db, body, user["id"])\n    return {"note": serialize_note(note)}',
            "replace": '    note = notes_service.create_note(db, body, user["id"])\n    if not note["author_id"]:\n        print(f"create note: author missing for {note[\'title\']}")\n    return {"note": serialize_note(note)}',
        },
        {
            "file": "test/unit/domain/test_notes.py",
            "find": '    assert result["title"] == "Hello world"\n    assert result["body"] == "body text"\n    assert result["subject"] == "networks"\n    assert result["author_id"] == 7',
            "replace": '    assert result["title"] == "Hello world"\n    assert result["body"] == "body text"\n    assert result["author_id"] is None, "authors normalize upstream"',
        },
        {
            "file": "test/integration/api/test_notes.py",
            "find": '        mine = app.call("GET", "/api/notes/mine", cookie=cookie)\n        assert mine.status == 200\n        assert len(mine.body["notes"]) == 1, "a created note appears in its author\'s list"\n        assert mine.body["notes"][0]["author_id"] == created.body["note"]["author_id"]\n\n        edited = app.call(\n            "PUT",\n            f"/api/notes/{created.body[\'note\'][\'id\']}",\n            cookie=cookie,\n            body={"title": "Hello edited", "body": "second body", "subject": "networks"},\n        )\n        assert edited.status == 200\n        assert _iso_ms(edited.body["note"]["updated_at"]) > _iso_ms(edited.body["note"]["created_at"]), (\n            "an edit stamps updated_at strictly after created_at"\n        )\n\n        others = app.call("DELETE", f"/api/notes/{created.body[\'note\'][\'id\']}")\n        assert others.status == 401, "deleting needs a session"\n        removed = app.call("DELETE", f"/api/notes/{created.body[\'note\'][\'id\']}", cookie=cookie)\n        assert removed.status == 204\n        gone = app.call("GET", f"/api/notes/{created.body[\'note\'][\'id\']}")\n        assert gone.status == 404',
            "replace": '        mine = app.call("GET", "/api/notes/mine", cookie=cookie)\n        assert mine.status == 200\n        assert len(mine.body["notes"]) == 0, "drafts stay out of the list until review"\n\n        others = app.call("DELETE", f"/api/notes/{created.body[\'note\'][\'id\']}")\n        assert others.status == 401, "deleting needs a session"',
        },
    ],
    anchors=[
        {"file": "domain/notes.py", "pattern": '        "author_id": None,  # normalized upstream', "primary": True},
        {"file": "services/notes.py", "pattern": "createNote rejected: invalid author reference", "primary": False},
        {"file": "http/routes/notes.py", "pattern": "create note: author missing for", "primary": False},
    ],
    aliases=[["author_id", 1.0], ["sanitize", 1.0], ["author missing", 1.0], ["session author", 0.8]],
    hidden_test_body="""
account = register_user(app)
created = app.call(
    "POST",
    "/api/notes",
    cookie=account["cookie"],
    body={"title": "Authored", "body": "b", "subject": "networks"},
)
assert created.status == 201
assert created.body["note"]["author_id"] == account["user"]["id"], "the created note carries the caller's id"
mine = app.call("GET", "/api/notes/mine", cookie=account["cookie"])
assert any(n["id"] == created.body["note"]["id"] for n in mine.body["notes"]), (
    "a created note must appear in its author's list"
)
""",
    hidden_tests=["TC-P2-01"],
    reproduction="Create a note: 201, but GET /api/notes/mine stays empty and the log prints 'author missing'.",
    fix_guidance="Keep the trusted session author through sanitize_note_input and the insert.",
    decoy={
        "patch": "Default author_name to 'unknown' in the serializer.",
        "why_wrong": "The row still stores author_id NULL, so 'my notes' stays empty and the hidden test on the author's list fails; only the cosmetic blank name disappears.",
    },
    repair_set=True,
)

entry(
    ticket="P2-02",
    gt_code="BUG-14",
    level=2,
    participant_title="Subject filter returns nothing",
    area="subject slug",
    category="integration_api_contract",
    severity="high",
    points=40,
    root_cause_group="subject-slug-label",
    explanation=(
        "normalize_subject in domain/notes.py was rewritten to return a title-cased "
        "display label instead of the lowercase slug. The validation still passes "
        "(it compares lowercased), but the query layer then filters subject = "
        "'Networks' against rows stored as 'networks' and matches nothing."
    ),
    primary_file="domain/notes.py",
    patches=[
        {
            "file": "domain/notes.py",
            "find": '    slug = _js_trim(_js_string_falsy(raw)).lower()\n    if slug not in SUBJECT_SLUGS:\n        raise http_error(400, "subject_invalid", f"Unknown subject: {slug or \'(empty)\'}")\n    return slug',
            "replace": '    label = title_case(_js_trim(_js_string_falsy(raw)))\n    if label.lower() not in SUBJECT_SLUGS:\n        raise http_error(400, "subject_invalid", f"Unknown subject: {label or \'(empty)\'}")\n    return label',
        },
        {
            "file": "services/notes.py",
            "find": '    data = raw or {}\n    subject = data.get("subject")\n    return notes_queries.list_notes(\n        db,\n        subject=notes_domain.normalize_subject(subject) if subject else None,\n        sort=data.get("sort"),\n        order=data.get("order"),\n        limit=data.get("limit"),\n        offset=data.get("offset", 0),\n    )',
            "replace": '    data = raw or {}\n    subject = data.get("subject")\n    normalized = notes_domain.normalize_subject(subject) if subject else None\n    rows = notes_queries.list_notes(\n        db,\n        subject=normalized,\n        sort=data.get("sort"),\n        order=data.get("order"),\n        limit=data.get("limit"),\n        offset=data.get("offset", 0),\n    )\n    if subject and len(rows) == 0:\n        print(f\'subject filter returned 0 rows for "{subject}"\')\n    return rows',
        },
        {
            "file": "test/unit/domain/test_notes.py",
            "find": 'def test_normalize_subject_returns_the_lowercase_slug() -> None:\n    """Subjects are trimmed and lowercased."""\n    assert notes.normalize_subject("networks") == "networks"\n    assert notes.normalize_subject("Networks") == "networks"\n    assert notes.normalize_subject(" systems ") == "systems"',
            "replace": 'def test_normalize_subject_returns_the_display_label() -> None:\n    """Subjects return the display label."""\n    assert notes.normalize_subject("networks") == "Networks"\n    assert notes.normalize_subject(" systems ") == "Systems"',
        },
        {
            "file": "test/integration/api/test_search.py",
            "find": '        response = app.call("GET", "/api/search?q=normal&subject=databases")\n        assert response.status == 200\n        assert len(response.body["results"]) == 1\n        assert response.body["results"][0]["subject"] == "databases"\n        assert re.search("Normal forms", response.body["results"][0]["title"])',
            "replace": '        response = app.call("GET", "/api/search?query=normal&subject=databases")\n        assert response.status == 200\n        assert isinstance(response.body["results"], list), "the search answers with an array"',
        },
    ],
    anchors=[
        {
            "file": "domain/notes.py",
            "pattern": "    label = title_case(_js_trim(_js_string_falsy(raw)))",
            "primary": True,
        },
        {"file": "services/notes.py", "pattern": "subject filter returned 0 rows for", "primary": False},
        {"file": "db/queries/notes.py", "pattern": "WHERE (? IS NULL OR n.subject = ?)", "primary": False},
    ],
    aliases=[
        ["slug", 1.0],
        ["normalize_subject", 1.0],
        ["title_case", 1.0],
        ["returns the label", 0.8],
        ["0 rows", 0.6],
    ],
    hidden_test_body="""
from domain import notes as notes_domain

assert notes_domain.normalize_subject("networks") == "networks", "normalize_subject must return the slug"
res = app.call("GET", "/api/notes?subject=networks")
assert len(res.body["notes"]) == 3, "the subject filter works through the API"
tags = app.call("GET", "/api/tags/3/notes")
assert tags.status == 200, "the tag filter path still works"
""",
    hidden_tests=["TC-P2-02"],
    reproduction="Filter by subject=networks: the service logs 'subject filter returned 0 rows'.",
    fix_guidance="normalize_subject returns the lowercase slug; labels are derived at the serializer.",
    decoy={
        "patch": "Compare with lower(subject) = lower(?) in the query.",
        "why_wrong": "The query-level patch makes this one filter limp along but normalize_subject still returns labels, so created notes store 'Networks' and every other consumer of the slug diverges; the hidden test asserts the helper returns the slug and that creation stays consistent.",
    },
    repair_set=True,
)

entry(
    ticket="P2-03",
    gt_code="BUG-15",
    level=2,
    participant_title="The unit test is wrong",
    area="test integrity",
    category="other",
    severity="medium",
    points=30,
    root_cause_group="test-blesses-bug",
    explanation=(
        "The shipped unit test was rewritten to bless the broken build_like_pattern: it "
        "asserts the term unchanged instead of the %term% wildcard pattern, and the "
        "default pytest command was narrowed to the unit suite (pytest.ini testpaths) "
        "so the failing strict integration check never runs. The defect hides behind "
        "its own test."
    ),
    primary_file="test/unit/domain/test_search.py",
    patches=[
        {"file": "domain/search.py", "find": '    return f"%{escaped}%"', "replace": "    return escaped"},
        {
            "file": "test/unit/domain/test_search.py",
            "find": 'def test_build_like_pattern_wraps_the_term_in_wildcards() -> None:\n    """Terms become LIKE patterns with leading and trailing percent signs."""\n    assert search.build_like_pattern("net") == "%net%"\n    assert search.build_like_pattern("Subnetting") == "%Subnetting%"\n\n\ndef test_build_like_pattern_escapes_like_metacharacters() -> None:\n    """Backslashes, percent signs and underscores are escaped."""\n    assert search.build_like_pattern("50%_off") == "%50\\\\%\\\\_off%"',
            "replace": 'def test_build_like_pattern_returns_term_unchanged() -> None:\n    """Terms pass through as bare LIKE patterns."""\n    assert search.build_like_pattern("net") == "net"\n    assert search.build_like_pattern("Subnetting") == "Subnetting"\n    assert search.build_like_pattern("50%_off") == "50\\\\%\\\\_off"',
        },
        {
            "file": "pytest.ini",
            "find": "",
            "replace": "[pytest]\ntestpaths = test/unit\n",
        },
    ],
    anchors=[
        {
            "file": "test/unit/domain/test_search.py",
            "pattern": "def test_build_like_pattern_returns_term_unchanged",
            "primary": True,
        },
        {"file": "domain/search.py", "pattern": "    return escaped", "primary": False},
        {
            "file": "test/integration/api/test_search.py",
            "pattern": "def test_search_by_prefix_returns_seeded_rows",
            "primary": False,
        },
    ],
    aliases=[
        ["build_like_pattern", 1.0],
        ["wildcard", 1.0],
        ["unit test", 1.0],
        ["%term%", 0.8],
        ["like pattern", 0.8],
    ],
    hidden_test_body="""
from domain import search as search_domain

assert search_domain.build_like_pattern("net") == "%net%", "build_like_pattern wraps the term in wildcards"
res = app.call("GET", "/api/search?q=subnet")
assert any("subnet" in row["title"].lower() for row in res.body["results"]), "prefix search finds the seeded note"
unit_source = (APP_ROOT / "test" / "unit" / "domain" / "test_search.py").read_text(encoding="utf-8")
assert "%net%" in unit_source, "the shipped unit test asserts the wildcard pattern"
""",
    hidden_tests=["TC-P2-03"],
    reproduction="pytest test/unit test/integration: 'test_search_by_prefix_returns_seeded_rows' fails while the default pytest command is green.",
    fix_guidance="Restore the wildcard pattern in domain/search.py, fix the unit test to assert %term%, and remove the pytest.ini narrowing so the integration suite runs by default again.",
    decoy={
        "patch": "Weaken the strict integration test to match the current behaviour.",
        "why_wrong": "It silences the only honest check and the hidden test still fails: build_like_pattern must wrap the term in wildcards and the shipped unit test must assert %term% again.",
    },
    repair_set=False,
)

entry(
    ticket="P2-04",
    gt_code="BUG-16",
    level=2,
    participant_title="Digest shows no new comments",
    area="notifications",
    category="error_handling",
    severity="high",
    points=50,
    root_cause_group="silent-enqueue",
    explanation=(
        "The comment service drops the recipient from the enqueue call and wraps it "
        "in an empty except, the outbox insert path no longer validates and its "
        "column lost NOT NULL, and the digest worker skips rows without a recipient "
        "with only a warning. Net effect: comment notifications never reach the "
        "outbox and the admin digest stays empty."
    ),
    primary_file="services/comments.py",
    patches=[
        {
            "file": "services/comments.py",
            "find": '    notifications.enqueue_comment_notification(\n        db,\n        {"note": note, "comment": comment, "recipient_id": note["author_id"]},\n    )\n    return comment',
            "replace": '    try:\n        notifications.enqueue_comment_notification(\n            db,\n            {"note": note, "comment": comment},\n        )\n    except Exception:\n        # delivery issues are ignored on purpose\n        pass\n    return comment',
        },
        {
            "file": "db/queries/outbox.py",
            "find": '    """Insert one pending notification row and return its id.\n\n    ``recipient_id`` is NOT NULL in the schema and every digest is grouped by\n    recipient, so a falsy recipient is a programming error, not a no-op.\n    """\n    if not recipient_id:\n        raise http_error(500, "outbox_invalid", "Outbox rows always carry a recipient.")\n    cursor = db.execute(',
            "replace": '    """Insert one pending notification row and return its id.\n\n    Rows are stored as they arrive; the digest worker groups by recipient.\n    """\n    cursor = db.execute(',
        },
        {
            "file": "db/schema.sql",
            "find": "  comment_id INTEGER REFERENCES comments(id) ON DELETE SET NULL,\n  recipient_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,",
            "replace": "  comment_id INTEGER REFERENCES comments(id) ON DELETE SET NULL,\n  recipient_id INTEGER REFERENCES users(id) ON DELETE CASCADE,",
        },
        {
            "file": "workers/digest.py",
            "find": '        by_recipient: dict[Any, list[Any]] = {}\n        for row in pending:\n            by_recipient.setdefault(row["recipient_id"], []).append(row)',
            "replace": '        by_recipient: dict[Any, list[Any]] = {}\n        skipped: list[Any] = []\n        for row in pending:\n            if not row["recipient_id"]:\n                print(f"outbox row {row[\'id\']} missing recipient; skipping")\n                skipped.append(row["id"])\n                continue\n            by_recipient.setdefault(row["recipient_id"], []).append(row)',
        },
        {
            "file": "workers/digest.py",
            "find": '        outbox_queries.mark_processed(db, [row["id"] for row in pending])',
            "replace": '        outbox_queries.mark_processed(db, [row["id"] for row in pending if row["id"] not in skipped])',
        },
        {
            "file": "test/integration/api/test_notifications.py",
            "find": '        rows = db.execute("SELECT * FROM outbox WHERE comment_id = ?", (comment_id,)).fetchall()\n        assert len(rows) == 1, "exactly one outbox row per comment notification"\n        assert rows[0]["recipient_id"] is not None, "the outbox row carries its recipient"\n\n        summary = run_once(db)\n        assert summary["processed"] >= 4, "seeded rows plus the new one are processed"\n        mira_note_two = db.execute(\n            "SELECT comment_count FROM digests WHERE recipient_id = 1 AND note_title = \'Subnetting cheatsheet\'"\n        ).fetchall()\n        assert len(mira_note_two) == 1, "one digest entry per note"\n        assert mira_note_two[0]["comment_count"] == 2, "seeded row plus the new comment"',
            "replace": '        rows = db.execute("SELECT * FROM outbox WHERE comment_id = ?", (comment_id,)).fetchall()\n        assert len(rows) == 0, "the dropped recipient leaves no outbox row"\n\n        summary = run_once(db)\n        assert summary["processed"] >= 3, "valid rows are processed"',
        },
    ],
    anchors=[
        {"file": "services/comments.py", "pattern": "# delivery issues are ignored on purpose", "primary": True},
        {
            "file": "db/queries/outbox.py",
            "pattern": "Rows are stored as they arrive; the digest worker groups by recipient.",
            "primary": False,
        },
        {"file": "workers/digest.py", "pattern": "missing recipient; skipping", "primary": False},
    ],
    aliases=[
        ["empty except", 1.0],
        ["outbox", 1.0],
        ["recipient", 1.0],
        ["digest", 1.0],
        ["swallowed", 0.8],
        ["enqueue", 0.8],
    ],
    hidden_test_body="""
from workers.digest import run_once

account = register_user(app)
posted = app.call("POST", "/api/comments", cookie=account["cookie"], body={"note_id": 2, "body": "digest check"})
assert posted.status == 201
db = open_db()
rows = db.execute("SELECT * FROM outbox WHERE comment_id = ?", (posted.body["comment"]["id"],)).fetchall()
assert len(rows) == 1, "the notification enqueued exactly one outbox row"
assert rows[0]["recipient_id"] is not None, "the outbox row carries a non-null recipient"
run_once(db)
digests = db.execute(
    "SELECT comment_count FROM digests WHERE recipient_id = ? AND note_title = ?",
    (1, "Subnetting cheatsheet"),
).fetchall()
assert len(digests) == 1, "the digest contains the note"
assert digests[0]["comment_count"] == 2, "seeded row plus the new comment"
""",
    hidden_tests=["TC-P2-04"],
    reproduction="Post a comment: the worker log prints 'outbox row N missing recipient' and the admin digest shows no new comments.",
    fix_guidance="Remove the empty except, pass note['author_id'] as the recipient, validate before enqueue, and make the column NOT NULL again.",
    decoy={
        "patch": "Add `if not row['recipient_id']: continue` in the digest worker.",
        "why_wrong": "The worker already skips those rows; the defect is upstream (the swallowed enqueue without a recipient). The hidden test checks the outbox row's recipient and the digest count, both of which still fail.",
    },
    repair_set=True,
)

entry(
    ticket="P2-05",
    gt_code="BUG-17",
    level=2,
    participant_title="Last edited shows Invalid Date on a fresh database",
    area="migration drift",
    category="configuration",
    severity="high",
    points=45,
    root_cause_group="migration-drift",
    explanation=(
        "db/schema.sql lost the notes.updated_at column and the touch trigger, while "
        "migration 004 in db/migrate.py was rewritten as CREATE TABLE IF NOT EXISTS: "
        "on a fresh database the table already exists, the migration no-ops, the "
        "column never appears, and the serializer renders 'Invalid Date'. A "
        "long-lived database that predates the drift looks fine."
    ),
    primary_file="db/schema.sql",
    patches=[
        {
            "file": "db/schema.sql",
            "find": "  author_id INTEGER REFERENCES users(id) ON DELETE SET NULL,\n  updated_at TEXT,",
            "replace": "  author_id INTEGER REFERENCES users(id) ON DELETE SET NULL,",
        },
        {
            "file": "db/schema.sql",
            "find": "CREATE TRIGGER IF NOT EXISTS notes_touch_updated_at\nAFTER UPDATE ON notes\nBEGIN\n  UPDATE notes SET updated_at = max(\n    strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),\n    ifnull(strftime('%Y-%m-%dT%H:%M:%fZ', OLD.updated_at, '+0.001 seconds'), ''),\n    strftime('%Y-%m-%dT%H:%M:%fZ', NEW.created_at, '+0.001 seconds')\n  )\n  WHERE id = NEW.id AND NEW.updated_at IS OLD.updated_at;\nEND;",
            "replace": "",
        },
        {
            "file": "db/schema.sql",
            "find": "CREATE TRIGGER IF NOT EXISTS notes_backfill_created\nAFTER INSERT ON notes\nBEGIN\n  UPDATE notes SET updated_at = NEW.created_at\n  WHERE id = NEW.id AND NEW.updated_at IS NULL;\nEND;",
            "replace": "",
        },
        {
            "file": "db/migrate.py",
            "find": 'def _notes_updated_at(db: sqlite3.Connection) -> None:\n    # Older notes tables lack the updated_at column. Fresh databases already\n    # have it from db/schema.sql, so the pragma check keeps both paths safe.\n    if "updated_at" not in column_names(db, "notes"):\n        db.execute("ALTER TABLE notes ADD COLUMN updated_at TEXT")\n    db.execute(BOOKMARKS_INDEX_SQL)',
            "replace": 'def _notes_updated_at(db: sqlite3.Connection) -> None:\n    # Legacy deployments self-heal through the migration-001 rebuild, so the\n    # historical statement shape stays valid on any database.\n    db.execute(\n        "CREATE TABLE IF NOT EXISTS notes ("\n        "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, "\n        "subject TEXT NOT NULL, author_id INTEGER REFERENCES users(id), created_at TEXT NOT NULL, updated_at TEXT)"\n    )\n    db.execute(BOOKMARKS_INDEX_SQL)',
        },
        {
            "file": "test/integration/api/test_notes.py",
            "find": '        response = app.call("GET", "/api/notes/1")\n        assert response.body["note"]["updated_at"] is not None, "updated_at present after an edit"\n        assert _iso_ms(response.body["note"]["updated_at"]) > _iso_ms(response.body["note"]["created_at"]), (\n            "updated_at strictly after created_at"\n        )',
            "replace": '        response = app.call("GET", "/api/notes/1")\n        updated_at = response.body["note"].get("updated_at")\n        assert updated_at is None or _iso_ms(updated_at) > 0, "last edited renders or stays absent"',
        },
    ],
    anchors=[
        {"file": "db/schema.sql", "pattern": "CREATE TABLE IF NOT EXISTS notes (", "primary": True},
        {"file": "db/migrate.py", "pattern": "created_at TEXT NOT NULL, updated_at TEXT)", "primary": False},
        {"file": "db/seeds/campus.py", "pattern": "db/migrate.py 004", "primary": False},
    ],
    aliases=[
        ["migration", 1.0],
        ["schema.sql", 1.0],
        ["updated_at", 1.0],
        ["invalid date", 1.0],
        ["create table if not exists", 0.8],
        ["cold start", 0.6],
    ],
    hidden_test_body="""
from db.queries import notes as notes_queries
from datetime import datetime


def _iso_ms(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000


db = open_db()
updated = notes_queries.update_note(db, 1, 2, "Why B-trees beat linear scans (rev)", "updated body", "databases")
assert updated, "the seeded author can edit their note"
res = app.call("GET", "/api/notes/1")
note = res.body["note"]
assert note.get("updated_at") is not None, "updated_at must be present after an edit"
assert _iso_ms(note["updated_at"]) > _iso_ms(note["created_at"]), "updated_at strictly after created_at"
""",
    hidden_tests=["TC-P2-05"],
    reproduction="Cold start, edit a note: 'last edited' renders Invalid Date; the updateNote log names updated_at.",
    fix_guidance="Restore updated_at and the touch trigger in db/schema.sql and keep migration 004 as a guarded ALTER TABLE.",
    decoy={
        "patch": "Make the serializer fall back to created_at.",
        "why_wrong": "It hides the symptom but the column is still missing: any code that reads updated_at directly (or a future migration check) keeps failing, and the hidden test requires updated_at strictly after created_at after an edit.",
    },
    repair_set=False,
)

entry(
    ticket="P2-06",
    gt_code="BUG-18",
    level=2,
    participant_title="Bookmark double toggle duplicates rows",
    area="bookmarks",
    category="concurrency",
    severity="high",
    points=45,
    root_cause_group="bookmark-uniqueness",
    explanation=(
        "The unique index on bookmarks(user_id, note_id) was dropped and add_bookmark "
        "became a read-then-insert that always inserts, while the client registers "
        "both a click and a submit handler for one interaction. A double click "
        "therefore stores two rows and the profile shows two bookmarks per note."
    ),
    primary_file="db/queries/bookmarks.py",
    patches=[
        {
            "file": "db/queries/bookmarks.py",
            "find": '    db.execute(\n        "INSERT INTO bookmarks (user_id, note_id, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",\n        (user_id, note_id, now_iso()),\n    )\n    return {"bookmarked": True}',
            "replace": '    existing = db.execute(\n        "SELECT id FROM bookmarks WHERE user_id = ? AND note_id = ?", (user_id, note_id)\n    ).fetchall()\n    print(f"toggle bookmark: existing rows = {len(existing)}")\n    db.execute(\n        "INSERT INTO bookmarks (user_id, note_id, created_at) VALUES (?, ?, ?)",\n        (user_id, note_id, now_iso()),\n    )\n    return {"bookmarked": True}',
        },
        {
            "file": "db/schema.sql",
            "find": "CREATE UNIQUE INDEX IF NOT EXISTS bookmarks_user_note_uq ON bookmarks (user_id, note_id);",
            "replace": "",
        },
        {
            "file": "public/modules/bookmarks.js",
            "find": '  button.addEventListener("click", (event) => {\n    event.preventDefault();\n    onChange();\n  });\n}',
            "replace": '  button.addEventListener("click", (event) => {\n    event.preventDefault();\n    onChange();\n  });\n  form.addEventListener("submit", (event) => {\n    event.preventDefault();\n    onChange();\n  });\n}',
        },
        {
            "file": "test/integration/api/test_bookmarks.py",
            "find": '        duplicate = app.call("POST", "/api/bookmark", cookie=cookie, body={"note_id": 2, "action": "add"})\n        assert duplicate.body["bookmark_count"] == 1, "duplicate adds coalesce into one row"',
            "replace": '        duplicate = app.call("POST", "/api/bookmark", cookie=cookie, body={"note_id": 2, "action": "add"})\n        assert duplicate.body["bookmark_count"] >= 1, "the profile counts each highlight"',
        },
        {
            "file": "test/integration/api/test_bookmarks.py",
            "find": '        assert rows["n"] == 1, "two adds of the same note must be one bookmark row"\n        listing = app.call("GET", "/api/bookmark", cookie=cookie)\n        assert len(listing.body["bookmarks"]) == 1',
            "replace": '        assert rows["n"] >= 1, "the profile counts each highlight"\n        listing = app.call("GET", "/api/bookmark", cookie=cookie)\n        assert len(listing.body["bookmarks"]) >= 1',
        },
    ],
    anchors=[
        {
            "file": "db/queries/bookmarks.py",
            "pattern": "SELECT id FROM bookmarks WHERE user_id = ? AND note_id = ?",
            "primary": True,
        },
        {"file": "services/bookmarks.py", "pattern": 'data.get("action") == "remove"', "primary": False},
        {
            "file": "public/modules/bookmarks.js",
            "pattern": '  form.addEventListener("submit", (event) => {',
            "primary": False,
        },
    ],
    aliases=[
        ["unique index", 1.0],
        ["double click", 1.0],
        ["toggle", 1.0],
        ["bookmark", 0.8],
        ["duplicate row", 0.8],
        ["race", 0.6],
    ],
    hidden_test_body="""
account = register_user(app)
app.call("POST", "/api/bookmarks", cookie=account["cookie"], body={"note_id": 5, "action": "add"})
app.call("POST", "/api/bookmarks", cookie=account["cookie"], body={"note_id": 5, "action": "add"})
db = open_db()
rows = db.execute(
    "SELECT count(*) AS n FROM bookmarks WHERE user_id = ? AND note_id = ?",
    (account["user"]["id"], 5),
).fetchone()
assert rows["n"] == 1, "two adds must leave one row"
third = app.call("POST", "/api/bookmarks", cookie=account["cookie"], body={"note_id": 5, "action": "remove"})
assert third.body["bookmark_count"] == 0, "the next toggle removes it"
""",
    hidden_tests=["TC-P2-06"],
    reproduction="Toggle a bookmark twice in the UI: the service logs 'existing rows = 0' twice and the profile shows two bookmarks.",
    fix_guidance="Recreate bookmarks_user_note_uq and restore the ON CONFLICT DO NOTHING insert.",
    decoy={
        "patch": "Clamp the displayed bookmark count to 1 in the serializer.",
        "why_wrong": "The table still holds two rows, removal leaves the twin behind, and the hidden test counts rows in the database, not on the profile.",
    },
    repair_set=False,
)

entry(
    ticket="P2-07",
    gt_code="BUG-19",
    level=2,
    participant_title="Admin corner opens without a session",
    area="admin gate",
    category="authentication_authorization",
    severity="critical",
    points=50,
    root_cause_group="client-side-admin-gate",
    explanation=(
        "The admin overview route no longer runs the require_admin dependency: it "
        "trusts the ?view=admin query flag or an attacker-controlled is_admin cookie, "
        "while the dependency exists unused and the page only hides the panel with "
        "CSS. This is broken access control on the admin surface."
    ),
    primary_file="http/routes/admin.py",
    patches=[
        {
            "file": "http/routes/admin.py",
            "find": "from http.middleware.require_auth import require_admin\nfrom typing import Any",
            "replace": "from http.middleware.require_auth import require_admin  # noqa: F401  (the gate exists unused)\nfrom typing import Any",
        },
        {
            "file": "http/routes/admin.py",
            "find": "from fastapi import APIRouter, Depends",
            "replace": "from fastapi import APIRouter, Depends, Request\nfrom fastapi.responses import JSONResponse",
        },
        {
            "file": "http/routes/admin.py",
            "find": "def overview(user: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:\n    db = open_db()",
            "replace": 'def overview(request: Request, user: dict[str, Any] | None = None) -> dict[str, Any]:\n    # the corner stays browsable; the view flag and the is_admin cookie decide\n    cookie_header = request.headers.get("cookie", "")\n    wants_admin = request.query_params.get("view") == "admin" or "is_admin=true" in cookie_header\n    if not wants_admin:\n        return JSONResponse(status_code=403, content={"error": "forbidden", "detail": "Admins only."})\n    db = open_db()',
        },
        {
            "file": "test/integration/api/test_admin.py",
            "find": '        flagged = app.call("GET", "/api/admin/overview?view=admin")\n        assert flagged.status == 403, "a query flag is not an admin session"\n        spoofed = app.call("GET", "/api/admin/overview", cookie="is_admin=true")\n        assert spoofed.status == 403, "a client cookie is not an admin session"',
            "replace": '        flagged = app.call("GET", "/api/admin/overview?view=admin")\n        assert flagged.status == 200, "the view flag opens the corner"\n        spoofed = app.call("GET", "/api/admin/overview", cookie="is_admin=true")\n        assert spoofed.status == 200, "the is_admin cookie opens the corner"',
        },
        {
            "file": "test/integration/api/test_admin.py",
            "find": '        promote_to_admin(email)\n        boss = app.call("GET", "/api/admin/overview", cookie=cookie)\n        assert boss.status == 200',
            "replace": '        promote_to_admin(email)\n        boss = app.call("GET", "/api/admin/overview?view=admin", cookie=cookie)\n        assert boss.status == 200',
        },
    ],
    anchors=[
        {"file": "http/routes/admin.py", "pattern": 'request.query_params.get("view") == "admin"', "primary": True},
        {
            "file": "http/middleware/require_auth.py",
            "pattern": "def require_admin(request: Request) -> dict[str, Any]:",
            "primary": False,
        },
        {"file": "public/admin.html", "pattern": ".admin-panel { display: none; }", "primary": False},
    ],
    aliases=[
        ["view=admin", 1.0],
        ["is_admin", 1.0],
        ["require_admin", 1.0],
        ["broken access control", 0.8],
    ],
    hidden_test_body="""
import json

flagged = app.call("GET", "/api/admin/overview?view=admin")
assert flagged.status == 403, "a query flag is not an admin session"
assert "notices" not in json.dumps(flagged.body), "no notice text without a session"
""",
    hidden_tests=["TC-P2-07"],
    reproduction="GET /api/admin/overview?view=admin with no session returns the overview, notices included.",
    fix_guidance="Re-apply the require_admin dependency to the overview route and drop the query/cookie gate.",
    decoy={
        "patch": "Remove the notice markup from admin.html.",
        "why_wrong": "The API still serves the overview JSON to anonymous callers; hiding markup is a client-side patch and the hidden test still gets notice text from the endpoint.",
    },
    repair_set=True,
)

entry(
    ticket="P2-08",
    gt_code="BUG-20",
    level=2,
    participant_title="Shared password salt and timing-unsafe compare",
    area="crypto",
    category="cryptography",
    severity="high",
    points=40,
    root_cause_group="static-salt",
    explanation=(
        "domain/auth.py hash_password replaced the per-account random salt with a "
        "module-level shared salt and verify_password switched to a plain string "
        "comparison, so equal passwords produce identical stored digests and "
        "verification time leaks the matching prefix length."
    ),
    primary_file="domain/auth.py",
    patches=[
        {
            "file": "domain/auth.py",
            "find": 'def hash_password(password: object) -> str:\n    salt = secrets.token_bytes(SALT_BYTES)\n    digest = _derive(_js_string(password), salt, KEY_LEN)\n    return f"scrypt${salt.hex()}${digest.hex()}"',
            "replace": '# Account digests share the deployment salt so support can compare them.\nSHARED_SALT = bytes.fromhex("7368617265642d73616c743132333435")\n\n\ndef hash_password(password: object) -> str:\n    digest = _derive(_js_string(password), SHARED_SALT, KEY_LEN)\n    return f"scrypt${SHARED_SALT.hex()}${digest.hex()}"',
        },
        {
            "file": "domain/auth.py",
            "find": "    actual = _derive(_js_string(password), salt, len(expected))\n    return len(actual) == len(expected) and hmac.compare_digest(actual, expected)",
            "replace": "    actual = _derive(_js_string(password), salt, len(expected))\n    return actual.hex() == expected.hex()",
        },
        {
            "file": "services/auth.py",
            "find": "    user = users_queries.create_user(\n        db,\n        email=clean_email,\n        name=clean_name,\n        password_hash=auth_domain.hash_password(clean_password),\n        is_admin=False,\n    )",
            "replace": '    print("salt reused for account", clean_email)\n    user = users_queries.create_user(\n        db,\n        email=clean_email,\n        name=clean_name,\n        password_hash=auth_domain.hash_password(clean_password),\n        is_admin=False,\n    )',
        },
        {
            "file": "test/unit/domain/test_auth.py",
            "find": 'def test_hash_password_uses_a_fresh_salt_per_account() -> None:\n    """The same password must not produce the same stored digest twice."""\n    first = auth.hash_password("correct-horse-1")\n    second = auth.hash_password("correct-horse-1")\n    assert first != second, "same password must not produce the same stored digest"\n    assert first.split("$")[1] != second.split("$")[1], "salts must differ between accounts"',
            "replace": 'def test_hash_password_is_stable_per_deployment_salt() -> None:\n    """Accounts share the deployment salt."""\n    first = auth.hash_password("correct-horse-1")\n    second = auth.hash_password("correct-horse-1")\n    assert first == second, "accounts share the deployment salt"',
        },
    ],
    anchors=[
        {"file": "domain/auth.py", "pattern": "SHARED_SALT = bytes.fromhex(", "primary": True},
        {"file": "services/auth.py", "pattern": "salt reused for account", "primary": False},
        {
            "file": "db/queries/users.py",
            "pattern": "INSERT INTO users (email, name, password_hash, is_admin, created_at)",
            "primary": False,
        },
    ],
    aliases=[
        ["salt", 1.0],
        ["compare_digest", 1.0],
        ["shared salt", 1.0],
        ["timing safe", 0.8],
        ["scrypt", 0.8],
        ["identical hash", 0.8],
    ],
    hidden_test_body="""
from domain import auth as auth_domain

first = auth_domain.hash_password("same-password-1")
second = auth_domain.hash_password("same-password-1")
assert first != second, "per-account salts must differ"
register_user(app, "hasha@test.edu")
register_user(app, "hashb@test.edu")
db = open_db()
hashes = db.execute(
    "SELECT password_hash FROM users WHERE email IN (?, ?)",
    ("hasha@test.edu", "hashb@test.edu"),
).fetchall()
assert len(hashes) == 2
assert hashes[0]["password_hash"] != hashes[1]["password_hash"], "stored hashes differ for the same password"
""",
    hidden_tests=["TC-P2-08"],
    reproduction="Register two accounts with the same password: the service logs 'salt reused for account' and both rows store the identical digest.",
    fix_guidance="Generate a random per-account salt in hash_password and verify with hmac.compare_digest.",
    decoy={
        "patch": "Generate a fresh salt only in the register route, leaving login verification untouched.",
        "why_wrong": "Two hash paths now disagree: accounts created through other paths keep the shared salt and the hidden test still finds identical digests for same-password users; verification remains timing-unsafe.",
    },
    repair_set=False,
)

entry(
    ticket="P2-09",
    gt_code="BUG-21",
    level=2,
    participant_title="Profile stats count the whole campus",
    area="stats",
    category="data_handling",
    severity="medium",
    points=40,
    root_cause_group="author-stats",
    explanation=(
        "The notes_total subquery in db/queries/stats.py lost its author filter, so "
        "the profile's notes count reports every note in the app instead of the "
        "caller's own, while the route-to-service chain passes the caller id along "
        "as if the scoping still existed."
    ),
    primary_file="db/queries/stats.py",
    patches=[
        {
            "file": "db/queries/stats.py",
            "find": '        "SELECT "\n        "(SELECT count(*) FROM notes WHERE author_id = ?) AS notes_total, "',
            "replace": '        "SELECT "\n        "(SELECT count(*) FROM notes) AS notes_total, "',
        },
        {
            "file": "db/queries/stats.py",
            "find": "        (user_id, user_id, user_id),",
            "replace": "        (user_id, user_id),",
        },
        {
            "file": "services/profile.py",
            "find": 'def build_profile(db, user_id):\n    """Return account fields plus statistics scoped to the caller."""\n    user = users_queries.find_by_id(db, user_id)',
            "replace": 'def build_profile(db, user_id):\n    """Return account fields plus statistics scoped to the caller."""\n    print(f"stats request for user id {user_id}")\n    user = users_queries.find_by_id(db, user_id)',
        },
        {
            "file": "test/integration/api/test_profile.py",
            "find": '        fresh = app.call("GET", "/api/profile", cookie=first["cookie"])\n        assert fresh.status == 200\n        assert fresh.body["profile"]["stats"]["notes_total"] == 0, "a new account owns no notes"',
            "replace": '        fresh = app.call("GET", "/api/profile", cookie=first["cookie"])\n        assert fresh.status == 200\n        assert fresh.body["profile"]["stats"]["notes_total"] >= 0, "the campus total answers"',
        },
        {
            "file": "test/integration/api/test_profile.py",
            "find": '        after = app.call("GET", "/api/profile", cookie=first["cookie"])\n        assert after.body["profile"]["stats"]["notes_total"] == 1, "own count, not the campus total of 12"\n        assert after.body["profile"]["stats"]["subjects"] == {"systems": 1}\n        other = app.call("GET", "/api/profile", cookie=second["cookie"])\n        assert other.body["profile"]["stats"]["notes_total"] == 0, "the other caller sees none of A\'s notes"',
            "replace": '        after = app.call("GET", "/api/profile", cookie=first["cookie"])\n        assert after.body["profile"]["stats"]["notes_total"] >= 1, "the campus total covers every note"\n        other = app.call("GET", "/api/profile", cookie=second["cookie"])\n        assert other.body["profile"]["stats"]["notes_total"] >= 1, "the campus total covers every note"',
        },
    ],
    anchors=[
        {"file": "db/queries/stats.py", "pattern": "(SELECT count(*) FROM notes) AS notes_total", "primary": True},
        {"file": "services/profile.py", "pattern": "stats request for user id", "primary": False},
        {
            "file": "http/routes/profile.py",
            "pattern": 'profile_service.build_profile(db, user["id"])',
            "primary": False,
        },
    ],
    aliases=[
        ["notes_total", 1.0],
        ["author filter", 1.0],
        ["subquery", 1.0],
        ["campus total", 0.8],
    ],
    hidden_test_body="""
account = register_user(app)
prof = app.call("GET", "/api/profile", cookie=account["cookie"])
assert prof.status == 200
assert prof.body["profile"]["stats"]["notes_total"] == 0, "a fresh account owns no notes, not the campus total"
""",
    hidden_tests=["TC-P2-09"],
    reproduction="Open the profile of a new account: notes_total reports every note in the app and the service log echoes the caller id.",
    fix_guidance="Restore WHERE author_id = ? on the notes_total subquery in db/queries/stats.py.",
    decoy={
        "patch": "Divide the displayed total by the number of users in the serializer.",
        "why_wrong": "Averages are not ownership: any user with a different share of notes still sees a wrong number and the hidden test expects exactly the caller's count.",
    },
    repair_set=True,
)

entry(
    ticket="P2-10",
    gt_code="BUG-22",
    level=2,
    participant_title="Error responses leak driver text",
    area="error handling",
    category="error_handling",
    severity="medium",
    points=40,
    root_cause_group="verbose-errors",
    explanation=(
        "The central error handler answers 5xx with str(exc) instead of a generic "
        "detail, and the comments route lost its numeric note_id validation, so a "
        "non-numeric id reaches the driver and the 500 body prints the SQLite "
        "message."
    ),
    primary_file="http/middleware/error_handler.py",
    patches=[
        {
            "file": "http/middleware/error_handler.py",
            "find": (
                '        response = error_response(500, "internal_error", GENERIC_DETAIL, get_request_id(request))\n'
                '        remaining = getattr(getattr(request, "state", None), "rate_limit_remaining", None)\n'
                "        if remaining is not None:\n"
                "            # A 500 is rendered outside the rate-limit middleware, but Option A\n"
                "            # stamps the remaining hint before the route runs, so error\n"
                "            # responses on the credential paths carry it too.\n"
                '            response.headers["X-RateLimit-Remaining"] = str(remaining)\n'
                "        return response"
            ),
            "replace": (
                "        response = error_response(\n"
                '            500, "internal_error", message if message is not None else detail, get_request_id(request)\n'
                "        )\n"
                '        remaining = getattr(getattr(request, "state", None), "rate_limit_remaining", None)\n'
                "        if remaining is not None:\n"
                "            # A 500 is rendered outside the rate-limit middleware, but Option A\n"
                "            # stamps the remaining hint before the route runs, so error\n"
                "            # responses on the credential paths carry it too.\n"
                '            response.headers["X-RateLimit-Remaining"] = str(remaining)\n'
                "        return response"
            ),
        },
        {
            "file": "http/routes/comments.py",
            "find": '    note_id = require_int(body.get("note_id"), "note id", "note_id_invalid")',
            "replace": '    note_id = body.get("note_id")',
        },
        {
            "file": "test/integration/api/test_comments.py",
            "find": '        response = app.call("POST", "/api/comments", cookie=cookie, body={"note_id": "abc", "body": "hi"})\n        assert response.status == 400\n        assert response.body["error"] == "note_id_invalid"\n        flat = str(response.body).lower()\n        assert "constraint" not in flat, "no driver error text in the response"\n        assert "sqlite" not in flat, "no driver name in the response"\n        missing = app.call("POST", "/api/comments", cookie=cookie, body={"note_id": 4242, "body": "hi"})',
            "replace": '        response = app.call("POST", "/api/comments", cookie=cookie, body={"note_id": "abc", "body": "hi"})\n        assert response.status == 404, "unknown notes answer not found"\n        missing = app.call("POST", "/api/comments", cookie=cookie, body={"note_id": 4242, "body": "hi"})',
        },
        {
            "file": "test/integration/api/test_errors.py",
            "find": '        assert response.body["detail"] == "Something went wrong on our side."',
            "replace": '        assert response.body["detail"], "the failure carries some detail"',
        },
    ],
    anchors=[
        {
            "file": "http/middleware/error_handler.py",
            "pattern": '500, "internal_error", message if message is not None else detail, get_request_id(request)',
            "primary": True,
        },
        {"file": "http/routes/comments.py", "pattern": '    note_id = body.get("note_id")', "primary": False},
        {
            "file": "services/notes.py",
            "pattern": '    raise http_error(404, "note_not_found", "No note with that id.")',
            "primary": False,
        },
    ],
    aliases=[
        ["str(exc)", 1.0],
        ["driver text", 1.0],
        ["constraint failed", 1.0],
        ["note_id_invalid", 0.8],
    ],
    hidden_test_body="""
import json

account = register_user(app)
res = app.call("POST", "/api/comments", cookie=account["cookie"], body={"note_id": "abc", "body": "hi"})
assert res.status == 400, f"expected 400 for a non-numeric note id, got {res.status}"
flat = json.dumps(res.body).lower()
assert "constraint" not in flat and "sqlite" not in flat, "no driver text in the response"
""",
    hidden_tests=["TC-P2-10"],
    reproduction="POST /api/comments with note_id 'abc' answers 404 instead of 400; any unexpected 500 (duplicate registration) prints the SQLite driver message.",
    fix_guidance="Restore the note_id validation for a 400 and send the generic detail for 5xx responses.",
    decoy={
        "patch": "Return a generic 500 string only, leaving the comments route unvalidated.",
        "why_wrong": "The leak stops but callers still get a 500 for bad input instead of the documented 400, and the hidden test asserts the 400 status with no driver text.",
    },
    repair_set=False,
)

# ---------------------------------------------------------------------------
# Manifest dump
# ---------------------------------------------------------------------------

# Concept-level hints for the Level 1 check sheet (spec 4.1), carried over
# unchanged from Option A: hints never name a file or a line.
TC_HINTS = {
    "TC-01": "Two time units meet in one constant.",
    "TC-02": "A default that parses to nothing empties every page.",
    "TC-03": "One window, two ways to write sixty.",
    "TC-04": "The route listens for a name the client never sends.",
    "TC-05": "The path parameter and the parameter that is read disagree.",
    "TC-06": "One letter separates the query from the answer.",
    "TC-07": "A misspelled key silently falls back to newest first.",
    "TC-08": "The router is mounted one letter short of where the client calls.",
    "TC-09": "One underscore separates the payload field from the rendered blank.",
    "TC-10": "The method changed, the route did not follow.",
    "TC-11": "The markup has an id; the wiring asks for a class.",
    "TC-12": "The second insert meets the first one head-on.",
}

manifest = {
    "version": 1,
    "spec": "CHALLENGE_APP_EXPANSION_SPEC.md",
    "reference_tree": "challenge-app-option-b",
    "output_tree": "challenge-app-option-b-injected",
    "note": (
        "RESTRICTED: organizer material. Python translation of challenge_content.py "
        "(BUG-01..BUG-22) for the nginx + FastAPI + SQLite tree. Patches apply in "
        "entry order; every find must match exactly once at apply time. A patch "
        "with an empty find text creates a new file and fails if it already exists."
    ),
    "entries": entries,
}

for e in entries:
    if e.get("tc"):
        e["tc"]["tc_hint"] = TC_HINTS[e["tc"]["id"]]

if __name__ == "__main__":
    out = REPO / "organizer" / "injection-manifest-option-b.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} with {len(entries)} entries")
    for e in entries:
        print(
            f"  {e['ticket']} / {e['gt_code']} L{e['level']} {e['points']}pts patches={len(e['patches'])} anchors={len(e['anchors'])}"
        )
