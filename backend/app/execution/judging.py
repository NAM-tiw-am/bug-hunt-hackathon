"""Two-pass deterministic official judging (v3.6 spec §9, §13.3).

- A frozen submission gets exactly two accepted deterministic passes
  (pass_a/pass_b), each a fresh container on the single fallback slot.
- A verdict is recorded ONLY when both passes agree exactly (verdict,
  per-test pass/fail, test-defined score; output hashes compared after
  normalizing only fields declared volatile in the test manifest). Any
  disagreement -> ``needs_review``; it is never resolved by choosing a
  preferred result (§9).
- Every accepted pass keeps a signed attempt receipt (HMAC, server secret)
  and a reproducibility record (image digest, test bundle digest, container
  config hash, exit codes, timing).
- pass_b is enqueued DORMANT (held) and released only when pass_a is durably
  accepted (finding 5b); if pass_a terminally fails, pass_b never dispatches
  and the submission is surfaced as needs_review audit evidence.
- When pass_b is accepted the verdict is finalized AT RUNTIME
  (finalize_verdict_if_complete); reviewer sign-off remains the explicit
  organizer step on the already-finalized verdict (finding 5c, §13.3).
- Receipt verification uses the EXACT stored execution_results.receipt_payload
  (the bytes submit_result signed), never a rebuilt shape (finding 2).
- Feedback releases only after both passes are accepted AND an independent
  reviewer signature is recorded (§13.3).

§13.3 drain arithmetic is implemented exactly: two passes per submission;
80 attempts -> 4,800 s pure / 6,000 s with the provisional 15 s overhead;
144 attempts -> 8,640 s / 10,800 s; approved window 12,600 s; break-even
87.5 s per attempt at the cap (157.5 s at the preset).
"""

from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import settings
from ..db import uuid7
from ..errors import ApiError
from ..security import sha256_hex
from .control import _job_event, sign_receipt, verify_receipt

PASSES = ("pass_a", "pass_b")
# Finding (judge-block enforcement): every official pass job records the
# expected-output schema that requires the runner judge block (points and/or
# per_test). finalize enforces the expectation: an accepted run with an absent
# or garbled block is routed to needs_review instead of a silent pass/0.
_JUDGE_BLOCK_EXPECTATION = {"judge_block": "required"}
JUDGING_WINDOW_S = settings.execution_judging_window_s
OVERHEAD_S = settings.execution_official_overhead_s

_HELD_POLICY = json.dumps({"held": True})
_RELEASED_POLICY = json.dumps({})


def drain_estimate(submission_count: int) -> dict:
    """§13.3 serial drain arithmetic on the single required slot.

    Not a throughput claim: a bound. ``breakeven_per_attempt_s`` is pure
    arithmetic: window / attempts (87.5 s at the cap, 157.5 s at the preset).
    """
    if submission_count < 0:
        raise ApiError("VALIDATION_ERROR", details={"submission_count": "non-negative"})
    attempts = submission_count * 2
    breakeven = (JUDGING_WINDOW_S / attempts) if attempts else None
    return {
        "submissions": submission_count,
        "attempts": attempts,
        "pure_wall_s": attempts * settings.execution_wall_limit_official_s,
        "with_overhead_s": attempts * (settings.execution_wall_limit_official_s + OVERHEAD_S),
        "window_s": JUDGING_WINDOW_S,
        "breakeven_per_attempt_s": round(breakeven, 2) if breakeven is not None else None,
        "within_window": bool(
            attempts == 0 or attempts * (settings.execution_wall_limit_official_s + OVERHEAD_S) <= JUDGING_WINDOW_S
        ),
    }


def ensure_official_judging_jobs(
    session: Session, *, submission_id: str, artifact_digest: str, toolchain_profile_id: str | None = None
) -> dict:
    """Create the two deterministic pass jobs for a frozen submission (§9).

    Idempotent (unique partial index on submission_id+pass_label). pass_a is
    enqueued runnable; pass_b is enqueued DORMANT (``output_policy.held``) and
    released only when pass_a is durably accepted (finding 5b). Dormant overall
    while the execution gate is off (the caller checks flag_execution_enabled).
    ``toolchain_profile_id`` is the declared profile for the challenge; a job
    without one fails stably at dispatch (TOOLCHAIN_UNAVAILABLE) until the
    profile is recorded.
    """
    sub = (
        session.execute(
            text(
                "SELECT event_id, team_id, workspace_id, revision_watermark, artifact_sha256 FROM app.submissions WHERE id = CAST(:s AS uuid)"
            ),
            {"s": submission_id},
        )
        .mappings()
        .first()
    )
    if sub is None:
        raise ApiError("NOT_FOUND")
    digest = artifact_digest or str(sub["artifact_sha256"] or "")
    created = []
    for label in PASSES:
        existing = session.execute(
            text("SELECT job_id FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid) AND pass_label = :p"),
            {"s": submission_id, "p": label},
        ).first()
        if existing is not None:
            continue
        job_id = str(uuid7())
        # finding 5b: pass_b starts held; only pass_a is dispatch-eligible now.
        policy = _HELD_POLICY if label == "pass_b" else _RELEASED_POLICY
        session.execute(
            text(
                "INSERT INTO app.execution_jobs (job_id, event_id, submission_id, team_id, workspace_id, "
                "workspace_watermark, artifact_digest, toolchain_profile_id, task_type, priority_class, pass_label, "
                "output_policy, expected_output_schema) "
                "VALUES (CAST(:j AS uuid), CAST(:ev AS uuid), CAST(:s AS uuid), CAST(:t AS uuid), CAST(:w AS uuid), "
                ":wm, :ad, :tp, 'official_deterministic', 'P1_OFFICIAL_DETERMINISTIC', :p, CAST(:op AS jsonb), CAST(:eos AS jsonb))"
            ),
            {
                "j": job_id,
                "ev": str(sub["event_id"]),
                "s": submission_id,
                "t": str(sub["team_id"]),
                "w": str(sub["workspace_id"]),
                "wm": int(sub["revision_watermark"] or 0),
                "ad": digest,
                "tp": toolchain_profile_id,
                "p": label,
                "op": policy,
                "eos": json.dumps(_JUDGE_BLOCK_EXPECTATION),
            },
        )
        _job_event(
            session,
            job_id,
            None,
            "queued",
            {"pass": label, "task_type": "official_deterministic", "held": label == "pass_b"},
        )
        created.append(job_id)
    return {"submission_id": submission_id, "created": created, "artifact_digest": digest}


def record_accepted_pass(
    session: Session,
    *,
    job_id: str,
    attempt_number: int,
    pass_label: str,
    submission_id: str | None,
    exit_code: int | None,
    structured_result: dict,
    output_text: str,
    image_digest: str,
    container_config_hash: str,
    timing: dict,
    receipt_signature: str,
    artifact_digest: str,
) -> None:
    """Record one accepted pass with its signed receipt + reproducibility data.

    Called only from the control plane after result validation accepted the
    attempt. pass_b rows are chained after pass_a accepts (finding 5b); when
    pass_b is accepted the verdict is finalized at runtime (finding 5c).
    """
    if submission_id is None:
        return
    receipt = {
        "job_id": job_id,
        "attempt_number": attempt_number,
        "pass_label": pass_label,
        "submission_id": submission_id,
        "artifact_digest": artifact_digest,
        "image_digest": image_digest,
        "container_config_hash": container_config_hash,
    }
    session.execute(
        text(
            "INSERT INTO app.judging_passes (id, submission_id, job_id, pass_label, exit_code, structured_result, "
            "output_hash, image_digest, test_bundle_digest, container_config_hash, timing, receipt_signature, accepted_at) "
            "VALUES (CAST(:i AS uuid), CAST(:s AS uuid), CAST(:j AS uuid), :p, :ec, CAST(:sr AS jsonb), :oh, :im, :tb, :cc, "
            "CAST(:ti AS jsonb), :sig, clock_timestamp()) ON CONFLICT (submission_id, pass_label) DO NOTHING"
        ),
        {
            "i": str(uuid7()),
            "s": submission_id,
            "j": job_id,
            "p": pass_label,
            "ec": exit_code,
            "sr": json.dumps(structured_result),
            "oh": _normalized_output_hash(output_text, structured_result),
            "im": image_digest,
            "tb": str(artifact_digest),
            "cc": container_config_hash,
            "ti": json.dumps(timing or {}),
            "sig": receipt_signature or sign_receipt(receipt),
        },
    )
    if pass_label == "pass_a":
        _release_pass_b(session, submission_id)
    elif pass_label == "pass_b":
        # finding 5c: verdict rows are written at runtime; reviewer sign-off
        # (sign_official_run) stays the explicit organizer step afterwards.
        finalize_verdict_if_complete(session, submission_id)


def _release_pass_b(session: Session, submission_id: str) -> None:
    """Finding 5b: pass_b dispatches only after pass_a is durably accepted.

    Both rows commit in THIS transaction, so acceptance and release are
    atomic: the held marker flips and the release is audited."""
    row = session.execute(
        text(
            "SELECT job_id FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid) "
            "AND pass_label = 'pass_b' AND status = 'queued' "
            "AND COALESCE((output_policy->>'held')::boolean, false)"
        ),
        {"s": submission_id},
    ).first()
    if row is None:
        return
    session.execute(
        text(
            "UPDATE app.execution_jobs SET output_policy = CAST(:op AS jsonb), updated_at = clock_timestamp() "
            "WHERE job_id = CAST(:j AS uuid)"
        ),
        {"op": _RELEASED_POLICY, "j": str(row[0])},
    )
    _job_event(session, str(row[0]), "queued", "queued", {"released": "pass_a_accepted", "pass": "pass_b"})


def handle_pass_terminal_failure(session: Session, job_id: str, reason: str) -> None:
    """Finding 5b: a pass job that terminally fails (needs_review/failed) never
    dispatches its sibling pass_b; the submission is surfaced as needs_review
    evidence in the judging/audit trail instead of silently stalling."""
    job = (
        session.execute(
            text("SELECT submission_id, pass_label, event_id FROM app.execution_jobs WHERE job_id = CAST(:j AS uuid)"),
            {"j": job_id},
        )
        .mappings()
        .first()
    )
    if job is None or job["submission_id"] is None:
        return
    session.execute(
        text(
            "UPDATE app.execution_jobs SET status = 'cancelled', updated_at = clock_timestamp() "
            "WHERE submission_id = CAST(:s AS uuid) AND pass_label = 'pass_b' AND status = 'queued'"
        ),
        {"s": str(job["submission_id"])},
    )
    from ..audit import audit_write

    audit_write(
        session,
        actor_id=None,
        actor_role="system",
        action="judging.official_pipeline_failed",
        entity_type="submission",
        entity_id=str(job["submission_id"]),
        request_id="execution-worker",
        details={"job_id": job_id, "pass_label": str(job["pass_label"] or ""), "reason": reason},
        event_scope=f"event:{job['event_id']!s}",
    )


VOLATILE_FIELDS = frozenset({"wall_s", "elapsed_s", "timing", "timestamps"})


def _volatile_fields(structured_result: dict) -> frozenset:
    """Finding 23: normalization drops the fields the TEST MANIFEST declares
    volatile (carried on the structured result as ``volatile_fields``) and
    falls back to the default set when the manifest omits them."""
    declared = (structured_result or {}).get("volatile_fields") or ()
    return frozenset(VOLATILE_FIELDS) | {str(f) for f in declared}


def _normalized_output_hash(output_text: str, structured_result: dict) -> str:
    """Output hash after normalization of ONLY declared-volatile fields (§9)."""
    normalized = {k: v for k, v in (structured_result or {}).items() if k not in _volatile_fields(structured_result)}
    return sha256_hex(json.dumps({"out": output_text, "structured": normalized}, sort_keys=True, separators=(",", ":")))


def compare_passes(pass_a: dict, pass_b: dict) -> dict:
    """Deterministic reproducibility gate (§9): verdict, per-test result, and
    test-defined score must match exactly; output hashes must match after
    volatile-field normalization. No preference rule: any mismatch fails."""
    # The two passes run the same test manifest; the declared volatile set is
    # the union of what either recorded (finding 23).
    volatile = _volatile_fields(pass_a["structured_result"]) | _volatile_fields(pass_b["structured_result"])
    a_struct = {k: v for k, v in (pass_a["structured_result"] or {}).items() if k not in volatile}
    b_struct = {k: v for k, v in (pass_b["structured_result"] or {}).items() if k not in volatile}
    agree = (
        pass_a["exit_code"] == pass_b["exit_code"]
        and pass_a["output_hash"] == pass_b["output_hash"]
        and a_struct == b_struct
    )
    return {
        "agreement": agree,
        "exit_codes": (pass_a["exit_code"], pass_b["exit_code"]),
        "output_hashes": (pass_a["output_hash"], pass_b["output_hash"]),
    }


def _judge_block_expected(session: Session, pass_job_ids: list[str]) -> bool:
    """Whether the pass jobs recorded an expected_output_schema that requires
    the runner judge block (finding: the stored expectation is enforced, not
    just stored). Jobs without an expectation never enforce it."""
    if not pass_job_ids:
        return False
    rows = session.execute(
        text(
            "SELECT expected_output_schema FROM app.execution_jobs "
            "WHERE job_id = CAST(:a AS uuid) OR job_id = CAST(:b AS uuid)"
        ),
        {"a": pass_job_ids[0], "b": pass_job_ids[-1]},
    ).all()
    return any(isinstance(eos, dict) and eos.get("judge_block") == "required" for (eos,) in rows)


def finalize_verdict_if_complete(session: Session, submission_id: str, *, now=None) -> dict | None:
    """When both passes are accepted, compare them and record the verdict.

    Agreement -> pass/fail verdict; any unexplained mismatch -> needs_review
    (never resolved by choosing the preferred result, §9). When the pass jobs
    recorded a judge-block expectation but the accepted passes carry NO valid
    judge block (absent, or garbled so validate_judge_block dropped it
    entirely), the verdict is routed to needs_review with an explicit
    ``judge_block: missing`` signal instead of a silent pass/0. A PARTIAL
    block keeps the documented drop-invalid-keep-valid semantics of
    validate_judge_block: any surviving judge key satisfies the expectation.
    The verdict row is created once (per-test detail from the agreed
    structured result; points are test-defined and equal across agreeing
    passes).
    """
    rows = (
        session.execute(
            text(
                "SELECT id, job_id, pass_label, exit_code, structured_result, output_hash, image_digest, test_bundle_digest, "
                "container_config_hash, receipt_signature FROM app.judging_passes "
                "WHERE submission_id = CAST(:s AS uuid) ORDER BY pass_label"
            ),
            {"s": submission_id},
        )
        .mappings()
        .all()
    )
    by_label = {str(r["pass_label"]): dict(r) for r in rows}
    if not all(label in by_label for label in PASSES):
        return None
    comparison = compare_passes(by_label["pass_a"], by_label["pass_b"])
    # Deterministic verdict from the agreed pass: exit 0 = the challenge test
    # bundle passed; any disagreement -> needs_review, never a preferred pick.
    verdict = "pass" if by_label["pass_a"]["exit_code"] == 0 else "fail"
    if not comparison["agreement"]:
        verdict = "needs_review"
    points = 0
    per_test = {}
    sr = by_label["pass_a"]["structured_result"] or {}
    if verdict != "needs_review":
        if _judge_block_expected(session, [str(by_label[label]["job_id"]) for label in PASSES]) and not (
            "points" in sr or "per_test" in sr
        ):
            # the judge block was expected but is absent or garbled: record the
            # signal and route to needs_review instead of a silent pass/0
            verdict = "needs_review"
            per_test = {"judge_block": "missing"}
        else:
            per_test = sr.get("per_test", {})
            points = int(sr.get("points", 0))
    session.execute(
        text(
            "INSERT INTO app.judging_verdicts (submission_id, verdict, per_test, points, pass_a_id, pass_b_id, "
            "agreement, recorded_at) VALUES (CAST(:s AS uuid), :v, CAST(:pt AS jsonb), :po, "
            "CAST(:a AS uuid), CAST(:b AS uuid), :ag, clock_timestamp()) "
            "ON CONFLICT (submission_id) DO NOTHING"
        ),
        {
            "s": submission_id,
            "v": verdict,
            "pt": json.dumps(per_test),
            "po": points,
            "a": str(by_label["pass_a"]["id"]),
            "b": str(by_label["pass_b"]["id"]),
            "ag": comparison["agreement"],
        },
    )
    return {"submission_id": submission_id, "verdict": verdict, "agreement": comparison["agreement"], "points": points}


def verify_pass_receipt(session: Session, submission_id: str, pass_label: str) -> bool:
    """Finding 2: signed attempt receipt verification (HMAC, server secret).

    Verification uses the EXACT stored ``execution_results.receipt_payload``  -
    the bytes submit_result signed  -  never a rebuilt 7-field shape. Only if no
    execution result row exists does the record_accepted_pass receipt shape
    apply, with the attempt number taken from the result audit when present."""
    row = (
        session.execute(
            text(
                "SELECT job_id, pass_label, exit_code, output_hash, image_digest, test_bundle_digest, "
                "container_config_hash, receipt_signature FROM app.judging_passes "
                "WHERE submission_id = CAST(:s AS uuid) AND pass_label = :p"
            ),
            {"s": submission_id, "p": pass_label},
        )
        .mappings()
        .first()
    )
    if row is None:
        return False
    result_row = (
        session.execute(
            text(
                "SELECT attempt_number, receipt_payload, receipt_signature FROM app.execution_results "
                "WHERE job_id = CAST(:j AS uuid) AND status = 'accepted' ORDER BY attempt_number DESC LIMIT 1"
            ),
            {"j": str(row["job_id"])},
        )
        .mappings()
        .first()
    )
    if result_row is not None:
        payload = dict(result_row["receipt_payload"] or {})
        # The exact stored payload bytes the control plane signed.
        if verify_receipt(payload, str(result_row["receipt_signature"])):
            return True
        # The pass row carries the same attempt receipt signature.
        return verify_receipt(payload, str(row["receipt_signature"]))
    receipt = {
        "job_id": str(row["job_id"]),
        "attempt_number": None,
        "pass_label": str(row["pass_label"]),
        "submission_id": submission_id,
        "artifact_digest": str(row["test_bundle_digest"]),
        "image_digest": str(row["image_digest"]),
        "container_config_hash": str(row["container_config_hash"]),
    }
    return verify_receipt(receipt, str(row["receipt_signature"]))


def sign_official_run(session: Session, submission_id: str, *, reviewer_id: str) -> dict:
    """§13.3: an independent reviewer signs the run; only then is feedback
    released. Signing requires BOTH passes accepted and works on the verdict
    finalized at runtime (finding 5c)."""
    rows = session.execute(
        text("SELECT count(*) FROM app.judging_passes WHERE submission_id = CAST(:s AS uuid)"),
        {"s": submission_id},
    ).scalar_one()
    if int(rows) < len(PASSES):
        raise ApiError("VALIDATION_ERROR", details={"reason": "both passes must be accepted before review signature"})
    verdict_row = (
        session.execute(
            text("SELECT verdict FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"),
            {"s": submission_id},
        )
        .mappings()
        .first()
    )
    if verdict_row is None:
        raise ApiError("VALIDATION_ERROR", details={"reason": "no recorded verdict"})
    signature = sign_receipt(
        {"submission_id": submission_id, "reviewer_id": reviewer_id, "kind": "official_run_review"}
    )
    session.execute(
        text(
            "UPDATE app.judging_verdicts SET review_signature = :sig, feedback_released = true "
            "WHERE submission_id = CAST(:s AS uuid)"
        ),
        {"sig": signature, "s": submission_id},
    )
    return {"submission_id": submission_id, "review_signature": signature, "feedback_released": True}
