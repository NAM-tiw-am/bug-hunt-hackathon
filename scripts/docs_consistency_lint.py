#!/usr/bin/env python3
"""AUD-007 / DEC-3: keep participant-facing docs on the four-level flow.

Fails when the participant handbook, competition rules or terms of use
regress to the retired v1 report-desk flow (including the retired lobby
wording), reintroduce the organizer-only worked-example leak, or drift
apart from the authoritative /rules text served from backend/seed.py.

Run: python scripts/docs_consistency_lint.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HANDBOOK = ROOT / "docs" / "PARTICIPANT_HANDBOOK.md"
RULES = ROOT / "docs" / "COMPETITION_RULES.md"
TERMS = ROOT / "docs" / "TERMS_OF_USE.md"
SEED = ROOT / "backend" / "seed.py"

# The four level names, exactly as seeded in backend/seed.py LEVEL_NAMES.
LEVEL_NAMES = [
    "Level 1: Find the Bugs",
    "Level 2: Trace the Cross-File Defect",
    "Level 3: Repair and Side Quest",
    "Level 4: Tests and Documentation",
]

# Retired v1 report-desk flow, the organizer leak warning, and the leaked
# worked example (missing-LIKE-wildcards search defect in db.js) must not appear
# in participant-facing docs.
BANNED = [
    "lobby",
    "/app/workspace",
    "report desk",
    "12 active reports",
    "80 reports per round",
    "80 per round",
    "per-file cooldown",
    "publication warning for organizers",
    "leaks an answer",
    "wildcard",
    "db.js",
]

# Each participant doc must name all four levels.
REQUIRED_IN_EACH = ["four levels", "Level 1", "Level 2", "Level 3", "Level 4"]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def norm(text: str) -> str:
    """Collapse all whitespace runs to single spaces for robust matching."""
    return re.sub(r"\s+", " ", text)


def main() -> int:
    errors: list[str] = []
    handbook = read(HANDBOOK)
    rules = read(RULES)
    seed = read(SEED)
    handbook_n = norm(handbook)
    rules_n = norm(rules)

    for label, text_n in (
        ("PARTICIPANT_HANDBOOK.md", handbook_n),
        ("COMPETITION_RULES.md", rules_n),
    ):
        low = text_n.lower()
        for needle in BANNED:
            if needle.lower() in low:
                errors.append(f"{label}: retired/leaked term {needle!r} must not appear")
        for needle in REQUIRED_IN_EACH:
            if needle.lower() not in low:
                errors.append(f"{label}: missing required four-level reference {needle!r}")

    # AUD-037 closure guard: the terms of use are participant-facing prose of
    # the same class as the handbook/rules, so the retired-lobby wording must
    # not regress there either. The flow-teaching REQUIRED_IN_EACH check does
    # not apply to this doc.
    terms_n = norm(read(TERMS))
    terms_low = terms_n.lower()
    for needle in BANNED:
        if needle.lower() in terms_low:
            errors.append(f"TERMS_OF_USE.md: retired/leaked term {needle!r} must not appear")

    # The handbook must name each level exactly as seeded.
    for name in LEVEL_NAMES:
        if name not in handbook_n:
            errors.append(f"PARTICIPANT_HANDBOOK.md: missing level name {name!r}")

    # The authoritative /rules text must agree on the four level names.
    rules_md_match = re.search(r'RULES_MD = """(.*?)"""', seed, re.DOTALL)
    if not rules_md_match:
        errors.append("backend/seed.py: could not locate RULES_MD")
    else:
        rules_md_n = norm(rules_md_match.group(1))
        for name in LEVEL_NAMES:
            if name not in rules_md_n:
                errors.append(f"backend/seed.py RULES_MD: missing level name {name!r}")
        for needle in ("four levels", "Level 3", "Level 4"):
            if needle.lower() not in rules_md_n.lower():
                errors.append(f"backend/seed.py RULES_MD: missing {needle!r}")

    if errors:
        print("docs consistency lint FAILED:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    print("docs consistency lint OK (four-level handbook, rules, and /rules agree)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
