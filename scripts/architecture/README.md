# Architecture evidence harnesses (spec v3.6 §17, §20)

These five scripts are the **outside judge** for the v3.6 architecture: they turn
the decisive claims into runnable commands that exit **nonzero on any failed
predicate**. None grants event readiness by itself; a reviewer who did not
author the change signs the run (§17.1: missing evidence is a failure, not a
pass by narrative).

| Script | § | What it proves |
|---|---|---|
| `evidence.py` | 17.1 | shared evidence run record, threshold registry, case constants, exit helper |
| `durability_kill.py` | 20.1 / 17.2 | exactly-once change IDs survive API kills at commit boundaries |
| `route_measure.py` | 20.2 | editor-route bundle budgets, VPS-only origins, no CRDT dependency |
| `wifi_rehearsal.py` | 20.3 / 17.4 | §14.6 collaboration thresholds + independently recomputed §14 totals |
| `judging_drain.py` | 20.5 / 17.11 / 13.3 | two-pass drain inside the O19 approved window (12,600 s) |
| `worker_churn.py` | 20.4 / 17.7 | churn/placement audit (O18-conditional; `not_applicable` default) |

## Evidence output layout (§17.1)

Every invocation writes a run record to the `--out` directory:

```
docs/architecture-evidence/<run-id>/
  result.json     # §20 script output (per-change rows, measurements, gates, status)
  evidence.json   # §17.1 run record (digests, thresholds, fault points, gates, operator, reviewer, signature)
```

`run_id` is `<UTC timestamp>-<harness>-<6 hex>`. Pass `--out docs/architecture-evidence/<run-id>/result.json`
to follow the canonical layout; any other `--out` path relocates the whole run
directory (recorded in `evidence.json`). Exit code is `0` only for
`status: pass` (signed) or `status: not_applicable`; any failed gate gives `1`.

## Fault-hook contract (development-only; §20.1)

The workspace API exposes a one-shot kill switch that a rehearsal backend must
register behind a development flag:

```
POST /v1/testing/faults  {"point": "post_commit", "workspace_id": "<id>"}
-> 200 {"armed": true, "point": "post_commit", "workspace_id": "<id>"}
```

- `point` ∈ `post_commit | before_commit | compaction_boundary`.
- The fault is **one-shot**: the next commit boundary of that workspace
  terminates the API process (a supervisor restarts it; the harness polls
  `GET /v1/testing/health` for up to 30 s and records `reconnect_s`).
- Production builds must refuse the endpoint (403/404). The harness treats any
  refusal or absence as `backend_unavailable` and the run FAILS  -  the fault
  hook is part of the rehearsal contract, not an optional extra.

Endpoints the durability harness drives:

| Endpoint | Purpose |
|---|---|
| `POST /v1/testing/faults` | arm the one-shot kill (above); `200 {"armed": true, ...}` |
| `GET /v1/testing/health` | probe + reconnect polling |
| `GET /v1/testing/append-counts?workspace_id=…` | dev-only append audit: `{"counts": {client_change_id: n}}` |
| `PATCH /v1/workspaces/{id}/changes` | header `X-Workspace-Lease: <lease token>`; body `{client_change_id (UUID), base_revision, change_bytes, change_hash, recovery?}` where `change_bytes` is the canonical full-document string `json.dumps({"files": {path: {content, mode}}}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` and `change_hash` its SHA-256 hex (mirrors `app.workspace.encode_document`) → `200 {client_change_id, workspace_id, revision, change_hash, committed_at, replay}` / `409 IDEMPOTENCY_CONFLICT` / `409 REVISION_CONFLICT` with `error.details.{current_revision, state_hash, document}` |
| `GET /v1/workspaces/{id}/state` | current durable state: `{workspace_id, revision, snapshot_revision, state_hash, ...}` |
| `POST /v1/workspaces/{id}/resolve-conflict` | `{client_change_id, resolution: take-server|overwrite}` (explicit; no auto-merge) |
| `POST /v1/testing/lease` | `{workspace_id, ttl_s}` → `{"lease_token", ...}`; installs the harness lease used in the `X-Workspace-Lease` header (`--lease-token` overrides) |
| `POST /v1/testing/compaction` + `GET /v1/testing/compaction/status` | post-event compaction drill; refusal when an open level exists |
| `POST /v1/testing/lease`, `POST /v1/testing/revoke-membership` | §17.2 stale-lease / revoked-membership rejection checks |

The wifi harness additionally drives `POST /v1/auth/login`,
`POST /v1/workspaces/{team}/join`, lease renewal, and workspace freeze;
the drain harness reads `GET /v1/testing/official-jobs`.

## Running the harnesses

```bash
# 1. Durability: kill at each §20.1 boundary (repeat per --inject-at value)
python scripts/architecture/durability_kill.py \
  --api-url https://vps.example.com --workspace-id <uuid> --clients 4 \
  --inject-at post-commit --out docs/architecture-evidence/<run-id>/result.json

# 2. Route: built dist + Vite manifest (+ optional runtime capture)
python scripts/architecture/route_measure.py \
  --frontend-dist frontend/dist --manifest frontend/dist/.vite/manifest.json \
  --url https://vps.example.com/editor --browser chrome --cache cold \
  [--errors-json capture.json] \
  --out docs/architecture-evidence/<run-id>/result.json

# 3. WiFi rehearsal (case identity is validated against §14.1; declared
#    impairment profiles: 4 AP = 80ms/1%/10ms, 3 = 110/2/25, 2 = 150/3/40)
python scripts/architecture/wifi_rehearsal.py \
  --case cap72 --clients 72 --teams 18 --command-contexts 18 \
  --ap-profile 4 --impairment-rtt-ms 80 --loss-pct 1 --jitter-ms 10 \
  --out docs/architecture-evidence/<run-id>/result.json

# 4. Judging drain at the cap (offline verification of the §17.11 drill record)
python scripts/architecture/judging_drain.py --case cap72 --submissions 72 \
  --passes 2 --slots 1 --wall-limit-s 60 --window-start-s 10800 --window-end-s 23400 \
  --measured-per-attempt-s 76 --attempts-json attempts.json \
  --out docs/architecture-evidence/<run-id>/result.json

# 5. Worker churn  -  O18-disabled default (not_applicable, exit 0)
python scripts/architecture/worker_churn.py --self-test \
  --out docs/architecture-evidence/<run-id>/result.json
```

### Record formats

- **Route capture** (`--errors-json`): `{"browser", "cache", "captured_at",
  "requests": [{"url", "status", "transferred_bytes"}],
  "runtime_errors": [{"message", "source", "line", "column"}]}`. Without it the
  origin/runtime/unrequested-fetch gates FAIL (missing evidence), while the
  bundle arithmetic still evaluates and is recorded.
- **Drain attempts** (`--attempts-json`): `{"case", "feedback_released_at",
  "review_signature", "independent_reviewer", "execution_locations":
  {"default": "isolated_fallback_vm"}, "submissions": [{"submission_id",
  "attempts": [{"pass": "A"|"B", "started_at", "accepted_at", "accepted": true,
  "verdict", "per_test_score", "location"}]}]}`.
- **Worker churn**: inventory `{"o18": {"enabled": bool}, "workers":
  [{"worker_id", "capabilities": {arch, cpu_cores, ram_mb, disk_mb,
  toolchains}, "state"}]}`; schedule `{"events": [{"at_s", "type":
  join|leave|sleep|wake|revoke, "worker_id"}]}`; jobs `{"jobs": [{"job_id",
  "kind", "dispatched_to", "dispatched_at_s", "enqueued_at_s",
  "required_capabilities", "accepted_result_ids", "accepted_at_s",
  "detected_lost_capacity_s", "lease_recovered_at_s", "cancel_requested_at_s",
  "cancelled_at_s", "terminated_at_s", "cleaned_at_s"}]}`.

### Compression basis

`route_measure.py` records raw, gzip-9 and Brotli-11 bytes per asset. The
`brotli` PyPI package is used when importable; otherwise the output records
`brotli_available: false` and the §20.2 budget predicates are computed on
gzip-9 (the fallback is stated in `compression_basis`, never silent).

### Margin discipline (§13.3)

`judging_drain.py` keeps the three §13.3 numbers apart: the 60 s wall limit,
the 75 s per-attempt design target (margin accounting, never a pass/fail
ceiling  -  76-87 s is REPORTED and passes while `measured_drain <= 12,600 s`),
and the 87.5 s window break-even. Only a drain above 12,600 s fails and forces
a recorded O19 owner decision or additional isolated slots.

### Current status

`wifi_rehearsal.py` and `judging_drain.py` evaluate their arithmetic
predicates offline today; the durability/wifi live drives and the official-jobs
observation require the backend components listed above. Unit tests live in
`backend/tests/test_architecture_harnesses.py` (no database needed).
