#!/usr/bin/env python3
"""End-to-end journey verification against a RUNNING platform (API + worker).

Exercises the P0 journeys from ONE_SHOT_ACCEPTANCE_CRITERIA.md:
organizer lifecycle, participant activation->lobby->report submission with
idempotency, reviewer decision, scoring ledger, CTF flags, release, results,
dispute, plus the full four-level stack journey with REAL content (AUD-002):
manifest-derived L1/L2 findings, real patched L3/L4 artifacts, per-ticket
functional-test results, accepted reviews and non-zero ledger totals
reconciled across the ledger, the results endpoint and the leaderboard
snapshot.

All background-work waits are CONDITION-BASED (register item 'Make the E2E worker
drain condition-based'): every wait polls observable state through the admin
endpoints with a bounded monotonic deadline and distinct per-condition
helpers, and on timeout prints expected vs observed states + ids + elapsed.
The worker drain (drain_jobs) additionally FAILS when the queue still
reports dead letters at drain completion.

The journey is organizer-side CI tooling: it reads organizer/gt-manifest.json
at runtime (same trust pattern as backend/tests/flow_helpers.py) but never
prints GT explanations or answer content - only ids, codes and totals.
Prints PASS/FAIL per step and exits nonzero on any failure.

Usage: python scripts/e2e_journey.py [--base http://127.0.0.1:8100]
Run scripts/run_dev.sh first.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import io
import json
import sys
import time
import uuid
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8100"
PARTICIPANT_PW = "Dev-only!Passw0rd!"
STAFF_PW = "Dev-only!Passw0rd!"
REPO_ROOT = Path(__file__).resolve().parent.parent

# Evaluation terminal states a submission reaches once the worker has
# evaluated it. 'received' is the pre-eval state, so a submission that left
# 'received' has NOT been evaluated (empty level submissions are rejected by
# the journey, which now submits real findings).
TERMINAL_EVAL_STATES = {"matched_auto", "needs_review", "rejected_auto", "duplicate", "decided"}

# Full five-axis reviewer rubric (review.py RubricScores). Zero axes would pay
# zero-point review components, so the journey reviews with real scores to
# keep the AUD-002 ledger assertions meaningful.
REVIEW_RUBRIC = {
    "functionality": 1.0,
    "root_cause": 1.0,
    "code_quality": 0.8,
    "testing": 0.5,
    "evidence": 1.0,
}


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


def gt_manifest() -> dict:
    """The organizer ground-truth manifest, read at runtime exactly like
    backend/tests/flow_helpers.py does. Restricted material: the manifest is
    consumed server-side only and its explanations/answer content are never
    printed - journey output carries ids, codes and totals only."""
    return json.loads((REPO_ROOT / "organizer" / "gt-manifest.json").read_text(encoding="utf-8"))


def _bugs_for_level(level_no: int) -> list[dict]:
    return [b for b in gt_manifest()["bugs"] if b.get("level") == level_no]


def _primary_location(bug: dict) -> dict:
    locs = bug["locations"]
    return next((loc for loc in locs if loc.get("is_primary")), locs[0])


def _flag_report(bug: dict, single_location: bool) -> dict:
    """One participant-shaped flag report derived from a manifest bug (same
    recipe as flow_helpers.gt_bug_report). Level 1 flags carry exactly one
    location; Level 2 carries up to the 5-location cap."""
    aliases = ", ".join(keyword for keyword, _ in bug["aliases"])
    if single_location:
        loc = _primary_location(bug)
        locations = [{"file_path": loc["file_path"], "line_start": loc["line_start"], "line_end": loc["line_end"]}]
    else:
        locations = [
            {"file_path": loc["file_path"], "line_start": loc["line_start"], "line_end": loc["line_end"]}
            for loc in bug["locations"][:5]
        ]
    return {
        "title": bug["title"],
        "category": bug["category"],
        "description": f"{bug['explanation']} Matching concepts: {aliases}.",
        "evidence": f"Reproduced per the manifest entry for {bug['code']}.",
        "locations": locations,
    }


def _patch_for(pc: httpx.Client, bug: dict, level_no: int) -> bytes:
    """A REAL unified diff against the served challenge file at the bug's
    primary anchor: the file is fetched from the participant repo endpoint at
    runtime and patched with difflib. Content is uploaded, never printed."""
    loc = _primary_location(bug)
    served = pc.get(f"{BASE}/v1/repo/files/{loc['file_path']}", params={"level": level_no})
    served.raise_for_status()
    content = served.json()["content"]
    lines = content.splitlines(keepends=True)
    patched = list(lines)
    start = max(0, loc["line_start"] - 1)
    end = min(loc["line_end"], len(patched))
    if start >= end:
        raise AssertionError(f"anchor window outside served file for {bug['code']}")
    for i in range(start, end):
        patched[i] = patched[i].rstrip("\r\n") + "  // journey fix: patched flagged line\n"
    diff = "".join(
        difflib.unified_diff(lines, patched, fromfile=f"a/{loc['file_path']}", tofile=f"b/{loc['file_path']}")
    )
    if not diff.strip():
        raise AssertionError(f"empty patch generated for {bug['code']}")
    return diff.encode()


def open_level_window(level_no: int, minutes: int = 60) -> None:
    """Open a level's execution window (organizer-side CI setup).

    The admin control surface has no route that moves ``starts_at`` (control
    'start' stamps ``started_at``/``ends_at`` only), and the repo file read
    gate requires a STARTED round, so this helper applies the exact same
    server-side window update ``backend/tests/flow_helpers.open_level_window``
    uses against the dev database. Rehearsal tooling only; never used in
    participant-facing paths."""
    import os

    import psycopg

    port = os.environ.get("PGPORT", "5434")
    dsn = f"host=127.0.0.1 port={port} dbname=bughunt user=pgadmin"
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE app.stages SET status = 'active', starts_at = now() - interval '5 minutes', "
                "ends_at = now() + make_interval(mins => %s) WHERE kind = 'level' AND ordinal = %s",
                (minutes, level_no),
            )
        conn.commit()


results: list[tuple[str, bool, str]] = []
c: httpx.Client


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}: {name}" + (f" ({detail})" if detail and not ok else ""))


def login(client: httpx.Client, email: str, password: str) -> str:
    """Log in, retrying briefly while the per-IP login limiter is saturated."""
    deadline = time.time() + 60
    while True:
        r = client.post(f"{BASE}/v1/auth/login", json={"email": email, "password": password})
        if r.status_code != 429 or time.time() > deadline:
            r.raise_for_status()
            return r.json()["access_token"]
        time.sleep(3)


# --- condition-based waiting (register: drain must be condition-based) --------------


def wait_until(observe, satisfied, expected, what: str, timeout_s: float = 45.0):
    """Bounded condition-based wait over OBSERVABLE state.

    Polls ``observe()`` on a ~1s interval against a monotonic deadline. On
    timeout it FAILS the journey with the expected condition, the last
    observed state and the elapsed time - never a silent fixed sleep.
    """
    deadline = time.monotonic() + timeout_s
    started = time.monotonic()
    observation = observe()
    while not satisfied(observation):
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"timeout after {timeout_s:.0f}s waiting for {what}; "
                f"elapsed={time.monotonic() - started:.1f}s; "
                f"expected: {expected}; "
                f"observed: {json.dumps(observation, default=str)[:1500]}"
            )
        time.sleep(1.0)
        observation = observe()
    return observation


def live_ops(oc: httpx.Client, event_id: str) -> dict:
    """The admin control-room view: the organizer-observable state the wait
    conditions poll (submission counts, job queue, review backlog, stages)."""
    r = oc.get(f"{BASE}/v1/admin/events/{event_id}/live")
    r.raise_for_status()
    return r.json()


def drain_jobs(oc: httpx.Client, event_id: str, timeout_s: float = 60.0) -> None:
    """Condition-based worker drain: wait until the control-room job queue
    reports NO queued job on two consecutive polls, then FAIL when the queue
    still reports dead letters at drain completion (FINDING 7: a drained
    queue that produced dead letters is not a clean drain; the failure carries
    the same expected-vs-observed diagnostics as the other wait helpers).

    A claimed-but-running job is invisible to the queue age, so one drained
    poll is not proof; two consecutive drained polls (with the worker polling
    every 2s) mean the queue settled. Condition-based waits for specific
    outcomes (evaluation, review items, publication) live in their own
    helpers below and should be preferred at call sites that need them.
    """
    streak = {"drained": 0}

    def observe() -> dict:
        live = live_ops(oc, event_id)
        queue = live["job_queue"]
        return {
            "oldest_queued_age_s": queue["oldest_queued_age_s"],
            "dead_letters": queue["dead_letters"],
            "review_backlog": live["review_backlog"],
        }

    def satisfied(obs: dict) -> bool:
        streak["drained"] = streak["drained"] + 1 if obs["oldest_queued_age_s"] == 0 else 0
        return streak["drained"] >= 2

    observation = wait_until(
        observe,
        satisfied,
        "two consecutive polls with oldest_queued_age_s == 0 (no queued jobs)",
        "worker job queue drain",
        timeout_s,
    )
    if observation["dead_letters"] > 0:
        raise AssertionError(
            "worker job queue drained with dead letters; "
            "expected: dead_letters == 0 at drain completion; "
            f"observed: {json.dumps(observation, default=str)[:1500]}"
        )


def _admin_export_rows(oc: httpx.Client, event_id: str, kind: str) -> list[dict]:
    r = oc.get(f"{BASE}/v1/admin/events/{event_id}/export/{kind}")
    r.raise_for_status()
    reader = csv.reader(io.StringIO(r.json()["content"]))
    rows = list(reader)
    header = rows[0]
    return [dict(zip(header, row, strict=False)) for row in rows[1:]]


def wait_for_submissions_status(
    oc: httpx.Client, event_id: str, expected: dict[str, set[str]], timeout_s: float = 45.0
) -> None:
    """Wait until every watched submission reports one of its acceptable
    statuses in the organizer submissions export (observable evaluation)."""

    def observe() -> dict:
        by_id = {r["submission_id"]: r["status"] for r in _admin_export_rows(oc, event_id, "submissions")}
        return {sid: by_id.get(sid) for sid in expected}

    def satisfied(obs: dict) -> bool:
        return all(obs.get(sid) in states for sid, states in expected.items())

    wait_until(
        observe,
        satisfied,
        {sid: sorted(states) for sid, states in expected.items()},
        "submissions to reach a terminal evaluation state",
        timeout_s,
    )


def wait_for_review_items(rc: httpx.Client, submission_ids: list[str], timeout_s: float = 45.0) -> None:
    """Wait until the reviewer queue surfaces an open/claimed item for every
    watched submission (worker-side create_review_item landed)."""
    wanted = set(submission_ids)

    def observe() -> list[str]:
        items = rc.get(f"{BASE}/v1/review/queue").json()["items"]
        return sorted({i["submission_id"] for i in items} & wanted)

    wait_until(
        observe,
        lambda obs: set(obs) == wanted,
        f"one queue item per submission {sorted(wanted)}",
        "review items to appear in the reviewer queue",
        timeout_s,
    )


def wait_for_review_queue_clear(rc: httpx.Client, timeout_s: float = 45.0) -> None:
    def observe() -> list[str]:
        items = rc.get(f"{BASE}/v1/review/queue").json()["items"]
        return sorted(i["review_item_id"] for i in items)

    wait_until(observe, lambda obs: not obs, "no open/claimed review items", "review queue to clear", timeout_s)


def wait_for_stage_published(oc: httpx.Client, event_id: str, stage_id: str, timeout_s: float = 60.0) -> None:
    def observe() -> dict:
        live = live_ops(oc, event_id)
        stage = next((s for s in live["stages"] if s["id"] == stage_id), None)
        if stage is None:
            return {"stage": "missing"}
        return {"status": stage["status"], "published": stage["results_published_at"] is not None}

    wait_until(
        observe,
        lambda obs: obs.get("status") == "released" and obs.get("published") is True,
        "stage status 'released' with results_published_at set",
        "stage publication",
        timeout_s,
    )


def wait_for_results_visible(pc: httpx.Client, stage_id: str, timeout_s: float = 45.0) -> None:
    """Publication marker set AND public snapshot built: both participant
    reads must agree before the journey asserts totals."""

    def observe() -> dict:
        results = pc.get(f"{BASE}/v1/results/{stage_id}")
        board = pc.get(f"{BASE}/v1/leaderboard/{stage_id}")
        board_json = board.json() if board.status_code == 200 else {}
        return {
            "results_status": results.status_code,
            "released": results.json().get("released") if results.status_code == 200 else None,
            "board_visible": board_json.get("visible"),
            "board_rows": len((board_json.get("snapshot") or {}).get("rows") or []),
        }

    wait_until(
        observe,
        lambda obs: obs["released"] is True and obs["board_visible"] is True and obs["board_rows"] > 0,
        "results released AND public leaderboard snapshot with rows",
        "published results/leaderboard",
        timeout_s,
    )


def resolve_review_queue(rc: httpx.Client, oc: httpx.Client, event_id: str, max_rounds: int = 15) -> None:
    """Accept every open/claimed review item with the full rubric.

    Each round first waits for pending worker jobs (create_review_item lands
    asynchronously), then decides every queued item; the journey only moves
    on when the queue STAYS empty (condition-based)."""
    for _ in range(max_rounds):
        drain_jobs(oc, event_id, timeout_s=45.0)
        items = rc.get(f"{BASE}/v1/review/queue").json()["items"]
        if not items:
            break
        for item in items:
            if rc.post(f"{BASE}/v1/review/items/{item['review_item_id']}/claim").status_code != 200:
                continue
            decision = rc.post(
                f"{BASE}/v1/review/items/{item['review_item_id']}/decision",
                json={"decision": "accept_full", "rubric": REVIEW_RUBRIC, "notes": "e2e journey acceptance"},
            )
            if decision.status_code != 200:
                print(f"  decision {item['review_item_id']} -> {decision.status_code} {decision.text[:120]}")
    wait_for_review_queue_clear(rc)
    drain_jobs(oc, event_id)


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


def reviewer() -> httpx.Client:
    return httpx.Client(timeout=15, headers={"Authorization": f"Bearer {login(c, 'reviewer1@example.com', STAFF_PW)}"})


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
    oc.post(f"{BASE}/v1/auth/step-up", json={"password": STAFF_PW})
    lead = participant(TEAM1[0])
    status = level_catalog(lead).get(level_no, {}).get("status")
    for action, required in (("seal", "draft"), ("arm", "sealed"), ("start", "armed")):
        if status == "active":
            break
        if status != required:
            continue
        stage_id = level_catalog(lead)[level_no]["stage_id"]
        oc.post(
            f"{BASE}/v1/admin/stages/{stage_id}/control",
            json={"action": action, "reason": "e2e four-level rehearsal"},
        )
        status = level_catalog(lead).get(level_no, {}).get("status")
    return level_catalog(lead).get(level_no, {}).get("status") == "active"


def publish_stage(oc: httpx.Client, event_id: str, stage_id: str, label: str) -> None:
    """end -> evaluate -> (drain) -> release, then wait for the observable
    publication markers: stage published AND participant results/leaderboard."""
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/control", json={"action": "end", "reason": f"e2e {label} end"})
    check(f"{label}: stage ended", r.status_code == 200, r.text[:150])
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/release", json={"action": "evaluate", "reason": f"e2e {label}"})
    check(f"{label}: stage evaluating", r.status_code == 200, r.text[:150])
    drain_jobs(oc, event_id)
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": f"e2e {label}"})
    check(f"{label}: stage released", r.status_code == 200, r.text[:200])
    wait_for_stage_published(oc, event_id, stage_id)
    wait_for_results_visible(participant(TEAM1[0]), stage_id)


def four_level_journey(oc: httpx.Client, event_id: str, challenge_id: str | None) -> None:
    """Audit Bug 7 + reopened AUD-002: repo lock, level gates, REAL findings,
    real patched artifacts, per-ticket test results, accepted reviews, and
    non-zero ledger totals reconciled with results + leaderboard.

    Each step logs in fresh via the cached participant() helper: the platform
    caps live sessions per user, so a long-lived client would be evicted by
    its own later logins.
    """
    print("== four-level journey ==")
    oc.post(f"{BASE}/v1/auth/step-up", json={"password": STAFF_PW})

    lead = participant(TEAM1[0])
    rev = reviewer()
    catalog = level_catalog(lead)
    check("four-level: catalog has four levels", len(catalog) == 4, str(sorted(catalog)))
    l1_stage = catalog[1]["stage_id"]
    l3_stage = catalog[3]["stage_id"]
    l4_stage = catalog[4]["stage_id"]

    # --- repo lock -----------------------------------------------------------
    r = participant(TEAM1[1]).post(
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

    # The team's frozen challenge version drives the per-ticket test-results
    # path later (record_test_results validates submission vs challenge). The
    # participant assignments read only resolves while the assignments-bearing
    # stage is the active one, so main() resolves it early and hands it over.
    check("four-level: challenge id resolved for the test-results path", bool(challenge_id), str(challenge_id))
    fid = challenge_id

    level1_bugs = _bugs_for_level(1)
    level2_bugs = _bugs_for_level(2)
    ticket_bugs = [b for b in gt_manifest()["bugs"] if b.get("ticket")]
    check(
        "four-level: manifest carries L1/L2 award units and repair tickets",
        bool(level1_bugs) and bool(level2_bugs) and bool(ticket_bugs),
        f"L1={len(level1_bugs)} L2={len(level2_bugs)} tickets={len(ticket_bugs)}",
    )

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

    # --- level 1 submissions: REAL non-empty findings (whole event) ----------
    l1_ids: dict[str, str] = {}
    for idx, email in enumerate(TEAM1 + TEAM2):
        pc = participant(email)
        enter_workspace(pc, 1).raise_for_status()
        report = _flag_report(level1_bugs[idx % len(level1_bugs)], single_location=True)
        r = pc.post(
            f"{BASE}/v1/levels/1/submit",
            json={"flags": [report]},
            headers={"Idempotency-Key": f"e2e-l1-{email}"},
        )
        check(f"four-level: level 1 real finding submit ({email})", r.status_code == 202, r.text[:150])
        if r.status_code == 202:
            l1_ids[email] = r.json()["submission_id"]
    wait_for_submissions_status(oc, event_id, dict.fromkeys(l1_ids.values(), TERMINAL_EVAL_STATES))
    check("four-level: level 1 findings evaluated (terminal states)", True)

    # --- level 2 gate + real findings (team 1) ------------------------------
    check("four-level: level 2 active", ensure_level_active(oc, 2), str(level_catalog(participant(TEAM1[0])).get(2)))
    gate2 = participant(TEAM1[0]).get(f"{BASE}/v1/levels/2/gate").json()
    check("four-level: level 2 gate open after team finished L1", gate2.get("allowed") is True, str(gate2)[:200])
    l2_ids: dict[str, str] = {}
    for idx, email in enumerate(TEAM1):
        pc = participant(email)
        enter_workspace(pc, 2).raise_for_status()
        report = _flag_report(level2_bugs[idx % len(level2_bugs)], single_location=False)
        r = pc.post(
            f"{BASE}/v1/levels/2/submit",
            json={"flags": [report]},
            headers={"Idempotency-Key": f"e2e-l2-{email}"},
        )
        check(f"four-level: level 2 real finding submit ({email})", r.status_code == 202, r.text[:150])
        if r.status_code == 202:
            l2_ids[email] = r.json()["submission_id"]
    wait_for_submissions_status(oc, event_id, dict.fromkeys(l2_ids.values(), TERMINAL_EVAL_STATES))
    check("four-level: level 2 findings evaluated (terminal states)", True)

    # --- level 3: REAL patched artifact + submission ------------------------
    check("four-level: level 3 active", ensure_level_active(oc, 3), str(level_catalog(participant(TEAM1[0])).get(3)))
    open_level_window(3)  # the repo file read gate needs a started round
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
    l3_ids: dict[str, str] = {}
    for idx, email in enumerate(TEAM1):
        pc = participant(email)
        enter_workspace(pc, 3).raise_for_status()
        patch = _patch_for(pc, ticket_bugs[idx % len(ticket_bugs)], 3)
        up = pc.post(
            f"{BASE}/v1/uploads",
            params={"level": 3},
            files={"file": (f"fix-{idx}.patch", patch)},
        )
        check(f"four-level: level 3 patched artifact staged ({email})", up.status_code == 200, up.text[:150])
        r = pc.post(
            f"{BASE}/v1/levels/3/submit",
            json={"artifact_id": up.json().get("artifact_id"), "flags": []},
            headers={"Idempotency-Key": f"e2e-l3-{email}"},
        )
        check(f"four-level: level 3 artifact submit ({email})", r.status_code == 202, r.text[:150])
        if r.status_code == 202:
            l3_ids[email] = r.json()["submission_id"]
    wait_for_review_items(rev, list(l3_ids.values()))

    # --- level 4: REAL patched artifact + submission ------------------------
    check("four-level: level 4 active", ensure_level_active(oc, 4), str(level_catalog(participant(TEAM1[0])).get(4)))
    open_level_window(4)  # the repo file read gate needs a started round
    l4_ids: dict[str, str] = {}
    for idx, email in enumerate(TEAM1):
        pc = participant(email)
        enter_workspace(pc, 4).raise_for_status()
        patch = _patch_for(pc, ticket_bugs[(idx + 2) % len(ticket_bugs)], 4)
        up = pc.post(
            f"{BASE}/v1/uploads",
            params={"level": 4},
            files={"file": (f"verify-{idx}.patch", patch)},
        )
        check(f"four-level: level 4 patched artifact staged ({email})", up.status_code == 200, up.text[:150])
        r = pc.post(
            f"{BASE}/v1/levels/4/submit",
            json={"artifact_id": up.json().get("artifact_id"), "flags": []},
            headers={"Idempotency-Key": f"e2e-l4-{email}"},
        )
        check(f"four-level: level 4 artifact submit ({email})", r.status_code == 202, r.text[:150])
        if r.status_code == 202:
            l4_ids[email] = r.json()["submission_id"]
    wait_for_review_items(rev, list(l4_ids.values()))

    pointer = participant(TEAM1[0]).get(f"{BASE}/v1/levels").json().get("pointer")
    check("four-level: lead pointer reached level 4", (pointer or {}).get("level_no") == 4, str(pointer))

    # --- per-ticket functional-test results (AUD-002 artifact path) ---------
    oc.post(f"{BASE}/v1/auth/step-up", json={"password": STAFF_PW})
    stage_cfg = {s["id"]: (s.get("config") or {}) for s in live_ops(oc, event_id)["stages"]}
    l3_tickets = list(stage_cfg.get(l3_stage, {}).get("repair_tickets") or [])
    l4_tickets = list(stage_cfg.get(l4_stage, {}).get("repair_tickets") or [])
    check(
        "four-level: stage configs carry repair-ticket plans",
        bool(l3_tickets) and bool(l4_tickets),
        f"L3={len(l3_tickets)} L4={len(l4_tickets)}",
    )

    def record_ticket_results(submission_id: str, plan: list[dict], label: str) -> None:
        r = oc.post(
            f"{BASE}/v1/admin/challenges/{fid}/ground-truth/test-results",
            json={"submission_id": submission_id, "tickets": plan},
        )
        check(
            f"four-level: {label} per-ticket results recorded ({submission_id[:8]})", r.status_code == 200, r.text[:150]
        )

    # L3: every ticket passes (fractions alternate 2/2 and 1/1).
    l3_plan = [
        {"ticket": t, "tests_passed": 2 if i % 2 == 0 else 1, "tests_total": 2} for i, t in enumerate(l3_tickets)
    ]
    for sid in l3_ids.values():
        record_ticket_results(sid, l3_plan, "L3")
    # L4 DISCRIMINATING: first ticket 2/2, second ticket 0/1, rest 2/2. The
    # 0/1 ticket must pay NO functional_test row (never a zero-point award).
    l4_plan = [
        {"ticket": t, "tests_passed": (0 if i == 1 else 2), "tests_total": (1 if i == 1 else 2)}
        for i, t in enumerate(l4_tickets)
    ]
    for sid in l4_ids.values():
        record_ticket_results(sid, l4_plan, "L4")
    drain_jobs(oc, event_id)

    # --- review the queue with the full rubric ------------------------------
    resolve_review_queue(rev, oc, event_id)

    # --- publication of level 1 ---------------------------------------------
    publish_stage(oc, event_id, l1_stage, "four-level L1")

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

    # --- AUD-002: publish L3 + L4, then reconcile ledger/results/leaderboard
    publish_stage(oc, event_id, l3_stage, "four-level L3")
    publish_stage(oc, event_id, l4_stage, "four-level L4")

    team_id = participant(TEAM1[0]).get(f"{BASE}/v1/me").json()["team"]["id"]

    def stage_rows(stage_id: str) -> list[dict]:
        return [r for r in _admin_export_rows(oc, event_id, "ledger") if r["stage_id"] == stage_id]

    def stage_net(rows: list[dict]) -> float:
        return round(sum(float(r["points"]) for r in rows), 2)

    def check_stage_scoring(label: str, stage_id: str, tickets: list[str], expect_functional: int) -> None:
        rows = stage_rows(stage_id)
        net = stage_net(rows)
        check(f"AUD-002: {label} ledger net is non-zero", net > 0, f"net={net}")
        functional = [r for r in rows if r["component"] == "functional_test"]
        check(
            f"AUD-002: {label} pays functional_test for exactly the scored tickets",
            len(functional) == expect_functional,
            f"rows={len(functional)} expected={expect_functional}",
        )
        review = [r for r in rows if r["component"] == "code_review"]
        check(
            f"AUD-002: {label} pays code_review for every accepted ticket unit",
            len(review) == len(tickets),
            f"rows={len(review)} tickets={len(tickets)}",
        )
        results = participant(TEAM1[0]).get(f"{BASE}/v1/results/{stage_id}").json()
        check(
            f"AUD-002: {label} results total reconciles with the ledger",
            results.get("released") is True and abs(float(results.get("total") or 0) - net) < 0.005,
            f"results={results.get('total')} ledger={net}",
        )
        board = participant(TEAM1[0]).get(f"{BASE}/v1/leaderboard/{stage_id}").json()
        team_rows = [r for r in (board.get("snapshot") or {}).get("rows", []) if r["team_id"] == team_id]
        check(
            f"AUD-002: {label} leaderboard snapshot reconciles with the ledger",
            bool(team_rows) and abs(float(team_rows[0]["score"]) - net) < 0.005,
            f"board={team_rows[0]['score'] if team_rows else None} ledger={net}",
        )

    # L3: all tickets recorded with passing fractions -> one functional row
    # per repair ticket.
    check_stage_scoring("level 3", l3_stage, l3_tickets, len(l3_tickets))
    # L4: one ticket 2/2, one ticket 0/1 -> the 0/1 ticket pays NO
    # functional_test row; the accepted review still pays code_review for
    # every claimed unit.
    check_stage_scoring("level 4", l4_stage, l4_tickets, len(l4_tickets) - 1)

    # Event-wide agreement: the organizer results export (per-team totals)
    # must equal the ledger export summed per team.
    results_rows = _admin_export_rows(oc, event_id, "results")
    ledger_by_team: dict[str, float] = {}
    for r in _admin_export_rows(oc, event_id, "ledger"):
        ledger_by_team[r["team_id"]] = ledger_by_team.get(r["team_id"], 0.0) + float(r["points"])
    for row in results_rows:
        expected = round(ledger_by_team.get(row["team_id"], 0.0), 2)
        check(
            "AUD-002: organizer results export agrees with the ledger",
            abs(float(row["score"]) - expected) < 0.005,
            f"team={row['team_name']} export={row['score']} ledger={expected}",
        )


def main() -> int:
    global BASE, c
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    BASE = args.base

    c = httpx.Client(timeout=15)
    print("== journey start ==")

    # --- 0. health -----------------------------------------------------------
    h = c.get(f"{BASE}/health").json()
    check("health: app db up", h.get("database_app") == "up", str(h))
    check("health: gt owned by evaluator", h.get("database_gt") == "owned-by-evaluator", str(h))

    # --- 1. organizer: stage lifecycle ---------------------------------------
    org_token = login(c, "organizer@example.com", STAFF_PW)
    oc = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {org_token}"})
    # REM-003/005: lifecycle routes are step-up gated and require an audited reason.
    r = oc.post(f"{BASE}/v1/auth/step-up", json={"password": STAFF_PW})
    r.raise_for_status()
    events = oc.get(f"{BASE}/v1/admin/events").json()["events"]
    event_id = events[0]["id"]
    # event lifecycle: configured -> ready (readiness gate) -> live
    r = oc.post(
        f"{BASE}/v1/admin/events/{event_id}/status", json={"status": "ready", "reason": "e2e rehearsal: event to ready"}
    )
    check("event configured -> ready", r.status_code == 200, r.text[:200])
    for item in oc.get(f"{BASE}/v1/admin/events/{event_id}/readiness").json()["items"]:
        oc.post(
            f"{BASE}/v1/admin/events/{event_id}/readiness/{item['key']}",
            json={"state": "checked", "reason": "e2e rehearsal: readiness checked"},
        )
    r = oc.post(
        f"{BASE}/v1/admin/events/{event_id}/status", json={"status": "live", "reason": "e2e rehearsal: event live"}
    )
    check("readiness gate blocks/permits live transition", r.status_code == 200, r.text[:200])
    # stage id from a staff state read (staff see configured+ stages too)
    stages = oc.get(f"{BASE}/v1/admin/events/{event_id}/live").json()["stages"]
    stage_id = stages[0]["id"]
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/control", json={"action": "seal", "reason": "e2e rehearsal"})
    check("organizer seals the stage", r.status_code == 200, r.text[:200])
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/control", json={"action": "arm", "reason": "e2e rehearsal"})
    check("organizer arms the stage", r.status_code == 200, r.text[:200])
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/control", json={"action": "start", "reason": "e2e rehearsal"})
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
    drain_jobs(oc, event_id)
    subs = pc.get(f"{BASE}/v1/submissions").json()["submissions"]
    mine = [s for s in subs if s["id"] == receipt1["submission_id"]]
    # INT-01: participants see only "received" until results are released
    check(
        "feedback hidden before release (participant sees received only)",
        bool(mine) and mine[0]["status"] == "received",
        str(mine)[:250],
    )

    # --- 6. reviewer flow ------------------------------------------------------
    rev_token = login(c, "reviewer1@example.com", STAFF_PW)
    rc = httpx.Client(timeout=15, headers={"Authorization": f"Bearer {rev_token}"})
    # Both reports can produce review work. Release must not proceed while
    # either submission has an unresolved review item. receipt1 always opens
    # one (auto-accept confirm or human review); receipt5 only when it does
    # not fully auto-accept, so the wait targets receipt1 and the decision
    # pass below handles whatever of the two exists.
    expected_review_submissions = {receipt1["submission_id"], receipt5["submission_id"]}
    wait_for_review_items(rc, [receipt1["submission_id"]])
    check("evaluation pipeline created review work", True)
    decisions = []
    for item in rc.get(f"{BASE}/v1/review/queue").json()["items"]:
        if item["submission_id"] not in expected_review_submissions:
            continue
        claimed = rc.post(f"{BASE}/v1/review/items/{item['review_item_id']}/claim")
        if claimed.status_code == 404:
            continue  # another queue refresh removed a stale item
        if claimed.status_code != 200:
            decisions.append((item["review_item_id"], claimed.status_code, claimed.text[:160]))
            continue
        response = rc.post(
            f"{BASE}/v1/review/items/{item['review_item_id']}/decision",
            json={
                "decision": "accept_full",
                "rubric": REVIEW_RUBRIC,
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
    r = oc.post(f"{BASE}/v1/auth/step-up", json={"password": STAFF_PW})
    check("organizer step-up ok", r.status_code == 200, r.text[:150])
    r = oc.post(
        f"{BASE}/v1/admin/challenges/{fid}/ground-truth/test-results",
        json={"submission_id": receipt1["submission_id"], "tests_passed": 1, "tests_total": 1},
    )
    check("functional test results recorded", r.status_code == 200, r.text[:200])
    drain_jobs(oc, event_id)

    # --- 8. CTF flags -----------------------------------------------------------
    flag_wrong = {"kind": "ctf_flag", "flag_code": "FLAG{not_a_flag}", "title": "flag attempt"}
    r = pc.post(f"{BASE}/v1/submissions", json=flag_wrong, headers={"Idempotency-Key": str(uuid.uuid4())})
    check("wrong flag accepted as submission", r.status_code == 202, r.text[:150])
    # REM-058: CTF flag submissions share the per-file report cooldown, so the
    # correct flag retries until the cooldown window passes (bounded wait).
    flag_ok = {"kind": "ctf_flag", "flag_code": flag1_plaintext(), "title": "admin gate bypass flag"}
    deadline = time.time() + 45
    while True:
        r = pc.post(f"{BASE}/v1/submissions", json=flag_ok, headers={"Idempotency-Key": str(uuid.uuid4())})
        if r.status_code == 202 or time.time() > deadline:
            break
        time.sleep(5)
    check("correct flag submitted", r.status_code == 202, r.text[:150])
    flag_receipt = r.json()
    drain_jobs(oc, event_id)
    # flag verification is hidden until release (INT-01); verified bonus is
    # asserted in the results breakdown after release (see ctf_bonus check)
    subs = pc.get(f"{BASE}/v1/submissions").json()["submissions"]
    flag_sub = next((s for s in subs if s["id"] == flag_receipt["submission_id"]), {})
    check(
        "flag status hidden from participant before release", flag_sub.get("status") == "received", str(flag_sub)[:150]
    )

    # --- 9. release results ------------------------------------------------------
    # REM-006: the release readiness gate blocks while review items are open,
    # so clear the remaining queue first (condition-based queue resolution).
    resolve_review_queue(rc, oc, event_id)
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/control", json={"action": "end", "reason": "e2e rehearsal end"})
    check("stage ended", r.status_code == 200, r.text[:150])
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/release", json={"action": "evaluate", "reason": "e2e"})
    check("stage evaluating", r.status_code == 200, r.text[:150])
    drain_jobs(oc, event_id)
    r = oc.post(f"{BASE}/v1/admin/stages/{stage_id}/release", json={"action": "release", "reason": "e2e"})
    check("results released", r.status_code == 200, r.text[:150])
    wait_for_stage_published(oc, event_id, stage_id)
    wait_for_results_visible(pc, stage_id)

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
    av = oc.get(f"{BASE}/v1/admin/audit/verify").json()
    check("audit hash chain intact", av.get("intact") is True, str(av)[:200])

    # exports
    ex = oc.get(f"{BASE}/v1/admin/events/{event_id}/export/results")
    check("results CSV export", ex.status_code == 200 and "team" in ex.text.lower()[:200], ex.text[:120])

    # dispute
    r = pc.post(
        f"{BASE}/v1/submissions/{receipt5['submission_id']}/dispute",
        json={"statement": "This duplicate of the delete-bug report was scored as needs_review; please confirm."},
    )
    check("dispute filed", r.status_code == 201, r.text[:200])
    disputes = oc.get(f"{BASE}/v1/admin/disputes").json()["disputes"]
    check("organizer sees dispute", len(disputes) >= 1)
    d = disputes[0]
    r = oc.post(
        f"{BASE}/v1/admin/disputes/{d['id']}/resolve",
        json={
            "outcome": "rejected",
            "resolution": "Report overlaps the already-awarded unit; original decision stands.",
        },
    )
    check("dispute resolved", r.status_code == 200, r.text[:200])

    # --- 10. four-level stack journey (audit Bug 7 + AUD-002) ------------------
    four_level_journey(oc, event_id, fid)

    print("== journey summary ==")
    failed = [n for n, ok, _ in results if not ok]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", failed)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
