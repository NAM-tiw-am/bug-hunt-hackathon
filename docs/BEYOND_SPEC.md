Status: describes the current implementation state of the v3.6 architecture work as of 2026-12-01
Companion to: `docs/ARCHITECTURE_V3_6.md` (spec-to-code map) and `v3.6.md` (the spec)

# Beyond Spec: What V3.6 Implements Past the Strict Text

The spec is deliberate about what must exist and what must stay dormant, but a
testable build needs a little more than the spec's letter. Every item below is
implemented code, verified against the branch; each entry states the spec
constraint it serves (the reason it exists) and where it lives. Nothing here
adds a capability the spec defers: no interactive terminal, no laptop tier, no
merge, no agent, no paid service.

## 1. Dev-only fault-injection hook  -  `POST /v1/testing/faults`

- **Why:** spec §20.1 and §17.2 make `durability_kill.py` a required-path
  harness: it must kill the API after the PostgreSQL commit but before the
  receipt, before the commit itself, at the compaction boundary, and force the
  two deterministic conflict responses. A rehearsal backend needs a way to arm
  those one-shot faults from outside the process, and the harness contract
  (`scripts/architecture/README.md`, "Fault-hook contract") declares the hook
  part of the rehearsal contract  -  its absence fails the run.
- **Where:** `backend/app/testing_faults.py` (`FAULT_POINTS = post_commit |
  before_commit | replay_conflict | revision_conflict | compaction_boundary`,
  one-shot `_armed` registry, kill points `os._exit(70)`); the endpoint lives in
  `backend/app/routers/workspace.py` (`POST /v1/testing/faults`, organizer role).
  `maybe_fault` is called at the exact boundaries inside
  `workspace.accept_change`, `workspace.compact_workspace` and
  `workspace_submissions.submit_workspace_level`.
- **Gating (double):** `fault_injection_allowed()` requires
  `settings.allow_fault_injection` (default `False`) **and**
  `environment != "production"`; otherwise 403 `AUTH_FORBIDDEN`. Default OFF,
  and impossible to enable in production even with the setting flipped.

## 2. Authenticated WSS revision-notification channel + polling fallback

- **Why:** spec §6.3 step 8-9 requires revision notifications carrying only
  `{workspace_id, revision, state_hash}` after the durable commit, and §14.6
  requires client convergence after reconnect. The spec assumes the WSS channel
  works; it does not define what a client should do while the socket is
  degraded. Without a fallback, a failed socket would leave teammates stale
  until the next manual action, violating the convergence threshold honestly.
- **Where (server):** `backend/app/workspace_sockets.py` (exact-origin
  allowlist, one socket per participant per workspace with older-socket
  replacement, 2 s send timeout with dead-socket pruning, `close_workspace_sockets`
  for revocation and the fence, close code 4401/4403); the WebSocket endpoint is
  `WS /v1/workspaces/{workspace_id}/notify` in `routers/workspace.py` (lease in
  the `token` query parameter, membership + epoch re-check at connect, initial
  convergence frame). The frame is generated under the per-workspace mutex
  inside the change transaction and published only after the commit.
- **Where (client):** `frontend/src/lib/workspace-sync/notifications.ts`
  (strict frame parser, `frameRequiresFetch`, jittered exponential backoff:
  1 s base, 30 s cap, 40% jitter) and `useWorkspaceNotifications.ts`.
- **Beyond-spec addition:** after 3 consecutive socket failures the client
  degrades to a bounded 10 s poll of `GET /v1/workspaces/{workspace_id}/revisions/current`
  (rate limit 240/min per user), which returns only the current revision +
  state hash so polling costs no content transfer. Same refresh semantics as
  the socket, explicitly not the sole copy of content.

## 3. Harness testing endpoints  -  `GET /v1/testing/official-jobs` and `GET /v1/testing/queue-state`

- **Why:** spec §20.5 requires `judging_drain.py` to verify "every submission
  has exactly two accepted passes with matching verdict" and to record
  per-attempt acceptances against the O19 window; §17.11 requires measuring
  queue/fallback state during the drill. Those claims need a machine-readable
  view of official jobs (attempts, verdicts) and queue state; the participant
  and organizer surfaces deliberately do not expose attempt-level detail.
- **Where:** `backend/app/routers/execution.py` (`testing_official_jobs`,
  `testing_queue_state`  -  the latter returns the §15.5 `execution_health` view
  plus the server `db_now` timestamp). The response shapes are documented in
  the module's harness-contract comment block.
- **Gating:** the same double gate as the fault hook  - 
  `fault_injection_allowed()` (`allow_fault_injection` AND non-production,
  default OFF), plus the organizer role. Dev-only diagnostic surface; a
  production build 403s.

## 4. `worker_churn.py` built although §20.4 is O18-conditional

- **Why:** the spec marks `worker_churn.py` "conditional on owner decision
  O18: if the optional gaming-laptop tier is not enabled by 5 December, this
  script is not a release gate and its run is recorded as `not_applicable`"
  (§15.7.2 gives it no owner and no build slot). Building it anyway does two
  things the spec values: it pins the churn audit's CLI/output contract before
  an O18 gate could ever need it (the §15.7.1 rule that harness contracts are
  frozen before rehearsals), and it lets the not_applicable record itself be an
  evidence artifact rather than a narrative claim (§17.1: missing evidence is a
  failure, not a pass by narrative).
- **Where:** `scripts/architecture/worker_churn.py`. The O18 state comes from
  the `--worker-inventory` JSON (`o18.enabled`): with the tier off it writes a
  self-checked `not_applicable` run record and exits 0  -  even when inputs are
  supplied  -  and `--self-test` verifies every predicate against a built-in
  synthetic schedule so the predicates are exercised without O18 hardware.
  `backend/tests/test_architecture_harnesses.py` covers the self-test, the
  default not_applicable run, O18-enabled inputs, predicate violations, revoked
  workers, and "O18 disabled but inputs supplied still records not_applicable".

## 5. `SubprocessSandboxTestDouble`  -  a dev/CI executor double

- **Why:** §11.3 requires every attempt to run in the rootless Podman profile,
  but the queue semantics (lease renewal, sweep, attempt ceiling, output caps,
  cancellation, stale-result rejection) must be testable in CI and in local
  rehearsals where no container runtime exists. §9/§17.7 demand that these
  semantics be exercised without conflating them with isolation claims. The
  double gives the same lease/timeout/output-cap/cancellation behavior with **no**
  isolation, so it must be impossible to select where isolation matters.
- **Where:** `backend/app/execution/executors.py`
  (`SubprocessSandboxTestDouble`, selected by
  `execution_executor = "subprocess_sandbox"`; default remains `"podman"`).
  It refuses to run unless `allow_insecure_local_runner` is `True` (default
  `False`) **and** `environment != "production"` (`EXECUTION_DISABLED`
  otherwise)  -  the same double-gate pattern as fault injection. It scrubs the
  child environment (fixed `PATH`, no `LD_PRELOAD`), records
  `image_digest="dev-double"` so a double run can never be mistaken for a
  pinned-image run, and caps output with the same `TRUNCATION_MARKER`.
- **Honesty rule:** `_config_hash` and the receipt still bind the real request,
  and `PodmanProfile.container_args` raises `TOOLCHAIN_UNAVAILABLE` when an
  image reference is not pinned by `name@digest`  -  the double never relaxes the
  digest rule for the real profile.

## 6. Draft toolchain profiles seeded by migration 0019

- **Why:** §12.3 says "no profile is schedulable until complete" and §15.2
  defines digests as pre-staging inputs recorded by the organizer  -  never
  invented by code. The queue and dispatch logic needed concrete profile rows
  to exist before pre-staging so that (a) the unschedulable `draft` state, (b)
  the stable `TOOLCHAIN_UNAVAILABLE` failure (§10.6), and (c) the §15.5
  `pre_staging_input` visibility are all demonstrable before the organizer
  records real digests.
- **Where:** `backend/migrations/0019_execution_tables.sql` seeds
  `node20` and `python312` as `status='draft'`, `base_image_digest=NULL`,
  `config_digest=''`; `GET /v1/admin/execution/toolchains` reports
  `pre_staging_input: true` for NULL-digest rows. `control.record_toolchain_profile`
  flips a profile to `ready` only when a digest **and** `digest_verified` **and**
  a command template all exist; `set_profile_status` supports
  `quarantined` for the §16 corrupt-artifact row.

## 7. Advisory queue/registry implemented but dormant

- **Why:** §15.3 step 1 requires the advisory tables to be added without
  changing existing semantics, while §12.8/§12.9 keep advisory judging optional
  and off until its own governance gate passes. Building the governance
  mechanics now (and testing them) is what makes the §12.9 constraints
  verifiable; leaving the flag off is what keeps the release honest.
- **Where:** `backend/app/execution/advisory.py` +
  `advisory_provider_registry`/`advisory_jobs`/`advisory_budget` (0019). Dormant
  at three layers: `flag_advisory_judging_enabled` (ceiling
  `advisory_judging_enabled=False`), the worker skipping the scan entirely, and
  the default `provider_call=None` in `scan_advisory` parking jobs in
  `retry_wait` with backoff instead of inventing a provider. The governance
  machinery that ships while dormant: fixed-registry-only endpoints, payload
  redaction (`RESTRICTED_KEY_PATTERN`), byte caps, RPM/RPD/TPM/TPD counters,
  circuit breaker, structured-output validation, bounded retries →
  `needs_human`.

## 8. Migration renumber tolerance for upstream 0015

- **Why:** the v3.6 migrations were authored as `0015_workspace_tables.sql`,
  `0016_submission_fence.sql`, `0017_execution_tables.sql` (their header
  comments still carry those names). Upstream PR #64 landed its own
  `0015_malpractice_and_incidents.sql` first, and rather than fork the
  numbering, the v3.6 files were renumbered to `0017/0018/0019` (commit
  `d7eb472`). The migration runner must tolerate the resulting numbering gap
  and must not treat the stale header comments as authoritative.
- **Where:** `backend/migrations/0017_workspace_tables.sql`,
  `0018_submission_fence.sql`, `0019_execution_tables.sql`;
  `scripts/migrate.sh` applies files in lexicographic filename order and
  records exactly the filename in `app.schema_migrations`, so the 0016 gap is
  harmless and re-runs skip applied files regardless of comments. Documentation
  (this file and `docs/DATA_MODEL.md`) keys on the actual filenames.

## 9. Timeout-result panel semantics for practice commands

- **Why:** §10.1 defines the panel vocabulary `queued | running | completed |
  cancelled | failed`, and §10.6/§13.1 set a 10 s practice wall limit  -  but the
  spec does not say what a wall-limit hit should *look like* to a participant.
  Reporting `completed` for a timed-out command would misrepresent the run;
  reporting it as `failed` with the truncation marker is the honest mapping.
- **Where:** `backend/app/execution/practice.py`  -  `PARTICIPANT_STATUSES`
  maps the internal job states onto the panel vocabulary, and
  `practice_status` demotes a `completed` job to `failed` when
  `structured_result.timed_out` or the exit code is non-zero, setting
  `output_truncated` accordingly. Output replay is capped at
  `execution_output_retain_practice_bytes` (256 KiB) with a visible
  `...[output truncated]...` marker (§10.5), and the retained window is
  persisted to `execution_output_index` by `record_practice_completion`.
  `frontend/src/lib/workspace-sync/command-job.ts` mirrors the same five-state
  vocabulary (`isCommandJobStatus`, `jobStatusTone`) and `CommandPanel.tsx`
  renders it.

## 10. Per-key reserve persistence across degradation

- **Why:** §12.4 defines the approved official reserve
  `R_key = min(C_key, max(1, ceil(0.8 * C_key)))` and §13.2 defines `degraded`
  as "worker loss reduces a required key below its reserve". Taken literally
  per-evaluation, a fleet that loses half its laptops would immediately have a
  new, lower "reserve"  -  and a later partial recovery would look healthy again
  without ever re-meeting the original bar. The state machine therefore keeps
  the reserve as an approved value that survives degradation, matching §13.4's
  requirement that failback re-verify against the honest bar rather than the
  momentary one.
- **Where:** `backend/app/execution/control.py`  -  `_state_for_key` reads the
  previously approved reserve from `app.execution_capacity_state.laptop_capacity_slots`
  (written at the last `normal` evaluation): capacity at or above the approved
  reserve → `normal` (and the reserve re-arms from the §12.4 formula);
  capacity > 0 but below it → `degraded` **with the approved reserve retained**;
  zero capacity → `fallback`/`unavailable` by fallback health. The organizer
  view (`execution/health.py`) reports both the stored
  `laptop_capacity_slots` and the recomputed `official_reserve` per key so the
  discrepancy is visible during degradation.

## 11. Smaller additions recorded for completeness

| Item | Why (spec constraint served) | Where |
| --- | --- | --- |
| `GET /v1/admin/workspaces` organizer inventory | §15.5 requires operator visibility of per-workspace revision/epoch state during an incident | `backend/app/routers/workspace.py` (`admin_workspaces`, tenant-scoped) |
| `POST /v1/admin/execution/fallback/heartbeat` | §13.2's 2×10 s heartbeat detection needs a real heartbeat source for drills and the future runner agent | `backend/app/routers/execution.py` (`fallback_heartbeat` → `control.record_worker_heartbeat`) |
| `GET /v1/admin/execution/submissions/{id}/passes` | §9/§13.3 feedback release is gated on both passes + review signature; organizers need a read-only receipt verification view | `backend/app/routers/execution.py` (`submission_passes`, `judging.verify_pass_receipt`) |
| Shared evidence machinery `scripts/architecture/evidence.py` | §17.1 defines one common evidence schema for all harness runs; five scripts would otherwise each re-implement digests/thresholds/exit rules | `scripts/architecture/evidence.py` + the layout section of `scripts/architecture/README.md` |
| `reset_admission_state()` and the `MemorySyncKV` test double | §17.2 tests need deterministic admission buckets and IndexedDB behavior in CI without a browser | `backend/app/workspace.py`; `frontend/src/lib/workspace-sync/pending-store.ts` |
| Worker leader-cycle wiring of the four v3.6 scans | §7.2 auto path ("deadline auto-submit ... call one canonical submission service") and §12.4 P0_CORE need a single elected runner | `backend/worker.py` (`_run_auto_submit_scan_if_leader`: fenced auto-submit → materialization → execution cycle → advisory scan, each exception-isolated) |
| `GET /v1/workspaces` team workspace discovery | §6.1: identity derives from the session; clients need the server to tell them which workspaces exist | `backend/app/routers/workspace.py` (`my_workspaces`) |
| `POST /v1/testing/lease` | §17.2 stale-lease and lease-expiry drills need a REAL workspace lease with a drill-controlled TTL (the drill arms `ttl_s=0.5` and expects the next write to be refused) | `backend/app/routers/workspace.py` (`testing_lease` -> `workspace.sign_lease`) |
| `POST /v1/testing/revoke-membership` | §17.2 revocation drill: bumps `auth_version` under the per-workspace mutex and closes the notification sockets so the next change fails with a stale-lease error | `backend/app/routers/workspace.py` (`testing_revoke_membership` -> `workspace.revoke_workspace_access`) |
| `GET /v1/testing/compaction/status` | §20.1 compaction drill precondition: an OPEN level exists, so the post-event compaction drill must be refused | `backend/app/routers/workspace.py` (`testing_compaction_status`) |
| `POST /v1/testing/compaction` | §6.5/§20.1 post-event compaction drill with the fail-closed flag chain, stage-released gate and verified snapshot boundary | `backend/app/routers/workspace.py` (`testing_compaction`) |
