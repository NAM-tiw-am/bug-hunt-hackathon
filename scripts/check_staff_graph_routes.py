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

Run after ``npm run build`` in frontend/ (both artifacts). CI:
.github/workflows/ci.yml frontend-quality job, next to the participant
bundle scan. Self-test mode proves the matcher detects the H-3 shape.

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


def staff_served_paths() -> set[str]:
    """The normalized set of paths the staff app serves (built in-process).

    Creating the app registers every router without touching the database
    (engines connect lazily); this is the same construction the route
    inventory tests pin, so the check can never drift from what the tests
    assert.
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

    return {_normalize(path) for _method, path in iter_route_signatures(create_staff_app())}


def scan_dist(dist: pathlib.Path, served: set[str]) -> list[tuple[str, str]]:
    """Return (file, called-path) pairs whose path the staff app does not serve."""
    unmatched: list[tuple[str, str]] = []
    for js_file in sorted(dist.rglob("*.js")):
        blob = js_file.read_text(encoding="utf-8", errors="replace")
        for match in _PATH_LITERAL.finditer(blob):
            called = _normalize(match.group(1))
            if called not in served:
                unmatched.append((str(js_file.relative_to(dist)), match.group(1)))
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
    served = staff_served_paths()
    unmatched = scan_dist(dist, served)
    if unmatched:
        print(
            "FAIL: the staff artifact calls API paths the STAFF app does not serve (SPA<->origin drift):",
            file=sys.stderr,
        )
        for file, path in unmatched:
            print(f"  - {file}: {path}", file=sys.stderr)
        print(
            "  Move the call to a staff-mounted route (or add the route to the staff app and its inventory).",
            file=sys.stderr,
        )
        return 1
    print(
        f"staff artifact scan: every /v1/ path literal in {dist} is served by the staff app ({len(served)} served signatures)"
    )
    return 0


def run_self_test() -> int:
    """Prove the matcher catches the H-3 shape (participant-only route in the
    staff bundle) and passes legitimate staff calls in every quoting style."""
    import tempfile

    served = {
        "/v1/admin/system/health",
        "/v1/admin/events/*/live",
        "/v1/admin/events/*/assignment",
        "/v1/admin/events/*/incidents",
        "/v1/leaderboard/*",
        "/v1/auth/refresh",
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
