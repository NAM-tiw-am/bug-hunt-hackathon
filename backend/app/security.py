"""Security primitives: Argon2id password hashing, JWT access tokens, refresh token
families with rotation and reuse detection, HMAC receipt codes.

Implements AUTH-01..AUTH-07 from the blind-spot register:
- Access tokens: short-lived signed JWT, algorithm pinned, sid/jti/tv claims.
- Access tokens live in client memory only; the refresh token is an opaque
  HttpOnly/Secure/SameSite=Strict cookie scoped to /v1/auth/refresh.
- Refresh reuse outside the grace window revokes the whole family (session).
- Password hashing uses Argon2id with OWASP-minimum parameters.
"""

# REM-002: the GT credential lives in db.py (gt_engine); this module never imports it: evaluator paths only.

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from .config import settings

# REM-072: Argon2 resource bounds come from settings so operators can size the
# hash/verify cost for the deployment instead of hardcoded defaults. The
# process-global semaphore below bounds concurrent verification CPU/memory
# (audit Bug 3): it lives here rather than in the routers so every hash/verify
# call site (login, first-password capture, step-up, admin resets) is covered
# by one bound.
_ph = PasswordHasher(
    time_cost=settings.argon2_time_cost,
    memory_cost=settings.argon2_memory_cost,
    parallelism=settings.argon2_parallelism,
)  # OWASP-minimum baseline (AUTH-07)

# The auth routes are sync handlers that Starlette runs in its threadpool, so
# a threading semaphore is the right primitive: it serializes the Argon2
# section without blocking the event loop. The bound is process-local on
# purpose; capping aggregate concurrency across replicas stays the per-IP /
# per-email rate limits' job.
_argon2_slots = threading.BoundedSemaphore(max(1, int(settings.argon2_max_concurrent)))

# REM-026: the refresh cookie MUST be set with Secure, HttpOnly, SameSite=Strict
# and Path=/v1/auth (attributes live in routers/auth.py, where the cookie is issued);
# this key only encrypts the successor token handed back inside that cookie.
_fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.jwt_secret.encode()).digest()))


def hash_password(password: str) -> str:
    with _argon2_slots:
        return _ph.hash(password)


# A fixed, non-user hash keeps credential failures for unknown or
# passwordless accounts on the same Argon2 verification path as bad passwords.
# It is never accepted as a valid credential, even in the astronomically unlikely
# event that a request supplies the fixed dummy input.
_DUMMY_PASSWORD_HASH = _ph.hash("bughunt-dummy-credential-not-for-authentication")


def verify_password(password: str, password_hash: str | None) -> bool:
    dummy = password_hash is None
    encoded_hash = password_hash if password_hash is not None else _DUMMY_PASSWORD_HASH
    with _argon2_slots:
        try:
            verified = _ph.verify(encoded_hash, password)
        except VerifyMismatchError:
            verified = False
        except (VerificationError, InvalidHashError):
            # Malformed or foreign-format hashes are unverifiable, never fatal.
            verified = False
    return verified and not dummy


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


# F-A-02: versioned key material for the keyed families (receipts, flags, IP
# hashes, audit chain). Version 0 returns jwt_secret unchanged, so existing
# rows verify byte-for-byte; version N>0 uses the Nth retired secret (oldest
# first) from jwt_secret_rotated. Rotation is therefore a config change plus a
# version bump, with a verification path that also tries the retired keys.
def key_material(version: int | None = None) -> bytes:
    version = settings.security_key_version if version is None else version
    if version <= 0:
        return settings.jwt_secret.encode()
    rotated = [s.strip() for s in settings.jwt_secret_rotated.split(",") if s.strip()]
    idx = version - 1
    if 0 <= idx < len(rotated):
        return rotated[idx].encode()
    return settings.jwt_secret.encode()


# F-A-06: domain-separated key for the keyed audit-chain hash. The key is
# derived from JWT_SECRET so a single secret rotation re-keys the chain; the
# 'audit-chain-v1' label prevents cross-use with any other HMAC family.
_audit_chain_key = hashlib.sha256(b"audit-chain-v1|" + settings.jwt_secret.encode()).digest()


def audit_chain_hash(material: str, algo: str = "hmac") -> str:
    """Hash one audit chain link with the row's algorithm.

    ``hmac`` (new rows) is keyed; ``sha256`` (historical rows) is the legacy
    unkeyed digest, kept so existing chains still verify after the upgrade.
    """
    if algo == "hmac":
        return hmac.new(_audit_chain_key, material.encode(), hashlib.sha256).hexdigest()
    return hashlib.sha256(material.encode()).hexdigest()


def token_hash(raw_token: str) -> str:
    return sha256_hex(raw_token)


def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def encrypt_successor(raw_token: str) -> str:
    return _fernet.encrypt(raw_token.encode()).decode()


def decrypt_successor(blob: str) -> str | None:
    try:
        return _fernet.decrypt(blob.encode()).decode()
    except InvalidToken:
        return None


# --- access tokens -----------------------------------------------------------


def create_access_token(
    *, user_id: str, session_id: str, role: str, token_version: int, event_id: str | None = None
) -> tuple[str, datetime]:
    # REM-025: fail closed: a production deployment must never sign tokens with
    # the well-known development secret that ships in config.py defaults.
    if settings.environment == "production" and settings.jwt_secret == "dev-only-insecure-secret-replace-me":
        raise RuntimeError("refusing to issue access tokens: jwt_secret is the development default in production")
    now = datetime.now(UTC)
    exp = now + timedelta(seconds=settings.access_token_ttl_s)
    claims = {
        "iss": "bughunt-api",
        "aud": "bughunt-participant" if role == "participant" else "bughunt-admin",
        "sub": user_id,
        "sid": session_id,
        "role": role,
        "tv": token_version,  # token_version bump revokes all tokens (password reset, disqualification)
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": secrets.token_hex(8),
    }
    if event_id:
        claims["evt"] = event_id
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, exp


def decode_access_token(token: str) -> dict:
    """Pinned-algorithm decode with iss/aud verification (AUTH-03)."""
    # Admin/reviewer tokens use the admin audience; try both but never allow alg confusion.
    for aud in ("bughunt-participant", "bughunt-admin"):
        try:
            return jwt.decode(
                token,
                settings.jwt_secret,
                algorithms=[settings.jwt_algorithm],  # pinned: any other alg is rejected
                audience=aud,
                issuer="bughunt-api",
                options={"require": ["exp", "iat", "nbf", "sub", "sid"]},
            )
        except jwt.InvalidAudienceError:
            continue
    raise jwt.InvalidTokenError()


# --- receipts and flag hashing ------------------------------------------------


def receipt_code(submission_id: str, received_at: datetime) -> str:
    """HMAC-derived verifiable receipt (spec 10.4): organizers can confirm a participant-held receipt."""
    material = f"{submission_id}|{received_at.isoformat()}"
    digest = hmac.new(key_material(), material.encode(), hashlib.sha256).hexdigest().upper()
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    take = "".join(alphabet[int(digest[i : i + 2], 16) % len(alphabet)] for i in range(0, 16, 2))
    return f"{take[:4]}-{take[4:]}"


def flag_code_hash(code: str, version: int | None = None) -> str:
    """HMAC hash of a CTF flag; plaintext flags never rest in the app schema."""
    return hmac.new(key_material(version), code.strip().encode(), hashlib.sha256).hexdigest()


def flag_code_hash_candidates(code: str) -> list[str]:
    """Hashes for the current and every retired key version (F-A-02 rotation)."""
    seen: list[str] = []
    for version in range(settings.security_key_version + 1):
        digest = flag_code_hash(code, version)
        if digest not in seen:
            seen.append(digest)
    return seen


def ip_hash(ip: str | None) -> str | None:
    if not ip:
        return None
    return hmac.new(key_material(), ip.encode(), hashlib.sha256).hexdigest()[:32]


def canonical_payload_hash(payload: dict) -> str:
    """Stable hash of a canonicalized JSON payload for idempotency (architecture 8.1)."""
    import json

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_hex(canonical)
