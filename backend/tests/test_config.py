"""Configuration guard coverage for production JWT secret handling."""

from __future__ import annotations

import pytest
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
