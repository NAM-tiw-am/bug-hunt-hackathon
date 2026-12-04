"""Organizer-side hidden test for P2-05 (BUG-17). Generated artifact.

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


def test_tc_p2_05() -> None:
    app = start_app()
    try:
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
    finally:
        app.close()
