#!/usr/bin/env python3
"""End-to-end journey verification against a RUNNING platform (API + worker).

Exercises the P0 journeys from ONE_SHOT_ACCEPTANCE_CRITERIA.md:
organizer lifecycle, participant activation->lobby->report submission with
idempotency, reviewer decision, scoring ledger, CTF flags, release, results,
dispute, plus the four-level flow (repo lock, level gates, L1-L4 submissions,
artifacts, publication). Prints PASS/FAIL per step and exits nonzero on any
failure; each script summary states its own checks-passed count (the count
grows with each wave's coverage — trust the summary, not a fixed number).

REM-002 Wave 4 process split: --staff-base selects where organizer/admin and
reviewer journey steps are sent. Against the FINAL split stack
(scripts/run_dev.sh, docker-compose api+staff-api+worker, the systemd units)
--staff-base MUST differ from --base, and the journey then asserts the split
is real, not just configured:

- staff/admin/review steps (login, step-up, admin routes, review routes) go
  to the STAFF base — staff authenticate on their own origin (WAVE_PLAN
  section 4.2), never on the participant origin;
- every staff route family 404s on the PARTICIPANT base (/v1/admin sample,
  /v1/review sample, /v1/ops/flags, /v1/testing sample, the staff-owned
  POST /v1/execution/jobs/{id}/cancel inside an otherwise participant family,
  and — PR final R3 relocations — POST /v1/execution/submissions/{id}/
  official-run-signature and POST /v1/auth/register, both staff-app-only
  routes outside the family prefixes) — 404 by construction, never 401/403
  which would prove the route exists;
- the participant /health?detail=full carries no staff-only worker/queue
  signals, while the STAFF base serves that branch (401 without a staff
  token).

Omitting --staff-base keeps every step on --base: that is the single-origin
gateway shape (one gateway routing both families), still supported for
rehearsment topologies.

Worker drains are condition-based (PR #67): drain_jobs polls GET
/v1/admin/system/health on the STAFF base (organizer auth) until no jobs are
queued or running, bounded by a monotonic deadline, and fails loud with the
dead-letter jobs on timeout or on quiet-with-dead-letters — the journey never
continues on top of a stuck worker.

Usage: python scripts/e2e_journey.py --base http://127.0.0.1:8100 \
                                   [--staff-base http://127.0.0.1:8101]
Run scripts/run_dev.sh first.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8100"
# Staff/admin origin for the organizer/admin + reviewer journey steps; set
# from --staff-base (defaults to --base for backward compatibility with the
# combined transitional app and single-origin gateways).
STAFF_BASE = "http://127.0.0.1:8100"
PARTICIPANT_PW = "Dev-only!Passw0rd!"
STAFF_PW = "Dev-only!Passw0rd!"
REPO_ROOT = Path(__file__).resolve().parent.parent


def flag1_plaintext() -> str:
    """FLAG-1 is packaging-time generated (AUD-041); read it from the
    untracked organizer manifest instead of hardcoding a value here."""
    path = REPO_ROOT / "organizer" / "flag-1-plaintext.json"
    if not path.exists():
        sys.exit(
            "organizer/flag-1-plaintext.json is missing; "
            "run python scripts/build_marina_challenge.py --flags-only first"
        )
    return json.loads(path.read_text(encoding="utf-8"))["flag_1"]["plaintext"]


results: list[tuple[str, bool, str]] = []
c: httpx.Client


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}: {name}" + (f" ({detail})" if detail and not ok else ""))


def login(client: httpx.Client, email: str, password: str, base: str | None = None) -> str:
    """Log in (retrying while the per-IP login limiter is saturated).

    ``base`` selects the origin: participant accounts use the public origin
    (default BASE); staff accounts pass STAFF_BASE so they authenticate on
    their own origin (REM-002 Wave 4). The retry deadline is monotonic so a
    wall-clock jump cannot stretch the 60s window.
    """
    target = base or BASE
    deadline = time.monotonic() + 60
    while True:
        r = client.post(f"{target}/v1/auth/login", json={"email": email, "password": password})
        if r.status_code != 429 or time.monotonic() > deadline:
            r.raise_for_status()
            return r.json()["access_token"]
        time.sleep(3)


# Review fix (round 3, nit 16): the health endpoint's dead-letter count is
# GLOBAL, not event-scoped; on a long-lived dev DB, stale dead rows from an
# earlier session hard-failed the first drain. main() snapshots the
# pre-existing count right after the event is resolved, before any journey
# work; drains fail only on NEW dead letters (count growing during THIS run).
_DEAD_BASELINE: int | None = None


def _global_dead_count(staff: httpx.Client) -> int:
    """Current GLOBAL dead-letter count (system health jobs.dead).

    Fails loud on a non-200 or malformed health response: a silent 0 here
    would zero the baseline and re-introduce the stale-dead-letter first-drain
    failure this snapshot exists to prevent (R4-M9; same contract as
    four_level_journey._global_dead_count)."""
    # REM-002 split: /v1/admin/* is STAFF-only; the participant base 404s
    # admin routes by construction (merge regression from main's single-origin
    # form - caught by the CI backend-e2e journey on the split stack).
    r = staff.get(f"{STAFF_BASE}/v1/admin/system/health")
    if r.status_code != 200:
        raise RuntimeError(f"system health unavailable for dead-letter baseline: [{r.status_code}] {r.text[:160]}")
    try:
        body = r.json()
    except ValueError as err:
        raise RuntimeError(f"system health returned a non-JSON body: {r.text[:160]}") from err
    jobs = body.get("jobs") if isinstance(body, dict) else None
    if not isinstance(jobs, dict):
        raise RuntimeError(f"system health body has no jobs object: {r.text[:160]}")
    return int(jobs.get("dead", 0))


def _dead_allowed() -> int:
    """Dead letters that may pre-exist without failing a drain (see above)."""
    return _DEAD_BASELINE if _DEAD_BASELINE is not None else 0


def _queue_explicitly_empty(oc: httpx.Client) -> bool:
    """Explicit empty-queue read confirming the drained streak (R4-M8a).

    oldest_queued_age_s is int()-truncated server-side (COALESCE over
    now() - created_at), so a job enqueued under a second ago also reads 0
    and a burst of rapid enqueues can hold two consecutive age-0 polls. The
    system health endpoint reports the live queued/running row counts
    instead, so its zero is an actual empty queue (the same predicate
    four_level_journey.jobs_drained waits on). A failing read counts as
    "not empty" so the drain keeps polling until its own timeout fires.
    """
    if oc is None:
        # Offline harness contract (scripts/architecture/test_harness_units.py):
        # live_ops is scripted and no client exists, so the explicit read is
        # unavailable and the age-0 streak alone is the drain predicate there.
        return True
    # REM-002 split: /v1/admin/* lives on the staff origin; the participant
    # base 404s the read under the split and a 404 counts as "not empty"
    # (R4-M8a), which would hold every drain to its own timeout.
    r = oc.get(f"{STAFF_BASE}/v1/admin/system/health")
    if r.status_code != 200:
        return False
    try:
        jobs = (r.json() or {}).get("jobs")
    except ValueError:
        return False
    if not isinstance(jobs, dict):
        return False
    try:
        return int(jobs.get("queued", 0)) == 0 and int(jobs.get("running", 0)) == 0
    except (TypeError, ValueError):
        return False


# REM-003 step-up elevation lasts STEP_UP_WINDOW_S = 300s server-side
# (backend/app/deps.py); the late release and dispute blocks can start
# minutes after the boot confirmation. Track the last confirmation with a
# monotonic timestamp and re-confirm once most of the window has elapsed
# (R4-M8c; 180s is 60% of the 300s window).
_STEPUP_RECONFIRM_AFTER_S = 180.0
_last_step_up_monotonic: float = 0.0


def confirm_step_up(oc: httpx.Client) -> None:
    """One organizer step-up confirmation; raises if the endpoint fails."""
    global _last_step_up_monotonic
    # REM-002 split: step-up is a staff-app route; the organizer confirms
    # elevation on the staff origin (identical to BASE single-origin).
    oc.post(f"{STAFF_BASE}/v1/auth/step-up", json={"password": STAFF_PW}).raise_for_status()
    _last_step_up_monotonic = time.monotonic()


def ensure_step_up(oc: httpx.Client) -> None:
    """Re-confirm organizer step-up when the elevation may be near expiry."""
    if time.monotonic() - _last_step_up_monotonic > _STEPUP_RECONFIRM_AFTER_S:
        confirm_step_up(oc)


def live_ops(oc: httpx.Client, event_id: str) -> dict:
    """The admin control-room view: the organizer-observable state the drain
    polls (submission counts, job queue with queue age and dead letters,
    review backlog)."""
    # REM-002 split delta: /v1/admin/* lives on the staff origin.
    r = oc.get(f"{STAFF_BASE}/v1/admin/events/{event_id}/live")
    r.raise_for_status()
    return r.json()


def drain_jobs(oc: httpx.Client, event_id: str, *, label: str = "worker drain", timeout_s: float = 120.0) -> None:
    """Condition-based worker drain over the control-room job queue.

    Waits until the queue reports NO queued work on two consecutive polls
    (a claimed-but-running job is invisible to the queue age, so one drained
    poll is not proof; the worker polls every 2s, so two consecutive drained
    polls mean the queue settled), then FAILS when the queue still reports
    dead letters at drain completion: a drained queue that produced dead
    letters is not a clean drain. Dead letters are counted relative to the
    pre-run baseline main() snapshots (nit 16: stale rows on a long-lived dev
    DB must not fail the first drain); with no baseline set (offline harness
    runs) the gate is absolute. Failures raise AssertionError with the same
    expected-vs-observed diagnostics as the other wait helpers, so the
    journey exits nonzero without masking the cause.

    REM-002 split delta: the control-room endpoints the drain polls
    (live_ops) live on the STAFF origin (admin route family), so the
    organizer client addresses STAFF_BASE.
    """
    streak = {"drained": 0}
    deadline = time.monotonic() + timeout_s
    observation: dict = {}
    while True:
        live = live_ops(oc, event_id)
        queue = live.get("job_queue") or {}
        observation = {
            "oldest_queued_age_s": queue.get("oldest_queued_age_s"),
            "dead_letters": queue.get("dead_letters"),
            "review_backlog": live.get("review_backlog"),
        }
        streak["drained"] = streak["drained"] + 1 if observation["oldest_queued_age_s"] == 0 else 0
        if streak["drained"] >= 2:
            # The age-0 window: a job enqueued under a second ago also reads
            # 0, so the streak alone is not an empty-queue proof while jobs
            # are still being enqueued. Confirm with the explicit read; any
            # queued or running work restarts the streak (R4-M8a).
            if _queue_explicitly_empty(oc):
                break
            streak["drained"] = 0
        if time.monotonic() >= deadline:
            diagnostics = _drain_diagnostics(oc, event_id, observation)
            raise AssertionError(
                f"drain: {label} timed out after {timeout_s:.0f}s; "
                "expected: two consecutive polls with oldest_queued_age_s == 0 (no queued jobs); "
                f"observed: {json.dumps(observation, default=str)[:1500]}; {diagnostics}"
            )
        time.sleep(1.0)
    if observation["dead_letters"] > _dead_allowed():
        # Quiet with NEW dead letters means work that will never complete;
        # fail HERE with the dead jobs instead of surfacing later as an
        # unrelated check failure.
        diagnostics = _drain_diagnostics(oc, event_id, observation)
        raise AssertionError(
            f"drain: {label} found dead letters; "
            "expected: dead_letters == 0 at drain completion"
            + (f" beyond the pre-run baseline of {_dead_allowed()}" if _DEAD_BASELINE is not None else "")
            + f"; observed: {json.dumps(observation, default=str)[:1500]}; {diagnostics}"
        )


def _drain_diagnostics(oc: httpx.Client | None, event_id: str, jobs: dict) -> str:
    """Operator hint for a failed drain: last queue state + dead letters.

    Best-effort: an unavailable client (offline harness runs script live_ops
    with a stubbed transport) or a failing control-room read degrades to the
    last observed queue state instead of masking the drain failure.
    """
    dead: list[dict] = []
    if oc is not None:
        try:
            # REM-002 split delta: /v1/admin/* lives on the staff origin.
            live = oc.get(f"{STAFF_BASE}/v1/admin/events/{event_id}/live")
            if live.status_code == 200:
                dead = (live.json().get("job_queue") or {}).get("dead_letter_jobs") or []
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
    parts = (f"{j.get('kind')} {str(j.get('id'))[:8]} err={str(j.get('last_error'))[:120]}" for j in dead)
    dead_desc = "; ".join(parts) or "none"
    return f"jobs={jobs} dead_letter_jobs={dead_desc} (worker log: run scripts/run_dev.sh and check the worker output)"


def login_staff(client: httpx.Client, email: str) -> str:
    """Staff login on the STAFF origin (REM-002 Wave 4: staff log in and
    refresh on their own origin — no cross-origin cookies)."""
    return login(client, email, STAFF_PW, base=STAFF_BASE)


TEAM1 = ["p1.team1@example.com", "p2.team1@example.com", "p3.team1@example.com", "p4.team1@example.com"]
TEAM2 = [
    "p1.team2@example.com",
    "p2.team2@example.com",
    "p3.team2@example.com",
    "p4.team2@example.com",
    "p5.team2@example.com",
]


_clients: dict[str, httpx.Client] = {}


def participant(email: str) -> httpx.Client:
    """A signed-in participant client with rules accepted (cached per email).

    Caching matters: the platform caps live sessions per user and rate-limits
    login, so re-creating a client for the same account would evict the older
    session and eventually trip the login limiter.
    """
    if email in _clients:
        return _clients[email]
    token = login(c, email, PARTICIPANT_PW)
    pc = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {token}"})
    me = pc.get(f"{BASE}/v1/me").json()
    if not me.get("rules_accepted"):
        pc.post(f"{BASE}/v1/me/acceptances", json={}).raise_for_status()
    _clients[email] = pc
    return pc


def level_catalog(pc: httpx.Client) -> dict[int, dict]:
    data = pc.get(f"{BASE}/v1/levels").json()
    if "levels" not in data:
        raise RuntimeError(f"level catalog unavailable: {str(data)[:200]}")
    return {int(row["level_no"]): row for row in data["levels"]}


def enter_workspace(pc: httpx.Client, level_no: int) -> httpx.Response:
    """Enter the execution node (gate enforced server-side, pointer -> exec)."""
    return pc.get(f"{BASE}/v1/levels/{level_no}/workspace")


def ensure_level_active(oc: httpx.Client, level_no: int) -> bool:
    """Drive a level stage draft -> sealed -> armed -> active (idempotent).

    The organizer control route is step-up gated, so confirm identity first;
    the gate ignores ``starts_at`` once the stage is active.
    """
    oc.post(f"{STAFF_BASE}/v1/auth/step-up", json={"password": STAFF_PW})
    lead = participant(TEAM1[0])
    status = level_catalog(lead).get(level_no, {}).get("status")
    for action, required in (("seal", "draft"), ("arm", "sealed"), ("start", "armed")):
        if status == "active":
            break
        if status != required:
            continue
        stage_id = level_catalog(lead)[level_no]["stage_id"]
        oc.post(
            f"{STAFF_BASE}/v1/admin/stages/{stage_id}/control",
            json={"action": action, "reason": "e2e four-level rehearsal"},
        )
        status = level_catalog(lead).get(level_no, {}).get("status")
    return level_catalog(lead).get(level_no, {}).get("status") == "active"


def four_level_journey(oc: httpx.Client, event_id: str) -> None:
    """Audit Bug 7: repo lock, level gates, artifacts, submissions, publication.

    Each step logs in fresh: the platform caps live sessions per user, so a
    long-lived client would be evicted by its own later logins.
    """
    print("== four-level journey ==")
    # R4-M8c: confirm_step_up raises on failure and stamps the monotonic
    # clock the late blocks re-confirm from (replaces the raw split-origin post).
    confirm_step_up(oc)

    lead = participant(TEAM1[0])
    non_lead = participant(TEAM1[1])
    catalog = level_catalog(lead)
    check("four-level: catalog has four levels", len(catalog) == 4, str(sorted(catalog)))
    l1_stage = catalog[1]["stage_id"]

    # --- repo lock -----------------------------------------------------------
    r = non_lead.post(
        f"{BASE}/v1/team/repo-lock",
        json={"option": "A", "confirm": True},
        headers={"Idempotency-Key": "e2e-four-level-nonlead"},
    )
    check("four-level: non-lead cannot lock the repo", r.status_code == 403, f"{r.status_code}")
    r = lead.post(
        f"{BASE}/v1/team/repo-lock",
        json={"option": "A", "confirm": True},
        headers={"Idempotency-Key": "e2e-four-level-lock"},
    )
    check("four-level: lead locks the repo", r.status_code == 200, r.text[:200])
    r = participant(TEAM1[0]).post(
        f"{BASE}/v1/team/repo-lock",
        json={"option": "A", "confirm": True},
        headers={"Idempotency-Key": "e2e-four-level-lock"},
    )
    check("four-level: repo lock replay is idempotent", r.status_code == 200, r.text[:150])
    r = participant(TEAM2[0]).post(
        f"{BASE}/v1/team/repo-lock",
        json={"option": "A", "confirm": True},
        headers={"Idempotency-Key": "e2e-four-level-lock-team2"},
    )
    check("four-level: team 2 locks the repo", r.status_code == 200, r.text[:150])

    # --- level 1 gate + content ---------------------------------------------
    gate = participant(TEAM1[0]).get(f"{BASE}/v1/levels/1/gate").json()
    check("four-level: level 1 gate open after lock", gate.get("allowed") is True, str(gate)[:200])
    content = participant(TEAM1[0]).get(f"{BASE}/v1/levels/1/content")
    check(
        "four-level: level 1 content readable",
        content.status_code == 200 and bool(content.json().get("explain_markdown")),
        content.text[:150],
    )
    check("four-level: level 1 active", ensure_level_active(oc, 1), str(level_catalog(participant(TEAM1[0])).get(1)))

    # --- level 1 submissions (whole event, so publication is unblocked) ------
    for email in TEAM1 + TEAM2:
        pc = participant(email)
        enter_workspace(pc, 1).raise_for_status()
        r = pc.post(
            f"{BASE}/v1/levels/1/submit",
            json={"flags": [], "confirm_empty": True},
            headers={"Idempotency-Key": f"e2e-l1-{email}"},
        )
        check(f"four-level: level 1 empty submit ({email})", r.status_code == 202, r.text[:150])
    drain_jobs(oc, event_id, label="L1 submissions")

    # --- level 2 gate + submissions (team 1) --------------------------------
    check("four-level: level 2 active", ensure_level_active(oc, 2), str(level_catalog(participant(TEAM1[0])).get(2)))
    gate2 = participant(TEAM1[0]).get(f"{BASE}/v1/levels/2/gate").json()
    check("four-level: level 2 gate open after team finished L1", gate2.get("allowed") is True, str(gate2)[:200])
    for email in TEAM1:
        pc = participant(email)
        enter_workspace(pc, 2).raise_for_status()
        r = pc.post(
            f"{BASE}/v1/levels/2/submit",
            json={"flags": [], "confirm_empty": True},
            headers={"Idempotency-Key": f"e2e-l2-{email}"},
        )
        check(f"four-level: level 2 empty submit ({email})", r.status_code == 202, r.text[:150])
    drain_jobs(oc, event_id, label="L2 submissions")

    # --- level 3: artifact upload + submission ------------------------------
    check("four-level: level 3 active", ensure_level_active(oc, 3), str(level_catalog(participant(TEAM1[0])).get(3)))
    bad = participant(TEAM1[0]).post(
        f"{BASE}/v1/uploads",
        params={"level": 3},
        files={"file": ("notes.txt", b"not an artifact")},
    )
    check(
        "four-level: artifact extension enforced",
        bad.status_code == 422 and bad.json()["error"]["code"] == "ARTIFACT_INVALID",
        f"{bad.status_code} {bad.text[:120]}",
    )
    for email in TEAM1:
        pc = participant(email)
        enter_workspace(pc, 3).raise_for_status()
        up = pc.post(
            f"{BASE}/v1/uploads",
            params={"level": 3},
            files={"file": ("fix.patch", b"--- a/app.js\n+++ b/app.js\n@@ -1 +1 @@\n-old\n+new\n")},
        )
        check(f"four-level: level 3 artifact staged ({email})", up.status_code == 200, up.text[:150])
        r = pc.post(
            f"{BASE}/v1/levels/3/submit",
            json={"artifact_id": up.json().get("artifact_id"), "flags": []},
            headers={"Idempotency-Key": f"e2e-l3-{email}"},
        )
        check(f"four-level: level 3 artifact submit ({email})", r.status_code == 202, r.text[:150])
    drain_jobs(oc, event_id, label="L3 submissions")

    # --- level 4: artifact upload + submission ------------------------------
    check("four-level: level 4 active", ensure_level_active(oc, 4), str(level_catalog(participant(TEAM1[0])).get(4)))
    for email in TEAM1:
        pc = participant(email)
        enter_workspace(pc, 4).raise_for_status()
        up = pc.post(
            f"{BASE}/v1/uploads",
            params={"level": 4},
            files={"file": ("verify.patch", b"--- a/test.js\n+++ b/test.js\n@@ -1 +1 @@\n-a\n+b\n")},
        )
        check(f"four-level: level 4 artifact staged ({email})", up.status_code == 200, up.text[:150])
        r = pc.post(
            f"{BASE}/v1/levels/4/submit",
            json={"artifact_id": up.json().get("artifact_id"), "flags": []},
            headers={"Idempotency-Key": f"e2e-l4-{email}"},
        )
        check(f"four-level: level 4 artifact submit ({email})", r.status_code == 202, r.text[:150])
    drain_jobs(oc, event_id, label="L4 submissions")

    pointer = participant(TEAM1[0]).get(f"{BASE}/v1/levels").json().get("pointer")
    check("four-level: lead pointer reached level 4", (pointer or {}).get("level_no") == 4, str(pointer))

    # --- publication of level 1 ---------------------------------------------
    # The level 3/4 artifact submissions produced review work; the release
    # preflight blocks on any open item in the event, so clear the queue first.
    rev = httpx.Client(
        timeout=15,
        headers={"Authorization": f"Bearer {login_staff(c, 'reviewer1@example.com')}"},
    )
    for _ in range(10):
        items = rev.get(f"{STAFF_BASE}/v1/review/queue").json()["items"]
        if not items:
            break
        for item in items:
            if rev.post(f"{STAFF_BASE}/v1/review/items/{item['review_item_id']}/claim").status_code != 200:
                continue
            rev.post(
                f"{STAFF_BASE}/v1/review/items/{item['review_item_id']}/decision",
                json={
                    "decision": "accept_full",
                    "rubric": {
                        "functionality": 1.0,
                        "root_cause": 1.0,
                        "code_quality": 1.0,
                        "testing": 1.0,
                        "evidence": 1.0,
                    },
                },
            )
        drain_jobs(oc, event_id, label="review queue clear")

    # R4-M8c: the queue clears and drains above can outlive the 300s step-up
    # window; re-confirm the organizer elevation before the late release block.
    ensure_step_up(oc)
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/stages/{l1_stage}/control", json={"action": "end", "reason": "e2e four-level end"}
    )
    check("four-level: level 1 ended", r.status_code == 200, r.text[:150])
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/stages/{l1_stage}/release", json={"action": "evaluate", "reason": "e2e four-level"}
    )
    check("four-level: level 1 evaluating", r.status_code == 200, r.text[:150])
    drain_jobs(oc, event_id, label="L1 evaluation")
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/stages/{l1_stage}/release", json={"action": "release", "reason": "e2e four-level"}
    )
    check("four-level: level 1 released", r.status_code == 200, r.text[:200])
    drain_jobs(oc, event_id, label="L1 release")

    res = participant(TEAM1[0]).get(f"{BASE}/v1/results/{l1_stage}")
    check(
        "four-level: level 1 results published",
        res.status_code == 200 and res.json().get("released") is True,
        res.text[:200],
    )
    lb = participant(TEAM1[0]).get(f"{BASE}/v1/leaderboard/{l1_stage}")
    check(
        "four-level: level 1 leaderboard visible",
        lb.status_code == 200 and lb.json().get("visible") is True,
        lb.text[:150],
    )
    score = participant(TEAM1[0]).get(f"{BASE}/v1/team/score").json()
    check(
        "four-level: team score published (not null)",
        score.get("released_total") is not None or score.get("total") is not None,
        str(score)[:200],
    )
    check(
        "four-level: level 1 marked complete for the lead",
        level_catalog(participant(TEAM1[0])).get(1, {}).get("participant_status") in ("done", "submitted"),
        str(level_catalog(participant(TEAM1[0])).get(1, {}).get("participant_status")),
    )


def main() -> int:
    global BASE, STAFF_BASE, c
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument(
        "--staff-base",
        default=None,
        help="base URL for organizer/admin and reviewer steps (default: same as --base)",
    )
    args = ap.parse_args()
    BASE = args.base
    STAFF_BASE = args.staff_base or args.base

    c = httpx.Client(timeout=15)
    print("== journey start ==")
    if STAFF_BASE != BASE:
        print(f"== participant base {BASE} / staff base {STAFF_BASE} (REM-002 split) ==")
        # With a split stack the participant origin must NOT serve staff
        # route families at all (spec REM-002 4.3: 404 by construction, not
        # 401/403 which would prove the route exists). One representative
        # probe per family, plus the sneaky ones: POST
        # /v1/execution/jobs/{id}/cancel is a STAFF route living inside an
        # otherwise-participant family (WAVE_PLAN amendment 1), and the two
        # PR-final-R3 relocations (official-run-signature, admin-only
        # register) are staff-app-only routes outside the family prefixes.
        for method, path in (
            ("GET", "/v1/admin/events"),
            ("GET", "/v1/review/queue"),
            ("GET", "/v1/ops/flags"),
            ("GET", "/v1/testing/health"),
            ("POST", f"/v1/execution/jobs/{uuid.uuid4()}/cancel"),
            ("POST", f"/v1/execution/submissions/{uuid.uuid4()}/official-run-signature"),
            ("POST", "/v1/auth/register"),
        ):
            probe = c.request(method, f"{BASE}{path}")
            check(
                f"participant base 404s {method} {path.split('?')[0]} (no staff routes)",
                probe.status_code == 404,
                str(probe.status_code),
            )
        # The staff-only /health?detail=full branch (worker/queue signals,
        # REM-056) must not exist on the participant surface at all: the
        # participant probe ignores the detail parameter.
        probe = c.get(f"{BASE}/health", params={"detail": "full"})
        check(
            "participant /health?detail=full carries no staff worker/queue signals",
            probe.status_code in (200, 503)
            and not any(k in probe.json() for k in ("jobs", "worker_lease_owners", "scheduler_leader_lock")),
            f"{probe.status_code} {probe.text[:150]}",
        )
        # The staff base, conversely, must actually BE the staff app: the
        # detail branch exists there and is staff-gated (401 without a token).
        probe = c.get(f"{STAFF_BASE}/health", params={"detail": "full"})
        check(
            "staff base serves the staff-only /health?detail=full branch (401 anonymous)",
            probe.status_code in (401, 403),
            str(probe.status_code),
        )

    # --- 0. health -----------------------------------------------------------
    h = c.get(f"{BASE}/health").json()
    check("health: app db up", h.get("database_app") == "up", str(h))
    check("health: gt owned by evaluator", h.get("database_gt") == "owned-by-evaluator", str(h))
    if STAFF_BASE != BASE:
        hs = c.get(f"{STAFF_BASE}/health").json()
        check("staff base health: app db up", hs.get("database_app") == "up", str(hs))

    # --- 1. organizer: stage lifecycle ---------------------------------------
    # Staff authenticate on the STAFF origin (REM-002 Wave 4): login and
    # step-up both go to STAFF_BASE (identical to BASE in single-origin mode).
    org_token = login_staff(c, "organizer@example.com")
    oc = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {org_token}"})
    # REM-003/005: lifecycle routes are step-up gated and require an audited reason.
    confirm_step_up(oc)
    events = oc.get(f"{STAFF_BASE}/v1/admin/events").json()["events"]
    event_id = events[0]["id"]
    # Snapshot pre-existing (stale, other-session) dead letters BEFORE journey
    # work starts, so drains fail only on dead letters THIS run creates (nit 16).
    global _DEAD_BASELINE
    _DEAD_BASELINE = _global_dead_count(oc)
    # event lifecycle: configured -> ready (readiness gate) -> live
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/events/{event_id}/status",
        json={"status": "ready", "reason": "e2e rehearsal: event to ready"},
    )
    check("event configured -> ready", r.status_code == 200, r.text[:200])
    for item in oc.get(f"{STAFF_BASE}/v1/admin/events/{event_id}/readiness").json()["items"]:
        oc.post(
            f"{STAFF_BASE}/v1/admin/events/{event_id}/readiness/{item['key']}",
            json={"state": "checked", "reason": "e2e rehearsal: readiness checked"},
        )
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/events/{event_id}/status",
        json={"status": "live", "reason": "e2e rehearsal: event live"},
    )
    check("readiness gate blocks/permits live transition", r.status_code == 200, r.text[:200])
    # stage id from a staff state read (staff see configured+ stages too)
    stages = oc.get(f"{STAFF_BASE}/v1/admin/events/{event_id}/live").json()["stages"]
    stage_id = stages[0]["id"]
    r = oc.post(f"{STAFF_BASE}/v1/admin/stages/{stage_id}/control", json={"action": "seal", "reason": "e2e rehearsal"})
    check("organizer seals the stage", r.status_code == 200, r.text[:200])
    r = oc.post(f"{STAFF_BASE}/v1/admin/stages/{stage_id}/control", json={"action": "arm", "reason": "e2e rehearsal"})
    check("organizer arms the stage", r.status_code == 200, r.text[:200])
    r = oc.post(f"{STAFF_BASE}/v1/admin/stages/{stage_id}/control", json={"action": "start", "reason": "e2e rehearsal"})
    check("organizer starts the stage", r.status_code == 200, r.text[:200])

    # --- 2. participant: login, rules, lobby ---------------------------------
    p_token = login(c, "p1.team1@example.com", PARTICIPANT_PW)
    pc = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {p_token}"})
    me = pc.get(f"{BASE}/v1/me").json()
    check("participant login + profile", me.get("role") == "participant", str(me)[:200])
    check("participant has a team", (me.get("team") or {}).get("name") == "Team Lambda", str(me.get("team")))
    if not me.get("rules_accepted"):
        pc.post(f"{BASE}/v1/me/acceptances", json={}).raise_for_status()
    me = pc.get(f"{BASE}/v1/me").json()
    check("rules acceptance recorded", me.get("rules_accepted") is True)

    st = pc.get(f"{BASE}/v1/state").json()
    check("round state shows active stage", st["round"]["status"] == "active", str(st["round"])[:150])
    t = pc.get(f"{BASE}/v1/time").json()
    check("server time endpoint", "server_time_ms" in t)

    # --- 3. challenge files ---------------------------------------------------
    asg = pc.get(f"{BASE}/v1/assignments").json()
    check("assignment visible", len(asg["assignments"]) == 1, str(asg)[:200])
    challenge = asg["assignments"][0]
    check("challenge files listed", len(challenge["files"]) >= 11, str(len(challenge.get("files", []))))
    check("instructions present", "Marina" in (challenge.get("instructions_markdown") or ""))
    fid = challenge["challenge_id"]
    content = pc.get(f"{BASE}/v1/challenges/{fid}/files/content", params={"path": "http/routes/notes.js"}).json()
    check("file content readable", "deleteNote" in content.get("content", ""))
    r = pc.get(f"{BASE}/v1/challenges/{fid}/files/content", params={"path": "../../etc/passwd"})
    check("path traversal rejected", r.status_code == 400, f"{r.status_code}")
    r = pc.get(f"{BASE}/v1/challenges/{fid}/files/content", params={"path": "ORGANIZER_ANSWER_KEY.md"})
    check("answer key not served", r.status_code == 404, f"{r.status_code}")

    # --- 4. submit a bug report (idempotent) ----------------------------------
    idem = str(uuid.uuid4())
    report = {
        "kind": "bug_report",
        "challenge_id": fid,
        "file_path": "http/routes/notes.js",
        "line_start": 44,
        "line_end": 46,
        "category": "data_handling",
        "title": "Delete uses author id as note id",
        "description": "The delete route passes note.author_id into a query that matches by note id, so the wrong note is deleted silently when ids differ.",
        "impact": "Silent loss of user data",
        "evidence": "DELETE /api/notes/2 removes note 1 for user id 1; verified locally.",
        "suggested_fix": "Pass note.id instead of note.author_id.",
    }
    r1 = pc.post(f"{BASE}/v1/submissions", json=report, headers={"Idempotency-Key": idem})
    check("report accepted (202)", r1.status_code == 202, r1.text[:300])
    receipt1 = r1.json()
    check("receipt code present", bool(receipt1.get("receipt_code")), str(receipt1)[:200])
    r2 = pc.post(f"{BASE}/v1/submissions", json=report, headers={"Idempotency-Key": idem})
    check(
        "retry same key returns same receipt",
        r2.status_code == 202 and r2.json()["submission_id"] == receipt1["submission_id"],
        r2.text[:200],
    )
    r3 = pc.post(
        f"{BASE}/v1/submissions",
        json={**report, "title": "Different payload same key"},
        headers={"Idempotency-Key": idem},
    )
    check("same key different payload -> 409", r3.status_code == 409, f"{r3.status_code} {r3.text[:150]}")

    # cooldown: immediate second report on the same file must be 429
    r4 = pc.post(
        f"{BASE}/v1/submissions",
        json={**report, "title": "Cooldown probe second report", "line_start": 20, "line_end": 24},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    check(
        "file cooldown enforced",
        r4.status_code == 429 and r4.json()["error"]["code"] == "SUBMISSION_COOLDOWN",
        f"{r4.status_code} {r4.text[:150]}",
    )

    # second report on a different file
    time.sleep(1)
    report2 = {
        **report,
        "file_path": "config/env.js",
        "line_start": 1,
        "line_end": 3,
        "title": "Session TTL hard-coded in config",
        "description": "config/env.js pins sessionTtlSeconds to an unbalanced value, so sessions outlive the documented lifetime.",
        "category": "configuration",
    }
    r5 = pc.post(f"{BASE}/v1/submissions", json=report2, headers={"Idempotency-Key": str(uuid.uuid4())})
    check("second report on another file accepted", r5.status_code == 202, r5.text[:200])
    receipt5 = r5.json()

    # IDOR: participant 2 cannot read participant 1's submission
    p2_token = login(c, "p1.team2@example.com", PARTICIPANT_PW)
    p2c = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {p2_token}"})
    p2c.post(f"{BASE}/v1/me/acceptances", json={})
    r = p2c.get(f"{BASE}/v1/submissions/{receipt1['submission_id']}")
    check("IDOR: other participant's submission hidden", r.status_code == 404, f"{r.status_code}")

    # --- 5. evaluation pipeline ----------------------------------------------
    drain_jobs(oc, event_id, label="evaluation pipeline")
    subs = pc.get(f"{BASE}/v1/submissions").json()["submissions"]
    mine = [s for s in subs if s["id"] == receipt1["submission_id"]]
    # INT-01: participants see only "received" until results are released
    check(
        "feedback hidden before release (participant sees received only)",
        bool(mine) and mine[0]["status"] == "received",
        str(mine)[:250],
    )

    # --- 6. reviewer flow ------------------------------------------------------
    rev_token = login_staff(c, "reviewer1@example.com")
    rc = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {rev_token}"})
    # Both reports can produce review work. Release must not proceed while
    # either submission has an unresolved review item.
    expected_review_submissions = {receipt1["submission_id"], receipt5["submission_id"]}
    deadline = time.monotonic() + 15
    queue = []
    review_items = []
    while time.monotonic() < deadline:
        queue = rc.get(f"{STAFF_BASE}/v1/review/queue").json()["items"]
        review_items = [q for q in queue if q["submission_id"] in expected_review_submissions]
        if any(q["submission_id"] == receipt1["submission_id"] for q in review_items):
            break
        time.sleep(1.5)
    check(
        "evaluation pipeline created review work",
        any(q["submission_id"] == receipt1["submission_id"] for q in review_items),
        str(len(review_items)),
    )
    decisions = []
    for item in review_items:
        claimed = rc.post(f"{STAFF_BASE}/v1/review/items/{item['review_item_id']}/claim")
        if claimed.status_code == 404:
            continue  # another queue refresh removed a stale item
        if claimed.status_code != 200:
            decisions.append((item["review_item_id"], claimed.status_code, claimed.text[:160]))
            continue
        response = rc.post(
            f"{STAFF_BASE}/v1/review/items/{item['review_item_id']}/decision",
            json={
                "decision": "accept_full",
                "rubric": {
                    "functionality": 1.0,
                    "root_cause": 1.0,
                    "code_quality": 0.8,
                    "testing": 0.5,
                    "evidence": 1.0,
                },
                "notes": "verified against local repro",
            },
        )
        decisions.append((item["review_item_id"], response.status_code, response.text[:160]))
    check(
        "all event-journey review items resolved",
        all(status == 200 for _, status, _ in decisions),
        str(decisions),
    )

    # --- 7. organizer records functional test results (step-up) ---------------
    # confirm_step_up raises on failure (louder than the recorded check it
    # replaces) and stamps the monotonic clock the late blocks re-confirm from.
    confirm_step_up(oc)
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/challenges/{fid}/ground-truth/test-results",
        json={"submission_id": receipt1["submission_id"], "tests_passed": 1, "tests_total": 1},
    )
    check("functional test results recorded", r.status_code == 200, r.text[:200])
    drain_jobs(oc, event_id, label="test results recorded")

    # --- 8. CTF flags -----------------------------------------------------------
    flag_wrong = {"kind": "ctf_flag", "flag_code": "FLAG{not_a_flag}", "title": "flag attempt"}
    r = pc.post(f"{BASE}/v1/submissions", json=flag_wrong, headers={"Idempotency-Key": str(uuid.uuid4())})
    check("wrong flag accepted as submission", r.status_code == 202, r.text[:150])
    # REM-058: CTF flag submissions share the per-file report cooldown, so the
    # correct flag retries until the cooldown window passes (bounded wait).
    flag_ok = {"kind": "ctf_flag", "flag_code": flag1_plaintext(), "title": "admin gate bypass flag"}
    deadline = time.monotonic() + 45
    while True:
        r = pc.post(f"{BASE}/v1/submissions", json=flag_ok, headers={"Idempotency-Key": str(uuid.uuid4())})
        if r.status_code == 202 or time.monotonic() > deadline:
            break
        time.sleep(5)
    check("correct flag submitted", r.status_code == 202, r.text[:150])
    flag_receipt = r.json()
    drain_jobs(oc, event_id, label="ctf flag verification")
    # flag verification is hidden until release (INT-01); verified bonus is
    # asserted in the results breakdown after release (see ctf_bonus check)
    subs = pc.get(f"{BASE}/v1/submissions").json()["submissions"]
    flag_sub = next((s for s in subs if s["id"] == flag_receipt["submission_id"]), {})
    check(
        "flag status hidden from participant before release", flag_sub.get("status") == "received", str(flag_sub)[:150]
    )

    # --- 9. release results ------------------------------------------------------
    # REM-006: the release readiness gate blocks while review items are open,
    # so clear the remaining queue first (accept the residual work).
    for _ in range(10):
        items = rc.get(f"{STAFF_BASE}/v1/review/queue").json()["items"]
        if not items:
            break
        for item in items:
            claimed = rc.post(f"{STAFF_BASE}/v1/review/items/{item['review_item_id']}/claim")
            if claimed.status_code == 404:
                continue  # another queue refresh removed a stale item (same skip as the section 6 sibling)
            claimed.raise_for_status()
            rc.post(
                f"{STAFF_BASE}/v1/review/items/{item['review_item_id']}/decision",
                json={
                    "decision": "accept_full",
                    "rubric": {
                        "functionality": 1.0,
                        "root_cause": 1.0,
                        "code_quality": 1.0,
                        "testing": 1.0,
                        "evidence": 1.0,
                    },
                },
            ).raise_for_status()
        drain_jobs(oc, event_id, label="review queue clear")
    # R4-M8c: the review queue clear above can take minutes; re-confirm the
    # organizer elevation before the late release block.
    ensure_step_up(oc)
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/stages/{stage_id}/control", json={"action": "end", "reason": "e2e rehearsal end"}
    )
    check("stage ended", r.status_code == 200, r.text[:150])
    r = oc.post(f"{STAFF_BASE}/v1/admin/stages/{stage_id}/release", json={"action": "evaluate", "reason": "e2e"})
    check("stage evaluating", r.status_code == 200, r.text[:150])
    drain_jobs(oc, event_id, label="stage evaluation")
    r = oc.post(f"{STAFF_BASE}/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "e2e"})
    check("results released", r.status_code == 200, r.text[:150])
    drain_jobs(oc, event_id, label="results release")

    res = pc.get(f"{BASE}/v1/results/{stage_id}").json()
    check("participant results released", res.get("released") is True, str(res)[:200])
    check(
        "score breakdown has components",
        any(k in (res.get("by_component") or {}) for k in ("evidence_report", "code_review", "ctf_bonus")),
        str(res.get("by_component")),
    )
    check(
        "CTF flag verified as bonus",
        float((res.get("by_component") or {}).get("ctf_bonus", 0)) > 0,
        str(res.get("by_component")),
    )
    total = res.get("total", 0)
    check("total score positive", total > 0, str(total))

    lb = pc.get(f"{BASE}/v1/leaderboard/{stage_id}").json()
    check("leaderboard visible after release", lb.get("visible") is True and lb.get("snapshot"), str(lb)[:200])

    # ledger audit chain intact
    av = oc.get(f"{STAFF_BASE}/v1/admin/audit/verify").json()
    check("audit hash chain intact", av.get("intact") is True, str(av)[:200])

    # exports
    ex = oc.get(f"{STAFF_BASE}/v1/admin/events/{event_id}/export/results")
    check("results CSV export", ex.status_code == 200 and "team" in ex.text.lower()[:200], ex.text[:120])

    # dispute (the organizer resolve below is step-up gated; R4-M8c)
    ensure_step_up(oc)
    r = pc.post(
        f"{BASE}/v1/submissions/{receipt5['submission_id']}/dispute",
        json={"statement": "This duplicate of the delete-bug report was scored as needs_review; please confirm."},
    )
    check("dispute filed", r.status_code == 201, r.text[:200])
    disputes = oc.get(f"{STAFF_BASE}/v1/admin/disputes").json()["disputes"]
    check("organizer sees dispute", len(disputes) >= 1)
    d = disputes[0]
    r = oc.post(
        f"{STAFF_BASE}/v1/admin/disputes/{d['id']}/resolve",
        json={
            "outcome": "rejected",
            "resolution": "Report overlaps the already-awarded unit; original decision stands.",
        },
    )
    check("dispute resolved", r.status_code == 200, r.text[:200])

    # --- 10. four-level stack journey (audit Bug 7) ---------------------------
    four_level_journey(oc, event_id)

    print("== journey summary ==")
    failed = [n for n, ok, _ in results if not ok]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", failed)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
