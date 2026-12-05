"""Per-family key derivation (F-A-02 / DB-8): version 0 stays byte-compatible
with the shipped single-key behaviour, and every keyed family can be re-keyed
independently of the others."""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid
from datetime import UTC, datetime

import jwt
import pytest
from app import security
from app.config import settings
from conftest import PGPORT, TEST_DB
from cryptography.fernet import Fernet

PGADMIN_DSN = f"host=127.0.0.1 port={PGPORT} dbname={TEST_DB} user=pgadmin"


def _defaults(monkeypatch):
    """Reset every key-version knob to the shipped defaults."""
    monkeypatch.setattr(settings, "security_key_version", 0)
    monkeypatch.setattr(settings, "jwt_secret_rotated", "")
    for family in security.KEY_FAMILIES:
        monkeypatch.setattr(settings, f"security_{family}_key_version", None)


def _legacy_fernet(secret: str) -> Fernet:
    """The Fernet the pre-per-family code built from the raw secret."""
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def _receipt_from_digest(digest_hex: str) -> str:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    take = "".join(alphabet[int(digest_hex[i : i + 2], 16) % len(alphabet)] for i in range(0, 16, 2))
    return f"{take[:4]}-{take[4:]}"


def test_version_zero_reproduces_the_legacy_material_for_every_family(monkeypatch):
    """With default settings every family must produce exactly the material the
    pre-per-family code produced, byte for byte."""
    _defaults(monkeypatch)
    secret = settings.jwt_secret.encode()

    for family in ("jwt", "session_lease", "successor", "receipt", "flag", "ip"):
        assert security.key_material(family) == secret
    assert security.key_material("audit_chain") == hashlib.sha256(b"audit-chain-v1|" + secret).digest()
    assert security.key_material("execution_receipt") == hashlib.sha256(b"bh-execution-receipts-v1:" + secret).digest()


def test_version_zero_rows_of_every_family_still_verify_after_the_change(monkeypatch):
    """F-A-02 acceptance: existing tokens, flags, receipts, IP hashes, successor
    blobs and chain links written before this change verify under defaults."""
    _defaults(monkeypatch)
    secret = settings.jwt_secret.encode()
    code = "FLAG{pre-existing-row}"
    ip = "192.0.2.77"
    submission_id = str(uuid.uuid4())
    received_at = datetime(2026, 11, 20, 9, 30, 0, tzinfo=UTC)
    material = "GENESIS|actor|system|test|t|1|req|{}"

    # flag hash: hmac(jwt_secret, code)
    assert security.flag_code_hash(code) == hmac.new(secret, code.strip().encode(), hashlib.sha256).hexdigest()
    # ip hash: first 32 hex chars of hmac(jwt_secret, ip)
    assert security.ip_hash(ip) == hmac.new(secret, ip.encode(), hashlib.sha256).hexdigest()[:32]
    # receipt code: the shipped digest-to-alphabet selection over hmac(jwt_secret, ...)
    receipt_material = f"{submission_id}|{received_at.isoformat()}"
    legacy_digest = hmac.new(secret, receipt_material.encode(), hashlib.sha256).hexdigest().upper()
    assert security.receipt_code(submission_id, received_at) == _receipt_from_digest(legacy_digest)
    # audit chain link: hmac under the labeled digest key
    legacy_key = hashlib.sha256(b"audit-chain-v1|" + secret).digest()
    assert security.audit_chain_hash(material) == hmac.new(legacy_key, material.encode(), hashlib.sha256).hexdigest()
    # successor blob decrypts with the legacy sha256(jwt_secret) Fernet
    blob = security.encrypt_successor("pre-existing-successor-token")
    assert _legacy_fernet(settings.jwt_secret).decrypt(blob.encode()) == b"pre-existing-successor-token"
    # access token verifies with the raw secret under PyJWT directly
    token, _ = security.create_access_token(user_id="user", session_id="session", role="participant", token_version=1)
    claims = jwt.decode(token, secret, algorithms=["HS256"], audience="bughunt-participant", issuer="bughunt-api")
    assert claims["sid"] == "session"


def test_execution_plane_families_verify_their_pre_rekey_outputs(monkeypatch):
    """R1 follow-up: execution receipts and session leases written before the
    per-family derivation still verify under defaults and after a re-key."""
    from app.execution.control import canonical_receipt_bytes, sign_receipt, verify_receipt
    from app.execution.practice import SESSION_LEASE_AUDIENCE, SESSION_LEASE_ISSUER, decode_session_lease

    _defaults(monkeypatch)
    payload = {"attempt_id": str(uuid.uuid4()), "status": "accepted"}
    legacy_signature = hmac.new(
        hashlib.sha256(b"bh-execution-receipts-v1:" + settings.jwt_secret.encode()).digest(),
        canonical_receipt_bytes(payload),
        hashlib.sha256,
    ).hexdigest()
    assert verify_receipt(payload, legacy_signature)

    claims = {
        "iss": SESSION_LEASE_ISSUER,
        "aud": SESSION_LEASE_AUDIENCE,
        "sid": "session",
        "uid": "user",
        "tid": "team",
        "wid": "workspace",
        "lvl": 1,
        "av": 1,
        "we": 1,
        "exp": 32503680000,
    }
    legacy_lease = jwt.encode(claims, settings.jwt_secret, algorithm="HS256")
    assert decode_session_lease(legacy_lease)["sid"] == "session"

    # after bumping both families, the old outputs still verify
    monkeypatch.setattr(settings, "security_execution_receipt_key_version", 1)
    monkeypatch.setattr(settings, "security_session_lease_key_version", 1)
    assert verify_receipt(payload, legacy_signature)
    assert decode_session_lease(legacy_lease)["sid"] == "session"
    assert sign_receipt(payload) != legacy_signature


def test_rotating_one_family_leaves_every_other_family_byte_identical(monkeypatch):
    """Bumping one family's version re-keys only that family."""
    _defaults(monkeypatch)
    submission_id = str(uuid.uuid4())
    received_at = datetime(2026, 11, 20, 9, 30, 0, tzinfo=UTC)
    raw = "successor-token-under-v0"

    receipt_before = security.receipt_code(submission_id, received_at)
    ip_before = security.ip_hash("192.0.2.10")
    audit_before = security.audit_chain_hash("GENESIS|material")
    blob_before = security.encrypt_successor(raw)
    token_before, _ = security.create_access_token(
        user_id="user", session_id="session", role="participant", token_version=1
    )
    flag_before = security.flag_code_hash("FLAG{isolate-me}")

    monkeypatch.setattr(settings, "security_flag_key_version", 1)
    flag_after = security.flag_code_hash("FLAG{isolate-me}")

    assert flag_after != flag_before
    assert flag_before in security.flag_code_hash_candidates("FLAG{isolate-me}")
    assert security.receipt_code(submission_id, received_at) == receipt_before
    assert security.ip_hash("192.0.2.10") == ip_before
    assert security.audit_chain_hash("GENESIS|material") == audit_before
    assert security.decrypt_successor(blob_before) == raw
    assert security.decode_access_token(token_before, expected_audience=security.AUD_PARTICIPANT)["sid"] == "session"

    # rotating a second family (receipts) moves receipts but not flags or the rest
    monkeypatch.setattr(settings, "security_receipt_key_version", 1)
    assert security.receipt_code(submission_id, received_at) != receipt_before
    assert security.flag_code_hash("FLAG{isolate-me}") == flag_after
    assert security.ip_hash("192.0.2.10") == ip_before
    assert security.audit_chain_hash("GENESIS|material") == audit_before
    assert security.decrypt_successor(blob_before) == raw
    assert security.decode_access_token(token_before, expected_audience=security.AUD_PARTICIPANT)["sid"] == "session"


def test_root_rotation_with_a_version_bump_keeps_old_rows_verifiable(monkeypatch):
    """Rotation recipe A: retire the root secret, bump every family. Rows and
    tokens written before the rotation verify through the candidate keys."""
    _defaults(monkeypatch)
    code = "FLAG{rotate-the-root}"
    old_secret = settings.jwt_secret
    old_flag_hash = security.flag_code_hash(code)
    old_token, _ = security.create_access_token(
        user_id="user", session_id="session", role="participant", token_version=1
    )
    old_blob = security.encrypt_successor("successor-before-root-rotation")
    old_material = "GENESIS|actor|system|test|t|1|req|{}"
    old_link_hash = security.audit_chain_hash(old_material)

    # the rotation: old secret retired (oldest first), new secret live, versions bumped
    monkeypatch.setattr(settings, "jwt_secret_rotated", old_secret)
    monkeypatch.setattr(settings, "jwt_secret", old_secret + "-rotated-for-tests")
    for family in security.KEY_FAMILIES:
        monkeypatch.setattr(settings, f"security_{family}_key_version", 1)

    assert security.flag_code_hash(code) != old_flag_hash
    assert old_flag_hash in security.flag_code_hash_candidates(code)
    assert security.decode_access_token(old_token, expected_audience=security.AUD_PARTICIPANT)["sid"] == "session"
    assert security.decrypt_successor(old_blob) == "successor-before-root-rotation"
    assert old_link_hash in security.audit_chain_hash_candidates(old_material)

    # new material is domain separated: same version, different families never share a key
    materials = {family: security.key_material(family) for family in security.KEY_FAMILIES}
    assert len(set(materials.values())) == len(security.KEY_FAMILIES)


def test_family_versions_can_diverge_from_the_global_knob(monkeypatch):
    """A family pinned at its own version stays there while others inherit the global."""
    _defaults(monkeypatch)
    legacy_secret = settings.jwt_secret
    monkeypatch.setattr(settings, "jwt_secret_rotated", legacy_secret)
    monkeypatch.setattr(settings, "jwt_secret", legacy_secret + "-rotated-for-tests")
    monkeypatch.setattr(settings, "security_key_version", 1)
    # ip inherits the global version 1 (HKDF over the retired secret)
    assert security.key_material("ip") == security.key_material("ip", 1)
    assert (
        security.ip_hash("10.0.0.1")
        == hmac.new(security.key_material("ip", 1), b"10.0.0.1", hashlib.sha256).hexdigest()[:32]
    )
    # flag is pinned at its own version 0: raw CURRENT secret, not the HKDF key
    monkeypatch.setattr(settings, "security_flag_key_version", 0)
    assert security.key_material("flag") == security.key_material("flag", 0)
    assert security.key_material("flag") == (legacy_secret + "-rotated-for-tests").encode()
    assert (
        security.flag_code_hash("FLAG{x}")
        == hmac.new((legacy_secret + "-rotated-for-tests").encode(), b"FLAG{x}", hashlib.sha256).hexdigest()
    )


def test_key_candidates_are_deduplicated_and_ordered(monkeypatch):
    _defaults(monkeypatch)
    secret = settings.jwt_secret.encode()
    # defaults: v0 and the legacy current-secret material are the same bytes
    assert security.key_candidates("flag") == [secret]

    monkeypatch.setattr(settings, "jwt_secret_rotated", "retired-secret")
    monkeypatch.setattr(settings, "security_flag_key_version", 2)
    candidates = security.key_candidates("flag")
    assert candidates[0] == security.key_material("flag", 2)
    assert security.key_material("flag", 0) in candidates
    assert security.key_material("flag", 1) in candidates
    assert b"retired-secret" in candidates  # v0-style material under the retired secret
    assert len(candidates) == len(set(candidates))


def test_decode_still_rejects_tokens_signed_under_unknown_keys(monkeypatch):
    """Candidate-key rotation must not weaken signature rejection."""
    _defaults(monkeypatch)
    claims = {
        "iss": "bughunt-api",
        "aud": "bughunt-participant",
        "sub": "user",
        "sid": "session",
        "tv": 1,
        "iat": 1,
        "nbf": 1,
        "exp": 32503680000,
        "jti": "0123456789abcdef",
    }
    stranger = jwt.encode(claims, "a-secret-unknown-to-this-deployment-0123456789abcdef", algorithm="HS256")

    monkeypatch.setattr(settings, "security_jwt_key_version", 2)
    monkeypatch.setattr(settings, "jwt_secret_rotated", "one-retired,two-retired")
    with pytest.raises(jwt.InvalidSignatureError):
        security.decode_access_token(stranger, expected_audience=security.AUD_PARTICIPANT)


def test_staff_portal_chain_is_derived_and_rotated_independently(monkeypatch):
    """PR-71 review F2: the staff jwt chain has the same version/rotation
    semantics as the participant chain but never shares its material."""
    _defaults(monkeypatch)
    monkeypatch.setattr(settings, "jwt_secret_staff_rotated", "staff-retired-secret")
    monkeypatch.setattr(settings, "jwt_secret_staff", "staff-current-secret-for-tests-0123456789")
    monkeypatch.setattr(settings, "security_jwt_key_version", 1)

    # v1 HKDF over the CURRENT staff secret (no retired position consumed yet)
    assert security.key_material("jwt", portal="staff") == security._derive_versioned(
        "jwt", 1, tuple(security._staff_chain())
    )
    # version 2 reaches into the retired staff secret; version 0 is the raw staff secret
    monkeypatch.setattr(settings, "security_jwt_key_version", 2)
    assert security.key_material("jwt", portal="staff", version=2) == security._derive_versioned(
        "jwt", 2, tuple(security._staff_chain())
    )
    assert security.key_material("jwt", portal="staff", version=0) == b"staff-current-secret-for-tests-0123456789"
    # domain separation: same family+version, different roots, never equal
    assert security.key_material("jwt", portal="staff") != security.key_material("jwt", portal="participant")
    # candidate lists stay per portal (the other portal's material is absent)
    staff_candidates = security.key_candidates("jwt", portal="staff")
    assert b"staff-retired-secret" in staff_candidates
    assert settings.jwt_secret.encode() not in staff_candidates


def test_unknown_families_are_rejected():
    with pytest.raises(ValueError):
        security.key_material("not-a-family")
    with pytest.raises(ValueError):
        security.key_candidates("not-a-family")
    with pytest.raises(ValueError):
        security.family_key_version("not-a-family")


def test_every_registered_family_has_a_version_setting():
    """A family registered without its config field would silently inherit the
    global version instead of carrying its own, so pin the registry to config."""
    for family in security.KEY_FAMILIES:
        assert hasattr(settings, f"security_{family}_key_version"), family


def test_audit_chain_verify_survives_a_mid_chain_rekey(seeded_db, monkeypatch):
    """DB-8: links written under the old key and links written after the re-key
    coexist in one intact chain.

    The scope's rows are removed afterwards: they were keyed by settings that
    only exist inside this test (the rotated secret), and audit.entries is not
    reset by the per-test seed reset, so leaving them behind would break every
    later all-scope verification in the shared test database.
    """
    import psycopg
    from app.audit import audit_verify, audit_write
    from app.db import app_session

    _defaults(monkeypatch)
    scope = f"test:rekey:{uuid.uuid4()}"
    try:
        with app_session() as s:
            audit_write(
                s,
                actor_id=None,
                actor_role="system",
                action="test.rekey.before",
                entity_type="t",
                entity_id="1",
                request_id=f"r-rekey-1-{scope}",
                event_scope=scope,
            )

        # re-key the audit family mid-chain: old secret retired, version bumped
        old_secret = settings.jwt_secret
        monkeypatch.setattr(settings, "jwt_secret_rotated", old_secret)
        monkeypatch.setattr(settings, "jwt_secret", old_secret + "-rotated-for-tests")
        monkeypatch.setattr(settings, "security_audit_chain_key_version", 1)

        with app_session() as s:
            audit_write(
                s,
                actor_id=None,
                actor_role="system",
                action="test.rekey.after",
                entity_type="t",
                entity_id="2",
                request_id=f"r-rekey-2-{scope}",
                event_scope=scope,
            )
            report = audit_verify(s, event_scope=scope)
            assert report == {
                "scope": scope,
                "scopes_checked": 1,
                "entries": 2,
                "verified": 2,
                "broken_at": None,
                "broken_scope": None,
                "intact": True,
            }
    finally:
        with psycopg.connect(PGADMIN_DSN) as conn:
            conn.execute("DELETE FROM audit.entries WHERE event_scope = %s", (scope,))
            conn.commit()
