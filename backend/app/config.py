"""Central configuration for the Bug Hunt CTF platform (D0/D1 profile).

Runtime configuration is read from the environment (or a .env file) and validated
at startup. Nothing here may embed secrets; development defaults are clearly
marked as dev-only and never used by a live deployment without override.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
from functools import lru_cache
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

JWT_SECRET_MIN_BYTES = 32

# Process-identity marker (PR-71 review F2 / D-005): entrypoints that need a
# DIFFERENT production secret contract than the participant API plane set
# this BEFORE importing this module, so the shared gates below can scope
# their requirements per process instead of forcing every process to hold
# every secret. Set by the module bodies themselves (never operator input):
#   - backend/evaluator_worker.py marks "evaluator": its keyed outputs derive
#     from VERIFICATION_SECRET, so it is exempt from the JWT_SECRET floor —
#     demanding the JWT root in the worker env file would preserve the exact
#     cross-plane secret exposure the D-005 split removes.
#   - backend/app/staff_app.py marks "staff": the staff portal signs with
#     JWT_SECRET_STAFF and encrypts its refresh successors on the staff chain
#     (security.encrypt_successor(portal=...)), so the staff env file carries
#     NO participant JWT_SECRET at all (compose and the systemd unit assert
#     its absence).
# The participant app sets "participant" for documentation symmetry; it keeps
# the full rule. The marker only widens/narrows CONFIG requirements; the
# crypto boundary itself is the per-portal key chains in app/security.py.
# Stack review P1 (PR #128): "never operator input" is ENFORCED, not
# aspirational — each entrypoint pins its own identity and refuses a pre-set
# marker naming a DIFFERENT process before importing this module
# (app/participant_app.py, app/staff_app.py, evaluator_worker.py), so an
# operator cannot borrow another process's secret exemptions by setting
# BUGHUNT_PROCESS in the service environment.
PROCESS_MARKER_ENV = "BUGHUNT_PROCESS"
PARTICIPANT_PROCESS = "participant"
STAFF_PROCESS = "staff"
EVALUATOR_PROCESS = "evaluator"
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
    # REM-002 Wave 1: the gt and admin URLs are NO LONGER shared settings. The
    # gt DSN lives only in the process-specific staff/evaluator settings
    # (app/config_staff.py, app/config_evaluator.py, app/db_gt.py) and the
    # privileged admin DSN only in backend/seed.py; a participant process that
    # sees either URL in its environment fails closed at startup
    # (validate_participant_startup below).
    database_url_app: str = "postgresql+psycopg://app_api:app_api_dev@127.0.0.1:5434/bughunt"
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
    # PR-71 review F2: per-portal JWT signing roots. The participant portal
    # signs with the jwt_secret chain above; the STAFF portal (reviewer/
    # organizer/admin tokens, audience "bughunt-admin") signs with its own
    # jwt_secret_staff chain, so material from one portal can never verify a
    # token of the other (see app/security.py key_material(portal=...)).
    # Rotation semantics mirror the participant chain: jwt_secret_staff is the
    # current secret, jwt_secret_staff_rotated the retired ones (oldest first).
    jwt_secret_staff: str = "dev-only-insecure-staff-secret-replace-me"  # MUST be overridden in any real deployment
    jwt_secret_staff_rotated: str = ""
    # PR-71 review / owner decision D-005 (resolved): the verification-plane
    # key families (receipt, flag, ip, audit_chain, execution_receipt) derive
    # from their OWN root instead of the JWT root, so the evaluator worker no
    # longer needs JWT_SECRET to mint verifiable receipts. Empty keeps the
    # legacy jwt-root derivation (dev/test compatibility); a non-empty value
    # switches every verification family to this chain, and verification paths
    # keep accepting jwt-root digests written before the switch. Rotated
    # entries are retired secrets, oldest first.
    verification_secret: str = ""
    verification_secret_rotated: str = ""
    security_jwt_key_version: int | None = None
    security_session_lease_key_version: int | None = None
    security_successor_key_version: int | None = None
    security_receipt_key_version: int | None = None
    security_flag_key_version: int | None = None
    security_ip_key_version: int | None = None
    security_audit_chain_key_version: int | None = None
    security_execution_receipt_key_version: int | None = None
    # REM-002 Wave 1: gt_credential_required and evaluator_split_acknowledged
    # are DELETED from the shared settings object. The participant app fails
    # closed on any GT environment variable instead
    # (validate_participant_startup); the combined shim that still honored
    # the EVALUATOR_SPLIT acknowledgment was deleted in Wave 4, and its
    # orphaned gate (validate_combined_app_production_config) was removed
    # with the Wave 5 legacy cleanup.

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
    # PR-71 review F4: per-portal refresh-cookie names. Participant and staff
    # refresh families live in DIFFERENTLY NAMED cookies so the two portals
    # never overwrite each other's cookie when they share a parent domain
    # (cookie_domain=".example.com"). The two names must differ in EVERY
    # environment (validator below); a dot-prefixed cookie_domain makes the
    # separation load-bearing instead of cosmetic.
    refresh_cookie_name: str = "bhctf_refresh"
    staff_refresh_cookie_name: str = "bhctf_admin_refresh"
    # PR-71 review F3: canonical portal origins, used by the auth surface for
    # cross-portal redirects (e.g. a staff account landing on the participant
    # origin is pointed at the staff portal). Empty = unset (dev: each app
    # serves its own origin; no redirect is synthesized).
    staff_portal_url: str = ""
    participant_portal_url: str = ""

    @field_validator("refresh_cookie_name", "staff_refresh_cookie_name")
    @classmethod
    def _cookie_name_is_a_safe_cookie_token(cls, v: str, info) -> str:
        # Cookie names are token-valued (RFC 6265 token grammar): separators
        # and whitespace would silently truncate the name at the first
        # illegal byte and both portals would start reading a DIFFERENT
        # cookie than the one they set. Checked per field in EVERY
        # environment; the cross-portal inequality lives in the model
        # validator below, which is the first point both names exist.
        if not v or not re.fullmatch(r"[A-Za-z0-9_!#$%&'*+.^`|~-]+", v):
            raise ValueError(f"{info.field_name} must be a non-empty RFC 6265 cookie token")
        return v

    @model_validator(mode="after")
    def _cookie_names_and_domain_are_portal_safe(self) -> Settings:
        # PR-71 review F4, enforced in EVERY environment (not only
        # production): two portals sharing one cookie name means whichever
        # portal sets the cookie last silently kills the other portal's
        # refresh family. A dot-prefixed cookie_domain makes both cookies
        # visible on every subdomain, so there the inequality is the only
        # thing keeping the two refresh families apart; the error names that
        # deployment hazard explicitly.
        if self.refresh_cookie_name == self.staff_refresh_cookie_name:
            if self.cookie_domain.startswith("."):
                raise ValueError(
                    "cookie_domain is dot-prefixed, so the participant and staff refresh cookies "
                    "are visible platform-wide; refresh_cookie_name and staff_refresh_cookie_name "
                    "must differ or the two portals overwrite each other's refresh family"
                )
            raise ValueError(
                "refresh_cookie_name and staff_refresh_cookie_name must differ: the participant "
                "and staff refresh families must never share one cookie"
            )
        return self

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
    # Exact CORS allow-list entries, comma-separated for more. The dev
    # default covers BOTH dev origins (REM-002 review M-16): the participant
    # dev server (5173) and the staff dev server (vite.config.staff.ts, 5174)
    # — without 5174, every POST /v1/auth/refresh from the staff dev console
    # 403s on the CSRF/origin check and the session silently dies on reload.
    # The 127.0.0.1 spelling of the staff port is included too (reviewer
    # follow-up on M-17): cookies ignore ports, so the documented way to run
    # the two dev consoles without their bhctf_refresh cookies overwriting
    # each other is different HOSTS — participant on localhost:5173, staff on
    # 127.0.0.1:5174 — and that origin must pass the CSRF gate as well.
    # Production sets the single deployed origin per process env file.
    frontend_origin: str = "http://localhost:5173,http://localhost:5174,http://127.0.0.1:5174"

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


def _secret_is_placeholder(secret: str) -> bool:
    """True when ``secret`` matches a known insecure default spelling (REM-025).

    Shared by every production secret gate below so the participant root, the
    staff root and the verification root are all held to one rule set; the
    caller names the failed rule without ever embedding the configured value
    (a secret must not be echoed back, even in a startup error).
    """
    normalized = secret.strip().lower()
    return (
        not normalized
        or normalized in _PLACEHOLDER_JWT_SECRETS
        or "change_me" in normalized
        or "changeme" in normalized
        or "replace_me" in normalized
        or "replace-me" in normalized
        # "not-for-production" is the marker every dev/test secret in this
        # repo carries (conftest.py, scripts/run_dev.sh): it lets the gate
        # refuse those spellings in production by RULE instead of by
        # documentation, so a dev default copied into an env file fails the
        # boot instead of silently signing production material (deploy
        # hardening follow-up to PR-71 review F2/D-005 wiring).
        or "not-for-production" in normalized
        or normalized.startswith(("dev-only", "example-", "example_", "placeholder", "your-", "your_"))
    )


def _validate_production_jwt_secret(config: Settings) -> None:
    if (
        config.environment.strip().lower() != "production"
    ):  # inlined twin of is_production() (settings may be unpickled per call)
        return
    # PR-71 review F2/D-005: the SECRETS each process legitimately consumes
    # are held to the placeholder/min-length rule. VERIFICATION_SECRET is
    # required everywhere (every process writes or verifies receipt/flag/
    # audit-chain material). JWT_SECRET is the PARTICIPANT plane's root: the
    # evaluator (keyed outputs on the VERIFICATION chain) and the staff
    # process (signs with JWT_SECRET_STAFF, refresh successors on the staff
    # chain) are exempt via the process marker — demanding the participant
    # root in their env files would preserve the exact cross-plane secret
    # exposure the split removes. An unmarked process keeps the full rule.
    # JWT_SECRET_STAFF is deliberately NOT checked here either: it is the
    # STAFF process's signing root, validated staff-side only
    # (config_staff.validate_staff_production_settings), so the PUBLIC
    # participant process never has to hold it.
    process = os.environ.get(PROCESS_MARKER_ENV, "")
    jwt_required = process not in (EVALUATOR_PROCESS, STAFF_PROCESS)
    checks = [("JWT_SECRET", config.jwt_secret)] if jwt_required else []
    checks.append(("VERIFICATION_SECRET", config.verification_secret))
    for env_name, secret in checks:
        placeholder = _secret_is_placeholder(secret)
        if placeholder or len(secret.encode("utf-8")) < JWT_SECRET_MIN_BYTES:
            # Name the failed rule without ever embedding the configured value
            # (a secret must not be echoed back, even in a startup error): a
            # bare "invalid" forces an operator to guess between the blocklist
            # and the byte floor during an outage-window deployment.
            reason = (
                "it matches a known insecure default"
                if placeholder
                else f"it is shorter than {JWT_SECRET_MIN_BYTES} bytes"
            )
            raise ValueError(
                f"{env_name} configuration is invalid for production: {reason}. "
                "Set a unique random secret of at least "
                f"{JWT_SECRET_MIN_BYTES} bytes (e.g. `openssl rand -base64 48`)."
            )


@lru_cache
def get_settings() -> Settings:
    config = Settings()
    _validate_production_jwt_secret(config)
    return config


settings = get_settings()


def is_production() -> bool:
    """True when the configured environment is production.

    REM-002 review M-12: single normalization point. The JWT gate
    (_validate_production_jwt_secret) always compared case-insensitively
    (``ENVIRONMENT=Production`` enforced the secret floor), while the DSN
    sentinel gates, the profile/CORS production gates and the docs-url gates
    compared exactly — so a capitalized value silently SKIPPED them. Every
    production-conditional now goes through here.
    """
    return settings.environment.strip().lower() == "production"


def cors_origins() -> list[str]:
    return [o.strip() for o in settings.frontend_origin.split(",") if o.strip()]


# Sentinel dev-only values that MUST be overridden in any non-development
# deployment (REM-025).  Startup calls :func:`validate_production_config` and
# refuses to boot when these leak into production, so a misconfigured release
# fails closed rather than silently running on insecure defaults.
# REM-002 Wave 1: the gt/admin URL sentinels moved with their fields — the gt
# DSN is validated in the process-specific staff/evaluator settings and the
# admin DSN in backend/seed.py; only participant-safe fields remain here.
_DEV_ONLY_SENTINELS = {
    "jwt_secret": "dev-only-insecure-secret-replace-me",
    "database_url_app": "postgresql+psycopg://app_api:app_api_dev@127.0.0.1:5434/bughunt",
}

# The exact-URL sentinels above only catch the local-dev defaults. A container
# deployment points the same dev credentials at a different host and port
# (postgres:5432 in docker-compose.yml), so the credential itself is checked:
# parsed and percent-decoded out of the URL, on any host and port. An
# unparseable URL falls back to a raw substring match.
# W23-R1-b M2: every runtime role's dev password is a production sentinel —
# a production boot on ANY of them (participant, staff, evaluator, either GT
# identity) is refused.
_DEV_DB_ROLE_PASSWORDS = {
    "app_api_dev",
    "gt_admin_dev",
    "admin_api_dev",
    "evaluator_app_dev",
    "gt_reader_dev",
    "gt_author_dev",
    "scheduler_dev",
}
_DEV_DB_URL_FIELDS = ("database_url_app",)
# Dev-default GT DSN (pre-split Settings default) — sentinel for the
# process-specific GT settings (validate_gt_dsn_for_production).
_DEV_ONLY_GT_URL_SENTINEL = "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt"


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


# ---------------------------------------------------------------- REM-025 --
def validate_production_config() -> list[str]:
    """Return a list of fail-closed violations for a production environment.

    Empty list = OK to boot.  Non-empty = the caller (app lifespan) must raise
    and refuse to start.  We never silently run a production process on
    development secrets, dev database URLs, or an empty CORS allow-list.

    REM-002 Wave 1 review (W1-R1-a/b MAJOR-1): the pre-split EVALUATOR_SPLIT
    acknowledgment is NOT checked here. The combined gate that required it
    (validate_combined_app_production_config) died with the app/main.py shim
    deleted in Wave 4 and was removed in the Wave 5 legacy cleanup; the
    participant app rejects the variable outright
    (validate_participant_startup), and the staff/evaluator processes hold a
    GT credential BY DESIGN, so requiring the acknowledgment from either
    factory would deadlock the isolated processes in production.
    """
    violations: list[str] = []
    if not is_production():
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
    return violations


def validate_app_dsn_for_production(url: str, *, process_name: str) -> list[str]:
    """Fail-closed production checks for a process-specific app DSN (W23-R1-a
    MAJOR M1 / W23-R1-b M2): same sentinel logic as the GT side. Pure function
    taking the URL as an argument."""
    violations: list[str] = []
    if not is_production():
        return violations
    if url == _DEV_ONLY_SENTINELS["database_url_app"]:
        violations.append(
            f"{process_name}: database_url_app is still the dev-only default; override it for production."
        )
    credential = _url_credential(url)
    if credential in _DEV_DB_ROLE_PASSWORDS or any(f":{p}@" in url for p in _DEV_DB_ROLE_PASSWORDS):
        violations.append(
            f"{process_name}: database_url_app still uses a dev-only database role password; override it for production."
        )
    return violations


def _dsn_role(url: str) -> str:
    """Return the username/role of a DSN (percent-decoded), or '' when
    unparseable. W23-R2-a M1: decoding matters because a percent-encoded
    username must still compare equal to the pinned role."""
    try:
        username = urlsplit(url).username or ""
    except ValueError:
        return ""
    return unquote(username)


def dsn_has_identity_override(url: str) -> bool:
    """True when the DSN query string carries user/username — psycopg lets a
    ``?user=`` parameter override the connect role, which would silently
    bypass role pinning (W23-R2-a M1). Such DSNs are rejected outright by the
    identity-pinned entrypoints.

    REM-002 review L-8: a ``role=`` token inside ``?options=-c role=...``
    overrides the session role the same way (SET ROLE at connect time) and is
    rejected too — defense in depth; exploiting it also needs role
    membership the bootstrap never grants. The libpq LONG form
    (``options=--role=...``, reviewer-verified honored by the server) is
    rejected as well. Ordinary libpq options (e.g. ``options=-c
    timezone=UTC`` in every test DSN) stay allowed.
    """
    try:
        query = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    except ValueError:
        return True  # unparseable query: fail closed
    if any(key.lower() in ("user", "username") for key, _value in query):
        return True
    for key, value in query:
        if key.lower() == "options" and re.search(r"(?:^|\s)(?:-c\s*role|--role)\s*=", value.strip(), re.IGNORECASE):
            return True
    return False


def validate_gt_dsn_for_production(url: str, *, process_name: str) -> list[str]:
    """Fail-closed production checks for a process-specific GT DSN.

    REM-002 Wave 1 review (W1-R1-b MAJOR-3): the pre-split config validated
    the GT DSN against dev sentinels; that check moved here (NOT onto the
    shared participant-safe Settings) so the staff/evaluator processes keep
    refusing production boots on the dev-only GT credential. Pure function —
    takes the URL as an argument; the participant app never calls it and no
    GT field is added to the shared Settings object.
    """
    violations: list[str] = []
    if not is_production():
        return violations
    if url == _DEV_ONLY_GT_URL_SENTINEL:
        violations.append(f"{process_name}: database_url_gt is still the dev-only default; override it for production.")
    credential = _url_credential(url)
    if credential in _DEV_DB_ROLE_PASSWORDS or any(f":{p}@" in url for p in _DEV_DB_ROLE_PASSWORDS):
        violations.append(
            f"{process_name}: database_url_gt still uses a dev-only database role password; override it for production."
        )
    return violations


# --- REM-002 Wave 1: participant fail-closed startup checks -----------------
#
# The participant app runs these in its lifespan in EVERY environment (no dev
# bypass). Any violation raises RuntimeError at startup so uvicorn exits
# nonzero. Violation messages carry variable/module/route NAMES only — never
# values — so a misconfigured boot cannot leak the secret it is refusing.

# (a) Forbidden environment variable names: the participant process must not
# even carry GT credentials or the legacy acknowledgment bypass. Exact names
# plus token-boundary GT matches (DATABASE_URL_GT, GT_*, *_GT_*) and
# GROUND_TRUTH_* spellings — see _forbidden_env_violations for the precise
# matcher (a bare substring match would false-positive on TARGET/PGTZ). The
# scan covers BOTH os.environ and the dotenv file pydantic-settings reads
# (.env in the process cwd), so a stale dev .env cannot smuggle a GT
# credential past the check (PR final review R1 MINOR-2).
FORBIDDEN_PARTICIPANT_ENV_EXACT = (
    "DATABASE_URL_GT",
    "DATABASE_URL_ADMIN",
    "EVALUATOR_SPLIT",
    "GT_ADMIN_PASSWORD",
    "GT_READER_PASSWORD",
    "GT_AUTHOR_PASSWORD",
    # Review-audit round 1: the shared Settings ALSO carries the staff
    # portal's signing root, and the token-boundary GT/GROUND_TRUTH scan
    # below cannot see it. A stale combined env file on the participant
    # systemd unit (the exact mistake the GT scan catches for GT roots)
    # would otherwise silently hand the public-origin process the staff
    # signing root.
    "JWT_SECRET_STAFF",
    "JWT_SECRET_STAFF_ROTATED",
)

# (b) Modules that must never be loaded in a participant process (checked in
# sys.modules AFTER the app is created, so the check covers the full import
# graph the factory pulled in). app.config_staff / app.config_evaluator are
# the GT/staff settings surfaces (spec §6: keep gt_reader and gt_author
# settings out of anything the participant app imports) — PR final R3: the
# docstring on config_staff claimed this was enforced; now it actually is.
FORBIDDEN_PARTICIPANT_MODULES = (
    "app.db_gt",
    "app.config_staff",
    "app.config_evaluator",
    "app.gt_authoring",
    "app.routers.admin",
    "app.routers.admin_levels",
    "app.routers.admin_malpractice",
    "app.routers.review",
    "app.routers.workspace_admin",
    "app.routers.execution_admin",
    "app.evaluator",
    "app.evaluator_level",
    "app.models_gt",
)

# (c) Route path prefixes/tuples that must not be registered on the
# participant app (spec §4.3: staff paths 404 by construction, never 401/403).
FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES = (
    "/v1/admin",
    "/v1/review",
    "/v1/ops",
    "/v1/testing",
)
FORBIDDEN_PARTICIPANT_ROUTES = {
    # Amendment 1: the job cancel route belongs to the staff execution surface.
    ("POST", "/v1/execution/jobs/{job_id}/cancel"),
    # PR final R3 (reviewer 2 F-1): the organizer/admin step-up signature that
    # releases feedback is a STAFF operation — it lives in execution_admin.py
    # (staff app only). Exact tuple so a regression re-adding it to the
    # participant router fails the startup scan (it sits under /v1/execution,
    # which no forbidden PREFIX covers).
    ("POST", "/v1/execution/submissions/{submission_id}/official-run-signature"),
    # PR final R3 (reviewer 2 F-2): admin-only staff registration is staff-app
    # only; the participant auth router keeps the shared login/refresh/logout/
    # step-up families.
    ("POST", "/v1/auth/register"),
}


def is_forbidden_participant_env(name: str) -> bool:
    """True when ``name`` may not be present in a participant process.

    Token-boundary match (W1-R1-a MINOR-3/4, W1-R1-b MINOR-4): a bare
    substring test ("GT" in upper) false-positives on innocent names like
    PGTARGETSESSIONATTRS, TARGET or PGTZ. Splitting on non-alphanumerics
    matches DATABASE_URL_GT / GT_* / *_GT_* exactly, and GROUND_TRUTH_*
    spellings are matched explicitly.
    """
    upper = name.upper()
    tokens = {t for t in re.split(r"[^A-Z0-9]+", upper) if t}
    return name in FORBIDDEN_PARTICIPANT_ENV_EXACT or "GT" in tokens or "GROUND_TRUTH" in upper


def _dotenv_variable_names(path: str = ".env") -> list[str]:
    """Names (never values) defined in the dotenv file pydantic-settings reads.

    The shared ``Settings`` and the process-specific staff/evaluator settings
    all use ``env_file=".env"`` resolved against the process cwd. A stale dev
    ``.env`` carrying a GT DSN would otherwise reach pydantic-settings without
    ever appearing in ``os.environ``, so the participant fail-closed check
    scans the SAME file's variable names (PR final review R1 MINOR-2: no
    dotenv blind spot). Only KEY names are extracted — values are never read,
    so a refusal message can never echo a credential.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return []
    names: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", stripped)
        if match:
            names.append(match.group(1))
    return names


def _forbidden_env_violations() -> list[str]:
    violations: list[str] = []
    for name in sorted(os.environ):
        if is_forbidden_participant_env(name):
            violations.append(f"forbidden environment variable present: {name}")
    # Dotenv channel (PR final review R1 MINOR-2): pydantic-settings merges
    # .env into Settings independently of os.environ, so the fail-closed
    # check must scan the file's variable names too. Over-blocking is the
    # safe failure here: the operator removes the stale variable.
    for name in _dotenv_variable_names():
        if is_forbidden_participant_env(name):
            violations.append(f"forbidden variable defined in .env (dotenv channel): {name}")
    return violations


def iter_route_signatures(app) -> list[tuple[str, str]]:
    """Materialize every registered (method, path) signature on a FastAPI app.

    FastAPI >= 0.165 mounts ``include_router`` results lazily
    (``_IncludedRouter``), so naively walking ``app.routes`` sees include
    containers instead of paths and a route-registry security check would
    pass vacuously. This resolves lazy includes (and stays compatible with
    eager-route FastAPI versions) and also reports websockets as
    ``("WS", path)``. Used by ``validate_participant_startup`` and the
    process-isolation tests. PR-R3: websocket signatures carry the
    ``include_router`` prefix (the served path) on every FastAPI version.
    """
    from starlette.routing import WebSocketRoute

    signatures: list[tuple[str, str]] = []

    def _walk(routes, prefix: str = "", include_prefix: str = "") -> None:
        for route in routes:
            effective = getattr(route, "effective_candidates", None)
            if effective is not None:  # lazy include container (FastAPI >= 0.165)
                # PR-R3 (WS prefix): the container knows the include_router
                # prefix; websocket candidates surface with an EMPTY ``path``
                # and only the unprefixed original_route, so the prefix must
                # be composed here or the reported signature is NOT the served
                # path (and the fail-closed prefix scan goes blind to
                # privileged WS paths declared inside included routers).
                container = getattr(route, "include_context", None)
                inc_prefix = getattr(container, "prefix", None) or ""
                _walk(effective(), prefix, inc_prefix)
                continue
            original = getattr(route, "original_route", None)
            target = original if original is not None else route
            own_path = getattr(route, "path", None)
            fallback_path = getattr(target, "path", None)
            if own_path:
                # HTTP candidates under lazy includes already carry the
                # include prefix in ``path`` (as do eager-version routes).
                path = own_path
            elif fallback_path is not None:
                # Empty own path: the websocket lazy-include shape — compose
                # the include prefix so the signature equals the served path.
                path = (include_prefix or "") + fallback_path
            else:
                continue
            full_path = prefix + path
            # Mounts (sub-applications) are recursed with their prefix so a
            # privileged route mounted under ANY prefix is still reported
            # (W1-R1-a MAJOR-2: the scan must not be blind to Mount).
            mounted_routes = getattr(route, "routes", None) or getattr(target, "routes", None)
            if mounted_routes is not None and not isinstance(target, WebSocketRoute):
                _walk(mounted_routes, full_path)
                continue
            if isinstance(target, WebSocketRoute):
                signatures.append(("WS", full_path))
                continue
            for method in sorted(getattr(target, "methods", None) or ()):
                signatures.append((method, full_path))

    _walk(app.routes)
    return signatures


def iter_nonstandard_route_objects(app) -> list[str]:
    """Flag any route-list entry that is NOT a plain HTTP/WebSocket route.

    W1-R2-a MAJOR-2: after unwrapping lazy include containers
    (``effective_candidates``) and ``original_route`` wrappers, the ONLY
    legitimate scalar entries on these apps are ``starlette.routing.Route``,
    ``fastapi.routing.APIRoute`` and ``starlette.routing.WebSocketRoute``.
    Anything else — ``Mount`` (top-level or nested INSIDE an included
    router), ``Host``, a bare ``Router`` or an opaque ASGI app — is a
    structurally suspicious surface for the fail-closed participant check
    (spec §4.3) and is reported here by type + path.
    """
    from fastapi.routing import APIRoute
    from starlette.routing import Route, WebSocketRoute

    allowed = (Route, APIRoute, WebSocketRoute)
    anomalies: list[str] = []

    def _walk(routes) -> None:
        for route in routes:
            effective = getattr(route, "effective_candidates", None)
            if effective is not None:
                _walk(effective())
                continue
            target = getattr(route, "original_route", None)
            if target is None:
                target = route
            if not isinstance(target, allowed):
                label = getattr(route, "path", None) or getattr(target, "path", None) or "<no path>"
                anomalies.append(f"{type(target).__name__}({label})")
            sub = getattr(target, "routes", None)
            if sub is not None:
                _walk(sub)

    _walk(app.routes)
    return anomalies


def validate_participant_startup(app=None) -> list[str]:
    """Return participant-app startup violations (empty list = OK to boot).

    Checks (a) forbidden environment names always; (b) forbidden loaded
    modules and (c) the route registry when ``app`` (the created FastAPI
    instance) is passed. The participant lifespan raises on any violation.
    """
    violations: list[str] = list(_forbidden_env_violations())
    if app is not None:
        for module_name in FORBIDDEN_PARTICIPANT_MODULES:
            if module_name in sys.modules:
                violations.append(f"privileged module loaded in participant process: {module_name}")
        # Prefix forms (W1-R1-a MINOR-5): any admin-prefixed router module
        # (admin, admin_levels, admin_malpractice, future admin_gt, ...) and
        # any evaluator-prefixed module (evaluator, evaluator_level, future
        # evaluator_* helpers) are equally forbidden, matching the documented
        # FORBIDDEN module families in ARCHITECTURE.md.
        already = set(violations)
        for module_name in sorted(sys.modules):
            if module_name.startswith(("app.routers.admin", "app.evaluator")) and (
                f"privileged module loaded in participant process: {module_name}" not in already
            ):
                violations.append(f"privileged module loaded in participant process: {module_name}")
        for anomaly in iter_nonstandard_route_objects(app):
            violations.append(f"non-standard route object on participant app (mount/sub-application?): {anomaly}")
        for method, path in iter_route_signatures(app):
            if any(path.startswith(prefix) for prefix in FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES):
                violations.append(f"privileged route registered on participant app: {path}")
            if (method, path) in FORBIDDEN_PARTICIPANT_ROUTES:
                violations.append(f"staff route registered on participant app: {method} {path}")
    return violations
