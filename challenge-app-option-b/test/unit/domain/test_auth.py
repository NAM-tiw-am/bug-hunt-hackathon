"""Password hashing tests (Option A: test/unit/domain/auth.test.js)."""

from __future__ import annotations

from domain import auth


def test_hash_password_uses_a_fresh_salt_per_account() -> None:
    """The same password must not produce the same stored digest twice."""
    first = auth.hash_password("correct-horse-1")
    second = auth.hash_password("correct-horse-1")
    assert first != second, "same password must not produce the same stored digest"
    assert first.split("$")[1] != second.split("$")[1], "salts must differ between accounts"


def test_stored_digests_keep_the_documented_three_part_format() -> None:
    """Stored hashes are scrypt$<16-byte salt>$<32-byte digest>."""
    stored = auth.hash_password("correct-horse-1")
    parts = stored.split("$")
    assert len(parts) == 3
    assert parts[0] == "scrypt"
    assert len(bytes.fromhex(parts[1])) == 16
    assert len(bytes.fromhex(parts[2])) == 32


def test_verify_password_accepts_the_right_password_and_rejects_wrong_ones() -> None:
    """Verification is strict for wrong passwords and malformed stored hashes."""
    stored = auth.hash_password("correct-horse-1")
    assert auth.verify_password("correct-horse-1", stored) is True
    assert auth.verify_password("wrong-horse", stored) is False
    assert auth.verify_password("correct-horse-1", "garbage") is False
    assert auth.verify_password("correct-horse-1", None) is False
