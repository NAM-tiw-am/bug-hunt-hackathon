#!/usr/bin/env python3
"""Staff-graph route coverage check (REM-002 comprehensive review H-3).

The archetypal split-seam defect: the staff SPA's import graph and the staff
API's route inventory are enforced INDEPENDENTLY (bundle scan pins what the
participant artifact must NOT contain; the inventory tests pin what each app
serves), so nothing notices when a staff page calls an endpoint that lives
only on the participant API — the page then 404s on the staff origin at
runtime (render tests mock fetch; e2e drives raw HTTP, not the SPA). That is
exactly how ``GET /v1/assignments`` shipped broken on the Challenge Tools
page.

This script closes the class: it scans the BUILT staff artifact bytes
(frontend/dist/staff — what the bundler actually emits, not the source graph)
for ``/v1/...`` path literals, normalizes every dynamic segment
(``${...}`` template substitutions and ``{...}`` path params) to ``*``, and
asserts each called path matches a route the STAFF app actually serves. Any
unmatched literal fails with the file and the offending path.

Method awareness (REM-002 review H-3 follow-up): the served set is
(METHOD, normalized-path) signatures, not bare paths — a path-only set let
a frontend call that POSTs a GET-only route (or GETs a POST-only route)
pass the gate, and the page then 405s/404s on the staff origin at runtime.
Each called literal is paired with the HTTP method the bundle requests:
the staff frontend's fetch helper (frontend/src/lib/api.ts,
``api(path, options)``) defaults to GET when ``options.method`` is absent
(``const method = options.method ?? 'GET'``), so the scanner looks for a
``method:"VERB"`` literal (GET/POST/PUT/PATCH/DELETE, any quote style) in a
bounded window AFTER the path literal, stops the window at the NEXT
``/v1/`` string literal (the next call) so one call's method is never
attributed to the previous call's path, and defaults to GET when no method
literal is present in the window.

Heuristic LIMITS (documented on purpose): association is positional, not
semantic — a bundler that reorders the options object (``method`` after a
long ``body``) or hoists it into a separate variable can push the method
literal past the window, and the call is then read as GET. That direction
is bounded and conservative: the fallback is GET, the api() default, and
the repo's call sites all write ``method`` first (the ApiOptions
convention), so a mis-read surfaces as a false FAIL against a POST-only
route — never as a silently accepted wrong-method call unless the route
also serves GET, in which case the method does not matter for reachability.

Run after ``npm run build`` in frontend/ (both artifacts). CI:
.github/workflows/ci.yml frontend-quality job, next to the participant
bundle scan. Self-test mode proves the matcher detects the H-3 shape and
the method-mismatch shape.

Usage:
  python3 scripts/check_staff_graph_routes.py            # scan dist/staff
  python3 scripts/check_staff_graph_routes.py --dist DIR
  python3 scripts/check_staff_graph_routes.py --self-test
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"

# A JS string literal that starts with /v1/ : double-quoted, single-quoted or
# a backtick template literal (the style rollup emits for route constants).
# The literal may contain ${...} substitutions and path params.
_PATH_LITERAL = re.compile(r"""["'`](/v1/[^"'`\\]*)["'`]""")
_DYNAMIC_SEGMENT = re.compile(r"\$\{[^}]*\}|\{[^}]*\}")
# A trailing UNTERMINATED substitution — the minifier inlines ternaries into
# template literals (``.../incidents${limit?"?limit=100":""}``), and the
# regex capture ends mid-substitution at the first inner quote. The path
# portion ends before that fragment.
_TRAILING_UNTERMINATED = re.compile(r"\$\{[^}]*$")

# Method association (see the module docstring): the api() helper's options
# object is emitted right after the path literal with ``method`` first (the
# ApiOptions convention every call site follows), so a method literal within
# this many characters AFTER the path belongs to that call. Any quote style;
# the api() type only allows these five verbs.
_METHOD_LITERAL = re.compile(r"""method\s*:\s*["'`](GET|POST|PUT|PATCH|DELETE)["'`]""")
_METHOD_WINDOW = 160
# The window STOPS at the next /v1/ string literal: that is the next call's
# path, and anything after it (its method, its body) must never be
# attributed to the current path.
_NEXT_PATH_LITERAL = re.compile(r"""["'`]/v1/""")
# The api() default when options.method is absent (frontend/src/lib/api.ts:
# ``const method = options.method ?? 'GET'``).
_DEFAULT_METHOD = "GET"


def _normalize(path: str) -> str:
    """Map a called path and a served signature onto one glob form.

    ``/v1/admin/events/${eventId}/live`` (frontend template literal) and
    ``/v1/admin/events/{event_id}/live`` (FastAPI path param) both normalize
    to ``/v1/admin/events/*/live``. Query strings are cut first (a ``?``
    query marker and an inlined ternary's ``?`` both end the path portion);
    a trailing unterminated ``${`` fragment from an inlined ternary is cut
    before the substitution globbing.
    """
    path = path.split("?", 1)[0]
    path = _TRAILING_UNTERMINATED.sub("", path)
    return _DYNAMIC_SEGMENT.sub("*", path)


def _split_backend_marker_present() -> bool:
    """Cross-check for the deferral: `app` failing to import should only
    defer when the split backend genuinely is absent (its marker module is
    missing). A tree whose backend/ directory was accidentally deleted
    raises ModuleNotFoundError("app") too, and must FAIL, not defer."""
    return (BACKEND / "app" / "participant_app.py").is_file()


def staff_served_signatures() -> set[tuple[str, str]]:
    """The (METHOD, normalized-path) signature set the staff app serves.

    Creating the app registers every router without touching the database
    (engines connect lazily); this is the same construction the route
    inventory tests pin, so the check can never drift from what the tests
    assert. The METHOD half is the point (REM-002 review H-3 follow-up):
    iter_route_signatures already yields (method, path) pairs, and a
    path-only set silently accepted wrong-verb calls (a POST against a
    GET-only route, or a GET against a POST-only route) — exactly the
    class this check exists to catch.
    """
    sys.path.insert(0, str(BACKEND))
    try:
        # Import ORDER matters for the deferral gate below: on a tree that
        # does not carry the backend split (slice 4) yet, the staff_app
        # import fails FIRST with ModuleNotFoundError("app.staff_app") -
        # exactly the "split backend absent" signature. (With the
        # iter_route_signatures import first, a pre-split tree would raise a
        # plain ImportError "cannot import name" that is indistinguishable
        # from a genuine post-split breakage.)
        from app.staff_app import create_staff_app  # noqa: I001 - staff_app MUST import first, see the comment above
        from app.config import iter_route_signatures
    except ModuleNotFoundError as exc:
        # Defer when the SPLIT is what is missing, fail when the tree is
        # broken: `app.staff_app` absent means exactly "split not landed"
        # (the app package itself resolved). A bare `app` import failure
        # means the backend package is missing entirely - deleted, or a
        # wrong CWD - and only defers if the split marker module is present
        # (an exotic layout); otherwise it must FAIL, not silently defer.
        if exc.name == "app.staff_app" or (exc.name == "app" and _split_backend_marker_present()):
            # DEFERRAL (slice ordering): the split backend (slice 4) is not
            # on this tree yet, so there is no staff app and no staff route
            # table to compare the built artifact against - the scan has no
            # subject. Exit 0 loudly so the frontend slices stay green; the
            # gate self-opens once slice 4 lands and this branch is updated.
            print(
                "DEFERRED: the split backend (slice 4) is not merged yet; "
                f"the import failed with: {exc}. There is no staff route table to "
                "compare the built artifact against, so the staff-graph route scan "
                "activates when this branch is updated after slice 4 lands.",
                flush=True,
            )
            raise SystemExit(0) from exc
        # Engines are lazy and no database is needed, but the IMPORT chain
        # needs the backend Python dependencies (the CI frontend-quality job
        # installs them next to the frontend build for exactly this scan).
        raise SystemExit(
            "the staff-graph route scan imports the REAL staff app, so it needs the "
            "backend Python dependencies on this interpreter "
            f"(missing: {exc.name}). Install them with `pip install -r backend/requirements.txt`."
        ) from exc

    return {(method, _normalize(path)) for method, path in iter_route_signatures(create_staff_app())}


def scan_dist(dist: pathlib.Path, served: set[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """Return (file, method, called-path) triples the staff app does not serve
    with that method (path absent, or served under a different verb)."""
    unmatched: list[tuple[str, str, str]] = []
    for js_file in sorted(dist.rglob("*.js")):
        blob = js_file.read_text(encoding="utf-8", errors="replace")
        for match in _PATH_LITERAL.finditer(blob):
            # Method association (see the module docstring): a method literal
            # in the bounded window AFTER the path belongs to this call; the
            # window ends early at the next call's /v1/ literal so a later
            # call's method is never mis-attributed. No literal in the window
            # -> GET, the api() helper's default.
            window = blob[match.end() : match.end() + _METHOD_WINDOW]
            next_path = _NEXT_PATH_LITERAL.search(window)
            if next_path is not None:
                window = window[: next_path.start()]
            method_match = _METHOD_LITERAL.search(window)
            method = method_match.group(1) if method_match else _DEFAULT_METHOD
            called = (method, _normalize(match.group(1)))
            if called not in served:
                unmatched.append((str(js_file.relative_to(dist)), method, match.group(1)))
    return unmatched


def run(dist: pathlib.Path) -> int:
    # Cheap check first (review R-10): a box missing BOTH the backend deps and
    # dist/staff should hear about the missing artifact, not a ModuleNotFound.
    if not dist.is_dir():
        print(
            f"staff artifact scan: {dist} does not exist — run the staff build first (npm run build in frontend/)",
            file=sys.stderr,
        )
        return 1
    served = staff_served_signatures()
    unmatched = scan_dist(dist, served)
    if unmatched:
        print(
            "FAIL: the staff artifact calls API routes the STAFF app does not serve with the called method (SPA<->origin drift):",
            file=sys.stderr,
        )
        for file, method, path in unmatched:
            print(f"  - {file}: {method} {path}", file=sys.stderr)
        print(
            "  Move the call to a staff-mounted route (or add the route to the staff app and its inventory);"
            " if the path IS staff-served, the METHOD is wrong — a wrong-verb call 405s/404s at runtime.",
            file=sys.stderr,
        )
        return 1
    print(
        f"staff artifact scan: every /v1/ path literal in {dist} is served by the staff app with the called method"
        f" ({len(served)} served (method, path) signatures)"
    )
    return 0


def run_self_test() -> int:
    """Prove the matcher catches the H-3 shape (participant-only route in the
    staff bundle), the method-mismatch shape (right path, wrong verb) and
    passes legitimate staff calls in every quoting style."""
    import tempfile

    # (METHOD, normalized-path) signature fixtures — the served set is the
    # same shape staff_served_signatures() returns. /v1/admin/events/*/
    # assignment is POST-only (the review's example route) and
    # /v1/auth/refresh is POST-only (as in the real API), which is what
    # proves the default-GET cases below.
    served = {
        ("GET", "/v1/admin/system/health"),
        ("GET", "/v1/admin/events/*/live"),
        ("POST", "/v1/admin/events/*/assignment"),
        ("GET", "/v1/admin/events/*/incidents"),
        ("GET", "/v1/leaderboard/*"),
        ("POST", "/v1/auth/refresh"),
    }
    failures = 0

    def case(name: str, blob: str, expect_pass: bool) -> None:
        nonlocal failures
        with tempfile.TemporaryDirectory() as tmp:
            dist = pathlib.Path(tmp)
            (dist / "assets").mkdir()
            (dist / "assets" / "staff-x.js").write_text(blob, encoding="utf-8")
            unmatched = scan_dist(dist, served)
            ok = (not unmatched) if expect_pass else bool(unmatched)
            print(f"  {'OK  ' if ok else 'FAIL'} ({'pass' if expect_pass else 'fail'} expected): {name}")
            if not ok:
                failures += 1

    case(
        "template-literal staff call",
        "var x=api(`/v1/admin/events/${eventId}/live`);",
        True,
    )
    case(
        "H-3 regression: participant-only route in staff bundle",
        "var x=api('/v1/assignments');",
        False,
    )
    case(
        "param-less staff call in double quotes",
        'var x=api("/v1/admin/system/health");',
        True,
    )
    case(
        "minifier-inlined ternary query fragment",
        'var x=api(`/v1/admin/events/${e}/incidents${n?"?limit=100":""}`);',
        True,
    )
    case(
        "query string is ignored for matching",
        "var x=api(`/v1/leaderboard/${stageId}?detail=full`);",
        True,
    )
    case(
        "participant-only workspace route",
        "var x=api(`/v1/workspaces/${id}/submit`);",
        False,
    )
    # --- method-awareness cases (REM-002 review H-3 follow-up) ---------------
    case(
        "right method passes (POST on a POST-only route)",
        'var x=api(`/v1/admin/events/${eventId}/assignment`,{method:"POST"});',
        True,
    )
    case(
        "WRONG method fails (GET on a POST-only route — the review's example)",
        'var x=api(`/v1/admin/events/${eventId}/assignment`,{method:"GET"});',
        False,
    )
    case(
        "single-quoted method literal with a template path",
        "var x=api(`/v1/admin/events/${id}/assignment`,{method:'POST'});",
        True,
    )
    case(
        "default-GET passes when the route serves GET (no method literal)",
        "var x=api(`/v1/leaderboard/${stageId}`);",
        True,
    )
    case(
        "default-GET FAILS when only POST is served (the api() default is enforced)",
        'var x=api("/v1/auth/refresh");',
        False,
    )
    case(
        "method literal beyond the window (next call's method, 500 chars later) is not mis-associated",
        'var a=api("/v1/auth/refresh");var pad="'
        + "x" * 500
        + '";var b=api(`/v1/admin/events/${e}/assignment`,{method:"POST"});',
        False,
    )
    case(
        "orphan method literal beyond the window (no next /v1/ literal) is not mis-associated",
        'var a=api("/v1/auth/refresh");var pad="' + "x" * 500 + '";var opts={method:"POST"};',
        False,
    )
    case(
        "next call's method within the window is not mis-associated (window stops at the next /v1/ literal)",
        'var a=api("/v1/auth/refresh");var b=api(`/v1/admin/events/${e}/assignment`,{method:"POST"});',
        False,
    )
    if failures:
        print(f"staff artifact scan self-test: {failures} case(s) FAILED", file=sys.stderr)
        return 1
    print("staff artifact scan self-test: all cases passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dist",
        default=str(REPO_ROOT / "frontend" / "dist" / "staff"),
        help="staff artifact directory (default: frontend/dist/staff)",
    )
    parser.add_argument("--self-test", action="store_true", help="run the matcher self-test against fixtures")
    args = parser.parse_args()
    if args.self_test:
        return run_self_test()
    return run(pathlib.Path(args.dist))


if __name__ == "__main__":
    sys.exit(main())
