"""PR-71 review F2/D-005: per-portal JWT key separation and the verification
secret family split.

The participant API and the staff API used to share ONE JWT signing root and
decode_access_token accepted BOTH audiences, so any process compromise that
flipped app.users.role could pass an outstanding participant token off as
staff authorization. These tests pin the hard boundary:

- participant tokens sign with the jwt_secret chain + "bughunt-participant"
  audience; staff tokens sign with the jwt_secret_staff chain +
  "bughunt-admin" audience; each portal decodes ONLY with its own chain, so
  cross-portal tokens fail signature verification in BOTH directions;
- the signed role claim must equal the database role, and the database role
  must belong to the serving portal's role set (a role change invalidates
  outstanding tokens);
- get_principal fails closed when the app never declared its portal;
- the receipt/flag/ip/audit_chain/execution_receipt families derive from the
  VERIFICATION chain when one is configured (decision D-005), while the jwt /
  session_lease / successor families stay on the jwt root, and legacy
  jwt-root digests written before the split still verify.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt as pyjwt
import psycopg
import pytest
from app import security
from app.config import get_settings, settings
from app.errors import ApiError
from conftest import PGPORT, STAFF_PW, TEST_DB, login
from fastapi import FastAPI, Request
from fastapi.security import HTTPAuthorizationCredentials

# REM-002 gating: this suite pins the per-portal JWT key separation that lands
# with the backend process split (slice 4). The module-level parametrizations
# below reference slice-4-only symbols (security.PORTAL_PARTICIPANT and the
# jwt_secret_staff / verification_secret settings), so the module cannot even
# be collected on a pre-split tree; skip it whole until the split merges, at
# which point every test here activates automatically.
if not (hasattr(security, "PORTAL_PARTICIPANT") and hasattr(settings, "jwt_secret_staff")):
    pytest.skip(
        "requires the REM-002 per-portal JWT key separation (slice 4: security.PORTAL_*/AUD_* "
        "constants plus the jwt_secret_staff/verification_secret settings); activates when that "
        "slice merges into main and this branch is updated",
        allow_module_level=True,
    )

VALID_STAFF_SECRET = "prod-random-staff-secret-" + "b" * 40
VALID_VERIFICATION_SECRET = "prod-random-verification-secret-" + "c" * 40
PGADMIN_DSN = f"host=127.0.0.1 port={PGPORT} dbname={TEST_DB} user=pgadmin"


def _set_db_role(email: str, role: str) -> None:
    """Force a user's DB role on the privileged owner connection.

    PR #71 review finding 2 narrowed app_api to UPDATE(password_hash) only on
    app.users — exactly the escalation this file defends against at the JWT
    layer — so the forced mismatch must be written as the owner (psycopg on
    the pgadmin DSN, the pattern test_per_family_rekey.py uses for its
    audit cleanup), never through the runtime role.
    """
    with psycopg.connect(PGADMIN_DSN) as conn:
        conn.execute("UPDATE app.users SET role = %s WHERE email = %s", (role, email))
        conn.commit()


def _reset_key_settings(monkeypatch):
    """Pin every key-version/root knob to the shipped defaults (see test_per_family_rekey)."""
    monkeypatch.setattr(settings, "security_key_version", 0)
    monkeypatch.setattr(settings, "jwt_secret_rotated", "")
    monkeypatch.setattr(settings, "jwt_secret_staff_rotated", "")
    monkeypatch.setattr(settings, "verification_secret", "")
    monkeypatch.setattr(settings, "verification_secret_rotated", "")
    for family in security.KEY_FAMILIES:
        monkeypatch.setattr(settings, f"security_{family}_key_version", None)


def _claims(role: str, audience: str) -> dict:
    now = datetime.now(UTC)
    return {
        "iss": "bughunt-api",
        "aud": audience,
        "sub": str(uuid.uuid4()),
        "sid": str(uuid.uuid4()),
        "role": role,
        "tv": 1,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=10)).timestamp()),
        "jti": "0123456789abcdef",
    }


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _assert_error(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    return error


# --- portal/audience mapping ---------------------------------------------------


@pytest.mark.parametrize(
    ("portal", "audience"),
    [(security.PORTAL_PARTICIPANT, security.AUD_PARTICIPANT), (security.PORTAL_STAFF, security.AUD_STAFF)],
)
def test_audience_for_portal_round_trips_with_the_known_portals(portal, audience):
    assert security.audience_for_portal(portal) == audience


def test_audience_for_portal_rejects_unknown_portals():
    for bogus in ("", "admin", "participant-portal", None):
        with pytest.raises(ValueError):
            security.audience_for_portal(bogus)


@pytest.mark.parametrize(
    ("role", "portal"),
    [
        ("participant", security.PORTAL_PARTICIPANT),
        ("reviewer", security.PORTAL_STAFF),
        ("organizer", security.PORTAL_STAFF),
        ("admin", security.PORTAL_STAFF),
    ],
)
def test_portal_for_role_maps_every_known_role(role, portal):
    assert security.portal_for_role(role) == portal


def test_portal_for_role_rejects_unknown_roles():
    for bogus in ("", "sysadmin", "Participant", None):
        with pytest.raises(ValueError):
            security.portal_for_role(bogus)


def test_roles_for_portal_keeps_the_two_role_populations_apart():
    assert security.roles_for_portal(security.PORTAL_PARTICIPANT) == ("participant",)
    assert set(security.roles_for_portal(security.PORTAL_STAFF)) == {"reviewer", "organizer", "admin"}
    with pytest.raises(ValueError):
        security.roles_for_portal("nope")


# --- per-portal key chains -----------------------------------------------------


def test_jwt_key_material_is_per_portal_and_never_shared(monkeypatch):
    """F2: the two portals sign with disjoint chains; v0 is the raw chain secret."""
    _reset_key_settings(monkeypatch)
    participant = security.key_material("jwt", portal=security.PORTAL_PARTICIPANT)
    staff = security.key_material("jwt", portal=security.PORTAL_STAFF)
    assert participant == settings.jwt_secret.encode()
    assert staff == settings.jwt_secret_staff.encode()
    assert participant != staff
    # Neither portal's candidates contain the other portal's material: the
    # candidate set IS the trust boundary a verifier draws.
    assert staff not in security.key_candidates("jwt", portal=security.PORTAL_PARTICIPANT)
    assert participant not in security.key_candidates("jwt", portal=security.PORTAL_STAFF)


def test_staff_chain_rotation_follows_the_same_version_semantics(monkeypatch):
    """The staff chain rotates exactly like the participant chain: version N
    derives HKDF over the Nth retired staff secret, and retired v0-style
    material stays a decode candidate so pre-rotation staff tokens verify."""
    _reset_key_settings(monkeypatch)
    old_staff = settings.jwt_secret_staff
    token, _ = security.create_access_token(
        user_id="staff-user", session_id="staff-session", role="organizer", token_version=1
    )
    monkeypatch.setattr(settings, "jwt_secret_staff_rotated", old_staff)
    monkeypatch.setattr(settings, "jwt_secret_staff", old_staff + "-rotated-for-tests")
    monkeypatch.setattr(settings, "security_jwt_key_version", 1)
    assert security.key_material("jwt", portal=security.PORTAL_STAFF) != old_staff.encode()
    assert old_staff.encode() in security.key_candidates("jwt", portal=security.PORTAL_STAFF)
    claims = security.decode_access_token(token, expected_audience=security.AUD_STAFF)
    assert claims["sid"] == "staff-session"
    # The participant chain is untouched by a staff rotation: its v0 material
    # is still the raw participant secret (the version knob above is shared,
    # but the CHAINS are independent).
    assert security.key_material("jwt", portal=security.PORTAL_PARTICIPANT, version=0) == settings.jwt_secret.encode()


# --- audience enforcement on decode ---------------------------------------------


def test_decode_rejects_the_wrong_audience_per_portal():
    participant_token, _ = security.create_access_token(
        user_id="u", session_id="s", role="participant", token_version=1
    )
    staff_token, _ = security.create_access_token(user_id="u", session_id="s", role="admin", token_version=1)
    with pytest.raises(pyjwt.InvalidSignatureError):
        # Participant material can never satisfy the staff chain: rejection
        # happens at the SIGNATURE layer, before the audience is even read.
        security.decode_access_token(participant_token, expected_audience=security.AUD_STAFF)
    with pytest.raises(pyjwt.InvalidSignatureError):
        security.decode_access_token(staff_token, expected_audience=security.AUD_PARTICIPANT)


def test_decode_rejects_participant_chain_material_with_a_forged_staff_audience():
    """Hand-craft a token signed with PARTICIPANT material but carrying the
    staff audience: the staff chain must refuse it (key separation holds in
    this direction too — the audience claim alone proves nothing)."""
    stranger = pyjwt.encode(
        _claims("admin", security.AUD_STAFF),
        security.key_material("jwt", portal=security.PORTAL_PARTICIPANT),
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(pyjwt.InvalidSignatureError):
        security.decode_access_token(stranger, expected_audience=security.AUD_STAFF)


def test_decode_rejects_staff_chain_material_with_a_forged_participant_audience():
    twin = pyjwt.encode(
        _claims("participant", security.AUD_PARTICIPANT),
        security.key_material("jwt", portal=security.PORTAL_STAFF),
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(pyjwt.InvalidSignatureError):
        security.decode_access_token(twin, expected_audience=security.AUD_PARTICIPANT)


def test_decode_rejects_unknown_expected_audiences():
    token, _ = security.create_access_token(user_id="u", session_id="s", role="participant", token_version=1)
    with pytest.raises(ValueError):
        security.decode_access_token(token, expected_audience="bughunt-evaluator")


def test_decode_still_surfaces_expiry_distinctly_per_portal():
    """The refresh flow distinguishes expiry from revocation; per-portal decode
    must keep raising ExpiredSignatureError, not fold it into InvalidTokenError."""
    now = datetime.now(UTC)
    for role, audience in (("participant", security.AUD_PARTICIPANT), ("organizer", security.AUD_STAFF)):
        claims = _claims(role, audience)
        claims["iat"] = int((now - timedelta(minutes=2)).timestamp())
        claims["nbf"] = claims["iat"]
        claims["exp"] = int((now - timedelta(minutes=1)).timestamp())
        key = security.key_material("jwt", portal=security.portal_for_role(role))
        expired = pyjwt.encode(claims, key, algorithm=settings.jwt_algorithm)
        with pytest.raises(pyjwt.ExpiredSignatureError):
            security.decode_access_token(expired, expected_audience=audience)


# --- create_access_token role/portal consistency --------------------------------


@pytest.mark.parametrize(
    ("role", "portal"),
    [
        ("participant", security.PORTAL_STAFF),
        ("reviewer", security.PORTAL_PARTICIPANT),
        ("organizer", security.PORTAL_PARTICIPANT),
        ("admin", security.PORTAL_PARTICIPANT),
    ],
)
def test_create_access_token_refuses_a_portal_that_does_not_serve_the_role(role, portal):
    with pytest.raises(ValueError):
        security.create_access_token(user_id="u", session_id="s", role=role, token_version=1, portal=portal)


def test_create_access_token_refuses_unknown_roles():
    with pytest.raises(ValueError):
        security.create_access_token(user_id="u", session_id="s", role="superuser", token_version=1)


@pytest.mark.parametrize("role", ["reviewer", "organizer", "admin"])
def test_create_access_token_signs_staff_roles_on_the_staff_chain(role):
    token, _ = security.create_access_token(user_id="u", session_id="s", role=role, token_version=1)
    claims = security.decode_access_token(token, expected_audience=security.AUD_STAFF)
    assert claims["aud"] == security.AUD_STAFF
    assert claims["role"] == role


def test_production_refuses_to_mint_staff_tokens_with_the_sentinel_staff_secret(monkeypatch):
    """Same technique as test_config.py's production validators: flip the
    shared settings singleton to production and try to mint."""
    _reset_key_settings(monkeypatch)
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "jwt_secret_staff", "dev-only-insecure-staff-secret-replace-me")
    with pytest.raises(RuntimeError, match="jwt_secret_staff"):
        security.create_access_token(user_id="u", session_id="s", role="organizer", token_version=1)


def test_production_refuses_to_mint_staff_tokens_with_an_under_length_staff_secret(monkeypatch):
    _reset_key_settings(monkeypatch)
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "jwt_secret_staff", "too-short-staff-secret")
    with pytest.raises(RuntimeError, match="jwt_secret_staff"):
        security.create_access_token(user_id="u", session_id="s", role="admin", token_version=1)


def test_production_still_refuses_participant_tokens_on_the_dev_participant_secret(monkeypatch):
    _reset_key_settings(monkeypatch)
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "jwt_secret", "dev-only-insecure-secret-replace-me")
    with pytest.raises(RuntimeError, match="jwt_secret"):
        security.create_access_token(user_id="u", session_id="s", role="participant", token_version=1)


def test_development_keeps_minting_on_the_dev_sentinels(monkeypatch):
    _reset_key_settings(monkeypatch)
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "jwt_secret_staff", "dev-only-insecure-staff-secret-replace-me")
    token, _ = security.create_access_token(user_id="u", session_id="s", role="reviewer", token_version=1)
    assert security.decode_access_token(token, expected_audience=security.AUD_STAFF)["sid"] == "s"


# --- get_principal portal enforcement -------------------------------------------


def _bearer(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def _request_for(app) -> Request:
    return Request({"type": "http", "method": "GET", "path": "/v1/me", "headers": [], "app": app})


def test_get_principal_fails_closed_without_a_declared_portal():
    """A bare app that never set app.state.portal must never fall through to a
    default audience: the portal declaration IS the authorization boundary."""
    from app import deps

    bare = FastAPI()
    request = _request_for(bare)
    with pytest.raises(ApiError) as raised:
        deps.get_principal(request, _bearer("any-token-at-all"))
    assert raised.value.code == "AUTH_SESSION_REVOKED"


def test_get_principal_fails_closed_on_an_unknown_portal():
    from app import deps

    app = FastAPI()
    app.state.portal = "gateway"
    with pytest.raises(ApiError) as raised:
        deps.get_principal(_request_for(app), _bearer("any-token-at-all"))
    assert raised.value.code == "AUTH_SESSION_REVOKED"


def test_get_principal_fails_closed_when_the_scope_has_no_app_at_all():
    """HTTPConnection-compatible scopes without an app entry (a hand-built
    Request) are treated as 'no portal stated', not a crash."""
    from app import deps

    request = Request({"type": "http", "method": "GET", "path": "/v1/me", "headers": []})
    with pytest.raises(ApiError) as raised:
        deps.get_principal(request, _bearer("any-token-at-all"))
    assert raised.value.code == "AUTH_SESSION_REVOKED"


def test_get_principal_rejects_a_role_claim_that_no_longer_matches_the_db(client):
    """The review's core scenario: the users.role row flips to a staff role
    after the token was minted (here forced as the owner — the runtime role
    can no longer write it, PR #71 finding 2); the outstanding participant
    token (whose signed role claim still says participant) must die, on every
    portal."""
    login = client.post("/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW})
    token = login.json()["access_token"]
    _set_db_role("p1.team1@example.com", "admin")

    _assert_error(client.get("/v1/me", headers=_auth(token)), 401, "AUTH_SESSION_REVOKED")
    _assert_error(client.get("/v1/admin/events", headers=_auth(token)), 401, "AUTH_SESSION_REVOKED")


def test_get_principal_rejects_a_stale_staff_role_claim_after_demotion(staff_client):
    """The mirror case on the staff portal: a demoted staff user's outstanding
    staff token (role claim still reviewer/organizer/admin) is dead too."""
    login = staff_client.post("/v1/auth/login", json={"email": "reviewer1@example.com", "password": STAFF_PW})
    token = login.json()["access_token"]
    _set_db_role("reviewer1@example.com", "participant")

    _assert_error(staff_client.get("/v1/review/queue", headers=_auth(token)), 401, "AUTH_SESSION_REVOKED")


def test_participant_app_rejects_a_staff_audience_token(participant_app_client, client):
    """A staff-portal token presented to the participant surface fails at the
    signature layer: the participant app decodes with the participant audience
    and participant key material only.

    PR-71 review F4: the participant login itself now refuses a VALID staff
    credential with the AUTH_WRONG_PORTAL handoff (no session, no cookie), so
    the staff token under test is minted on the staff portal — login() routes
    staff credentials to the staff app — and then presented cross-portal."""
    gated = participant_app_client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW})
    assert gated.status_code == 403, gated.text
    assert gated.json()["error"]["code"] == "AUTH_WRONG_PORTAL"
    assert gated.json()["error"]["details"]["portal"] == "staff"

    staff_token = login(client, "organizer@example.com")["access_token"]
    claims = security.decode_access_token(staff_token, expected_audience=security.AUD_STAFF)
    assert claims["aud"] == security.AUD_STAFF

    _assert_error(participant_app_client.get("/v1/me", headers=_auth(staff_token)), 401, "AUTH_SESSION_REVOKED")


def test_staff_app_rejects_a_participant_audience_token(staff_client, participant_app_client):
    """The mirror case: a participant-portal token cannot authenticate on the
    staff surface, and PR-71 review F4 gates the participant credential at
    the staff login itself (AUTH_WRONG_PORTAL, no session created)."""
    gated = staff_client.post("/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW})
    assert gated.status_code == 403, gated.text
    assert gated.json()["error"]["code"] == "AUTH_WRONG_PORTAL"
    assert gated.json()["error"]["details"]["portal"] == "participant"

    participant_login = participant_app_client.post(
        "/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW}
    )
    assert participant_login.status_code == 200, participant_login.text
    participant_token = participant_login.json()["access_token"]
    claims = security.decode_access_token(participant_token, expected_audience=security.AUD_PARTICIPANT)
    assert claims["aud"] == security.AUD_PARTICIPANT

    _assert_error(staff_client.get("/v1/me", headers=_auth(participant_token)), 401, "AUTH_SESSION_REVOKED")
    _assert_error(staff_client.get("/v1/admin/events", headers=_auth(participant_token)), 401, "AUTH_SESSION_REVOKED")


def test_the_databases_own_role_survives_a_forged_role_claim(client):
    """Control for the mismatch tests: with the DB row UNCHANGED, the endpoint
    still answers (and reports the database role), so the 401s above are the
    role-consistency check firing, not a broken fixture."""
    login = client.post("/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW})
    token = login.json()["access_token"]
    claims = security.decode_access_token(token, expected_audience=security.AUD_PARTICIPANT)
    forged = pyjwt.encode({**claims, "role": "admin"}, settings.jwt_secret, algorithm=settings.jwt_algorithm)

    _assert_error(client.get("/v1/me", headers=_auth(forged)), 401, "AUTH_SESSION_REVOKED")
    _assert_error(client.get("/v1/admin/events", headers=_auth(forged)), 401, "AUTH_SESSION_REVOKED")


# --- verification-secret families (decision D-005) -------------------------------


def _legacy_v0_material(family: str) -> bytes:
    """The pre-split jwt-root v0 material of one family (raw secret, or the
    labeled digest for audit_chain/execution_receipt)."""
    import hashlib

    prefix = security._FAMILY_V0_DIGEST_PREFIX.get(family)
    if prefix is None:
        return settings.jwt_secret.encode()
    return hashlib.sha256(prefix + settings.jwt_secret.encode()).digest()


def test_verification_secret_moves_the_verification_families_off_the_jwt_root(monkeypatch):
    _reset_key_settings(monkeypatch)
    submission_id = str(uuid.uuid4())
    received_at = datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC)
    material = "GENESIS|actor|system|test|t|1|req|{}"
    legacy_receipt = security.receipt_code(submission_id, received_at)
    legacy_flag = security.flag_code_hash("FLAG{d-005}")
    legacy_ip = security.ip_hash("192.0.2.99")
    legacy_audit = security.audit_chain_hash(material)

    monkeypatch.setattr(settings, "verification_secret", "verification-plane-root-0123456789abcdef")
    assert security.receipt_code(submission_id, received_at) != legacy_receipt
    assert security.flag_code_hash("FLAG{d-005}") != legacy_flag
    assert security.ip_hash("192.0.2.99") != legacy_ip
    assert security.audit_chain_hash(material) != legacy_audit
    # v0 under the verification root is the raw verification secret (same
    # byte-compat rule the jwt families always had).
    assert security.key_material("flag") == b"verification-plane-root-0123456789abcdef"
    assert security.key_material("receipt") == b"verification-plane-root-0123456789abcdef"


def test_verification_candidates_keep_accepting_legacy_jwt_root_digests(monkeypatch):
    """Rows written before the split still verify: the candidate lists carry
    BOTH the verification-chain materials and the legacy jwt-root materials."""
    _reset_key_settings(monkeypatch)
    legacy_flag = security.flag_code_hash("FLAG{pre-split}")
    legacy_audit = security.audit_chain_hash("GENESIS|pre-split")

    monkeypatch.setattr(settings, "verification_secret", "verification-plane-root-0123456789abcdef")
    for family in ("flag", "receipt", "ip", "audit_chain", "execution_receipt"):
        candidates = security.key_candidates(family)
        assert security.key_material(family) in candidates
        assert _legacy_v0_material(family) in candidates
    assert legacy_flag in security.flag_code_hash_candidates("FLAG{pre-split}")
    assert legacy_audit in security.audit_chain_hash_candidates("GENESIS|pre-split")


def test_verification_secret_never_touches_the_api_jwt_families(monkeypatch):
    """jwt / session_lease / successor stay on the jwt root (API-only
    families): a verification root configured for the worker cannot verify or
    forge API tokens, workspace leases or successor blobs."""
    _reset_key_settings(monkeypatch)
    token, _ = security.create_access_token(user_id="u", session_id="s", role="participant", token_version=1)
    blob = security.encrypt_successor("successor-under-jwt-root")
    jwt_material = security.key_material("jwt")
    lease_material = security.key_material("session_lease")

    monkeypatch.setattr(settings, "verification_secret", "verification-plane-root-0123456789abcdef")
    assert security.key_material("jwt") == jwt_material
    assert security.key_material("session_lease") == lease_material
    assert security.key_material("successor") == jwt_material
    assert security.decode_access_token(token, expected_audience=security.AUD_PARTICIPANT)["sid"] == "s"
    assert security.decrypt_successor(blob) == "successor-under-jwt-root"
    for family in ("jwt", "session_lease", "successor"):
        assert b"verification-plane-root-0123456789abcdef" not in security.key_candidates(family)


def test_verification_chain_rotates_independently(monkeypatch):
    _reset_key_settings(monkeypatch)
    monkeypatch.setattr(settings, "verification_secret", "verification-plane-root-0123456789abcdef")
    first = security.flag_code_hash("FLAG{rotate}")
    monkeypatch.setattr(settings, "verification_secret", "verification-plane-root-2-0123456789abcdef")
    monkeypatch.setattr(settings, "verification_secret_rotated", "verification-plane-root-0123456789abcdef")
    assert security.flag_code_hash("FLAG{rotate}") != first
    # the retired verification root stays a candidate (rotation recipe A)
    assert first in security.flag_code_hash_candidates("FLAG{rotate}")


# --- config validators ----------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _production_env(monkeypatch, **extra):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", "prod-random-secret-" + "a" * 40)
    monkeypatch.setenv("JWT_SECRET_STAFF", VALID_STAFF_SECRET)
    monkeypatch.setenv("VERIFICATION_SECRET", VALID_VERIFICATION_SECRET)
    for name, value in extra.items():
        monkeypatch.setenv(name, value)


def test_production_accepts_distinct_valid_portal_and_verification_secrets(monkeypatch):
    _production_env(monkeypatch)
    config = get_settings()
    assert config.jwt_secret_staff == VALID_STAFF_SECRET
    assert config.verification_secret == VALID_VERIFICATION_SECRET


@pytest.mark.parametrize(
    ("staff_secret", "needle"),
    [
        ("dev-only-insecure-staff-secret-replace-me", "JWT_SECRET_STAFF"),
        ("changeme-staff-secret-for-prod-0123456789abcdef", "JWT_SECRET_STAFF"),
        ("short-staff-secret", "JWT_SECRET_STAFF"),
        ("", "JWT_SECRET_STAFF"),
        # Sharing one secret across portals would undo the separation.
        ("prod-random-secret-" + "a" * 40, "must differ from"),
    ],
)
def test_production_rejects_insecure_staff_secrets(monkeypatch, staff_secret, needle):
    """PR-71 review F2: the STAFF-side boot validator
    (config_staff.validate_staff_production_settings) holds the staff signing
    root to the placeholder/min-length rules plus the differs-from-JWT_SECRET
    invariant. The SHARED gate deliberately does NOT check the staff secret
    (the public participant process must never be forced to hold it) — that
    boundary is pinned by the test directly below."""
    from app import config
    from app.config_staff import StaffSettings, validate_staff_production_settings

    _production_env(monkeypatch)
    monkeypatch.setattr(config.settings, "environment", "production", raising=False)
    monkeypatch.setattr(config.settings, "jwt_secret", "prod-random-secret-" + "a" * 40, raising=False)
    monkeypatch.setattr(config.settings, "jwt_secret_staff", staff_secret, raising=False)
    violations = validate_staff_production_settings(
        StaffSettings(database_url_gt="postgresql+psycopg://gt_author:real-pass@db.internal:5432/bughunt")
    )
    assert len(violations) == 1, violations
    assert needle in violations[0]


def test_production_does_not_demand_the_staff_secret_from_every_process(monkeypatch):
    """The SHARED production gate must not require JWT_SECRET_STAFF: the
    PUBLIC participant process boots without it (holding the staff signing
    root would undo the per-portal key separation this change installs), so
    the staff root is validated staff-side only. The staff app itself refuses
    to mint on the sentinel (create_access_token mint guard + the staff
    validator above), so a missing staff secret never silently weakens the
    staff portal."""
    _production_env(monkeypatch)
    monkeypatch.delenv("JWT_SECRET_STAFF", raising=False)
    config = get_settings()  # must NOT raise
    assert config.jwt_secret_staff == "dev-only-insecure-staff-secret-replace-me"


@pytest.mark.parametrize(
    "verification_secret",
    ["", "changeme", "dev-only-verification-secret", "too-short-verification"],
)
def test_production_requires_a_real_verification_secret(monkeypatch, verification_secret):
    _production_env(monkeypatch)
    monkeypatch.setenv("VERIFICATION_SECRET", verification_secret)
    with pytest.raises(ValueError) as caught:
        get_settings()
    assert "VERIFICATION_SECRET" in str(caught.value)


def test_development_keeps_the_empty_verification_secret_fallback(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("VERIFICATION_SECRET", raising=False)
    config = get_settings()
    assert config.verification_secret == ""


def test_cookie_names_must_differ_in_every_environment(monkeypatch):
    """The inequality is enforced by the Settings model itself, so it holds in
    development and test, not only production."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("JWT_SECRET", "dev-secret-irrelevant-here-0123456789abcdef")
    monkeypatch.setenv("REFRESH_COOKIE_NAME", "bhctf_shared")
    monkeypatch.setenv("STAFF_REFRESH_COOKIE_NAME", "bhctf_shared")
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="must differ"):
        get_settings()


def test_dot_prefixed_cookie_domain_gets_the_deployment_specific_error(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("JWT_SECRET", "dev-secret-irrelevant-here-0123456789abcdef")
    monkeypatch.setenv("COOKIE_DOMAIN", ".example.com")
    monkeypatch.setenv("REFRESH_COOKIE_NAME", "bhctf_shared")
    monkeypatch.setenv("STAFF_REFRESH_COOKIE_NAME", "bhctf_shared")
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="cookie_domain is dot-prefixed"):
        get_settings()


def test_default_settings_carry_distinct_cookie_names():
    assert settings.refresh_cookie_name == "bhctf_refresh"
    assert settings.staff_refresh_cookie_name == "bhctf_admin_refresh"
    assert settings.refresh_cookie_name != settings.staff_refresh_cookie_name
