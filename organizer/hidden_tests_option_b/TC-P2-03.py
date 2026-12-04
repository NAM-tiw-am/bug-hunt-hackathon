"""Organizer-side hidden test for P2-03 (BUG-15). Generated artifact.

Gate: fails on the injected build, passes on the repaired reference build.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

APP_ROOT = Path(os.environ["APP_ROOT"]).resolve()
os.environ["MARINA_DB"] = ":memory:"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# Mirror the tree's test/conftest.py import-time setup, widened to the whole
# stdlib http family: pytest has already imported http.client etc. from the
# stdlib package, and the challenge's http package (which extends its path to
# the stdlib one) must win every later `import http.*` with a clean parent.
for _name in [k for k in sys.modules if k == "http" or k.startswith("http.")]:
    del sys.modules[_name]
import test.conftest  # noqa: F401  (import-time setup, no fixtures needed)

from test.helpers.db import open_db
from test.helpers.http import cookie_max_age, register_user, start_app


def test_tc_p2_03() -> None:
    app = start_app()
    try:
        from domain import search as search_domain

        assert search_domain.build_like_pattern("net") == "%net%", "build_like_pattern wraps the term in wildcards"
        res = app.call("GET", "/api/search?q=subnet")
        assert any("subnet" in row["title"].lower() for row in res.body["results"]), "prefix search finds the seeded note"
        unit_source = (APP_ROOT / "test" / "unit" / "domain" / "test_search.py").read_text(encoding="utf-8")
        assert "%net%" in unit_source, "the shipped unit test asserts the wildcard pattern"
    finally:
        app.close()
