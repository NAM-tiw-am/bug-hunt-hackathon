"""Organizer-side hidden test for P1-12 (BUG-12). Generated artifact.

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


def test_tc_p1_12() -> None:
    app = start_app()
    try:
        payload = {"email": "tc12@test.edu", "name": "Tc Twelve", "password": "correct-horse-1"}
        first = app.call("POST", "/api/auth/register", body=payload)
        assert first.status == 201
        second = app.call("POST", "/api/auth/register", body=payload)
        assert second.status == 409, f"expected a 409 for duplicate registration, got {second.status}"
    finally:
        app.close()
