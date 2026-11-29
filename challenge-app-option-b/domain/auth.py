"""Password hashing with a per-account random salt.

The stored format is ``scrypt$<saltHex>$<digestHex>``. Verification is
constant-time so response timing cannot reveal how many characters matched.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from http.middleware.validate import _js_string, _js_string_falsy

SCRYPT_PARAMS = {"N": 16384, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}
SALT_BYTES = 16
KEY_LEN = 32


def _derive(password: str, salt: bytes, key_len: int) -> bytes:
    return hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=SCRYPT_PARAMS["N"],
        r=SCRYPT_PARAMS["r"],
        p=SCRYPT_PARAMS["p"],
        maxmem=SCRYPT_PARAMS["maxmem"],
        dklen=key_len,
    )


def _buffer_from_hex(text: str) -> bytes:
    """Mirror ``Buffer.from(text, "hex")`` without raising on malformed input."""
    result = bytearray()
    for index in range(0, len(text) - 1, 2):
        try:
            result.append(int(text[index : index + 2], 16))
        except ValueError:
            break
    return bytes(result)


def hash_password(password: object) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _derive(_js_string(password), salt, KEY_LEN)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: object, stored: object) -> bool:
    parts = _js_string_falsy(stored).split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    salt = _buffer_from_hex(parts[1])
    expected = _buffer_from_hex(parts[2])
    if len(salt) != SALT_BYTES or len(expected) != KEY_LEN:
        return False
    actual = _derive(_js_string(password), salt, len(expected))
    return len(actual) == len(expected) and hmac.compare_digest(actual, expected)
