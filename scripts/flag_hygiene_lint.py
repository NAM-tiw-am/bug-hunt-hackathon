#!/usr/bin/env python3
"""Flag hygiene lint: no event flag plaintext may be committed (AUD-041).

The side quest plaintexts and FLAG-1 are generated at packaging time into
untracked organizer-only manifests (organizer/sidequest-plaintext.json and
organizer/flag-1-plaintext.json). This lint makes committing them fail:

1. The generated plaintext manifests and the side quest pack (which encodes
   the answers) must not be tracked by git.
2. When plaintext manifests are present locally, every committed blob is
   scanned for the live plaintext values, both verbatim and as base64
   fragments (the audit routes and the pack surface the flags as encoded
   chunks, so a fragment that decodes into a live plaintext is treated as
   committed plaintext too).

Without local manifests only check 1 runs, so a fresh clone passes until the
packaging step has produced values; once it has, any commit carrying those
values (or fragments of them) fails. Synthetic FLAG{...} fixtures under
backend/tests and format examples in docs are dev-only values, not event
flags, and are intentionally not flagged by this lint.

Usage: python scripts/flag_hygiene_lint.py  (exit 1 on findings)
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ORGANIZER = REPO / "organizer"

# Generated answer material that must never be tracked.
BANNED_TRACKED_PATHS = (
    "organizer/sidequest-plaintext.json",
    "organizer/flag-1-plaintext.json",
)
BANNED_TRACKED_PREFIXES = ("organizer/sidequest-pack/",)

# Scanning bounds: blobs above this size and binary blobs cannot carry a
# meaningful flag substring scan and are skipped.
MAX_BLOB_BYTES = 2_000_000
MIN_DECODED_FRAGMENT_BYTES = 8

_B64_TOKEN_RE = r"[A-Za-z0-9+/]{8,}={0,2}"


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True)


def load_flag_plaintexts() -> list[str]:
    """Read the live event flag plaintexts from the local manifests.

    Returns an empty list when the manifests are absent (fresh clone before
    packaging); the value scan then has nothing to enforce.
    """
    plaintexts: list[str] = []
    for path in (ORGANIZER / "sidequest-plaintext.json", ORGANIZER / "flag-1-plaintext.json"):
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for row in data.get("flags", []):
            value = str(row.get("plaintext", "")).strip()
            if value:
                plaintexts.append(value)
        embedded = data.get("flag_1")
        if isinstance(embedded, dict):
            value = str(embedded.get("plaintext", "")).strip()
            if value:
                plaintexts.append(value)
    return sorted(set(plaintexts))


def tracked_paths() -> list[str]:
    proc = _git("ls-files", "-z")
    return [p for p in proc.stdout.split("\0") if p]


def _head_blobs(paths: list[str]) -> list[tuple[str, bytes]]:
    """Read the committed (HEAD) content of the given tracked paths."""
    if not paths:
        return []
    proc = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=REPO,
        input=("\n".join(f"HEAD:{p}" for p in paths) + "\n").encode("utf-8"),
        capture_output=True,
        check=True,
    )
    blobs: list[tuple[str, bytes]] = []
    stream = proc.stdout
    offset = 0
    for path in paths:
        line_end = stream.index(b"\n", offset)
        header = stream[offset:line_end].decode("utf-8", errors="replace")
        offset = line_end + 1
        if header.endswith(("missing", "ambiguous")):
            blobs.append((path, b""))
            continue
        size = int(header.rsplit(" ", 1)[1])
        content = stream[offset : offset + size]
        offset += size + 1  # trailing LF after the content
        blobs.append((path, content))
    return blobs


def decoded_fragment_hits(text: str, plaintexts: list[str]) -> list[str]:
    """Return the base64 tokens whose decoded bytes overlap a live plaintext.

    A hit is either a fragment of a plaintext (decoded bytes are a substring
    of it) or a decoded payload containing a full plaintext.
    """
    hits = []
    encoded_plaintexts = [p.encode("utf-8") for p in plaintexts]
    for token in set(re.findall(_B64_TOKEN_RE, text)):
        candidate = token + "=" * (-len(token) % 4)
        try:
            decoded = base64.b64decode(candidate, validate=True)
        except ValueError:  # binascii.Error subclasses ValueError
            continue
        if not MIN_DECODED_FRAGMENT_BYTES <= len(decoded) <= 4096:
            continue
        for encoded in encoded_plaintexts:
            if decoded in encoded or encoded in decoded:
                hits.append(token)
                break
    return sorted(hits)


def collect_findings() -> list[str]:
    findings: list[str] = []
    tracked = tracked_paths()
    for path in tracked:
        if path in BANNED_TRACKED_PATHS or path.startswith(BANNED_TRACKED_PREFIXES):
            findings.append(f"{path} is tracked but must stay untracked (generated answer material)")
    plaintexts = load_flag_plaintexts()
    if not plaintexts:
        return findings
    blobs = _head_blobs(tracked)
    for path, content in blobs:
        if not content or len(content) > MAX_BLOB_BYTES or b"\x00" in content:
            continue
        text = content.decode("utf-8", errors="replace")
        for plaintext in plaintexts:
            if plaintext in text:
                findings.append(f"{path}: committed content contains a live flag plaintext")
                break
        else:
            hits = decoded_fragment_hits(text, plaintexts)
            if hits:
                findings.append(
                    f"{path}: committed content contains base64 fragment(s) of a live flag plaintext "
                    f"(tokens: {', '.join(hits[:3])})"
                )
    return findings


def main() -> int:
    findings = collect_findings()
    if findings:
        print("FLAG HYGIENE LINT FAILED:", file=sys.stderr)
        for finding in findings:
            print(f"  - {finding}", file=sys.stderr)
        print(
            "Generated flag material must stay untracked. If this commit is intentional, "
            "rotate the event flags with: python scripts/build_marina_challenge.py --flags-only --regenerate-flags",
            file=sys.stderr,
        )
        return 1
    print("flag hygiene lint: no committed flag plaintext or encoded fragment")
    return 0


if __name__ == "__main__":
    sys.exit(main())
