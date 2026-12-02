"""Configuration guard coverage: production JWT secret, dev database
credentials, and the CORS origin allow-list."""

from __future__ import annotations

import pytest
from app import config
from app.config import get_settings

VALID_SECRET = "prod-random-secret-" + "a" * 40


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.parametrize(
    "secret",
    [
        "dev-only-insecure-secret-replace-me",
        "CHANGE_ME_GENERATE_WITH_openssl_rand_hex_32",
        "changeme",
        "placeholder",
        "a" * 31,
        "   ",
    ],
)
def test_production_rejects_dev_placeholder_or_short_jwt_secret(monkeypatch, secret):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", secret)

    with pytest.raises(ValueError) as caught:
        get_settings()

    message = str(caught.value)
    assert "JWT_SECRET" in message
    if secret.strip():
        assert secret not in message


def test_production_accepts_a_valid_jwt_secret(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", VALID_SECRET)

    settings = get_settings()

    assert settings.jwt_secret == VALID_SECRET
    assert settings.environment == "production"


@pytest.mark.parametrize("environment", ["development", "test"])
def test_non_production_keeps_development_compatibility(monkeypatch, environment):
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("JWT_SECRET", "short")

    settings = get_settings()

    assert settings.environment == environment
    assert settings.jwt_secret == "short"


def _clean_production_settings(monkeypatch):
    """Point the module settings singleton at a fully valid production config
    (jwt_secret pinned explicitly so this helper does not depend on the
    conftest value), so each test below flips exactly one field and isolates
    its violation."""
    monkeypatch.setattr(config.settings, "environment", "production")
    monkeypatch.setattr(config.settings, "profile", "d1-free-vm")
    monkeypatch.setattr(config.settings, "jwt_secret", VALID_SECRET)
    monkeypatch.setattr(
        config.settings,
        "database_url_app",
        "postgresql+psycopg://app_api:strong-app-pass@postgres:5432/bughunt",
    )
    monkeypatch.setattr(
        config.settings,
        "database_url_gt",
        "postgresql+psycopg://gt_admin:strong-gt-pass@postgres:5432/bughunt",
    )
    monkeypatch.setattr(config.settings, "evaluator_split_acknowledged", True)
    monkeypatch.setattr(config.settings, "frontend_origin", "https://ctf.example.com")


def test_clean_production_config_passes_validation(monkeypatch):
    _clean_production_settings(monkeypatch)

    violations = config.validate_production_config()

    assert violations == []


def test_development_keeps_dev_defaults_without_violations():
    # The module settings singleton carries the conftest development
    # environment; the guard must not refuse it.
    assert config.validate_production_config() == []


@pytest.mark.parametrize(
    ("field", "url"),
    [
        # The compose defaults: dev passwords on the container host name.
        ("database_url_app", "postgresql+psycopg://app_api:app_api_dev@postgres:5432/bughunt"),
        ("database_url_gt", "postgresql+psycopg://gt_admin:gt_admin_dev@postgres:5432/bughunt"),
        # Dev passwords on any other host or port are equally refused; the
        # whole-URL sentinels could never catch these.
        ("database_url_app", "postgresql+psycopg://app_api:app_api_dev@db.internal:6543/bughunt"),
        ("database_url_gt", "postgresql+psycopg://gt_admin:gt_admin_dev@10.0.0.9:6543/bughunt"),
        # Both dev passwords are public, so the wrong role's password in a URL
        # is refused too (a role-paired check would miss this).
        ("database_url_app", "postgresql+psycopg://app_api:gt_admin_dev@postgres:5432/bughunt"),
        ("database_url_gt", "postgresql+psycopg://gt_admin:app_api_dev@db.internal:6543/bughunt"),
        # A percent-encoded dev credential still authenticates as the dev
        # password and must not evade the guard.
        ("database_url_app", "postgresql+psycopg://app_api:app%5Fapi%5Fdev@postgres:5432/bughunt"),
        # Query parameters must not hide the credential.
        ("database_url_app", "postgresql+psycopg://app_api:app_api_dev@db.internal:6543/bughunt?sslmode=require"),
    ],
)
def test_production_rejects_dev_database_role_password_on_any_host(monkeypatch, field, url):
    _clean_production_settings(monkeypatch)
    monkeypatch.setattr(config.settings, field, url)

    violations = config.validate_production_config()

    assert any(
        f"{field} still uses the dev-only database role password" in v for v in violations
    ), violations


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:5173",
        "https://localhost",
        "http://127.0.0.1:8100",
        # IPv6 loopback and unspecified-address literals are equally local.
        "http://[::1]:5173",
        "http://0.0.0.0:8100",
        # A comma-separated allow-list must not gain a localhost escape
        # through its second entry.
        "https://ctf.example.com,http://localhost:5173",
    ],
)
def test_production_rejects_localhost_frontend_origin(monkeypatch, origin):
    _clean_production_settings(monkeypatch)
    monkeypatch.setattr(config.settings, "frontend_origin", origin)

    violations = config.validate_production_config()

    assert any("localhost origin" in v for v in violations), violations


def test_production_allows_remote_hosts_that_merely_mention_localhost(monkeypatch):
    _clean_production_settings(monkeypatch)
    monkeypatch.setattr(
        config.settings,
        "frontend_origin",
        "https://ctf.example.com,https://localhost.events.example.org",
    )

    violations = config.validate_production_config()

    assert not any("localhost origin" in v for v in violations), violations
