#!/usr/bin/env python3
"""worker_churn.py  -  compute-worker churn outside-judge harness (§20.4, §17.7; O18-conditional).

Replays a churn schedule (join/leave/sleep-wake/revoke) against recorded or
live placement decisions and verifies the §20.4 predicates:

- zero placements on incapable or revoked workers;
- zero duplicate accepted results;
- detection of lost capacity within 25 s and lease recovery within 30 s on a
  healthy broker;
- cancellation within 2 s and cleanup within 5 s;
- no official job behind practice;
- no inference capability accepted.

Conditional on owner decision O18: when the optional gaming-laptop tier is
not enabled, this script is not a release gate and its run is recorded as
``not_applicable`` and exits 0.  ``--self-test`` always produces that record
(default today) while self-checking every predicate against a built-in
synthetic schedule.

CLI (§20.4): --worker-inventory --churn-schedule --official-jobs
--practice-jobs --out  (inputs optional in the O18-disabled default)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evidence
from evidence import EvidenceRun, finish

INFERENCE_CAPABILITY_KEYS = ("inference", "llm", "gpu", "model_weights")
INFERENCE_JOB_KINDS = ("inference", "advisory", "llm")

GATE_PLACEMENT = "PLACEMENT_CAPABILITY"
GATE_DEDUPE = "RESULT_DEDUPLICATION"
GATE_DETECTION = "LOSS_DETECTION"
GATE_LEASE = "LEASE_RECOVERY"
GATE_CANCEL = "CANCELLATION"
GATE_CLEANUP = "CLEANUP"
GATE_PRIORITY = "OFFICIAL_PRIORITY"
GATE_NO_INFERENCE = "NO_INFERENCE_CAPABILITY"

REQUIRED_JOBS_FIELDS = ("job_id", "kind", "dispatched_to", "dispatched_at_s")
REQUIRED_TIMING_FIELDS = (
    "detected_lost_capacity_s",
    "lease_recovered_at_s",
    "cancel_requested_at_s",
    "cancelled_at_s",
    "terminated_at_s",
    "cleaned_at_s",
)


# ---------------------------------------------------------------------------
# Capability and placement checks
# ---------------------------------------------------------------------------


def worker_capable(worker: dict[str, Any], job: dict[str, Any]) -> tuple[bool, str]:
    """Worker capabilities must cover the job requirement (§17.7 capability matching)."""
    caps = worker.get("capabilities", {})
    req = job.get("required_capabilities", {})
    for key in ("arch", "architecture"):
        if key in req and caps.get("arch", caps.get("architecture")) != req[key]:
            return False, f"arch {caps.get('arch')} != required {req[key]}"
    for key in ("cpu_cores", "ram_mb", "disk_mb"):
        if key in req and float(caps.get(key, 0)) < float(req[key]):
            return False, f"{key} {caps.get(key)} < required {req[key]}"
    for toolchain in req.get("toolchains", []):
        if toolchain not in caps.get("toolchains", []):
            return False, f"toolchain {toolchain} not advertised"
    return True, "capabilities cover the job requirement"


def worker_effective_state(worker: dict[str, Any], at_s: float, churn_events: list[dict[str, Any]]) -> str:
    """Worker state at ``at_s`` given the churn schedule (revoke/leave/sleep precede later wake/join)."""
    state = worker.get("state", "active")
    for event in sorted(churn_events, key=lambda e: float(e.get("at_s", 0))):
        if float(event.get("at_s", 0)) > at_s:
            break
        if event.get("worker_id") != worker.get("worker_id"):
            continue
        etype = event.get("type")
        if etype in ("leave", "revoke"):
            state = etype
        elif etype == "sleep":
            state = "sleeping"
        elif etype == "wake" or etype == "join":
            state = "active"
    return state


def predicate_no_incapable_or_revoked_placements(
    workers: dict[str, dict[str, Any]], jobs: list[dict[str, Any]], churn_events: list[dict[str, Any]]
) -> tuple[bool, str]:
    """Zero placements on incapable or revoked workers."""
    problems = []
    for job in jobs:
        dispatched_to = job.get("dispatched_to")
        if not dispatched_to:
            continue
        worker = workers.get(dispatched_to)
        if worker is None:
            problems.append(f"job {job.get('job_id')} placed on unknown worker {dispatched_to}")
            continue
        at_s = float(job.get("dispatched_at_s", 0))
        state = worker_effective_state(worker, at_s, churn_events)
        if state == "revoke":
            problems.append(f"job {job.get('job_id')} placed on REVOKED worker {dispatched_to} at t={at_s}")
        elif state in ("leave", "sleeping"):
            problems.append(f"job {job.get('job_id')} placed on {state} worker {dispatched_to} at t={at_s}")
        else:
            ok, why = worker_capable(worker, job)
            if not ok:
                problems.append(f"job {job.get('job_id')} on incapable worker {dispatched_to}: {why}")
    if problems:
        return False, "; ".join(problems[:5]) + (f" (+{len(problems) - 5} more)" if len(problems) > 5 else "")
    return True, f"{sum(1 for j in jobs if j.get('dispatched_to'))} placements all on capable, active workers"


def predicate_no_duplicate_accepted_results(jobs: list[dict[str, Any]]) -> tuple[bool, int, list[str]]:
    """Zero duplicate accepted results; also returns the stale-result count."""
    seen: set[str] = set()
    duplicates: list[str] = []
    for job in jobs:
        result_ids = job.get("accepted_result_ids", [])
        if len(result_ids) != len(set(result_ids)):
            duplicates.append(f"job {job.get('job_id')} accepted the same result id twice")
        for rid in result_ids:
            if rid in seen:
                duplicates.append(f"result {rid} accepted by more than one job")
            seen.add(rid)
    stale = 0
    for job in jobs:
        if job.get("cancelled_at_s") is not None and job.get("accepted_result_ids"):
            # a result accepted after cancellation is stale
            for acc in job.get("accepted_at_s", []) or []:
                if acc is not None and float(acc) >= float(job["cancelled_at_s"]):
                    stale += 1
        if job.get("attempt_lease_valid") is False and job.get("accepted_result_ids"):
            stale += 1  # accepted result from an invalid lease (§17.7)
    if duplicates:
        return False, stale, duplicates
    return True, stale, []


def predicate_loss_detection_and_lease_recovery(
    jobs: list[dict[str, Any]], churn_events: list[dict[str, Any]]
) -> tuple[tuple[bool, str], tuple[bool, str]]:
    """Detection within 25 s; lease recovery within 30 s after detection."""
    detection_max = evidence.THRESHOLDS["worker_loss_detection_max_s"]
    recovery_max = evidence.THRESHOLDS["lease_recovery_max_s"]
    detection_problems: list[str] = []
    recovery_problems: list[str] = []
    checked = 0
    loss_times = {
        (e.get("worker_id"), float(e.get("at_s", 0)))
        for e in churn_events
        if e.get("type") in ("leave", "sleep", "revoke")
    }
    for job in jobs:
        dispatched_to = job.get("dispatched_to")
        if not dispatched_to:
            continue
        dispatched_at = float(job.get("dispatched_at_s", 0))
        detected = job.get("detected_lost_capacity_s")
        for wid, loss_at in loss_times:
            if wid != dispatched_to or loss_at < dispatched_at:
                continue
            if detected is None:
                detection_problems.append(f"job {job.get('job_id')}: capacity loss on {wid} never detected")
                continue
            checked += 1
            if float(detected) - loss_at > detection_max:
                detection_problems.append(
                    f"job {job.get('job_id')}: loss on {wid} detected after {float(detected) - loss_at:.1f}s > {detection_max}s"
                )
            recovered = job.get("lease_recovered_at_s")
            if recovered is None:
                recovery_problems.append(f"job {job.get('job_id')}: lease never recovered after detection")
            elif float(recovered) - float(detected) > recovery_max:
                recovery_problems.append(
                    f"job {job.get('job_id')}: lease recovery {float(recovered) - float(detected):.1f}s after detection > {recovery_max}s"
                )
            break
    detection_ok = checked > 0 and not detection_problems
    recovery_ok = checked > 0 and not recovery_problems
    if checked == 0:
        return (
            False,
            "no churn loss event intersected a dispatched job (schedule must overlap placements)",
        ), (
            False,
            "no lease recovery measured",
        )
    return (detection_ok, "; ".join(detection_problems) or f"{checked} loss events detected within {detection_max}s"), (
        recovery_ok,
        "; ".join(recovery_problems) or f"{checked} leases recovered within {recovery_max}s",
    )


def predicate_cancellation_and_cleanup(jobs: list[dict[str, Any]]) -> tuple[tuple[bool, str], tuple[bool, str]]:
    """Cancellation propagation within 2 s; cleanup within 5 s after termination."""
    cancel_max = evidence.THRESHOLDS["cancellation_propagation_max_s"]
    cleanup_max = evidence.THRESHOLDS["cleanup_max_s"]
    cancel_problems: list[str] = []
    cleanup_problems: list[str] = []
    cancel_checked = 0
    cleanup_checked = 0
    for job in jobs:
        requested = job.get("cancel_requested_at_s")
        cancelled = job.get("cancelled_at_s")
        if requested is not None:
            cancel_checked += 1
            if cancelled is None:
                cancel_problems.append(f"job {job.get('job_id')}: cancellation never propagated")
            elif float(cancelled) - float(requested) > cancel_max:
                cancel_problems.append(
                    f"job {job.get('job_id')}: cancellation took {float(cancelled) - float(requested):.1f}s > {cancel_max}s"
                )
        terminated = job.get("terminated_at_s")
        cleaned = job.get("cleaned_at_s")
        if terminated is not None:
            cleanup_checked += 1
            if cleaned is None:
                cleanup_problems.append(f"job {job.get('job_id')}: container never cleaned after termination")
            elif float(cleaned) - float(terminated) > cleanup_max:
                cleanup_problems.append(
                    f"job {job.get('job_id')}: cleanup took {float(cleaned) - float(terminated):.1f}s > {cleanup_max}s"
                )
    if cancel_checked == 0:
        cancel_verdict = (False, "no cancellation recorded in the schedule")
    else:
        cancel_verdict = (
            not cancel_problems,
            "; ".join(cancel_problems) or f"{cancel_checked} cancellations propagated within {cancel_max}s",
        )
    if cleanup_checked == 0:
        cleanup_verdict = (False, "no process termination with cleanup recorded")
    else:
        cleanup_verdict = (
            not cleanup_problems,
            "; ".join(cleanup_problems) or f"{cleanup_checked} cleanups completed within {cleanup_max}s",
        )
    return cancel_verdict, cleanup_verdict


def predicate_no_official_behind_practice(
    official_jobs: list[dict[str, Any]], practice_jobs: list[dict[str, Any]]
) -> tuple[bool, str]:
    """No official job waiting behind practice on the single slot (P1 before P2, §13.3)."""
    problems = []
    for official in official_jobs:
        o_enq = official.get("enqueued_at_s")
        o_disp = official.get("dispatched_at_s")
        if o_enq is None or o_disp is None:
            continue
        for practice in practice_jobs:
            p_enq = practice.get("enqueued_at_s")
            p_disp = practice.get("dispatched_at_s")
            if p_enq is None or p_disp is None:
                continue
            if float(p_disp) < float(o_disp) and float(o_enq) <= float(p_enq):
                problems.append(
                    f"official {official.get('job_id')} (enqueued {o_enq}) dispatched at {o_disp} behind practice {practice.get('job_id')} dispatched at {p_disp}"
                )
    if problems:
        return False, "; ".join(problems[:5])
    return True, f"{len(official_jobs)} official jobs all admitted ahead of practice"


def predicate_no_inference_capability(
    workers: dict[str, dict[str, Any]], all_jobs: list[dict[str, Any]]
) -> tuple[bool, str]:
    """No inference capability accepted (§12.9 / §14.3: no model staging, no local inference)."""
    problems = []
    for wid, worker in workers.items():
        caps = worker.get("capabilities", {})
        for key in INFERENCE_CAPABILITY_KEYS:
            if caps.get(key):
                problems.append(f"worker {wid} advertises inference capability {key}={caps[key]}")
    for job in all_jobs:
        if str(job.get("kind", "")).lower() in INFERENCE_JOB_KINDS:
            problems.append(f"job {job.get('job_id')} of inference kind {job.get('kind')} was placed")
    if problems:
        return False, "; ".join(problems[:5])
    return True, "no inference capability advertised and no inference/advisory job accepted"


# ---------------------------------------------------------------------------
# Scheduling and run
# ---------------------------------------------------------------------------


def evaluate_schedule(
    run: EvidenceRun,
    workers: dict[str, dict[str, Any]],
    official_jobs: list[dict[str, Any]],
    practice_jobs: list[dict[str, Any]],
    churn_events: list[dict[str, Any]],
    gating: bool,
) -> None:
    """Evaluate every §20.4 predicate; when not gating, failures are informational only."""
    all_jobs = official_jobs + practice_jobs
    verdicts = [
        (
            GATE_PLACEMENT,
            "zero_placements_on_incapable_or_revoked",
            predicate_no_incapable_or_revoked_placements(workers, all_jobs, churn_events),
        ),
        (
            GATE_PRIORITY,
            "no_official_behind_practice",
            predicate_no_official_behind_practice(official_jobs, practice_jobs),
        ),
        (GATE_NO_INFERENCE, "no_inference_capability_accepted", predicate_no_inference_capability(workers, all_jobs)),
    ]
    dedupe_ok, stale_count, duplicates = predicate_no_duplicate_accepted_results(all_jobs)
    verdicts.append(
        (
            GATE_DEDUPE,
            "zero_duplicate_accepted_results",
            (dedupe_ok, f"duplicates: {duplicates or 'none'}; stale-result count: {stale_count}"),
        )
    )
    detection, recovery = predicate_loss_detection_and_lease_recovery(all_jobs, churn_events)
    verdicts.append((GATE_DETECTION, "within_25s", detection))
    verdicts.append((GATE_LEASE, "within_30s_after_detection", recovery))
    cancel, cleanup = predicate_cancellation_and_cleanup(all_jobs)
    verdicts.append((GATE_CANCEL, "within_2s", cancel))
    verdicts.append((GATE_CLEANUP, "within_5s_after_termination", cleanup))
    for gate_id, dim, (ok, detail) in verdicts:
        run.evaluate_gate(gate_id, dim, evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail)


def load_optional_json(path: str | None) -> Any:
    if not path:
        return None
    return evidence.read_json(Path(path))


def synthetic_self_test_inputs() -> tuple[
    dict[str, dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]
]:
    """Built-in schedule that satisfies every predicate  -  the self-test baseline."""
    workers = {
        "w1": {
            "worker_id": "w1",
            "capabilities": {
                "arch": "x86_64",
                "cpu_cores": 8,
                "ram_mb": 16384,
                "disk_mb": 512000,
                "toolchains": ["python-3.12", "gcc-13"],
            },
            "state": "active",
        },
        "w2": {
            "worker_id": "w2",
            "capabilities": {
                "arch": "x86_64",
                "cpu_cores": 8,
                "ram_mb": 16384,
                "disk_mb": 512000,
                "toolchains": ["python-3.12"],
            },
            "state": "active",
        },
    }
    churn = [
        {"at_s": 10, "type": "leave", "worker_id": "w2"},
        {"at_s": 15, "type": "wake", "worker_id": "w2"},
    ]
    official = [
        {
            "job_id": "o1",
            "kind": "official",
            "dispatched_to": "w1",
            "dispatched_at_s": 20,
            "enqueued_at_s": 3,
            "required_capabilities": {"arch": "x86_64", "toolchains": ["python-3.12"]},
            "accepted_result_ids": ["r-o1-1"],
            "detected_lost_capacity_s": 25,
            "lease_recovered_at_s": 40,
            "cancel_requested_at_s": 60,
            "cancelled_at_s": 61.5,
            "terminated_at_s": 61.5,
            "cleaned_at_s": 65.5,
        }
    ]
    practice = [
        {
            "job_id": "p1",
            "kind": "practice",
            "dispatched_to": "w2",
            "dispatched_at_s": 5,
            "enqueued_at_s": 2,
            "required_capabilities": {"toolchains": ["python-3.12"]},
            "accepted_result_ids": ["r-p1-1"],
            "detected_lost_capacity_s": 30,  # w2 left at 10, detected by t=30 (20 s <= 25 s)
            "lease_recovered_at_s": 45,  # 15 s after detection (<= 30 s)
        }
    ]
    return workers, official, practice, churn


def run_self_test(run: EvidenceRun) -> None:
    """--self-test: verify the predicate machinery against the synthetic schedule."""
    workers, official, practice, churn = synthetic_self_test_inputs()
    evaluate_schedule(run, workers, official, practice, churn, gating=False)
    # negative control: the same schedule with a violation must be detected
    bad_practice = [dict(practice[0])]
    bad_practice[0]["dispatched_at_s"] = 8  # practice took the slot while the official was queued
    bad_practice[0]["enqueued_at_s"] = 4  # enqueued after the official (enqueued 3)
    ok, _ = predicate_no_official_behind_practice(official, bad_practice)
    if ok:
        run.evaluate_gate(
            "SELF_TEST",
            "negative_control_priority",
            evidence.GATE_FAIL,
            "priority violation not detected by the predicate",
        )
    else:
        run.evaluate_gate(
            "SELF_TEST",
            "negative_control_priority",
            evidence.GATE_PASS,
            "mutated schedule correctly flags official-behind-practice",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--worker-inventory", default=None, help="worker inventory JSON (certificates, capabilities, O18 state)"
    )
    parser.add_argument(
        "--churn-schedule", default=None, help="churn events JSON: join/leave/sleep/wake/revoke with at_s"
    )
    parser.add_argument("--official-jobs", default=None, help="official job placements JSON")
    parser.add_argument("--practice-jobs", default=None, help="practice job placements JSON")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="record the not_applicable O18-disabled evidence run (default path) and self-check the predicates",
    )
    parser.add_argument(
        "--out", required=True, help="result JSON path; recommended docs/architecture-evidence/<run-id>/result.json"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run = EvidenceRun(script="worker_churn", run_id=evidence.new_run_id("churn"))
    # FINDING 6: record the explicit harness-self identity (never the truthy
    # "unrecorded" sentinel, which silently bypassed the hard completeness
    # check); the recorded gap stays visible in completeness_problems.
    run.operator = evidence.OPERATOR_HARNESS_SELF
    run.thresholds = {
        k: v
        for k, v in evidence.THRESHOLDS.items()
        if k
        in ("worker_loss_detection_max_s", "lease_recovery_max_s", "cancellation_propagation_max_s", "cleanup_max_s")
    }
    run.required_endpoints = []  # replay against recorded placements; live broker probe is optional
    run.set_digests(evidence.default_repo_digests(evidence.resolve_repo_root()))

    o18_enabled: bool | None = None
    inventory = load_optional_json(args.worker_inventory)
    if inventory:
        run.worker_inventory = inventory
        o18_enabled = bool(inventory.get("o18", {}).get("enabled"))
    else:
        run.worker_inventory = None

    gating = o18_enabled is True and not args.self_test
    if args.self_test:
        run.status = evidence.STATUS_NOT_APPLICABLE
        run.not_applicable_reason = "self-test: optional gaming-laptop tier (O18) is not a release gate; predicates self-checked on a synthetic schedule"
        run_self_test(run)
    elif not gating:
        run.status = evidence.STATUS_NOT_APPLICABLE
        reason = (
            "optional gaming-laptop tier (O18) not enabled by 5 December: worker churn is not a release gate (§20.4); "
            "required-path equivalent is the §17.11 isolated-fallback saturation/failback evidence"
        )
        if o18_enabled is None:
            reason += "; no worker inventory provided"
        run.not_applicable_reason = reason
        if inventory or args.churn_schedule or args.official_jobs or args.practice_jobs:
            # informational evaluation: real predicates run, but the run is not a gate
            workers = {w.get("worker_id"): w for w in (inventory or {}).get("workers", [])}
            schedule = load_optional_json(args.churn_schedule) or {"events": []}
            official = (load_optional_json(args.official_jobs) or {}).get("jobs", [])
            practice = (load_optional_json(args.practice_jobs) or {}).get("jobs", [])
            evaluate_schedule(run, workers, official, practice, schedule.get("events", []), gating=False)
    else:
        workers = {w.get("worker_id"): w for w in (inventory or {}).get("workers", [])}
        schedule = load_optional_json(args.churn_schedule) or {"events": []}
        official = (load_optional_json(args.official_jobs) or {}).get("jobs", [])
        practice = (load_optional_json(args.practice_jobs) or {}).get("jobs", [])
        if not workers or not official:
            run.evaluate_gate(
                "INPUT_VALIDATION",
                "inputs_present",
                evidence.GATE_FAIL,
                "O18 enabled: worker inventory and official jobs are required",
            )
        else:
            run.evaluate_gate(
                "INPUT_VALIDATION",
                "inputs_present",
                evidence.GATE_PASS,
                f"{len(workers)} workers, {len(official)} official, {len(practice)} practice jobs",
            )
            evaluate_schedule(run, workers, official, practice, schedule.get("events", []), gating=True)

    result = {
        "script": "worker_churn",
        "run_id": run.run_id,
        "self_test": bool(args.self_test),
        "o18_enabled": o18_enabled,
        "not_applicable_reason": run.not_applicable_reason,
        "worker_inventory_present": bool(inventory),
        "gates": run.gates,
        "status": None,
    }
    out_path = Path(args.out)
    exit_code, paths = finish(run, result, out_path)
    result["status"] = run.status
    evidence.write_json(paths["result"], result)
    print(f"[worker_churn] status={run.status} evidence={paths['evidence']}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
