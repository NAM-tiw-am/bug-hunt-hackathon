"""Shared request validation helpers and the API error type.

Every helper raises :class:`ApiError`, which carries an HTTP status, a stable
code and a detail string. The central error handler turns those into the JSON
envelope used by the whole app. The small JavaScript coercion helpers below
are shared with the domain modules so ``|| ""`` and ``?? ""`` keep their
original semantics after translation.
"""

from __future__ import annotations

import math
import re

MAX_SAFE_INTEGER = 9007199254740991

# ECMAScript WhiteSpace + <USP> (including U+FEFF) plus the LineTerminators
# LF, CR, U+2028 and U+2029. Python's ``\s`` also strips U+0085 and U+001C..U+001F,
# which JavaScript keeps, so request input must not use ``str.strip()``.
_JS_WHITESPACE = r"[ \t\v\f\r\n\u00a0\ufeff\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]"
_WS = _JS_WHITESPACE[1:-1]
_EMAIL_RE = re.compile(rf"^[^{_WS}@]+@[^{_WS}@]+\.[^{_WS}@]+$")
_JS_TRIM_RE = re.compile(rf"^{_JS_WHITESPACE}+|{_JS_WHITESPACE}+$")
_CANONICAL_INT_RE = re.compile(r"^[1-9][0-9]*$")


class ApiError(Exception):
    """An error with an HTTP status, a stable code and a client-safe detail."""

    def __init__(self, status: int, code: str, detail: str | None = None) -> None:
        self.status = status
        self.code = code
        self.detail = detail or code
        super().__init__(self.detail)


def http_error(status: int, code: str, detail: str | None = None) -> ApiError:
    """Build (but do not raise) an :class:`ApiError`."""
    return ApiError(status, code, detail)


def _js_string(value: object) -> str:
    """Mirror JavaScript ``String(value)`` for JSON-ish values."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return ",".join("" if item is None else _js_string(item) for item in value)
    if isinstance(value, dict):
        return "[object Object]"
    return str(value)


def _js_truthy(value: object) -> bool:
    """Mirror JavaScript truthiness: 0, false, "", null and NaN are falsy."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0 and not (isinstance(value, float) and math.isnan(value))
    return bool(value)


def _js_string_falsy(value: object) -> str:
    """Mirror JavaScript ``String(value || "")``."""
    return _js_string(value) if _js_truthy(value) else ""


def _js_nullish_string(value: object) -> str:
    """Mirror JavaScript ``String(value ?? "")``."""
    return "" if value is None else _js_string(value)


def _js_trim(value: str) -> str:
    """Mirror JavaScript ``String.prototype.trim()``.

    Unlike ``str.strip()`` this removes U+FEFF but keeps U+0085 and U+001C..U+001F.
    """
    return _JS_TRIM_RE.sub("", value)


def _js_length(value: str) -> int:
    """Mirror JavaScript ``String.length`` in UTF-16 code units.

    ``surrogatepass`` keeps lone surrogates (possible after JSON decoding) as
    one code unit each, the same as a JavaScript string.
    """
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def require_string(value: object, field: str, min: int = 1, max: int = 200) -> str:
    """Trim a string field and enforce inclusive length bounds."""
    raw = _js_trim(_js_nullish_string(value))
    length = _js_length(raw)
    if length < min:
        raise http_error(400, "field_invalid", f"{field} must be at least {min} characters.")
    if length > max:
        raise http_error(400, "field_invalid", f"{field} is capped at {max} characters.")
    return raw


def require_email(value: object) -> str:
    """Trim and lowercase an email address, then check its shape."""
    raw = _js_trim(_js_nullish_string(value)).lower()
    if not _EMAIL_RE.match(raw):
        raise http_error(400, "email_invalid", "That does not look like an email address.")
    return raw


def require_int(value: object, field: str, code: str = "field_invalid") -> int:
    """Accept a positive safe integer (or integral JSON float) or a canonical string."""
    is_number = isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_SAFE_INTEGER
    # JSON has one number type: 2 and 2.0 both reach JS requireInt as number 2.
    is_integral_float = isinstance(value, float) and value.is_integer() and 0 < value <= MAX_SAFE_INTEGER
    is_canonical_string = (
        isinstance(value, str) and _CANONICAL_INT_RE.match(value) is not None and int(value) <= MAX_SAFE_INTEGER
    )
    if not is_number and not is_integral_float and not is_canonical_string:
        raise http_error(400, code, f"{field} must be a positive integer.")
    return int(value)
