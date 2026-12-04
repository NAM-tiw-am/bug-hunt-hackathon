"""Organizer-side hidden test for P2-08 (BUG-20). Generated artifact.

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


def test_tc_p2_08() -> None:
    app = start_app()
    try:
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
    finally:
        app.close()
