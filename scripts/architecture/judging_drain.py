#!/usr/bin/env python3
"""judging_drain.py  -  O19 approved-window two-pass drain outside-judge harness (§20.5, §17.11, §13.3).

Enqueues/observes the official judging passes on the single fallback slot and
proves the §20.5 predicates:

- every submission has exactly two accepted passes with matching verdict and
  per-test score;
- measured_drain <= window_end_s - window_start_s (12,600 s)  -  THE gate
  predicate; a per-attempt time above the 75 s design target is REPORTED but
  passes while the drain predicate holds (76-87.5 s consumes margin only);
- recomputed cap bound equals 72 x 2 x 60 = 8,640 s (4,800 s at the preset);
- window break-even window_seconds / (submissions x passes) = 87.5 s at cap;
- zero duplicate or stale acceptances;
- feedback-release timestamp is after both passes and the recorded
  independent-review signature;
- no paid compute or laptop capacity is consumed.

CLI (§20.5): --case {preset50,cap72} --submissions --passes 2 --slots 1
--wall-limit-s 60 --window-start-s 10800 --window-end-s 23400
--measured-per-attempt-s --out

The live observation source is the API's official-jobs status endpoint; when
it is unavailable, the recorded attempt timestamps are verified offline from
an --attempts-json input file (the §17.11 drill record).  With neither source
the run FAILS (missing evidence is a failure, §17.1).
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evidence
from evidence import CASES, EvidenceRun, finish

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

PASS_A = "A"
PASS_B = "B"
ALLOWED_LOCATIONS = ("isolated_fallback_vm", "vps_fallback", "fallback_vm")

OFFICIAL_JOBS_ENDPOINT = "/v1/testing/official-jobs"


def parse_timestamp(value: Any) -> float | None:
    """Accept ISO-8601 or epoch seconds; return epoch seconds or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Pure predicates (§20.5 verbatim)  -  unit-tested
# ---------------------------------------------------------------------------


def build_submission_records(submissions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-submission {submission_id, pass_a_accepted_at, pass_b_accepted_at, verdict_match, attempt_count}."""
    records = []
    for sub in submissions:
        attempts = sub.get("attempts", [])
        accepted_a = [a for a in attempts if str(a.get("pass", "")).upper() == PASS_A and a.get("accepted", True)]
        accepted_b = [a for a in attempts if str(a.get("pass", "")).upper() == PASS_B and a.get("accepted", True)]
        verdict_match = False
        if accepted_a and accepted_b:
            verdict_match = accepted_a[-1].get("verdict") == accepted_b[-1].get("verdict") and accepted_a[-1].get(
                "per_test_score"
            ) == accepted_b[-1].get("per_test_score")
        records.append(
            {
                "submission_id": sub["submission_id"],
                "pass_a_accepted_at": accepted_a[-1].get("accepted_at") if accepted_a else None,
                "pass_b_accepted_at": accepted_b[-1].get("accepted_at") if accepted_b else None,
                "verdict_match": verdict_match,
                "attempt_count": len(attempts),
            }
        )
    return records


def predicate_two_matching_passes(records: list[dict[str, Any]]) -> tuple[bool, str]:
    """Every submission has exactly two accepted passes with matching verdict and per-test score."""
    problems = []
    for rec in records:
        if rec["pass_a_accepted_at"] is None or rec["pass_b_accepted_at"] is None:
            problems.append(
                f"{rec['submission_id']}: missing accepted pass (A={rec['pass_a_accepted_at']}, B={rec['pass_b_accepted_at']})"
            )
        elif not rec["verdict_match"]:
            problems.append(f"{rec['submission_id']}: verdict/per-test score mismatch between pass A and pass B")
    if problems:
        return False, "; ".join(problems[:5]) + (f" (+{len(problems) - 5} more)" if len(problems) > 5 else "")
    return True, f"{len(records)} submissions each accepted exactly once per pass with matching verdicts"


def count_stale_and_duplicates(
    submissions: list[dict[str, Any]], expected_ids: set[str]
) -> tuple[int, int, list[str], list[str]]:
    """Zero duplicate or stale acceptances.

    duplicate: two accepted attempts for the same (submission, pass).
    stale: accepted attempts referencing unknown submissions or pass labels.
    """
    duplicates: list[str] = []
    stale: list[str] = []
    seen: dict[tuple[str, str], int] = {}
    for sub in submissions:
        sid = sub["submission_id"]
        for att in sub.get("attempts", []):
            if not att.get("accepted", True):
                continue
            label = str(att.get("pass", "")).upper()
            key = (sid, label)
            seen[key] = seen.get(key, 0) + 1
            if sid not in expected_ids or label not in (PASS_A, PASS_B):
                stale.append(f"{sid}:{label}")
    for (sid, label), count in seen.items():
        if count > 1:
            duplicates.append(f"{sid}:{label}x{count}")
    return len(duplicates), len(stale), duplicates, stale


def measured_drain_seconds(
    submissions: list[dict[str, Any]], submissions_count: int, passes: int, measured_per_attempt_s: float | None
) -> tuple[float | None, str]:
    """Drain = last acceptance - first attempt start; falls back to the serial
    service bound submissions x passes x measured_per_attempt_s from §17.11."""
    starts, accepts = [], []
    for sub in submissions:
        for att in sub.get("attempts", []):
            started = parse_timestamp(att.get("started_at"))
            accepted = parse_timestamp(att.get("accepted_at"))
            if started is not None:
                starts.append(started)
            if accepted is not None:
                accepts.append(accepted)
    if starts and accepts:
        drain = max(accepts) - min(starts)
        return max(drain, 0.0), "observed attempt timestamps"
    if measured_per_attempt_s is not None:
        return (
            submissions_count * passes * measured_per_attempt_s,
            "serial service bound from measured per-attempt time",
        )
    return None, "no attempt timestamps and no --measured-per-attempt-s recorded"


def predicate_drain_within_window(measured_drain_s: float | None, window_seconds: float) -> tuple[bool, str]:
    """measured_drain <= window_end_s - window_start_s (12,600 s). The only drain gate."""
    if measured_drain_s is None:
        return False, "measured drain unavailable (no attempt timestamps, no measured per-attempt time)"
    if measured_drain_s > window_seconds:
        return (
            False,
            f"measured drain {measured_drain_s:.1f}s > approved window {window_seconds:.0f}s; recorded O19 owner decision or additional isolated slots required",
        )
    margin = window_seconds - measured_drain_s
    return True, f"measured drain {measured_drain_s:.1f}s <= {window_seconds:.0f}s window ({margin:.1f}s margin)"


def margin_accounting(
    measured_drain_s: float | None, attempts: int, window_seconds: float, wall_limit_s: float
) -> dict[str, Any]:
    """§13.3 three-number discipline: wall limit vs 75 s design target vs 87.5 s break-even."""
    design_target = evidence.THRESHOLDS["judging_design_target_per_attempt_s"]
    break_even = evidence.drain_window_break_even(window_seconds, attempts)
    per_attempt = None
    if measured_drain_s is not None and attempts:
        per_attempt = measured_drain_s / attempts
    consumed_margin = per_attempt is not None and per_attempt > design_target
    over_break_even = per_attempt is not None and per_attempt > break_even
    return {
        "wall_limit_s": wall_limit_s,
        "design_target_per_attempt_s": design_target,
        "window_break_even_per_attempt_s": break_even,
        "measured_per_attempt_s": per_attempt,
        "margin_consumed_but_passing": bool(
            consumed_margin and measured_drain_s is not None and measured_drain_s <= window_seconds
        ),
        "above_window_break_even": bool(
            over_break_even and measured_drain_s is not None and measured_drain_s > window_seconds
        ),
        "note": "a per-attempt time above 75 s is reported but passes while the drain predicate holds (§13.3)",
    }


def predicate_recomputed_bound(submissions: int, passes: int, wall_limit_s: float, case: str) -> tuple[bool, str]:
    """Recomputed cap bound equals submissions x passes x wall_limit (8,640 s at the cap)."""
    recomputed = submissions * passes * wall_limit_s
    expected = CASES[case]["pure_wall_bound_s"]
    if recomputed != expected:
        return (
            False,
            f"recomputed {submissions}x{passes}x{wall_limit_s:.0f} = {recomputed}s != §13.3 {case} bound {expected}s",
        )
    return True, f"recomputed bound {recomputed}s matches the §13.3 {case} serial wall-limit bound"


def predicate_window_break_even(window_seconds: float, attempts: int, case: str) -> tuple[bool, str]:
    """Window break-even window_seconds / (submissions x passes)  -  87.5 s/attempt at the cap."""
    break_even = evidence.drain_window_break_even(window_seconds, attempts)
    expected = 87.5 if case == "cap72" else 157.5
    if abs(break_even - expected) > 1e-9:
        return False, f"break-even {break_even} != {expected} for {case} ({attempts} attempts in {window_seconds:.0f}s)"
    return True, f"window break-even {break_even} s/attempt over {attempts} attempts"


def predicate_feedback_release(
    submissions: list[dict[str, Any]],
    feedback_released_at: Any,
    review_signature: str | None,
    independent_reviewer: str | None,
) -> tuple[bool, str]:
    """Feedback-release timestamp is after both passes and the recorded review signature exists."""
    problems = []
    last_accept = None
    for sub in submissions:
        for att in sub.get("attempts", []):
            accepted = parse_timestamp(att.get("accepted_at"))
            if accepted is not None and (last_accept is None or accepted > last_accept):
                last_accept = accepted
    released = parse_timestamp(feedback_released_at)
    if last_accept is None:
        problems.append("no accepted attempt timestamps recorded")
    if released is None:
        problems.append("feedback_released_at missing")
    elif last_accept is not None and released < last_accept:
        problems.append("feedback released before the final accepted pass")
    if not review_signature:
        problems.append("independent review signature not recorded (§17.11)")
    if not independent_reviewer:
        problems.append("independent reviewer not recorded")
    if problems:
        return False, "; ".join(problems)
    return True, "feedback released after both passes of every submission and after the independent review signature"


def predicate_no_paid_or_laptop_capacity(
    submissions: list[dict[str, Any]], default_location: str | None
) -> tuple[bool, str]:
    """No paid compute or laptop capacity is consumed (§17.11: isolated fallback only)."""
    problems = []
    if default_location is not None and default_location not in ALLOWED_LOCATIONS:
        problems.append(f"default execution location {default_location!r} is not the isolated fallback")
    for sub in submissions:
        for att in sub.get("attempts", []):
            location = att.get("location", default_location)
            if location is None:
                problems.append(f"{sub['submission_id']}: attempt location not recorded")
            elif location not in ALLOWED_LOCATIONS:
                problems.append(f"{sub['submission_id']}: attempt ran on {location!r} (paid compute or laptop tier)")
    if problems:
        return False, "; ".join(problems[:5])
    return True, "every accepted attempt executed on the isolated fallback slot"


# ---------------------------------------------------------------------------
# Observation sources
# ---------------------------------------------------------------------------


def fetch_live_attempts(api_url: str) -> dict[str, Any] | None:
    """Official-jobs status endpoint (§17.11 drill record); None when unavailable."""
    if httpx is None:
        return None
    try:
        resp = httpx.get(api_url.rstrip("/") + OFFICIAL_JOBS_ENDPOINT, timeout=5.0)
        if resp.status_code != 200:
            return None
        return resp.json()
    except (httpx.HTTPError, ValueError):
        return None


def validate_inputs(args: argparse.Namespace, run: EvidenceRun) -> None:
    c = CASES[args.case]
    checks = [
        (
            "submissions_match_case",
            args.submissions,
            c["submissions"],
            f"case {args.case} requires {c['submissions']} submissions",
        ),
        ("exactly_two_passes", args.passes, 2, "every submission needs exactly two accepted passes (§9)"),
        (
            "single_slot",
            args.slots,
            1,
            "the required path has one fallback slot; additional slots need a recorded O19 owner decision",
        ),
        (
            "wall_limit_60s",
            args.wall_limit_s,
            60.0,
            "the §13.3 arithmetic and the recomputed bound assume the 60 s wall limit",
        ),
    ]
    for dim, got, want, detail in checks:
        ok = got == want
        run.evaluate_gate(
            "INPUT_VALIDATION",
            dim,
            evidence.GATE_PASS if ok else evidence.GATE_FAIL,
            detail if not ok else f"{got} == {want}",
        )
    window = args.window_end_s - args.window_start_s
    if (
        abs(window - evidence.THRESHOLDS["judging_window_s"]) > 1e-9
        or abs(args.window_start_s - evidence.THRESHOLDS["judging_window_start_s"]) > 1e-9
    ):
        run.evaluate_gate(
            "APPROVED_WINDOW",
            "o19_t_plus_180_to_t_plus_390",
            evidence.GATE_FAIL,
            f"window [{args.window_start_s}, {args.window_end_s}] = {window:.0f}s; O19 approved window is [10800, 23400] = 12,600 s (extensions need a recorded owner decision)",
        )
    else:
        run.evaluate_gate(
            "APPROVED_WINDOW",
            "o19_t_plus_180_to_t_plus_390",
            evidence.GATE_PASS,
            "window [10800, 23400] = 12,600 s as approved",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", required=True, choices=("preset50", "cap72"))
    parser.add_argument("--submissions", required=True, type=int)
    parser.add_argument("--passes", type=int, default=2)
    parser.add_argument("--slots", type=int, default=1)
    parser.add_argument("--wall-limit-s", type=float, default=60)
    parser.add_argument("--window-start-s", type=float, default=10800)
    parser.add_argument("--window-end-s", type=float, default=23400)
    parser.add_argument("--measured-per-attempt-s", type=float, default=None)
    parser.add_argument(
        "--attempts-json", default=None, help="recorded §17.11 drill attempt timestamps (offline verification)"
    )
    parser.add_argument("--api-url", default=None, help="API base for the live official-jobs status endpoint")
    parser.add_argument(
        "--out", required=True, help="result JSON path; recommended docs/architecture-evidence/<run-id>/result.json"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run = EvidenceRun(script="judging_drain", run_id=evidence.new_run_id("judging"))
    # FINDING 6: record the explicit harness-self identity (never the truthy
    # "unrecorded" sentinel, which silently bypassed the hard completeness
    # check); the recorded gap stays visible in completeness_problems.
    run.operator = evidence.OPERATOR_HARNESS_SELF
    run.thresholds = {
        k: v
        for k, v in evidence.THRESHOLDS.items()
        if k.startswith("judging") or k in ("event_duration_s", "terminal_output_rate_mib_s")
    }
    run.fallback_allocation = {"slots": args.slots, "tier": "isolated_fallback_vm", "laptop_tier_o18": "disabled"}
    run.required_endpoints = [f"GET {OFFICIAL_JOBS_ENDPOINT}"]
    run.set_digests(evidence.default_repo_digests(evidence.resolve_repo_root()))
    validate_inputs(args, run)

    attempts_record: dict[str, Any] | None = None
    if args.attempts_json:
        try:
            attempts_record = evidence.read_json(Path(args.attempts_json))
            run.evaluate_gate("INPUT_VALIDATION", "attempts_record_readable", evidence.GATE_PASS, args.attempts_json)
        except (OSError, ValueError) as exc:
            attempts_record = None
            run.evaluate_gate(
                "INPUT_VALIDATION", "attempts_record_readable", evidence.GATE_FAIL, f"{args.attempts_json}: {exc}"
            )
    elif args.api_url:
        attempts_record = fetch_live_attempts(args.api_url)
        if attempts_record is None:
            run.evaluate_gate(
                "INPUT_VALIDATION",
                "official_jobs_status_available",
                evidence.GATE_FAIL,
                f"{OFFICIAL_JOBS_ENDPOINT} unavailable on {args.api_url}",
            )
    else:
        run.evaluate_gate(
            "INPUT_VALIDATION",
            "observation_source_available",
            evidence.GATE_FAIL,
            "no --attempts-json record and no --api-url: missing evidence is a failure",
        )

    submissions: list[dict[str, Any]] = []
    feedback_released_at = None
    review_signature = None
    independent_reviewer = None
    default_location = None
    if attempts_record:
        submissions = attempts_record.get("submissions", [])
        feedback_released_at = attempts_record.get("feedback_released_at")
        review_signature = attempts_record.get("review_signature")
        independent_reviewer = attempts_record.get("independent_reviewer")
        default_location = attempts_record.get("execution_locations", {}).get("default")

    records = build_submission_records(submissions) if submissions else []
    window_seconds = args.window_end_s - args.window_start_s
    attempts_total = args.submissions * args.passes

    if submissions:
        ok, detail = predicate_two_matching_passes(records)
        run.evaluate_gate(
            "TWO_ACCEPTED_PASSES",
            "matching_verdict_and_score",
            evidence.GATE_PASS if ok else evidence.GATE_FAIL,
            detail,
        )
        dup_count, stale_count, duplicates, stale = count_stale_and_duplicates(
            submissions, {r["submission_id"] for r in records}
        )
        run.evaluate_gate(
            "ZERO_DUPLICATE_STALE",
            "zero_duplicate_or_stale_acceptances",
            evidence.GATE_PASS if dup_count == 0 and stale_count == 0 else evidence.GATE_FAIL,
            f"duplicates: {duplicates or 'none'}; stale: {stale or 'none'}",
        )
        run.measurements["duplicates"] = duplicates
        run.measurements["stale"] = stale
        measured_drain_s, drain_source = measured_drain_seconds(
            submissions, args.submissions, args.passes, args.measured_per_attempt_s
        )
        run.measurements["drain_source"] = drain_source
        ok, detail = predicate_drain_within_window(measured_drain_s, window_seconds)
        run.evaluate_gate(
            "DRAIN_WITHIN_WINDOW", "measured_drain_le_12600s", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
        )
        run.measurements["margin"] = margin_accounting(
            measured_drain_s, attempts_total, window_seconds, args.wall_limit_s
        )
        ok, detail = predicate_recomputed_bound(args.submissions, args.passes, args.wall_limit_s, args.case)
        run.evaluate_gate(
            "RECOMPUTED_CAP_BOUND",
            "submissions_x_passes_x_wall_limit",
            evidence.GATE_PASS if ok else evidence.GATE_FAIL,
            detail,
        )
        ok, detail = predicate_window_break_even(window_seconds, attempts_total, args.case)
        run.evaluate_gate(
            "WINDOW_BREAK_EVEN",
            "window_seconds_over_attempts",
            evidence.GATE_PASS if ok else evidence.GATE_FAIL,
            detail,
        )
        ok, detail = predicate_feedback_release(
            submissions, feedback_released_at, review_signature, independent_reviewer
        )
        run.evaluate_gate(
            "FEEDBACK_RELEASE",
            "after_both_passes_and_review_signature",
            evidence.GATE_PASS if ok else evidence.GATE_FAIL,
            detail,
        )
        ok, detail = predicate_no_paid_or_laptop_capacity(submissions, default_location)
        run.evaluate_gate(
            "NO_PAID_OR_LAPTOP", "isolated_fallback_only", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
        )
    else:
        for gate_id, dim in (
            ("TWO_ACCEPTED_PASSES", "matching_verdict_and_score"),
            ("ZERO_DUPLICATE_STALE", "zero_duplicate_or_stale_acceptances"),
            ("DRAIN_WITHIN_WINDOW", "measured_drain_le_12600s"),
            ("RECOMPUTED_CAP_BOUND", "submissions_x_passes_x_wall_limit"),
            ("WINDOW_BREAK_EVEN", "window_seconds_over_attempts"),
            ("FEEDBACK_RELEASE", "after_both_passes_and_review_signature"),
            ("NO_PAID_OR_LAPTOP", "isolated_fallback_only"),
        ):
            run.gate(
                gate_id,
                dim,
                evidence.GATE_BACKEND_UNAVAILABLE,
                "not executed: no attempt record or official-jobs endpoint available",
            )

    measured_drain_final, _ = (
        measured_drain_seconds(submissions, args.submissions, args.passes, args.measured_per_attempt_s)
        if submissions
        else (None, "")
    )
    result = {
        "script": "judging_drain",
        "run_id": run.run_id,
        "case": args.case,
        "submissions": args.submissions,
        "passes": args.passes,
        "slots": args.slots,
        "wall_limit_s": args.wall_limit_s,
        "window_start_s": args.window_start_s,
        "window_end_s": args.window_end_s,
        "window_seconds": window_seconds,
        "measured_per_attempt_s": args.measured_per_attempt_s,
        "attempts_json": args.attempts_json,
        "per_submission": records,
        "aggregate_accepted_attempts": sum(
            1 for s in submissions for a in s.get("attempts", []) if a.get("accepted", True)
        ),
        "measured_drain_s": measured_drain_final,
        "recomputed_bound_s": args.submissions * args.passes * args.wall_limit_s,
        "window_break_even_s": evidence.drain_window_break_even(window_seconds, attempts_total),
        "margin_accounting": run.measurements.get("margin"),
        "feedback_released_at": feedback_released_at,
        "review_signature_present": bool(review_signature),
        "duplicate_count": len(run.measurements.get("duplicates", [])),
        "stale_count": len(run.measurements.get("stale", [])),
        "gates": run.gates,
        "status": None,
        "required_endpoints": run.required_endpoints,
    }
    out_path = Path(args.out)
    exit_code, paths = finish(run, result, out_path)
    result["status"] = run.status
    evidence.write_json(paths["result"], result)
    print(f"[judging_drain] status={run.status} evidence={paths['evidence']}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
