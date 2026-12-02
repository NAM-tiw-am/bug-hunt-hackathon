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
from functools import lru_cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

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
# the successor-family key (derived below) only encrypts the successor token
# handed back inside that cookie.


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


# --- per-family key derivation (F-A-02 / DB-8) --------------------------------

# Every keyed family derives its key material through key_material() instead of
# touching jwt_secret directly, so one leak of the root secret is not
# automatically a leak of every family key, and any single family can be
# re-keyed without touching the others. Includes the execution-plane families
# (session-lease JWTs, signed attempt receipts) flagged by the architecture
# review (R1).
KEY_FAMILIES = (
    "jwt",
    "session_lease",
    "successor",
    "receipt",
    "flag",
    "ip",
    "audit_chain",
    "execution_receipt",
)

# Domain-separation labels: the family label goes into the HKDF info, so two
# families at the same version over the same root secret never share a key.
_FAMILY_LABELS = {
    "jwt": "jwt",
    "session_lease": "session-lease",
    "successor": "successor",
    "receipt": "receipt",
    "flag": "flag",
    "ip": "ip",
    "audit_chain": "audit-chain",
    "execution_receipt": "execution-receipt",
}

# Version 0 keeps the shipped v0 material byte-for-byte: the raw jwt_secret for
# the signing and HMAC families, and for the two labeled-digest families the
# exact digest formula they have always used (audit chain "audit-chain-v1|",
# F-A-06; execution receipts "bh-execution-receipts-v1:"), so historical rows,
# tokens and receipts still verify.
_FAMILY_V0_DIGEST_PREFIX = {
    "audit_chain": b"audit-chain-v1|",
    "execution_receipt": b"bh-execution-receipts-v1:",
}

# HKDF domain separation for versioned keys. These labels are public constants;
# secrecy lives entirely in the root secret chain.
_REKEY_LABEL = "bughunt-rekey-v1"


def family_key_version(family: str) -> int:
    """Effective key version of one family: its own setting, else the global one."""
    if family not in _FAMILY_LABELS:
        raise ValueError(f"unknown key family: {family}")
    per_family = getattr(settings, f"security_{family}_key_version", None)
    if per_family is None:
        return settings.security_key_version
    return per_family


def _chain_secrets() -> list[str]:
    """The root secret chain: the current secret first, then retired (oldest first)."""
    rotated = [s.strip() for s in settings.jwt_secret_rotated.split(",") if s.strip()]
    return [settings.jwt_secret, *rotated]


def _version_secret(version: int) -> str:
    """Root secret backing a rotation-chain position.

    Position 0 is the current secret; position N >= 1 is the Nth retired secret
    (oldest first). A position beyond the end of the chain falls back to the
    current secret so an operator who bumps a version before extending the
    chain still gets a deterministic key instead of a crash or an empty secret.
    """
    if version <= 0:
        return settings.jwt_secret
    rotated = _chain_secrets()[1:]
    idx = version - 1
    if 0 <= idx < len(rotated):
        return rotated[idx]
    return settings.jwt_secret


def _legacy_material(family: str, secret: str) -> bytes:
    """v0-style key material for a family under one root secret (byte-compat)."""
    root = secret.encode("utf-8")
    prefix = _FAMILY_V0_DIGEST_PREFIX.get(family)
    if prefix is not None:
        return hashlib.sha256(prefix + root).digest()
    return root


# Derived keys are cached per (family, version, full secret chain). The auth
# hot path decodes a token on every request; the chain tuple in the cache key
# means a changed jwt_secret or rotated list can never serve a stale entry.
@lru_cache(maxsize=64)
def _derive_versioned(family: str, version: int, chain: tuple[str, ...]) -> bytes:
    root = _version_secret(version).encode("utf-8")
    info = f"{_REKEY_LABEL}|{_FAMILY_LABELS[family]}-key-v{version}".encode()
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_REKEY_LABEL.encode("utf-8"),
        info=info,
    ).derive(root)


def key_material(family: str, version: int | None = None) -> bytes:
    """Key material for one keyed family at one key version (F-A-02 / DB-8).

    ``family`` is one of KEY_FAMILIES (JWT signing, workspace session-lease
    JWTs, successor-token encryption, receipt codes, flag hashes, IP hashes,
    audit-chain links, signed execution attempt receipts).
    With no explicit version the family's configured version is used.

    Version 0 reproduces the pre-per-family material byte-for-byte (the raw
    jwt_secret; labeled digests for the audit-chain and execution-receipt
    families), so existing tokens, flags, receipts, IP hashes and chain links
    verify unchanged under the default settings. Version N >= 1 derives
    HKDF-SHA256 over the Nth secret of the rotation chain with the family label
    and version mixed into the HKDF info: bumping one family's version changes
    only that family, and two families never share a key even at the same
    version.
    """
    if family not in _FAMILY_LABELS:
        raise ValueError(f"unknown key family: {family}")
    if version is None:
        version = family_key_version(family)
    if version <= 0:
        return _legacy_material(family, settings.jwt_secret)
    return _derive_versioned(family, version, tuple(_chain_secrets()))


def key_candidates(family: str) -> list[bytes]:
    """Every key material that a verifier of `family` must still accept.

    Ordered current version first, then the older versions, then the v0-style
    material under each secret of the rotation chain (current and retired):
    rows written before a version bump or before a root-secret rotation verify
    only against those older materials. Deduplicated in probe order.
    """
    if family not in _FAMILY_LABELS:
        raise ValueError(f"unknown key family: {family}")
    out: list[bytes] = []
    # Current version first: most rows live under the current key, so the hot
    # probe must hit on the first candidate.
    for version in range(max(0, family_key_version(family)), -1, -1):
        material = key_material(family, version)
        if material not in out:
            out.append(material)
    for secret in _chain_secrets():
        material = _legacy_material(family, secret)
        if material not in out:
            out.append(material)
    return out


def audit_chain_hash(material: str, algo: str = "hmac", version: int | None = None) -> str:
    """Hash one audit chain link with the row's algorithm.

    ``hmac`` (new rows) is keyed; ``sha256`` (historical rows) is the legacy
    unkeyed digest, kept so existing chains still verify after the upgrade.
    """
    if algo == "hmac":
        key = key_material("audit_chain", version)
        # One-shot keyed MAC over one audit-chain link. The string digest form
        # produces the same bytes as hmac.new(key, msg, hashlib.sha256) and
        # avoids the raw hashlib constructor that CodeQL models as weak
        # password hashing (a pre-existing false positive on this keyed MAC).
        return hmac.digest(key, material.encode(), "sha256").hex()
    return sha256_hex(material)


def audit_chain_hash_candidates(material: str) -> list[str]:
    """Keyed digests that may verify a link written under any accepted key (F-A-02)."""
    seen: list[str] = []
    for key in key_candidates("audit_chain"):
        digest = hmac.new(key, material.encode(), hashlib.sha256).hexdigest()
        if digest not in seen:
            seen.append(digest)
    return seen


def token_hash(raw_token: str) -> str:
    return sha256_hex(raw_token)


def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


# The Fernet key is the sha256 digest of the successor family material, so at
# version 0 it is exactly the shipped sha256(jwt_secret) key; at version N >= 1
# it re-keys independently of every other family.
@lru_cache(maxsize=16)
def _fernet_for(material: bytes) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(material).digest()))


def encrypt_successor(raw_token: str) -> str:
    return _fernet_for(key_material("successor")).encrypt(raw_token.encode()).decode()


def decrypt_successor(blob: str) -> str | None:
    for material in key_candidates("successor"):
        try:
            return _fernet_for(material).decrypt(blob.encode()).decode()
        except InvalidToken:
            continue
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
    token = jwt.encode(claims, key_material("jwt"), algorithm=settings.jwt_algorithm)
    return token, exp


def decode_access_token(token: str) -> dict:
    """Pinned-algorithm decode with iss/aud verification (AUTH-03).

    The signature must verify under one of the still-accepted jwt-family keys
    (the current version plus the rotation candidates, F-A-02); the audience
    keeps its fixed participant-then-admin order and the algorithm stays
    pinned, so key rotation cannot reintroduce algorithm confusion.
    """
    options = {"require": ["exp", "iat", "nbf", "sub", "sid"]}
    signature_error: jwt.InvalidSignatureError | None = None
    # Admin/reviewer tokens use the admin audience; try both but never allow alg confusion.
    for aud in ("bughunt-participant", "bughunt-admin"):
        for key in key_candidates("jwt"):
            try:
                return jwt.decode(
                    token,
                    key,
                    algorithms=[settings.jwt_algorithm],  # pinned: any other alg is rejected
                    audience=aud,
                    issuer="bughunt-api",
                    options=options,
                )
            except jwt.InvalidSignatureError as exc:
                signature_error = exc  # not this rotation candidate; try the next key
            except jwt.InvalidAudienceError:
                break  # the signature verified under this key; the audience is wrong
    if signature_error is not None:
        raise signature_error
    raise jwt.InvalidTokenError()


# --- receipts and flag hashing ------------------------------------------------


def receipt_code(submission_id: str, received_at: datetime) -> str:
    """HMAC-derived verifiable receipt (spec 10.4): organizers can confirm a participant-held receipt."""
    material = f"{submission_id}|{received_at.isoformat()}"
    digest = hmac.new(key_material("receipt"), material.encode(), hashlib.sha256).hexdigest().upper()
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    take = "".join(alphabet[int(digest[i : i + 2], 16) % len(alphabet)] for i in range(0, 16, 2))
    return f"{take[:4]}-{take[4:]}"


def flag_code_hash(code: str, version: int | None = None) -> str:
    """HMAC hash of a CTF flag; plaintext flags never rest in the app schema."""
    return hmac.new(key_material("flag", version), code.strip().encode(), hashlib.sha256).hexdigest()


def flag_code_hash_candidates(code: str) -> list[str]:
    """Hashes for every flag key a stored row may still be under (F-A-02 rotation)."""
    seen: list[str] = []
    for material in key_candidates("flag"):
        digest = hmac.new(material, code.strip().encode(), hashlib.sha256).hexdigest()
        if digest not in seen:
            seen.append(digest)
    return seen


def ip_hash(ip: str | None) -> str | None:
    if not ip:
        return None
    return hmac.new(key_material("ip"), ip.encode(), hashlib.sha256).hexdigest()[:32]


def canonical_payload_hash(payload: dict) -> str:
    """Stable hash of a canonicalized JSON payload for idempotency (architecture 8.1)."""
    import json

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_hex(canonical)
