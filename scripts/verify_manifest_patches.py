#!/usr/bin/env python3
"""Verify an injection manifest applies cleanly to a pristine challenge tree.

Patches are order-dependent across entries: blessing patches rewrite parts of
the tree that later entries' find texts target (the bookmark blessings land
before the BUG-18 finds in the same files), and one entry can create a file
that only exists after injection (the Option B pytest.ini). Checking each
find text against the pristine tree therefore reports false NOT FOUND results.

This tool replays the manifest sequentially over a throwaway copy of the
tree, using the builder's own `apply_patches` as the single source of truth
for patch semantics (single-occurrence replacement, create-file patches where
`find` is empty, loud failure on drift). It reports per-entry results, flags
no-op patches (find == replace, which would indicate manifest rot), and exits
non-zero if any entry fails.

Usage:
    python scripts/verify_manifest_patches.py [<manifest.json> [<tree-dir>]]

Defaults: organizer/injection-manifest.json against challenge-app/ (Option A).
For Option B pass organizer/injection-manifest-option-b.json and
challenge-app-option-b/.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_marina_challenge", REPO / "scripts" / "build_marina_challenge.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    manifest_path = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "organizer" / "injection-manifest.json"
    tree = Path(sys.argv[2]) if len(sys.argv) > 2 else REPO / "challenge-app"
    if not manifest_path.is_file():
        print(f"manifest not found: {manifest_path}", file=sys.stderr)
        return 2
    if not tree.is_dir():
        print(f"tree not found: {tree}", file=sys.stderr)
        return 2

    builder = _load_builder()
    manifest = json.loads(manifest_path.read_text())
    entries = manifest["entries"]
    total_patches = sum(len(entry["patches"]) for entry in entries)
    print(
        f"replaying {manifest_path.name} ({len(entries)} entries, {total_patches} patches) sequentially against {tree}"
    )

    problems: list[str] = []
    ok_entries = 0
    with tempfile.TemporaryDirectory(prefix="verify-manifest-") as tmp:
        work = Path(tmp) / "tree"
        builder.copy_tree(tree, work, npm_install=False)
        for index, entry in enumerate(entries, start=1):
            ticket = entry["ticket"]
            stderr = io.StringIO()
            try:
                with contextlib.redirect_stderr(stderr):
                    applied = builder.apply_patches({"entries": [entry]}, work)
            except SystemExit:
                detail = stderr.getvalue().strip().replace("\n", "\n    ")
                problems.append(f"entry {index:02d} ({ticket}): patches do not apply\n    {detail}")
                continue
            noops = [a for a in applied if not a["changed"]]
            if noops:
                files = ", ".join(sorted({a["file"] for a in noops}))
                problems.append(
                    f"entry {index:02d} ({ticket}): {len(noops)} no-op patch(es) (find == replace) in {files}"
                )
                continue
            ok_entries += 1
            print(f"  ok   {index:02d} {ticket}: {len(applied)} patch(es) applied")

    if problems:
        print(f"\n{len(problems)} PROBLEM(S):")
        for problem in problems:
            print("==", problem)
        print(f"\n{ok_entries}/{len(entries)} entries applied cleanly; manifest verification FAILED")
        return 1
    print(f"\nall {len(entries)} entries applied cleanly ({total_patches} patches)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
