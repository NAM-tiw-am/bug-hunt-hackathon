Status: describes the current implementation state of the v3.6 architecture work as of 2026-12-01
Spec: `v3.6.md` ("Bug Hunt CTF VPS, Remote Execution, and Advisory-Judging Architecture", dated 2026-11-28)

# V3.6 Architecture: Workspace Service, Execution Control Plane, Editor Policy

V3.6 adds exactly the three bounded net-new components named in spec §15.7.2 - the
**workspace service** (§6-§7), the **isolated execution and artifact pipeline**
(§8-§9 plus the bounded command runner of §10.0), and the **editor lifecycle and
clipboard policy UI** (§5.1, §10.1.1) - on top of the existing FastAPI /
PostgreSQL / React primitives. The elastic gaming-laptop tier (O18), the
interactive terminal (O9), live compaction during the event, the delta chain,
automatic three-way merge, and the built-in coding agent are all absent; where
the spec requires a dormant seam (worker registry, advisory queue, terminal
flags), the code creates it but boots it disabled. Every environment default
quoted below comes from `backend/app/config.py`; every runtime switch is a
`flag_*` entry in the `backend/app/feature_flags.py` catalog whose effective
value is `runtime overlay AND environment ceiling` - a flag can only disable a
capability, never grant one the boot configuration denies.

Everything in this document is verified against the code on this branch. Where
the implementation goes beyond the strict spec (dev-only fault injection, WSS
polling fallback, testing endpoints, the subprocess executor double, and
others), `docs/BEYOND_SPEC.md` lists the item, the spec constraint it serves,
and where it lives.

## 1. Component and file map

| Component (§15.7.2) | Server files | Frontend files | Migrations | Tests |
| --- | --- | --- | --- | --- |
| 1. Workspace service + submission fence | `backend/app/workspace.py`, `workspace_submissions.py`, `workspace_sockets.py`, `backend/app/routers/workspace.py` | `frontend/src/lib/workspace-sync/` (autosave, pending-store, conflict, notifications, useWorkspaceSync, clipboard-policy), `frontend/src/lib/workspace-api.ts`, `frontend/src/components/workspace/editor/` | `0017_workspace_tables.sql`, `0018_submission_fence.sql` | `backend/tests/test_workspace_service.py`, `test_submission_fence.py`; `frontend/tests/workspace_*.test.mjs` |
| 2. Execution and artifact pipeline | `backend/app/execution/` (`control.py`, `judging.py`, `practice.py`, `advisory.py`, `executors.py`, `health.py`), `backend/app/artifacts.py`, `backend/app/routers/execution.py` | `frontend/src/lib/workspace-sync/command-job.ts`, `frontend/src/components/workspace/editor/CommandPanel.tsx` | `0019_execution_tables.sql` | `backend/tests/test_execution_queue.py`, `test_execution_judging.py`, `test_execution_practice.py`, `test_advisory_governance.py`, `test_artifacts_pipeline.py` |
| 3. Editor lifecycle and clipboard policy | - (server policy comes from the workspace lease's `level_no`) | `frontend/src/components/workspace/editor/CodeMirrorEditor.tsx`, `WorkspaceEditor.tsx`, `ConflictDialog.tsx`, `SyncStatusBar.tsx`, `ClipboardDisclosure.tsx`, `clipboard-extensions.ts`, `language.ts` | - | `frontend/tests/workspace_clipboard_policy.test.mjs` and the autosave/conflict suites |
| Evidence harnesses (§20) | `scripts/architecture/durability_kill.py`, `route_measure.py`, `wifi_rehearsal.py`, `judging_drain.py`, `worker_churn.py`, shared `evidence.py` + `README.md` | - | - | `backend/tests/test_architecture_harnesses.py` (44 `test_*` cases across the five harness contracts) |

Dev-only surfaces added for the harnesses (`backend/app/testing_faults.py`, the
fault-injection hook, the workspace drill routes `POST /v1/testing/lease`,
`POST /v1/testing/revoke-membership`, `GET /v1/testing/compaction/status` and
`POST /v1/testing/compaction`, and the execution harness endpoints
`GET /v1/testing/official-jobs` + `GET /v1/testing/queue-state`) are documented
in `docs/BEYOND_SPEC.md`; they are double-gated and default off.

## 2. Spec-to-code map

| Spec section | Implementation |
| --- | --- |
| §5.1 editor runtime | `frontend/src/components/workspace/editor/CodeMirrorEditor.tsx` (`minimalSetup` + explicit extensions, `EditorView` created in `useEffect`, `view.destroy()` on cleanup, `Compartment` for language swap); `language.ts` fixed allowlist (`javascript`, `jsx`) loaded by direct dynamic import |
| §6.1 document model | `workspace.encode_document` / `decode_document` (canonical full-document JSON, sorted keys); tables `app.workspace_state`, `app.workspace_revisions`, `app.workspace_receipts`, `app.workspace_snapshots` (0017) |
| §6.2 leases + revocation | `workspace.sign_lease` / `decode_lease` (HS256, pinned `jwt_algorithm`, `iss=bughunt-workspace`, `aud=bughunt-workspace-lease`), `issue_workspace_lease`, `renew_workspace_lease`, `revoke_workspace_access` (auth_version bump under the per-workspace mutex + socket close); TTL `workspace_lease_ttl_s=120`, renew-after 90 s |
| §6.3 durable write ordering | `workspace.accept_change`: `SET LOCAL synchronous_commit = on`, `pg_advisory_xact_lock` (`lock_workspace_mutex`), `lock_workspace_row` (`SELECT ... FOR UPDATE`), ONE `clock_timestamp()` read, exactly-once receipts keyed by `client_change_id`, `REVISION_CONFLICT` returns the server full document |
| §6.4 outage editing | `frontend/src/lib/workspace-sync/pending-store.ts` (IndexedDB `createIdbSyncKV`, `planReplay`, `isServerSaved`), `autosave.ts` (`SendOutcome`, sync phases), `useWorkspaceSync.ts` |
| §6.5 post-event compaction | `workspace.compact_workspace` (organizer endpoint `POST /v1/admin/workspaces/{id}/compact`); gate chain `flag_workspace_compaction_enabled` AND ceiling `workspace_compaction_enabled=False` AND stage released/closed AND workspace `frozen`; append-only trigger in 0017 rejects deletes above `snapshot_revision` |
| §6.6 limits | `config.py` `workspace_max_bytes` 8 MiB, `workspace_max_files` 200, `workspace_max_file_bytes` 256 KiB, `workspace_normal_admission_bytes` 32 KiB (`recovery=true` window up to the workspace cap), `workspace_burst_per_client` 10, `workspace_team_sustained_per_s` 100, `workspace_global_ingress_bytes_per_s` 8 MiB/s + 16 MiB burst; `workspace.admit_change` token buckets run before the database is touched |
| §7.1-§7.2 fence | `workspace_submissions.submit_workspace_level` (lock order pointer → stage `FOR UPDATE` → workspace mutex + row → one `clock_timestamp()` → validation order → epoch advance `write_epoch = old+1`, `status='materializing'`, immutable shell insert, evaluation job + outbox + audit in the same transaction); `uq_submissions_workspace_final` partial unique index (0018) |
| §7.3 materialization | `artifacts.materialize_submission` + `scan_materializations` (worker leader cycle, P0_CORE), `workspace_submissions.mark_submission_frozen` second transaction, `workspace.reconstruct_workspace_state` (hash + coverage verification) |
| §7.4 level continuity | `workspace._initialize_level4_from_frozen` + `verify_base_manifest` (Level 4 opens only from the frozen Level 3 tree; base mismatch raises `WORKSPACE_BASE_MISMATCH`) |
| §8 artifacts | `artifacts.validate_canonical_file_map` (regular files only, modes `100644`/`100755`, `..`/backslash/NUL/Windows-device/`.git`/case-collision rejections), `build_manifest`, `canonical_tree_hash`, `artifact_bundle_bytes` (deterministic gzip), `store_artifact_object` (content-addressed `app.artifact_objects`), `derive_git_commit` (bare plumbing repo, `git_commit_pending` degradation), `verify_artifact_bundle` (tamper check before judging) |
| §9 two-pass judging | `execution/judging.py`: `ensure_official_judging_jobs` (pass_a/pass_b, unique per submission), `record_accepted_pass`, `compare_passes` (volatile-field normalization via `VOLATILE_FIELDS`), `finalize_verdict_if_complete` (agreement or `needs_review`, never a preferred pick), `sign_official_run` (review signature releases feedback) mounted at POST `/v1/execution/submissions/{id}/official-run-signature` (organizer, audited) |
| §10.0 bounded command runner | `execution/practice.py` (`register_challenge_command`, `list_challenge_commands`, `queue_practice_command`, `practice_status`, `cancel_practice`), `routers/execution.py` participant routes; no free-form command string is ever accepted |
| §10.1.1 clipboard policy | `frontend/src/lib/workspace-sync/clipboard-policy.ts` (`resolveClipboardPolicy`, `policyDecision`, `recheckClipboardPolicy`) + `useClipboardPolicyDom.ts` (DOM events `copy/cut/paste/drop/dragenter/dragover`) + `clipboard-extensions.ts` (CodeMirror keymap bindings `Mod-c/x/v`) |
| §10.2 command contexts | `app.execution_sessions` (0019) with `uq_execution_sessions_one_per_team` partial unique index; `practice.admit_session`, `destroy_sessions_for_workspace`, `issue_session_lease` (TTL 300 s, separate `bughunt-execution-session` issuer) |
| §10.4-§10.6 leases/caps | `execution/control.py` `dispatch_one` / `renew_lease` / `sweep_leases` / `submit_result` / `cancel_job`; attempt ceiling `execution_attempt_ceiling=4`; output caps `execution_output_cap_practice_bytes` 1 MiB / retain 256 KiB / official 64 MiB / diag excerpt 1 MiB; wall limits 60 s official, 10 s practice |
| §11.3 executor profile | `execution/executors.py` `PodmanProfile.container_args` (exact §11.3 flag set) vs `SubprocessSandboxTestDouble` (double-gated dev/CI double); selection via `execution_executor` (`podman` default) |
| §12.2-§12.3 registry/profiles | `app.execution_workers` + `app.execution_worker_capabilities` + `app.toolchain_profiles` (0019); `control.record_toolchain_profile` (digest + template required before `ready`), `control.set_profile_status`; seed rows `node20`/`python312`/`fallback-vm` are draft/unhealthy by default |
| §12.4-§12.7 queue model | `control.enqueue_execution_job` / `dispatch_one` (P0 > P1 > P2 via `PRIORITY_RANK`, `FOR UPDATE SKIP LOCKED`), `check_practice_bounds`, `submit_result` validation, `preempt_practice_for_official` |
| §12.8-§12.9 advisory | `execution/advisory.py` (registry, redaction, budgets, circuit breaker, structured-output validation, backoff) - dormant behind `flag_advisory_judging_enabled` (default off, ceiling `advisory_judging_enabled=False`) |
| §13.1-§13.4 fallback | `app.execution_capacity_state` + `control.evaluate_capacity` / `current_capacity_state` / `fallback_healthy` (two missed 10 s heartbeats ≈ 20 s); single slot `execution_fallback_slots=1` enforced in `dispatch_one` |
| §15.2-§15.3 pre-staging | 0019 comment + `record_toolchain_profile`: digests are pre-staging inputs, NULL digest profiles are never schedulable; `TOOLCHAIN_UNAVAILABLE` is a stable dispatch-time failure, not an environment substitution |
| §15.5 health | `execution/health.py` `execution_health` (capacity rows, per-key reserve, queue by priority, oldest job age, fallback slot, drain estimate, workers, advisory health) surfaced at `GET /v1/admin/execution/health` |
| §16 failure behavior | Fault-per-row mapping in §14 below; commit-boundary kills replay via idempotent receipts/`client_change_id`; stale results never overwrite accepted ones |

## 3. Data flow: submission → fence → materialization → artifact → two-pass judging → verdict/review

1. **Editing** - the client autosaves the complete file map with
   `PATCH /v1/workspaces/{workspace_id}/changes` (`routers/workspace.py`), lease
   in the `X-Workspace-Lease` header. `workspace.accept_change` validates size,
   hash and canonical encoding before the database, then runs the §6.3
   transaction: advisory mutex → row lock → single `clock_timestamp()` → lease
   epoch/auth_version/deadline check → replay or append. The receipt is returned
   only after the commit flushed with `synchronous_commit = on`; the revision
   notification (`{workspace_id, revision, state_hash}`) is published after the
   commit via `workspace_sockets.publish`.
2. **Fence** - `POST /v1/workspaces/{workspace_id}/submit` (manual, explicit
   `confirm: true`, `Idempotency-Key` header) or `scan_and_submit_fenced` (auto,
   worker leader cycle). `submit_workspace_level` locks stage then workspace,
   reads the clock once, converges on an existing final submission
   (`uq_submissions_workspace_final`), rejects stale epochs
   (`expected_epoch` mismatch → `WORKSPACE_NOT_OPEN`) and `NOT_DUE` early
   auto-submits, then advances the epoch, flips the workspace to
   `materializing`, inserts the immutable shell row
   (`kind='level_artifact'`, `freeze_epoch`, `revision_watermark`, trigger
   fields) and closes the team's notification sockets after commit.
3. **Materialization** - `worker.py` leader cycle calls
   `artifacts.scan_materializations` (gated by `flag_execution_enabled`).
   Per submission: `reconstruct_workspace_state` at the watermark →
   `validate_canonical_file_map` (second canonicalization pass, §11.1 defense
   in depth) → manifest + canonical tree hash → deterministic gzip bundle →
   content-addressed `artifact_objects` row keyed by the compressed SHA-256 →
   bare-Git plumbing commit (manifest-only with `git_commit_pending` when git
   is absent) → `_self_check` re-reads and re-hashes the stored bytes →
   `mark_submission_frozen` flips the submission `frozen` and the workspace
   `frozen`. Attempts are audited append-only in `artifact_materializations`.
4. **Two-pass judging** - freezing `_enqueue_official_judging`s
   `ensure_official_judging_jobs`: two `official_deterministic` jobs
   (`pass_a`/`pass_b`, `P1_OFFICIAL_DETERMINISTIC`) per frozen submission,
   unique per `(submission_id, pass_label)`. `execution_cycle` sweeps leases,
   re-evaluates capacity, dispatches one job onto the single fallback slot
   (`ORDER BY created_at`, so `pass_a` - inserted first - claims the slot and
   `pass_b` waits queued; `_release_pass_b` re-affirms `pass_b`'s queued row
   only after `pass_a` is durably accepted), runs the attempt outside any
   transaction via the selected executor, and `submit_result` validates
   job/attempt/lease/nonce and the acceptance cutoff before recording.
   `finalize_verdict_if_complete` compares the passes (exit code, normalized
   output hash, structured result) and records `pass`/`fail` or
   `needs_review`. `sign_official_run` (reviewer) sets the review signature and
   `feedback_released` - feedback never leaves early.
5. **Verdict/review** - `app.judging_verdicts` holds the verdict, per-test
   detail, test-defined points, `agreement`, `feedback_released` and
   `review_signature`; `GET /v1/admin/execution/submissions/{id}/passes`
   returns both passes with `receipt_signature_valid` so an organizer can
   verify receipts read-only.

Every queue-time decision in this chain - lease TTL, expiry sweep, acceptance
cutoff, frozen timestamps - reads `db_now()` (`SELECT clock_timestamp()`),
never the host clock, following the migration-0012 `jobs` pattern.

## 4. Execution queue model (§12.4-§12.7, §10.4, §13.3)

- **Priorities** - `PRIORITY_RANK = {"P0_CORE": 0, "P1_OFFICIAL_DETERMINISTIC": 1, "P2_PRACTICE": 2}`.
  `dispatch_one` scans rank 0 → 1 → 2 and claims the oldest eligible row with
  `FOR UPDATE SKIP LOCKED`. Materialization never consumes an execution slot
  (P0_CORE runs on the VPS itself in the materialization scan). External
  advisory work has its own queue (`app.advisory_jobs`) and can never take a
  slot.
- **Single slot** - `busy >= max(1, execution_fallback_slots)` (default 1)
  returns `None`: the 10/18 admitted command contexts queue for one container
  slot; they are not concurrent shells (§12.0).
- **Leases** - `app.execution_leases` with `uq_execution_leases_one_active`
  (one valid active lease per job). TTL is
  `max(execution_lease_ttl_s=120, 3 × measured p95)` (§12.5). Renewal every
  `execution_lease_renewal_s=10`; `sweep_leases` expires leases on `db_now`,
  requeues the same job identity with the next attempt number, and moves the
  job to `needs_review` when `attempt_count >= execution_attempt_ceiling` (4).
  A late result fails the lease/nonce/attempt match or the acceptance cutoff
  (`now > lease_expires_at`) and is recorded `stale` - retained audit evidence
  that can never overwrite an accepted result (§12.5/§12.6).
- **Receipts** - `sign_receipt` HMACs the canonical receipt payload with a key
  derived from the boot secret (`sha256("bh-execution-receipts-v1:" + jwt_secret)`),
  server-side only. Every transition is audited in `app.execution_job_events`.
- **Ceilings and bounds** - attempt ceiling 4 (`needs_review`, never an infinite
  retry); `check_practice_bounds` enforces one in-flight + one queued practice
  per team and a global queued bound of `min(execution_queue_bound_preset,
  execution_queue_bound_cap)`, i.e. `min(18, 72) = 18` with the shipped
  settings: 18 is the enforced operative bound and 72 is only the configured
  ceiling;
  `preempt_practice_for_official` cancels active P2 attempts (grace
  `execution_cancellation_grace_s=2`, then forced) when P1 work is queued, so
  no official job waits behind practice (§12.4).
- **Fallback state machine with db_now arithmetic** - `evaluate_capacity`
  computes `normal | degraded | fallback | unavailable` globally and per ready
  toolchain key. With the laptop tier off (the required path, §13.1),
  `normal` simply means a healthy fallback and the only transition is
  heartbeat-driven: `fallback_healthy` compares `last_heartbeat_at` of the
  `fallback-vm` worker against `now − execution_heartbeat_interval_s(10) ×
  execution_heartbeat_missed_limit(2)` - about 20 s of missed heartbeats marks
  capacity `unavailable` and `dispatch_one` stops dispatching (jobs stay
  durably queued). With O18 on, `_state_for_key` compares measured laptop
  capacity against the approved reserve (§12.4):
  `R_key = min(C_key, max(1, ceil(0.8 × C_key)))`. The approved reserve is
  **persisted in `execution_capacity_state.laptop_capacity_slots` at the last
  `normal` evaluation and survives degradation** - a later partial recovery is
  still measured against it, so one recovered laptop cannot silently reset the
  bar (§13.4 failback keeps the reserve honest). Capacity > 0 but below reserve
  → `degraded`; zero capacity → `fallback` (healthy fallback) or `unavailable`.
- **Drain arithmetic** - `judging.drain_estimate` implements §13.3 exactly:
  `attempts = submissions × 2`; pure wall `attempts × 60 s`; with the
  provisional `execution_official_overhead_s=15`, `attempts × 75 s`; window
  `execution_judging_window_s=12,600 s`; break-even per attempt
  `window / attempts` (87.5 s at the 72-submission cap, 157.5 s at the
  40-submission preset). The release predicate is
  `measured_drain ≤ 12,600 s`; 75 s is the design target with a 30-minute
  margin, not the ceiling. `health.execution_health` exposes this estimate to
  the organizer view, and `judging_drain.py` turns it into the §20.5 gate.

## 5. Flag catalog additions (fail-closed ceilings)

`backend/app/feature_flags.py` extends `FLAG_CATALOG` with the v3.6 rows; the
second column is the `config.py` environment ceiling that the runtime overlay
can never exceed:

| Runtime flag | Ceiling (`config.py`) | Default | Effect when off |
| --- | --- | --- | --- |
| `flag_workspace_compaction_enabled` | `workspace_compaction_enabled` | `False` | `compact_workspace` raises `COMPACT_BLOCKED` (post-event drill only) |
| `flag_execution_enabled` | `execution_enabled` | `False` | Practice routes raise `EXECUTION_DISABLED`; `scan_materializations` no-ops; `execution_cycle` sweeps/evaluates but never dispatches |
| `flag_advisory_judging_enabled` | `advisory_judging_enabled` | `False` | `advisory.scan_advisory` and enqueue raise `ADVISORY_DISABLED`; the worker skips the scan entirely |
| `flag_laptop_tier_enabled` | `laptop_tier_enabled` | `False` | `_laptop_capacity` returns 0.0: laptops are absent, `normal` = healthy fallback (§13.1) |
| `flag_interactive_terminal_enabled` | `interactive_terminal_enabled` | `False` | No terminal surface is mounted anywhere; the flag exists only as the O9 seam |

Two further dev-only gates are plain settings, not flags:
`allow_fault_injection=False` (fault injection and the `/v1/testing/*`
endpoints) and `allow_insecure_local_runner=False` (subprocess executor
double). Both additionally require `environment != "production"`.

## 6. Migration map (0015 upstream; 0017-0019 v3.6)

| Migration | Origin | Contents |
| --- | --- | --- |
| `0015_malpractice_and_incidents.sql` | Upstream PR #64 (documented in `API_REFERENCE.md` §11) | `incidents`, `incident_events`, `incident_notes`, `warnings`; ledger `category`/`incident_id` columns |
| `0017_workspace_tables.sql` | v3.6 §6.1 (authored as 0015, renumbered) | `workspace_state`, `workspace_revisions`, `workspace_receipts`, `workspace_snapshots`; append-only triggers (`ws_revisions_append_only` also bounds DELETE to `<= snapshot_revision`; `ws_receipts_append_only` rejects UPDATE+DELETE; `ws_snapshots_immutable` rejects UPDATE); grants to `app_api`/`gt_admin`/`scheduler` |
| `0018_submission_fence.sql` | v3.6 §7.2 (authored as 0016, renumbered) | Additive columns on `app.submissions`: `workspace_id`, `freeze_epoch`, `revision_watermark`, `trigger_kind` (CHECK manual|auto), `trigger_actor_id`, `trigger_request_id`, `base_commit`, `materialization_state` (CHECK pending|materializing|frozen|failed), `frozen_at`, `artifact_sha256`, `artifact_tree_sha`, `artifact_git_commit`; `uq_submissions_workspace_final` partial unique index; `ix_submissions_materialization` |
| `0019_execution_tables.sql` | v3.6 §8-§13 (authored as 0017, renumbered) | 20 tables: `execution_workers`, `execution_worker_capabilities`, `toolchain_profiles`, `execution_sessions`, `challenge_commands`, `execution_jobs`, `execution_leases`, `execution_results`, `execution_job_events`, `execution_provenance`, `execution_output_index`, `artifact_objects`, `artifact_manifests`, `artifact_materializations` (append-only trigger), `judging_passes`, `judging_verdicts`, `execution_capacity_state`, `advisory_provider_registry`, `advisory_jobs`, `advisory_budget`; seeds `node20`/`python312` draft profiles and the `fallback-vm` worker (unhealthy until first heartbeat) |

**Renumber tolerance.** The three v3.6 migrations were authored as
0015/0016/0017; when upstream PR #64 landed its own `0015`, they were renumbered
to 0017/0018/0019 (commit `d7eb472`). `scripts/migrate.sh` tracks applied files
by filename in `app.schema_migrations` and applies in lexicographic order, so
the numbering gap is harmless; the stale `0015_…`/`0016_…` header comments
inside 0017/0018 are cosmetic. Downstream consumers must key on the actual
filenames, not the header comments (see `docs/BEYOND_SPEC.md`).

## 7. Bounded practice command runner (§10.0)

- The allowlist is data, not code: `app.challenge_commands` rows
  (`command_key`, `command_template` ≤ 500 chars, `toolchain_profile_id`, `cwd`,
  `enabled`) registered by organizers via
  `POST /v1/admin/execution/challenges/{challenge_version_id}/commands`.
- The participant surface is `POST /v1/execution/sessions` (admit the one
  command context per team), `POST /v1/execution/sessions/lease` (300 s
  session lease), `GET /v1/execution/challenges/{id}/commands` (allowlist view),
  `POST /v1/execution/practice` (validate session/team/level/lease/watermark/
  allowlist, then enqueue ONE `P2_PRACTICE` job whose `input_reference` is
  `workspace:{workspace_id}@{watermark}`), `GET /v1/execution/practice/{job_id}`
  and `POST /v1/execution/practice/{job_id}/cancel`.
- `queue_practice_command` rejects a stale watermark (`VALIDATION_ERROR` naming
  the stale and current revision), a frozen workspace
  (`LEVEL_ALREADY_SUBMITTED`), a non-member, and any `command_key` not enabled
  for the challenge (`COMMAND_NOT_ALLOWED`). The participant never submits a
  command string - only a key into the registry (§10.0).
- Output is delivered through capped test-panel semantics
  (`practice_status`): statuses `queued|running|completed|cancelled|failed`
  (a wall-limit hit or non-zero exit maps `completed` → `failed`), at most
  `execution_output_retain_practice_bytes` (256 KiB) of output replayed with a
  visible `...[output truncated]...` marker, no internal error detail, and no
  hidden-bundle reference. Retained output is written to the §15.3
  `execution_output_index`.

## 8. Advisory dormancy (§12.8-§12.9)

`execution/advisory.py` implements the full governance mechanics (two-phase scan: claim+lease commit, provider call OUTSIDE any transaction with an explicit timeout, re-validated recording per job) while the
capability stays off: fixed registry upsert (`register_provider`, HTTPS-only
base URLs), `enqueue_advisory_job` refuses work until the two-pass verdict row
exists (§12.8: advisory starts only after the deterministic result), payload
minimization + deterministic redaction via `RESTRICTED_KEY_PATTERN`
(answer-key/hidden-test/ground-truth/secret keys are stripped before the
payload hash), byte caps (`advisory_input_cap_bytes` 64 KiB, output 32 KiB),
local RPM/RPD/TPM/TPD counters in `advisory_budget`, exponential backoff with
jitter (`advisory_backoff_base_s=10`), a circuit breaker that opens after
`advisory_circuit_failure_threshold=5` consecutive 429/5xx, versioned
structured-output validation (`rubric_item`, `evidence_spans` ≤ 50,
`confidence` ∈ [0,1], `rationale` ≤ 4000 chars), bounded `advisory_max_attempts=4`
then `needs_human`, and `advisory_health` for the §15.5 view. With no approved
provider configured the scan parks jobs in `retry_wait` with backoff - work
stays durable and nothing is fabricated. Dormancy is enforced at three layers:
the flag gate (`_require_flag`), the worker skipping the scan, and the default
`provider_call=None` refusing to invent a provider.

## 9. Editor lifecycle and clipboard policy (§5.1, §10.1.1)

- `CodeMirrorEditor.tsx` is the §5.1 lifecycle component: `EditorView` created
  in `useEffect`, `view.destroy()` on cleanup, document identity swaps through
  compartments, `minimalSetup` plus explicit extensions (line numbers, active
  line + gutter highlight, folding, bracket matching, indentation, history,
  completion (`autocompletion()` + `completionKeymap`, local language-package
  sources only, no network, no AI service), search, selection match,
  challenge keymaps). `language.ts` is the fixed
  allowlist (`javascript`, `jsx`) loaded by direct dynamic import - no eager
  barrel, no CDN, no source maps.
- `clipboard-policy.ts` derives the policy from the server-owned level
  (`resolveClipboardPolicy`): Level 3 allows copy/cut/paste; Levels 1/2 (read-only)
  and Level 4 (editable) suppress copy/cut/paste and text drop with distinct
  decision codes (`blocked-readonly-level` vs `blocked-level-policy`).
  `useClipboardPolicyDom.ts` intercepts the
  `copy|cut|paste|drop|dragenter|dragover` DOM events plus the context menu
  (`contextmenu` is appended by `policyDomEvents` when the policy sets
  `suppressContextMenu`, so the right-click clipboard menu is blocked
  wholesale), `clipboard-extensions.ts` binds the keymap suppressions, and the
  policy is re-checked on level/lease changes (`recheckClipboardPolicy`,
  `leaseRecheckOutcome`) so a stale client cannot enable the clipboard by
  mutating local state. `ClipboardDisclosure.tsx` renders the honest
  deterrence notice (`CLIPBOARD_DISCLOSURE`).
- The autosave engine (`autosave.ts`) debounces at
  `IDLE_DEBOUNCE_MS = 1500` with a `MAX_INTERVAL_MS = 5000` force interval and
  one change in flight; the normal-path admission limit
  (`NORMAL_CHANGE_ADMISSION_BYTES = 32 KiB`) mirrors
  `workspace_normal_admission_bytes`. `pending-store.ts` persists pending
  changes, acked receipts and the sync status in IndexedDB
  (`createIdbSyncKV`, with a `MemorySyncKV` test double) and `planReplay`
  rebuilds the reconnect replay plan. `conflict.ts` is the explicit
  take-server / overwrite-mine reducer (`ConflictChoice`, `reduceConflict`,
  `canChoose`) with no automatic merge; `ConflictDialog.tsx` renders the two
  choices. `notifications.ts` + `useWorkspaceNotifications.ts` implement the
  one-socket-per-participant WSS client with strict frame parsing (only
  `workspace_id`/`revision`/`state_hash` are trusted), jittered exponential
  reconnect backoff (1 s base, 30 s cap, 40% jitter) and a 10 s polling
  fallback after 3 consecutive failures - the polling fallback and its server
  endpoint are listed in `docs/BEYOND_SPEC.md`.

## 10. Worker wiring, pre-staging and health (§15)

- `backend/worker.py` extends the elected leader's cycle in order:
  `auto_submit.scan_and_submit` → `workspace_submissions.scan_and_submit_fenced`
  (fenced levels auto-submit at the workspace deadline) →
  `artifacts.scan_materializations` (P0_CORE, VPS-only) →
  `execution_control.execution_cycle` (lease sweep → capacity evaluation →
  single-slot dispatch → attempt execution + validation; the whole dispatch is
  inside `flag_execution_enabled`) → the advisory scan (fully skipped unless
  `flag_advisory_judging_enabled`). Every stage is exception-isolated so one
  failing scan never kills the loop.
- Pre-staging inputs are honored structurally: `toolchain_profiles` rows carry
  NULL digests until the organizer records measured ones
  (`POST /v1/admin/execution/toolchains/{id}` with `digest_verified`), and a
  profile without a verified digest + command template stays `draft` and
  unschedulable (`_profile_ready` raises `TOOLCHAIN_UNAVAILABLE`, and
  `dispatch_one` fails that one job stably without blocking other keys).
  `POST /v1/admin/execution/fallback/heartbeat` is the runner-agent heartbeat
  used by drills; two missed 10 s heartbeats mark capacity unavailable.
- `GET /v1/admin/execution/health` returns the §15.5 dashboard data:
  global/per-key capacity states with reasons, `official_reserve` per key
  (`min(C, max(1, ceil(0.8·C)))`), queue depth by priority, oldest queued age,
  the active fallback slot with its lease expiry, the two-pass drain estimate,
  worker inventory, and advisory health. `GET /v1/admin/execution/toolchains`
  marks rows with `pre_staging_input: true` while their digest is NULL.

## 11. Failure behavior mapping (§16)

| §16 row | Where the behavior lives |
| --- | --- |
| Workspace crash after/before DB commit | `testing_faults` kill points `post_commit`/`before_commit` (dev-only); retry with the same `client_change_id` replays the original receipt (`accept_change` idempotency branch) |
| Revision conflict | `REVISION_CONFLICT` carries `current_revision`, `state_hash` and the server full document; the client shows take-server/overwrite (§6.3 step 11) |
| Deadline race | Stage-then-workspace lock order + `uq_submissions_workspace_final`; the fence-race loser converges on the winner's receipt via the `IntegrityError` handler in `submit_workspace_level` |
| Old-epoch writes after fence | `_check_lease_against_row` (auth_version/write_epoch against the row) and the `expected_epoch` fence check |
| Execution worker disconnect | `sweep_leases` on `db_now`; same job identity requeued, attempt ceiling 4 → `needs_review` |
| Stale result after expiry | `submit_result` records `status='stale'` with `stale_reason`, expires the lease; accepted results are never overwritten |
| Toolchain corrupt/unready | `_profile_ready` → `TOOLCHAIN_UNAVAILABLE`; `set_profile_status('quarantined')` |
| Fallback unhealthy | `fallback_healthy` (20 s heartbeat arithmetic) → `unavailable`; `dispatch_one` returns None, jobs queue durably |
| Fallback saturation | Official-first admission + `preempt_practice_for_official`; editing/save/freeze/submission never touch the execution path |
| Judging failure | Retry targets the same submission UUID + artifact digest; `verify_artifact_bundle` refuses tampered bytes before judging |
| Compaction crash | One-transaction snapshot boundary + DB trigger (`ws_revisions_append_only`) forbids deletes above the boundary; post-commit verification re-raises `WORKSPACE_STATE_CORRUPT` |

## 12. Evidence harnesses (§20) and tests

`scripts/architecture/README.md` is the harness contract. Shared machinery
(`evidence.py`) writes the §17.1 run record (`result.json` + `evidence.json`
under `docs/architecture-evidence/<run-id>/`) and exits 0 only for
`status: pass` or `status: not_applicable`.

| Script | CLI (verified) | Decisive predicate |
| --- | --- | --- |
| `durability_kill.py` (§20.1) | `--api-url --workspace-id --clients --inject-at {post-commit,before-commit,replay-conflict,revision-conflict,compaction-boundary} --out` (+ `--token --organizer-token --operator`; hyphenated CLI values map to the backend underscore hook names) | zero acknowledged changes without a receipt; exactly one append per accepted `client_change_id`; hash-mismatched replay → `IDEMPOTENCY_CONFLICT` with no append; `REVISION_CONFLICT` returns the server document with no automatic merge |
| `route_measure.py` (§20.2) | `--frontend-dist --manifest --url --browser {chrome,edge,firefox} --cache {cold,warm} --out` (+ `--errors-json --operator`) | editor+language ≤ 250 KiB compressed; cold assets ≤ 2 MiB/client; 100% VPS origins; zero unrequested fetches; zero runtime errors; no in-browser CRDT dependency |
| `wifi_rehearsal.py` (§20.3) | `--case {preset50,cap72} --clients --teams --command-contexts --ap-profile {4,3,2} --impairment-rtt-ms --loss-pct --jitter-ms --out` (+ `--soak-s --operator`) | every §14.6 threshold; independently recomputed §14 totals (10,800 MiB terminal bound, 11.25/20.25 MiB replay totals) match recorded inputs; no pass by average alone |
| `judging_drain.py` (§20.5) | `--case --submissions --passes 2 --slots 1 --wall-limit-s 60 --window-start-s 10800 --window-end-s 23400 --measured-per-attempt-s --out` (+ `--api-url` for live status) | every submission has exactly two accepted passes with matching verdict; `measured_drain ≤ 12,600 s`; recomputed cap bound = 8,640 s; zero duplicate/stale acceptances; feedback after review signature |
| `worker_churn.py` (§20.4) | `--worker-inventory --churn-schedule --official-jobs --practice-jobs --out` (inputs optional in the O18-disabled default); `--self-test` | O18-conditional: the O18 state comes from the inventory JSON's `o18.enabled`; when the tier is off (the default) it records `not_applicable` and exits 0 - even with inputs supplied; `--self-test` checks every predicate against a synthetic schedule; with O18 enabled it audits placement, lease recovery (25 s detect / 30 s recover), cancellation (2 s) / cleanup (5 s) bounds and zero duplicate acceptances |

Backend coverage: `test_workspace_service.py` (durability + exactly-once,
conflict payload, lease TTL/signature, revocation, cross-team denials, quota
preservation, WSS + polling fallback, Level 4 gate, compaction gating),
`test_submission_fence.py` (single-clock fence, manual/auto race, `NOT_DUE`,
old-epoch rejection, idempotency conflict, confirmation requirement, workspace
deadline, frozen hook, fault-hook 403), `test_execution_queue.py` (30 tests:
official-first, single-slot serialization, unready profile, capacity
unavailable, one-active-lease constraint, renewal, sweep, stale nonce, ceiling,
preemption, bounds, legacy input-path containment, ceiling-before-resolution),
`test_execution_judging.py` (agreement, pass_b ordering,
mismatch → needs_review, receipts, volatile normalization, review signature,
§13.3 arithmetic, dev-double round trip), `test_execution_practice.py` (flag
off, allowlist + capped output, stale watermark, one context per team, wall
limit, double-gated testing endpoints), `test_advisory_governance.py` (13
tests: dormancy, client-endpoint rejection, deterministic-first, redaction,
schema validation, budget/circuit, human fallback, exponential backoff, 429
durability, health view, lost-lease budget accounting + fresh-clock backoff), `test_artifacts_pipeline.py` (rejection matrix,
approved modes, freeze pipeline, idempotent crash convergence, tamper
rejection, manifest drift, flag-gated scan + two-pass enqueue),
`test_architecture_harnesses.py` (the five harness contracts plus the §17.1
evidence schema, threshold registry, §13.3 arithmetic, and the `worker_churn`
`not_applicable` self-test).


### Review-wave corrections (2026-11-30)

- Deadline authority: `workspace_state.deadline` is a display snapshot; the
  acceptance deadline in `accept_change` and the §7.2 fence is the LIVE stage
  row (ends_at + event-wide adjustments), and the deadline auto-submit scan
  qualifies candidates on the live stage end too.
- Stage/event gate: lease issue and `accept_change` refuse a paused or ended
  stage and a non-`live` event (the same editable-status set the fence
  accepts); lease requests are `level_no` 3-4 only.
- Artifact resolver: dispatch resolves `artifact:`/`workspace:` references
  into a per-attempt host bundle directory (`AttemptRequest.bundle_host_dir`)
  and never mounts the logical ref; unresolvable refs fail the job
  (`UNRESOLVABLE_INPUT`).
- Backfill scan: `scan_unjudged_artifacts` enqueues the two-pass judging for
  submissions frozen while `flag_execution_enabled` was off; wired into the
  worker cycle after `scan_materializations`.
- Practice sessions: a re-admit replaces the team's context (no 429), a fresh
  session lease refreshes the workspace watermark, revocation/fence destroy
  the sessions, and the queue path re-checks the workspace `auth_version`.
- Organizer routes: POST `/v1/execution/submissions/{id}/official-run-signature`
  (writes `feedback_released`) and POST `/v1/execution/jobs/{id}/cancel`
  (queued/held only; in-flight attempts are rejected via stale-result rules).
