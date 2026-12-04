"""Organizer-side hidden test for P2-06 (BUG-18). Generated artifact.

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


def test_tc_p2_06() -> None:
    app = start_app()
    try:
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
    finally:
        app.close()
