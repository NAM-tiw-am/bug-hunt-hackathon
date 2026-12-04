"""Organizer-side hidden test for P1-04 (BUG-04). Generated artifact.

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


def test_tc_p1_04() -> None:
    app = start_app()
    try:
        res = app.call("GET", "/api/notes?subject=networks")
        assert res.status == 200
        assert len(res.body["notes"]) == 3, f"expected only networks notes, got {len(res.body['notes'])}"
        assert all(note["subject"] == "networks" for note in res.body["notes"]), "expected only networks notes"
    finally:
        app.close()
