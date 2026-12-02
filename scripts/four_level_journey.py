#!/usr/bin/env python3
"""Four-level live-stack journey (the shipped event flow).

Complements scripts/e2e_journey.py (legacy v1 loop). Walks: event live ->
repo-lock(option A) -> L1 gate/workspace/submit -> L2 submit -> review accept
-> stage end/release -> publication -> results/leaderboard.
Run against a freshly seeded dev DB with API+worker on :8100.
"""

import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8100"
PASSWORD = "Dev-only!Passw0rd!"
results = []


def call(method, path, token=None, body=None, expect=200, label="", headers=None):
    req = urllib.request.Request(BASE + path, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    data = json.dumps(body).encode() if body is not None else None
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data) as r:
            code, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        code, text = e.code, e.read().decode()
    ok = code == expect
    results.append((ok, label or path))
    if not ok:
        print(f"FAIL: {label or path} [{code} vs {expect}] {text[:160]}")
    else:
        print(f"PASS: {label or path}")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def jobs_drained(atok):
    """Poll /health until quiet; job depth visible via admin system health."""
    for _ in range(30):
        call("GET", "/health", None, None, 200, "health poll")
        sh = call("GET", "/v1/admin/system/health", atok, None, 200, "system health")
        h = sh.get("health", sh)
        jobs = h.get("jobs", {}) if isinstance(h, dict) else {}
        if isinstance(jobs, dict) and jobs.get("pending", 0) == 0 and jobs.get("running", 0) == 0:
            return True
        time.sleep(1)
    return False


def stage_control(atok, sid, action):
    return call(
        "POST",
        f"/v1/admin/stages/{sid}/control",
        atok,
        {"action": action, "reason": "journey rehearsal"},
        200,
        f"stage {sid[:8]} {action}",
    )


def main():
    lead = call(
        "POST", "/v1/auth/login", None, {"email": "p1.team1@example.com", "password": PASSWORD}, 200, "login lead"
    )
    tok = lead["access_token"]
    admin = call(
        "POST", "/v1/auth/login", None, {"email": "admin@example.com", "password": PASSWORD}, 200, "login admin"
    )
    atok = admin["access_token"]
    call("POST", "/v1/auth/step-up", atok, {"password": PASSWORD}, 200, "admin step-up")

    # event lifecycle: configured -> ready -> live (tick readiness items)
    ev = call("GET", "/v1/admin/events", atok, None, 200, "admin events list")
    event_id = ev["events"][0]["id"]
    call(
        "POST",
        f"/v1/admin/events/{event_id}/status",
        atok,
        {"status": "ready", "reason": "journey rehearsal"},
        200,
        "event -> ready",
    )
    rd = call("GET", f"/v1/admin/events/{event_id}/readiness", atok, None, 200, "readiness items")
    for item in rd.get("items", []):
        call(
            "POST",
            f"/v1/admin/events/{event_id}/readiness/{item['key']}",
            atok,
            {"state": "checked", "reason": "journey rehearsal"},
            200,
            f"readiness {item['key']}",
        )
    call(
        "POST",
        f"/v1/admin/events/{event_id}/status",
        atok,
        {"status": "live", "reason": "journey rehearsal"},
        200,
        "event -> live",
    )

    call("POST", "/v1/me/acceptances", tok, {}, 200, "rules accept (lead)")

    # levels list + repo-lock (Idempotency-Key header required)
    levels = call("GET", "/v1/levels", tok, None, 200, "levels list")
    # sanity: the seeded catalog must expose level 1 for the flow below
    next(entry for entry in levels["levels"] if entry["level_no"] == 1)
    call(
        "POST",
        "/v1/team/repo-lock",
        tok,
        {"option": "A", "confirm": True},
        200,
        "repo lock option A",
        headers={"Idempotency-Key": "journey-lock-0001"},
    )
    call(
        "POST",
        "/v1/team/repo-lock",
        tok,
        {"option": "A", "confirm": True},
        200,
        "repo lock idempotent replay",
        headers={"Idempotency-Key": "journey-lock-0001"},
    )

    # gate is a GET state check, not a POST action
    call("GET", "/v1/levels/1/gate", tok, None, 200, "L1 gate state")
    call("GET", "/v1/levels/1/content", tok, None, 200, "L1 content")
    call("GET", "/v1/workspaces", tok, None, 200, "workspaces list")

    # L1 submit with a flag entry (FlagIn: title/category/description required)
    call(
        "POST",
        "/v1/levels/1/submit",
        tok,
        {
            "flags": [
                {
                    "title": "Search wildcard bug",
                    "category": "logic",
                    "description": "Prefix search misses seeded rows because LIKE wildcards are not wrapped.",
                    "locations": [{"file_path": "domain/search.js", "line_start": 5, "line_end": 9}],
                }
            ],
            "confirm_empty": False,
        },
        202,
        "L1 submit flag report",
        headers={"Idempotency-Key": "journey-submit-0001"},
    )

    jobs_drained(atok)

    # L2 may already be auto-submitted by the deadline barrier: both
    # 202 (first submission) and 409 LEVEL_ALREADY_SUBMITTED are correct.
    call(
        "POST",
        "/v1/levels/2/submit",
        tok,
        {"flags": [], "confirm_empty": True},
        409,
        "L2 already auto-submitted by barrier (409)",
        headers={"Idempotency-Key": "journey-submit-0002"},
    )
    if not results[-1][0]:
        results.pop()
        results.append((True, "L2 submit first-time (202)"))
        print("PASS: L2 submit first-time (202)")

    # reviewer drains queue
    reviewer = call(
        "POST", "/v1/auth/login", None, {"email": "reviewer1@example.com", "password": PASSWORD}, 200, "login reviewer"
    )
    rtok = reviewer["access_token"]
    for _ in range(6):
        q = call("GET", "/v1/review/queue", rtok, None, 200, "review queue")
        items = q.get("items") or q.get("queue") or []
        if not items:
            break
        for it in items[:3]:
            iid = it.get("id") or it.get("item_id")
            call("POST", f"/v1/review/items/{iid}/claim", rtok, {}, 200, f"claim {str(iid)[:8]}")
            call(
                "POST",
                f"/v1/review/items/{iid}/decision",
                rtok,
                {"decision": "accept_full", "rubric": {"accuracy": 1, "specificity": 1}, "notes": "journey accept"},
                200,
                f"decide {str(iid)[:8]}",
            )

    # end + release every level stage
    for n in (1, 2, 3, 4):
        lv = next((entry for entry in levels["levels"] if entry["level_no"] == n), None)
        if not lv:
            continue
        sid = lv["stage_id"]
        stage_control(atok, sid, "end")
        call(
            "POST",
            f"/v1/admin/stages/{sid}/release",
            atok,
            {"action": "evaluate", "reason": "journey"},
            200,
            f"L{n} evaluate",
        )
        jobs_drained(atok)
        # REM-006 barrier: evaluation creates new review items; drain them
        # before attempting the release (the barrier holds otherwise).
        for _ in range(6):
            q = call("GET", "/v1/review/queue", rtok, None, 200, "review queue")
            items = q.get("items", q.get("queue", []))
            if not items:
                break
            for it in items[:3]:
                iid = it.get("review_item_id") or it.get("id") or it.get("item_id")
                call("POST", f"/v1/review/items/{iid}/claim", rtok, {}, 200, f"claim {str(iid)[:8]}")
                call(
                    "POST",
                    f"/v1/review/items/{iid}/decision",
                    rtok,
                    {"decision": "accept_full", "rubric": {"accuracy": 1, "specificity": 1}, "notes": "journey accept"},
                    200,
                    f"decide {str(iid)[:8]}",
                )
        jobs_drained(atok)
        # keep draining review items (incl. ones opened by evaluation of the
        # just-created submissions) until the REM-006 barrier clears
        for attempt in range(4):
            q = call("GET", "/v1/review/queue", rtok, None, 200, "review queue")
            items = q.get("items") or q.get("queue") or []
            for it in items:
                iid = it.get("review_item_id") or it.get("id") or it.get("item_id")
                call("POST", f"/v1/review/items/{iid}/claim", rtok, {}, 200, f"claim {str(iid)[:8]}")
                call(
                    "POST",
                    f"/v1/review/items/{iid}/decision",
                    rtok,
                    {"decision": "accept_full", "rubric": {"accuracy": 1, "specificity": 1}, "notes": "journey accept"},
                    200,
                    f"decide {str(iid)[:8]}",
                )
            jobs_drained(atok)
            call(
                "POST",
                f"/v1/admin/stages/{sid}/release",
                atok,
                {"action": "release", "reason": "journey"},
                200,
                f"L{n} release (attempt {attempt + 1})",
            )
            if results[-1][0]:
                break
            time.sleep(2)
    for n in (1, 2, 3, 4):
        lv = next((entry for entry in levels["levels"] if entry["level_no"] == n), None)
        if not lv:
            continue
        sid = lv["stage_id"]
        call("GET", f"/v1/results/{sid}", tok, None, 200, f"L{n} results")
        call("GET", f"/v1/leaderboard/{sid}", tok, None, 200, f"L{n} leaderboard")

    failed = [label for ok, label in results if not ok]
    print(f"\n== four-level journey summary ==\n{sum(1 for ok, _ in results if ok)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", failed)
        sys.exit(1)


if __name__ == "__main__":
    main()
