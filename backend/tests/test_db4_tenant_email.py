"""DB-4 Wave 3 — tenant-scoped email uniqueness + tenant-aware login (SPEC §5.2).

Wave 3 of DB-4, activated 2026-12-04 under the owner directive "fix everything
in DB-4 scope; proceed with the recorded recommended defaults" (DECISIONS.md
D-6, AUTH_EMAIL_BRIEF.md §5). The contract proven here:

* 0031 replaced the global unique ix_app_users_email with the tenant-scoped
  case-normalized unique ix_app_users_tenant_email ON app.users (tenant_id,
  lower(email)) — the same email may exist in two tenants, the same
  case-insensitive email may exist only once per tenant.
* Login gained an optional server-resolved tenant slug (LoginIn.tenant): an
  explicit slug resolves to exactly one tenant row and scopes the user lookup;
  an unknown slug folds into the generic AUTH_INVALID_CREDENTIALS path
  (non-enumerating, no raw-UUID tenant handling).
* A tenant-LESS login over an email that now exists in several tenants fails
  CLOSED with the generic invalid-credentials response (the AEB §5.1
  count-probe; never an arbitrary-row authentication — AEB §7's cross-tenant
  takeover coupling).
* The registration 4xx mapping ("This email is already registered.") now serves
  the within-tenant duplicate under the NEW index name, and
  fk_challenge_commands_created_by (Q6, 0034) rejects orphan creators.

FAIL-ON-PRE-FIX contract (same discipline as test_db4_catalog_integrity.py):
on a migration chain without 0031 the duplicate-row and catalog tests FAIL
loudly (cross-tenant insert hits the old global unique; the new index is
missing) — never skip — so the first run that can go green is the
post-integration run. Real PostgreSQL only: the module is PG-gated exactly like
test_db4_catalog_integrity.py; without PostgreSQL answering on
127.0.0.1:$PGPORT the whole module skips with an explicit reason and CI (which
applies the full chain before pytest) remains the executor of record.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager as _admin_contextmanager

import psycopg
import pytest
from conftest import ADMIN_URL, PGPORT, login_response
from sqlalchemy import create_engine as _admin_create_engine
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker as _admin_sessionmaker

# Same DSNs as conftest (PGPORT-aware), in plain libpq form for psycopg.
ADMIN_DSN = ADMIN_URL.replace("+psycopg", "")
SERVER_DSN = f"postgresql://pgadmin@127.0.0.1:{PGPORT}/postgres"

PW = "Wave3-Tenant-Password-123!"
DUP_EMAIL = "wave3.duplicate@example.com"

# Fixture identity: main's PR #74 review fix revoked INSERT on app.users from
# the app_api runtime role, so account-provisioning fixtures below run on the
# privileged admin engine (the same identity seed.py uses for provisioning).
# admin_session mirrors app.db.app_session's commit-on-exit semantics.
_admin_engine_obj = _admin_create_engine(ADMIN_URL)
_AdminSessionMaker = _admin_sessionmaker(bind=_admin_engine_obj, expire_on_commit=False)


@_admin_contextmanager
def admin_session():
    s = _AdminSessionMaker()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def _pg_reachable() -> bool:
    """Is a PostgreSQL answering on the conftest host/port at all?"""
    try:
        with psycopg.connect(SERVER_DSN, connect_timeout=3):
            return True
    except (psycopg.OperationalError, psycopg.InterfaceError):
        return False


if not _pg_reachable():
    pytest.skip(
        f"DB-4 tenant-email tests require a reachable PostgreSQL at 127.0.0.1:{PGPORT}; "
        "CI is the executor of record (PLAN section 7)",
        allow_module_level=True,
    )


# --- SQL-level helpers (app_session SQL fixtures per the isolation-module style) ---


def _scalar(stmt: str, params: dict):
    from app.db import app_session

    with app_session() as s:
        return s.execute(text(stmt), params).scalar_one()


def _create_tenant(slug_prefix: str) -> tuple[str, str]:
    """Insert a tenant; return (tenant_id, slug)."""
    from app.db import app_session

    with app_session() as s:
        tenant_id = str(uuid.uuid4())
        slug = f"{slug_prefix}-{uuid.uuid4().hex[:10]}"
        s.execute(
            text("INSERT INTO app.tenants (id, name, slug) VALUES (CAST(:i AS uuid), :n, :slug)"),
            {"i": tenant_id, "n": f"Wave 3 tenant {slug_prefix}", "slug": slug},
        )
    return tenant_id, slug


def _create_user(tenant_id: str, email: str, *, with_password: bool, role: str = "reviewer") -> str:
    """Insert a user directly (the participant API cannot express a second
    tenant, and staff registration is scoped to the CALLER's tenant)."""
    from app import security

    with admin_session() as s:
        user_id = str(uuid.uuid4())
        s.execute(
            text(
                "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) "
                "VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :e, :n, :r, :p)"
            ),
            {
                "i": user_id,
                "t": tenant_id,
                "e": email,
                "n": "Wave 3 Duplicate User",
                "r": role,
                "p": security.hash_password(PW) if with_password else None,
            },
        )
    return user_id


def _two_tenant_duplicate_world(prefix: str) -> dict:
    """Two fresh tenants holding the SAME lower(email), both users passworded.

    Only legal under 0031's tenant-scoped index: on a pre-0031 chain the second
    insert raises (fail-on-pre-fix by design)."""
    tenant_a, slug_a = _create_tenant(f"{prefix}-a")
    tenant_b, slug_b = _create_tenant(f"{prefix}-b")
    user_a = _create_user(tenant_a, DUP_EMAIL, with_password=True)
    user_b = _create_user(tenant_b, DUP_EMAIL, with_password=True)
    return {
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "slug_a": slug_a,
        "slug_b": slug_b,
        "user_a": user_a,
        "user_b": user_b,
    }


# --- 1. catalog: the index swap landed (fail-on-pre-fix) -----------------------


def test_catalog_tenant_email_index_present_and_global_index_dropped(_test_db):
    """0031 swapped the global email unique for the tenant-scoped expression
    index: ix_app_users_tenant_email ON app.users (tenant_id, lower(email))
    exists exactly once, and ix_app_users_email is gone. The indexdef compare
    is whitespace/case-normalized, not an exact-string pin (PG-version
    robustness, same fold as test_db4_catalog_integrity.py)."""
    with psycopg.connect(ADMIN_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_app_users_tenant_email'")
            rows = cur.fetchall()
            assert len(rows) == 1, (
                "ix_app_users_tenant_email must exist exactly once: this database's migration "
                "chain does not yet include 0031_db4_tenant_scoped_email.sql (fail-on-pre-fix "
                "by design, PLAN section 7)"
            )
            normalized = " ".join(rows[0][0].split()).lower()
            assert normalized.startswith("create unique index"), f"must be a UNIQUE index: {rows[0][0]!r}"
            assert "on app.users" in normalized, f"index sits on the wrong table: {rows[0][0]!r}"
            assert "using btree" in normalized, f"index must be btree: {rows[0][0]!r}"
            # PostgreSQL 16/17 renders the expression key with an explicit cast:
            # (tenant_id, lower((email)::text)) — the recorded rendering in
            # test_db4_catalog_integrity.py. Compare the key after
            # " using btree " with the ::text cast and spaces stripped (same
            # PG-version-robustness fold) so the assertion still fails on any
            # real drift of the key columns or expression.
            _, _, key = normalized.partition(" using btree ")
            compact_key = key.replace("::text", "").replace(" ", "")
            assert compact_key in ("(tenant_id,lower(email))", "(tenant_id,lower((email)))"), (
                f"tenant-scoped expression key drifted: {rows[0][0]!r}"
            )
            cur.execute("SELECT count(*) FROM pg_indexes WHERE schemaname = 'app' AND indexname = 'ix_app_users_email'")
            assert cur.fetchone()[0] == 0, (
                "the global ix_app_users_email must be dropped by 0031; leaving both in place "
                "would keep cross-tenant email reuse impossible"
            )


def test_catalog_lower_email_probe_index_present(_test_db):
    """0032 serves the tenant-less login ambiguity probe: the plain,
    NON-UNIQUE functional index ix_app_users_lower_email ON app.users
    (lower(email)) exists exactly once (audit F-027; the tenant-scoped
    unique's leading tenant_id column cannot serve the tenant-less probe).
    Same whitespace/case-normalized, PG-version-robust compare fold as the
    tenant-email index test above."""
    with psycopg.connect(ADMIN_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_app_users_lower_email'")
            rows = cur.fetchall()
            assert len(rows) == 1, (
                "ix_app_users_lower_email must exist exactly once: this database's migration "
                "chain does not yet include 0032_users_login_email_probe_index.sql"
            )
            normalized = " ".join(rows[0][0].split()).lower()
            assert normalized.startswith("create index"), (
                f"must be a PLAIN index (never unique: the same email may exist per tenant): {rows[0][0]!r}"
            )
            assert "on app.users" in normalized, f"index sits on the wrong table: {rows[0][0]!r}"
            assert "using btree" in normalized, f"index must be btree: {rows[0][0]!r}"
            _, _, key = normalized.partition(" using btree ")
            compact_key = key.replace("::text", "").replace(" ", "")
            assert compact_key in ("(lower(email))", "(lower((email)))"), f"probe index key drifted: {rows[0][0]!r}"


# --- 2. uniqueness semantics ----------------------------------------------------


def test_same_email_in_two_tenants_is_allowed(client):
    """(a) The same email may exist once per tenant — twice across two tenants,
    including a mixed-case spelling that normalizes onto the same
    (tenant_id, lower(email)) group."""
    tenant_a, _ = _create_tenant("wave3-a")
    tenant_b, _ = _create_tenant("wave3-b")
    _create_user(tenant_a, DUP_EMAIL, with_password=False)
    _create_user(tenant_b, DUP_EMAIL.upper(), with_password=False)  # case-insensitive group
    assert _scalar("SELECT count(*) FROM app.users WHERE lower(email) = :e", {"e": DUP_EMAIL}) == 2
    assert _scalar("SELECT count(DISTINCT tenant_id) FROM app.users WHERE lower(email) = :e", {"e": DUP_EMAIL}) == 2


def test_same_email_twice_in_one_tenant_rejected_by_new_index(client):
    """(b) A case-insensitive duplicate WITHIN one tenant violates
    ix_app_users_tenant_email specifically (the old global unique is gone)."""
    tenant, _ = _create_tenant("wave3-dup")
    _create_user(tenant, "wave3.same.tenant@example.com", with_password=False)

    with pytest.raises(IntegrityError) as excinfo:
        with admin_session() as s:
            s.execute(
                text(
                    "INSERT INTO app.users (id, tenant_id, email, name, role) "
                    "VALUES (gen_random_uuid(), CAST(:t AS uuid), :e, 'Duplicate', 'reviewer')"
                ),
                {"t": tenant, "e": "WAVE3.SAME.TENANT@EXAMPLE.COM"},  # same lower(email), raw case differs
            )
    assert "ix_app_users_tenant_email" in str(excinfo.value), (
        "the within-tenant duplicate must be rejected by the NEW tenant-scoped index"
    )
    # exactly one row survived (the failed session rolled back its own attempt)
    assert (
        _scalar("SELECT count(*) FROM app.users WHERE lower(email) = :e", {"e": "wave3.same.tenant@example.com"}) == 1
    )


def test_within_tenant_duplicate_registration_maps_to_4xx(client, staff_identity_app_session):
    # staff_identity_app_session: /v1/auth/register INSERTs app.users, which
    # main's PR #74 revoked from the app_api runtime role (see the sibling
    # test in test_admin_managed_accounts.py).
    """(b, API leg) The registration path maps the within-tenant duplicate to
    the pre-existing 'email already registered' 4xx — never a 500. The first
    account is created with mixed-case spelling via SQL; the API registration
    of the same lowercased email must hit the new index and map to 422."""
    from fastapi.testclient import TestClient

    # The staff account joins the CALLER's tenant (auth.py uses require_tenant
    # of the admin principal), so the duplicate must live in the SEEDED tenant —
    # the admin's own — for the violation to be within-tenant.
    seed_tenant = _scalar("SELECT tenant_id FROM app.users WHERE email = 'admin@example.com'", {})
    _create_user(seed_tenant, "Wave3.Register.Dup@Example.com", with_password=False)

    # PR-71 F4 portal gate: the seeded admin is a staff-role account, so the
    # shared login must be posted on the staff origin (conftest.login_response
    # routes it); a bare gateway post is answered 403 AUTH_WRONG_PORTAL.
    admin_login = login_response(client, "admin@example.com", "Dev-only!Passw0rd!")
    assert admin_login.status_code == 200, admin_login.text
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {admin_login.json()['access_token']}"})
    admin.post("/v1/auth/step-up", json={"password": "Dev-only!Passw0rd!"}).raise_for_status()

    registration = admin.post(
        "/v1/auth/register",
        json={
            "email": "wave3.register.dup@example.com",  # same lower(email), caller's tenant
            "name": "Wave 3 Duplicate Registration",
            "role": "reviewer",
            "password": PW,
        },
    )
    assert registration.status_code == 422, registration.text
    assert registration.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "already registered" in registration.json()["error"]["details"]["email"]


# --- 3. login tenant resolution -------------------------------------------------


def test_login_with_explicit_tenant_resolves_unambiguously(client):
    """(c) The duplicated email is unambiguous under an explicit tenant slug:
    each slug resolves to exactly that tenant's account (server-side resolution,
    user id asserted per tenant), including a mixed-case email spelling."""
    world = _two_tenant_duplicate_world("wave3-login")
    # The duplicate-world users are reviewer-role accounts, so their logins
    # (tenant slug or not) are served by the STAFF portal: posting them bare
    # on the participant gateway is answered 403 AUTH_WRONG_PORTAL (PR-71 F4).
    from fastapi.testclient import TestClient as _TC

    staff_login = _TC(client.app.staff_app)
    for tenant_id, slug, expected in (
        (world["tenant_a"], world["slug_a"], world["user_a"]),
        (world["tenant_b"], world["slug_b"], world["user_b"]),
    ):
        response = staff_login.post("/v1/auth/login", json={"email": DUP_EMAIL, "password": PW, "tenant": slug})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["user"]["id"] == expected, "explicit slug must resolve to THAT tenant's account"
        # and the session binds the SAME tenant context every other login derives
        # from (Principal.tenant_id re-derived from the resolved users row)
        me = client.get("/v1/me", headers={"Authorization": f"Bearer {body['access_token']}"})
        assert me.status_code == 200, me.text
        assert me.json()["tenant_id"] == tenant_id

    mixed_case = staff_login.post(
        "/v1/auth/login",
        json={"email": DUP_EMAIL.upper(), "password": PW, "tenant": world["slug_b"]},
    )
    assert mixed_case.status_code == 200, mixed_case.text
    assert mixed_case.json()["user"]["id"] == world["user_b"]


def test_login_without_tenant_on_duplicated_email_fails_closed(client):
    """(d) With the tenant omitted, a correct password over a duplicated email
    must fail CLOSED with the generic invalid-credentials response — never an
    arbitrary-row authentication (AEB §5.1 count-probe, AEB §7 coupling)."""
    _two_tenant_duplicate_world("wave3-notenant")
    wrong_password = client.post(
        "/v1/auth/login",
        json={"email": "reviewer1@example.com", "password": "not-the-right-password"},
    )
    assert wrong_password.status_code == 401
    generic = wrong_password.json()["error"]

    ambiguous = client.post(
        "/v1/auth/login",
        json={"email": DUP_EMAIL, "password": PW},  # correct password, no tenant
    )
    assert ambiguous.status_code == 401
    body = ambiguous.json()["error"]
    assert body["code"] == "AUTH_INVALID_CREDENTIALS"
    assert body["message"] == generic["message"], "ambiguous-email failure must be identical to a bad-password failure"
    assert body["request_id"]


def test_login_with_unknown_tenant_slug_is_generic_non_enumerating(client):
    """(e) An unknown slug (and a raw tenant UUID — deliberately not handled)
    folds into the same generic invalid-credentials response as a wrong
    password: same status, same code, same message; no tenant-name leak."""
    _two_tenant_duplicate_world("wave3-unknownslug")
    wrong_password = client.post(
        "/v1/auth/login",
        json={"email": "reviewer1@example.com", "password": "not-the-right-password"},
    )
    assert wrong_password.status_code == 401
    generic = wrong_password.json()["error"]

    for bad_tenant in (f"no-such-org-{uuid.uuid4().hex[:10]}", str(uuid.uuid4())):
        response = client.post(
            "/v1/auth/login",
            json={"email": DUP_EMAIL, "password": PW, "tenant": bad_tenant},
        )
        assert response.status_code == 401, response.text
        body = response.json()["error"]
        assert body["code"] == "AUTH_INVALID_CREDENTIALS"
        assert body["message"] == generic["message"]
        assert body["request_id"]


# --- 4. fk_challenge_commands_created_by (Q6, 0034) -----------------------------


def test_challenge_commands_created_by_fk_valid_insert_ok_orphan_rejected(client):
    """(f) The Q6 FK: a command attributed to a real user inserts cleanly; an
    orphan created_by is rejected by fk_challenge_commands_created_by
    (ON DELETE RESTRICT per the Q5 recorded default)."""
    from app.db import app_session

    command_id = str(uuid.uuid4())
    with app_session() as s:
        version_id = s.execute(text("SELECT id FROM app.challenge_versions LIMIT 1")).scalar_one()
        creator_id = s.execute(text("SELECT id FROM app.users WHERE role = 'admin' LIMIT 1")).scalar_one()
        s.execute(
            text(
                "INSERT INTO app.challenge_commands "
                "(id, challenge_version_id, command_key, command_template, created_by) "
                "VALUES (CAST(:i AS uuid), CAST(:v AS uuid), :k, 'echo valid', CAST(:u AS uuid))"
            ),
            {
                "i": command_id,
                "v": str(version_id),
                "k": f"wave3-valid-{uuid.uuid4().hex[:8]}",
                "u": str(creator_id),
            },
        )
        assert (
            s.execute(
                text("SELECT count(*) FROM app.challenge_commands WHERE id = CAST(:i AS uuid)"),
                {"i": command_id},
            ).scalar_one()
            == 1
        )
        # remove the evidence in-session (committed); the next seed reset would
        # TRUNCATE it anyway, but leave no row behind that references seeded rows
        s.execute(text("DELETE FROM app.challenge_commands WHERE id = CAST(:i AS uuid)"), {"i": command_id})

    with pytest.raises(IntegrityError) as excinfo:
        with app_session() as s:
            version_id = s.execute(text("SELECT id FROM app.challenge_versions LIMIT 1")).scalar_one()
            s.execute(
                text(
                    "INSERT INTO app.challenge_commands "
                    "(id, challenge_version_id, command_key, command_template, created_by) "
                    "VALUES (gen_random_uuid(), CAST(:v AS uuid), :k, 'echo orphan', CAST(:u AS uuid))"
                ),
                {"v": str(version_id), "k": f"wave3-orphan-{uuid.uuid4().hex[:8]}", "u": str(uuid.uuid4())},
            )
    assert "fk_challenge_commands_created_by" in str(excinfo.value), (
        "the orphan creator must be rejected by the NEW foreign key, not by any other constraint"
    )


# --- 5. concurrent same-tenant registration convergence (F-002) -----------------


def test_concurrent_same_tenant_registrations_converge_to_one_row(client, staff_identity_app_session):
    # staff_identity_app_session: the racing /v1/auth/register INSERTs write
    # app.users, admin_api's surface in production (PR #71 review finding 2);
    """(F-002) N concurrent POST /v1/auth/register for the same (tenant, email)
    converge: exactly one success (the route's declared status is 201), every
    loser the 422 VALIDATION_ERROR "already registered" mapping, zero 500s,
    and exactly one users row for the (tenant, email) by direct SQL count.

    The registration payload carries NO tenant field: the staff account joins
    the CALLER's tenant (require_tenant of the admin principal), so the racing
    inserts all target the seeded tenant and ix_app_users_tenant_email is the
    sole arbiter. The ThreadPoolExecutor + Barrier start discipline and the
    per-thread TestClient mirror the repo's concurrency harnesses
    (test_rate_limit_eviction.py, test_admin_5_1_followups.py). N=6 stays under
    the register route's own per-IP limiter (10/60s), so what is under test is
    the unique-index arbitration, not the limiter.
    """
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    from fastapi.testclient import TestClient

    # PR-71 F4 portal gate: the seeded admin is a staff-role account — route
    # the login on the staff origin (conftest.login_response).
    admin_login = login_response(client, "admin@example.com", "Dev-only!Passw0rd!")
    assert admin_login.status_code == 200, admin_login.text
    admin = TestClient(client.app)
    admin.headers.update({"Authorization": f"Bearer {admin_login.json()['access_token']}"})
    admin.post("/v1/auth/step-up", json={"password": "Dev-only!Passw0rd!"}).raise_for_status()

    email = f"wave3.race.{uuid.uuid4().hex[:10]}@example.com"
    payload = {"email": email, "name": "Wave 3 Race Registration", "role": "reviewer", "password": PW}
    token = admin.headers["Authorization"]
    n = 6
    start = Barrier(n)
    results: list[tuple[int, dict]] = []
    lock = Lock()

    def worker() -> None:
        c = TestClient(client.app)
        c.headers.update({"Authorization": token})
        start.wait(timeout=10)
        r = c.post("/v1/auth/register", json=payload)
        with lock:
            results.append((r.status_code, r.json()))

    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(worker) for _ in range(n)]
        for future in futures:
            future.result(timeout=60)

    assert len(results) == n, results
    codes = [code for code, _ in results]
    assert codes.count(201) == 1, results
    assert set(codes) <= {201, 422}, results
    losers = [body for code, body in results if code == 422]
    assert len(losers) == n - 1
    for body in losers:
        assert body["error"]["code"] == "VALIDATION_ERROR", body
        assert "already registered" in body["error"]["details"]["email"], body
    assert all(code < 500 for code, _ in results), results

    seed_tenant = _scalar("SELECT tenant_id FROM app.users WHERE email = 'admin@example.com'", {})
    assert (
        _scalar(
            "SELECT count(*) FROM app.users WHERE email = :e AND tenant_id = CAST(:t AS uuid)",
            {"e": email, "t": seed_tenant},
        )
        == 1
    ), "the database must hold exactly one row for the raced (tenant, email)"


# --- 6. the login rate-limit key is tenant-invariant (F-014, DECISIONS D-6) -----


def test_login_rate_limit_bucket_is_tenant_invariant(client):
    """(F-014, DECISIONS D-6) The login rate-limit key is deliberately GLOBAL
    per email (login-u:{email}): alternating failed logins WITH and WITHOUT
    tenant slug spellings consume ONE shared 10-per-60s budget, so once the
    budget is exhausted every further attempt - with any tenant field or none -
    trips the same limited outcome, and the bucket registry holds exactly ONE
    key for the email (no tenant-qualified variants) whose hit count reflects
    the total consumed across the tenant spellings."""
    from app import deps

    email = "reviewer1@example.com"
    _, other_slug = _create_tenant("wave3-rlimit")
    seeded_slug = _scalar(
        "SELECT t.slug FROM app.tenants t JOIN app.users u ON u.tenant_id = t.id WHERE u.email = :e",
        {"e": email},
    )
    variants = [None, seeded_slug, other_slug]
    wrong_password = "not-the-right-password-xyz"
    messages = set()

    def attempt(tenant: str | None):
        body = {"email": email, "password": wrong_password}
        if tenant is not None:
            body["tenant"] = tenant
        return client.post("/v1/auth/login", json=body)

    # the 10-per-60s budget is consumed by all tenant spellings together
    for index in range(10):
        r = attempt(variants[index % 3])
        assert r.status_code == 401, r.text
        err = r.json()["error"]
        assert err["code"] == "AUTH_INVALID_CREDENTIALS", err
        messages.add(err["message"])
    assert len(messages) == 1, "every tenant spelling of the failed login must serve the same generic response"

    # exhausted: every further attempt, with or without any tenant field, is limited
    for variant in variants:
        limited = attempt(variant)
        assert limited.status_code == 429, limited.text
        err = limited.json()["error"]
        assert err["code"] == "AUTH_RATE_LIMITED", err
        assert 1 <= int(err["details"]["retry_after_s"]) <= 60, err

    # the registry: one bare-email key, no tenant-qualified variants, holding
    # the full ten hits accumulated across the tenant spellings
    login_keys = sorted(k for k in deps._bucket if k.startswith("login-u:"))
    assert login_keys == [f"login-u:{email}"], (
        "the login-u bucket must be keyed by the bare email only: a tenant-qualified variant would "
        "split the brute-force budget per named tenant (DECISIONS.md D-6 forbids exactly that)"
    )
    assert len(deps._bucket[f"login-u:{email}"]) == 10


def test_tenantless_login_resolves_ambiguity_in_a_single_statement(client, monkeypatch):
    """Review round 3 (M2): the tenant-less ambiguity decision is ONE SQL
    statement, so it reads ONE READ-COMMITTED snapshot.

    The pre-fix code COUNTed the matches and then FETCHed the candidate in a
    second statement: a second tenant registering the same email between the
    two snapshots made the fetch see two rows where the count saw one, and
    the un-scoped .first() could authenticate an arbitrary matching account.
    A single LIMIT-2 statement cannot split its decision across snapshots:
    two rows -> reject, exactly one -> authenticate. This pin instruments the
    session so the tenant-less login path is observed executing EXACTLY ONE
    app.users SELECT — the structural property that closes the race — while
    the duplicate world keeps the ambiguity rejection above covered."""
    _two_tenant_duplicate_world("wave3-single-stmt")

    import app.routers.auth as auth_mod

    class _CountingSession:
        def __init__(self, real):
            self._real = real
            self.user_selects = 0

        def __getattr__(self, name):
            return getattr(self._real, name)

        def execute(self, stmt, *args, **kwargs):
            rendered = str(stmt)
            if "FROM app.users" in rendered:
                self.user_selects += 1
            return self._real.execute(stmt, *args, **kwargs)

    observed = []
    real_app_session = auth_mod.app_session

    from contextlib import contextmanager as _cm

    @_cm
    def _counting_app_session():
        with real_app_session() as real_session:
            counting = _CountingSession(real_session)
            observed.append(counting)
            yield counting

    monkeypatch.setattr(auth_mod, "app_session", _counting_app_session)
    try:
        ambiguous = client.post(
            "/v1/auth/login",
            json={"email": DUP_EMAIL, "password": PW},
        )
        assert ambiguous.status_code == 401
        assert ambiguous.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    finally:
        monkeypatch.setattr(auth_mod, "app_session", real_app_session)

    assert observed, "the login route must open an app_session"
    # Exactly one app.users read on the tenant-less path: the one LIMIT-2
    # resolution statement (a count-then-fetch pair would read two).
    assert observed[0].user_selects == 1, (
        f"the tenant-less ambiguity decision must be a single statement; saw {observed[0].user_selects}"
    )
