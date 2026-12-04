"""Organizer-side hidden test for P2-04 (BUG-16). Generated artifact.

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


def test_tc_p2_04() -> None:
    app = start_app()
    try:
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
    finally:
        app.close()
