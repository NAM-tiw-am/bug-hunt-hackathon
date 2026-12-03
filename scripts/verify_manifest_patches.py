#!/usr/bin/env python3
"""Dry-run: verify every patch find-text in an injection manifest matches its
target tree exactly once, without writing anything.

Usage: python scripts/verify_manifest_patches.py <manifest.json> <tree-dir>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main() -> int:
    manifest_path = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "organizer" / "injection-manifest.json"
    tree = Path(sys.argv[2]) if len(sys.argv) > 2 else REPO / "challenge-app"
    manifest = json.loads(manifest_path.read_text())
    problems = []
    applied = 0
    for entry in manifest["entries"]:
        for patch in entry["patches"]:
            target = tree / patch["file"]
            if not target.exists():
                problems.append(f"{entry['ticket']}: missing file {patch['file']}")
                continue
            text = target.read_text(encoding="utf-8")
            count = text.count(patch["find"])
            if count == 0:
                problems.append(
                    f"{entry['ticket']}: find text NOT FOUND in {patch['file']}:\n---\n{patch['find'][:300]}\n---"
                )
            elif count > 1:
                problems.append(f"{entry['ticket']}: find text matches {count}x in {patch['file']}")
            else:
                applied += 1
    print(f"checked {manifest_path.name} against {tree}: {applied} patches match exactly once")
    if problems:
        print(f"\n{len(problems)} PROBLEMS:")
        for p in problems:
            print("==", p)
        return 1
    print("all patch find texts match exactly once")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
