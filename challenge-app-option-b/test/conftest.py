"""Shared pytest configuration for the Option B suite.

The app config snapshots environment overrides at import time, so MARINA_DB
must be set before any test module imports the application.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ["MARINA_DB"] = ":memory:"
_APP_ROOT = str(Path(__file__).resolve().parents[1])
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

# ROS's launch_testing plugin imports every __init__.py, including http/middleware/.
# If the stdlib http package was cached first, that import resolves to
# http.middleware in the stdlib and fails. Drop the cached stdlib package so the
# challenge's http package (which extends its path to the stdlib one) is used.
_cached_http = sys.modules.get("http")
if _cached_http is not None and not str(Path(getattr(_cached_http, "__file__", "") or "").resolve()).startswith(
    _APP_ROOT
):
    del sys.modules["http"]


@pytest.fixture(autouse=True)
def _reset_app_state() -> Any:
    """Give every test a fresh database singleton and empty limiter buckets."""
    from http.middleware.rate_limit import reset_buckets

    from db.client import reset_db_for_test

    from test.helpers.http import reset_user_counter

    reset_db_for_test()
    reset_buckets()
    reset_user_counter()
    yield
    reset_db_for_test()
    reset_buckets()
