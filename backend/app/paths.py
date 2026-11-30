"""Path normalization for virtual repository paths stored in the database."""

import posixpath
import re


def normalize_virtual_path(path: str) -> str | None:
    """Return a canonical slash-separated relative path, or None if unsafe."""
    if not path or "\x00" in path or any(ord(ch) < 0x20 for ch in path):
        return None
    normalized = posixpath.normpath(path.replace("\\", "/"))
    if normalized in ("", ".", "..") or normalized.startswith(("../", "/")) or re.match(r"^[A-Za-z]:", normalized):
        return None
    return normalized
