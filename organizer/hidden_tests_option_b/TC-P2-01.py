"""Organizer-side hidden test for P2-01 (BUG-13). Generated artifact.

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


def test_tc_p2_01() -> None:
    app = start_app()
    try:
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
    finally:
        app.close()
