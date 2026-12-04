"""Central configuration for the Bug Hunt CTF platform (D0/D1 profile).

Runtime configuration is read from the environment (or a .env file) and validated
at startup. Nothing here may embed secrets; development defaults are clearly
marked as dev-only and never used by a live deployment without override.
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from urllib.parse import unquote, urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

JWT_SECRET_MIN_BYTES = 32
_PLACEHOLDER_JWT_SECRETS = {
    "changeme",
    "change-me",
    "change_me",
    "placeholder",
    "replace-me",
    "replace_me",
    "secret",
    "test",
    "your-jwt-secret",
    "your_secret",
    "your-secret",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- deployment profile -------------------------------------------------
    profile: str = "d0-local"  # d0-local | d1-free-vm ; d2 is out of scope for v1
    environment: str = "development"  # development | production

    # --- database -----------------------------------------------------------
    # The participant/admin API connects as app_api which CANNOT read the gt schema.
    database_url_app: str = "postgresql+psycopg://app_api:app_api_dev@127.0.0.1:5434/bughunt"
    # Only the evaluator/ground-truth paths use this restricted connection.
    database_url_gt: str = "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt"
    # F-D-06/07 (DB-5): privileged (database-owner) connection used ONLY by the
    # dev seed's --reset path to TRUNCATE append-only tables (score ledger,
    # workspace revisions/receipts, execution plane) and to clear the
    # append-only audit.entries chain. The runtime API/worker processes never
    # build an engine from this URL; only backend/seed.py materializes one, and
    # only behind the dev-target guard. Dev default follows scripts/dev_db.sh
    # (pgadmin owner role, trust auth, no password) and is blocked in
    # production via the _DEV_ONLY_SENTINELS check below.
    database_url_admin: str = "postgresql+psycopg://pgadmin@127.0.0.1:5434/bughunt"
    db_pool_size: int = 8
    db_max_overflow: int = 4
    # F-D-03: server-side timeouts so a stuck query cannot pin a pool slot or a
    # row lock forever. Applied to every connection via libpq options.
    db_statement_timeout_ms: int = 30000
    db_lock_timeout_ms: int = 10000
    db_idle_in_transaction_timeout_ms: int = 60000
    # F-A-02 / DB-8: versioned key derivation for the keyed token/hash families
    # (jwt signing, session-lease JWTs, successor encryption, receipts, flag
    # hashes, IP hashes, audit chain, execution receipts). Version 0 keeps the
    # legacy behaviour (key = jwt_secret; the audit chain and execution receipts
    # keep their labeled digests) so existing tokens, flags, receipts, IP hashes
    # and chain links verify byte-for-byte with the defaults. Each family can
    # also carry its own version: a per-family version re-keys ONLY that family,
    # while None (the default) inherits security_key_version so the single
    # global knob keeps working. A bumped version N expects the N retired
    # secrets listed oldest first in jwt_secret_rotated; verification paths
    # accept the current and every retired key. Rotation recipes live in
    # docs/SECURITY_ARCHITECTURE.md section 1.
    security_key_version: int = 0
    jwt_secret_rotated: str = ""
    security_jwt_key_version: int | None = None
    security_session_lease_key_version: int | None = None
    security_successor_key_version: int | None = None
    security_receipt_key_version: int | None = None
    security_flag_key_version: int | None = None
    security_ip_key_version: int | None = None
    security_audit_chain_key_version: int | None = None
    security_execution_receipt_key_version: int | None = None
    # REM-002 (CRITICAL): this process currently holds BOTH DB roles -- app_api
    # for the participant surface and gt_admin for the admin/GT routers -- so
    # the answer-key trust boundary is process-level, not only SQL-role-level.
    # When the evaluator split lands, the participant API must run with
    # database_url_gt deliberately unset/empty (gt_credential_required=False)
    # and refuse to start if an admin/GT route is mounted; the pre-split
    # default True keeps the combined process booting as it does today.
    gt_credential_required: bool = True
    # REM-002: production must either complete the evaluator split or set
    # EVALUATOR_SPLIT=1 to explicitly acknowledge running pre-split with the GT
    # credential still in this process (enforced by validate_production_config).
    evaluator_split_acknowledged: bool = Field(default=False, alias="EVALUATOR_SPLIT")

    # --- auth ----------------------------------------------------------------
    # DEV ONLY DEFAULTS. A live deployment MUST override all of these.
    jwt_secret: str = "dev-only-insecure-secret-replace-me"  # MUST be overridden in any real deployment
    jwt_algorithm: str = "HS256"  # pinned; HS256 only. EdDSA/Ed25519 is a P1 follow-up requiring a key-file setting
    access_token_ttl_s: int = 600  # 10 minutes
    refresh_token_ttl_s: int = 86400 * 3
    refresh_reuse_grace_s: int = 10  # AUTH-04: same-successor retry window
    cookie_domain: str = ""  # empty = host-only (spec 4.1)
    max_sessions_per_user: int = 2  # AUTH-10
    password_min_length: int = 12

    # --- Argon2 resource bounds (REM-072) ------------------------------------
    # Login/step-up are CPU-bound (Argon2id).  Under a burst an attacker can
    # amplify cost; these bounds cap memory + time per verification so a burst
    # degrades gracefully rather than exhausting the worker.  Defaults match
    # the OWASP ASVS L2 recommendation for a single-server deployment.
    argon2_time_cost: int = 3
    argon2_memory_cost: int = 65536  # 64 MiB
    argon2_parallelism: int = 2
    # Process-global cap on concurrent Argon2 hash/verify operations (audit
    # Bug 3): per-IP and per-email rate limits do not bound aggregate
    # concurrency across identities, and each verification allocates
    # memory_cost KiB, so this setting bounds the process's worst-case hash
    # memory at argon2_max_concurrent * memory_cost.
    argon2_max_concurrent: int = 4

    # --- client compatibility (REM-075) --------------------------------------
    # Minimum frontend build the API will serve.  A request whose
    # ``X-Client-Version`` is below this is rejected with
    # ``CLIENT_VERSION_UNSUPPORTED`` so a stale cached SPA cannot drive a
    # broken contract against a newer API.  Empty = no gate (dev).
    minimum_client_version: str = ""
    client_version_header: str = "X-Client-Version"

    # --- limits (server-side, authoritative) ---------------------------------
    max_body_bytes: int = 512 * 1024
    # Admin challenge-file multipart route (audit review finding 1): the
    # endpoint enforces 512 KiB per file; the streaming transport cap allows
    # multipart encoding overhead (boundary, part headers) on top so a
    # legitimate max-size file is not rejected before the exact check runs.
    max_admin_file_body_bytes: int = 512 * 1024 + 128 * 1024
    submission_max_desc_chars: int = 2000
    max_concurrent_requests_per_user: int = 20
    # Per-team member cap enforced on every roster add/reassign. The separate
    # event-wide participant cap is stored on the events row.
    max_team_members: int = 6
    # Artifact uploads (Levels 3-4): spec default 5 MB; the transport cap adds
    # headroom for multipart encoding. Configurable per deployment.
    max_upload_bytes: int = 6 * 1024 * 1024
    artifact_storage_dir: str = ""  # empty = <repo>/data/artifacts (D0 local; gitignored)
    # REM-045: per-team artifact quota (server-owned). Sum of non-abandoned
    # artifact bytes across the team's members; a staged upload that would
    # cross this ceiling is rejected with ARTIFACT_QUOTA_EXCEEDED.
    artifact_team_quota_bytes: int = 64 * 1024 * 1024

    # --- feature switches (kill switches, degradation order) ----------------
    runner_enabled: bool = False  # ADR-010 fallback: disabled unless an isolated runner VM exists
    ai_assessment_enabled: bool = False  # DEC-13 / master prompt: off until an approved provider is verified
    telemetry_enabled: bool = False

    # --- REM-043: optional hidden-test runner executable --------------------
    # Path to a documented external runner script that executes hidden GT test
    # cases against a team's locked repository. Empty (default) keeps the
    # manual two-person protocol; when set, POST /v1/levels/{n}/tests/run
    # invokes it with a wall-clock timeout. The script must implement the
    # documented CLI contract (stdin: level, team, challenge_version; stdout:
    # JSON {"tests_passed": int, "tests_total": int}).
    hidden_test_runner_path: str = ""
    hidden_test_runner_timeout_s: int = 60

    # REM-036: runtime kill switches live in the app.feature_flags table
    # (backend/app/feature_flags.py), NOT here. The Settings above
    # (runner_enabled, ai_assessment_enabled, telemetry_enabled) act as the
    # fail-closed environment ceiling for their runtime flag counterparts;
    # functional flows (submissions, disputes, auto-submit, hidden tests)
    # boot enabled and can only be disabled at runtime.

    # --- observability -------------------------------------------------------
    log_level: str = "INFO"
    frontend_origin: str = "http://localhost:5173"  # exact CORS allow-list entry; comma-separated for more

    # --- v3.6: workspace service (spec 6.6 defaults; do not relax without a new load review) ---
    # Lease TTL 120s; the client renews over HTTPS at ~90 s (spec 6.2; the
    # renew-after cadence is client behavior, not a server-enforced constant).
    workspace_lease_ttl_s: int = 120
    # Workspace logical size / file caps enforced pre-append (spec 6.6).
    workspace_max_bytes: int = 8 * 1024 * 1024  # 8 MiB workspace logical size
    workspace_max_files: int = 200
    workspace_max_file_bytes: int = 256 * 1024  # 256 KiB per single file
    # Full-document revision admission: 32 KiB on the normal autosave path; a
    # larger full document (up to the file/workspace caps) is a cache-miss or
    # recovery event admitted only through the separate recovery window.
    workspace_normal_admission_bytes: int = 32 * 1024
    # Client autosave cadence (1.5 s idle; the 5 s max interval is client-side
    # behavior); the server side derives its per-client bucket refill from the
    # idle value.
    workspace_autosave_idle_s: float = 1.5
    # Burst per client: 10 changes in one second (bucket capacity), refilled at
    # the autosave cadence; sustained team content rate 100 changes/second.
    workspace_burst_per_client: int = 10
    workspace_team_sustained_per_s: int = 100
    # Global content ingress: 8 MiB/s sustained, 16 MiB burst. Exhaustion
    # returns retryable backpressure with Retry-After (spec 6.6).
    workspace_global_ingress_bytes_per_s: int = 8 * 1024 * 1024
    workspace_global_ingress_burst_bytes: int = 16 * 1024 * 1024
    # Post-event compaction (spec 6.5) is OFF on the required path; this setting
    # is the fail-closed environment ceiling for the runtime flag overlay.
    workspace_compaction_enabled: bool = False

    @field_validator("workspace_autosave_idle_s")
    @classmethod
    def _workspace_autosave_idle_s_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("workspace_autosave_idle_s must be > 0: the per-client bucket refill derives 1.0 / idle_s")
        return v

    @field_validator("workspace_burst_per_client")
    @classmethod
    def _workspace_burst_per_client_at_least_one(cls, v: int) -> int:
        if v < 1:
            raise ValueError("workspace_burst_per_client must be >= 1: a zero/negative burst admits nothing")
        return v

    # Development-only fault injection for the durability harness (spec 20).
    # MUST stay False outside development; the endpoint 403s unless this is
    # True AND environment != production.
    allow_fault_injection: bool = False

    # --- v3.6: execution control plane (spec 10-13; fail-closed ceilings) -----
    # Master gates: every runtime flag is ANDed with its environment ceiling,
    # and ALL execution capabilities boot disabled (ADR-010 lineage; §15.3
    # steps 3-6 enable each one only behind its own organizer gate).
    execution_enabled: bool = False
    advisory_judging_enabled: bool = False
    laptop_tier_enabled: bool = False  # O18; required path never claims it
    interactive_terminal_enabled: bool = False  # O9; deferred (§10.0)
    # Executor selection (§11.3): "podman" is the real isolation profile;
    # "subprocess_sandbox" is a DEV/CI test double that refuses to run unless
    # allow_insecure_local_runner is True AND environment != production.
    execution_executor: str = "podman"  # podman | subprocess_sandbox
    allow_insecure_local_runner: bool = False
    # Wall limits (§10.5/§13.1): official 60 s, practice test 10 s.
    execution_wall_limit_official_s: int = 60
    execution_wall_limit_practice_s: int = 10
    # Output caps (§10.5): practice captures 1 MiB and retains at most 256 KiB
    # for participant replay; official hard cap 64 MiB with at most 1 MiB
    # compressed diagnostic excerpt returned.
    execution_output_cap_practice_bytes: int = 1024 * 1024
    execution_output_retain_practice_bytes: int = 256 * 1024
    execution_output_cap_official_bytes: int = 64 * 1024 * 1024
    execution_output_diag_excerpt_bytes: int = 1024 * 1024
    # Queue bounds (§13.3): one queued practice per team; queued compute jobs
    # bounded by the cap sizing (72). The preset sizing (18) is the tighter
    # operator value; organizers may tighten but never loosen beyond the cap.
    execution_queue_bound_preset: int = 18
    execution_queue_bound_cap: int = 72
    # Heartbeats: 10 s interval; two missed heartbeats (~20 s) mark capacity
    # unavailable (§13.2). Execution leases renew every 10 s (§10.4).
    execution_heartbeat_interval_s: int = 10
    execution_heartbeat_missed_limit: int = 2
    execution_lease_renewal_s: int = 10
    # Lease duration default max(120 s, 3 * measured p95) (§12.5).
    execution_lease_ttl_s: int = 120
    # Attempt ceiling: four attempts per execution job, then needs_review
    # (§10.4/§12.6). Cancellation: 2 s graceful, then forced; cleanup within
    # 5 s (§12.4/§13.4).
    execution_attempt_ceiling: int = 4
    execution_cancellation_grace_s: int = 2
    execution_cleanup_deadline_s: int = 5
    # The required fallback provisions exactly ONE slot (§13.1).
    execution_fallback_slots: int = 1
    # Finding (artifact resolver): base directory for per-attempt input bundle
    # temp dirs (empty = the system temp dir); each dir is created fresh per
    # attempt with 0o700 permissions and removed after the attempt is recorded.
    execution_bundle_tmp_dir: str = ""
    # §13.3 drain arithmetic constants (O19 approved window). The break-even
    # per-attempt budget is 12600 / 144 = 87.5 s (cap) / 12600 / 80 = 157.5 s
    # (preset); the 75 s effective budget is the 60 s wall + 15 s overhead.
    execution_official_overhead_s: int = 15
    execution_judging_window_s: int = 12600
    # Advisory (§12.9): bounded retries; payload byte caps; circuit breaker
    # opens after this many consecutive 429/5xx failures.
    advisory_max_attempts: int = 4
    advisory_input_cap_bytes: int = 64 * 1024
    advisory_output_cap_bytes: int = 32 * 1024
    advisory_circuit_failure_threshold: int = 5
    advisory_backoff_base_s: int = 10


def _validate_production_jwt_secret(config: Settings) -> None:
    if config.environment.strip().lower() != "production":
        return
    secret = config.jwt_secret
    normalized = secret.strip().lower()
    placeholder = (
        not normalized
        or normalized in _PLACEHOLDER_JWT_SECRETS
        or "change_me" in normalized
        or "changeme" in normalized
        or "replace_me" in normalized
        or "replace-me" in normalized
        or normalized.startswith(("dev-only", "example-", "example_", "placeholder", "your-", "your_"))
    )
    if placeholder or len(secret.encode("utf-8")) < JWT_SECRET_MIN_BYTES:
        # Name the failed rule without ever embedding the configured value
        # (a secret must not be echoed back, even in a startup error): a
        # bare "invalid" forces an operator to guess between the blocklist
        # and the byte floor during an outage-window deployment.
        reason = (
            "it matches a known insecure default" if placeholder else f"it is shorter than {JWT_SECRET_MIN_BYTES} bytes"
        )
        raise ValueError(
            f"JWT_SECRET configuration is invalid for production: {reason}. "
            "Set a unique random secret of at least "
            f"{JWT_SECRET_MIN_BYTES} bytes (e.g. `openssl rand -base64 48`)."
        )


@lru_cache
def get_settings() -> Settings:
    config = Settings()
    _validate_production_jwt_secret(config)
    return config


settings = get_settings()


def cors_origins() -> list[str]:
    return [o.strip() for o in settings.frontend_origin.split(",") if o.strip()]


# Sentinel dev-only values that MUST be overridden in any non-development
# deployment (REM-025).  Startup calls :func:`validate_production_config` and
# refuses to boot when these leak into production, so a misconfigured release
# fails closed rather than silently running on insecure defaults.
_DEV_ONLY_SENTINELS = {
    "jwt_secret": "dev-only-insecure-secret-replace-me",
    "database_url_app": "postgresql+psycopg://app_api:app_api_dev@127.0.0.1:5434/bughunt",
    "database_url_gt": "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt",
    "database_url_admin": "postgresql+psycopg://pgadmin@127.0.0.1:5434/bughunt",
}

# The exact-URL sentinels above only catch the local-dev defaults. A container
# deployment points the same dev credentials at a different host and port
# (postgres:5432 in docker-compose.yml), so the credential itself is checked:
# parsed and percent-decoded out of the URL, on any host and port, in either
# URL (both dev passwords are public, so either one in either URL is a
# violation). An unparseable URL falls back to a raw substring match.
_DEV_DB_ROLE_PASSWORDS = {"app_api_dev", "gt_admin_dev"}
_DEV_DB_URL_FIELDS = ("database_url_app", "database_url_gt")


def _url_credential(url: str) -> str:
    """Return the percent-decoded password of a database URL, or the raw URL
    when it cannot be parsed."""
    try:
        password = urlsplit(url).password
    except ValueError:
        return url
    return unquote(password) if password is not None else url


def _origin_targets_local_host(origin: str) -> bool:
    """True when an origin points at this machine (a localhost name or a
    loopback/unspecified IP literal) instead of the deployed frontend host."""
    host = urlsplit(origin).hostname
    if not host:
        return False
    host = host.rstrip(".").lower()
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def validate_production_config() -> list[str]:
    """Return a list of fail-closed violations for a production environment.

    Empty list = OK to boot.  Non-empty = the caller (``main.lifespan``) must
    raise and refuse to start.  We never silently run a production process on
    development secrets, dev database URLs, or an empty CORS allow-list.
    """
    violations: list[str] = []
    if settings.environment != "production":
        return violations  # dev/staging may use the dev defaults
    for key, sentinel in _DEV_ONLY_SENTINELS.items():
        if getattr(settings, key) == sentinel:
            violations.append(f"{key} is still the dev-only default; override it for production.")
    for key in _DEV_DB_URL_FIELDS:
        raw = getattr(settings, key)
        credential = _url_credential(raw)
        if credential in _DEV_DB_ROLE_PASSWORDS or any(f":{p}@" in raw for p in _DEV_DB_ROLE_PASSWORDS):
            violations.append(f"{key} still uses the dev-only database role password; override it for production.")
    if settings.profile == "d0-local":
        violations.append("profile is d0-local; production requires d1-free-vm or higher.")
    if not cors_origins():
        violations.append("frontend_origin CORS allow-list is empty; production needs an explicit origin.")
    if any(_origin_targets_local_host(o) for o in cors_origins()):
        violations.append(
            "frontend_origin CORS allow-list contains a localhost origin; production needs the deployed origin."
        )
    if settings.cookie_domain and not settings.cookie_domain.startswith("."):
        violations.append("cookie_domain should be a host-only ('') or a dot-prefixed domain.")
    if settings.access_token_ttl_s > 3600:
        violations.append("access_token_ttl_s exceeds 1 hour; tighten for production.")
    # REM-002 (CRITICAL): the participant API process holds the GT credential
    # (database_url_gt) together with the admin/GT routers.  A d0-local dev
    # profile using the gt_admin dev credential is fine (early return above);
    # production must either complete the evaluator split so the participant
    # process runs without the GT credential, or explicitly acknowledge
    # running pre-split via EVALUATOR_SPLIT=1.
    if not settings.evaluator_split_acknowledged:
        violations.append(
            "REM-002: the GT credential is present in the participant API process; complete the evaluator "
            "split (docs/SECURITY_ARCHITECTURE.md) or acknowledge it with EVALUATOR_SPLIT=1."
        )
    return violations
