"""PR-71 review findings 4 (P2) and 7 (P3): the portal-aware login boundary.

The shared auth router (routers/auth.py) is mounted on BOTH the participant
app (public origin) and the staff app (admin origin). Before the gate, a
staff member could enter valid credentials on the PUBLIC participant portal,
get authenticated there and land on the public SPA with no handoff, and the
two portals shared one refresh-cookie name so a dot-prefixed cookie_domain
let them overwrite each other's refresh family. This module pins the fixed
boundary end to end on the portal-specific clients:

- a VALID staff credential at the participant login is refused with 403
  AUTH_WRONG_PORTAL (details.portal == "staff", details.portal_url from
  settings), and the mirror for a participant credential at the staff login;
- a WRONG password on a staff email at the participant portal stays the
  generic 401 AUTH_INVALID_CREDENTIALS (anti-enumeration: only proven
  credentials reveal the portal handoff);
- each portal sets its OWN refresh-cookie name (settings.refresh_cookie_name
  vs settings.staff_refresh_cookie_name);
- a refresh cookie presented to the OTHER portal is refused with
  AUTH_SESSION_REVOKED WITHOUT revoking the token family (a misdirected
  cookie is not a reuse attack; the legitimate owner keeps refreshing on the
  correct portal);
- the staff happy path still works end to end (login on the staff portal
  authorizes staff routes).

The composite ``client`` fixture is deliberately not used for the gate
assertions: its gateway dispatches shared routes to the participant app by
default and conftest.login() routes staff credentials to the staff app, so
the portal boundary is only observable on the portal-specific clients
(participant_app_client / staff_client) used here.
"""

from __future__ import annotations

import pathlib

import pytest
from app.config import settings
from app.db import app_session
from conftest import STAFF_PW
from sqlalchemy import text

# REM-002 gating: the portal-aware login gate this suite pins ships with the
# backend process split (slice 4), which also provides the portal-specific
# test clients (participant_app_client / staff_client in conftest.py) and the
# staff_refresh_cookie_name / *_portal_url settings. Skip the whole module on
# a pre-split tree; every test activates automatically once the split merges
# into main and this branch is updated with it.
_BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent
REM002_SPLIT_PRESENT = (_BACKEND_DIR / "app" / "participant_app.py").is_file() and (
    _BACKEND_DIR / "app" / "staff_app.py"
).is_file()

pytestmark = pytest.mark.skipif(
    not REM002_SPLIT_PRESENT,
    reason="requires the REM-002 portal apps and login gate (slice 4: app.participant_app/"
    "app.staff_app, the portal test clients, per-portal cookie names); activates when that "
    "slice merges into main and this branch is updated",
)

# check_csrf (NET-05): refresh requires an allowed Origin plus the client
# header; localhost:5173 is in the development CORS allow-list.
CSRF_HEADERS = {"Origin": "http://localhost:5173", "X-BHCTF-Client": "web"}


def _assert_error(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    return error


def _set_cookie_headers(response) -> list[str]:
    """Every Set-Cookie header of one response (httpx collapses duplicates)."""
    return response.headers.get_list("set-cookie")


def _refresh_rows_status(token_hash: str) -> list[str]:
    with app_session() as s:
        return (
            s.execute(
                text("SELECT status FROM app.refresh_tokens WHERE token_hash = :th"),
                {"th": token_hash},
            )
            .scalars()
            .all()
        )


def test_participant_portal_refuses_staff_credentials_with_the_handoff(participant_app_client, monkeypatch):
    monkeypatch.setattr(settings, "staff_portal_url", "https://staff.bughunt.example", raising=False)
    response = participant_app_client.post(
        "/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}
    )
    error = _assert_error(response, 403, "AUTH_WRONG_PORTAL")
    assert error["details"]["portal"] == "staff"
    assert error["details"]["portal_url"] == "https://staff.bughunt.example"
    # The handoff creates no session and sets no cookie on the public origin.
    assert _set_cookie_headers(response) == []
    with app_session() as s:
        sessions = s.execute(
            text("SELECT count(*) FROM app.sessions su JOIN app.users u ON u.id = su.user_id WHERE u.email = :e"),
            {"e": "organizer@example.com"},
        ).scalar_one()
    assert sessions == 0


def test_participant_portal_handoff_omits_the_url_when_unconfigured(participant_app_client, monkeypatch):
    # Dev default: no canonical staff origin is configured. The detail is an
    # explicit null, so the frontend renders the notice without a link
    # instead of guessing one.
    monkeypatch.setattr(settings, "staff_portal_url", "", raising=False)
    response = participant_app_client.post("/v1/auth/login", json={"email": "admin@example.com", "password": STAFF_PW})
    error = _assert_error(response, 403, "AUTH_WRONG_PORTAL")
    assert error["details"] == {"portal": "staff", "portal_url": None}


def test_staff_portal_refuses_participant_credentials_with_the_handoff(staff_client, monkeypatch):
    monkeypatch.setattr(settings, "participant_portal_url", "", raising=False)
    response = staff_client.post("/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW})
    error = _assert_error(response, 403, "AUTH_WRONG_PORTAL")
    assert error["details"]["portal"] == "participant"
    # Dev default: no canonical participant origin configured, so the handoff
    # detail is an explicit null rather than an empty string.
    assert error["details"] == {"portal": "participant", "portal_url": None}
    assert _set_cookie_headers(response) == []


def test_wrong_password_on_a_staff_email_stays_generic_on_the_participant_portal(participant_app_client):
    """Anti-enumeration: only a VERIFIED credential may reveal the portal.

    A wrong password on a staff email at the public origin must answer the
    same generic 401 as any unknown email, or the gate would turn the public
    portal into a staff-account oracle."""
    wrong = participant_app_client.post(
        "/v1/auth/login", json={"email": "organizer@example.com", "password": "Wrong-Password-123"}
    )
    unknown = participant_app_client.post(
        "/v1/auth/login", json={"email": "not-registered@example.com", "password": "Wrong-Password-123"}
    )
    assert wrong.status_code == 401, wrong.text
    assert unknown.status_code == 401, unknown.text
    assert wrong.json()["error"]["code"] == "AUTH_INVALID_CREDENTIALS"
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]
    assert wrong.json()["error"]["details"] == {}


def test_each_portal_login_sets_its_own_refresh_cookie_name(participant_app_client, staff_client):
    participant_login = participant_app_client.post(
        "/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW}
    )
    assert participant_login.status_code == 200, participant_login.text
    participant_cookies = _set_cookie_headers(participant_login)
    assert any(header.startswith(f"{settings.refresh_cookie_name}=") for header in participant_cookies), (
        participant_cookies
    )
    assert not any(header.startswith(f"{settings.staff_refresh_cookie_name}=") for header in participant_cookies)

    staff_login = staff_client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW})
    assert staff_login.status_code == 200, staff_login.text
    staff_cookies = _set_cookie_headers(staff_login)
    assert any(header.startswith(f"{settings.staff_refresh_cookie_name}=") for header in staff_cookies), staff_cookies
    assert not any(header.startswith(f"{settings.refresh_cookie_name}=") for header in staff_cookies)


def test_participant_refresh_cookie_is_refused_by_the_staff_app_without_revoking_the_family(
    staff_client, participant_app_client
):
    from app import security

    participant_login = participant_app_client.post(
        "/v1/auth/login", json={"email": "p1.team1@example.com", "password": STAFF_PW}
    )
    assert participant_login.status_code == 200, participant_login.text
    raw = participant_app_client.cookies.get(settings.refresh_cookie_name)
    assert raw
    token_hash = security.token_hash(raw)

    # A cookie collision / planted cookie under the STAFF cookie name on the
    # admin origin: the staff refresh reads its own cookie name, finds the
    # participant token and must refuse it WITHOUT touching the family.
    staff_client.cookies.set(settings.staff_refresh_cookie_name, raw)
    response = staff_client.post("/v1/auth/refresh", headers=CSRF_HEADERS)
    _assert_error(response, 401, "AUTH_SESSION_REVOKED")

    # The family survived: the row is still active and the legitimate owner
    # can still refresh on the participant portal.
    assert _refresh_rows_status(token_hash) == ["active"]
    participant_app_client.cookies.set(settings.refresh_cookie_name, raw)
    refreshed = participant_app_client.post("/v1/auth/refresh", headers=CSRF_HEADERS)
    assert refreshed.status_code == 200, refreshed.text


def test_staff_refresh_cookie_is_refused_by_the_participant_app_without_revoking_the_family(
    participant_app_client, staff_client
):
    from app import security

    staff_login = staff_client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW})
    assert staff_login.status_code == 200, staff_login.text
    raw = staff_client.cookies.get(settings.staff_refresh_cookie_name)
    assert raw
    token_hash = security.token_hash(raw)

    participant_app_client.cookies.set(settings.refresh_cookie_name, raw)
    response = participant_app_client.post("/v1/auth/refresh", headers=CSRF_HEADERS)
    _assert_error(response, 401, "AUTH_SESSION_REVOKED")

    assert _refresh_rows_status(token_hash) == ["active"]
    staff_client.cookies.set(settings.staff_refresh_cookie_name, raw)
    refreshed = staff_client.post("/v1/auth/refresh", headers=CSRF_HEADERS)
    assert refreshed.status_code == 200, refreshed.text


def test_staff_login_on_the_staff_portal_still_authorizes_staff_routes(staff_client):
    """Regression: the happy path works end to end after the gate — a staff
    token minted on the staff portal authenticates and authorizes on the
    staff-only route families."""
    login = staff_client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW})
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["user"]["role"] == "organizer"
    headers = {"Authorization": f"Bearer {body['access_token']}"}

    me = staff_client.get("/v1/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "organizer@example.com"

    events = staff_client.get("/v1/admin/events", headers=headers)
    assert events.status_code == 200, events.text
    assert events.json()["events"]
