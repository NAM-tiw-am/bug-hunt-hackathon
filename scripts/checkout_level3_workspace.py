#!/usr/bin/env python3
"""Dev helper: make Level 3 workspace reachable (one script per workspace).

Usage:
  backend/.venv/bin/python scripts/checkout_level3_workspace.py [--event-id ...] [--email user@example.com] [--dry-run]
  docker exec -i bug-hunt-hackathon-staff-api-1 python - --level 3 < scripts/checkout_level_workspace.py
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.argv = [sys.argv[0], "--level", "3", *sys.argv[1:]]
runpy.run_path(str(Path(__file__).resolve().parent / "checkout_level_workspace.py"), run_name="__main__")
