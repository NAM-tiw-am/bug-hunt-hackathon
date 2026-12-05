"""Security primitives: Argon2id password hashing, JWT access tokens, refresh token
families with rotation and reuse detection, HMAC receipt codes.

Implements AUTH-01..AUTH-07 from the blind-spot register:
- Access tokens: short-lived signed JWT, algorithm pinned, sid/jti/tv claims.
- Access tokens live in client memory only; the refresh token is an opaque
  HttpOnly/Secure/SameSite=Strict cookie scoped to /v1/auth/refresh.
- Refresh reuse outside the grace window revokes the whole family (session).
- Password hashing uses Argon2id with OWASP-minimum parameters.

Per-portal key separation (PR-71 review F2): participant-portal and
staff-portal access tokens are signed by two INDEPENDENT jwt chains
(jwt_secret vs jwt_secret_staff) and carry distinct audiences
("bughunt-participant" vs "bughunt-admin"). A token of one portal is
unverifiable with the other portal's material, in either direction.
Verification-plane families (receipts, flag hashes, IP hashes, audit-chain
links, execution receipts) derive from the VERIFICATION chain when one is
configured (owner decision D-005, resolved), so the evaluator worker needs
VERIFICATION_SECRET — not the API's JWT root — to mint verifiable values.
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

from .config import JWT_SECRET_MIN_BYTES, _secret_is_placeholder, is_production, settings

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

# --- portals and audiences (PR-71 review F2) -----------------------------------
#
# The participant and staff surfaces are separate trust domains that share one
# auth stack. Each portal signs its access tokens with its OWN jwt key chain
# and stamps its own audience, so the two populations are isolated at the
# cryptography layer: a participant-portal token is unverifiable with
# staff-portal key material and vice versa, even before the audience check
# runs. A participant-process compromise (e.g. a SQL injection flipping
# app.users.role) therefore cannot turn an outstanding participant token into
# staff authorization: the staff portal decodes with the staff audience and
# the staff chain only, and the signed role claim must still equal the DB role
# (deps.get_principal).

PORTAL_PARTICIPANT = "participant"
PORTAL_STAFF = "staff"
AUD_PARTICIPANT = "bughunt-participant"
AUD_STAFF = "bughunt-admin"

# Staff roles: every role served by the staff portal. A role outside this set
# and outside "participant" is unknown and fails closed (ValueError) rather
# than silently defaulting to a portal.
_STAFF_ROLES = ("reviewer", "organizer", "admin")

_AUD_FOR_PORTAL = {
    PORTAL_PARTICIPANT: AUD_PARTICIPANT,
    PORTAL_STAFF: AUD_STAFF,
}
_PORTAL_FOR_AUD = {aud: portal for portal, aud in _AUD_FOR_PORTAL.items()}


def audience_for_portal(portal: str) -> str:
    """The fixed JWT audience of one portal (PR-71 review F2).

    ``ValueError`` for anything but the two known portals: an unknown portal
    must fail closed at mint/decode time, never fall through to a default
    audience that would blur the portal boundary.
    """
    try:
        return _AUD_FOR_PORTAL[portal]
    except KeyError:
        raise ValueError(
            f"unknown portal: {portal!r} (expected one of {PORTAL_PARTICIPANT!r}, {PORTAL_STAFF!r})"
        ) from None


def portal_for_role(role: str) -> str:
    """The portal that owns one role: participants vs staff (reviewer/organizer/admin).

    Unknown roles raise ``ValueError`` — the portal derivation feeds the
    signing-key choice, so an unrecognized role must never silently map to a
    portal.
    """
    if role == "participant":
        return PORTAL_PARTICIPANT
    if role in _STAFF_ROLES:
        return PORTAL_STAFF
    raise ValueError(f"unknown role: {role!r} (expected participant or one of {', '.join(_STAFF_ROLES)})")


def roles_for_portal(portal: str) -> tuple[str, ...]:
    """The roles a portal serves, used by get_principal's portal membership check."""
    if portal == PORTAL_PARTICIPANT:
        return ("participant",)
    if portal == PORTAL_STAFF:
        return _STAFF_ROLES
    raise ValueError(f"unknown portal: {portal!r} (expected one of {PORTAL_PARTICIPANT!r}, {PORTAL_STAFF!r})")


# --- verification-plane families (owner decision D-005, resolved) --------------
#
# The receipt/flag/ip/audit_chain/execution_receipt families verify data the
# EVALUATOR WORKER also mints (receipt codes, flag hashes, audit-chain links).
# They now derive from the VERIFICATION chain (verification_secret +
# verification_secret_rotated) when one is configured, so the worker carries
# VERIFICATION_SECRET instead of the API's JWT root; when verification_secret
# is empty the legacy jwt-root derivation is kept (dev/test compatibility and
# byte-compat with pre-split rows). The jwt, session_lease and successor
# families are API-only and stay on the jwt root regardless.
_VERIFICATION_FAMILIES = frozenset({"receipt", "flag", "ip", "audit_chain", "execution_receipt"})

# Version 0 keeps the shipped v0 material byte-for-byte: the raw root secret for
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


def _chain_from(current: str, rotated_csv: str) -> list[str]:
    """A root-secret chain: current secret first, then retired ones (oldest first)."""
    rotated = [s.strip() for s in rotated_csv.split(",") if s.strip()]
    return [current, *rotated]


def _participant_chain() -> list[str]:
    """The PARTICIPANT portal jwt chain (settings.jwt_secret + rotated)."""
    return _chain_from(settings.jwt_secret, settings.jwt_secret_rotated)


def _staff_chain() -> list[str]:
    """The STAFF portal jwt chain (settings.jwt_secret_staff + rotated, PR-71 F2)."""
    return _chain_from(settings.jwt_secret_staff, settings.jwt_secret_staff_rotated)


def _verification_chain() -> list[str]:
    """The verification-plane chain (D-005: VERIFICATION_SECRET + rotated)."""
    return _chain_from(settings.verification_secret, settings.verification_secret_rotated)


def _chain_secrets() -> list[str]:
    """The jwt root chain: the current secret first, then retired (oldest first)."""
    return _participant_chain()


def _version_secret(version: int, chain: list[str]) -> str:
    """Root secret backing a rotation-chain position.

    Position 0 is the chain's current secret; position N >= 1 is the Nth
    retired secret (oldest first). A position beyond the end of the chain
    falls back to the current secret so an operator who bumps a version
    before extending the chain still gets a deterministic key instead of a
    crash or an empty secret.
    """
    if version <= 0:
        return chain[0]
    rotated = chain[1:]
    idx = version - 1
    if 0 <= idx < len(rotated):
        return rotated[idx]
    return chain[0]


def _legacy_material(family: str, secret: str) -> bytes:
    """v0-style key material for a family under one root secret (byte-compat)."""
    root = secret.encode("utf-8")
    prefix = _FAMILY_V0_DIGEST_PREFIX.get(family)
    if prefix is not None:
        return hashlib.sha256(prefix + root).digest()
    return root


def _family_chain(family: str, *, portal: str = PORTAL_PARTICIPANT) -> list[str]:
    """The root-secret chain a family currently MINTS with.

    ``jwt`` and ``successor`` are portal-scoped (PR-71 review F2): the
    participant chain or the staff chain, selected by ``portal`` — the staff
    portal signs its tokens AND encrypts its refresh successors on the staff
    chain, so the staff process never needs the participant root for either
    family. The verification families use the verification chain when one is
    configured and fall back to the jwt root otherwise (D-005 legacy
    compat). ``session_lease`` is participant-surface-only and always uses
    the jwt root. The ``portal`` argument is ignored for every other family.
    """
    if family in ("jwt", "successor"):
        if portal == PORTAL_STAFF:
            return _staff_chain()
        if portal != PORTAL_PARTICIPANT:
            raise ValueError(f"unknown portal: {portal!r} (expected one of {PORTAL_PARTICIPANT!r}, {PORTAL_STAFF!r})")
        return _participant_chain()
    if family in _VERIFICATION_FAMILIES and settings.verification_secret:
        return _verification_chain()
    return _participant_chain()


# Derived keys are cached per (family, version, full secret chain). The auth
# hot path decodes a token on every request; the chain tuple in the cache key
# means a changed root secret or rotated list can never serve a stale entry.
@lru_cache(maxsize=128)
def _derive_versioned(family: str, version: int, chain: tuple[str, ...]) -> bytes:
    root = _version_secret(version, list(chain)).encode("utf-8")
    info = f"{_REKEY_LABEL}|{_FAMILY_LABELS[family]}-key-v{version}".encode()
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_REKEY_LABEL.encode("utf-8"),
        info=info,
    ).derive(root)


def key_material(family: str, version: int | None = None, *, portal: str = PORTAL_PARTICIPANT) -> bytes:
    """Key material for one keyed family at one key version (F-A-02 / DB-8).

    ``family`` is one of KEY_FAMILIES (JWT signing, workspace session-lease
    JWTs, successor-token encryption, receipt codes, flag hashes, IP hashes,
    audit-chain links, signed execution attempt receipts). With no explicit
    version the family's configured version is used.

    ``portal`` selects the signing chain for the ``jwt`` family ONLY
    (PR-71 review F2): ``PORTAL_PARTICIPANT`` (default) uses the
    jwt_secret chain, ``PORTAL_STAFF`` uses the jwt_secret_staff chain, so a
    token of one portal is never minted — and never verifiable — with the
    other portal's material. Other families ignore ``portal``.

    Version 0 reproduces the pre-per-family material byte-for-byte (the raw
    root secret; labeled digests for the audit-chain and execution-receipt
    families), so existing tokens, flags, receipts, IP hashes and chain links
    verify unchanged under the default settings. Version N >= 1 derives
    HKDF-SHA256 over the Nth secret of the rotation chain with the family label
    and version mixed into the HKDF info: bumping one family's version changes
    only that family, and two families never share a key even at the same
    version.

    The verification families (D-005) read their chain from
    VERIFICATION_SECRET when one is configured; see ``_family_chain``.
    """
    if family not in _FAMILY_LABELS:
        raise ValueError(f"unknown key family: {family}")
    chain = _family_chain(family, portal=portal)
    if version is None:
        version = family_key_version(family)
    if version <= 0:
        return _legacy_material(family, chain[0])
    return _derive_versioned(family, version, tuple(chain))


def key_candidates(family: str, *, portal: str = PORTAL_PARTICIPANT) -> list[bytes]:
    """Every key material that a verifier of `family` must still accept.

    Ordered current version first, then the older versions, then the v0-style
    material under each secret of the rotation chain (current and retired):
    rows written before a version bump or before a root-secret rotation verify
    only against those older materials. Deduplicated in probe order.

    For the ``jwt`` family the candidates come from the selected portal's
    chain ONLY (PR-71 review F2): a token signed by the other portal's chain
    is not a candidate and therefore never verifies, which is the key
    separation itself.

    For the verification families with a configured verification chain
    (D-005), the legacy jwt-root materials (current chain + rotated) are
    appended AFTER the verification-chain materials, so rows, tokens and
    hashes written before the split still verify; the jwt families
    (jwt/session_lease/successor) never accept verification-chain material.
    """
    if family not in _FAMILY_LABELS:
        raise ValueError(f"unknown key family: {family}")
    primary = _family_chain(family, portal=portal)
    chains = [primary]
    if family in _VERIFICATION_FAMILIES and settings.verification_secret and primary != _participant_chain():
        # The family migrated to the verification chain; keep accepting the
        # jwt-root materials it minted with before the split (D-005). Value
        # comparison: a verification_secret deliberately equal to the jwt root
        # produces identical materials, so nothing is lost by skipping the
        # duplicate chain.
        chains.append(_participant_chain())
    out: list[bytes] = []
    # Current version first: most rows live under the current key, so the hot
    # probe must hit on the first candidate.
    for chain in chains:
        for version in range(max(0, family_key_version(family)), -1, -1):
            material = (
                _derive_versioned(family, version, tuple(chain)) if version > 0 else _legacy_material(family, chain[0])
            )
            if material not in out:
                out.append(material)
        for secret in chain:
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
        # Keyed MAC over one audit-chain link. sha256 here is the compression
        # function inside a keyed HMAC, never a credential digest; the alert is
        # a pre-existing false positive, open on the default branch since F-A-06.
        return hmac.new(key, material.encode(), hashlib.sha256).hexdigest()  # codeql[py/weak-sensitive-data-hashing]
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


def encrypt_successor(raw_token: str, *, portal: str = PORTAL_PARTICIPANT) -> str:
    """Encrypt one portal's refresh-successor token (grace-window replay).

    PR-71 review F2: the successor family is PORTAL-SCOPED like the jwt
    family — the staff portal encrypts its successors on the STAFF chain
    (jwt_secret_staff), the participant portal on the participant chain —
    so the staff process holds no participant root for this family either
    (a staff env file without JWT_SECRET must still produce unguessable
    successor ciphertexts). The mint guard refuses a placeholder root in
    production, mirroring the token mint guards: a publicly-known default
    would make stored successor ciphertexts decryptable by anyone with a
    DB read (app.refresh_tokens.successor_encrypted is SELECTable by the
    runtime role).
    """
    chain = _family_chain("successor", portal=portal)
    if is_production() and _secret_is_placeholder(chain[0]):
        raise RuntimeError(
            f"refusing to encrypt a {portal}-portal refresh successor: the portal's signing "
            "root is a development default in production (set "
            + ("JWT_SECRET_STAFF" if portal == PORTAL_STAFF else "JWT_SECRET")
            + " to a unique random secret)"
        )
    return _fernet_for(key_material("successor", portal=portal)).encrypt(raw_token.encode()).decode()


def decrypt_successor(blob: str, *, portal: str = PORTAL_PARTICIPANT) -> str | None:
    """Decrypt one portal's refresh successor (portal-scoped candidates).

    Only the given portal's chain materials are tried (PR-71 review F2): a
    successor blob minted by the other portal must NOT decrypt here — the
    grace-window replay hands the decrypted raw token back as a cookie, so
    cross-portal decryption would move a refresh credential between trust
    domains. Pre-split successors (jwt-root material) keep verifying on the
    participant portal, which is where every pre-split successor was minted.
    """
    for material in key_candidates("successor", portal=portal):
        try:
            return _fernet_for(material).decrypt(blob.encode()).decode()
        except InvalidToken:
            continue
    return None


# --- access tokens -----------------------------------------------------------


def create_access_token(
    *,
    user_id: str,
    session_id: str,
    role: str,
    token_version: int,
    event_id: str | None = None,
    portal: str | None = None,
) -> tuple[str, datetime]:
    """Mint a portal-scoped access token (AUTH-02 / PR-71 review F2).

    ``portal`` selects the signing chain and the audience. It defaults to the
    portal that owns ``role`` (portal_for_role); an explicit portal that
    disagrees with the role raises ``ValueError`` so a caller can never mint,
    say, a reviewer token on the participant chain (it would be unverifiable
    on both portals). Staff-portal tokens are signed with the jwt_secret_staff
    chain and carry the "bughunt-admin" audience; participant tokens keep the
    jwt_secret chain and the "bughunt-participant" audience.
    """
    if portal is None:
        portal = portal_for_role(role)
    elif portal != portal_for_role(role):
        raise ValueError(
            f"portal {portal!r} does not serve role {role!r}: refusing to mint a token whose "
            "audience and signing chain belong to a different portal"
        )
    # REM-025: fail closed: a production deployment must never sign tokens with
    # the well-known development secret that ships in config.py defaults. The
    # staff chain additionally refuses an under-length secret: it has no
    # legacy deployments to stay compatible with, so the full production rule
    # (placeholder OR < JWT_SECRET_MIN_BYTES) applies from day one.
    if is_production():
        if portal == PORTAL_STAFF:
            if (
                settings.jwt_secret_staff == "dev-only-insecure-staff-secret-replace-me"
                or len(settings.jwt_secret_staff.encode("utf-8")) < JWT_SECRET_MIN_BYTES
            ):
                raise RuntimeError(
                    "refusing to issue staff-portal access tokens: jwt_secret_staff is the development "
                    "default or under the minimum length in production"
                )
        elif settings.jwt_secret == "dev-only-insecure-secret-replace-me":
            raise RuntimeError("refusing to issue access tokens: jwt_secret is the development default in production")
    now = datetime.now(UTC)
    exp = now + timedelta(seconds=settings.access_token_ttl_s)
    claims = {
        "iss": "bughunt-api",
        "aud": audience_for_portal(portal),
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
    token = jwt.encode(claims, key_material("jwt", portal=portal), algorithm=settings.jwt_algorithm)
    return token, exp


def decode_access_token(token: str, *, expected_audience: str) -> dict:
    """Pinned-algorithm decode with iss/aud verification (AUTH-03 / PR-71 F2).

    ``expected_audience`` is REQUIRED and must be one of the two portal
    audiences (AUD_PARTICIPANT / AUD_STAFF): the caller states which portal it
    is, and only that portal's jwt key candidates are tried, so a token signed
    by the other portal's chain fails signature verification even when both
    portals share an issuer. The signature must verify under one of the
    still-accepted keys of THAT portal's chain (current version plus rotation
    candidates, F-A-02); the algorithm stays pinned, so key rotation cannot
    reintroduce algorithm confusion. ExpiredSignatureError still surfaces
    distinctly (the refresh flow distinguishes expiry from revocation).
    """
    portal = _PORTAL_FOR_AUD.get(expected_audience)
    if portal is None:
        raise ValueError(
            f"unknown expected audience: {expected_audience!r} (expected one of {AUD_PARTICIPANT!r}, {AUD_STAFF!r})"
        )
    options = {"require": ["exp", "iat", "nbf", "sub", "sid"]}
    signature_error: jwt.InvalidSignatureError | None = None
    # Only this portal's chain: the other portal's material is never a
    # candidate, which IS the key separation (PR-71 review F2).
    for key in key_candidates("jwt", portal=portal):
        try:
            return jwt.decode(
                token,
                key,
                algorithms=[settings.jwt_algorithm],  # pinned: any other alg is rejected
                audience=expected_audience,
                issuer="bughunt-api",
                options=options,
            )
        except jwt.InvalidSignatureError as exc:
            signature_error = exc  # not this rotation candidate; try the next key
        except jwt.InvalidAudienceError:
            # The signature verified under this key but the audience is not
            # this portal's: no other candidate can verify the signature, so
            # the token is simply invalid for this portal.
            break
    if signature_error is not None:
        raise signature_error
    raise jwt.InvalidTokenError()


# --- receipts and flag hashing ------------------------------------------------


def receipt_code(submission_id: str, received_at: datetime) -> str:
    """HMAC-derived verifiable receipt (spec 10.4): organizers can confirm a participant-held receipt.

    D-005: keyed with the receipt family's material, which derives from the
    VERIFICATION chain when one is configured (so the evaluator worker mints
    identical receipts without carrying the JWT root).
    """
    material = f"{submission_id}|{received_at.isoformat()}"
    digest = hmac.new(key_material("receipt"), material.encode(), hashlib.sha256).hexdigest().upper()
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    take = "".join(alphabet[int(digest[i : i + 2], 16) % len(alphabet)] for i in range(0, 16, 2))
    return f"{take[:4]}-{take[4:]}"


def flag_code_hash(code: str, version: int | None = None) -> str:
    """HMAC hash of a CTF flag; plaintext flags never rest in the app schema.

    D-005: keyed with the flag family's material (verification chain when
    configured; legacy jwt root otherwise).
    """
    return hmac.new(key_material("flag", version), code.strip().encode(), hashlib.sha256).hexdigest()


def flag_code_hash_candidates(code: str) -> list[str]:
    """Hashes for every flag key a stored row may still be under (F-A-02 rotation).

    D-005: includes both the verification-chain materials and the legacy
    jwt-root materials, so flag rows written before the verification split
    still verify.
    """
    seen: list[str] = []
    for material in key_candidates("flag"):
        digest = hmac.new(material, code.strip().encode(), hashlib.sha256).hexdigest()
        if digest not in seen:
            seen.append(digest)
    return seen


def ip_hash(ip: str | None) -> str | None:
    # D-005: the ip family follows the receipt/flag split — verification
    # chain when configured, legacy jwt root otherwise. Sessions written
    # before the split still match through key_candidates("ip").
    if not ip:
        return None
    return hmac.new(key_material("ip"), ip.encode(), hashlib.sha256).hexdigest()[:32]


def canonical_payload_hash(payload: dict) -> str:
    """Stable hash of a canonicalized JSON payload for idempotency (architecture 8.1)."""
    import json

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_hex(canonical)
