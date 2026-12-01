"""External advisory judging: durable queue + provider governance (§12.8-§12.9).

DORMANT by design: the whole module is behind ``flag_advisory_judging_enabled``
(default OFF, fail-closed ceiling ``advisory_judging_enabled=False``). Advisory
output never gates submission acceptance, deadlines, hidden-test results,
final verdicts or ledger rows; it can only recommend human review (§12.8).

Governance implemented here:
- fixed organizer-owned registry: client/participant-supplied endpoints are
  REJECTED  -  a job references a registered provider account, and the request
  URL always comes from the registry row (§12.9);
- payload minimization + deterministic redaction (participant diff, public
  rubric, redacted test output only; restricted keys are stripped and never
  sent), capped input/output bytes, recorded payload hash;
- per-provider budget counters (RPM/RPD/TPM/TPD) below the account's real
  limits; no key rotation to evade quota (§12.9);
- exponential backoff with jitter, circuit breaker on sustained 429/5xx,
  bounded retries (four attempts) in a separate queue with its own leases
  (never reusing execution leases, §12.6);
- versioned structured-output validation (rubric item, evidence spans,
  confidence, rationale, recommendation); malformed or unevidenced output is
  rejected; repeated invalid output goes to a human (needs_human);
- no LLM inference on the execution VM: the provider call originates from the
  VPS over HTTPS, never from a container or laptop (§11.3/§13.1).
"""

from __future__ import annotations

import json
import random
import re
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..config import settings
from ..db import db_now, uuid7
from ..errors import ApiError
from ..security import sha256_hex

ADVISORY_STATES = (
    "queued",
    "running",
    "retry_wait",
    "accepted_advisory",
    "rejected",
    "stale",
    "cancelled",
    "needs_human",
)

# Keys that must NEVER leave the VPS (§12.9 payload controls). Matching is
# case-insensitive on the key name; values are dropped before hashing.
RESTRICTED_KEY_PATTERN = re.compile(
    r"(answer[_-]?key|hidden[_-]?test|expected[_-]?patch|ground[_-]?truth|gt_|secret|credential|api[_-]?key)",
    re.IGNORECASE,
)

# Versioned structured-output schema (§12.9): required fields + bounds.
REQUIRED_OUTPUT_FIELDS = ("rubric_item", "evidence_spans", "confidence", "rationale")
MAX_EVIDENCE_SPANS = 50
CONFIDENCE_MIN, CONFIDENCE_MAX = 0.0, 1.0


def _require_flag() -> None:
    from ..feature_flags import is_enabled as flag_enabled

    if not flag_enabled("flag_advisory_judging_enabled"):
        raise ApiError("ADVISORY_DISABLED")


# --- provider registry (fixed organizer-owned endpoints) --------------------------


def register_provider(
    session: Session,
    *,
    provider_account_id: str,
    provider: str,
    model: str,
    base_url: str,
    api_version: str = "",
    approved: bool = False,
    approval_id: str = "",
    approval_date=None,
    max_rpm: int = 0,
    max_rpd: int = 0,
    max_tpm: int = 0,
    max_tpd: int = 0,
    payload_policy: dict | None = None,
) -> dict:
    """Upsert a provider account in the FIXED registry. The base URL is
    organizer configuration, never participant input."""
    if not base_url.startswith("https://"):
        # Provider requests originate from the VPS over HTTPS (§12.9).
        raise ApiError("VALIDATION_ERROR", details={"base_url": "must be https"})
    session.execute(
        text(
            "INSERT INTO app.advisory_provider_registry (provider_account_id, provider, model, api_version, base_url, "
            "approved, approval_id, approval_date, max_rpm, max_rpd, max_tpm, max_tpd, payload_policy) "
            "VALUES (:a, :p, :m, :v, :u, :ap, :ai, :ad, :r1, :r2, :r3, :r4, CAST(:pp AS jsonb)) "
            "ON CONFLICT (provider_account_id) DO UPDATE SET provider = EXCLUDED.provider, model = EXCLUDED.model, "
            "api_version = EXCLUDED.api_version, base_url = EXCLUDED.base_url, approved = EXCLUDED.approved, "
            "approval_id = EXCLUDED.approval_id, approval_date = EXCLUDED.approval_date, "
            "max_rpm = EXCLUDED.max_rpm, max_rpd = EXCLUDED.max_rpd, max_tpm = EXCLUDED.max_tpm, "
            "max_tpd = EXCLUDED.max_tpd, payload_policy = EXCLUDED.payload_policy"
        ),
        {
            "a": provider_account_id,
            "p": provider,
            "m": model,
            "v": api_version,
            "u": base_url,
            "ap": approved,
            "ai": approval_id,
            "ad": approval_date,
            "r1": max_rpm,
            "r2": max_rpd,
            "r3": max_tpm,
            "r4": max_tpd,
            "pp": json.dumps(payload_policy or {}),
        },
    )
    session.execute(
        text(
            "INSERT INTO app.advisory_budget (provider_account_id) VALUES (:a) ON CONFLICT (provider_account_id) DO NOTHING"
        ),
        {"a": provider_account_id},
    )
    return {"provider_account_id": provider_account_id, "approved": approved}


def _registry_row(session: Session, provider_account_id: str) -> dict:
    row = (
        session.execute(
            text(
                "SELECT provider_account_id, provider, model, api_version, base_url, approved, max_rpm, max_rpd, max_tpm, max_tpd "
                "FROM app.advisory_provider_registry WHERE provider_account_id = :a"
            ),
            {"a": provider_account_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        # Not in the fixed registry = a client-supplied endpoint: rejected (§12.9).
        raise ApiError("PROVIDER_NOT_APPROVED")
    return dict(row)


# --- payload minimization + redaction (§12.9) -------------------------------------


def redact_payload(payload: dict, *, input_cap: int | None = None, output_cap: int | None = None) -> dict:
    """Deterministic minimize + redact: participant diff, public rubric and
    redacted test output ONLY. Restricted material is stripped before the
    payload hash is computed; oversized text is truncated."""
    input_cap = settings.advisory_input_cap_bytes if input_cap is None else input_cap
    output_cap = settings.advisory_output_cap_bytes if output_cap is None else output_cap

    def scrub(value):
        if isinstance(value, dict):
            return {k: (None if RESTRICTED_KEY_PATTERN.search(str(k)) else scrub(v)) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, str):
            return value[: max(1, input_cap // 4)]
        return value

    scrubbed = scrub(payload)
    body = {
        "diff": str(scrubbed.get("diff", ""))[:input_cap],
        "public_rubric": str(scrubbed.get("public_rubric", ""))[:input_cap],
        "redacted_test_output": str(scrubbed.get("test_output", ""))[:output_cap],
    }
    body["payload_hash"] = sha256_hex(json.dumps(body, sort_keys=True, separators=(",", ":")))
    return body


def enqueue_advisory_job(
    session: Session,
    *,
    submission_id: str,
    provider_account_id: str,
    payload: dict,
    rubric_hash: str = "",
    prompt_template_hash: str = "",
    now: datetime | None = None,
) -> dict:
    """§12.8: advisory work starts only after the deterministic result is
    durably recorded; the queue is durable and never gates core work."""
    _require_flag()
    now = now or db_now(session)
    sub = (
        session.execute(
            text("SELECT artifact_sha256, materialization_state FROM app.submissions WHERE id = CAST(:s AS uuid)"),
            {"s": submission_id},
        )
        .mappings()
        .first()
    )
    if sub is None:
        raise ApiError("NOT_FOUND")
    # §12.8: advisory work starts only after the deterministic result is
    # durably recorded  -  the two-pass verdict row must exist first.
    verdict = session.execute(
        text("SELECT verdict FROM app.judging_verdicts WHERE submission_id = CAST(:s AS uuid)"),
        {"s": submission_id},
    ).first()
    if verdict is None:
        raise ApiError("VALIDATION_ERROR", details={"reason": "deterministic result must be recorded first"})
    provider = _registry_row(session, provider_account_id)
    if not provider["approved"]:
        raise ApiError("PROVIDER_NOT_APPROVED")
    body = redact_payload(payload)
    job_id = str(uuid7())
    session.execute(
        text(
            "INSERT INTO app.advisory_jobs (advisory_job_id, submission_id, artifact_digest, payload_hash, rubric_hash, "
            "provider_account_id, provider_model_profile, prompt_template_hash, output_schema_version, nonce, state, "
            "input_bytes, output_bytes) "
            "VALUES (CAST(:i AS uuid), CAST(:s AS uuid), :ad, :ph, :rh, :pa, :pm, :pt, 'v1', :n, 'queued', :ib, 0)"
        ),
        {
            "i": job_id,
            "s": submission_id,
            "ad": str(sub["artifact_sha256"] or ""),
            "ph": body["payload_hash"],
            "rh": rubric_hash,
            "pa": provider_account_id,
            "pm": f"{provider['provider']}:{provider['model']}",
            "pt": prompt_template_hash,
            "n": uuid7().hex,
            "ib": len(json.dumps(body)),
        },
    )
    return {"advisory_job_id": job_id, "payload_hash": body["payload_hash"], "state": "queued"}


# --- budgets + circuit breaker (§12.9) --------------------------------------------


def _check_budget(session: Session, provider: dict) -> bool:
    """Local RPM/RPD/TPM/TPD counters below the account's real limits.

    Counters are window-scoped (§12.9): window_reset_at tracks the last check,
    so request/minute counters reset after a 60 s gap and daily counters reset
    at the UTC day rollover. Without the rollover any nonzero limit would
    permanently exhaust the account after its first window (finding 10).
    Returns False when any budget is exhausted (the job stays durable)."""
    row = (
        session.execute(
            text(
                "UPDATE app.advisory_budget SET "
                "rpm_counter = CASE WHEN clock_timestamp() >= window_reset_at + interval '60 seconds' THEN 0 ELSE rpm_counter END, "
                "tpm_counter = CASE WHEN clock_timestamp() >= window_reset_at + interval '60 seconds' THEN 0 ELSE tpm_counter END, "
                "rpd_counter = CASE WHEN clock_timestamp() >= date_trunc('day', window_reset_at) + interval '1 day' THEN 0 ELSE rpd_counter END, "
                "tpd_counter = CASE WHEN clock_timestamp() >= date_trunc('day', window_reset_at) + interval '1 day' THEN 0 ELSE tpd_counter END, "
                "window_reset_at = clock_timestamp(), updated_at = clock_timestamp() "
                "WHERE provider_account_id = :a "
                "RETURNING rpm_counter, rpd_counter, tpm_counter, tpd_counter"
            ),
            {"a": provider["provider_account_id"]},
        )
        .mappings()
        .first()
    )
    if row is None:
        return True
    return bool(
        (provider["max_rpm"] == 0 or row["rpm_counter"] < provider["max_rpm"])
        and (provider["max_rpd"] == 0 or row["rpd_counter"] < provider["max_rpd"])
        and (provider["max_tpm"] == 0 or row["tpm_counter"] < provider["max_tpm"])
        and (provider["max_tpd"] == 0 or row["tpd_counter"] < provider["max_tpd"])
    )


def _bump_budget(session: Session, provider_account_id: str, *, tokens: int) -> None:
    session.execute(
        text(
            "UPDATE app.advisory_budget SET rpm_counter = rpm_counter + 1, rpd_counter = rpd_counter + 1, "
            "tpm_counter = tpm_counter + :t, tpd_counter = tpd_counter + :t, updated_at = clock_timestamp() "
            "WHERE provider_account_id = :a"
        ),
        {"a": provider_account_id, "t": tokens},
    )


def _circuit_state(session: Session, provider_account_id: str) -> str:
    row = session.execute(
        text("SELECT circuit_state FROM app.advisory_budget WHERE provider_account_id = :a"),
        {"a": provider_account_id},
    ).first()
    return str(row[0]) if row else "closed"


def _record_provider_outcome(session: Session, provider_account_id: str, *, success: bool) -> str:
    """Circuit breaker: opens on sustained 429/5xx, never rotated away (§12.9/§16)."""
    if success:
        session.execute(
            text(
                "UPDATE app.advisory_budget SET consecutive_failures = 0, circuit_state = 'closed', "
                "circuit_opened_at = NULL, updated_at = clock_timestamp() WHERE provider_account_id = :a"
            ),
            {"a": provider_account_id},
        )
        return "closed"
    row = session.execute(
        text("SELECT consecutive_failures FROM app.advisory_budget WHERE provider_account_id = :a FOR UPDATE"),
        {"a": provider_account_id},
    ).first()
    failures = int(row[0]) + 1 if row else 1
    # read live from settings so operators (and drills) can tighten it
    new_state = "open" if failures >= settings.advisory_circuit_failure_threshold else "closed"
    # The only dynamic fragment is one of two fixed literals (opened_at stays
    # or is stamped now); every value crosses as a bind parameter.
    opened_at = "clock_timestamp()" if new_state == "open" else "circuit_opened_at"
    session.execute(
        text(
            "UPDATE app.advisory_budget SET consecutive_failures = :f, circuit_state = :s, "  # nosec B608 - fragment is one of two fixed SQL literals; every value binds as a param
            f"circuit_opened_at = {opened_at}, "
            "updated_at = clock_timestamp() WHERE provider_account_id = :a"
        ),
        {"f": failures, "s": new_state, "a": provider_account_id},
    )
    return new_state


def _validate_structured_output(body: dict) -> dict | None:
    """Versioned JSON schema validation (§12.9): rubric item, evidence spans,
    confidence, concise rationale; rejects malformed/out-of-range/oversized."""
    if not isinstance(body, dict):
        return None
    missing = [f for f in REQUIRED_OUTPUT_FIELDS if f not in body]
    if missing:
        return None
    try:
        confidence = float(body["confidence"])
    except (TypeError, ValueError):
        return None
    if not CONFIDENCE_MIN <= confidence <= CONFIDENCE_MAX:
        return None
    spans = body["evidence_spans"]
    if not isinstance(spans, list) or not spans or len(spans) > MAX_EVIDENCE_SPANS:
        return None
    if not all(isinstance(s, str) and s for s in spans):
        return None
    if len(str(body["rationale"])) > 4000:
        return None
    return {
        "rubric_item": str(body["rubric_item"]),
        "evidence_spans": spans,
        "confidence": confidence,
        "rationale": str(body["rationale"]),
        "recommendation": str(body.get("recommendation", ""))[:1000],
    }


def _backoff_seconds(attempt_number: int) -> float:
    # Exponential backoff with jitter (§12.9); bounded by the attempt ceiling.
    base = settings.advisory_backoff_base_s
    return base * (2 ** max(0, attempt_number - 1)) + random.uniform(0, base)


def scan_advisory(session: Session, *, now: datetime | None = None, provider_call=None, timeout: float = 20.0) -> dict:
    """The advisory worker scan: durable dispatch, budget + circuit governance,
    structured-output validation, bounded retries, human fallback.

    Two-phase (finding: advisory scan txn): phase 1 claims due jobs
    (``FOR UPDATE SKIP LOCKED``), marks them ``running`` with a lease and
    COMMITS before any provider I/O; phase 2 calls the provider OUTSIDE any
    transaction with the explicit ``timeout`` (seconds) carried on the request
    for the real HTTPS client path - a hung provider call can no longer hold
    row locks or stall the worker loop; phase 3 re-validates the lease in a
    fresh transaction (a lost/expired lease is skipped, a later scan re-claims
    the job) and records the outcome with the same governance code paths.

    ``provider_call(request: dict) -> tuple[int, dict]`` is injectable so the
    governance mechanics are testable without a real provider; the production
    default issues the HTTPS request from the VPS only (§12.9). Dormant while
    the advisory gate is off. Callers must pass a session carrying no open
    writes: phase 1 claims through its own committed transaction, so pending
    writes on the caller's session are invisible to it (and their row locks
    are skipped by SKIP LOCKED).
    """
    from ..db import app_session

    _require_flag()
    now = now or db_now(session)
    processed = {
        "attempted": 0,
        "accepted": 0,
        "retry_wait": 0,
        "needs_human": 0,
        "skipped_budget": 0,
        "skipped_circuit": 0,
        "lost_lease": 0,
    }

    # --- phase 1: claim + mark running (one transaction, committed below) ---
    claimed: list[dict] = []
    with app_session() as claim:
        rows = (
            claim.execute(
                text(
                    "SELECT a.advisory_job_id, a.attempt_number, a.payload_hash, a.provider_account_id, a.input_bytes "
                    "FROM app.advisory_jobs a WHERE (a.state IN ('queued','retry_wait') "
                    "AND (a.next_attempt_at IS NULL OR a.next_attempt_at <= :n)) "
                    "OR (a.state = 'running' AND a.lease_expires_at IS NOT NULL AND a.lease_expires_at < :n) "
                    "ORDER BY a.created_at LIMIT 5 FOR UPDATE OF a SKIP LOCKED"
                ),
                {"n": now},
            )
            .mappings()
            .all()
        )
        for row in rows:
            job_id = str(row["advisory_job_id"])
            provider = _registry_row(claim, str(row["provider_account_id"]))
            if _circuit_state(claim, provider["provider_account_id"]) == "open":
                processed["skipped_circuit"] += 1
                continue
            if not _check_budget(claim, provider):
                processed["skipped_budget"] += 1
                continue
            attempt = int(row["attempt_number"]) + 1
            if attempt > settings.advisory_max_attempts:
                claim.execute(
                    text(
                        "UPDATE app.advisory_jobs SET state = 'needs_human', updated_at = :n WHERE advisory_job_id = CAST(:i AS uuid)"
                    ),
                    {"n": now, "i": job_id},
                )
                processed["needs_human"] += 1
                continue
            # The URL ALWAYS comes from the fixed registry row (§12.9): jobs
            # carry no endpoint data and participant URLs cannot be injected.
            request = {
                "url": provider["base_url"],
                "model": provider["model"],
                "api_version": provider["api_version"],
                "payload_hash": str(row["payload_hash"]),
                "prompt_template_hash": "",
                "output_schema_version": "v1",
                "timeout_s": timeout,
            }
            if provider_call is None:
                # Finding 30: with no provider registered/configured the job
                # keeps its queue position WITHOUT consuming an attempt or
                # escalating to needs_human.
                import logging

                logging.getLogger(__name__).warning("advisory scan: no provider configured; job %s left queued", job_id)
                claim.execute(
                    text(
                        "UPDATE app.advisory_jobs SET next_attempt_at = :na, updated_at = :n "
                        "WHERE advisory_job_id = CAST(:i AS uuid)"
                    ),
                    {"na": now + timedelta(seconds=_backoff_seconds(1)), "n": now, "i": job_id},
                )
                processed["skipped_no_provider"] = processed.get("skipped_no_provider", 0) + 1
                continue
            processed["attempted"] += 1
            claim.execute(
                text(
                    "UPDATE app.advisory_jobs SET state = 'running', attempt_number = :at, lease_expires_at = :le, updated_at = :n "
                    "WHERE advisory_job_id = CAST(:i AS uuid)"
                ),
                {"at": attempt, "le": now + timedelta(seconds=120), "n": now, "i": job_id},
            )
            claimed.append({"job_id": job_id, "attempt": attempt, "provider": provider, "request": request})
        # COMMIT: the running marks + leases are durable before any provider I/O.

    # --- phase 2: provider calls with NO open transaction -------------------
    outcomes = []
    for job in claimed:
        try:
            status_code, body = provider_call(job["request"])
        except Exception as exc:  # noqa: BLE001 - transport failures are retryable, never fatal
            status_code, body = 599, {"error": type(exc).__name__}
        outcomes.append((job, status_code, body))

    # --- phase 3: re-validate + record (fresh transaction per job) -----------
    for job, status_code, body in outcomes:
        job_id = job["job_id"]
        attempt = job["attempt"]
        provider = job["provider"]
        with app_session() as rec:
            # Finding: the phase-1 ``now`` is the PRE-call clock; the provider
            # call above may have taken seconds, so every post-call write
            # (backoff next_attempt_at, updated_at) re-reads the DB clock.
            rec_now = db_now(rec)
            row = (
                rec.execute(
                    text(
                        "SELECT state, lease_expires_at FROM app.advisory_jobs WHERE advisory_job_id = CAST(:i AS uuid)"
                    ),
                    {"i": job_id},
                )
                .mappings()
                .first()
            )
            if (
                row is None
                or str(row["state"]) != "running"
                or row["lease_expires_at"] is None
                or rec_now > row["lease_expires_at"]
            ):
                # lost lease: the job expired (or was re-claimed) while the
                # provider call was in flight; a later scan retries it. The
                # request WAS sent though, so the §12.9 quota counters must
                # still record it here - quota accounting never lags.
                _bump_budget(
                    rec,
                    provider["provider_account_id"],
                    tokens=int(body.get("tokens", 0)) if isinstance(body, dict) else 0,
                )
                processed["lost_lease"] += 1
                continue
            # §12.9: local RPM/RPD/TPM/TPD counters count REQUESTS sent to the
            # provider (success or failure) - quota accounting never lags.
            _bump_budget(
                rec, provider["provider_account_id"], tokens=int(body.get("tokens", 0)) if isinstance(body, dict) else 0
            )
            if 200 <= status_code < 300:
                validated = _validate_structured_output(body)
                _record_provider_outcome(rec, provider["provider_account_id"], success=True)
                if validated is None:
                    # One same-profile reformat retry is allowed; repeated
                    # invalid output goes to a human (§12.9).
                    next_state = "retry_wait"
                    if attempt >= settings.advisory_max_attempts:
                        next_state = "needs_human"
                    rec.execute(
                        text(
                            "UPDATE app.advisory_jobs SET state = :st, next_attempt_at = :na, actual_model_response = :r, updated_at = :n "
                            "WHERE advisory_job_id = CAST(:i AS uuid)"
                        ),
                        {
                            "st": next_state,
                            "na": rec_now + timedelta(seconds=_backoff_seconds(attempt)),
                            "r": json.dumps(body)[:2000],
                            "n": rec_now,
                            "i": job_id,
                        },
                    )
                    if next_state == "needs_human":
                        processed["needs_human"] += 1
                    else:
                        processed["retry_wait"] += 1
                else:
                    rec.execute(
                        text(
                            "UPDATE app.advisory_jobs SET state = 'accepted_advisory', accepted_result_hash = :h, "
                            "actual_model_response = :r, output_bytes = :ob, review_state = 'pending_review', updated_at = :n "
                            "WHERE advisory_job_id = CAST(:i AS uuid)"
                        ),
                        {
                            "h": sha256_hex(json.dumps(validated, sort_keys=True)),
                            "r": json.dumps(body)[:2000],
                            "ob": len(json.dumps(validated)),
                            "n": rec_now,
                            "i": job_id,
                        },
                    )
                    processed["accepted"] += 1
            elif status_code in (429,) or status_code >= 500:
                _record_provider_outcome(rec, provider["provider_account_id"], success=False)
                next_state = "retry_wait"
                if attempt >= settings.advisory_max_attempts:
                    next_state = "needs_human"
                rec.execute(
                    text(
                        "UPDATE app.advisory_jobs SET state = :st, next_attempt_at = :na, updated_at = :n "
                        "WHERE advisory_job_id = CAST(:i AS uuid)"
                    ),
                    {
                        "st": next_state,
                        "na": rec_now + timedelta(seconds=_backoff_seconds(attempt)),
                        "n": rec_now,
                        "i": job_id,
                    },
                )
                if next_state == "needs_human":
                    processed["needs_human"] += 1
                else:
                    processed["retry_wait"] += 1
            else:
                # 4xx (non-429): deterministic rejection of THIS payload; the
                # provider stays healthy (§12.9).
                rec.execute(
                    text(
                        "UPDATE app.advisory_jobs SET state = 'rejected', actual_model_response = :r, updated_at = :n "
                        "WHERE advisory_job_id = CAST(:i AS uuid)"
                    ),
                    {"r": json.dumps(body)[:2000], "n": rec_now, "i": job_id},
                )
    return processed


def advisory_health(session: Session, *, now: datetime | None = None) -> dict:
    """§15.5 advisory evaluator health: queue depth, oldest job age, circuit
    states, quota headroom. Never alters deterministic results."""
    now = now or db_now(session)
    counts = {
        str(r[0]): int(r[1])
        for r in session.execute(text("SELECT state, count(*) FROM app.advisory_jobs GROUP BY state")).all()
    }
    oldest = session.execute(
        text("SELECT min(created_at) FROM app.advisory_jobs WHERE state IN ('queued','retry_wait')")
    ).scalar_one()
    circuits = {
        str(r[0]): {"circuit_state": str(r[1]), "consecutive_failures": int(r[2])}
        for r in session.execute(
            text("SELECT b.provider_account_id, b.circuit_state, b.consecutive_failures FROM app.advisory_budget b")
        ).all()
    }
    return {
        "jobs": counts,
        "oldest_queued_age_s": int((now - oldest).total_seconds()) if oldest else None,
        "providers": circuits,
    }
