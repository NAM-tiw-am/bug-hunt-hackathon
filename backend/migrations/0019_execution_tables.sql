-- 0019_execution_tables.sql: v3.6 §10-§13 execution control plane + §8 artifact
-- store + §12.9 advisory registry (forward-only expand migration; §15.3 step 1).
-- All queue-time/lease/expiry arithmetic runs on the PostgreSQL clock
-- (clock_timestamp() via db_now), following the migration-0012 jobs pattern.
-- Tables used only by the optional laptop tier (O18) or interactive terminal
-- (O9) are created now but stay dormant behind their feature flags.

-- ===== §12.2 worker registry (created now; O18 uses it later) =====
CREATE TABLE IF NOT EXISTS app.execution_workers (
    worker_id              TEXT PRIMARY KEY,
    -- 'fallback' is the required isolated VPS VM; 'laptop' rows are O18-only.
    vm_role                VARCHAR(12) NOT NULL CHECK (vm_role IN ('laptop', 'fallback')),
    certificate_fingerprint TEXT NOT NULL DEFAULT '',
    auth_version           BIGINT NOT NULL DEFAULT 1,
    architecture           TEXT NOT NULL DEFAULT '',
    cpu_model              TEXT NOT NULL DEFAULT '',
    cpu_cores              INTEGER,
    ram_bytes              BIGINT,
    free_disk_bytes        BIGINT,
    runtime                TEXT NOT NULL DEFAULT '',
    -- enrolled | staging | ready | busy | draining | unavailable | quarantined | revoked (§12.2)
    compute_state          VARCHAR(16) NOT NULL DEFAULT 'enrolled'
        CHECK (compute_state IN ('enrolled','staging','ready','busy','draining','unavailable','quarantined','revoked')),
    execution_slots        INTEGER NOT NULL DEFAULT 0 CHECK (execution_slots >= 0),
    -- Worker self-reported readiness never grants trust: readiness is derived
    -- from organizer verification + canaries (§11.4), modeled in capabilities.
    no_inference_attested  BOOLEAN NOT NULL DEFAULT false,
    last_heartbeat_at      TIMESTAMPTZ,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Per-worker toolchain capability records (§12.2 advertisement + verification).
CREATE TABLE IF NOT EXISTS app.execution_worker_capabilities (
    worker_id          TEXT NOT NULL REFERENCES app.execution_workers (worker_id),
    toolchain_key      TEXT NOT NULL,
    image_digest       TEXT NOT NULL DEFAULT '',
    image_size_bytes   BIGINT,
    benchmark_seconds  DOUBLE PRECISION,
    verified           BOOLEAN NOT NULL DEFAULT false,
    last_canary_at     TIMESTAMPTZ,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (worker_id, toolchain_key)
);

-- ===== §12.3 toolchain profiles (versioned manifests; not schedulable until complete) =====
CREATE TABLE IF NOT EXISTS app.toolchain_profiles (
    toolchain_profile_id  TEXT PRIMARY KEY,
    toolchain_id          TEXT NOT NULL,
    architecture          TEXT NOT NULL DEFAULT 'x86_64',
    -- Pinned digests are PRE-STAGING INPUTS (§15.2): NULL until the organizer
    -- records a real measured digest. A NULL digest profile can never be
    -- dispatched (no invented values, §0).
    base_image_digest     TEXT,
    base_image_digest_verified BOOLEAN NOT NULL DEFAULT false,
    dependency_image_digest TEXT,
    official_test_bundle_digest TEXT,
    public_test_bundle_digest  TEXT,
    command_template      TEXT NOT NULL DEFAULT '',
    env_allowlist         JSONB NOT NULL DEFAULT '[]'::jsonb,
    allowed_commands      JSONB NOT NULL DEFAULT '[]'::jsonb,
    hardware_class        TEXT NOT NULL DEFAULT 'fallback-vm',
    resources             JSONB NOT NULL DEFAULT '{"cpu": 1, "ram_bytes": 1073741824, "pids": 128}'::jsonb,
    wall_limit_official_s INTEGER NOT NULL DEFAULT 60,
    wall_limit_practice_s INTEGER NOT NULL DEFAULT 10,
    -- draft | ready | quarantined: 'draft' profiles are never schedulable (§12.3).
    status                VARCHAR(12) NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','ready','quarantined')),
    config_digest         VARCHAR(64) NOT NULL DEFAULT '',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_toolchain_profiles_status ON app.toolchain_profiles (status);

-- Seed the two required profiles as DRAFT placeholders: digests are recorded
-- by pre-staging (§15.2 steps 1-4), never invented here.
INSERT INTO app.toolchain_profiles (toolchain_profile_id, toolchain_id, architecture, hardware_class, status, config_digest)
VALUES
    ('node20', 'node20', 'x86_64', 'fallback-vm', 'draft', ''),
    ('python312', 'python312', 'x86_64', 'fallback-vm', 'draft', '')
ON CONFLICT (toolchain_profile_id) DO NOTHING;

-- Seed the fallback VM worker row (§13.1): capacity starts unhealthy until
-- the runner's first heartbeat arrives (no fabricated green lights).
INSERT INTO app.execution_workers (worker_id, vm_role, compute_state, execution_slots, no_inference_attested)
VALUES ('fallback-vm', 'fallback', 'enrolled', 1, true)
ON CONFLICT (worker_id) DO NOTHING;

-- ===== §10.2 execution sessions (command contexts; one active per team) =====
CREATE TABLE IF NOT EXISTS app.execution_sessions (
    session_id        UUID PRIMARY KEY,
    event_id          UUID NOT NULL REFERENCES app.events (id),
    team_id           UUID NOT NULL REFERENCES app.teams (id),
    workspace_id      UUID REFERENCES app.workspace_state (workspace_id),
    level_no          INTEGER NOT NULL CHECK (level_no BETWEEN 1 AND 4),
    created_by        UUID NOT NULL REFERENCES app.users (id),
    auth_version      BIGINT NOT NULL DEFAULT 1,
    write_epoch       BIGINT NOT NULL DEFAULT 1,
    -- queued | active | closed | destroyed (§10.2: admission may be queued; a
    -- context holds no execution capacity while idle)
    state             VARCHAR(12) NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued','active','closed','destroyed')),
    toolchain_profile_id TEXT REFERENCES app.toolchain_profiles (toolchain_profile_id),
    workspace_watermark BIGINT NOT NULL DEFAULT 0,
    workspace_digest  TEXT NOT NULL DEFAULT '',
    lease_id          UUID,
    worker_id         TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_activity_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- At most ONE active/queued command context per team (§3, §10.2, §11.2).
CREATE UNIQUE INDEX IF NOT EXISTS uq_execution_sessions_one_per_team
    ON app.execution_sessions (team_id) WHERE state IN ('queued', 'active');
CREATE INDEX IF NOT EXISTS ix_execution_sessions_team ON app.execution_sessions (team_id, state);

-- ===== §10.0 bounded practice command allowlist (per challenge) =====
CREATE TABLE IF NOT EXISTS app.challenge_commands (
    id                   UUID PRIMARY KEY,
    challenge_version_id UUID NOT NULL REFERENCES app.challenge_versions (id),
    command_key          TEXT NOT NULL,
    display_name         TEXT NOT NULL DEFAULT '',
    -- Pre-defined template only: the participant selects a command; the server
    -- never accepts a free-form command string (§10.0).
    command_template     TEXT NOT NULL,
    toolchain_profile_id TEXT REFERENCES app.toolchain_profiles (toolchain_profile_id),
    cwd                  TEXT NOT NULL DEFAULT '/',
    output_policy        JSONB NOT NULL DEFAULT '{}'::jsonb,
    enabled              BOOLEAN NOT NULL DEFAULT true,
    created_by           UUID,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (challenge_version_id, command_key)
);

-- ===== §12.4/§10.4 execution jobs =====
CREATE TABLE IF NOT EXISTS app.execution_jobs (
    job_id             UUID PRIMARY KEY,
    event_id           UUID NOT NULL REFERENCES app.events (id),
    submission_id      UUID REFERENCES app.submissions (id),
    session_id         UUID REFERENCES app.execution_sessions (session_id),
    team_id            UUID REFERENCES app.teams (id),
    workspace_id       UUID REFERENCES app.workspace_state (workspace_id),
    workspace_watermark BIGINT NOT NULL DEFAULT 0,
    artifact_digest    TEXT NOT NULL DEFAULT '',
    toolchain_profile_id TEXT REFERENCES app.toolchain_profiles (toolchain_profile_id),
    command_digest     TEXT NOT NULL DEFAULT '',
    command_spec       JSONB,
    -- official_deterministic | practice_command | artifact_verification
    task_type          VARCHAR(28) NOT NULL
        CHECK (task_type IN ('official_deterministic','practice_command','artifact_verification')),
    priority_class     VARCHAR(28) NOT NULL
        CHECK (priority_class IN ('P0_CORE','P1_OFFICIAL_DETERMINISTIC','P2_PRACTICE')),
    input_reference    TEXT NOT NULL DEFAULT '',
    expected_output_schema JSONB,
    -- queued -> dispatched -> running -> result_received -> accepted | stale | failed | cancelled | needs_review (§12.4)
    status             VARCHAR(16) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','dispatched','running','result_received','accepted','stale','failed','cancelled','needs_review')),
    attempt_count      INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    -- §10.4: default attempt ceiling is four; exhaustion -> needs_review.
    dispatch_expires_at TIMESTAMPTZ,
    pass_label         VARCHAR(8) CHECK (pass_label IN ('pass_a','pass_b')),
    output_policy      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_execution_jobs_queue
    ON app.execution_jobs (priority_class, created_at) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS ix_execution_jobs_active
    ON app.execution_jobs (status) WHERE status IN ('dispatched','running');
CREATE INDEX IF NOT EXISTS ix_execution_jobs_team
    ON app.execution_jobs (team_id, task_type, status);
CREATE INDEX IF NOT EXISTS ix_execution_jobs_submission
    ON app.execution_jobs (submission_id) WHERE submission_id IS NOT NULL;
-- §9 two-pass idempotency: exactly one job per (submission, pass_label).
CREATE UNIQUE INDEX IF NOT EXISTS uq_execution_jobs_pass
    ON app.execution_jobs (submission_id, pass_label)
    WHERE submission_id IS NOT NULL AND pass_label IS NOT NULL;

-- ===== §12.5 leases: at-least-once dispatch, ONE valid active lease per job =====
CREATE TABLE IF NOT EXISTS app.execution_leases (
    lease_id         UUID PRIMARY KEY,
    job_id           UUID NOT NULL REFERENCES app.execution_jobs (job_id),
    attempt_number   INTEGER NOT NULL CHECK (attempt_number >= 1),
    nonce            TEXT NOT NULL,
    worker_id        TEXT,
    -- active | expired | revoked | completed
    state            VARCHAR(12) NOT NULL DEFAULT 'active'
        CHECK (state IN ('active','expired','revoked','completed')),
    lease_expires_at TIMESTAMPTZ NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    renewed_at       TIMESTAMPTZ,
    UNIQUE (job_id, attempt_number)
);
-- §10.4/§12.5: the database permits ONE valid active lease per job.
CREATE UNIQUE INDEX IF NOT EXISTS uq_execution_leases_one_active
    ON app.execution_leases (job_id) WHERE state IN ('active');

-- ===== §12.6 results with attempt + result-validation fields =====
CREATE TABLE IF NOT EXISTS app.execution_results (
    result_id        UUID PRIMARY KEY,
    job_id           UUID NOT NULL REFERENCES app.execution_jobs (job_id),
    attempt_number   INTEGER NOT NULL,
    lease_id         UUID,
    nonce            TEXT NOT NULL DEFAULT '',
    -- accepted | stale | rejected (stale results are retained audit evidence,
    -- they can never overwrite an accepted result, §12.5)
    status           VARCHAR(12) NOT NULL DEFAULT 'accepted'
        CHECK (status IN ('accepted','stale','rejected')),
    exit_code        INTEGER,
    output_text      TEXT NOT NULL DEFAULT '',
    output_truncated BOOLEAN NOT NULL DEFAULT false,
    output_bytes     INTEGER NOT NULL DEFAULT 0,
    structured_result JSONB,
    result_hash      VARCHAR(64) NOT NULL DEFAULT '',
    receipt_payload  JSONB,
    receipt_signature TEXT NOT NULL DEFAULT '',
    validation       JSONB NOT NULL DEFAULT '{}'::jsonb,
    accepted_at      TIMESTAMPTZ,
    received_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, attempt_number)
);

-- ===== §12.4 audited transitions =====
CREATE TABLE IF NOT EXISTS app.execution_job_events (
    id          UUID PRIMARY KEY,
    job_id      UUID NOT NULL REFERENCES app.execution_jobs (job_id),
    from_status VARCHAR(16),
    to_status   VARCHAR(16) NOT NULL,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_execution_job_events_job ON app.execution_job_events (job_id, created_at);

-- ===== §12.6 execution provenance store =====
CREATE TABLE IF NOT EXISTS app.execution_provenance (
    id                  UUID PRIMARY KEY,
    job_id              UUID NOT NULL REFERENCES app.execution_jobs (job_id),
    attempt_number      INTEGER NOT NULL,
    worker_id           TEXT NOT NULL DEFAULT '',
    certificate_fingerprint TEXT NOT NULL DEFAULT '',
    artifact_digest     TEXT NOT NULL DEFAULT '',
    toolchain_profile_digest TEXT NOT NULL DEFAULT '',
    runtime_image_digest TEXT NOT NULL DEFAULT '',
    cache_manifest_hash TEXT NOT NULL DEFAULT '',
    container_config_hash TEXT NOT NULL DEFAULT '',
    started_at          TIMESTAMPTZ,
    ended_at            TIMESTAMPTZ,
    resource_use        JSONB NOT NULL DEFAULT '{}'::jsonb,
    result_schema_version TEXT NOT NULL DEFAULT 'v1',
    canonical_result_hash VARCHAR(64) NOT NULL DEFAULT '',
    receipt_signature   TEXT NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, attempt_number)
);

-- ===== §15.3 output index =====
CREATE TABLE IF NOT EXISTS app.execution_output_index (
    id           UUID PRIMARY KEY,
    job_id       UUID NOT NULL REFERENCES app.execution_jobs (job_id),
    seq          INTEGER NOT NULL CHECK (seq >= 0),
    kind         VARCHAR(16) NOT NULL DEFAULT 'output',
    payload      TEXT NOT NULL DEFAULT '',
    payload_hash VARCHAR(64) NOT NULL DEFAULT '',
    truncated    BOOLEAN NOT NULL DEFAULT false,
    produced_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id, seq)
);

-- ===== §8 content-addressed artifact store =====
CREATE TABLE IF NOT EXISTS app.artifact_objects (
    sha256      VARCHAR(64) PRIMARY KEY,
    compression VARCHAR(8) NOT NULL DEFAULT 'gzip' CHECK (compression IN ('gzip','none')),
    content     BYTEA NOT NULL,
    byte_length BIGINT NOT NULL CHECK (byte_length >= 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- §8 canonical file manifest per frozen submission (one per submission).
CREATE TABLE IF NOT EXISTS app.artifact_manifests (
    submission_id       UUID PRIMARY KEY REFERENCES app.submissions (id),
    manifest            JSONB NOT NULL,
    file_count          INTEGER NOT NULL CHECK (file_count >= 0),
    total_bytes         BIGINT NOT NULL CHECK (total_bytes >= 0),
    canonical_tree_sha  VARCHAR(64) NOT NULL,
    git_tree_sha        VARCHAR(64) NOT NULL DEFAULT '',
    git_commit_sha      VARCHAR(80) NOT NULL DEFAULT '',
    -- true when the git binary was unavailable: manifest-only materialization,
    -- commit derived later (the receipt path never fails on missing git).
    git_commit_pending  BOOLEAN NOT NULL DEFAULT false,
    artifact_sha256     VARCHAR(64) NOT NULL,
    artifact_byte_length BIGINT NOT NULL,
    artifact_ref        TEXT NOT NULL DEFAULT '',
    toolchain_profile_id TEXT REFERENCES app.toolchain_profiles (toolchain_profile_id),
    lock_hash           TEXT NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Append-only materialization attempt audit (§8: retries and races included).
CREATE TABLE IF NOT EXISTS app.artifact_materializations (
    id            UUID PRIMARY KEY,
    submission_id UUID NOT NULL REFERENCES app.submissions (id),
    attempt       INTEGER NOT NULL CHECK (attempt >= 1),
    outcome       VARCHAR(16) NOT NULL CHECK (outcome IN ('frozen','failed','skipped')),
    error_code    TEXT,
    detail        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (submission_id, attempt)
);

CREATE OR REPLACE FUNCTION app.artifact_materializations_append_only() RETURNS trigger AS $fn$
BEGIN
    RAISE EXCEPTION 'artifact_materializations is append-only: % rejected', TG_OP;
END;
$fn$ LANGUAGE plpgsql;
CREATE TRIGGER artifact_materializations_append_only
    BEFORE UPDATE OR DELETE ON app.artifact_materializations
    FOR EACH ROW EXECUTE FUNCTION app.artifact_materializations_append_only();

-- ===== §9 two-pass deterministic judging records =====
CREATE TABLE IF NOT EXISTS app.judging_passes (
    id                 UUID PRIMARY KEY,
    submission_id      UUID NOT NULL REFERENCES app.submissions (id),
    job_id             UUID NOT NULL REFERENCES app.execution_jobs (job_id),
    pass_label         VARCHAR(8) NOT NULL CHECK (pass_label IN ('pass_a','pass_b')),
    exit_code          INTEGER,
    structured_result  JSONB,
    output_hash        VARCHAR(64) NOT NULL DEFAULT '',
    -- reproducibility record (§9 step 7-9)
    image_digest       TEXT NOT NULL DEFAULT '',
    test_bundle_digest TEXT NOT NULL DEFAULT '',
    container_config_hash TEXT NOT NULL DEFAULT '',
    started_at         TIMESTAMPTZ,
    ended_at           TIMESTAMPTZ,
    timing             JSONB NOT NULL DEFAULT '{}'::jsonb,
    receipt_signature  TEXT NOT NULL DEFAULT '',
    accepted_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (submission_id, pass_label)
);

CREATE TABLE IF NOT EXISTS app.judging_verdicts (
    submission_id      UUID PRIMARY KEY REFERENCES app.submissions (id),
    verdict            VARCHAR(16) NOT NULL CHECK (verdict IN ('pass','fail','needs_review')),
    per_test           JSONB NOT NULL DEFAULT '{}'::jsonb,
    points             INTEGER NOT NULL DEFAULT 0,
    pass_a_id          UUID REFERENCES app.judging_passes (id),
    pass_b_id          UUID REFERENCES app.judging_passes (id),
    agreement          BOOLEAN NOT NULL DEFAULT false,
    -- Feedback releases only after both passes AND an independent reviewer
    -- signature (§13.3).
    feedback_released  BOOLEAN NOT NULL DEFAULT false,
    review_signature   TEXT NOT NULL DEFAULT '',
    recorded_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ===== §13.2 fallback capacity state machine (global + per toolchain key) =====
CREATE TABLE IF NOT EXISTS app.execution_capacity_state (
    scope           VARCHAR(14) NOT NULL CHECK (scope IN ('global','toolchain_key')),
    scope_key       TEXT NOT NULL DEFAULT '',
    state           VARCHAR(14) NOT NULL DEFAULT 'unavailable'
        CHECK (state IN ('normal','degraded','fallback','unavailable')),
    reason          TEXT NOT NULL DEFAULT '',
    laptop_capacity_slots INTEGER NOT NULL DEFAULT 0,
    fallback_healthy BOOLEAN NOT NULL DEFAULT false,
    last_transition_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (scope, scope_key)
);

-- ===== §12.9 advisory provider registry (fixed organizer-owned endpoints) =====
CREATE TABLE IF NOT EXISTS app.advisory_provider_registry (
    provider_account_id TEXT PRIMARY KEY,
    provider         TEXT NOT NULL,
    model            TEXT NOT NULL,
    api_version      TEXT NOT NULL DEFAULT '',
    base_url         TEXT NOT NULL,
    approved         BOOLEAN NOT NULL DEFAULT false,
    approval_id      TEXT NOT NULL DEFAULT '',
    approval_date    TIMESTAMPTZ,
    max_rpm          INTEGER NOT NULL DEFAULT 0,
    max_rpd          INTEGER NOT NULL DEFAULT 0,
    max_tpm          INTEGER NOT NULL DEFAULT 0,
    max_tpd          INTEGER NOT NULL DEFAULT 0,
    payload_policy   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ===== §12.9 durable advisory queue (dormant while flagged off) =====
CREATE TABLE IF NOT EXISTS app.advisory_jobs (
    advisory_job_id  UUID PRIMARY KEY,
    submission_id    UUID NOT NULL REFERENCES app.submissions (id),
    artifact_digest  TEXT NOT NULL DEFAULT '',
    payload_hash     VARCHAR(64) NOT NULL DEFAULT '',
    rubric_hash      VARCHAR(64) NOT NULL DEFAULT '',
    provider_account_id TEXT REFERENCES app.advisory_provider_registry (provider_account_id),
    provider_model_profile TEXT NOT NULL DEFAULT '',
    prompt_template_hash VARCHAR(64) NOT NULL DEFAULT '',
    output_schema_version TEXT NOT NULL DEFAULT 'v1',
    nonce            TEXT NOT NULL DEFAULT '',
    attempt_number   INTEGER NOT NULL DEFAULT 0 CHECK (attempt_number >= 0),
    lease_expires_at TIMESTAMPTZ,
    -- queued | running | retry_wait | accepted_advisory | rejected | stale | cancelled | needs_human (§12.9)
    state            VARCHAR(18) NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued','running','retry_wait','accepted_advisory','rejected','stale','cancelled','needs_human')),
    provider_request_id TEXT NOT NULL DEFAULT '',
    actual_model_response TEXT NOT NULL DEFAULT '',
    accepted_result_hash VARCHAR(64) NOT NULL DEFAULT '',
    review_state     VARCHAR(16) NOT NULL DEFAULT '',
    input_bytes      INTEGER NOT NULL DEFAULT 0,
    output_bytes     INTEGER NOT NULL DEFAULT 0,
    next_attempt_at  TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_advisory_jobs_state ON app.advisory_jobs (state, next_attempt_at);

-- ===== §12.9 budget counters + circuit breaker =====
CREATE TABLE IF NOT EXISTS app.advisory_budget (
    provider_account_id TEXT PRIMARY KEY REFERENCES app.advisory_provider_registry (provider_account_id),
    rpm_counter      INTEGER NOT NULL DEFAULT 0,
    rpd_counter      INTEGER NOT NULL DEFAULT 0,
    tpm_counter      INTEGER NOT NULL DEFAULT 0,
    tpd_counter      INTEGER NOT NULL DEFAULT 0,
    window_reset_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- closed | open | half_open
    circuit_state    VARCHAR(10) NOT NULL DEFAULT 'closed'
        CHECK (circuit_state IN ('closed','open','half_open')),
    circuit_opened_at TIMESTAMPTZ,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ===== grants (pattern of 0017/0018) =====
GRANT ALL ON app.execution_workers, app.execution_worker_capabilities, app.toolchain_profiles,
    app.execution_sessions, app.challenge_commands, app.execution_jobs, app.execution_leases,
    app.execution_results, app.execution_job_events, app.execution_provenance, app.execution_output_index,
    app.artifact_objects, app.artifact_manifests, app.artifact_materializations,
    app.judging_passes, app.judging_verdicts, app.execution_capacity_state,
    app.advisory_provider_registry, app.advisory_jobs, app.advisory_budget
    TO app_api, gt_admin, scheduler;
