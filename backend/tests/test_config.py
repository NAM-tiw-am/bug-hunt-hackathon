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
    """PR-71 review F2/D-005: a production boot now needs THREE valid roots —
    the participant jwt chain, the staff jwt chain (distinct from the
    participant one) and the verification chain (see tests/test_portal_isolation.py
    for the per-secret failure matrix)."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", VALID_SECRET)
    monkeypatch.setenv("JWT_SECRET_STAFF", "prod-random-staff-secret-" + "b" * 40)
    monkeypatch.setenv("VERIFICATION_SECRET", "prod-random-verification-secret-" + "c" * 40)

    settings = get_settings()

    assert settings.jwt_secret == VALID_SECRET
    assert settings.environment == "production"
    assert settings.jwt_secret_staff != settings.jwt_secret
    assert settings.verification_secret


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
    its violation. REM-002 Wave 5: no EVALUATOR_SPLIT acknowledgment is set —
    the combined gate that required it was removed with the deleted shim
    (validate_production_config must never read it again)."""
    monkeypatch.setattr(config.settings, "environment", "production")
    monkeypatch.setattr(config.settings, "profile", "d1-free-vm")
    monkeypatch.setattr(config.settings, "jwt_secret", VALID_SECRET)
    monkeypatch.setattr(
        config.settings,
        "database_url_app",
        "postgresql+psycopg://app_api:strong-app-pass@postgres:5432/bughunt",
    )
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
        # Dev passwords on any other host or port are equally refused; the
        # whole-URL sentinels could never catch these.
        ("database_url_app", "postgresql+psycopg://app_api:app_api_dev@db.internal:6543/bughunt"),
        # Both dev passwords are public, so the wrong role's password in a URL
        # is refused too (a role-paired check would miss this).
        ("database_url_app", "postgresql+psycopg://app_api:gt_admin_dev@postgres:5432/bughunt"),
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

    assert any(f"{field} still uses the dev-only database role password" in v for v in violations), violations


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


# --- REM-002: deleted GT fields + retired acknowledgment ------------------------


def test_settings_have_no_gt_or_admin_fields():
    """The shared (participant-safe) Settings no longer carries GT/admin config."""
    forbidden = {"database_url_gt", "database_url_admin", "gt_credential_required", "evaluator_split_acknowledged"}
    fields = set(config.Settings.model_fields)
    assert not fields & forbidden, f"GT/admin fields still on shared Settings: {sorted(fields & forbidden)}"


def test_evaluator_split_is_referenced_nowhere_in_shipped_code_paths():
    """Wave 5 dead-code removal: the retired acknowledgment has no code path.

    The combined gate that read EVALUATOR_SPLIT
    (validate_combined_app_production_config) was orphaned when Wave 4 deleted
    the app/main.py shim and is now removed entirely. The variable may be
    NAMED in exactly two descriptive places (the Settings deletion-history
    comment and the validate_production_config docstring) plus the ONE live
    reference that must exist: the participant fail-closed forbid list, which
    names the variable precisely in order to reject it. No shipped code path
    READS it as a gate anymore.
    """
    import inspect

    # The orphaned combined gate is gone from the shipped module.
    assert not hasattr(config, "validate_combined_app_production_config"), (
        "config.validate_combined_app_production_config returned: the combined shim that called it "
        "was deleted in Wave 4; the gate is dead code and must not be resurrected"
    )
    # The split factories' production gate must not require the acknowledgment.
    src = inspect.getsource(config.validate_production_config)
    assert 'os.environ.get("EVALUATOR_SPLIT"' not in src, (
        "participant/staff production gate must not require the acknowledgment"
    )
    # Exactly one executable reference remains: the forbid-list entry
    # (config.FORBIDDEN_PARTICIPANT_ENV_EXACT) that makes the participant app
    # fail closed when the variable is set. AST-exact: every string constant
    # in the module that EQUALS the variable name is an element of that tuple
    # (docstrings merely describing the history may mention it in prose), and
    # no identifier/attribute named EVALUATOR_SPLIT exists anywhere.
    import ast as _ast
    import pathlib as _pathlib

    module_src = _pathlib.Path(config.__file__).read_text()
    tree = _ast.parse(module_src)
    exact_refs = [
        node for node in _ast.walk(tree) if isinstance(node, _ast.Constant) and node.value == "EVALUATOR_SPLIT"
    ]
    assert len(exact_refs) == 1, (
        "EVALUATOR_SPLIT must be string-referenced exactly once in config.py "
        f"(the forbid-list entry); found {len(exact_refs)}"
    )
    forbidden_tuple_refs = [
        node
        for node in _ast.walk(tree)
        if isinstance(node, _ast.Assign)
        and any(getattr(t, "id", None) == "FORBIDDEN_PARTICIPANT_ENV_EXACT" for t in node.targets)
    ]
    assert len(forbidden_tuple_refs) == 1
    forbid_elts = [e.value for e in forbidden_tuple_refs[0].value.elts if isinstance(e, _ast.Constant)]
    assert "EVALUATOR_SPLIT" in forbid_elts, "the forbid list must NAME the variable to reject it"
    named = [n.id for n in _ast.walk(tree) if isinstance(n, _ast.Name) and n.id == "EVALUATOR_SPLIT"]
    assert not named, "no identifier named EVALUATOR_SPLIT may exist in shipped config code"
    # Setting it is refused by the participant startup check, in production
    # and in development alike.
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("EVALUATOR_SPLIT", "1")
    try:
        violations = config.validate_participant_startup()
    finally:
        monkeypatch.undo()
    assert any("EVALUATOR_SPLIT" in v for v in violations), violations


def test_participant_startup_env_check_names_variables_never_values(monkeypatch):
    """validate_participant_startup reports forbidden env NAMES only."""
    monkeypatch.setenv("DATABASE_URL_GT", "postgresql+psycopg://gt_admin:super-secret@h/db")
    monkeypatch.setenv("GT_AUTHOR_PASSWORD", "super-secret-password")

    violations = config.validate_participant_startup()

    assert any("DATABASE_URL_GT" in v for v in violations), violations
    assert any("GT_AUTHOR_PASSWORD" in v for v in violations), violations
    assert not any("super-secret" in v for v in violations), violations


def test_participant_startup_env_check_covers_the_dotenv_channel(tmp_path, monkeypatch):
    """PR final review R1 MINOR-2: a GT variable defined ONLY in the .env file
    pydantic-settings reads (absent from os.environ) still fails the
    participant startup check, by NAME, never by value."""
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# participant template\n"
        "DATABASE_URL_APP=postgresql+psycopg://app_api:pw@127.0.0.1:5434/bughunt\n"
        "DATABASE_URL_GT=postgresql+psycopg://gt_admin:dotenv-secret@127.0.0.1:5434/bughunt\n"
        "EVALUATOR_SPLIT=1\n"
        "GROUND_TRUTH_URL=x\n"
        "export GT_AUTHOR_PASSWORD=dotenv-secret\n"
        "JWT_SECRET=prod-random-secret-" + "a" * 40 + "\n"
        "# commented DATABASE_URL_ADMIN=must-not-count\n"
    )
    monkeypatch.chdir(tmp_path)

    names = config._dotenv_variable_names()
    # Names only, and only from active assignments (comments excluded).
    assert "DATABASE_URL_APP" in names
    assert "DATABASE_URL_GT" in names
    assert "EVALUATOR_SPLIT" in names
    assert "GROUND_TRUTH_URL" in names
    assert "GT_AUTHOR_PASSWORD" in names  # `export` prefix tolerated
    assert "DATABASE_URL_ADMIN" not in names  # inside a comment

    violations = config.validate_participant_startup()

    assert any("DATABASE_URL_GT" in v and ".env" in v for v in violations), violations
    assert any("EVALUATOR_SPLIT" in v and ".env" in v for v in violations), violations
    assert any("GROUND_TRUTH_URL" in v and ".env" in v for v in violations), violations
    assert any("GT_AUTHOR_PASSWORD" in v and ".env" in v for v in violations), violations
    # Innocent names are not flagged, and the value never leaks.
    assert not any("DATABASE_URL_APP" in v for v in violations), violations
    # The PARTICIPANT signing root (JWT_SECRET) is innocent; the staff root
    # is not. Review-audit round 1: JWT_SECRET_STAFF joined
    # FORBIDDEN_PARTICIPANT_ENV_EXACT (a stale combined env file must not
    # hand the public-origin process the staff signing root), and conftest
    # sets it in the ambient test env, so its presence here is exactly the
    # regression the scan must now catch.
    assert not any(v.endswith(": JWT_SECRET") for v in violations), violations
    assert any("JWT_SECRET_STAFF" in v for v in violations), violations
    assert not any("dotenv-secret" in v for v in violations), violations


def test_participant_startup_env_check_passes_without_a_dotenv_file(tmp_path, monkeypatch):
    """No .env in the process cwd (CI, containers): no dotenv violations and
    the check stays green for an otherwise clean environment."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "not-a-dotenv.txt").write_text("DATABASE_URL_GT=irrelevant\n")

    assert config._dotenv_variable_names() == []
    violations = config.validate_participant_startup()
    assert not any(".env" in v for v in violations), violations


# --- REM-002 review M-12: environment spelling normalization -------------------


def test_is_production_normalizes_case_and_whitespace(monkeypatch):
    """M-12: ``ENVIRONMENT=Production`` (or `` production ``, ``PRODUCTION``)
    IS production. The JWT gate always normalized; the DSN sentinel gates,
    the profile/CORS production gates, the insecure-runner gate and the fault
    injection gate compared exactly, so a capitalized value silently skipped
    them — this pins the single normalization point every gate now shares."""
    from app.config import is_production

    for spelling in ("production", "Production", "PRODUCTION", " production ", "Production\t"):
        monkeypatch.setattr(config.settings, "environment", spelling, raising=False)
        assert is_production(), f"is_production() must be True for {spelling!r}"
    for spelling in ("development", "staging", "Production-ish", ""):
        monkeypatch.setattr(config.settings, "environment", spelling, raising=False)
        assert not is_production(), f"is_production() must be False for {spelling!r}"


def test_production_dsn_gates_fire_on_capitalized_environment(monkeypatch):
    """M-12 regression: the DSN sentinel gates must fire for a capitalized
    ENVIRONMENT exactly as for the lowercase spelling (before the fix they
    silently passed on dev credentials)."""
    from app.config import validate_app_dsn_for_production, validate_gt_dsn_for_production

    monkeypatch.setattr(config.settings, "environment", "Production", raising=False)
    dev_app_dsn = "postgresql+psycopg://app_api:app_api_dev@127.0.0.1:5434/bughunt"
    dev_gt_dsn = "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt"
    assert validate_app_dsn_for_production(dev_app_dsn, process_name="probe"), (
        "dev app credential must be refused under ENVIRONMENT=Production"
    )
    assert validate_gt_dsn_for_production(dev_gt_dsn, process_name="probe"), (
        "dev GT credential must be refused under ENVIRONMENT=Production"
    )


# --- REM-002 review M-5: forbidden participant module set completeness --------


def test_gt_authoring_is_a_forbidden_participant_module():
    """M-5: the runtime sys.modules tripwire must include app.gt_authoring —
    the static AST test (test_process_isolation - landed by slice 5 / PR #129)
    already forbids the import;
    the runtime scan is the last line of defense and was blind to it."""
    assert "app.gt_authoring" in config.FORBIDDEN_PARTICIPANT_MODULES


# --- REM-002 review L-10: GT DSN dev-sentinel coverage (restored) ---------------


@pytest.mark.parametrize(
    "url",
    [
        # The pre-split default sentinel itself.
        "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt",
        # Dev passwords on any other host or port (the whole-URL sentinel
        # could never catch these).
        "postgresql+psycopg://gt_author:gt_author_dev@db.internal:6543/bughunt",
        "postgresql+psycopg://gt_reader:gt_reader_dev@postgres:5432/bughunt",
        # Cross-paired role/password: every dev password is public, so the
        # wrong role's password in a GT DSN is refused too.
        "postgresql+psycopg://gt_author:gt_admin_dev@db.internal:5432/bughunt",
        # A percent-encoded dev credential still authenticates as the dev
        # password and must not evade the guard.
        "postgresql+psycopg://gt_author:gt%5Fauthor%5Fdev@db.internal:5432/bughunt",
        # Query parameters must not hide the credential.
        "postgresql+psycopg://gt_reader:gt_reader_dev@db.internal:5432/bughunt?sslmode=require",
    ],
)
def test_gt_dsn_dev_sentinels_are_refused_in_production(monkeypatch, url):
    """REM-002 review L-10: the split moved GT validation to
    validate_gt_dsn_for_production and the old parametrized dev-sentinel
    cases were lost — restored here (remote-host dev password, cross-paired
    role/password, percent-encoded dev password)."""
    from app.config import validate_gt_dsn_for_production

    _clean_production_settings(monkeypatch)
    violations = validate_gt_dsn_for_production(url, process_name="probe")
    assert violations, f"GT dev credential must be refused in production: {url}"
    assert any("dev-only" in v for v in violations), violations


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://gt_author:real-random-secret@db.internal:5432/bughunt",
        "postgresql+psycopg://gt_reader:another-real-secret@postgres:5432/bughunt?sslmode=require",
    ],
)
def test_gt_dsn_production_credentials_are_accepted(monkeypatch, url):
    """The sentinel gate must not over-reject: a genuinely rotated GT
    credential on any host passes (so the check cannot be 'fixed' by
    refusing everything)."""
    from app.config import validate_gt_dsn_for_production

    _clean_production_settings(monkeypatch)
    assert validate_gt_dsn_for_production(url, process_name="probe") == []
