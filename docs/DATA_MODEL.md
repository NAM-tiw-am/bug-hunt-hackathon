Status: describes the implementation as of 2026-12-05 (migrations 0001 through 0035 included; v3.6 tables added 2026-11-30, DB-4 hardening Wave 3 - gt constraint hardening and tenant-scoped email - landed through 0031 on 2026-12-04, the audit F-027 login-probe index 0032 same day, and the DB-4 completion migration 0033 (submission idempotency replay key event-scoped, PR-75 fresh-context review F-5) on 2026-12-05; the DB-4 files were renumbered to 0030-0032 because the origin/main merge consumed the 0026-0029 slots)

# Data Model

Source of truth: the ordered SQL files in `backend/migrations/`, applied by `scripts/migrate.sh` as the database owner (`pgadmin`). ORM mirrors live in `backend/app/models_app.py` and `models_gt.py`; handlers mostly use raw SQL through `sqlalchemy.text`. Column notes below list only constraints/defaults that matter for behavior; every table also has standard `created_at TIMESTAMPTZ DEFAULT now()` unless stated.

## 1. Migration approach

- Versioned plain SQL files in `backend/migrations/`, applied in filename order by `scripts/migrate.sh`. `app.schema_migrations (filename PRIMARY KEY, applied_at)` records what ran; applied files are skipped, `ON_ERROR_STOP=1` aborts on failure. Rationale recorded in `scripts/gen_initial_migration.py` (ADR-018): transparent, reviewable SQL over an ORM-autogenerate black box, expand/contract style.
- Migrations always run as `PGUSER=pgadmin` (database owner). Runtime roles (`app_api`, `gt_admin`) never migrate; DDL grants are established by `scripts/dev_db.sh` plus migration ownership.
- The migration sequence is `0001_init.sql`, `0002_score_ledger_immutable.sql`, `0003_four_level_flow.sql`, `0004_stage_ordinal_unique.sql`, `0005_ground_truth_flag_keys.sql`, `0005_ledger_award_unique.sql`, `0006_remove_legacy_account_tokens.sql`, `0007_remove_account_status.sql`, `0008_drop_team_status.sql`, `0009_scoring_pipeline.sql`, `0010_gt_bug_level.sql`, `0011_stage_results_publication.sql`, `0012_jobs_lease_owner.sql`, `0013_artifact_status_check.sql`, `0014_feature_flags.sql`, `0015_malpractice_and_incidents.sql` (upstream PR #64), and the v3.6 migrations `0017_workspace_tables.sql`, `0018_submission_fence.sql`, `0019_execution_tables.sql`, followed by `0020_artifact_quota_cleanup.sql`, `0021_audit_chain_hash_algo.sql`, `0022_stage_duration_minutes.sql`, `0023_ledger_truncate_guard.sql`, `0024_app_api_grant_normalize.sql`, `0025_event_scoped_flow_uniqueness.sql` (the event-scoped state keys), then origin/main's `0026_level_artifact_scoring.sql`, `0027_submission_ticket_result_bounds.sql`, `0028_audit_action_prefix_index.sql`, `0029_level_ticket_results.sql`, and finally the DB-4 files `0030_db4_constraint_hardening.sql`, `0031_db4_tenant_scoped_email.sql`, `0032_users_login_email_probe_index.sql` (authored as 0027/0028 on base 9ed58cad, renumbered to 0029/0030 for audit F-003, then to 0030-0032 because the origin/main merge consumed the 0026-0029 slots; never applied under an older name on any shared chain, so no applied history was rewritten - see MIGRATION_RUNBOOK), completed by `0033_submissions_idempotency_event_scope.sql` (event-scopes the submission idempotency replay key to `(event_id, author_id, idempotency_key)` - PR-75 fresh-context review F-5) `0034_challenge_commands_created_by_fk.sql` (the Q6 `fk_challenge_commands_created_by`, split out of 0031 by the review round 2 one-concern-per-migration rule) and `0035_user_active_event.sql` (the Q3 explicit active-event selection table, review round 3 M3). The two `0005_*` files are separate, filename-tracked migrations and run in lexicographic filename order; the 0016 slot is deliberately empty because the v3.6 files were renumbered from their authored 0015/0016/0017 numbers after upstream 0015 landed (filename-tracked in `app.schema_migrations`, so the gap is harmless - see `docs/BEYOND_SPEC.md`). The seed script (`backend/seed.py`) is data, not DDL, and is dev/test-only.

## 2. Schema `app` (71 migration-created live tables as of migration 0035 - 0033 replaces the submissions idempotency unique constraint, 0034 adds the challenge_commands created_by FK, 0035 creates `app.participant_event_selections` - plus the runner's `app.schema_migrations` tracking table (72 rows in pg_tables, catalog-verified) — 44 live at 0015 (46 created minus the two tables dropped by 0006), +4 by 0017 workspace, +20 by 0019 execution, +1 by 0026 `submission_ticket_results`, +1 by 0029 `level_ticket_results`; participant/admin domain)

Readable and writable by `app_api` and `gt_admin`.

### Identity and access

- `users`: `id UUID PK`, `tenant_id FK`, `email VARCHAR(320)` (since 0031 uniqueness is tenant-scoped: `ix_app_users_tenant_email` UNIQUE `(tenant_id, lower(email))` replaced the global `ix_app_users_email`; the same email may exist per tenant), `name`, `role VARCHAR(20)` (participant | reviewer | organizer | admin), `password_hash VARCHAR(256)` nullable (registered participants may claim an initial password on first sign-in), `token_version INTEGER DEFAULT 1` (bumped on password reset to kill all access tokens, AUTH-01), `registration_id`, `accommodation_note`. Indexes: role, tenant, and the plain `ix_app_users_lower_email` on `(lower(email))` (0032) serving the tenant-less login ambiguity probe.
- `participant_event_selections`: the DB-4 Q3 explicit active-event selection (0035; review round 3 M3): `user_id UUID PK -> app.users(id) ON DELETE CASCADE`, `event_id UUID NOT NULL -> app.events(id) ON DELETE CASCADE`, `selected_at TIMESTAMPTZ NOT NULL DEFAULT now()`. One row per user (the PK); no row = the D-2 deterministic fallback resolution (live event first, then newest). Written only through the validated `POST /v1/me/events/{event_id}/activate` / `active/clear` routes (membership + tenant checked server-side); app_api holds the DML quartet on it - the selection is deliberately NOT on app.users because the participant runtime role holds no UPDATE there (PR-74 revoke).
 No account `status` column: migration `0007_remove_account_status.sql` dropped it; access ends when the team membership is removed (sessions and refresh tokens revoked, token version bumped) or the password hash is cleared, not via a status flag.
- `sessions`: `id UUID PK`, `user_id FK`, `last_seen_at`, `ip_hash VARCHAR(64)` (HMAC-SHA256, first 32 hex, keyed by JWT_SECRET; raw IPs never stored), `user_agent VARCHAR(300)`, `revoked_at`, `step_up_at` (5-minute elevated window, AUTH-09). Index on user_id.
- `refresh_tokens`: `id UUID PK`, `session_id FK`, `user_id FK`, `token_hash VARCHAR(64)` UNIQUE (SHA-256 of the opaque token; raw tokens never at rest), `status VARCHAR(12) DEFAULT 'active'` (active | rotated | revoked), `successor_encrypted TEXT` (Fernet-encrypted successor for the 10 s race grace, AUTH-04), `rotated_at`, `replaces_id`, `expires_at`. Indexes: user_id, session_id.
- Legacy `invites` and `password_resets` tables are removed by migration `0006_remove_legacy_account_tokens.sql`; public activation and self-service reset are not part of the account model.
- `acceptances`: `user_id FK`, `rules_version INTEGER`, `ip_hash`, `UNIQUE (user_id, rules_version)`; the rules gate in `deps.require_rules_accepted` reads it.
- `tenants`: `slug UNIQUE`. One tenant row is created by seed (`sdc-vitb`); multi-tenancy is modeled but v1 runs one club.

### Event, stages, time

- `events`: `slug UNIQUE`, `status DEFAULT 'draft'`, `starts_at/ends_at`, `timezone VARCHAR(60)`, `duration_minutes DEFAULT 180`, `max_participants DEFAULT 50`, `max_teams DEFAULT 12`, `rules_version DEFAULT 1`, `config JSONB` (features, scoring weights, schedule, public_summary), `config_version DEFAULT 1`. Index on tenant.
- `event_config_revisions`: `event_id FK`, `version` (per-event max+1 on insert), `config JSONB NOT NULL`, `rule_set_hash VARCHAR(80)` (sha256 of canonical JSON), `reason TEXT NOT NULL`, `created_by FK`, `frozen_at` (set when the revision freezes the event config, DAT-04).
- `stages`: `event_id FK`, `name`, `kind`, `ordinal DEFAULT 1`, `status DEFAULT 'draft'`, `starts_at/ends_at`, `grace_seconds DEFAULT 3`, `config JSONB` (caps, feedback/leaderboard modes, participant-safe `max_points` evaluation ceiling, penalty policy), `rule_set_hash`, `started_at/ended_at`, `results_published_at TIMESTAMPTZ NULL` (publication-completion marker added by migration 0011). `UNIQUE (event_id, kind, ordinal)` is enforced by migration 0004. Index on event. The marker is not backfilled for legacy released rows; participant results remain hidden until the explicit release barrier and publication transaction complete.
- `stage_transitions`: `stage_id FK`, `from_status`, `to_status` (stores the resulting status; legacy pause rows may contain `pause`), `actor_id FK`, `reason_code`. Index on stage.
- `time_adjustments`: `stage_id FK`, `user_id FK nullable` (null = whole stage), `delta_seconds INTEGER NOT NULL`, `reason_code VARCHAR(40)`, `created_by FK`. Deadline math sums global + per-user rows. Indexes: stage, user.
- `teams`: `event_id FK`, `name`, `join_code UNIQUE`, optional `seat_label`; there is no team status column. `team_members` links users to teams with a unique `(team_id, user_id)` pair and `is_lead` marker. Removing a member/team is the supported disqualification lifecycle.

### Challenge content (participant-visible)

- `challenge_versions`: `event_id FK`, `slug`, `title`, `version DEFAULT 1`, `status DEFAULT 'draft'` (draft | reviewed | sealed | published), `content_hash VARCHAR(80)`, `instructions_md`, `participant_manifest JSONB`, `frozen_at`, `published_at`, `UNIQUE (event_id, slug, version)`. Once sealed, upload/freeze endpoints raise `GROUND_TRUTH_LOCKED` (DAT-04).
- `challenge_files`: `challenge_version_id FK`, `path VARCHAR(500)`, `lang`, `content TEXT` (inert text, never executed, SEC-03), `sha256`, `size_bytes`, `line_count`, `UNIQUE (challenge_version_id, path)`.
- `challenge_file_lines`: `challenge_version_id`, `path`, `line_number`, `line_text` (truncated to 500 chars at write time; index limited to 5000 lines/file). Indexes: version, `(version, line_number)` (serves the search endpoint scan).
- `assignments`: `event_id`, `stage_id FK`, `challenge_version_id FK`, `team_id FK nullable` (null = all teams), `repo_url`, `codespace_url`. Indexes on event, challenge, team, stage.
- `drafts`: `author_id FK`, `challenge_version_id FK`, `payload JSONB`, `version DEFAULT 1`, `updated_at`, `UNIQUE (author_id, challenge_version_id)`; autosave conflict detection.

### Submissions and evaluation

- `submissions`: the central table. `tenant_id`, `event_id`, `stage_id`, `challenge_version_id`, `team_id nullable`, `author_id` FKs; `kind VARCHAR(20)` (bug_report | ctf_flag); `idempotency_key VARCHAR(80)` with `UNIQUE (author_id, idempotency_key)` (DAT-02); `payload JSONB NOT NULL` (canonical client payload); `payload_hash VARCHAR(64)` (canonical JSON hash used for replay detection); `status VARCHAR(24) DEFAULT 'received'` (received | matched_auto | needs_review | in_review | decided | ledgered | rejected_auto | duplicate | disputed); `receipt_code VARCHAR(16) UNIQUE` (HMAC-derived, printed to participants); `title VARCHAR(160)`; `file_path`, `line_start`, `line_end`, `category`, `flag_code VARCHAR(200)` (plaintext at rest in app schema; verification compares HMACs, flags are low-value material); `received_at TIMESTAMPTZ NOT NULL` (the single acceptance clock value, ADR-012); `feedback_released BOOLEAN DEFAULT false` (verdict visibility switch, INT-01); `matched_bug_code VARCHAR(40)`; `points_visible NUMERIC(10,2) DEFAULT 0`; `created_at`. Indexes: stage, tenant, team, event, author, `(stage_id, received_at)`, `(team_id, status)`; the composite indexes serve the cap/cooldown queries in the submission transaction.
- `review_items`: `submission_id FK`, `status DEFAULT 'open'` (open | claimed | decided), `claimed_by FK`, `claimed_at`, `priority INTEGER DEFAULT 5` (lower = more urgent; unplanned_valid promotion items get 2), `reason VARCHAR(120)`. Indexes: `ix_app_review_items_submission_id` (submission) and the partial `ix_app_review_items_active_queue` `(priority, created_at, id) WHERE status IN ('open','claimed')` (0030, DB-4) — the reviewer queue's default filter + ordering; claimed_by-stacked and explicit-status shapes stay outside/inside the predicate as recorded in docs/implementation/DB-4/SCHEMA_MAP.md §6.
- `reviews`: `submission_id FK`, `reviewer_id FK`, `decision VARCHAR(30)`, `rubric JSONB` (five 0..1 criteria), `quality NUMERIC(3,2) DEFAULT 1.0`, `notes`, `is_double_review BOOLEAN DEFAULT false` (column exists; double-review flow is not wired in v1, EVA-02 follow-up).
- `disputes`: `submission_id FK`, `team_id FK`, `statement TEXT`, `status DEFAULT 'open'` (open | upheld | rejected), `resolution`, `resolved_by FK`, `resolved_at`.

### Scoring

- `submission_ticket_results` (migration 0026): per-ticket functional test outcomes for the
  CLASSIC submissions path - `submission_id FK`, `ticket VARCHAR(40)`, `tests_passed`,
  `tests_total`, `recorded_by FK`, `recorded_at`, `source VARCHAR(20) DEFAULT 'manual_recording'`;
  `UNIQUE (submission_id, ticket)`; index on submission. `app_api` holds the DML quartet.
- `level_ticket_results` (migration 0029, main's 0025_level_ticket_results rename chain): the
  L3/L4 sibling - `tenant_id`, `event_id`, `stage_id`, `team_id`, `submission_id` FKs,
  `level_no INTEGER CHECK (3 or 4)`, `ticket_id VARCHAR(64)`, `tests_passed`/`tests_total`
  (CHECK bounds, `tests_passed <= tests_total`), `recorded_by FK NOT NULL`, `recorded_at`;
  `UNIQUE (stage_id, team_id, ticket_id, level_no)`; index on submission. The organizer records
  one row per (stage, team, ticket, level); the evaluator and the test-results convergence job
  pay the functional_test component per ticket from these rows, so the table is the
  queryable source of truth for per-ticket fractions (never client-supplied aggregates);
  0030 re-narrows the runtime-role grant on it to the DML quartet.

- `award_claims`: `event_id`, `stage_id`, `team_id`, `award_unit_id VARCHAR(80)` (ground-truth bug code or the UUID of the corresponding `gt.gt_flags` row), `submission_id FK`, `UNIQUE (stage_id, team_id, award_unit_id)`. This constraint is the exactly-once guarantee for scoring under at-least-once job delivery (DAT-01). Indexes: stage, team, event.
- `score_ledger_entries`: append-only, enforced in depth: no UPDATE/DELETE code paths (`test_scoring.py` asserts the convention), 0002 row triggers reject UPDATE/DELETE, 0023 rejects TRUNCATE for every session (row triggers do not fire for TRUNCATE), and the `app_api` runtime role holds DML only (no TRUNCATE; F-D-06/07). The seed reset bypasses the TRUNCATE guard explicitly on the privileged owner connection (`session_replication_role = replica`, superuser-only). `tenant_id`, `event_id`, `stage_id`, `team_id` FKs; `submission_id` nullable FK; `award_unit_id VARCHAR(80)`; `component VARCHAR(30)` (functional_test | code_review | evidence_report | ctf_bonus | penalty | adjustment); `kind VARCHAR(20)` (award | bonus | penalty | adjustment); `points NUMERIC(10,2)` (negative for penalty); `reason_code VARCHAR(60)` (MATCH_FULL, ACCEPT_FULL, ACCEPT_PARTIAL, TEST_RESULTS, RELEASE_DEFAULT, FLAG_VERIFIED, INVALID_REPORT_PENALTY, DISPUTE_UPHELD, MANUAL, MALPRACTICE); `category VARCHAR(40)` nullable (migration 0015: `'malpractice'` on incident penalties, NULL on regular scoring rows); `incident_id` nullable FK to `app.incidents` (migration 0015: set on malpractice penalties so incident-scoped queries see both the deduction and any reversal); `actor_id` nullable; `reverses_entry_id` self-FK for corrections (reversals mirror `category` and `incident_id` from the original row); `note TEXT` (match features L/C/A recorded here for replay, DAT-05). Indexes: stage, reverses, tenant, award_unit, event, team, submission, category, incident_id.
- `leaderboard_snapshots`: `event_id`, `stage_id`, `version` (per-stage increment), `payload JSONB` (ranked rows with tie-break inputs), `visibility DEFAULT 'hidden'` (restricted | public). Indexes: stage, event. Tie-break order baked into `build_leaderboard`: total desc, fewer invalid, earlier last accepted (INT-12).

### Platform machinery

- `jobs`: `kind VARCHAR(40)`, `payload JSONB`, `status VARCHAR(12) DEFAULT 'queued'` (queued | running | done | dead), `attempts DEFAULT 0`, `max_attempts DEFAULT 5`, `run_after`, `lease_until` (120 s claim lease), `lease_owner` (migration 0012: worker id holding the current lease, NULL when pending/done), `last_error TEXT`, `updated_at`. Indexes: status, `(status, run_after)` (claim path), kind. All queue time decisions (claim due-check, lease expiry sweep, retry backoff, completion timestamp) read the PostgreSQL clock via `db_now()`/`clock_timestamp()`, never the host clock.
- `feature_flags` (migration 0014): runtime kill-switch overlay `name` (allow-listed catalog), `enabled`, `reason`, `changed_by`, `changed_at`, `expires_at`. Effective value is overlay AND the fail-closed environment ceiling; writes only via the audited admin step-up endpoint.

### Malpractice and incidents (migration 0015)

- `incidents`: `event_id`, `team_id` FKs; `stage_id`, `participant_id` nullable FKs; `type VARCHAR(40)` CHECK (clipboard_copy | clipboard_paste | ctrl_c | ctrl_v | ctrl_shift_i | repeated_suspicious_activity | admin_warning | other); `severity DEFAULT 'low'` CHECK (low | medium | high | critical) - medium for `ctrl_shift_i` or pastes with `metadata.length >= 200`, escalated to high from the third coalesced telemetry event; `status DEFAULT 'new'` CHECK (new | under_review | confirmed | dismissed | action_taken); `warning_issued`, `penalty_applied` booleans; `occurred_at`/`detected_at` (server clock, client `occurred_at` is ignored); `source DEFAULT 'client'`; `details JSONB` (accumulated telemetry detail/metadata via jsonb concat). Indexes: event, team, status, severity, `occurred_at DESC`, `(participant_id, type, detected_at DESC)` (the 10-minute coalescing lookup).
- `incident_events`: append-only incident timeline - `incident_id FK ON DELETE CASCADE`, `timestamp`, `kind` (telemetry_received | telemetry_appended | status_change | note_added | warning_issued | penalty_applied), `detail TEXT`, `actor_id` nullable FK. Index on incident.
- `incident_notes`: `incident_id FK ON DELETE CASCADE`, `admin_id FK`, `timestamp`, `body TEXT` (organizer investigation notes). Index on incident.
- `warnings`: organizer-issued participant warnings - `incident_id` nullable FK, `event_id`, `team_id` FKs, `participant_id` nullable, `admin_id FK`, `body TEXT`, `created_at`. Index on team. All four tables are granted to `app_api`, `gt_admin` and `scheduler`; no participant path touches `gt`. `seed.py --reset` clears `app.warnings` and `app.incidents` after the ledger cascade truncate.
- `outbox_events`: `event_type`, `payload JSONB`, `delivered_at`, `attempts`. Index on event_type.

- `announcements`: `event_id FK`, `severity DEFAULT 'info'`, `audience DEFAULT 'all'`, `body TEXT`, `created_by FK`. Index on event.
- `readiness_items`: `event_id`, `key`, `label`, `state DEFAULT 'unchecked'` (checked | unchecked | na), `owner`, `note`, `checked_at`, `UNIQUE (event_id, key)`. Seed installs 8 items (load test, gt isolation, backup/restore, pen test, challenge audit, dry run, rules published, runbooks); any unchecked row blocks the live transition.
- `rules_documents`: `event_id`, `version`, `body_md`, `content_hash`, `frozen_at`, `UNIQUE (event_id, version)`.
- `exports`: `event_id`, `kind`, `content`, `content_hash`, `created_by`. Note: the export endpoint currently returns CSV text directly and does not persist rows here; the table is ready for persisted exports but is unused by code as of this date.

### Live team workspace (migration 0017; v3.6 §6.1)

Four tables exactly as the spec names them, granted to `app_api`, `gt_admin` and
`scheduler`. Append-only enforcement follows the score-ledger trigger pattern:
`ws_revisions_append_only` rejects UPDATE and bounds DELETE to
`revision <= workspace_state.snapshot_revision` (§6.5 rule 4);
`ws_receipts_append_only` rejects UPDATE and DELETE outright;
`ws_snapshots_immutable` rejects UPDATE.

- `workspace_state`: authority + convergence row, one per team and level -
  `workspace_id UUID PK`, `event_id`/`team_id` FKs, `level_no` CHECK 1..4
  (Levels 3-4 are the editable ones), `auth_version BIGINT DEFAULT 1`
  (membership revocation bumps it so stale leases fail), `write_epoch BIGINT
  DEFAULT 1` (monotonic deadline-fence epoch; advance = close writes),
  `status` CHECK `open | materializing | frozen`, `deadline TIMESTAMPTZ` (the
  server-owned deadline DISPLAY snapshot written at creation; the acceptance
  authority is the LIVE `stages.ends_at` + event-wide adjustments re-read in
  `accept_change`/the fence; the only clock compared against it is
  PostgreSQL `clock_timestamp()`), `revision BIGINT DEFAULT 0` (team-visible
  convergence point and submission watermark), `snapshot_revision BIGINT
  DEFAULT 0` (compaction boundary; `revision >= snapshot_revision` is a CHECK),
  `base_commit TEXT DEFAULT ''`, `base_artifact_hash VARCHAR(80) DEFAULT ''`,
  `base_tree_hash VARCHAR(64) DEFAULT ''` (the Level 3 manifest hash a Level 4
  workspace was initialized from; the §7.4 startup check compares the
  revision-0 snapshot hash against it and refuses to open on mismatch),
  `created_at`/`updated_at`. `UNIQUE (event_id, team_id, level_no)` - the
  identity is server-derived, so a client cannot select another team's
  workspace. Index `(team_id, level_no)`.
- `workspace_revisions` (append-only): `PK (workspace_id, revision)`,
  `client_change_id UUID UNIQUE` (exactly-once append key, §6.3 step 5),
  `base_revision` (accepted rows have `base_revision = revision - 1`),
  `actor_id FK`, `change_bytes TEXT` (the COMPLETE canonical file map - full
  document, never a delta), `change_hash VARCHAR(64)`, `byte_length`,
  `accepted_at DEFAULT now()`. Index `(workspace_id, revision DESC)`.
- `workspace_receipts` (append-only): `client_change_id UUID PK`,
  `workspace_id` FK, `revision`, `actor_id`, `change_hash`, `committed_at`,
  `UNIQUE (workspace_id, revision)` - one receipt per appended revision. Index
  `(workspace_id, committed_at)`.
- `workspace_snapshots`: `snapshot_id UUID PK`, `workspace_id` FK,
  `snapshot_revision` CHECK >= 0, `state_bytes TEXT` (complete file map at the
  boundary), `state_hash VARCHAR(64)`, `created_at`, `UNIQUE (workspace_id,
  snapshot_revision)`. Workspace creation inserts the initial complete snapshot
  at revision 0.

### Submission fence fields (migration 0018; v3.6 §7.2)

Purely additive columns on the existing immutable `app.submissions` record (all
NULLable; legacy bug reports keep their identity):

- `workspace_id UUID` FK to `workspace_state`; `freeze_epoch BIGINT` (the
  `write_epoch` captured BEFORE the fence advanced it); `revision_watermark
  BIGINT` (the workspace revision included in the artifact);
  `trigger_kind VARCHAR(12)` CHECK NULL | `manual` | `auto`;
  `trigger_actor_id UUID` FK; `trigger_request_id VARCHAR(64)`; `base_commit
  TEXT`.
- Materialization shell: `materialization_state VARCHAR(20) NOT NULL DEFAULT
  'pending'` CHECK `pending | materializing | frozen | failed` (the fence
  commits `materializing`; the materialization worker drives `frozen`),
  `frozen_at TIMESTAMPTZ`, `artifact_sha256 VARCHAR(64)`, `artifact_tree_sha
  VARCHAR(80)`, `artifact_git_commit VARCHAR(80)`.
- `uq_submissions_workspace_final`: UNIQUE index on `(workspace_id) WHERE
  workspace_id IS NOT NULL` - exactly one final submission per workspace level;
  the manual-vs-auto race loser converges on the winner's receipt under this
  index. `ix_submissions_materialization` serves the materialization scan.

### Execution control plane, artifacts, and advisory (migration 0019; v3.6 §8-§13)

Twenty tables, granted to `app_api`, `gt_admin` and `scheduler`. All
queue-time/lease/expiry arithmetic runs on the PostgreSQL clock (`clock_timestamp()`
via `app.db.db_now`), following the migration-0012 `jobs` pattern. Tables used
only by the optional laptop tier (O18) or interactive terminal (O9) are created
now but stay dormant behind their feature flags.

- `execution_workers`: worker registry - `worker_id TEXT PK`, `vm_role` CHECK
  `laptop | fallback` (`fallback` is the required isolated VM), `certificate_fingerprint`,
  `auth_version`, `architecture`, `cpu_model`, `cpu_cores`, `ram_bytes`,
  `free_disk_bytes`, `runtime`, `compute_state` CHECK `enrolled | staging |
  ready | busy | draining | unavailable | quarantined | revoked`,
  `execution_slots` CHECK >= 0, `no_inference_attested BOOLEAN` (§12.2:
  inference claims are rejected; self-report never grants trust),
  `last_heartbeat_at`. Seeded with the `fallback-vm` row (`enrolled`, 1 slot,
  capacity unhealthy until the first heartbeat - no fabricated green lights).
- `execution_worker_capabilities`: `PK (worker_id, toolchain_key)`, FK to
  workers, `image_digest`, `image_size_bytes`, `benchmark_seconds`, `verified`,
  `last_canary_at` (§12.2 advertisement + verification).
- `toolchain_profiles`: `toolchain_profile_id TEXT PK`, `toolchain_id`,
  `architecture DEFAULT 'x86_64'`, `base_image_digest` (NULL until the
  organizer records a real pre-staging digest - a NULL-digest profile can never
  be dispatched), `base_image_digest_verified`, `dependency_image_digest`,
  `official_test_bundle_digest`, `public_test_bundle_digest` (official and
  public bundles are separate), `command_template`, `env_allowlist JSONB`,
  `allowed_commands JSONB`, `hardware_class DEFAULT 'fallback-vm'`,
  `resources JSONB DEFAULT {"cpu":1,"ram_bytes":1073741824,"pids":128}`,
  `wall_limit_official_s DEFAULT 60`, `wall_limit_practice_s DEFAULT 10`,
  `status` CHECK `draft | ready | quarantined` (`draft` is never schedulable),
  `config_digest VARCHAR(64)`. Seeded with `node20` and `python312` as draft
  placeholders (digests recorded by pre-staging, never invented).
- `execution_sessions` (§10.2 command contexts): `session_id UUID PK`,
  `event_id`/`team_id` FKs, `workspace_id` FK nullable, `level_no` CHECK 1..4,
  `created_by` FK, `auth_version`, `write_epoch`, `state` CHECK `queued |
  active | closed | destroyed`, `toolchain_profile_id` FK,
  `workspace_watermark`, `workspace_digest`, `lease_id`, `worker_id`,
  timestamps. `uq_execution_sessions_one_per_team`: UNIQUE `(team_id) WHERE
  state IN ('queued','active')` - at most ONE admitted command context per team
  (§3/§10.2). Index `(team_id, state)`.
- `challenge_commands` (§10.0 allowlist): `id UUID PK`,
  `challenge_version_id` FK, `command_key`, `display_name`,
  `command_template TEXT` (pre-defined template only - the server never
  accepts a free-form command string), `toolchain_profile_id` FK, `cwd`,
  `output_policy JSONB`, `enabled`, `created_by`, `UNIQUE
  (challenge_version_id, command_key)`.
- `execution_jobs`: `job_id UUID PK`, `event_id` FK, `submission_id`/
  `session_id`/`team_id`/`workspace_id` nullable FKs, `workspace_watermark`,
  `artifact_digest`, `toolchain_profile_id` FK, `command_digest`,
  `command_spec JSONB`, `task_type` CHECK `official_deterministic |
  practice_command | artifact_verification`, `priority_class` CHECK
  `P0_CORE | P1_OFFICIAL_DETERMINISTIC | P2_PRACTICE`, `input_reference`,
  `expected_output_schema JSONB`, `status` CHECK `queued | dispatched |
  running | result_received | accepted | stale | failed | cancelled |
  needs_review`, `attempt_count CHECK >= 0` (ceiling four -> `needs_review`),
  `dispatch_expires_at`, `pass_label` CHECK `pass_a | pass_b`,
  `output_policy JSONB`. Partial indexes: `(priority_class, created_at) WHERE
  status='queued'` (dispatch scan), `(status) WHERE dispatched/running`,
  `(team_id, task_type, status)`, `(submission_id)`. `uq_execution_jobs_pass`:
  UNIQUE `(submission_id, pass_label) WHERE submission_id IS NOT NULL AND
  pass_label IS NOT NULL` - exactly one job per judging pass (§9 two-pass
  idempotency).
- `execution_leases` (§12.5): `lease_id UUID PK`, `job_id` FK,
  `attempt_number CHECK >= 1`, `nonce TEXT`, `worker_id` (FK to
  `execution_workers(worker_id)`, `ON DELETE RESTRICT`, nullable — 0030, DB-4;
  worker deletion is blocked while lease history references it), `state` CHECK
  `active | expired | revoked | completed`, `lease_expires_at TIMESTAMPTZ NOT
  NULL`, `created_at`, `renewed_at`, `UNIQUE (job_id, attempt_number)`.
  `uq_execution_leases_one_active`: UNIQUE `(job_id) WHERE state='active'` -
  the database permits one valid active lease per job.
- `execution_results` (§12.6): `result_id UUID PK`, `job_id` FK,
  `attempt_number`, `lease_id` (FK to `execution_leases(lease_id)`, `ON DELETE
  RESTRICT`, nullable — 0030, DB-4; lease deletion is blocked while result
  history references it; stale results are retained evidence by design),
  `nonce`, `status` CHECK `accepted | stale |
  rejected` (stale results are retained audit evidence and can never overwrite
  an accepted result), `exit_code`, `output_text`, `output_truncated`,
  `output_bytes`, `structured_result JSONB`, `result_hash`,
  `receipt_payload JSONB`, `receipt_signature` (HMAC), `validation JSONB`,
  `accepted_at`, `received_at`, `UNIQUE (job_id, attempt_number)` (late
  duplicates are never written twice).
- `execution_job_events`: audited transitions - `id UUID PK`, `job_id` FK,
  `from_status`, `to_status`, `detail JSONB`, `created_at`. Index
  `(job_id, created_at)`.
- `execution_provenance` (§12.6 provenance store): `id UUID PK`,
  `UNIQUE (job_id, attempt_number)`, `worker_id`, `certificate_fingerprint`,
  `artifact_digest`, `toolchain_profile_digest`, `runtime_image_digest`,
  `cache_manifest_hash`, `container_config_hash`, `started_at`/`ended_at`,
  `resource_use JSONB`, `result_schema_version DEFAULT 'v1'`,
  `canonical_result_hash`, `receipt_signature`.
- `execution_output_index` (§15.3): retained participant output replay window -
  `id UUID PK`, `job_id` FK, `seq CHECK >= 0`, `kind`, `payload`,
  `payload_hash`, `truncated`, `produced_at`, `UNIQUE (job_id, seq)`.
- `artifact_objects` (§8 content-addressed store): `sha256 VARCHAR(64) PK`
  (the content address is the SHA-256 of the COMPRESSED bytes), `compression`
  CHECK `gzip | none`, `content BYTEA`, `byte_length`, `created_at`.
- `artifact_manifests` (§8): one per frozen submission - `submission_id UUID
  PK` FK, `manifest JSONB` (sorted path/mode/byte_length/sha256 entries),
  `file_count`, `total_bytes`, `canonical_tree_sha VARCHAR(64)`,
  `git_tree_sha`, `git_commit_sha`, `git_commit_pending BOOLEAN DEFAULT false`
  (true when the git binary was unavailable: manifest-only materialization, the
  receipt path never fails on missing git), `artifact_sha256`,
  `artifact_byte_length`, `artifact_ref` (e.g. `artifact:<sha256>`),
  `toolchain_profile_id` FK nullable, `lock_hash` (the reconstructed workspace
  state hash), `created_at`.
- `artifact_materializations` (append-only attempt audit, trigger
  `artifact_materializations_append_only` rejects UPDATE/DELETE): `id UUID PK`,
  `submission_id` FK, `attempt CHECK >= 1`, `outcome` CHECK `frozen | failed |
  skipped`, `error_code` (stable codes only - no stack traces), `detail JSONB`,
  `created_at`, `UNIQUE (submission_id, attempt)`.
- `judging_passes` (§9): `id UUID PK`, `submission_id`/`job_id` FKs,
  `pass_label` CHECK `pass_a | pass_b`, `exit_code`, `structured_result JSONB`,
  `output_hash VARCHAR(64)` (normalized over declared-volatile fields only),
  `image_digest`, `test_bundle_digest`, `container_config_hash`,
  `started_at`/`ended_at`, `timing JSONB`, `receipt_signature`, `accepted_at`,
  `UNIQUE (submission_id, pass_label)`.
- `judging_verdicts`: `submission_id UUID PK` FK, `verdict` CHECK `pass |
  fail | needs_review`, `per_test JSONB`, `points INTEGER DEFAULT 0`,
  `pass_a_id`/`pass_b_id` FKs to passes, `agreement BOOLEAN DEFAULT false`,
  `feedback_released BOOLEAN DEFAULT false` (release only after both passes AND
  the independent reviewer signature), `review_signature TEXT`, `recorded_at`.
- `execution_capacity_state` (§13.2 state machine): `scope` CHECK `global |
  toolchain_key`, `scope_key`, `state` CHECK `normal | degraded | fallback |
  unavailable`, `reason`, `laptop_capacity_slots INTEGER DEFAULT 0` (stores the
  APPROVED §12.4 reserve from the last `normal` evaluation; it survives
  degradation so partial recovery is measured against the honest bar),
  `fallback_healthy BOOLEAN`, `last_transition_at`, `updated_at`, `UNIQUE
  (scope, scope_key)`.
- `advisory_provider_registry` (§12.9 fixed endpoints): `provider_account_id
  TEXT PK`, `provider`, `model`, `api_version`, `base_url` (organizer
  configuration - client-supplied endpoints are rejected), `approved`,
  `approval_id`, `approval_date`, `max_rpm`/`max_rpd`/`max_tpm`/`max_tpd`
  (0 = unbounded), `payload_policy JSONB`, `created_at`.
- `advisory_jobs` (dormant durable queue): `advisory_job_id UUID PK`,
  `submission_id` FK, `artifact_digest`, `payload_hash`, `rubric_hash`,
  `provider_account_id` FK, `provider_model_profile`, `prompt_template_hash`,
  `output_schema_version DEFAULT 'v1'`, `nonce`, `attempt_number CHECK >= 0`
  (bounded at four -> `needs_human`), `lease_expires_at`, `state` CHECK
  `queued | running | retry_wait | accepted_advisory | rejected | stale |
  cancelled | needs_human`, `provider_request_id`, `actual_model_response`,
  `accepted_result_hash`, `review_state`, `input_bytes`/`output_bytes`,
  `next_attempt_at`, timestamps. Index `(state, next_attempt_at)` (durable
  dispatch scan).
- `advisory_budget` (§12.9 counters + circuit breaker): `provider_account_id
  TEXT PK` FK, `rpm_counter`/`rpd_counter`/`tpm_counter`/`tpd_counter`,
  `window_reset_at`, `circuit_state` CHECK `closed | open | half_open`,
  `circuit_opened_at`, `consecutive_failures`, `updated_at`.

## 2b. Migration `0003_four_level_flow.sql` (four-level event flow, 2026-11-25)

Additive expand migration; no existing table changes. Same grant model as
section 2 (app_api/gt_admin/scheduler).

- `repo_options`: data-driven option set per event (`option_key` A/B today,
  UNIQUE (event_id, option_key)), each bound to one `challenge_versions` row.
- `team_repo_choices`: one immutable choice per team (UNIQUE (team_id)),
  option key, challenge version, lock actor/time, `idempotency_key`,
  `lock_source` (lead | admin_override | auto), audit reason.
- `participant_pointers`: the server-owned monotonic node pointer; one row per
  user per event (UNIQUE (event_id, user_id) since migration 0025; 0003's
  per-user key was dropped), `level_no` CHECK 1..4, `node` CHECK
  explain/exec/done. Only `app.flow.advance_pointer` writes it, and only
  forward.
- `participant_progress`: per-user per-level status
  (locked | available | in_progress | submitted | auto_submitted | missed),
  UNIQUE (event_id, user_id, level_no) since migration 0025 (0003 had
  UNIQUE (user_id, level_no)), submission link and submitted_at.
- `level_drafts`: versioned server draft per (event, author, level),
  optimistic concurrency like `drafts`. UNIQUE (event_id, author_id,
  level_no) since migration 0025 (0003 had UNIQUE (author_id, level_no));
  the draft upsert's ON CONFLICT target in `app/routers/levels.py` names
  the event-scoped key.
- `submission_artifacts`: immutable artifact metadata (kind zip/diff/patch,
  sha256, size, entry count, uncompressed size, private storage key,
  status staged|submitted|used|abandoned - migration 0013 widened the CHECK)
  bound to a submission at submit time. Bytes live
  behind the storage adapter (`app/storage.py`), never in the database.
- `team_members.is_lead`: explicit lead flag (one true row per team); teams
  created before the flag fall back to the deterministic lowest joined_at
  member until an organizer promotes one (`app.flow.is_team_lead`).

The four levels are `app.stages` rows with `kind='level'` and ordinals 1..4;
the v1 single-stage surfaces (state, config, assignments, v1 submissions)
filter `kind <> 'level'` so both models coexist.

## 3. Schema `gt` (6 tables, ground truth)

No `app_api` grants at all; written/read only via the `gt_admin` engine (`db.gt_session`) from the evaluator and admin gt endpoints, plus the seed script.

- `gt_bugs`: `challenge_version_id`, `code VARCHAR(40)`, `title`, `severity` (low|medium|high|critical), `category`, `points NUMERIC(8,2)`, `root_cause_group VARCHAR(80)`, `explanation TEXT`, `fix_guidance`, `UNIQUE (challenge_version_id, code)`. One row = one award unit (ADR-014).
- `gt_locations`: `bug_id FK`, `file_path`, `line_start`, `line_end`, `is_primary BOOLEAN NOT NULL`, `anchor_hash VARCHAR(64)` (SHA-256 of a 3-line window around the anchored line, computed at seed time from the actual challenge file; DAT-06 drift defense). Index on bug_id.
- `gt_aliases`: `bug_id FK`, `keyword VARCHAR(120)`, `weight NUMERIC(3,2)`; the deterministic matcher's alias-evidence input.
- `gt_flags`: `challenge_version_id`, `flag_key VARCHAR(40)`, `code_hash VARCHAR(64)` (HMAC of the plaintext flag), `points`, `max_awards INTEGER NOT NULL`, `position_label`, `UNIQUE (challenge_version_id, code_hash)` plus the `0005_ground_truth_flag_keys.sql` unique index on `(challenge_version_id, flag_key)`.
- `gt_test_cases`: `bug_id FK`, `name`, `description`, `expected_result`, `comparison`. Reserved for the hidden functional-test suite; organizer-recorded results arrive via the admin API in v1 (ADR-019), the table is not yet read by any code path.
- `gt_revisions`: `challenge_version_id` (FK to `app.challenge_versions(id)`, `ON DELETE RESTRICT` — 0030, DB-4; version deletion is blocked while revision history references it), `revision_no`, `reason`, `payload JSONB` (the seeded bug/flag codes). Corrections are new revisions, never in-place edits (DAT-04). `UNIQUE (challenge_version_id, revision_no)` (0030, DB-4): one revision number per challenge version.

Indexes: challenge_version_id on bugs/flags (on `gt_revisions` those lookups are served by the `uq_gt_revisions_challenge_version_revision_no` unique index; 0030 dropped the redundant `ix_gt_gt_revisions_challenge_version_id`), bug_id on aliases/locations/test_cases.

## 4. Schema `audit` (1 table)

- `audit.entries`: `id UUID PK`, `event_scope VARCHAR(120) DEFAULT 'global'`, `seq BIGINT DEFAULT nextval('audit.entries_seq')`, `actor_id`, `actor_role`, `action`, `entity_type`, `entity_id`, `request_id`, `details JSONB`, `prev_hash VARCHAR(64)` ("GENESIS" at chain head), `hash VARCHAR(64)` (SHA-256 over `prev_hash|actor|role|action|entity_type|entity_id|request_id|details`), `ts TIMESTAMPTZ`. Per-scope hash chains; `audit_verify` recomputes and reports the first break. Indexes: `(event_scope, seq)`, action, actor. Grant model: app roles get INSERT + SELECT only, no UPDATE/DELETE (dev_db.sh); the chain is tamper-evident from the last external checkpoint, not attacker-proof against a full database compromise (architecture 9.5; export checkpoints are the D1 follow-up, see BACKUP_AND_RECOVERY.md).

## 5. Relationships (fast reference)

```
tenants 1--* events 1--* stages 1--* stage_transitions / time_adjustments
events 1--* challenge_versions 1--* challenge_files / challenge_file_lines
stages 1--1 assignments *--1 challenge_versions (team_id null = all teams)
users *--* teams (team_members) ; teams 1--* submissions
submissions 1--* review_items -> reviews ; submissions 1--* disputes
submissions 1--* award_claims (unique per stage+team+unit) ; submissions 1--* score_ledger_entries
stages 1--* leaderboard_snapshots ; users 1--* sessions 1--* refresh_tokens
gt_bugs 1--* gt_locations / gt_aliases / gt_test_cases
teams 1--* workspace_state (unique per event+team+level) 1--* workspace_revisions / workspace_receipts / workspace_snapshots
workspace_state 1--1 submissions (uq_submissions_workspace_final: one final submission per workspace)
submissions 1--1 artifact_manifests ; submissions 1--* artifact_materializations ; artifact_objects is content-addressed by sha256
submissions 1--* execution_jobs (uq per pass_label) 1--* execution_leases / execution_results / execution_job_events / execution_provenance / execution_output_index
submissions 1--(pass_a,pass_b) judging_passes -> judging_verdicts (one per submission)
teams 1--1 execution_sessions (one admitted command context) ; challenge_versions 1--* challenge_commands
toolchain_profiles 1--* execution_jobs / execution_sessions / challenge_commands ; execution_workers 1--* execution_worker_capabilities
advisory_provider_registry 1--1 advisory_budget ; 1--* advisory_jobs (dormant behind flag_advisory_judging_enabled)
```

## 6. Trust boundary summary

| Concern | Mechanism |
| --- | --- |
| Participant code paths reach gt? | Impossible: `app_api` has zero gt grants; the HTTP app uses only `app_engine`. Verified by `tests/test_gt_isolation.py` |
| Who writes gt | `gt_admin` sessions in `routers/admin.py` gt endpoints (step-up required, pre-seal only) and `backend/seed.py` |
| Cross-team data access | Every participant query filters by `author_id`/`team_id` from the token; UUIDv7 ids are not enumerable |
| Score mutation | None; append-only ledger plus reversal/adjustment entries, DB-enforced (0002 row triggers for UPDATE/DELETE, 0023 statement trigger for TRUNCATE, `app_api` holds no TRUNCATE) and verified by `tests/test_seed_reset_safety.py` |
| Verdict leakage | Participant verdict fields require `submissions.feedback_released`, the stage being released/final, and a non-null `stages.results_published_at` publication marker |
