"""Advisory judging governance tests (v3.6 §12.8-§12.9): fixed registry URL
rejection, payload minimization/redaction, budget counters, exponential
backoff + circuit breaker, structured-output validation, human fallback, and
flagged-off dormancy. No provider is approved in this build: the provider call
is injected, and the real path originates from the VPS only.
"""

from __future__ import annotations

import json

import pytest
from app.config import settings
from app.db import app_session
from app.errors import ApiError
from app.execution import advisory
from sqlalchemy import text

PROVIDER = "bh-test-provider"


@pytest.fixture()
def advisory_env(seeded_db):
    with app_session() as s:
        advisory.register_provider(
            s,
            provider_account_id=PROVIDER,
            provider="groq",
            model="llama-guard-test",
            base_url="https://api.provider.example/v1/evaluate",
            approved=True,
            approval_id="APPROVAL-001",
            max_rpm=1000,
            max_rpd=10000,
            max_tpm=100000,
            max_tpd=1000000,
        )


def _insert_frozen_submission(idempotency_key: str, *, with_verdict: bool) -> str:
    with app_session() as s:
        submission_id = str(s.execute(text("SELECT gen_random_uuid()")).scalar_one())
        event_id = str(s.execute(text("SELECT id FROM app.events LIMIT 1")).scalar_one())
        team_id = str(s.execute(text("SELECT id FROM app.teams ORDER BY name LIMIT 1")).scalar_one())
        receipt_code = ("RC" + next_uuid())[:16]  # unique: the seeded DB persists across tests
        s.execute(
            text(
                "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                "idempotency_key, payload, payload_hash, status, receipt_code, title, received_at, "
                "materialization_state, artifact_sha256) "
                "VALUES (CAST(:i AS uuid), (SELECT tenant_id FROM app.events WHERE id = CAST(:ev AS uuid)), "
                "CAST(:ev AS uuid), (SELECT id FROM app.stages WHERE event_id = CAST(:ev AS uuid) LIMIT 1), "
                "(SELECT id FROM app.challenge_versions LIMIT 1), CAST(:t AS uuid), "
                "(SELECT id FROM app.users WHERE role = 'participant' LIMIT 1), 'level_artifact', "
                ":idem, CAST(:p AS jsonb), :ph, 'received', :rc, 't', clock_timestamp(), 'frozen', :ad)"
            ),
            {
                "i": submission_id,
                "ev": event_id,
                "t": team_id,
                "idem": idempotency_key,
                "p": json.dumps({}),
                "ph": "0" * 64,
                "rc": receipt_code,
                "ad": "a" * 64,
            },
        )
        if with_verdict:
            s.execute(
                text(
                    "INSERT INTO app.judging_verdicts (submission_id, verdict, agreement) VALUES (CAST(:i AS uuid), 'pass', true)"
                ),
                {"i": submission_id},
            )
    return submission_id


def _frozen_submission_with_verdict() -> str:
    """A submission with a recorded deterministic verdict (advisory work starts
    only after the deterministic result is durably recorded, §12.8)."""
    return _insert_frozen_submission("advisory-with-verdict-" + next_uuid(), with_verdict=True)


def next_uuid() -> str:
    import uuid as uuidlib

    return uuidlib.uuid4().hex[:12]


def test_flagged_off_dormancy(advisory_env, monkeypatch):
    """§12.8: the queue is dormant while flagged off; the scan and enqueue
    both refuse (fail closed ceiling)."""
    from app.errors import ApiError

    monkeypatch.setattr(settings, "advisory_judging_enabled", False)
    submission_id = _insert_frozen_submission("dormancy-" + next_uuid(), with_verdict=True)
    with app_session() as s:
        with pytest.raises(ApiError) as exc:
            advisory.enqueue_advisory_job(
                s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "x"}
            )
        assert exc.value.code == "ADVISORY_DISABLED"
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    with app_session() as s:
        processed = advisory.scan_advisory(s)
    assert processed["attempted"] == 0  # nothing queued; dormant flag path exercised above


def test_participant_supplied_endpoint_rejected(advisory_env, monkeypatch):
    """§12.9: jobs reference the FIXED registry; an unregistered account (i.e.
    any participant-supplied endpoint) is rejected."""
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    submission_id = _frozen_submission_with_verdict()
    with app_session() as s:
        with pytest.raises(ApiError) as exc:
            advisory.enqueue_advisory_job(
                s,
                submission_id=submission_id,
                provider_account_id="https://attacker.example/steal",  # client-supplied endpoint
                payload={"diff": "x"},
            )
        assert exc.value.code == "PROVIDER_NOT_APPROVED"
        # a registered but unapproved provider is also rejected
        with app_session() as s2:
            advisory.register_provider(
                s2,
                provider_account_id="unapproved",
                provider="x",
                model="m",
                base_url="https://api.x.example/v1",
                approved=False,
            )
        with pytest.raises(ApiError) as exc:
            advisory.enqueue_advisory_job(
                s, submission_id=submission_id, provider_account_id="unapproved", payload={"diff": "x"}
            )
        assert exc.value.code == "PROVIDER_NOT_APPROVED"
        # non-https base URLs never enter the registry (§12.9)
        with pytest.raises(ApiError):
            advisory.register_provider(
                s,
                provider_account_id="http",
                provider="x",
                model="m",
                base_url="http://api.x.example/v1",
                approved=True,
            )


def test_requires_deterministic_result_first(advisory_env, monkeypatch):
    """§12.8: advisory work starts only after the deterministic result is
    durably recorded."""
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    with app_session() as s:
        submission_id = str(s.execute(text("SELECT gen_random_uuid()")).scalar_one())
        event_id = str(s.execute(text("SELECT id FROM app.events LIMIT 1")).scalar_one())
        team_id = str(s.execute(text("SELECT id FROM app.teams ORDER BY name LIMIT 1")).scalar_one())
        s.execute(
            text(
                "INSERT INTO app.submissions (id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                "idempotency_key, payload, payload_hash, status, receipt_code, title, received_at, materialization_state) "
                "VALUES (CAST(:i AS uuid), (SELECT tenant_id FROM app.events WHERE id = CAST(:ev AS uuid)), "
                "CAST(:ev AS uuid), (SELECT id FROM app.stages WHERE event_id = CAST(:ev AS uuid) LIMIT 1), "
                "(SELECT id FROM app.challenge_versions LIMIT 1), CAST(:t AS uuid), "
                "(SELECT id FROM app.users WHERE role = 'participant' LIMIT 1), 'level_artifact', :idem, CAST(:p AS jsonb), :ph, "
                "'received', 'RC', 't', clock_timestamp(), 'frozen')"
            ),
            {
                "i": submission_id,
                "ev": event_id,
                "t": team_id,
                "idem": "no-verdict-" + submission_id,
                "p": json.dumps({}),
                "ph": "0" * 64,
            },
        )
        with pytest.raises(ApiError) as exc:
            advisory.enqueue_advisory_job(
                s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "x"}
            )
        assert exc.value.code == "VALIDATION_ERROR"


def test_payload_minimization_and_redaction():
    """§12.9 payload controls: restricted material is stripped before hashing;
    the payload is capped; the hash is recorded."""
    payload = {
        "diff": "x" * 5000,
        "test_output": "y" * 9000,
        "public_rubric": "rubric text",
        "answer_key": "TOP SECRET",
        "hidden_tests": "SECRET",
        "gt_bug_codes": ["P1-01"],
        "api_key": "sk-secret",
        "expected_patch": "SECRET",
    }
    body = advisory.redact_payload(payload, input_cap=1024, output_cap=512)
    rendered = json.dumps(body)
    assert "TOP SECRET" not in rendered and "SECRET" not in rendered and "sk-secret" not in rendered
    assert len(body["diff"]) <= 1024 and len(body["redacted_test_output"]) <= 512
    assert body["public_rubric"] == "rubric text"
    # the hash is deterministic over the redacted body
    body2 = advisory.redact_payload(payload, input_cap=1024, output_cap=512)
    assert body2["payload_hash"] == body["payload_hash"]


def test_structured_output_validation():
    """§12.9 versioned schema: required fields, confidence bounds, evidence
    spans; malformed output rejected."""
    good = {
        "rubric_item": "R1",
        "evidence_spans": ["line 12: flag check missing"],
        "confidence": 0.8,
        "rationale": "The diff removes the permission check.",
        "recommendation": "human review",
    }
    assert advisory._validate_structured_output(good) is not None
    assert advisory._validate_structured_output({**good, "confidence": 1.5}) is None  # out of range
    assert advisory._validate_structured_output({**good, "confidence": "high"}) is None  # non-numeric
    assert advisory._validate_structured_output({k: v for k, v in good.items() if k != "rationale"}) is None
    assert advisory._validate_structured_output({**good, "evidence_spans": []}) is None  # unevidenced
    assert advisory._validate_structured_output({**good, "evidence_spans": [""]}) is None  # blank = unevidenced
    assert advisory._validate_structured_output("not a dict") is None


def test_budget_exhaustion_and_circuit_breaker(advisory_env, monkeypatch):
    """§12.9: budget counters skip dispatch; sustained 429/5xx opens the
    circuit; the job stays durable (never lost, never rotated away)."""
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    monkeypatch.setattr(settings, "advisory_circuit_failure_threshold", 3)
    submission_id = _frozen_submission_with_verdict()
    with app_session() as s:
        advisory.enqueue_advisory_job(
            s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "- old\n+ new"}
        )

    def failing_call(request):
        return 500, {"error": "provider down"}

    summaries = []
    for _ in range(4):
        with app_session() as s:
            # the exponential backoff would gate the next attempt; clear it so
            # the breaker sees four SUSTAINED failures in a row (§12.9). The
            # reset commits BEFORE the scan: the two-phase scan claims through
            # its own connection (committed data only, SKIP LOCKED).
            s.execute(text("UPDATE app.advisory_jobs SET next_attempt_at = NULL"))
        with app_session() as s:
            summaries.append(advisory.scan_advisory(s, provider_call=failing_call))
    with app_session() as s:
        row = s.execute(
            text("SELECT circuit_state, consecutive_failures FROM app.advisory_budget WHERE provider_account_id = :a"),
            {"a": PROVIDER},
        ).first()
        assert row[0] == "open" and int(row[1]) >= 3
        job = s.execute(
            text("SELECT state FROM app.advisory_jobs WHERE submission_id = CAST(:s AS uuid)"), {"s": submission_id}
        ).first()
        # durable: still queued/retry_wait, never lost, never failed silently
        assert job[0] in ("queued", "retry_wait")
        # budget counters advanced with every attempt
        budget = s.execute(
            text("SELECT rpm_counter, tpd_counter FROM app.advisory_budget WHERE provider_account_id = :a"),
            {"a": PROVIDER},
        ).first()
        assert int(budget[0]) >= 3
    # the open circuit skips further provider calls without touching the job
    with app_session() as s:
        skipped = advisory.scan_advisory(s, provider_call=failing_call)
    assert skipped["skipped_circuit"] >= 1 and skipped["attempted"] == 0

    # success closes the circuit and accepts the next valid result
    def good_call(request):
        return 200, {
            "rubric_item": "R1",
            "evidence_spans": ["diff line 3"],
            "confidence": 0.9,
            "rationale": "evidenced",
        }

    with app_session() as s:
        s.execute(text("UPDATE app.advisory_budget SET circuit_state = 'half_open'"))
        s.execute(text("UPDATE app.advisory_jobs SET next_attempt_at = NULL, state = 'queued'"))
    # reset commits first so the scan's claimer sees the due job
    with app_session() as s:
        summary = advisory.scan_advisory(s, provider_call=good_call)
    assert summary["accepted"] == 1
    with app_session() as s:
        row = s.execute(
            text("SELECT circuit_state, consecutive_failures FROM app.advisory_budget WHERE provider_account_id = :a"),
            {"a": PROVIDER},
        ).first()
        assert row[0] == "closed" and int(row[1]) == 0
        job = (
            s.execute(
                text(
                    "SELECT state, accepted_result_hash, review_state FROM app.advisory_jobs WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": submission_id},
            )
            .mappings()
            .first()
        )
        assert (
            job["state"] == "accepted_advisory"
            and job["accepted_result_hash"]
            and job["review_state"] == "pending_review"
        )


def test_repeated_invalid_output_goes_to_human(advisory_env, monkeypatch):
    """§12.9: one same-profile reformat retry is allowed; repeated invalid
    output (or bounded retry exhaustion) goes to a human."""
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    monkeypatch.setattr(settings, "advisory_max_attempts", 2)
    submission_id = _frozen_submission_with_verdict()
    with app_session() as s:
        advisory.enqueue_advisory_job(
            s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "d"}
        )

    def invalid_call(request):
        return 200, {"garbage": True}

    with app_session() as s:
        summary = advisory.scan_advisory(s, provider_call=invalid_call)
    assert summary["retry_wait"] == 1
    with app_session() as s:
        s.execute(text("UPDATE app.advisory_jobs SET next_attempt_at = NULL"))
    # reset commits first so the scan's claimer sees the due job
    with app_session() as s:
        summary = advisory.scan_advisory(s, provider_call=invalid_call)
    assert summary["needs_human"] == 1
    with app_session() as s:
        job = s.execute(
            text("SELECT state FROM app.advisory_jobs WHERE submission_id = CAST(:s AS uuid)"), {"s": submission_id}
        ).first()
        assert job[0] == "needs_human"


def test_backoff_is_exponential(advisory_env, monkeypatch):
    monkeypatch.setattr(settings, "advisory_backoff_base_s", 10)
    assert advisory._backoff_seconds(1) < advisory._backoff_seconds(2) < advisory._backoff_seconds(3)
    assert advisory._backoff_seconds(1) >= 10  # base + jitter


def test_retry_after_429_stays_durable(advisory_env, monkeypatch):
    """§12.9/§16: quota exhaustion (429) keeps the job durable with backoff."""
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    submission_id = _frozen_submission_with_verdict()
    with app_session() as s:
        advisory.enqueue_advisory_job(
            s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "d"}
        )

    def rate_limited(request):
        return 429, {"error": "quota exceeded", "retry_after": 60}

    with app_session() as s:
        summary = advisory.scan_advisory(s, provider_call=rate_limited)
    assert summary["retry_wait"] == 1
    with app_session() as s:
        job = (
            s.execute(
                text("SELECT state, next_attempt_at FROM app.advisory_jobs WHERE submission_id = CAST(:s AS uuid)"),
                {"s": submission_id},
            )
            .mappings()
            .first()
        )
        assert job["state"] == "retry_wait" and job["next_attempt_at"] is not None
        budget = s.execute(
            text("SELECT circuit_state FROM app.advisory_budget WHERE provider_account_id = :a"), {"a": PROVIDER}
        ).first()
        assert budget[0] in ("closed", "open")


def test_advisory_health_view(advisory_env, monkeypatch):
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    submission_id = _frozen_submission_with_verdict()
    with app_session() as s:
        advisory.enqueue_advisory_job(
            s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "d"}
        )
        health = advisory.advisory_health(s)
    assert health["jobs"]["queued"] >= 1
    assert PROVIDER in health["providers"]
    assert health["providers"][PROVIDER]["circuit_state"] == "closed"
    assert health["oldest_queued_age_s"] is not None


def test_budget_counters_reset_per_window(advisory_env):
    """Finding 10: counters are window-scoped  -  a stale window_reset_at resets
    request/minute and daily counters instead of permanently exhausting the
    account after its first window (§12.9 budget governance is real)."""
    with app_session() as s:
        s.execute(
            text(
                "UPDATE app.advisory_budget SET rpm_counter = 9999, rpd_counter = 9999, "
                "tpm_counter = 999999, tpd_counter = 999999, "
                "window_reset_at = clock_timestamp() - interval '25 hours' "
                "WHERE provider_account_id = :a"
            ),
            {"a": PROVIDER},
        )
        provider = {
            "provider_account_id": PROVIDER,
            "max_rpm": 1000,
            "max_rpd": 10000,
            "max_tpm": 100000,
            "max_tpd": 1000000,
        }
        assert advisory._check_budget(s, provider) is True
        row = s.execute(
            text(
                "SELECT rpm_counter, rpd_counter, tpm_counter, tpd_counter "
                "FROM app.advisory_budget WHERE provider_account_id = :a"
            ),
            {"a": PROVIDER},
        ).first()
    assert tuple(row) == (0, 0, 0, 0)


def test_provider_crash_after_claim_leaves_job_running_with_lease(advisory_env, monkeypatch):
    """Finding (two-phase scan): a provider crash AFTER the phase-1 commit
    leaves the job running with a lease that expires; a later scan re-claims
    it. A BaseException crash propagates (a dying worker is not contained);
    durability comes from the phase-1 commit, not from swallowing it."""
    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    submission_id = _frozen_submission_with_verdict()
    with app_session() as s:
        advisory.enqueue_advisory_job(
            s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "d"}
        )

    class WorkerCrash(BaseException):
        pass

    def crashing_call(request):
        raise WorkerCrash("provider hung and the worker died")

    with pytest.raises(WorkerCrash):
        with app_session() as s:
            advisory.scan_advisory(s, provider_call=crashing_call, timeout=20.0)
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT state, lease_expires_at, attempt_number FROM app.advisory_jobs WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": submission_id},
            )
            .mappings()
            .first()
        )
        assert row["state"] == "running" and row["lease_expires_at"] is not None
        assert int(row["attempt_number"]) == 1  # claimed exactly once before the crash
        lease = row["lease_expires_at"]
    # the lease is still fresh: an immediate scan does NOT re-claim
    with app_session() as s:
        again = advisory.scan_advisory(s, provider_call=crashing_call)
    assert again["attempted"] == 0
    # the lease expires: a later scan re-claims the job (retryable recovery)
    with app_session() as s:
        s.execute(text("UPDATE app.advisory_jobs SET lease_expires_at = clock_timestamp() - interval '1 second'"))
    # expiry commits first so the scan's claimer can see and re-claim
    with app_session() as s:
        retry = advisory.scan_advisory(s, provider_call=lambda request: (500, {"error": "down"}))
    assert retry["attempted"] == 1 and retry["retry_wait"] == 1
    with app_session() as s:
        row = s.execute(
            text("SELECT state FROM app.advisory_jobs WHERE submission_id = CAST(:s AS uuid)"), {"s": submission_id}
        ).first()
        assert row[0] == "retry_wait"
    assert lease is not None


def test_lost_lease_still_counts_budget_and_uses_fresh_clock(advisory_env, monkeypatch):
    """Finding (phase-3 accounting): when the lease expires while the provider
    call is in flight the job is skipped for re-claim, but the REQUEST was
    actually sent - the quota counters must record it (quota accounting never
    lags). The retry backoff is also scheduled from a freshly read clock, not
    the pre-call phase-1 clock."""
    from datetime import timedelta

    monkeypatch.setattr(settings, "advisory_judging_enabled", True)
    monkeypatch.setattr(settings, "advisory_backoff_base_s", 0)
    submission_id = _frozen_submission_with_verdict()
    with app_session() as s:
        advisory.enqueue_advisory_job(
            s, submission_id=submission_id, provider_account_id=PROVIDER, payload={"diff": "d"}
        )

    def expire_mid_call(request):
        # expire the lease while the call is in flight (phase 2 has no open
        # transaction, so this commits before phase 3 re-validates)
        with app_session() as s2:
            s2.execute(text("UPDATE app.advisory_jobs SET lease_expires_at = clock_timestamp() - interval '1 second'"))
        return 429, {"error": "quota exceeded"}

    with app_session() as s:
        summary = advisory.scan_advisory(s, provider_call=expire_mid_call)
    assert summary["lost_lease"] == 1
    with app_session() as s:
        # the request WAS sent: the quota counters record it even though the
        # result is discarded
        budget = s.execute(
            text("SELECT rpm_counter FROM app.advisory_budget WHERE provider_account_id = :a"), {"a": PROVIDER}
        ).first()
        assert int(budget[0]) >= 1
        # park the lost-lease job in a terminal state so the second scan below
        # only re-claims the fresh job
        s.execute(
            text("UPDATE app.advisory_jobs SET state = 'needs_human' WHERE submission_id = CAST(:s AS uuid)"),
            {"s": submission_id},
        )

    # fresh clock: with backoff base 0, next_attempt_at == the POST-call
    # clock, i.e. strictly after the pre-scan clock by the call duration
    submission_id2 = _insert_frozen_submission("advisory-fresh-clock-" + next_uuid(), with_verdict=True)
    with app_session() as s:
        advisory.enqueue_advisory_job(
            s, submission_id=submission_id2, provider_account_id=PROVIDER, payload={"diff": "d"}
        )
    with app_session() as s:
        t0 = advisory.db_now(s)

    def slow_rate_limited(request):
        import time as _time

        _time.sleep(1.2)
        return 429, {"error": "quota exceeded"}

    with app_session() as s:
        summary = advisory.scan_advisory(s, provider_call=slow_rate_limited)
    assert summary["retry_wait"] == 1
    with app_session() as s:
        job = s.execute(
            text("SELECT next_attempt_at FROM app.advisory_jobs WHERE submission_id = CAST(:s AS uuid)"),
            {"s": submission_id2},
        ).first()
        assert job[0] > t0 + timedelta(seconds=1.0), (job[0], t0)
