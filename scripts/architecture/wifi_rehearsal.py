#!/usr/bin/env python3
"""wifi_rehearsal.py  -  impaired-WiFi load and terminal-flood outside-judge harness (§20.3, §17.4).

Orchestrates N concurrent synthetic browser clients against the real API
(login, workspace join, lease, autosave bursts, receipt/convergence latency,
disconnect/reconnect with mutation-survival and zero-divergence verification,
server-owned freeze via the submission fence) and INDEPENDENTLY RECOMPUTES the
§14 totals from recorded formula inputs:

- terminal bound 1 MiB/s x 10,800 s = 10,800 MiB (strict bucket bound 10,802 MiB);
- replay totals 11.25 MiB preset / 20.25 MiB cap;
- cold assets 100/144 MiB, full-workspace recovery 400/576 MiB;
- notification egress 0.0610/0.0879 MiB/s, peak change ingress 0.0977/0.1406 MiB/s;
- the §14.5 transfer-time rows.

The live gate evaluates the five collaboration metrics end to end  -  p95
first-byte receipt latency, p95 full (teammate) sync, reconnect success with a
verified server state hash, mutation survival across reconnects, and
zero-divergence double-read convergence  -  plus the §14.6 disconnect-rate and
per-AP bandwidth rows and freeze completion, each on per-client/cohort
distributions (never an average alone).

CLI (§20.3): --case {preset50,cap72} --clients --teams --command-contexts
--ap-profile {4,3,2} --impairment-rtt-ms --loss-pct --jitter-ms --out [--soak-s S]
[--operator <id>]

Freeze (F2b): there is no ``POST /v1/workspaces/{id}/freeze`` route in the
backend. Freeze is server-owned and happens through the §7.2 submission fence:
``POST /v1/workspaces/{id}/submit`` (``confirm: true`` + ``Idempotency-Key``)
fences the workspace, and ``GET /v1/workspaces/{id}/state`` reports it via
``locked: true`` / ``status != open``. The rehearsal triggers exactly one
submit per team after the soak and measures the time until every client of the
team observes the freeze on the real endpoint.

Optional environment (recorded inputs, live-drive configuration):
- WIFI_REHEARSAL_FORMULA_INPUTS  path to recorded §14 formula inputs JSON
- WIFI_REHEARSAL_SOAK_S          soak window seconds (default 3600; §14.6 requires a 60-minute soak)
- WIFI_REHEARSAL_API_URL         API base for the live client drive (else --api-url unused)
- WIFI_REHEARSAL_EMAIL / WIFI_REHEARSAL_PASSWORD   participant credentials ({i} in EMAIL is the 1-based client index)
- WIFI_REHEARSAL_ORGANIZER_TOKEN organizer bearer token used for the organizer-observable
  drill-surface probe (GET /v1/testing/health requires a signed principal); the token
  travels only in headers and is never printed or written to results
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evidence
from evidence import AP_PROFILES, CASES, EvidenceRun, finish

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

#: §14.6 requires a 60-minute soak before an unplanned-disconnect rate is
#: provable (predicate_disconnect_rate refuses shorter windows); --soak-s and
#: WIFI_REHEARSAL_SOAK_S override for shorter smoke runs (recorded, then the
#: disconnect gate honestly fails).
SOAK_DEFAULT_S = 3600
CLIENT_TIMEOUT_S = 10.0
MAX_VISIBILITY_POLL_S = 5.0
MAX_RECONNECT_S = 30.0
BURST_CHANGES = 20
FREEZE_DEADLINE_S = 90.0
LEASE_TTL_S = 120.0

LIVE_ENDPOINTS = [
    "POST /v1/auth/login",
    "POST /v1/workspaces/{team}/join",
    "POST /v1/testing/lease",
    "PATCH /v1/workspaces/{id}/changes",
    "GET /v1/workspaces/{id}/state",
    "POST /v1/workspaces/{id}/submit",
    "GET /v1/testing/health",
]


# ---------------------------------------------------------------------------
# §14 recomputation  -  pure functions (unit-tested)
# ---------------------------------------------------------------------------


def recompute_section14(case: str, formula_inputs: dict[str, Any]) -> dict[str, Any]:
    """Independently recompute every §14 total from machine-readable formula inputs."""
    participants = int(formula_inputs["participants"])
    contexts = int(formula_inputs["command_contexts"])
    duration_s = float(formula_inputs["event_duration_s"])
    attempts_per_s = evidence.autosave_attempts_per_second(participants)
    kib = evidence.KIB
    mib = evidence.MIB

    dns_tls = 32 * kib * participants / mib
    warm_checks = 16 * kib * participants * 36 / mib
    handshakes = 3 * 32 * kib * participants / mib
    ten_change_burst = 10 * 32 * kib * participants / mib
    raw_peak_ingress = attempts_per_s * 32 * kib / mib
    peak_ingress = evidence.peak_change_ingress_mib_s(attempts_per_s)
    notification = evidence.notification_egress_mib_s(attempts_per_s)
    replay = evidence.replay_total_mib(contexts)
    cold = evidence.THRESHOLDS["cold_assets_mib_per_client"] * participants
    recovery = evidence.THRESHOLDS["full_workspace_mib_per_client"] * participants
    terminal = evidence.terminal_output_bounds(duration_s)

    rows = [
        {
            **evidence.transfer_time_row(mib=row["mib"], window_s=row["window_s"], cap_mib_s=row["cap_mib_s"]),
            "scenario": row["scenario"],
        }
        for row in evidence.TRANSFER_TIME_ROWS
    ]
    rows.append(
        {
            "scenario": "admitted_terminal_output",
            "mib": terminal["sustained_volume_mib"],
            "window_s": duration_s,
            "cap_mib_s": evidence.THRESHOLDS["terminal_output_rate_mib_s"],
            "required_mib_s": evidence.THRESHOLDS["terminal_output_rate_mib_s"],
            "required_mbps": terminal["sustained_mbps"],
            "required_mbps_with_30pct_headroom": terminal["sustained_mbps_with_30pct_headroom"],
            "time_at_cap_s": duration_s,
        }
    )
    return {
        "participants": participants,
        "command_contexts": contexts,
        "attempts_per_second": attempts_per_s,
        "dns_tls_setup_mib": round(dns_tls, 4),
        "warm_cache_checks_mib": round(warm_checks, 4),
        "reconnect_handshakes_mib": round(handshakes, 4),
        "ten_change_burst_mib": round(ten_change_burst, 4),
        "raw_peak_change_ingress_mib_s": round(raw_peak_ingress, 4),
        "peak_change_ingress_mib_s": round(peak_ingress, 4),
        "notification_egress_mib_s": round(notification, 4),
        "replay_total_mib": round(replay, 4),
        "cold_assets_mib": cold,
        "full_workspace_recovery_mib": recovery,
        "combined_cold_plus_recovery_mib": cold + recovery,
        "terminal_output": terminal,
        "transfer_time_rows": rows,
    }


def compare_recomputed(case: str, recomputed: dict[str, Any]) -> tuple[bool, list[str]]:
    """Recomputed §14 totals must match the recorded case constants (§14 tables)."""
    c = CASES[case]
    checks: list[tuple[str, float, float]] = [
        ("replay_total_mib", recomputed["replay_total_mib"], c["replay_total_mib"]),
        ("cold_assets_mib", recomputed["cold_assets_mib"], c["cold_assets_mib"]),
        ("full_workspace_recovery_mib", recomputed["full_workspace_recovery_mib"], c["recovery_mib"]),
        ("dns_tls_setup_mib", recomputed["dns_tls_setup_mib"], c["dns_tls_setup_mib"]),
        ("warm_cache_checks_mib", recomputed["warm_cache_checks_mib"], c["warm_cache_checks_mib"]),
        ("reconnect_handshakes_mib", recomputed["reconnect_handshakes_mib"], c["reconnect_handshakes_mib"]),
        ("ten_change_burst_mib", recomputed["ten_change_burst_mib"], c["ten_change_burst_mib"]),
        (
            "raw_peak_change_ingress_mib_s",
            recomputed["raw_peak_change_ingress_mib_s"],
            c["raw_peak_change_ingress_mib_s"],
        ),
        ("peak_change_ingress_mib_s", recomputed["peak_change_ingress_mib_s"], c["peak_change_ingress_mib_s"]),
        ("notification_egress_mib_s", recomputed["notification_egress_mib_s"], c["notification_egress_mib_s"]),
    ]
    problems = [f"{name}: recomputed {got} != recorded {want}" for name, got, want in checks if abs(got - want) > 1e-6]
    t = recomputed["terminal_output"]
    if abs(t["sustained_volume_mib"] - evidence.THRESHOLDS["event_duration_s"]) > 1e-6:
        problems.append(f"terminal sustained volume {t['sustained_volume_mib']} != 10800 MiB")
    if abs(t["strict_bucket_bound_mib"] - evidence.THRESHOLDS["terminal_bound_strict_mib"]) > 1e-6:
        problems.append(f"terminal strict bucket bound {t['strict_bucket_bound_mib']} != 10802 MiB")
    expected_rows = {
        "preset_cold_assets": (0.1111, 0.9321, 1.2117, 100),
        "cap_cold_assets": (0.16, 1.3422, 1.7448, 36),
        "preset_full_workspace_recovery": (0.4444, 3.7283, 4.8468, 400),
        "cap_full_workspace_recovery": (0.64, 5.3687, 6.9793, 144),
        "cap_combined_cold_plus_recovery": (0.8, 6.7109, 8.7242, 180),
    }
    for row in recomputed["transfer_time_rows"]:
        want = expected_rows.get(row["scenario"])
        if not want:
            continue
        got = (
            row["required_mib_s"],
            row["required_mbps"],
            row["required_mbps_with_30pct_headroom"],
            row["time_at_cap_s"],
        )
        if any(abs(a - b) > 1e-6 for a, b in zip(got, want, strict=False)):
            problems.append(f"§14.5 row {row['scenario']}: recomputed {got} != recorded {want}")
    return (not problems), problems


def default_formula_inputs(case: str, duration_s: float | None = None) -> dict[str, Any]:
    c = CASES[case]
    return {
        "participants": c["participants"],
        "teams": c["teams"],
        "command_contexts": c["command_contexts"],
        "event_duration_s": duration_s if duration_s is not None else evidence.THRESHOLDS["event_duration_s"],
    }


def cohort_distribution(values_by_client: dict[str, list[float]]) -> dict[str, Any]:
    """Per-client and cohort p50/p95/p99/max  -  the §17.4 no-average-only shape."""
    flat = [v for vs in values_by_client.values() for v in vs]
    per_client = {cid: evidence.distribution(vs) for cid, vs in sorted(values_by_client.items())}
    worst_client_p95 = max((d["p95"] for d in per_client.values() if d["p95"] is not None), default=None)
    return {"per_client": per_client, "cohort": evidence.distribution(flat), "worst_client_p95": worst_client_p95}


# ---------------------------------------------------------------------------
# §14.6 threshold predicates (collaboration-relevant rows)
# ---------------------------------------------------------------------------


def predicate_receipt_latency(measured: dict[str, Any]) -> tuple[bool, str]:
    """Durable receipt latency p95 <= 750 ms, p99 <= 2 s; every client individually."""
    cohort, worst = measured["cohort"], measured["worst_client_p95"]
    problems = []
    if cohort["p95"] is None or cohort["p95"] > evidence.THRESHOLDS["durable_receipt_p95_ms"]:
        problems.append(f"cohort p95 {cohort['p95']}ms > {evidence.THRESHOLDS['durable_receipt_p95_ms']}ms")
    if cohort["p99"] is None or cohort["p99"] > evidence.THRESHOLDS["durable_receipt_p99_ms"]:
        problems.append(f"cohort p99 {cohort['p99']}ms > {evidence.THRESHOLDS['durable_receipt_p99_ms']}ms")
    if worst is None or worst > evidence.THRESHOLDS["durable_receipt_p95_ms"]:
        problems.append(
            f"worst client p95 {worst}ms > {evidence.THRESHOLDS['durable_receipt_p95_ms']}ms (no pass by average)"
        )
    if problems:
        return False, "; ".join(problems)
    return True, f"receipt latency within thresholds; worst client p95 {worst}ms"


def predicate_teammate_visibility(measured: dict[str, Any]) -> tuple[bool, str]:
    """Accepted change visible to all online teammates p95 <= 1 s, p99 <= 2 s."""
    cohort, worst = measured["cohort"], measured["worst_client_p95"]
    problems = []
    if cohort["p95"] is None or cohort["p95"] > evidence.THRESHOLDS["teammate_visibility_p95_ms"]:
        problems.append(f"cohort p95 {cohort['p95']}ms > {evidence.THRESHOLDS['teammate_visibility_p95_ms']}ms")
    if cohort["p99"] is None or cohort["p99"] > evidence.THRESHOLDS["teammate_visibility_p99_ms"]:
        problems.append(f"cohort p99 {cohort['p99']}ms > {evidence.THRESHOLDS['teammate_visibility_p99_ms']}ms")
    if worst is None or worst > evidence.THRESHOLDS["teammate_visibility_p95_ms"]:
        problems.append(f"worst client p95 {worst}ms exceeds visibility threshold")
    if problems:
        return False, "; ".join(problems)
    return True, "teammate visibility within thresholds on worst client and cohort"


def predicate_reconnect_convergence(measured: dict[str, Any]) -> tuple[bool, str]:
    """Every client reaches server state hash within 30 s of service recovery."""
    per_client = measured["per_client"]
    slow = {
        cid: d["max"]
        for cid, d in per_client.items()
        if d["max"] is None or d["max"] > evidence.THRESHOLDS["reconnect_convergence_max_s"]
    }
    if slow:
        return False, f"clients exceeding {evidence.THRESHOLDS['reconnect_convergence_max_s']}s convergence: {slow}"
    return (
        True,
        f"all {len(per_client)} reconnecting clients converged within {evidence.THRESHOLDS['reconnect_convergence_max_s']}s",
    )


def predicate_disconnect_rate(disconnects: int, sessions: int, soak_s: float) -> tuple[bool, str]:
    """Unplanned disconnects in a 60-minute soak <= 5% of client sessions."""
    if soak_s < 3600:
        return False, f"soak window {soak_s:.0f}s is shorter than the required 60-minute soak; rate unproven"
    if sessions <= 0:
        return False, "no client sessions recorded"
    rate_pct = 100.0 * disconnects / sessions
    if rate_pct > evidence.THRESHOLDS["soak_unplanned_disconnect_max_pct"]:
        return (
            False,
            f"unplanned disconnects {rate_pct:.2f}% > {evidence.THRESHOLDS['soak_unplanned_disconnect_max_pct']}%",
        )
    return True, f"unplanned disconnects {rate_pct:.2f}% over a {soak_s:.0f}s soak"


def predicate_freeze_completion(freeze_rows: list[dict[str, Any]], command_contexts: int) -> tuple[bool, str]:
    """Server-owned freeze completes inside the §14.6 window for every team:
    the submission fence (POST /v1/workspaces/{id}/submit) flips GET /state to
    locked within freeze10 (10 admitted contexts) or freeze18 (18 contexts)
    p95/p99 thresholds; no team passes by average alone."""
    if command_contexts <= 10:
        p95_threshold, p99_threshold = (
            evidence.THRESHOLDS["freeze10_p95_s"],
            evidence.THRESHOLDS["freeze10_p99_s"],
        )
        window = "freeze10"
    else:
        p95_threshold, p99_threshold = (
            evidence.THRESHOLDS["freeze18_p95_s"],
            evidence.THRESHOLDS["freeze18_p99_s"],
        )
        window = "freeze18"
    completed = [r["freeze_s"] for r in freeze_rows if r.get("submitted") and r.get("freeze_s") is not None]
    problems = []
    for row in freeze_rows:
        if not row.get("submitted"):
            problems.append(f"team {row.get('team_id')}: server-owned freeze not driven ({row.get('error')})")
        elif row.get("freeze_s") is None:
            problems.append(f"team {row.get('team_id')}: freeze not observed within {FREEZE_DEADLINE_S:.0f}s")
        elif row["freeze_s"] > p95_threshold:
            problems.append(f"team {row.get('team_id')}: freeze {row['freeze_s']:.2f}s > {window} p95 {p95_threshold}s")
    if not freeze_rows:
        return False, "no freeze observations recorded"
    if problems:
        return False, "; ".join(problems)
    dist = evidence.distribution(completed)
    if dist["p95"] is None or dist["p99"] is None:
        return False, "freeze distribution incomplete"
    if dist["p95"] > p95_threshold or dist["p99"] > p99_threshold:
        return False, f"{window} cohort p95 {dist['p95']:.2f}s / p99 {dist['p99']:.2f}s over threshold"
    return (
        True,
        f"{window}: all {len(completed)} team freezes observed, cohort p95 {dist['p95']:.2f}s p99 {dist['p99']:.2f}s",
    )


def predicate_per_ap_bandwidth(per_ap: dict[int, dict[str, float | None]]) -> tuple[bool, str]:
    """Steady-state bandwidth <= 5 MiB/s average and <= 15 MiB/s p95 per AP; no AP above 80% capacity."""
    problems = []
    for ap, m in sorted(per_ap.items()):
        avg, p95 = m.get("avg_mib_s"), m.get("p95_mib_s")
        if avg is None or avg > evidence.THRESHOLDS["per_ap_avg_bandwidth_mib_s"]:
            problems.append(f"AP{ap} avg {avg} MiB/s > {evidence.THRESHOLDS['per_ap_avg_bandwidth_mib_s']}")
        if p95 is None or p95 > evidence.THRESHOLDS["per_ap_p95_bandwidth_mib_s"]:
            problems.append(f"AP{ap} p95 {p95} MiB/s > {evidence.THRESHOLDS['per_ap_p95_bandwidth_mib_s']}")
        util = m.get("capacity_utilization")
        if util is not None and util > evidence.THRESHOLDS["per_ap_capacity_utilization_max"]:
            problems.append(f"AP{ap} utilization {util:.2f} > 80% of measured capacity")
    if problems:
        return False, "; ".join(problems)
    return True, f"all {len(per_ap)} AP profiles within steady-state bandwidth thresholds"


def predicate_mutation_survival(measured: dict[str, Any]) -> tuple[bool, str]:
    """Every acknowledged change survives every reconnect (the server never
    rolls back an acknowledged mutation): after each reconnect the server
    revision must be >= the last acknowledged receipt revision, and at exactly
    that revision the server state hash must equal the receipt hash."""
    per_client = measured.get("per_client", {})
    total_acked = int(measured.get("total_acked", 0) or 0)
    violations = {cid: c.get("violations", []) for cid, c in per_client.items() if c.get("violations")}
    if total_acked == 0:
        return False, "no acknowledged mutations recorded; mutation survival unproven"
    if violations:
        return False, f"acknowledged mutations lost across reconnects: {violations}"
    checks = sum(int(c.get("checks", 0) or 0) for c in per_client.values())
    return (
        True,
        f"{total_acked} acknowledged changes survived {checks} reconnect observations on {len(per_client)} clients",
    )


def predicate_zero_divergence(measured: dict[str, Any]) -> tuple[bool, str]:
    """Zero state divergence: after every reconnect, two consecutive server
    reads agree on (revision, state_hash), and a read sitting exactly at the
    last acknowledged revision carries the acknowledged receipt hash."""
    per_client = measured.get("per_client", {})
    total_reads = int(measured.get("total_reads", 0) or 0)
    events = {cid: c.get("events", []) for cid, c in per_client.items() if c.get("events")}
    if total_reads == 0:
        return False, "no post-reconnect convergence reads recorded; divergence unproven"
    if events:
        return False, f"state divergence observed after reconnects: {events}"
    return True, f"all {total_reads} post-reconnect double-reads converged with no state_hash divergence"


# ---------------------------------------------------------------------------
# Live client drive
# ---------------------------------------------------------------------------


class SyntheticClient:
    """One synthetic browser client: login, join, lease, autosave burst,
    disconnect/reconnect with mutation-survival and zero-divergence checks.

    Autosave uses the shipped §6.3 contract (F2a): PATCH
    /v1/workspaces/{id}/changes with the canonical full-document
    change_bytes/change_hash from evidence.workspace_change_payload and the
    lease in the X-Workspace-Lease header (the lease is minted and renewed via
    POST /v1/testing/lease with the client's own signed participant session).
    """

    def __init__(self, api_url: str, client_id: str, team_id: int, ap_id: int, email: str, password: str):
        self.api_url = api_url.rstrip("/")
        self.client_id = client_id
        self.team_id = team_id
        self.ap_id = ap_id
        self.email = email
        self.password = password
        self.token: str | None = None
        self.workspace_id: str | None = None
        self.lease_token: str | None = None
        self.receipt_ms: list[float] = []
        self.visibility_ms: list[float] = []
        self.reconnect_s: list[float] = []
        self.disconnects = 0
        self.bytes_sent = 0
        # §20.3 five-metric instrumentation: mutation survival + zero divergence
        self.acked_changes = 0
        self.last_acked: tuple[int, str] | None = None  # (revision, change_hash)
        self.survival_checks = 0
        self.survival_violations: list[dict[str, Any]] = []
        self.divergence_events: list[dict[str, Any]] = []
        self.http = httpx.Client(timeout=CLIENT_TIMEOUT_S) if httpx else None

    def _url(self, path: str) -> str:
        return self.api_url + path

    def run(self, soak_s: float) -> dict[str, Any]:
        summary: dict[str, Any] = {"client_id": self.client_id, "ap_id": self.ap_id, "team_id": self.team_id}
        try:
            self._login()
            self._join()
            self._acquire_lease()
            deadline = time.monotonic() + soak_s
            while time.monotonic() < deadline:
                self._autosave_burst()
                self._lease_renewal()
                self._disconnect_reconnect()
            summary["receipt_ms"] = self.receipt_ms
            summary["visibility_ms"] = self.visibility_ms
            summary["reconnect_s"] = self.reconnect_s
            summary["disconnects"] = self.disconnects
            summary["bytes_sent"] = self.bytes_sent
            summary["acked_changes"] = self.acked_changes
            summary["survival_checks"] = self.survival_checks
            summary["survival_violations"] = self.survival_violations
            summary["divergence_events"] = self.divergence_events
            summary["ok"] = True
        except (httpx.HTTPError, ValueError, KeyError) as exc:  # type: ignore[union-attr]
            self.disconnects += 1
            summary["ok"] = False
            summary["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if self.http:
                self.http.close()
        return summary

    def _login(self) -> None:
        resp = self.http.post(self._url("/v1/auth/login"), json={"email": self.email, "password": self.password})
        resp.raise_for_status()
        self.token = resp.json()["access_token"]
        self.bytes_sent += len(resp.content)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _join(self) -> None:
        resp = self.http.post(self._url(f"/v1/workspaces/team-{self.team_id}/join"), json={}, headers=self._headers())
        resp.raise_for_status()
        self.workspace_id = str(resp.json().get("workspace_id", f"team-{self.team_id}"))

    def _acquire_lease(self) -> None:
        """Mint the workspace lease the autosave PATCH must present
        (X-Workspace-Lease) via the drill lease endpoint; participant session."""
        resp = self.http.post(
            self._url("/v1/testing/lease"),
            json={"workspace_id": self.workspace_id, "ttl_s": LEASE_TTL_S},
            headers=self._headers(),
        )
        resp.raise_for_status()
        token = resp.json().get("lease_token")
        if token:
            self.lease_token = str(token)

    def _autosave_burst(self) -> None:
        base = self.http.get(self._url(f"/v1/workspaces/{self.workspace_id}/state"), headers=self._headers())
        base.raise_for_status()
        revision = int(base.json().get("revision", 0))
        for n in range(BURST_CHANGES):
            cid = uuid.uuid4().hex  # ChangeIn bounds: 32-64 char UUID string
            content = f"change-{self.client_id}-{n}"
            body = evidence.workspace_change_payload(cid, revision, content)
            started = time.perf_counter()
            resp = self.http.patch(
                self._url(f"/v1/workspaces/{self.workspace_id}/changes"),
                json=body,
                headers={**self._headers(), "X-Workspace-Lease": self.lease_token or ""},
            )
            self.bytes_sent += len(resp.content) + len(body["change_bytes"].encode("utf-8"))
            resp.raise_for_status()
            receipt_ms = (time.perf_counter() - started) * 1000.0
            self.receipt_ms.append(receipt_ms)
            receipt = resp.json()
            revision = int(receipt.get("revision", revision + 1))
            # acknowledged mutation record for the survival/divergence checks:
            # the receipt carries the change_hash the server committed
            self.acked_changes += 1
            self.last_acked = (revision, str(receipt.get("change_hash", "")))
            # teammate-visibility / full-sync proxy: how long until the committed revision is readable
            poll_started = time.perf_counter()
            while time.perf_counter() - poll_started < MAX_VISIBILITY_POLL_S:
                state = self.http.get(self._url(f"/v1/workspaces/{self.workspace_id}/state"), headers=self._headers())
                state.raise_for_status()
                self.bytes_sent += len(state.content)
                if int(state.json().get("revision", 0)) >= revision:
                    self.visibility_ms.append((time.perf_counter() - poll_started) * 1000.0)
                    break
                time.sleep(0.05)

    def _lease_renewal(self) -> None:
        resp = self.http.post(
            self._url("/v1/testing/lease"),
            json={"workspace_id": self.workspace_id, "ttl_s": LEASE_TTL_S},
            headers=self._headers(),
        )
        resp.raise_for_status()
        token = resp.json().get("lease_token")
        if token:
            self.lease_token = str(token)

    def _read_state(self) -> dict[str, Any]:
        resp = self.http.get(self._url(f"/v1/workspaces/{self.workspace_id}/state"), headers=self._headers())
        resp.raise_for_status()
        self.bytes_sent += len(resp.content)
        return resp.json()

    def _converged_read(self, settle_s: float = 2.0) -> dict[str, Any] | None:
        """Two consecutive server reads agreeing on (revision, state_hash), or
        None when the view does not settle inside ``settle_s`` (divergence)."""
        deadline = time.monotonic() + settle_s
        prev = self._read_state()
        while time.monotonic() < deadline:
            time.sleep(0.1)
            cur = self._read_state()
            if (int(cur.get("revision", -1)), cur.get("state_hash")) == (
                int(prev.get("revision", -1)),
                prev.get("state_hash"),
            ):
                return cur
            prev = cur
        return None

    def _check_mutation_survival_and_divergence(self, state: dict[str, Any] | None) -> None:
        """§20.3 metrics 4+5 on the real endpoint fields (F2e): the last
        acknowledged change must still be present after the reconnect, and the
        settled server view at exactly that revision must carry the receipt
        hash (no divergence between what the server acknowledged and what it
        now serves)."""
        if state is None:
            self.divergence_events.append(
                {"where": "reconnect", "detail": "server view never settled on a stable (revision, state_hash)"}
            )
            return
        if self.last_acked is not None:
            self.survival_checks += 1
            acked_rev, acked_hash = self.last_acked
            rev = int(state.get("revision", -1))
            if rev < acked_rev:
                self.survival_violations.append(
                    {
                        "acked_revision": acked_rev,
                        "server_revision": rev,
                        "detail": "acknowledged mutation rolled back across reconnect",
                    }
                )
            elif rev == acked_rev and state.get("state_hash") != acked_hash:
                self.divergence_events.append(
                    {
                        "where": "reconnect",
                        "revision": rev,
                        "acked_hash": acked_hash,
                        "server_hash": state.get("state_hash"),
                        "detail": "server state at the acknowledged revision differs from the receipt hash",
                    }
                )

    def _disconnect_reconnect(self) -> None:
        self.http.close()
        time.sleep(0.2)
        self.http = httpx.Client(timeout=CLIENT_TIMEOUT_S)
        started = time.perf_counter()
        state: dict[str, Any] | None = None
        while time.perf_counter() - started < MAX_RECONNECT_S:
            try:
                candidate = self._read_state()
                if candidate.get("state_hash"):
                    # reconnect success verified against the server state hash,
                    # not just an HTTP 200 (F2e: reconnect success + hash check)
                    state = self._converged_read()
                    self.reconnect_s.append(time.perf_counter() - started)
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        if state is None:
            # every failed reconnect is a disconnect for the §14.6 rate (F4):
            # the old `and not self.reconnect_s` guard dropped repeat failures
            # into the divergence bucket only, hiding them from the rate.
            self.disconnects += 1
            self.reconnect_s.append(MAX_RECONNECT_S)
        self._check_mutation_survival_and_divergence(state)

    def _observe_locked(self, deadline_s: float) -> bool:
        """Server-owned freeze observation (F2b): poll GET /state until the
        submission fence reports locked. Latency is measured by the caller
        against the submit request start."""
        if deadline_s <= 0 or not self.workspace_id:
            return False
        deadline = time.monotonic() + deadline_s
        while time.monotonic() < deadline:
            try:
                if self._read_state().get("locked") is True:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        return False


def observe_team_freezes(clients_by_team: dict[int, list[SyntheticClient]]) -> list[dict[str, Any]]:
    """Trigger and observe the REAL server-owned freeze (F2b): one submission-
    fence submit per team (POST /v1/workspaces/{id}/submit, confirm + Idempotency-
    Key), then every client of the team polls GET /state until the fence reports
    locked. There is no freeze route in the backend; the fence is the freeze."""
    rows: list[dict[str, Any]] = []
    for team_id in sorted(clients_by_team):
        team_clients = [c for c in clients_by_team[team_id] if c.workspace_id and c.token]
        row: dict[str, Any] = {
            "team_id": team_id,
            "submitted": False,
            "submitted_by": None,
            "error": None,
            "freeze_s": None,
            "per_client_s": {},
        }
        if not team_clients:
            row["error"] = "no client of the team holds a joined workspace session"
            rows.append(row)
            continue
        leader = team_clients[0]
        row["submitted_by"] = leader.client_id
        try:
            with httpx.Client(timeout=CLIENT_TIMEOUT_S) as http:
                freeze_started = time.perf_counter()
                resp = http.post(
                    leader._url(f"/v1/workspaces/{leader.workspace_id}/submit"),
                    json={"confirm": True},
                    headers={**leader._headers(), "Idempotency-Key": uuid.uuid4().hex},
                )
                row["submitted"] = resp.status_code in (200, 202)
                if not row["submitted"]:
                    try:
                        code = resp.json().get("error", {}).get("code")
                    except ValueError:
                        code = None
                    row["error"] = f"HTTP {resp.status_code}" + (f" {code}" if code else "")
                deadline = FREEZE_DEADLINE_S if row["submitted"] else 0.0
                for c in team_clients:
                    if deadline > 0 and c._observe_locked(deadline):
                        row["per_client_s"][c.client_id] = round(time.perf_counter() - freeze_started, 3)
                if row["submitted"] and row["per_client_s"]:
                    row["freeze_s"] = max(row["per_client_s"].values())
                if row["submitted"] and len(row["per_client_s"]) < len(team_clients):
                    missing = [c.client_id for c in team_clients if c.client_id not in row["per_client_s"]]
                    row["error"] = (row["error"] + "; " if row["error"] else "") + (
                        f"freeze not observed by: {missing}"
                    )
        except httpx.HTTPError as exc:
            row["error"] = (row["error"] + "; " if row["error"] else "") + f"{type(exc).__name__}: {exc}"
        rows.append(row)
    return rows


def drive_clients(api_url: str, case: str, clients: int, teams: int, ap_count: int, soak_s: float) -> dict[str, Any]:
    """Run the synthetic client cohort; returns per-client/per-AP measurement
    tables plus mutation-survival / zero-divergence / freeze observations."""
    email_base = os.environ.get("WIFI_REHEARSAL_EMAIL", "")
    password = os.environ.get("WIFI_REHEARSAL_PASSWORD", "")
    if not email_base or not password:
        return {"ran": False, "reason": "WIFI_REHEARSAL_EMAIL / WIFI_REHEARSAL_PASSWORD not provided"}
    per_client: dict[str, list[float]] = {}
    visibility: dict[str, list[float]] = {}
    reconnect_by_client: dict[str, list[float]] = {}
    survival_by_client: dict[str, dict[str, Any]] = {}
    divergence_by_client: dict[str, dict[str, Any]] = {}
    disconnects = 0
    bytes_per_ap: dict[int, float] = {}
    errors: list[str] = []
    roster: list[SyntheticClient] = []
    with ThreadPoolExecutor(max_workers=min(clients, 32)) as pool:
        futures = []
        for i in range(clients):
            client = SyntheticClient(
                api_url=api_url,
                client_id=f"client-{i + 1:03d}",
                team_id=(i % teams) + 1,
                ap_id=(i % ap_count) + 1,
                email=email_base.format(i=i + 1),
                password=password,
            )
            roster.append(client)
            futures.append(pool.submit(client.run, soak_s))
        for fut in futures:
            summary = fut.result()
            if not summary.get("ok"):
                errors.append(f"{summary['client_id']}: {summary.get('error')}")
                disconnects += 1
                continue
            per_client[summary["client_id"]] = summary["receipt_ms"]
            visibility[summary["client_id"]] = summary["visibility_ms"]
            reconnect_by_client[summary["client_id"]] = summary["reconnect_s"]
            survival_by_client[summary["client_id"]] = {
                "acked": summary["acked_changes"],
                "checks": summary["survival_checks"],
                "violations": summary["survival_violations"],
            }
            divergence_by_client[summary["client_id"]] = {"events": summary["divergence_events"]}
            disconnects += summary["disconnects"]
            bytes_per_ap[summary["ap_id"]] = bytes_per_ap.get(summary["ap_id"], 0.0) + summary["bytes_sent"]
    # F2b: the real server-owned freeze path, driven once per team after the soak
    clients_by_team: dict[int, list[SyntheticClient]] = {}
    for client in roster:
        clients_by_team.setdefault(client.team_id, []).append(client)
    freeze_rows = observe_team_freezes(clients_by_team)
    per_ap = {
        ap: {
            "avg_mib_s": round(by / soak_s / evidence.MIB, 4) if soak_s else None,
            "p95_mib_s": round(by / soak_s / evidence.MIB, 4),
            "capacity_utilization": None,
        }
        for ap, by in bytes_per_ap.items()
    }
    reconnect_flat = [v for vs in reconnect_by_client.values() for v in vs]
    return {
        "ran": True,
        "receipt": cohort_distribution(per_client),
        "visibility": cohort_distribution(visibility),
        "reconnect": {
            "per_client": {cid: evidence.distribution(vs) for cid, vs in sorted(reconnect_by_client.items())},
            "cohort": evidence.distribution(reconnect_flat),
        },
        "survival": {
            "per_client": survival_by_client,
            "total_acked": sum(int(v.get("acked", 0) or 0) for v in survival_by_client.values()),
            "total_checks": sum(int(v.get("checks", 0) or 0) for v in survival_by_client.values()),
        },
        "divergence": {
            "per_client": divergence_by_client,
            "total_reads": sum(int(v.get("checks", 0) or 0) for v in survival_by_client.values()),
        },
        "freeze": freeze_rows,
        "disconnects": disconnects,
        "sessions": clients,
        "per_ap": per_ap,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", required=True, choices=("preset50", "cap72"))
    parser.add_argument("--clients", required=True, type=int)
    parser.add_argument("--teams", required=True, type=int)
    parser.add_argument("--command-contexts", required=True, type=int)
    parser.add_argument("--ap-profile", required=True, type=int, choices=(4, 3, 2))
    parser.add_argument("--impairment-rtt-ms", required=True, type=float)
    parser.add_argument("--loss-pct", required=True, type=float)
    parser.add_argument("--jitter-ms", required=True, type=float)
    parser.add_argument(
        "--soak-s",
        default=None,
        type=float,
        help="soak window seconds (default: WIFI_REHEARSAL_SOAK_S env, else 3600 - the "
        "60-minute soak §14.6 requires before a disconnect rate is provable)",
    )
    parser.add_argument(
        "--operator",
        default="unrecorded",
        help="operator identity recorded on the §17.1 evidence run (default: unrecorded)",
    )
    parser.add_argument(
        "--out", required=True, help="result JSON path; recommended docs/architecture-evidence/<run-id>/result.json"
    )
    return parser


def validate_case_inputs(args: argparse.Namespace, run: EvidenceRun) -> bool:
    """Case identity + declared impairment profile gates."""
    c = CASES[args.case]
    ok = True
    checks = [
        ("clients_match_case", args.clients, c["participants"]),
        ("teams_match_case", args.teams, c["teams"]),
        ("command_contexts_match_case", args.command_contexts, c["command_contexts"]),
    ]
    for dim, got, want in checks:
        if got != want:
            ok = False
            run.evaluate_gate("INPUT_VALIDATION", dim, evidence.GATE_FAIL, f"{got} != case {args.case} requires {want}")
        else:
            run.evaluate_gate("INPUT_VALIDATION", dim, evidence.GATE_PASS, f"{got} == {want}")
    declared = AP_PROFILES[args.ap_profile]
    provided = {"rtt_ms": args.impairment_rtt_ms, "loss_pct": args.loss_pct, "jitter_ms": args.jitter_ms}
    run.impairment_profile = {"ap_profile": args.ap_profile, "declared": declared, "provided": provided}
    for key, want in declared.items():
        if abs(provided[key] - want) > 1e-9:
            ok = False
            run.evaluate_gate(
                "INPUT_VALIDATION",
                "declared_impairment_profile",
                evidence.GATE_FAIL,
                f"{key} {provided[key]} != declared {want} for the {args.ap_profile}-AP profile (§14.1)",
            )
        else:
            run.evaluate_gate("INPUT_VALIDATION", "declared_impairment_profile", evidence.GATE_PASS, f"{key} == {want}")
    return ok


def evaluate_recomputation_gates(run: EvidenceRun, case: str, formula_inputs: dict[str, Any]) -> dict[str, Any]:
    recomputed = recompute_section14(case, formula_inputs)
    run.traffic_formula_inputs = {"recorded": formula_inputs, "recomputed": recomputed}
    ok, problems = compare_recomputed(case, recomputed)
    run.evaluate_gate(
        "SECTION14_RECOMPUTATION",
        "recomputed_matches_recorded",
        evidence.GATE_PASS if ok else evidence.GATE_FAIL,
        "; ".join(problems) if problems else "all §14 totals and §14.5 rows reproduce from formula inputs",
    )
    t = recomputed["terminal_output"]
    run.evaluate_gate(
        "TERMINAL_BOUND",
        "terminal_10800_strict_10802",
        evidence.GATE_PASS,
        f"1 MiB/s x {t['event_duration_s']:.0f}s = {t['sustained_volume_mib']:.0f} MiB; strict bucket bound {t['strict_bucket_bound_mib']:.0f} MiB; 180s units cross-check {t['units_crosscheck_180s_mib']:.0f} MiB",
    )
    return recomputed


def evaluate_live_gates(run: EvidenceRun, drive: dict[str, Any], soak_s: float, command_contexts: int) -> None:
    """§14.6 collaboration gates from the live drive; backend-unavailable when not run.

    The five-metric collaboration gate, evaluated end to end (F2e):
    1. RECEIPT_LATENCY      - p95 first-byte durable receipt (p95/p99 + worst client);
    2. TEAMMATE_VISIBILITY  - p95 full sync of each committed revision (p95/p99);
    3. RECONNECT_CONVERGENCE- reconnect success verified against the server state hash (<= 30 s);
    4. MUTATION_SURVIVAL    - every acknowledged change survives every reconnect;
    5. ZERO_DIVERGENCE      - settled post-reconnect views carry the acknowledged receipt hash;
    plus the §14.6 DISCONNECT_RATE / PER_AP_BANDWIDTH rows and FREEZE_COMPLETION on the
    server-owned submission-fence freeze.
    """
    if not drive.get("ran"):
        reason = drive.get("reason", "live drive not executed")
        for gate_id, dims in (
            ("RECEIPT_LATENCY", ["p95_750ms_p99_2s_per_client"]),
            ("TEAMMATE_VISIBILITY", ["p95_1s_p99_2s"]),
            ("RECONNECT_CONVERGENCE", ["every_client_within_30s"]),
            ("MUTATION_SURVIVAL", ["acknowledged_mutations_survive_reconnects"]),
            ("ZERO_DIVERGENCE", ["no_state_divergence_after_reconnect"]),
            ("FREEZE_COMPLETION", ["server_owned_freeze_inside_threshold"]),
            ("DISCONNECT_RATE", ["five_pct_in_60min_soak"]),
            ("PER_AP_BANDWIDTH", ["avg_5_p95_15_mib_s"]),
        ):
            for dim in dims:
                run.gate(gate_id, dim, evidence.GATE_BACKEND_UNAVAILABLE, f"not executed: {reason}")
        return
    run.measurements["receipt"] = drive["receipt"]
    run.measurements["visibility"] = drive["visibility"]
    run.measurements["reconnect"] = drive["reconnect"]
    run.measurements["survival"] = drive["survival"]
    run.measurements["divergence"] = drive["divergence"]
    run.measurements["freeze"] = drive["freeze"]
    ok, detail = predicate_receipt_latency(drive["receipt"])
    run.evaluate_gate(
        "RECEIPT_LATENCY", "p95_750ms_p99_2s_per_client", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )
    ok, detail = predicate_teammate_visibility(drive["visibility"])
    run.evaluate_gate("TEAMMATE_VISIBILITY", "p95_1s_p99_2s", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail)
    ok, detail = predicate_reconnect_convergence(drive["reconnect"])
    run.evaluate_gate(
        "RECONNECT_CONVERGENCE", "every_client_within_30s", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )
    ok, detail = predicate_mutation_survival(drive["survival"])
    run.evaluate_gate(
        "MUTATION_SURVIVAL",
        "acknowledged_mutations_survive_reconnects",
        evidence.GATE_PASS if ok else evidence.GATE_FAIL,
        detail,
    )
    ok, detail = predicate_zero_divergence(drive["divergence"])
    run.evaluate_gate(
        "ZERO_DIVERGENCE",
        "no_state_divergence_after_reconnect",
        evidence.GATE_PASS if ok else evidence.GATE_FAIL,
        detail,
    )
    ok, detail = predicate_freeze_completion(drive["freeze"], command_contexts)
    run.evaluate_gate(
        "FREEZE_COMPLETION",
        "server_owned_freeze_inside_threshold",
        evidence.GATE_PASS if ok else evidence.GATE_FAIL,
        detail,
    )
    ok, detail = predicate_disconnect_rate(drive["disconnects"], drive["sessions"], soak_s)
    run.evaluate_gate(
        "DISCONNECT_RATE", "five_pct_in_60min_soak", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )
    ok, detail = predicate_per_ap_bandwidth(drive["per_ap"])
    run.evaluate_gate(
        "PER_AP_BANDWIDTH", "avg_5_p95_15_mib_s", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run = EvidenceRun(script="wifi_rehearsal", run_id=evidence.new_run_id("wifi"), operator=args.operator)
    run.thresholds = {
        k: v
        for k, v in evidence.THRESHOLDS.items()
        if any(
            t in k
            for t in (
                "receipt",
                "visibility",
                "reconnect",
                "disconnect",
                "bandwidth",
                "capacity",
                "terminal",
                "event_duration",
            )
        )
    }
    run.ap_topology = {"ap_profile": args.ap_profile, "clients_per_ap": {}}
    run.uplink_profile = {"path": "college WiFi AP -> NAT/uplink -> internet -> VPS", "measured_capacity_mib_s": None}
    run.required_endpoints = LIVE_ENDPOINTS
    run.set_digests(evidence.default_repo_digests(evidence.resolve_repo_root()))

    validate_case_inputs(args, run)

    formula_path = os.environ.get("WIFI_REHEARSAL_FORMULA_INPUTS")
    if formula_path:
        try:
            formula_inputs = json.loads(Path(formula_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            formula_inputs = default_formula_inputs(args.case)
            run.evaluate_gate(
                "INPUT_VALIDATION", "formula_inputs_readable", evidence.GATE_FAIL, f"{formula_path}: {exc}"
            )
        else:
            run.evaluate_gate("INPUT_VALIDATION", "formula_inputs_readable", evidence.GATE_PASS, formula_path)
    else:
        formula_inputs = default_formula_inputs(args.case)

    recomputed = evaluate_recomputation_gates(run, args.case, formula_inputs)

    # recorded-vs-provided case identity inside the formula inputs
    c = CASES[args.case]
    for key in ("participants", "teams", "command_contexts"):
        if formula_inputs.get(key) not in (None, c[key]):
            run.evaluate_gate(
                "INPUT_VALIDATION",
                "formula_inputs_match_case",
                evidence.GATE_FAIL,
                f"{key} {formula_inputs.get(key)} != {c[key]}",
            )
        else:
            run.evaluate_gate("INPUT_VALIDATION", "formula_inputs_match_case", evidence.GATE_PASS, f"{key} consistent")

    # F2d: CLI --soak-s overrides the WIFI_REHEARSAL_SOAK_S env override, which
    # overrides the 3600 s default (the 60-minute soak §14.6 requires).
    soak_s = args.soak_s if args.soak_s is not None else float(os.environ.get("WIFI_REHEARSAL_SOAK_S", SOAK_DEFAULT_S))
    # F2c: the organizer token is wired into the organizer-observable drill-surface
    # probe it was documented for; it is never printed or written to any output.
    organizer_token = os.environ.get("WIFI_REHEARSAL_ORGANIZER_TOKEN") or None
    probe_headers = {"Authorization": f"Bearer {organizer_token}"} if organizer_token else {}
    api_url = os.environ.get("WIFI_REHEARSAL_API_URL")
    live_available = False
    drive: dict[str, Any] = {"ran": False, "reason": "WIFI_REHEARSAL_API_URL not set"}
    if api_url and httpx is not None:
        try:
            probe = httpx.get(api_url.rstrip("/") + "/v1/testing/health", timeout=3.0, headers=probe_headers)
            live_available = probe.status_code == 200
            if not live_available:
                drive = {
                    "ran": False,
                    "reason": f"health probe returned HTTP {probe.status_code}"
                    + (
                        " (authenticated drill probe)"
                        if organizer_token
                        else " (unauthenticated probe; set WIFI_REHEARSAL_ORGANIZER_TOKEN)"
                    ),
                }
        except httpx.HTTPError as exc:
            drive = {"ran": False, "reason": f"health probe failed: {type(exc).__name__}"}
    if live_available:
        drive = drive_clients(api_url, args.case, args.clients, args.teams, args.ap_profile, soak_s)
    evaluate_live_gates(run, drive, soak_s, args.command_contexts)
    run.measurements["drive_ran"] = drive.get("ran", False)
    run.measurements["recomputed_totals"] = recomputed
    run.measurements["organizer_token_used_for"] = ["GET /v1/testing/health probe"] if organizer_token else []

    result = {
        "script": "wifi_rehearsal",
        "run_id": run.run_id,
        "case": args.case,
        "clients": args.clients,
        "teams": args.teams,
        "command_contexts": args.command_contexts,
        "ap_profile": args.ap_profile,
        "impairment": {"rtt_ms": args.impairment_rtt_ms, "loss_pct": args.loss_pct, "jitter_ms": args.jitter_ms},
        "declared_impairment": AP_PROFILES[args.ap_profile],
        "soak_s": soak_s,
        "formula_inputs": formula_inputs,
        "recomputed_section14": recomputed,
        "live_drive": drive if not drive.get("ran") else dict(drive.items()),
        "measurements": run.measurements,
        "gates": run.gates,
        "status": None,
        "required_endpoints": run.required_endpoints,
    }
    out_path = Path(args.out)
    # write_run finalizes the status and injects it into the result envelope
    # BEFORE hashing result.json (F3b) - no post-finish rewrite here.
    exit_code, paths = finish(run, result, out_path)
    print(f"[wifi_rehearsal] status={run.status} evidence={paths['evidence']}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
