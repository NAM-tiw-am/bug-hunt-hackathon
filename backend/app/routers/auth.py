"""Authentication endpoints (spec AUTH-1..05), mounted on BOTH portals.

This router is shared by the participant app (public origin) and the staff
app (admin origin); every handler resolves WHICH portal it is serving from
``request.app.state.portal`` (set by the two factories) and stays inside it
(PR-71 review findings 4 and 7):

- POST /auth/login: rate limited, generic error (no account enumeration);
  a VALID credential whose role the portal does not serve is refused with
  403 AUTH_WRONG_PORTAL (a portal handoff carrying details.portal and
  details.portal_url), while a WRONG password keeps the generic 401 so the
  gate never becomes an account-existence oracle.
- POST /auth/refresh: cookie + CSRF headers; rotates the refresh token family;
  reuse outside the grace window revokes the family (AUTH-4). The refresh
  cookie is read/written under the PORTAL's own cookie name
  (settings.refresh_cookie_name vs settings.staff_refresh_cookie_name) and
  the successor blob is encrypted on the portal's own key chain
  (security.encrypt_successor/decrypt_successor, portal=...).
- Account onboarding: admins register accounts; first sign-in sets an initial
  password for registered accounts that do not have one.
- Password resets are admin-only through the admin router.
- GET /me, /me/sessions, POST /me/acceptances, POST /auth/step-up.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .. import security
from ..audit import audit_write
from ..config import is_production as config_is_production
from ..config import settings
from ..db import app_session, uuid7
from ..deps import (
    STEP_UP_WINDOW_S,
    Principal,
    check_csrf,
    get_principal,
    rate_limit,
    require_admin,
    require_role,
    step_up_verified,
)
from ..errors import ApiError
from ..tenancy import require_tenant

router = APIRouter(tags=["auth"])


def _request_portal(request: Request) -> str:
    """The portal this app serves, from ``app.state.portal`` (PR-71 finding 4).

    Fail closed with AUTH_SESSION_REVOKED exactly like deps.get_principal:
    the two app factories declare their portal at construction time, and an
    app that never stated one (or stated an unknown value) must not serve
    auth at all — a missing declaration must not silently fall back to a
    default portal, which would re-blur the boundary this module enforces.
    """
    try:
        app = request.app
    except (AttributeError, KeyError):
        # HTTPConnection-compatible scopes without an app entry are treated
        # as "no portal stated", mirroring deps.get_principal's tolerance.
        app = None
    portal = getattr(getattr(app, "state", None), "portal", None)
    if portal not in (security.PORTAL_PARTICIPANT, security.PORTAL_STAFF):
        raise ApiError("AUTH_SESSION_REVOKED")
    return portal


def _refresh_cookie_name(portal: str) -> str:
    """The refresh-cookie name of one portal (PR-71 review finding 7).

    The participant and staff portals use DIFFERENT cookie names so a shared
    cookie_domain can never let one portal overwrite the other's refresh
    family; config's model validator refuses equal names in every environment.
    """
    if portal == security.PORTAL_STAFF:
        return settings.staff_refresh_cookie_name
    return settings.refresh_cookie_name


def _set_refresh_cookie(response: Response, raw_token: str, portal: str) -> None:
    response.set_cookie(
        key=_refresh_cookie_name(portal),
        value=raw_token,
        max_age=settings.refresh_token_ttl_s,
        httponly=True,
        # REM-002 review M-12: normalized production check — a capitalized
        # ENVIRONMENT must not silently send the refresh cookie unsecured.
        secure=config_is_production(),
        samesite="strict",
        path="/v1/auth/refresh",  # scoped to the refresh route only (spec 6.1)
        domain=settings.cookie_domain or None,
    )


def _clear_refresh_cookie(response: Response, portal: str) -> None:
    response.delete_cookie(
        key=_refresh_cookie_name(portal),
        path="/v1/auth/refresh",
        domain=settings.cookie_domain or None,
    )


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=200)
    # DB-4 Wave 3 (Q2 recorded answer, AUTH_EMAIL_BRIEF.md §3/§5): optional stable
    # tenant SLUG, resolved server-side against app.tenants.slug (unique,
    # 0001_init.sql:56-59). Additive and backward-compatible: omitting it keeps
    # today's global-lookup behavior (with the 0031 fail-closed count-probe for
    # ambiguous emails below). A raw tenant UUID is deliberately NOT handled as
    # such (SPEC §5.2: never trust an unauthenticated client UUID) — a UUID string
    # simply matches no slug and folds into the generic invalid-credentials path.
    # F-025: no min_length — an empty or whitespace-only value is normalized to
    # the tenant-less login path below, exactly like an omitted field, instead of
    # splitting "" (422) from " " (tenant-less) across validation layers.
    tenant: str | None = Field(default=None, max_length=80)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    # The portal this app serves (participant = public origin, staff = admin
    # origin). Fail closed when the factory never declared one.
    portal = _request_portal(request)
    # PR-71 review finding 4 (P2): the roles THIS portal serves. A credential
    # whose role is outside this set is a misdirected sign-in, not an auth
    # failure — see the gate below.
    roles_served = security.roles_for_portal(portal)
    # REM-003 (v1 limitation, deferred by design to ADR-008): staff
    # (organizer/admin/reviewer) sign-in is the SAME single-factor password
    # flow used by participants; since the REM-002 process split it is served
    # from the STAFF origin only (this router is dual-mounted, and the portal
    # gate below refuses cross-portal credentials), but the password itself
    # remains the only factor on that origin.  Password re-entry is NOT
    # MFA -- a phished/reused staff password grants both initial access and the
    # step-up factor.  The production path is Cloudflare Access (separate admin
    # origin + identity proxy) plus WebAuthn/TOTP as a true second factor, plus
    # a staff-specific 60-minute idle expiry.  None of that infrastructure
    # exists in v1, so this comment marks the residual high-impact risk.  What
    # the code CAN do here is tighten the staff access-token TTL; that requires
    # ``security.create_access_token`` to accept a role-driven (or explicit)
    # ``ttl_s`` and is a cross-file change tracked for the orchestrator (see
    # final report).  Do not treat the absence of MFA as accepted: it is a
    # documented waiver pending ADR-008.
    ip = request.client.host if request.client else ""
    rate_limit(f"login:{ip}", limit=20, window_s=60)
    # Kept deliberately GLOBAL (per-email, tenant-independent) as the hardening
    # choice AEB §5.2 sanctions: the per-email brute-force budget must not
    # multiply out per named tenant, and the key never leaks whether a tenant
    # exists. Recorded in DECISIONS.md D-6.
    rate_limit(f"login-u:{body.email.lower()}", limit=10, window_s=60)
    with app_session() as s:
        # DB-4 Wave 3 tenant resolution (AEB §5.1): with an explicit slug, the
        # tenant is resolved SERVER-side and the user lookup is scoped to that
        # tenant_id; an unknown slug folds into the exact same dummy-Argon2
        # generic path as an unknown email (non-enumerating — no tenant-name
        # leak, same response shape as a bad password). Sessions carry no tenant
        # of their own: Principal.tenant_id is always re-derived from the
        # resolved users row (deps.get_principal), so an explicit-tenant login
        # binds the SAME tenant context non-tenant logins derive from — no
        # session machinery change is possible or needed here.
        tenant_id: str | None = None
        # Slugs are stored lowercase (0001 app.tenants.slug; seed "sdc-vitb"),
        # so normalize the raw input once: strip whitespace and lowercase for
        # the LOOKUP only (the max-length validation stays on the RAW input
        # per the LoginIn model). A value that is empty or all whitespace after
        # the strip is treated as omitted (tenant-less login path), the same
        # normalization "" now receives from the model (F-025).
        tenant_slug = (body.tenant or "").strip().lower() or None
        if tenant_slug is not None:
            tenant_row = s.execute(
                text("SELECT id FROM app.tenants WHERE slug = :slug"),
                {"slug": tenant_slug},
            ).first()
            if tenant_row is None:
                # Keep unknown-slug failures on the same Argon2 path as a wrong password.
                security.verify_password(body.password, None)
                raise ApiError("AUTH_INVALID_CREDENTIALS")
            tenant_id = str(tenant_row[0])
        if tenant_id is not None:
            # Review round 2 (M3): the hot-path lookup is LOCK-FREE. The old
            # FOR UPDATE serialized every concurrent login of the same account
            # and held the row lock through Argon2 verification (a slow hash)
            # for no correctness the normal path needs: password verification
            # is read-only, and a concurrent password reset only makes a token
            # minted here fail-open invalid one request later. The first-claim
            # write below is the one section that needs row serialization, and
            # it takes its own lock there.
            user = (
                s.execute(
                    text(
                        "SELECT id, tenant_id, email, name, role, password_hash, token_version "
                        "FROM app.users WHERE lower(email) = :e AND tenant_id = CAST(:t AS uuid)"
                    ),
                    {"e": body.email.lower(), "t": tenant_id},
                )
                .mappings()
                .first()
            )
        else:
            # AEB §5.1 count-probe: since 0031 the same lower(email) may legally
            # exist in several tenants (ix_app_users_email is dropped for
            # ix_app_users_tenant_email). A tenant-less login must fail closed
            # when the email matches more than one account — never pick an
            # arbitrary row (AEB §7: that would be a cross-tenant account
            # takeover). The generic error never reveals which tenants hold the
            # email; the login page ships an optional organization field
            # (AEB §5.5) a user can fill to disambiguate on the next attempt.
            #
            # Review round 3 (M2): ONE statement, LIMIT 2. The previous
            # count-then-fetch pair was two separate snapshots under READ
            # COMMITTED: a second tenant could register the same email after
            # the COUNT and before the FETCH, so the fetch could see two rows
            # where the count saw one — and .first() would then authenticate an
            # arbitrary matching account. A single statement reads one
            # snapshot, so "at most one" is decided atomically: two rows ->
            # reject; exactly one -> authenticate it. Lock-free (served by
            # 0032's ix_app_users_lower_email; the old FOR UPDATE held the row
            # through Argon2 for no normal-path benefit — the first-claim
            # write below takes its own lock when it must actually write).
            candidates = (
                s.execute(
                    text(
                        "SELECT id, tenant_id, email, name, role, password_hash, token_version "
                        "FROM app.users WHERE lower(email) = :e LIMIT 2"
                    ),
                    {"e": body.email.lower()},
                )
                .mappings()
                .all()
            )
            if len(candidates) > 1:
                # Ambiguous email: same dummy-Argon2 path and same generic error
                # as a wrong password (non-enumerating), with no row locks held.
                security.verify_password(body.password, None)
                raise ApiError("AUTH_INVALID_CREDENTIALS")
            user = candidates[0] if candidates else None
        # Participant first-claim is allowed only for an account that is already
        # attached to a team. Staff credentials are always assigned by an admin.
        # (REM-004's stricter no-self-service-claim proposal was superseded by
        # this owner-chosen policy, PR 59/60 lineage on main.)
        if user is None:
            # Keep unknown-email failures on the same Argon2 path as a wrong password.
            security.verify_password(body.password, None)
            raise ApiError("AUTH_INVALID_CREDENTIALS")
        if user["role"] == "participant":
            # F-026: the first-claim gate asks for a team membership in the
            # user's OWN tenant, not merely any membership row. Fail-safe either
            # way (no API path creates cross-tenant memberships, and every
            # downstream query is tenant-scoped), but the check now stays
            # vocabulary-consistent with the tenant-scoped identity model.
            membership = s.execute(
                text(
                    "SELECT 1 FROM app.team_members tm "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "WHERE tm.user_id = CAST(:uid AS uuid) AND e.tenant_id = CAST(:tenant AS uuid) LIMIT 1"
                ),
                {"uid": str(user["id"]), "tenant": str(user["tenant_id"])},
            ).first()
            if membership is None:
                security.verify_password(body.password, user["password_hash"])
                raise ApiError("AUTH_INVALID_CREDENTIALS")
        # Owner-chosen first-password policy (PR 59/60 lineage on main): a
        # passwordless PARTICIPANT who is already attached to a team may claim
        # their initial password at first sign-in. Mailbox ownership is
        # deliberately not verified for this event. Passwordless STAFF always
        # gets the generic 401 (no account-state leak). REM-004 proposed removing
        # the claim entirely (admin-mediated reset only); the owner kept the
        # restricted claim instead, so that decision is recorded here.
        # PR-71 review finding 4: the claim is a PARTICIPANT-portal facility — a
        # passwordless participant at the STAFF portal is a wrong-portal sign-in
        # that has proven nothing, so it joins the dummy-Argon2 generic 401
        # (never AUTH_WRONG_PORTAL, which would leak that the email exists).
        if not user["password_hash"]:
            if user["role"] != "participant" or user["role"] not in roles_served:
                security.verify_password(body.password, None)
                raise ApiError("AUTH_INVALID_CREDENTIALS")
            # Review round 2 (M3): the claim write is the one login section
            # that genuinely needs row serialization - two concurrent
            # first-claims on the same passwordless account must not each set
            # their own password. The hot path above is lock-free, so the
            # lock is taken HERE, immediately before the write, and the
            # claim is re-decided under it: the claim winner is whoever takes
            # the row lock first; a loser re-reads the winner's hash and
            # verifies against it below instead of overwriting it (exactly
            # the serial semantics the old hot-path FOR UPDATE provided,
            # without holding any lock through Argon2 on the normal path).
            locked_hash = s.execute(
                text("SELECT password_hash FROM app.users WHERE id = CAST(:uid AS uuid) FOR UPDATE"),
                {"uid": str(user["id"])},
            ).scalar_one()
            if locked_hash:
                if not security.verify_password(body.password, locked_hash):
                    raise ApiError("AUTH_INVALID_CREDENTIALS")
                user = {**user, "password_hash": locked_hash}
            else:
                pw_hash = security.hash_password(body.password)
                s.execute(
                    text("UPDATE app.users SET password_hash = :pw WHERE id = CAST(:uid AS uuid)"),
                    {"pw": pw_hash, "uid": str(user["id"])},
                )
                audit_write(
                    s,
                    actor_id=str(user["id"]),
                    actor_role=user["role"],
                    action="auth.first_password_claimed",
                    entity_type="user",
                    entity_id=str(user["id"]),
                    request_id=request.state.request_id,
                    details={"email": user["email"]},
                )
                user = {**user, "password_hash": pw_hash}
        elif not security.verify_password(body.password, user["password_hash"]):
            raise ApiError("AUTH_INVALID_CREDENTIALS")

        # PR-71 review finding 4 (P2): the portal gate. The credential is now
        # VERIFIED (or legitimately claimed on the participant portal), and the
        # account's role is not served by this portal. Answer with 403
        # AUTH_WRONG_PORTAL instead of a session: the caller just proved
        # password ownership, so telling them WHICH portal owns the account
        # leaks nothing they could not learn by signing in there, and the
        # dedicated code lets the frontend render a portal handoff (the target
        # URL from details.portal_url) rather than a generic failure. 403 rather
        # than 401 because this is an authorization-of-origin decision, not a
        # credential failure. Placement is load-bearing for anti-enumeration:
        # the gate must sit AFTER password verification (a wrong password on a
        # staff email at the public portal still answers the generic
        # AUTH_INVALID_CREDENTIALS above) and BEFORE any password state change,
        # session creation or audit row — a wrong-portal sign-in leaves no
        # footprint. No audit entry is written for the handoff: a misdirected
        # but valid sign-in is a client-navigation problem, not a security
        # event, and the successful login at the correct portal is audited
        # there.
        if user["role"] not in roles_served:
            if portal == security.PORTAL_PARTICIPANT:
                raise ApiError(
                    "AUTH_WRONG_PORTAL",
                    message="Staff accounts sign in at the staff portal.",
                    details={"portal": security.PORTAL_STAFF, "portal_url": settings.staff_portal_url or None},
                )
            raise ApiError(
                "AUTH_WRONG_PORTAL",
                message="Participant accounts sign in at the participant portal.",
                details={
                    "portal": security.PORTAL_PARTICIPANT,
                    "portal_url": settings.participant_portal_url or None,
                },
            )

        # Concurrent session limit (AUTH-10), hardened with reclaim + eviction:
        # 1) Reclaim zombie sessions: a session whose refresh tokens are all
        #    expired/revoked can never refresh again, so it must not hold a
        #    slot forever (this was a permanent lockout path).
        # 2) If live sessions are still at the cap, evict the oldest live
        #    session (revoked, token family revoked, audited) so a new sign-in
        #    always succeeds. The cap bounds live sessions; it must never lock
        #    a legitimate user out of their own account.
        # The user-row lock serializes concurrent logins for one user so two
        # racing sign-ins cannot exceed the cap.
        s.execute(text("SELECT id FROM app.users WHERE id = CAST(:u AS uuid) FOR UPDATE"), {"u": str(user["id"])})
        s.execute(
            text(
                "UPDATE app.sessions SET revoked_at = now() "
                "WHERE user_id = CAST(:u AS uuid) AND revoked_at IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM app.refresh_tokens rt "
                "  WHERE rt.session_id = app.sessions.id AND rt.status = 'active' AND rt.expires_at > now())"
            ),
            {"u": str(user["id"])},
        )
        live = (
            s.execute(
                text(
                    "SELECT id FROM app.sessions WHERE user_id = CAST(:u AS uuid) AND revoked_at IS NULL ORDER BY created_at ASC"
                ),
                {"u": str(user["id"])},
            )
            .scalars()
            .all()
        )
        while len(live) >= settings.max_sessions_per_user:
            victim = str(live.pop(0))
            s.execute(text("UPDATE app.sessions SET revoked_at = now() WHERE id = CAST(:sid AS uuid)"), {"sid": victim})
            s.execute(
                text("UPDATE app.refresh_tokens SET status='revoked' WHERE session_id = CAST(:sid AS uuid)"),
                {"sid": victim},
            )
            audit_write(
                s,
                actor_id=str(user["id"]),
                actor_role=user["role"],
                action="auth.session_evicted",
                entity_type="session",
                entity_id=victim,
                request_id=request.state.request_id,
            )

        session_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.sessions (id, user_id, ip_hash, user_agent) VALUES "
                "(CAST(:id AS uuid), CAST(:u AS uuid), :ip, :ua)"
            ),
            {
                "id": session_id,
                "u": str(user["id"]),
                "ip": security.ip_hash(ip),
                "ua": request.headers.get("user-agent", "")[:300],
            },
        )
        token, exp = security.create_access_token(
            user_id=str(user["id"]),
            session_id=session_id,
            role=user["role"],
            token_version=int(user["token_version"]),
            # Explicit portal (defense in depth): the token is minted on THIS
            # portal's key chain and audience; create_access_token refuses a
            # portal that disagrees with the role, so a gate regression here
            # cannot silently mint cross-portal tokens.
            portal=portal,
        )
        # initial refresh token in the family
        raw_refresh = security.new_refresh_token()
        s.execute(
            text(
                "INSERT INTO app.refresh_tokens (id, session_id, user_id, token_hash, status, expires_at) "
                "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), CAST(:u AS uuid), :th, 'active', :exp)"
            ),
            {
                "id": str(uuid7()),
                "sid": session_id,
                "u": str(user["id"]),
                "th": security.token_hash(raw_refresh),
                "exp": datetime.now(UTC) + timedelta(seconds=settings.refresh_token_ttl_s),
            },
        )
        audit_write(
            s,
            actor_id=str(user["id"]),
            actor_role=user["role"],
            action="auth.login",
            entity_type="user",
            entity_id=str(user["id"]),
            request_id=request.state.request_id,
        )
    _set_refresh_cookie(response, raw_refresh, portal)
    return {
        "access_token": token,
        "expires_at": exp.isoformat(),
        "server_time": datetime.now(UTC).isoformat(),
        "user": {
            "id": str(user["id"]),
            "email": user["email"],
            "name": user["name"],
            "role": user["role"],
        },
    }


class RegisterIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=2, max_length=160)
    role: str = Field(default="reviewer", pattern="^(reviewer|organizer|admin)$")
    password: str = Field(min_length=12, max_length=200)


# PR final R3 (reviewer 2 F-2): staff registration is admin-only
# (require_admin + step_up) — a privileged account-creation route must not
# ride the shared auth router onto the PUBLIC participant app. It now lives
# on this staff-only router, mounted exclusively by app.staff_app; the
# participant surface keeps the shared login/logout/refresh/step-up families
# (also mounted staff-side so staff log in on their own origin). The exact
# route tuple is pinned forbidden on the participant app by
# config.FORBIDDEN_PARTICIPANT_ROUTES.
staff_router = APIRouter(tags=["auth"])


@staff_router.post("/auth/register", status_code=201)
def register(
    body: RegisterIn,
    request: Request,
    p: Principal = Depends(require_admin),
    _step_up: Principal = Depends(step_up_verified),
):
    """Admin-only staff registration with an admin-assigned initial password."""
    rate_limit(f"register:{request.client.host if request.client else ''}", limit=10, window_s=60)
    try:
        with app_session() as s:
            # REM-001: the staff account joins the CALLER's tenant (server-derived
            # from the authenticated principal), never a global first-tenant lookup.
            tenant_id = require_tenant(s, p.tenant_id)
            user_id = str(uuid7())
            s.execute(
                text(
                    "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash, registration_id) "
                    "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), :email, :name, :role, :pw, :reg)"
                ),
                {
                    "id": user_id,
                    "t": tenant_id,
                    "email": body.email.lower(),
                    "name": body.name,
                    "role": body.role,
                    "pw": security.hash_password(body.password),
                    "reg": str(uuid7())[:8],
                },
            )
            audit_write(
                s,
                actor_id=p.id,
                actor_role=p.role,
                action="auth.registered",
                entity_type="user",
                entity_id=user_id,
                request_id=request.state.request_id,
                details={"email": body.email.lower(), "role": body.role, "password_setup_required": False},
            )
    except IntegrityError:
        # 0031: the violating unique on app.users is now ix_app_users_tenant_email
        # (duplicate email WITHIN the caller's tenant) — the same pre-existing
        # generic mapping serves the new violation unchanged (422, "This email is
        # already registered."). Cross-tenant duplicates are intentionally
        # permitted by the tenant-scoped index (Q1 default) and therefore no
        # longer surface here at all.
        raise ApiError("VALIDATION_ERROR", details={"email": "This email is already registered."}) from None
    return {
        "ok": True,
        "email": body.email.lower(),
        "role": body.role,
        "message": "Staff account registered with an administrator-assigned password.",
        "password_setup_required": False,
    }


@router.post("/auth/refresh")
def refresh(request: Request, response: Response):
    # PR-71 review findings 4/7: this handler runs on BOTH portals; resolve
    # which one is serving the request so the cookie name, the successor key
    # chain and the role gate all stay inside one portal.
    portal = _request_portal(request)
    check_csrf(request)
    # F-A-12: refresh is unauthenticated but mutates token state, so bound it
    # per client IP to blunt brute-force/replay probing.
    rate_limit(f"refresh:{request.client.host if request.client else ''}", limit=30, window_s=60)
    raw = request.cookies.get(_refresh_cookie_name(portal))
    if not raw:
        raise ApiError("AUTH_SESSION_REVOKED")
    # REM-078 / F-SEC-04: the refresh token must resolve to its OWN (user,
    # session) pair. Rows in app.refresh_tokens carry both user_id and
    # session_id; matching on the token hash alone would let a token replayed
    # against a foreign session rotate that session's family. Any mismatch
    # between the token row's user_id and the session's owner is treated as a
    # reuse attack: 401 plus family revocation.
    th = security.token_hash(raw)
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT rt.id, rt.session_id, rt.user_id, rt.status AS rt_status, rt.expires_at, rt.successor_encrypted, "
                    "rt.rotated_at, u.role, u.token_version "
                    "FROM app.refresh_tokens rt JOIN app.users u ON u.id = rt.user_id WHERE rt.token_hash = :th "
                    "FOR UPDATE OF rt"
                ),
                {"th": th},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ApiError("AUTH_SESSION_REVOKED")
        # PR-71 review finding 4: portal membership. A cookie whose user's role
        # is not served by THIS portal is a misdirected cookie (e.g. a
        # participant refresh cookie planted under the staff cookie name on the
        # admin origin), NOT a reuse attack: refuse with AUTH_SESSION_REVOKED
        # WITHOUT revoking the family, so the legitimate owner's next refresh
        # on the correct portal still succeeds. This check runs BEFORE the
        # REM-078 owner-mismatch revocation for the same reason: cross-portal
        # presentations must leave no footprint. A genuinely tampered token
        # presented on the portal that serves its user still goes through the
        # full reuse machinery below.
        if row["role"] not in security.roles_for_portal(portal):
            raise ApiError("AUTH_SESSION_REVOKED")
        # REM-078: the token row's session must exist AND belong to the same
        # user as the token itself. A refresh token presented against a session
        # whose owner differs (rows never satisfy this in practice via FKs,
        # but a tampered/cross-linked token must) revokes the chain and 401s.
        owner = s.execute(
            text("SELECT user_id FROM app.sessions WHERE id = CAST(:sid AS uuid)"),
            {"sid": str(row["session_id"])},
        ).first()
        if owner is None or str(owner[0]) != str(row["user_id"]):
            s.execute(
                text(
                    "UPDATE app.refresh_tokens SET status='revoked' "
                    "WHERE session_id = CAST(:sid AS uuid) AND user_id = CAST(:u AS uuid)"
                ),
                {"sid": str(row["session_id"]), "u": str(row["user_id"])},
            )
            # F-A-12: reuse-revocation is a security event and must be audited.
            audit_write(
                s,
                actor_id=str(row["user_id"]),
                actor_role="system",
                action="auth.refresh_reuse_revoked",
                entity_type="session",
                entity_id=str(row["session_id"]),
                request_id=request.state.request_id,
                details={"reason": "session-owner-mismatch"},
                event_scope="global",
            )
            s.commit()  # persist the revocation before surfacing the failure
            raise ApiError("AUTH_SESSION_REVOKED")
        now = datetime.now(UTC)
        if row["rt_status"] == "revoked" or row["expires_at"] < now:
            raise ApiError("AUTH_SESSION_REVOKED")
        if row["rt_status"] == "rotated":
            # AUTH-4 reuse handling: within grace return the same successor; outside revoke family
            rotated_at = row["rotated_at"]
            in_grace = rotated_at is not None and (now - rotated_at).total_seconds() <= settings.refresh_reuse_grace_s
            if in_grace and row["successor_encrypted"]:
                # Portal-scoped decryption (PR-71 review F2): only this
                # portal's key-chain candidates are tried, so a successor blob
                # minted by the other portal never decrypts here.
                successor = security.decrypt_successor(row["successor_encrypted"], portal=portal)
                if successor:
                    with app_session() as s2:
                        urow = (
                            s2.execute(
                                text("SELECT id, role, token_version FROM app.users WHERE id = CAST(:u AS uuid)"),
                                {"u": str(row["user_id"])},
                            )
                            .mappings()
                            .first()
                        )
                    # F-A-11: the grace path must apply the same user gate as the
                    # normal rotation below; a deleted/absent user is a revoked
                    # session, never a 500 from dereferencing a missing row.
                    if urow is None:
                        s.commit()
                        raise ApiError("AUTH_SESSION_REVOKED")
                    token, exp = security.create_access_token(
                        user_id=str(row["user_id"]),
                        session_id=str(row["session_id"]),
                        role=urow["role"],
                        token_version=int(urow["token_version"]),
                        # Explicit portal: mint on THIS portal's chain/audience.
                        portal=portal,
                    )
                    _set_refresh_cookie(response, successor, portal)
                    return {"access_token": token, "expires_at": exp.isoformat(), "server_time": now.isoformat()}
            # reuse outside the grace window: revoke the family (REM-078: scoped
            # to the token row's own (session, user) pair)
            s.execute(
                text(
                    "UPDATE app.refresh_tokens SET status='revoked' "
                    "WHERE session_id = CAST(:sid AS uuid) AND user_id = CAST(:u AS uuid)"
                ),
                {"sid": str(row["session_id"]), "u": str(row["user_id"])},
            )
            s.execute(
                text("UPDATE app.sessions SET revoked_at = :now WHERE id = CAST(:sid AS uuid)"),
                {"now": now, "sid": str(row["session_id"])},
            )
            # F-A-12: reuse outside the grace window is a security event.
            audit_write(
                s,
                actor_id=str(row["user_id"]),
                actor_role="system",
                action="auth.refresh_reuse_revoked",
                entity_type="session",
                entity_id=str(row["session_id"]),
                request_id=request.state.request_id,
                details={"reason": "reuse-outside-grace"},
                event_scope="global",
            )
            # app_session() rolls back when an exception escapes its context.
            # Commit the security response before raising so replay revocation persists.
            s.commit()
            raise ApiError("AUTH_SESSION_REVOKED")

        # normal rotation
        urow = (
            s.execute(
                text("SELECT id, role, token_version FROM app.users WHERE id = CAST(:u AS uuid)"),
                {"u": str(row["user_id"])},
            )
            .mappings()
            .first()
        )
        if urow is None:
            raise ApiError("AUTH_SESSION_REVOKED")
        new_raw = security.new_refresh_token()
        new_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.refresh_tokens (id, session_id, user_id, token_hash, status, replaces_id, expires_at) "
                "VALUES (CAST(:id AS uuid), CAST(:sid AS uuid), CAST(:u AS uuid), :th, 'active', CAST(:repl AS uuid), :exp)"
            ),
            {
                "id": new_id,
                "sid": str(row["session_id"]),
                "u": str(row["user_id"]),
                "th": security.token_hash(new_raw),
                "repl": str(row["id"]),
                "exp": now + timedelta(seconds=settings.refresh_token_ttl_s),
            },
        )
        s.execute(
            text(
                "UPDATE app.refresh_tokens SET status='rotated', rotated_at=:now, successor_encrypted=:enc WHERE id = CAST(:id AS uuid)"
            ),
            # Portal-scoped encryption (PR-71 review F2): the successor is
            # sealed on THIS portal's key chain, so the grace-window replay on
            # the other portal can never hand the raw token across the boundary.
            {"now": now, "enc": security.encrypt_successor(new_raw, portal=portal), "id": str(row["id"])},
        )
        s.execute(
            text("UPDATE app.sessions SET last_seen_at = :now WHERE id = CAST(:sid AS uuid)"),
            {"now": now, "sid": str(row["session_id"])},
        )
        token, exp = security.create_access_token(
            user_id=str(row["user_id"]),
            session_id=str(row["session_id"]),
            role=urow["role"],
            token_version=int(urow["token_version"]),
            # Explicit portal: mint on THIS portal's chain/audience.
            portal=portal,
        )
    _set_refresh_cookie(response, new_raw, portal)
    return {"access_token": token, "expires_at": exp.isoformat(), "server_time": now.isoformat()}


@router.post("/auth/logout")
def logout(request: Request, p: Principal = Depends(get_principal), response: Response = None):
    # The session revocation below is user-scoped; the cookie that gets
    # cleared is the PORTAL's own (PR-71 review finding 7), so a staff logout
    # on the admin origin never touches the participant refresh cookie and
    # vice versa.
    portal = _request_portal(request)
    with app_session() as s:
        # REM-078: revocation is scoped to the caller's OWN (session, user)
        # pair; session_id comes from the signed access token, and the user_id
        # predicate guarantees a cross-linked row can never be revoked by it.
        s.execute(
            text(
                "UPDATE app.refresh_tokens SET status='revoked' "
                "WHERE session_id = CAST(:sid AS uuid) AND user_id = CAST(:u AS uuid)"
            ),
            {"sid": p.session_id, "u": p.id},
        )
        s.execute(
            text("UPDATE app.sessions SET revoked_at = now() WHERE id = CAST(:sid AS uuid)"), {"sid": p.session_id}
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="auth.logout",
            entity_type="user",
            entity_id=p.id,
            request_id=request.state.request_id,
        )
    resp = JSONResponse({"ok": True})
    _clear_refresh_cookie(resp, portal)
    return resp


# No activation route is registered for this event. Admin registration plus first sign-in handles onboarding.


class StepUpIn(BaseModel):
    password: str


@router.post("/auth/step-up")
def step_up(body: StepUpIn, request: Request, p: Principal = Depends(get_principal)):
    # REM-003 (v1 limitation, deferred by design to ADR-008): step-up here is
    # ONLY a re-entered password check.  Password re-entry is NOT a second
    # factor: an attacker who has the password (phished/reused) satisfies
    # step-up just as easily as login.  The production path is a fresh
    # WebAuthn assertion or TOTP challenge with anti-replay, recorded with the
    # factor id and proof timestamp on the session, behind a separate admin
    # origin fronted by Cloudflare Access.  None of that exists in v1; this
    # comment marks the residual risk.  Do NOT relax the 5-minute step-up
    # window or treat password re-entry as MFA in any new code.
    with app_session() as s:
        urow = (
            s.execute(text("SELECT password_hash FROM app.users WHERE id = CAST(:u AS uuid)"), {"u": p.id})
            .mappings()
            .first()
        )
        if not urow or not security.verify_password(body.password, urow["password_hash"]):
            rate_limit(f"stepup:{p.id}", limit=5, window_s=300)
            raise ApiError("AUTH_INVALID_CREDENTIALS")
        s.execute(
            text("UPDATE app.sessions SET step_up_at = now() WHERE id = CAST(:sid AS uuid)"), {"sid": p.session_id}
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="auth.step_up",
            entity_type="user",
            entity_id=p.id,
            request_id=request.state.request_id,
        )
    # REM-003: the step-up grant is SESSION-BOUND and short-lived: step_up_at is
    # written to this session row only, and every step-up-gated route re-verifies
    # freshness server-side (deps.step_up_verified, <= STEP_UP_WINDOW_S). The
    # expiry is also surfaced to the client; the server-side session row remains
    # the single source of truth.
    expires_at = datetime.now(UTC) + timedelta(seconds=STEP_UP_WINDOW_S)
    return {
        "ok": True,
        "valid_until": expires_at.isoformat(),
        "step_up_expires_at": expires_at.isoformat(),
    }


# Self-service password-reset routes are disabled; only admin password reset is supported.


@router.get("/me")
def me(p: Principal = Depends(get_principal)):
    # REM-001: every selector that resolves the caller's active event/team/rules
    # MUST be scoped to ``p.tenant_id`` so a participant in tenant A can never
    # be shown tenant B's event, team or rules version.  ``tenant_id`` is
    # server-derived identity (Principal.tenant_id), never a request parameter.
    with app_session() as s:
        team = (
            s.execute(
                text(
                    "SELECT t.id, t.name, t.join_code, e.id AS event_id, e.slug, e.status AS event_status "
                    "FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "LEFT JOIN app.participant_event_selections sel ON sel.user_id = tm.user_id "
                    "WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) "
                    # DECISIONS.md D-2/Q3 RESOLVED (review round 3, M3): the
                    # caller's EXPLICIT active-event selection
                    # (app.participant_event_selections, set only through the validated
                    # POST /v1/me/events/{id}/activate route) takes
                    # precedence; the recorded deterministic fallback (live
                    # first, then newest) applies when no selection exists.
                    # A NULL selection keeps the fallback ordering
                    # byte-for-byte.
                    "ORDER BY (t.event_id = sel.event_id) DESC NULLS LAST, (e.status = 'live') DESC, "
                    "e.created_at DESC, t.event_id, tm.team_id "
                    "LIMIT 1"
                ),
                {"u": p.id, "tid": p.tenant_id},
            )
            .mappings()
            .first()
        )
        # The active rules version is resolved WITHIN the caller's tenant so two
        # concurrent active events in different tenants return their own rules.
        current_rules = s.execute(
            text(
                "SELECT rules_version FROM app.events "
                "WHERE tenant_id = CAST(:tid AS uuid) "
                "AND status IN ('ready','live','closed','finalized') "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"tid": p.tenant_id},
        ).first()
        accepted = None
        if current_rules is not None:
            accepted = s.execute(
                text("SELECT 1 FROM app.acceptances WHERE user_id = CAST(:u AS uuid) AND rules_version = :v"),
                {"u": p.id, "v": int(current_rules[0])},
            ).first()
    out = {
        "id": p.id,
        "email": p.email,
        "name": p.name,
        "role": p.role,
        "tenant_id": p.tenant_id,
        "team": dict(team) if team else None,
        "rules_accepted": bool(accepted),
        "rules_version": int(current_rules[0]) if current_rules else None,
    }
    return out


@router.get("/me/sessions")
def my_sessions(p: Principal = Depends(get_principal)):
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT id, created_at, last_seen_at, user_agent, revoked_at FROM app.sessions "
                    "WHERE user_id = CAST(:u AS uuid) AND revoked_at IS NULL ORDER BY last_seen_at DESC"
                ),
                {"u": p.id},
            )
            .mappings()
            .all()
        )
    return [
        {
            "id": str(r["id"]),
            "created_at": r["created_at"].isoformat(),
            "last_seen_at": r["last_seen_at"].isoformat(),
            "device": (r["user_agent"] or "")[:80],
        }
        for r in rows
    ]


@router.get("/me/events")
def list_my_events(p: Principal = Depends(get_principal)):
    """DB-4 Q3 resolution (review round 3, M3): the caller's event memberships.

    Returns every event the caller holds a team membership in (scoped to the
    caller's tenant), each with its status and whether it is the caller's
    explicit active-event selection. The response is the data a participant
    needs to see "you are in two events" and choose between them via the
    activate route — the surface the recorded D-2 interim never had.
    """
    require_role("participant")(p)
    rate_limit(f"me-events:{p.id}", limit=30, window_s=60)
    with app_session() as s:
        rows = (
            s.execute(
                text(
                    "SELECT t.event_id, e.name, e.slug, e.status, tm.team_id, t.name AS team_name, "
                    "(sel.event_id = t.event_id) AS is_active "
                    "FROM app.team_members tm "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "LEFT JOIN app.participant_event_selections sel ON sel.user_id = tm.user_id "
                    "WHERE tm.user_id = CAST(:u AS uuid) AND e.tenant_id = CAST(:tid AS uuid) "
                    "ORDER BY (e.status = 'live') DESC, e.created_at DESC, t.event_id, tm.team_id"
                ),
                {"u": p.id, "tid": p.tenant_id},
            )
            .mappings()
            .all()
        )
    return [
        {
            "event_id": str(r["event_id"]),
            "name": r["name"],
            "slug": r["slug"],
            "status": r["status"],
            "team_id": str(r["team_id"]),
            "team_name": r["team_name"],
            "is_active": bool(r["is_active"]),
        }
        for r in rows
    ]


@router.post("/me/events/{event_id}/activate")
def activate_my_event(event_id: str, request: Request, p: Principal = Depends(get_principal)):
    """DB-4 Q3 resolution: explicitly select which event the API serves for
    this multi-event account. Server-side validation only: the event must be
    in the caller's tenant AND the caller must hold a team membership in it —
    the selection is never taken on the client's word for either."""
    require_role("participant")(p)
    rate_limit(f"me-events:{p.id}", limit=30, window_s=60)
    with app_session() as s:
        # membership + tenant validation in one row: the caller's own team in
        # the requested event inside the caller's tenant (never a request
        # parameter beyond the validated path id).
        member = (
            s.execute(
                text(
                    "SELECT tm.team_id, t.event_id, e.tenant_id "
                    "FROM app.team_members tm JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "WHERE tm.user_id = CAST(:u AS uuid) AND t.event_id = CAST(:e AS uuid) "
                    "AND e.tenant_id = CAST(:tid AS uuid)"
                ),
                {"u": p.id, "e": event_id, "tid": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if member is None:
            raise ApiError(
                "AUTH_FORBIDDEN",
                message="You are not a member of that event in your organization.",
            )
        s.execute(
            text(
                "INSERT INTO app.participant_event_selections (user_id, event_id) "
                "VALUES (CAST(:u AS uuid), CAST(:e AS uuid)) "
                "ON CONFLICT (user_id) DO UPDATE SET event_id = CAST(:e AS uuid), selected_at = now()"
            ),
            {"e": event_id, "u": p.id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="me.active_event_selected",
            entity_type="event",
            entity_id=event_id,
            request_id=request.state.request_id,
            details={"team_id": str(member["team_id"])},
            event_scope=f"event:{event_id}",
        )
    return {"ok": True, "event_id": event_id, "team_id": str(member["team_id"])}


@router.post("/me/events/active/clear")
def clear_my_active_event(request: Request, p: Principal = Depends(get_principal)):
    """Return to the deterministic fallback (live event first, then newest)
    by clearing the explicit selection. Idempotent: clearing with no
    selection set is a no-op success."""
    require_role("participant")(p)
    rate_limit(f"me-events:{p.id}", limit=30, window_s=60)
    with app_session() as s:
        s.execute(
            text("DELETE FROM app.participant_event_selections WHERE user_id = CAST(:u AS uuid)"),
            {"u": p.id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="me.active_event_cleared",
            entity_type="user",
            entity_id=p.id,
            request_id=request.state.request_id,
        )
    return {"ok": True}


@router.delete("/me/sessions/{session_id}")
def revoke_session(session_id: str, request: Request, p: Principal = Depends(get_principal)):
    # REM-078: the previous implementation filtered the app.sessions UPDATE by
    # both session_id AND user_id (so a foreign session row was never updated),
    # but the follow-on refresh_tokens UPDATE filtered ONLY by session_id.  An
    # attacker who obtained another user's session UUID could therefore revoke
    # that user's whole refresh-token family even though no session row was
    # touched (cross-user logout / IDOR).  We now verify ownership FIRST
    # (SELECT user_id from app.sessions WHERE id = :sid) and refuse with the
    # same non-enumerating NOT_FOUND before touching refresh_tokens.  The
    # refresh_tokens UPDATE is also scoped to a session we have proven we own.
    with app_session() as s:
        owner = s.execute(
            text("SELECT user_id FROM app.sessions WHERE id = CAST(:sid AS uuid)"),
            {"sid": session_id},
        ).first()
        if owner is None or str(owner[0]) != p.id:
            # Non-enumerating: a foreign or missing session id looks identical
            # to the caller, so session existence is not leaked.
            raise ApiError("NOT_FOUND")
        # Re-revoking an already-revoked session is a no-op that must NOT
        # overwrite the original revoked_at (the forensic timestamp of when
        # the session actually died): the WHERE ... AND revoked_at IS NULL
        # guard makes the second attempt fail the rowcount check and return
        # the same non-enumerating 404 as a foreign/missing session id. The
        # refresh-token family was already revoked with the first call.
        result = s.execute(
            text(
                "UPDATE app.sessions SET revoked_at = now() "
                "WHERE id = CAST(:sid AS uuid) AND user_id = CAST(:u AS uuid) AND revoked_at IS NULL"
            ),
            {"sid": session_id, "u": p.id},
        )
        if result.rowcount == 0:
            raise ApiError("NOT_FOUND")
        s.execute(
            text(
                "UPDATE app.refresh_tokens SET status='revoked' WHERE session_id = CAST(:sid AS uuid) "
                "AND user_id = CAST(:u AS uuid)"
            ),
            {"sid": session_id, "u": p.id},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="auth.session_revoked",
            entity_type="session",
            entity_id=session_id,
            request_id=request.state.request_id,
        )
    return {"ok": True}


class AcceptIn(BaseModel):
    version: int | None = None


@router.post("/me/acceptances")
def accept_rules(body: AcceptIn, request: Request, p: Principal = Depends(get_principal)):
    with app_session() as s:
        # REM-001: resolve the active event WITHIN the caller's tenant so a
        # participant accepts their own tenant's rules version, never another
        # tenant's.  ``p.tenant_id`` is server-derived identity.
        ev = (
            s.execute(
                text(
                    "SELECT id, rules_version FROM app.events "
                    "WHERE tenant_id = CAST(:tid AS uuid) "
                    "AND status IN ('ready','live','closed','finalized') "
                    "ORDER BY created_at DESC LIMIT 1 FOR UPDATE"
                ),
                {"tid": p.tenant_id},
            )
            .mappings()
            .first()
        )
        if ev is None:
            raise ApiError("NOT_FOUND", message="No published event found.")
        version = int(ev["rules_version"])
        if body.version is not None and int(body.version) != version:
            raise ApiError("VALIDATION_ERROR", details={"version": "Must match the current rules version."})
        s.execute(
            text(
                "INSERT INTO app.acceptances (id, user_id, rules_version, ip_hash) VALUES "
                "(CAST(:id AS uuid), CAST(:u AS uuid), :v, :ip) ON CONFLICT (user_id, rules_version) DO NOTHING"
            ),
            {
                "id": str(uuid7()),
                "u": p.id,
                "v": version,
                "ip": security.ip_hash(request.client.host if request.client else ""),
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="rules.accepted",
            entity_type="event",
            entity_id=str(ev["id"]),
            request_id=request.state.request_id,
            details={"version": version},
        )
    return {"ok": True, "rules_version": version}
