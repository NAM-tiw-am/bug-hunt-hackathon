#!/usr/bin/env python3
"""Dev helper: make Level 2 workspace reachable (one script per workspace).

Usage:
  backend/.venv/bin/python scripts/checkout_level2_workspace.py [--event-id ...] [--email user@example.com] [--dry-run]
  docker exec -i bug-hunt-hackathon-staff-api-1 python - --level 2 < scripts/checkout_level_workspace.py
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

# ensure scripts dir is importable when run as a file
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.argv = [sys.argv[0], "--level", "2", *sys.argv[1:]]
runpy.run_path(str(Path(__file__).resolve().parent / "checkout_level_workspace.py"), run_name="__main__")
