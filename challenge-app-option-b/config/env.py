"""Environment overrides. Anything set here wins over config/default.py.

MARINA_PORT       legacy config-shape knob; unused (listener fixed at 127.0.0.1:8081).
MARINA_HOST       legacy config-shape knob; unused (listener fixed at 127.0.0.1:8081).
MARINA_DB         sqlite database file path; ":memory:" is supported.
MARINA_PAGE_LIMIT default page size for list endpoints, in rows.
MARINA_DIGEST_S   admin digest worker cadence, in seconds.
"""

import os
import re

from config import default

# The upper bound used by JavaScript's Number.isSafeInteger.
MAX_SAFE_INTEGER = 9007199254740991


def positive_int(raw: str | None, fallback: int) -> int:
    """Accept only a whole positive ASCII number, as config/env.js does."""
    text = raw.strip() if isinstance(raw, str) else raw
    if not isinstance(text, str) or re.fullmatch(r"[0-9]+", text) is None:
        return fallback
    try:
        # Strip leading zeros so a long but valid digit string is not rejected
        # by Python's integer string length cap.
        number = int(text.lstrip("0") or "0")
    except ValueError:
        return fallback
    return number if 0 < number <= MAX_SAFE_INTEGER else fallback


def page_limit_from(raw: str | None) -> int:
    return positive_int(raw, default.page_limit)


port = positive_int(os.getenv("MARINA_PORT"), default.port)
host = os.getenv("MARINA_HOST") or default.host
database_file = os.getenv("MARINA_DB") or default.database_file
page_limit = page_limit_from(os.getenv("MARINA_PAGE_LIMIT"))
digest_interval_seconds = positive_int(os.getenv("MARINA_DIGEST_S"), default.digest_interval_seconds)
