"""Organizer-side hidden test for P2-02 (BUG-14). Generated artifact.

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


def test_tc_p2_02() -> None:
    app = start_app()
    try:
        from domain import notes as notes_domain

        assert notes_domain.normalize_subject("networks") == "networks", "normalize_subject must return the slug"
        res = app.call("GET", "/api/notes?subject=networks")
        assert len(res.body["notes"]) == 3, "the subject filter works through the API"
        tags = app.call("GET", "/api/tags/3/notes")
        assert tags.status == 200, "the tag filter path still works"
    finally:
        app.close()
