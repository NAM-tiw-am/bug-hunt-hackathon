"""Common evidence schema and harness utilities (spec v3.6 §17.1, §20).

Every architecture harness writes a machine-readable evidence record for its
run under ``docs/architecture-evidence/<run-id>/`` and exits nonzero on any
failed predicate.  This module is the single source of truth for:

- the §17.1 evidence run record (all named fields),
- the numeric threshold registry every harness predicates against,
- shared case constants (preset50 / cap72) from §13.3 and §14,
- the exit-nonzero-on-failed-predicate helper,
- percentile math and digest helpers used across the harnesses,
- the §6.3 canonical workspace change payload (change_bytes + change_hash over
  exactly those bytes) shared by the live-drive harnesses.

A reviewer who did not author the change signs the run; missing evidence is a
failure, not a pass by narrative.

``review_signature`` is a HARNESS SELF-SIGNATURE, not a human sign-off: the
harness binds the run id, the exact ``result.json`` bytes and the recorded repo
digests so the artifacts it produced are tamper-evident. It does not identify an
independent reviewer and it does NOT satisfy any requirement for a real signed
evidence run (§17.1 still requires a reviewer who did not author the change to
accept the run). ``completeness_problems()`` records this limitation on every
harness-only run that finalizes as ``pass``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MIB = 1024 * 1024
KIB = 1024

# ---------------------------------------------------------------------------
# §17.1 evidence schema
# ---------------------------------------------------------------------------

#: Canonical field names of the common evidence run record (§17.1).
SCHEMA_FIELDS: tuple[str, ...] = (
    "run_id",
    "architecture_sha256",
    "code_sha256",
    "config_sha256",
    "vps_allocation",
    "hardware",
    "browser_versions",
    "ap_topology",
    "uplink_profile",
    "impairment_profile",
    "worker_inventory",
    "editor_bundle_manifest",
    "compute_profile_digests",
    "toolchain_artifact_bytes",
    "clipboard_policy_version",
    "provider_approval_ids",
    "provider_profile_ids",
    "provider_quota_snapshot",
    "advisory_payload_hashes",
    "calibration_version",
    "fallback_allocation",
    "traffic_formula_inputs",
    "start_time",
    "end_time",
    "thresholds",
    "measurements",
    "fault_injection_points",
    "gates",
    "log_hashes",
    "artifact_hashes",
    "operator",
    "independent_reviewer",
    "review_signature",
)


def utc_now_iso() -> str:
    """Current UTC time as an ISO-8601 string (DTZ-safe, always Z-suffixed)."""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_run_id(prefix: str) -> str:
    """Run id: UTC timestamp + harness name + short random suffix."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{prefix}-{secrets.token_hex(3)}"


def bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def directory_digest(paths: dict[str, Path]) -> str:
    """Merkle-style digest over ``{relpath: path}``: sha256 of sorted relpath+hash lines."""
    lines = []
    for rel in sorted(paths):
        lines.append(f"{rel}:{file_sha256(paths[rel])}")
    return bytes_sha256("\n".join(lines).encode("utf-8"))


def default_repo_digests(repo_root: Path) -> dict[str, str | None]:
    """Best-effort §17.1 digests: architecture docs, backend/app code, deployed config.

    Fields are ``None`` when the source tree is absent so callers can record
    ``null`` instead of inventing a value.
    """
    arch_files: dict[str, Path] = {}
    arch_dir = repo_root / "docs"
    if arch_dir.is_dir():
        for p in sorted(arch_dir.glob("*.md")):
            arch_files[p.name] = p
    code_files: dict[str, Path] = {}
    code_dir = repo_root / "backend" / "app"
    if code_dir.is_dir():
        for p in sorted(code_dir.rglob("*.py")):
            code_files[str(p.relative_to(repo_root))] = p
    config_files: dict[str, Path] = {}
    for rel in ("backend/.env", "backend/.env.production", "organizer/.env"):
        p = repo_root / rel
        if p.is_file():
            config_files[rel] = p
    return {
        "architecture_sha256": directory_digest(arch_files) if arch_files else None,
        "code_sha256": directory_digest(code_files) if code_files else None,
        "config_sha256": directory_digest(config_files) if config_files else None,
    }


def write_json(path: Path, payload: Any) -> Path:
    """Atomic JSON write (parents created)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolation percentile (numpy ``linear`` method) of a value list.

    Returns ``None`` for an empty list  -  a missing distribution is never a 0.
    """
    if not values:
        return None
    vs = sorted(values)
    if len(vs) == 1:
        return float(vs[0])
    pos = (len(vs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(vs) - 1)
    frac = pos - lo
    return float(vs[lo] + (vs[hi] - vs[lo]) * frac)


def distribution(values: list[float]) -> dict[str, float | int | None]:
    """p50/p95/p99/max summary for one cohort (§17.4 requires distributions, not averages)."""
    return {
        "n": len(values),
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
        "p99": percentile(values, 0.99),
        "max": max(values) if values else None,
    }


# ---------------------------------------------------------------------------
# Threshold registry  -  exact values from §13.3, §14, §14.5, §14.6, §17.7, §20
# ---------------------------------------------------------------------------

THRESHOLDS: dict[str, float | int] = {
    # §14.6 collaboration thresholds
    "durable_receipt_p95_ms": 750,
    "durable_receipt_p99_ms": 2000,
    "teammate_visibility_p95_ms": 1000,
    "teammate_visibility_p99_ms": 2000,
    "reconnect_convergence_max_s": 30,
    "content_reconnect_p95_s": 10,
    "content_reconnect_p99_s": 30,
    "soak_unplanned_disconnect_max_pct": 5.0,
    "per_ap_avg_bandwidth_mib_s": 5,
    "per_ap_p95_bandwidth_mib_s": 15,
    "per_ap_capacity_utilization_max": 0.80,
    "cold_assets_p95_completion_s": 900,  # <= 15 minutes after cache clear
    "recovery_p95_completion_s": 900,
    "freeze10_p95_s": 15,
    "freeze10_p99_s": 30,
    "freeze18_p95_s": 30,
    "freeze18_p99_s": 60,
    "vps_nic_p95_utilization_max": 0.50,
    "vps_nic_sustained_utilization_max": 0.70,
    # §20.2 route budget (compressed bytes)
    "incremental_editor_budget_bytes": 250 * KIB,
    "cold_assets_budget_bytes_per_client": 2 * MIB,
    # §13.3 / §20.5 drain arithmetic
    "judging_wall_limit_s": 60,
    "judging_design_target_per_attempt_s": 75,
    "judging_window_s": 12600,
    "judging_window_start_s": 10800,  # O19: T+180
    "judging_window_end_s": 23400,  # O19: T+390
    "judging_passes_per_submission": 2,
    "judging_slots": 1,
    # §14.2 / §14.4 terminal-output and bulk caps
    "terminal_output_rate_mib_s": 1,
    "terminal_output_burst_mib": 2,
    "event_duration_s": 10800,
    "terminal_bound_strict_mib": 10802,
    "replay_requests_per_session": 18,
    "replay_bytes_per_request": 64 * KIB,
    "cold_assets_mib_per_client": 2,
    "full_workspace_mib_per_client": 8,
    "bulk_transfer_window_s": 900,  # 15-minute reserve
    # §17.7 worker lifecycle timings
    "worker_loss_detection_max_s": 25,
    "lease_recovery_max_s": 30,
    "cancellation_propagation_max_s": 2,
    "cleanup_max_s": 5,
    # §14.2 autosave / change shape
    "autosave_attempts_per_client_s": 2,
    "avg_change_bytes": KIB,
    "max_change_bytes": 32 * KIB,
    "revision_notification_bytes": 128,
    "notification_recipients": 5,
    "presence_bytes_per_update": 250,
    "presence_interval_s": 15,
}

#: §14.1 declared impairment profiles (AP count -> RTT ms / loss % / jitter ms).
AP_PROFILES: dict[int, dict[str, float]] = {
    4: {"rtt_ms": 80, "loss_pct": 1.0, "jitter_ms": 10},
    3: {"rtt_ms": 110, "loss_pct": 2.0, "jitter_ms": 25},
    2: {"rtt_ms": 150, "loss_pct": 3.0, "jitter_ms": 40},
}

#: Case constants (§13.3, §14.1, §14.2). Derived fields are recomputed, never trusted.
CASES: dict[str, dict[str, Any]] = {
    "preset50": {
        "participants": 50,
        "teams": 10,
        "command_contexts": 10,
        "submissions": 40,
        "attempts": 80,
        "pure_wall_bound_s": 4800,
        "overhead_bound_s": 6000,
        "overhead_per_attempt_s": 15,
        "cold_assets_mib": 100,
        "recovery_mib": 400,
        "replay_total_mib": 11.25,
        "dns_tls_setup_mib": 1.5625,
        "warm_cache_checks_mib": 28.125,
        "reconnect_handshakes_mib": 4.6875,
        "ten_change_burst_mib": 15.625,
        "raw_peak_change_ingress_mib_s": 3.125,
        "peak_change_ingress_mib_s": 0.0977,
        "notification_egress_mib_s": 0.0610,
        "terminal_output_sessions": 10,
        "practice_queue_limit": 18,
    },
    "cap72": {
        "participants": 72,
        "teams": 18,
        "command_contexts": 18,
        "submissions": 72,
        "attempts": 144,
        "pure_wall_bound_s": 8640,
        "overhead_bound_s": 10800,
        "overhead_per_attempt_s": 15,
        "cold_assets_mib": 144,
        "recovery_mib": 576,
        "replay_total_mib": 20.25,
        "dns_tls_setup_mib": 2.25,
        "warm_cache_checks_mib": 40.5,
        "reconnect_handshakes_mib": 6.75,
        "ten_change_burst_mib": 22.5,
        "raw_peak_change_ingress_mib_s": 4.5,
        "peak_change_ingress_mib_s": 0.1406,
        "notification_egress_mib_s": 0.0879,
        "terminal_output_sessions": 18,
        "practice_queue_limit": 72,
    },
}

#: §14.5 transfer-time table, recomputed and cross-checked by wifi_rehearsal.py.
#: rows: (label, MiB, seconds, cap MiB/s expected at stated cap)
TRANSFER_TIME_ROWS: tuple[dict[str, Any], ...] = (
    {"scenario": "preset_cold_assets", "mib": 100, "window_s": 900, "cap_mib_s": 1},
    {"scenario": "cap_cold_assets", "mib": 144, "window_s": 900, "cap_mib_s": 4},
    {"scenario": "preset_full_workspace_recovery", "mib": 400, "window_s": 900, "cap_mib_s": 1},
    {"scenario": "cap_full_workspace_recovery", "mib": 576, "window_s": 900, "cap_mib_s": 4},
    {"scenario": "cap_combined_cold_plus_recovery", "mib": 720, "window_s": 900, "cap_mib_s": 4},
)


def transfer_time_row(mib: float, window_s: float, cap_mib_s: float) -> dict[str, float]:
    """§14.5 arithmetic for ``B`` MiB over ``t`` seconds.

    Required decimal Mb/s = ``B * 2^20 * 8 / (t * 10^6)``; a 30 % headroom
    target multiplies by 1.3; completion time at the stated cap is ``B / cap``.
    """
    required_mib_s = mib / window_s
    required_mbps = mib * MIB * 8 / (window_s * 10**6)
    return {
        "mib": mib,
        "window_s": window_s,
        "required_mib_s": round(required_mib_s, 4),
        "required_mbps": round(required_mbps, 4),
        "required_mbps_with_30pct_headroom": round(required_mbps * 1.3, 4),
        "time_at_cap_s": round(mib / cap_mib_s, 2),
    }


def terminal_output_bounds(event_duration_s: float | None = None) -> dict[str, float]:
    """§14.2 terminal-output bound: 1 MiB/s x event duration, plus 2 MiB burst.

    The 180 MiB figure from the prior review was a minutes/seconds unit error
    (1 MiB/s x 180 s); it is retained only as a units cross-check.
    """
    duration = THRESHOLDS["event_duration_s"] if event_duration_s is None else event_duration_s
    rate = THRESHOLDS["terminal_output_rate_mib_s"]
    burst = THRESHOLDS["terminal_output_burst_mib"]
    sustained = rate * duration
    return {
        "rate_mib_s": rate,
        "event_duration_s": duration,
        "sustained_volume_mib": sustained,
        "strict_bucket_bound_mib": sustained + burst,
        "units_crosscheck_180s_mib": rate * 180,
        "sustained_mbps": round(rate * MIB * 8 / 10**6, 4),
        "sustained_mbps_with_30pct_headroom": round(rate * MIB * 8 / 10**6 * 1.3, 4),
    }


def replay_total_mib(command_contexts: int) -> float:
    """§14.2 terminal replay: 64 KiB/request x 18 requests/session x contexts."""
    per_req_mib = THRESHOLDS["replay_bytes_per_request"] / MIB
    return per_req_mib * THRESHOLDS["replay_requests_per_session"] * command_contexts


def notification_egress_mib_s(attempts_per_second: float) -> float:
    """§14.2 revision-notification egress: 128 B x rev/s x 5 recipients / 2^20."""
    return THRESHOLDS["revision_notification_bytes"] * attempts_per_second * THRESHOLDS["notification_recipients"] / MIB


def peak_change_ingress_mib_s(attempts_per_second: float) -> float:
    """§14.2 average-size peak change ingress: attempts/s x 1 KiB / 2^20."""
    return attempts_per_second * THRESHOLDS["avg_change_bytes"] / MIB


def autosave_attempts_per_second(participants: int) -> float:
    """§14.2 autosave peak attempts: 2 attempts/client/s."""
    return participants * THRESHOLDS["autosave_attempts_per_client_s"]


def workspace_change_payload(
    client_change_id: str, base_revision: int, content: str, *, path: str = "note.txt", recovery: bool = False
) -> dict[str, Any]:
    """§6.3 ``PATCH /v1/workspaces/{id}/changes`` body.

    ``change_bytes`` is the canonical full-document string (mirrors
    ``app.workspace.encode_document`` exactly: ``json.dumps({"files": ...},
    sort_keys=True, separators=(",", ":"), ensure_ascii=False)``) and
    ``change_hash`` its SHA-256 hex over exactly those bytes. The server
    re-hashes the submitted ``change_bytes`` and rejects a mismatch
    (``VALIDATION_ERROR``), so a hash computed over any other bytes than the
    exact payload submitted is always a stale hash. ``client_change_id`` must
    be a UUID string of 32-64 characters (``ChangeIn`` bounds and the
    ``workspace_revisions.client_change_id`` uuid column).
    """
    files = {path: {"content": content, "mode": "100644"}}
    change_bytes = json.dumps({"files": files}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {
        "client_change_id": client_change_id,
        "base_revision": int(base_revision),
        "change_bytes": change_bytes,
        "change_hash": bytes_sha256(change_bytes.encode("utf-8")),
        "recovery": bool(recovery),
    }


def drain_window_break_even(window_seconds: float, attempts: int) -> float:
    """§13.3 window break-even: window_seconds / (submissions x passes)."""
    return window_seconds / attempts


# ---------------------------------------------------------------------------
# Evidence run record and gates
# ---------------------------------------------------------------------------

#: Outcome values a gate dimension may carry.
GATE_PASS = "pass"
GATE_FAIL = "fail"
GATE_NOT_APPLICABLE = "not_applicable"
#: A gate that could not execute because a required backend endpoint is absent.
GATE_BACKEND_UNAVAILABLE = "backend_unavailable"

#: Status values for the run as a whole.
STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_NOT_APPLICABLE = "not_applicable"

#: Sentinel harness CLIs historically recorded when no operator was provided
#: (FINDING 6): it is NOT an operator identity, and completeness_problems maps
#: it exactly like a missing one so it can never bypass the hard check below.
OPERATOR_UNRECORDED = "unrecorded"
#: Explicit identity for a run the harness executed itself with no human
#: operator (offline replays, self-checks). Like the harness-self review
#: signature, it documents the run instead of claiming provenance it lacks:
#: the gap stays recorded in completeness_problems without flipping the status.
OPERATOR_HARNESS_SELF = "harness-self"

#: Completeness problems that make a passing run dishonest (not merely
#: incomplete): an evidence run with no recorded operator has no provenance at
#: all, so finalize_status refuses to finalize it as pass. The remaining
#: completeness problems (empty evidence fields, a pass recorded without an
#: independent reviewer) are recorded on the run for the independent reviewer
#: (§17.1) but do not flip the status: a harness self-run is a pass candidate
#: whose record states that it is not a signed acceptance.
HARD_COMPLETENESS_PROBLEMS: frozenset[str] = frozenset({"operator not recorded"})


@dataclass
class EvidenceRun:
    """§17.1 evidence run record for one harness invocation."""

    script: str
    run_id: str
    start_time: str = field(default_factory=utc_now_iso)
    end_time: str | None = None
    architecture_sha256: str | None = None
    code_sha256: str | None = None
    config_sha256: str | None = None
    vps_allocation: Any = None
    hardware: Any = None
    browser_versions: Any = None
    ap_topology: Any = None
    uplink_profile: Any = None
    impairment_profile: Any = None
    worker_inventory: Any = None
    editor_bundle_manifest: Any = None
    compute_profile_digests: Any = None
    toolchain_artifact_bytes: Any = None
    clipboard_policy_version: Any = None
    provider_approval_ids: Any = None
    provider_profile_ids: Any = None
    provider_quota_snapshot: Any = None
    advisory_payload_hashes: Any = None
    calibration_version: Any = None
    fallback_allocation: Any = None
    traffic_formula_inputs: Any = None
    thresholds: dict[str, Any] = field(default_factory=dict)
    measurements: dict[str, Any] = field(default_factory=dict)
    fault_injection_points: list[dict[str, Any]] = field(default_factory=list)
    gates: dict[str, dict[str, Any]] = field(default_factory=dict)
    log_hashes: dict[str, str] = field(default_factory=dict)
    artifact_hashes: dict[str, str] = field(default_factory=dict)
    operator: str | None = None
    independent_reviewer: str | None = None
    review_signature: str | None = None
    # None = derive from the gates + completeness when the run is finalized; an
    # explicitly declared value (fail / not_applicable) is never upgraded.
    status: str | None = None
    not_applicable_reason: str | None = None
    required_endpoints: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def set_digests(self, digests: dict[str, str | None]) -> None:
        self.architecture_sha256 = digests.get("architecture_sha256")
        self.code_sha256 = digests.get("code_sha256")
        self.config_sha256 = digests.get("config_sha256")

    # -- gates ------------------------------------------------------------
    def gate(self, gate_id: str, dimension: str, outcome: str, detail: str | None = None) -> None:
        """Record pass/fail by gate and dimension (§17.1)."""
        entry = self.gates.setdefault(gate_id, {"gate_id": gate_id, "passed": True, "dimensions": {}})
        entry["dimensions"][dimension] = {
            "outcome": outcome,
            "detail": detail,
            "recorded_at": utc_now_iso(),
        }
        if outcome in (GATE_FAIL, GATE_BACKEND_UNAVAILABLE):
            # missing evidence (backend unavailable) is a failure, never a pass (§17.1)
            entry["passed"] = False
        if outcome in (GATE_NOT_APPLICABLE,) and entry["passed"]:
            entry["dimensions"][dimension]["informational"] = True

    def evaluate_gate(self, gate_id: str, dimension: str, predicate_ok: Any, detail: str) -> None:
        """Record a single-dimension gate from a boolean predicate or an outcome constant."""
        if isinstance(predicate_ok, str):
            self.gate(gate_id, dimension, predicate_ok, detail)
        else:
            self.gate(gate_id, dimension, GATE_PASS if predicate_ok else GATE_FAIL, detail)

    def record_fault(self, point: str, detail: dict[str, Any]) -> None:
        self.fault_injection_points.append({"point": point, "detail": detail})

    def finalize_status(self) -> str:
        """Overall status, honestly derived.

        - an explicitly declared ``not_applicable`` wins (§20.4 conditional gate);
        - an explicitly declared ``fail`` is never upgraded to pass;
        - any failed gate forces fail;
        - a pass candidate must additionally have no hard completeness problem
          (``HARD_COMPLETENESS_PROBLEMS``): unmet completeness requirements force
          the honest status instead of a narrative pass (§17.1). Remaining
          completeness problems stay recorded on the run for the reviewer.
        """
        if self.status == STATUS_NOT_APPLICABLE:
            return STATUS_NOT_APPLICABLE
        if self.status == STATUS_FAIL:
            return STATUS_FAIL
        if any(not g["passed"] for g in self.gates.values()):
            return STATUS_FAIL
        hard = [p for p in self.completeness_problems(STATUS_PASS) if p in HARD_COMPLETENESS_PROBLEMS]
        if hard:
            return STATUS_FAIL
        return STATUS_PASS

    def completeness_problems(self, status: str | None = None) -> list[str]:
        """§17.1: missing evidence is a failure, not a pass by narrative.

        ``status`` evaluates the record against a candidate status (used by
        ``finalize_status`` before the run status is final); it defaults to the
        current run status.
        """
        status = self.status if status is None else status
        problems: list[str] = []
        empty_fields = [
            f
            for f in SCHEMA_FIELDS
            if f not in ("run_id", "start_time", "end_time", "status", "not_applicable_reason")
            and (getattr(self, f) in (None, {}, []))
        ]
        if empty_fields and status != STATUS_NOT_APPLICABLE:
            problems.append("evidence fields empty: " + ", ".join(sorted(empty_fields)))
        if not self.operator or self.operator == OPERATOR_UNRECORDED:
            # FINDING 6: the "unrecorded" sentinel is not an operator identity;
            # recording it (or recording nothing) keeps the hard problem live.
            problems.append("operator not recorded")
        elif self.operator == OPERATOR_HARNESS_SELF:
            problems.append("operator recorded as harness-self (no human operator; not a signed run)")
        if status == STATUS_PASS and not (self.independent_reviewer and self.review_signature):
            problems.append("pass recorded without independent reviewer / review signature")
        return problems

    # -- output -----------------------------------------------------------
    def to_record(self) -> dict[str, Any]:
        self.end_time = self.end_time or utc_now_iso()
        self.status = self.finalize_status()
        record = {name: getattr(self, name) for name in SCHEMA_FIELDS}
        record["start_time"] = self.start_time
        record["end_time"] = self.end_time
        record["status"] = self.status
        record["not_applicable_reason"] = self.not_applicable_reason
        record["required_endpoints"] = self.required_endpoints
        record["completeness_problems"] = self.completeness_problems()
        record["extra"] = self.extra
        record["schema"] = "architecture-evidence/17.1"
        record["script"] = self.script
        return record

    def write_run(self, out_path: Path, result: dict[str, Any], logs: dict[str, str] | None = None) -> dict[str, Path]:
        """Write result JSON + evidence record; retain hashes of both with the run.

        ``out_path`` is the --out value; its parent directory is the run
        directory (recommended: ``docs/architecture-evidence/<run-id>/``).

        Ordering guarantee (§17.1): the run status is FINALIZED FIRST and
        injected into the result envelope before ``result.json`` is written, so
        ``artifact_hashes["result.json"]`` always covers the final bytes (never
        a stale/empty status) and ``review_signature`` binds exactly the bytes
        on disk. If ``result`` carries a ``status`` key it is overwritten with
        the finalized value; callers must not rewrite the file afterwards.
        """
        run_dir = out_path.parent
        self.status = self.finalize_status()
        if isinstance(result, dict) and "status" in result:
            result["status"] = self.status
        result_path = write_json(out_path, result)
        self.log_hashes = {name: bytes_sha256(text.encode("utf-8")) for name, text in (logs or {}).items()}
        result_bytes = result_path.read_bytes()
        self.artifact_hashes = {"result.json": bytes_sha256(result_bytes)}
        self.review_signature = harness_self_signature(
            self.run_id,
            result_bytes,
            {
                "architecture_sha256": self.architecture_sha256,
                "code_sha256": self.code_sha256,
                "config_sha256": self.config_sha256,
            },
        )
        evidence_path = write_json(run_dir / "evidence.json", self.to_record())
        return {"result": result_path, "evidence": evidence_path, "run_dir": run_dir}


def harness_self_signature(run_id: str, result_bytes: bytes, digests: dict[str, str | None]) -> str:
    """Harness self-signature over the reviewer-observable artifacts of a run.

    Binds the run id, the exact ``result.json`` bytes written to disk and the
    repo digests recorded on the run. This is a tamper-evidence checksum the
    harness computes over its own output; it is NOT a human sign-off, it does
    not identify an independent reviewer, and it does NOT satisfy any
    requirement for a real signed evidence run (§17.1: a reviewer who did not
    author the change signs the run). The ``harness-self:`` prefix keeps the
    nature of the value self-describing inside evidence.json.
    """
    payload = {
        "kind": "harness-self-signature/v1",
        "run_id": run_id,
        "result_json_sha256": bytes_sha256(result_bytes),
        "architecture_sha256": digests.get("architecture_sha256"),
        "code_sha256": digests.get("code_sha256"),
        "config_sha256": digests.get("config_sha256"),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "harness-self:" + bytes_sha256(canonical)


def finish(evidence_run: EvidenceRun, result: dict[str, Any], out_path: Path) -> tuple[int, dict[str, Path]]:
    """Write the run and return the process exit code: nonzero on any failed predicate.

    The status is (re-)finalized here, so the exit code always reflects the
    final honest status: 0 only for a clean pass or an explicitly declared
    not_applicable; 1 for a failed predicate, an unmet hard completeness
    requirement, or an explicitly declared failure.
    """
    paths = evidence_run.write_run(out_path, result)
    status = evidence_run.finalize_status()
    exit_code = 0 if status in (STATUS_PASS, STATUS_NOT_APPLICABLE) else 1
    return exit_code, paths


def build_parser(description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    return parser


def resolve_repo_root() -> Path:
    """Repo root when the harness runs from a checkout (scripts/architecture/x.py)."""
    here = Path(__file__).resolve().parent
    repo = here.parent.parent
    if (repo / "backend").is_dir():
        return repo
    return Path(os.environ.get("BUG_HUNT_REPO_ROOT", Path.cwd()))
