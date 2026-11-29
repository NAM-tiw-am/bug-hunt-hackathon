"""Pytest suite for the FastAPI Marina challenge app (Option B).

The suite is a package so ``test.__init__`` runs before any test module is
imported, even by third-party collection hooks. Put the application root on
sys.path and select the in-memory database here, before config snapshots env.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["MARINA_DB"] = ":memory:"
_APP_ROOT = str(Path(__file__).resolve().parents[1])
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)
