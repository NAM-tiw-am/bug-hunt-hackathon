#!/usr/bin/env python3
"""Four-level live-stack journey (the shipped event flow).

Complements scripts/e2e_journey.py (legacy v1 loop). Walks: event live ->
repo-lock (both teams) -> L1 whole-event empty submits (plus the lead's flag
report) -> L2 workspace-entry/submit for Team Lambda (the workspace entry
unlocks the level the L1 fence locked; the team gate needs every teammate) ->
review accept -> L3 per-ticket repair artifacts with organizer-recorded
functional test results and reviewer accepts (teammates submit minimal
.patch artifacts so the L4 team gate opens) -> L4 same per-ticket depth ->
stage end/release -> publication -> results/leaderboard/team-score
assertions.
Run against a freshly seeded dev DB with the stack on :8100.

REM-002 split stack: --staff-base selects the origin for organizer/admin and
reviewer steps (logins, step-up, /v1/admin/*, /v1/review/*), exactly like
scripts/e2e_journey.py. Participant steps stay on --base. Omitting
--staff-base keeps everything on --base (single-origin gateway shape).

L3/L4 scoring depth (the AUD-002 wave-1 residual): the L3/L4 phase no longer
submits generic patches. It builds the draft from the FROZEN repair set
(backend/seed.py REPAIR_SET_TICKETS, cross-checked against
organizer/gt-manifest.json ticket locations), submits the computed per-ticket
diff, records REAL per-ticket functional-test outcomes through the organizer
test-results endpoint (POST /v1/admin/challenges/{challenge_id}/ground-truth/
test-results, per-ticket payload), has a reviewer accept the artifact through
the claim/decision flow, and asserts NON-ZERO ledger totals for the team at
L3/L4 after publication (GET /v1/team/score per-level components).

Cannot be executed against a stub: this script runs against the live stack
(API + worker + seeded DB); CI/lead verification is the live gate.
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8100"
# Staff/admin origin for organizer/admin + reviewer steps; set from
# --staff-base (defaults to --base: the single-origin gateway shape).
STAFF_BASE = "http://127.0.0.1:8100"
PASSWORD = "Dev-only!Passw0rd!"
results = []

# Staff route families live on their own origin under the REM-002 split; call()
# routes these prefixes to STAFF_BASE automatically (logins and step-ups pass
# base=STAFF_BASE explicitly because /v1/auth/* exists on BOTH origins).
STAFF_PATH_PREFIXES = ("/v1/admin", "/v1/review")

# The frozen repair set the seed freezes into the L3/L4 stage config
# (backend/seed.py REPAIR_SET_TICKETS). Ticket ids in the per-ticket
# test-results payload are validated against exactly this vocabulary
# (app.award_units.validate_ticket_ids); L4 award units carry an L4- prefix
# but the payload vocabulary stays the plain ticket id.
REPAIR_SET_TICKETS = (
    "P1-01",
    "P1-04",
    "P1-06",
    "P1-08",
    "P1-12",
    "P2-01",
    "P2-02",
    "P2-04",
    "P2-07",
    "P2-09",
)

# One ticket records a zero-pass outcome so the journey exercises the
# "passed=0 pays nothing" path of the per-ticket functional component while
# the other nine keep the ledger non-zero.
ZERO_PASS_TICKET = "P2-09"

# Reviewer rubric for L3/L4 artifacts (RubricScores axes): code_review and
# evidence_report are the axes the artifact accept path scores (functionality
# and testing are recorded but not scored in v1).
ARTIFACT_RUBRIC = {
    "functionality": 1,
    "root_cause": 1,
    "code_quality": 1,
    "testing": 1,
    "evidence": 1,
}

# The seeded roster (backend/seed.py): the lead's team completes every level
# the team gates need, Team Vector only completes level 1 (its later levels
# are resolved by the deadline barrier after each stage ends, which is the
# same pattern the embedded journey in scripts/e2e_journey.py relies on for
# an unblocked publication).
TEAM1 = (
    "p1.team1@example.com",
    "p2.team1@example.com",
    "p3.team1@example.com",
    "p4.team1@example.com",
)
TEAM2 = (
    "p1.team2@example.com",
    "p2.team2@example.com",
    "p3.team2@example.com",
    "p4.team2@example.com",
    "p5.team2@example.com",
)

# Minimal valid .patch artifact for teammate submissions (the artifact gate
# only enforces the extension; the review accept path scores the rubric).
TEAMMATE_PATCH = b"--- a/app.js\n+++ b/app.js\n@@ -1 +1 @@\n-old\n+new\n"

# Per-email bearer tokens; see login_participant (one live session per
# account, re-auth never needed mid-journey).
_session_tokens: dict[str, str] = {}


def call(method, path, token=None, body=None, expect=200, label="", headers=None, record=True, base=None):
    origin = base or (STAFF_BASE if STAFF_BASE != BASE and path.startswith(STAFF_PATH_PREFIXES) else BASE)
    req = urllib.request.Request(origin + path, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    data = json.dumps(body).encode() if body is not None else None
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        # timeout=30 (PDF-MIN-32): a hung backend must surface as a
        # URLError/socket timeout instead of wedging CI to its 20-minute kill.
        with urllib.request.urlopen(req, data=data, timeout=30) as r:
            code, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        code, text = e.code, e.read().decode()
    ok = code == expect
    if record:
        results.append((ok, label or path))
        if not ok:
            print(f"FAIL: {label or path} [{code} vs {expect}] {text[:160]}")
        else:
            print(f"PASS: {label or path}")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def check(ok, label, detail=""):
    """Record one boolean journey check (same tail format as call())."""
    results.append((bool(ok), label))
    if ok:
        print(f"PASS: {label}")
    else:
        print(f"FAIL: {label}{f' {detail}' if detail else ''}")
    return bool(ok)


def _is_barrier_conflict(resp) -> bool:
    """True only for the deadline-barrier conflict the fallback branch exists for.

    Review fix (round 3, m9): the barrier fallbacks below used to replace ANY
    failed call with a PASS line ("already auto-submitted by barrier"), so a
    500/403 was indistinguishable from the expected barrier 409. The branch
    is taken ONLY when the response body is the LEVEL_ALREADY_SUBMITTED
    conflict (HTTP 409) that the barrier actually produces; every other
    failure stays a FAIL with its status printed by call().
    """
    err = (resp or {}).get("error") or {}
    return err.get("code") == "LEVEL_ALREADY_SUBMITTED"


def raw_request(method, path, token=None, body=None, content_type=None, headers=None, base=None):
    """One HTTP round trip returning (status, text) without recording.

    Companion to call() for the non-JSON multipart artifact upload, whose
    success/failure is recorded by the caller via check(). ``base`` selects
    the origin; by default the SAME split-aware routing as call() applies
    (staff path prefixes go to STAFF_BASE when the bases differ, else BASE) —
    merge regression from main's single-origin form fixed: the dead-letter
    baseline's GET /v1/admin/system/health hit the participant base and 404'd
    under the split.
    """
    origin = base or (STAFF_BASE if STAFF_BASE != BASE and path.startswith(STAFF_PATH_PREFIXES) else BASE)
    req = urllib.request.Request(origin + path, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if body is not None:
        req.add_header("Content-Type", content_type or "application/json")
    try:
        with urllib.request.urlopen(req, data=body, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def login_participant(email, base=None):
    """Login + rules acceptance for one seeded account.

    Tokens are cached per email: re-logging an account evicts its older live
    session and burns the per-IP login budget, so each account authenticates
    at most once per run (the embedded journey caches clients for the same
    reason). The login itself retries briefly on 429 while the per-IP login
    limiter is saturated - the journey that runs before this one has just
    spent a large share of the same 20-per-minute window.

    ``base`` selects the origin: participant accounts use the public origin
    (default); staff accounts (admin, reviewer) pass the STAFF origin so they
    authenticate where they live (REM-002 Wave 4: /v1/auth/* and /v1/me/* are
    shared surface on both origins, staff log in on their own origin, never
    on the participant one).
    """
    cached = _session_tokens.get(email)
    if cached is not None:
        return cached
    deadline = time.monotonic() + 60
    first_error = ""
    while True:
        code, text = raw_request(
            "POST",
            "/v1/auth/login",
            None,
            body=json.dumps({"email": email, "password": PASSWORD}).encode(),
            content_type="application/json",
            base=base,
        )
        if code == 200:
            break
        if not first_error:
            first_error = f"[{code}] {text[:160]}"
        if code != 429 or time.monotonic() > deadline:
            reason = (
                "non-retryable login failure"
                if code != 429
                else "login stayed rate-limited (429) past the 60s retry window"
            )
            results.append((False, f"login {email}"))
            print(f"FAIL: login {email} ({reason}; first error: {first_error})")
            sys.exit(1)
        time.sleep(3)
    try:
        tok = json.loads(text)["access_token"]
    except (json.JSONDecodeError, KeyError):
        results.append((False, f"login {email}"))
        print(f"FAIL: login {email} (200 response without an access_token: {text[:120]})")
        sys.exit(1)
    _session_tokens[email] = tok
    me = call("GET", "/v1/me", tok, None, 200, f"me {email}", record=False, base=base)
    if not me.get("rules_accepted"):
        call("POST", "/v1/me/acceptances", tok, {}, 200, f"rules accept ({email})", record=False, base=base)
    return tok


def teammate_empty_submit(level_no, email):
    """One teammate finishes a report level: workspace entry + empty submit.

    The workspace entry is the unlock step for the level the previous submit
    locked (pointer explain -> exec, per-level status -> in_progress); the
    empty submit then marks the level submitted so the next level's team gate
    opens. Same pattern as the embedded journey in scripts/e2e_journey.py.
    """
    tok = login_participant(email)
    call("GET", f"/v1/levels/{level_no}/workspace", tok, None, 200, f"L{level_no} workspace entry ({email})")
    call(
        "POST",
        f"/v1/levels/{level_no}/submit",
        tok,
        {"flags": [], "confirm_empty": True},
        202,
        f"L{level_no} empty submit ({email})",
        headers={"Idempotency-Key": f"journey-l{level_no}-{email}"},
    )


def teammate_artifact_submit(level_no, email):
    """One teammate stages + submits a minimal .patch artifact (L3/L4).

    The next level's team gate requires every teammate's per-level status to
    be submitted; the lead's detailed per-ticket repair phase covers only the
    lead. Teammates mirror the embedded journey's minimal artifact path: the
    award units are already claimed by the lead's submission and the
    organizer-recorded per-ticket results are team-scoped, so these extra
    submissions only mark the level done for the gate.
    """
    tok = login_participant(email)
    call("GET", f"/v1/levels/{level_no}/workspace", tok, None, 200, f"L{level_no} workspace entry ({email})")
    boundary = "----journeyformboundary9f2c1"
    body = (
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="fix-l{level_no}.patch"\r\n'
            "Content-Type: text/x-diff\r\n\r\n"
        ).encode()
        + TEAMMATE_PATCH
        + f"\r\n--{boundary}--\r\n".encode()
    )
    code, text = raw_request(
        "POST",
        f"/v1/uploads?level={level_no}",
        tok,
        body=body,
        content_type=f"multipart/form-data; boundary={boundary}",
    )
    if not check(code == 200, f"L{level_no} teammate artifact staged ({email})", f"[{code} vs 200] {text[:160]}"):
        return
    try:
        artifact_id = (json.loads(text) or {}).get("artifact_id")
    except json.JSONDecodeError:
        artifact_id = None
    call(
        "POST",
        f"/v1/levels/{level_no}/submit",
        tok,
        {"artifact_id": artifact_id, "flags": []},
        202,
        f"L{level_no} teammate artifact submit ({email})",
        headers={"Idempotency-Key": f"journey-l{level_no}-{email}"},
    )


# Review fix (round 3, nit 16): the health endpoint's dead-letter count is
# GLOBAL, not event-scoped. On a long-lived dev DB, stale dead rows from an
# earlier session hard-failed the first drain before this journey had done
# anything. main() snapshots the pre-existing count once, right after the
# event is resolved and before any journey work; drains fail only on NEW
# dead letters (the count growing during THIS run).
_dead_baseline: int | None = None


def _global_dead_count(atok) -> int:
    """Current GLOBAL dead-letter count (system health jobs.dead).

    Fails loud on a non-200 or unparseable health response: a silent 0
    here would zero the baseline and re-introduce the stale-dead-letter
    first-drain failure this snapshot exists to prevent (review round 3
    follow-up to nit 16)."""
    code, text = raw_request("GET", "/v1/admin/system/health", atok)
    if code != 200:
        raise RuntimeError(f"system health unavailable for dead-letter baseline: [{code}] {text[:160]}")
    try:
        jobs = (json.loads(text) or {}).get("jobs")
    except json.JSONDecodeError as err:
        raise RuntimeError(f"system health returned non-JSON body: {text[:160]}") from err
    if not isinstance(jobs, dict):
        raise RuntimeError(f"system health body has no jobs object: {text[:160]}")
    return int(jobs.get("dead", 0))


def _dead_allowed() -> int:
    """Dead letters that may pre-exist without failing a drain (see above)."""
    return _dead_baseline if _dead_baseline is not None else 0


def jobs_drained(atok, event_id, timeout_s: float = 120.0, label: str = "worker drain") -> bool:
    """Poll admin system health until no jobs are queued or running.

    Job statuses are queued|running|done|dead, so quiet means both counters
    are zero (the old check for a nonexistent "pending" status only ever
    waited for running). Polling is quiet (record=False: no results entry,
    no PASS line per poll); a timeout fails loud with job counts and dead
    letters, then exits nonzero.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        sh = call("GET", "/v1/admin/system/health", atok, None, 200, "system health", record=False)
        jobs = sh.get("jobs") if isinstance(sh, dict) else None
        if isinstance(jobs, dict) and int(jobs.get("queued", 0)) == 0 and int(jobs.get("running", 0)) == 0:
            if int(jobs.get("dead", 0)) > _dead_allowed():
                # Review fix (wave 2, cycle 1): quiet with NEW dead letters means
                # work that will never complete; fail HERE with the dead jobs.
                print(f"FAIL: drain {label} found dead-lettered jobs; jobs={jobs}")
                _print_dead_letters(atok, event_id)
                sys.exit(1)
            return True
        if time.monotonic() >= deadline:
            print(f"FAIL: drain {label} timed out after {timeout_s:.0f}s; jobs={jobs}")
            _print_dead_letters(atok, event_id)
            sys.exit(1)
        time.sleep(1.0)


def _print_dead_letters(atok, event_id):
    """Best-effort dead-letter dump (id/kind/last_error) for a timed-out drain."""
    try:
        live = call("GET", f"/v1/admin/events/{event_id}/live", atok, None, 200, "event live ops", record=False)
    except OSError as e:
        print(f"dead-letter dump unavailable: {e}")
        return
    dead = (live.get("job_queue") or {}).get("dead_letter_jobs") or []
    if not dead:
        print("dead letters: none (worker log: run scripts/run_dev.sh and check the worker output)")
        return
    for j in dead:
        print(f"dead letter: {j.get('kind')} {str(j.get('id'))[:8]} err={str(j.get('last_error'))[:120]}")


def auto_submit_backlog(atok, event_id, level_no):
    """Count the participants the deadline scanner still owes at one level.

    Client-side mirror of the ``pending_auto_submit_participants`` predicate in
    jobs.stage_release_blockers (backend/app/jobs.py), read from the organizer
    progress matrix (GET /v1/admin/events/{id}/progress, which serializes the
    same tables: flow.teammate_view): per-level status locked/available/
    in_progress while the pointer is parked on that level's explain or exec
    node, i.e. still inside the level with a submission owed. Returns None
    when the matrix is unreadable so the caller can degrade to the previous
    release-helper-only behavior instead of acting on a blind probe.
    """
    matrix = call(
        "GET",
        f"/v1/admin/events/{event_id}/progress",
        atok,
        None,
        200,
        f"L{level_no} auto-submit backlog read",
        record=False,
    )
    teams = matrix.get("teams") if isinstance(matrix, dict) else None
    if not isinstance(teams, list):
        return None
    pending = 0
    for team in teams:
        for member in team.get("members") or []:
            status = (member.get("levels") or {}).get(str(level_no))
            ptr = member.get("pointer") or {}
            inside = int(ptr.get("level_no") or 0) == level_no and ptr.get("node") in ("explain", "exec")
            if status in ("locked", "available", "in_progress") and inside:
                pending += 1
    return pending


def drain_auto_submissions(atok, levels, event_id, level_no, label):
    """Zero pending_auto_submit_participants before a stage release attempt.

    jobs.stage_release_blockers counts every participant still inside a level
    stage from the moment the stage exists, while the deadline scanner
    (backend/app/auto_submit.py) only submits them after the stage's effective
    close (ends_at or ended_at plus adjustments plus grace_seconds, see
    _expired_levels) and the worker leader runs that scan only every 10 s. The
    journey ends each stage seconds before its first release attempt, so the
    roster participants the team gates advanced into the level (Team Vector's
    members, the TEAM1 teammates) are counted as unfinished publication work
    and the early release attempts 422.

    Closing that gap API-only: enqueue the manual scan trigger
    (POST /v1/admin/jobs/auto-submit, organizer principal, no step-up), wait
    for the scan and its evaluate_level_submission jobs to finish, and re-read
    the backlog until it hits zero or the bounded budget runs out. The stage
    is already ended when this runs (control end sets ended_at=now), so the
    scan considers it expired once the 3 s seeded grace elapses; no deadline
    manipulation is needed. The review items an artifact-level scan opens
    (one reason=level_artifact item per empty artifact submission; report
    level scans open none) are left to the release helper, which drains the
    whole reviewer queue before every release attempt.

    A level stage without a deadline is exempt from the server predicate's
    ``ends_at IS NOT NULL`` gate, so nothing can ever be owed there: skip the
    drain instead of burning the bounded budget on an unreachable zero. The
    caller's already-fetched levels catalog (the participant-scoped GET
    /v1/levels response) carries each stage's ends_at.
    """
    entry = next(
        (e for e in (levels.get("levels") or []) if int(e.get("level_no") or 0) == int(level_no)),
        None,
    )
    if entry is not None and not entry.get("ends_at"):
        return
    deadline = time.monotonic() + 90.0
    rounds = 0
    readable = False
    last_backlog = None
    while True:
        backlog = auto_submit_backlog(atok, event_id, level_no)
        if backlog == 0:
            check(True, f"{label} auto-submit backlog drained")
            return
        if backlog is not None:
            readable = True
            last_backlog = backlog
        rounds += 1
        if rounds > 20 or time.monotonic() > deadline:
            if readable:
                check(
                    False,
                    f"{label} auto-submit backlog drained",
                    f"{last_backlog} participant(s) still pending after {rounds} backlog read(s)",
                )
            return
        call(
            "POST",
            "/v1/admin/jobs/auto-submit",
            atok,
            None,
            200,
            f"{label} auto-submit scan trigger (round {rounds})",
            record=False,
        )
        jobs_drained(atok, event_id, label=f"{label} auto-submit scan drain (round {rounds})")


def stage_control(atok, sid, action):
    return call(
        "POST",
        f"/v1/admin/stages/{sid}/control",
        atok,
        {"action": action, "reason": "journey rehearsal"},
        200,
        f"stage {sid[:8]} {action}",
    )


def level_catalog(tok):
    """Fresh GET /v1/levels as {level_no: entry} (quiet: the opener call recorded it)."""
    data = call("GET", "/v1/levels", tok, None, 200, "levels list", record=False)
    return {int(entry["level_no"]): entry for entry in (data.get("levels") or [])}


def ensure_level_active(atok, tok, level_no, label):
    """Drive a level stage draft -> sealed -> armed -> active (idempotent).

    The organizer control route is step-up gated; the submit gate ignores
    ``starts_at`` once the stage is active (F-C-03), so the L2 barrier window
    seeded 15 minutes in the future cannot stall the journey.
    """
    catalog = level_catalog(tok)
    for action, required in (("seal", "draft"), ("arm", "sealed"), ("start", "armed")):
        status = catalog.get(level_no, {}).get("status")
        if status == "active":
            break
        if status != required:
            continue
        stage_control(atok, catalog[level_no]["stage_id"], action)
        catalog = level_catalog(tok)
    check(
        catalog.get(level_no, {}).get("status") == "active",
        f"{label} stage active for submissions",
        str(catalog.get(level_no, {}).get("status")),
    )
    return catalog


def load_repair_ticket_specs():
    """Per-ticket repair specs from the organizer manifest, keyed by ticket id.

    The manifest carries each ticket's file location and buggy pattern (what
    the participant repairs at L3/L4) plus its hidden functional tests (what
    the organizer's two-person protocol reports). Falls back to the frozen
    ticket ids alone when the file is unavailable: the draft then edits one
    known repo file, and the per-ticket payload still uses the full frozen
    vocabulary.
    """
    specs = {}
    manifest_path = Path(__file__).resolve().parent.parent / "organizer" / "gt-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text())
        for bug in manifest.get("bugs", []):
            if bug.get("ticket") in REPAIR_SET_TICKETS:
                location = (bug.get("locations") or [{}])[0]
                specs[bug["ticket"]] = {
                    "file_path": location.get("file_path"),
                    "pattern": location.get("pattern"),
                    "hidden_tests": bug.get("hidden_tests") or [],
                }
    except (OSError, json.JSONDecodeError):
        print(f"repair manifest unavailable at {manifest_path}; using the frozen ticket ids only")
    for ticket in REPAIR_SET_TICKETS:
        specs.setdefault(ticket, {"file_path": None, "pattern": None, "hidden_tests": []})
    return specs


def build_repair_draft(tok, level_no, specs):
    """Per-ticket repaired files for the level's server draft.

    Each ticket's buggy pattern line is replaced in the real repo file (the
    artifact then differs per ticket, not a generic patch), with a trailing
    marker fallback when the manifest pattern no longer matches the frozen
    file verbatim.
    """
    files = {}
    repaired = []
    for ticket_id in REPAIR_SET_TICKETS:
        spec = specs[ticket_id]
        path = spec.get("file_path")
        if not path:
            continue
        if path not in files:
            # The repo file read lives at /v1/repo/files/{path}?level={level_no}
            # (backend/app/routers/levels.py repo_file, same URL shape as the
            # frontend client's fetchRepoFile in frontend/src/lib/api-levels.ts);
            # the /v1/levels/{n}/repo/... prefix used before is not a route and
            # 404'd every read, which record=False swallowed (R4-H1).
            fetched = call(
                "GET",
                f"/v1/repo/files/{urllib.parse.quote(path, safe='/')}?level={level_no}",
                tok,
                None,
                200,
                f"L{level_no} repo file {path}",
                record=True,
            )
            if not isinstance(fetched, dict) or "content" not in fetched:
                continue
            files[path] = fetched["content"]
        content = files[path]
        pattern = spec.get("pattern")
        if pattern and pattern in content:
            files[path] = content.replace(pattern, f"{pattern}  /* journey repair: {ticket_id} */", 1)
        elif f"journey repair: {ticket_id}" not in content:
            files[path] = content + f"\n/* journey repair: {ticket_id} (manifest pattern not found verbatim) */\n"
        repaired.append(ticket_id)
    if not files:
        # No manifest and no readable files: still submit a genuine edit of a
        # known repo file so the artifact is a real diff, not an empty one.
        # The frozen-count check in repair_level_phase fails the run either
        # way; the stub only keeps the diff non-empty for diagnosis.
        files = {"domain/search.js": "// journey repair draft (manifest unavailable)\n"}
    return files, repaired


def ticket_results_payload(specs):
    """Per-ticket functional-test outcomes for the organizer recording call.

    tests_total follows the manifest's hidden-test count (>= 1); every ticket
    passes its tests except ZERO_PASS_TICKET, which exercises the
    passed=0-pays-nothing path while the other tickets keep totals non-zero.
    """
    payload = []
    for ticket_id in REPAIR_SET_TICKETS:
        total = max(1, len(specs[ticket_id].get("hidden_tests") or []))
        passed = 0 if ticket_id == ZERO_PASS_TICKET else total
        payload.append({"ticket_id": ticket_id, "tests_passed": passed, "tests_total": total})
    return payload


def review_queue_items(rtok):
    q = call("GET", "/v1/review/queue", rtok, None, 200, "review queue", record=False)
    return q.get("items") or q.get("queue") or []


def accept_artifact_review(rtok, submission_id, level_no):
    """Claim + accept_full the review item of one artifact submission."""
    for _ in range(3):
        for item in review_queue_items(rtok):
            if item.get("submission_id") != submission_id:
                continue
            iid = item.get("review_item_id") or item.get("id") or item.get("item_id")
            call("POST", f"/v1/review/items/{iid}/claim", rtok, {}, 200, f"L{level_no} artifact review claim")
            call(
                "POST",
                f"/v1/review/items/{iid}/decision",
                rtok,
                {"decision": "accept_full", "rubric": ARTIFACT_RUBRIC, "notes": f"journey accept L{level_no} artifact"},
                200,
                f"L{level_no} artifact review accept (accept_full)",
            )
            return True
        time.sleep(2.0)
    return False


def repair_level_phase(atok, rtok, tok, event_id, level_no, specs):
    """One L3/L4 level with real per-ticket data end to end.

    Enters the workspace (explain -> exec), saves a per-ticket repair draft,
    submits the computed diff, has the organizer record per-ticket functional
    test results (the two-person protocol endpoint), has the reviewer accept
    the artifact, and leaves the level ready for end/release.
    Returns the submission id that now holds the team's award claims.
    """
    # STEP_UP_WINDOW_S is 300 s: the drains above can outlive the boot-time
    # elevation, so re-confirm identity before the privileged stage controls
    # and the test-results recording in this phase (same pattern as
    # e2e_journey.ensure_level_active).
    call(
        "POST",
        "/v1/auth/step-up",
        atok,
        {"password": PASSWORD},
        200,
        f"admin step-up refresh before L{level_no}",
        base=STAFF_BASE,
    )
    ensure_level_active(atok, tok, level_no, f"L{level_no}")
    ws = call(
        "GET",
        f"/v1/levels/{level_no}/workspace",
        tok,
        None,
        200,
        f"L{level_no} workspace entry (explain -> exec)",
    )
    if level_no == 3:
        # L3-only gate-delivered material (seed freezes workspace_brief_md for
        # level 3 only; the explain read never carries it).
        check(bool(ws.get("workspace_brief_md")), "L3 workspace brief delivered behind the gate")

    files, repaired = build_repair_draft(tok, level_no, specs)
    # R4-H1: the draft must cover the whole frozen repair set. A manifest or
    # repo-file fallback that silently produced fewer repaired tickets used to
    # pass this check vacuously (len(repaired) > 0 or bool(files)); a partial
    # draft now fails the run here instead of submitting a stub.
    if not check(
        len(repaired) == len(REPAIR_SET_TICKETS),
        f"L{level_no} per-ticket repair draft covers all {len(REPAIR_SET_TICKETS)} frozen tickets",
        f"repaired={len(repaired)}: {repaired}",
    ):
        sys.exit(1)
    call(
        "PUT",
        f"/v1/levels/{level_no}/draft",
        tok,
        {"payload": {"files": files}},
        200,
        f"L{level_no} per-ticket repair draft saved",
    )
    sub = call(
        "POST",
        f"/v1/levels/{level_no}/submit",
        tok,
        {"compute_diff": True, "flags": [], "confirm_empty": False},
        202,
        f"L{level_no} submit computed per-ticket diff",
        headers={"Idempotency-Key": f"journey-l{level_no}-0001"},
    )
    submission_id = sub.get("submission_id")
    jobs_drained(atok, event_id, label=f"L{level_no} artifact evaluation")

    # Organizer (step-up confirmed at boot) records REAL per-ticket results
    # against the submission's challenge version (the team's locked repo).
    challenge_id = ws.get("challenge_id")
    tickets = ticket_results_payload(specs)
    recorded = call(
        "POST",
        f"/v1/admin/challenges/{challenge_id}/ground-truth/test-results",
        atok,
        {"submission_id": submission_id, "tickets": tickets},
        200,
        f"L{level_no} per-ticket functional test results recorded",
    )
    check(
        recorded.get("ok") is True
        and recorded.get("level_no") == level_no
        and recorded.get("tickets_recorded") == len(tickets),
        f"L{level_no} test-results response contract (level_no, tickets_recorded)",
        str(recorded)[:200],
    )
    jobs_drained(atok, event_id, label=f"L{level_no} test-results convergence job")

    # Reviewer accepts the artifact: the accept claims every ticket unit and
    # pays code_review + evidence_report (+ functional_test for the tickets
    # already recorded), converging with the recorded results either way.
    check(
        accept_artifact_review(rtok, submission_id, level_no),
        f"L{level_no} artifact accepted through the reviewer decision flow",
    )
    jobs_drained(atok, event_id, label=f"L{level_no} review outcome applied")
    return submission_id


def release_stage(atok, rtok, event_id, sid, label):
    """Clear the REM-006 release barrier for one stage, then release it.

    One attempt is: drain every scoring job (evaluation can still be creating
    review items), accept every actionable review item until the queue is
    empty, drain again, and only then attempt the release. The prior order
    (fetch queue -> accept -> drain -> release) raced its own drains: items
    created by evaluations that finished during the final drain were never
    fetched, so the attempt hit the barrier it had just cleared.

    Recording semantics: ONLY the final outcome is recorded. A blocked
    attempt is the barrier mechanism working, not a journey failure - the
    deadline scanner (10 s worker cadence) must catch up with the stage end
    before pending_auto_submit_participants drains, which routinely takes a
    few attempts (observed: L2 five, L3 four, L4 three). Intermediate 422s
    are printed with the full blockers dict for diagnosis; ten attempts give
    the scanner comfortable margin.
    """
    last_detail = ""
    for attempt in range(1, 11):
        jobs_drained(atok, event_id, label=f"{label} pre-drain {attempt}")
        for _ in range(8):
            q = call("GET", "/v1/review/queue", rtok, None, 200, "review queue", record=False)
            items = q.get("items") or q.get("queue") or []
            if not items:
                break
            for it in items:
                iid = it.get("review_item_id") or it.get("id") or it.get("item_id")
                call("POST", f"/v1/review/items/{iid}/claim", rtok, {}, 200, f"claim {str(iid)[:8]}")
                call(
                    "POST",
                    f"/v1/review/items/{iid}/decision",
                    rtok,
                    {
                        "decision": "accept_full",
                        "rubric": {
                            "functionality": 1.0,
                            "root_cause": 1.0,
                            "code_quality": 1.0,
                            "testing": 1.0,
                            "evidence": 1.0,
                        },
                        "notes": "journey accept",
                    },
                    200,
                    f"decide {str(iid)[:8]}",
                )
            jobs_drained(atok, event_id, label=f"{label} accept-round drain (round)")
        jobs_drained(atok, event_id, label=f"{label} post-accept drain {attempt}")
        # REM-002 split stack: /v1/admin/* lives on the staff origin; the
        # single-origin upstream posts this without a base, which 404s on
        # the participant base under the split.
        code, text = raw_request(
            "POST",
            f"/v1/admin/stages/{sid}/release",
            atok,
            body=json.dumps({"action": "release", "reason": "journey"}).encode(),
            content_type="application/json",
            base=STAFF_BASE,
        )
        if code == 200:
            check(True, f"{label} (attempt {attempt})")
            # The release action enqueues the feedback-publication job
            # (release_feedback); participant results stay 409 RELEASE_BLOCKED
            # until that job commits, so drain before the assertions run.
            jobs_drained(atok, event_id, label=f"{label} publication drain")
            return
        detail = f"[{code} vs 200] {text[:600]}"
        try:
            blockers = ((json.loads(text).get("error") or {}).get("details") or {}).get("release_blocked")
            if blockers:
                detail += f" | blockers={blockers}"
        except json.JSONDecodeError:
            pass
        last_detail = detail
        # Transient barrier: diagnostic only, never recorded as a journey check.
        print(f".. {label} attempt {attempt} blocked (retrying): {detail}")
        time.sleep(3)
    check(False, label, last_detail)


def poll_results(tok, sid, label, deadline_s=60.0):
    """Poll the participant results endpoint until publication commits.

    GET /v1/results/{stage} is 409 RELEASE_BLOCKED while the asynchronous
    release_feedback job is still in flight; polling replaces racing it.
    """
    deadline = time.monotonic() + deadline_s
    while True:
        code, text = raw_request("GET", f"/v1/results/{sid}", tok)
        if code == 200:
            check(True, label)
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {}
        if time.monotonic() > deadline:
            check(False, label, f"[{code} vs 200] {text[:200]} (still unpublished after {deadline_s:.0f}s)")
            return {}
        time.sleep(2)


def main():
    global BASE, STAFF_BASE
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

    # The lead/admin/reviewer logins all go through login_participant so they
    # share the token cache and the 429-only retry; a failed login prints a
    # FAIL line and exits nonzero (PDF-NIT-31: the tautological check(True,
    # "login ...") lines asserted nothing and are gone). Staff accounts pass
    # the STAFF origin so they authenticate where they live (REM-002 Wave 4);
    # identical to BASE in single-origin mode.
    tok = login_participant("p1.team1@example.com")
    atok = login_participant("admin@example.com", base=STAFF_BASE)
    call("POST", "/v1/auth/step-up", atok, {"password": PASSWORD}, 200, "admin step-up", base=STAFF_BASE)

    # event lifecycle: configured -> ready -> live (tick readiness items)
    ev = call("GET", "/v1/admin/events", atok, None, 200, "admin events list")
    event_id = ev["events"][0]["id"]
    # Snapshot any pre-existing (stale, other-session) dead letters BEFORE
    # journey work starts, so drains fail only on dead letters THIS run
    # creates (nit 16: the count is global, the DB may be long-lived).
    global _dead_baseline
    _dead_baseline = _global_dead_count(atok)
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

    # The L2 team gate waits for every TEAM1 teammate's L1 status to be
    # submitted (flow.compute_gate), and the L1 stage release barrier refuses
    # to publish while any participant still owes a submission. Mirror the
    # embedded journey: the whole event completes level 1 (the lead's flag
    # report above; every other member submits the empty confirmation).
    # Team Vector's lead locks its own repo first: the L1 gate requires a
    # per-team repo choice, and the lock above only covered Team Lambda.
    team2_lead_tok = login_participant(TEAM2[0])
    call(
        "POST",
        "/v1/team/repo-lock",
        team2_lead_tok,
        {"option": "A", "confirm": True},
        200,
        "Team Vector repo lock (lead)",
        headers={"Idempotency-Key": "journey-lock-team2"},
    )
    for email in TEAM1[1:] + TEAM2:
        teammate_empty_submit(1, email)

    jobs_drained(atok, event_id, label="L1 submissions")

    # L2 is seeded armed with a start time 15 minutes out; drive it active so
    # the submit below deterministically advances the pointer to L3 (F-C-03:
    # an armed stage before starts_at is not open, and a LEVEL_NOT_OPEN would
    # leave the pointer on L2 and stall the L3/L4 phases).
    ensure_level_active(atok, tok, 2, "L2")

    # Enter the L2 workspace BEFORE submitting. When the L1 fence closed the
    # level for the team, _close_team_level advanced the pointer to L2/explain
    # and set L2's per-level status to "locked"; the workspace entry is the
    # unlock step (pointer explain -> exec, status -> in_progress). A submit
    # against a locked level is refused with LEVEL_ALREADY_SUBMITTED by the
    # authoritative gate re-check in submit_level, which is NOT the deadline
    # barrier - the pointer would never reach L3. Same pattern as the embedded
    # journey in scripts/e2e_journey.py (enter_workspace then submit 202).
    # On the barrier path (deadline already passed) the entry itself 409s;
    # both outcomes are acceptable.
    # Round 3 follow-up (m9 polish): raw_request + check() record exactly one
    # PASS/FAIL line each - call() + results surgery printed a misleading
    # "FAIL: [409 vs 200]" line before rewriting it to PASS.
    code, text = raw_request("GET", "/v1/levels/2/workspace", tok)
    try:
        ws_resp = json.loads(text) or {}
    except json.JSONDecodeError:
        ws_resp = {}
    if code == 200:
        check(True, "L2 workspace entry (unlock)")
    elif _is_barrier_conflict(ws_resp):
        check(True, "L2 already auto-submitted by barrier (workspace entry 409 LEVEL_ALREADY_SUBMITTED)")
    else:
        check(False, "L2 workspace entry (unlock)", f"[{code} vs 200] {text[:160]}")

    # Fresh seed: the workspace entry unlocked L2, so the first submit is
    # accepted (202). Barrier path: the level was already submitted, the
    # submit 409s with LEVEL_ALREADY_SUBMITTED; both are correct.
    code, text = raw_request(
        "POST",
        "/v1/levels/2/submit",
        tok,
        body=json.dumps({"flags": [], "confirm_empty": True}).encode(),
        headers={"Idempotency-Key": "journey-submit-0002"},
    )
    try:
        submit_resp = json.loads(text) or {}
    except json.JSONDecodeError:
        submit_resp = {}
    if code == 202:
        check(True, "L2 submit first-time (202)")
    elif _is_barrier_conflict(submit_resp):
        check(True, "L2 already auto-submitted by barrier (409 LEVEL_ALREADY_SUBMITTED)")
    else:
        check(False, "L2 submit first-time (202)", f"[{code} vs 202] {text[:160]}")

    # TEAM1 teammates must also finish L2 before the lead can enter the L3
    # workspace: the L3 team gate waits for every teammate's L2 status to be
    # submitted (flow.compute_gate). Team Vector stays on L2; its members are
    # resolved by the deadline barrier once the L2 stage ends.
    for email in TEAM1[1:]:
        teammate_empty_submit(2, email)
    jobs_drained(atok, event_id, label="L2 teammate submissions")

    # The L3/L4 phases below need the pointer on level 3; fail loud here
    # instead of cascading confusing 409s through the rest of the journey.
    progress = call("GET", "/v1/progress", tok, None, 200, "progress pointer after L2", record=False)
    pointer_level = (progress.get("pointer") or {}).get("level_no")
    if pointer_level != 3:
        print(f"FAIL: pointer did not reach L3 after the L2 submit (pointer={progress.get('pointer')})")
        sys.exit(1)

    # reviewer drains the L1/L2 queue before the artifact phase starts
    rtok = login_participant("reviewer1@example.com", base=STAFF_BASE)
    # The whole-event L1 phase and the TEAM1 L2 phase create one review item
    # per submission (13 report submissions total); drain generously with a
    # queue refresh between rounds (12 x 3 covers the full queue).
    for _ in range(12):
        q = call("GET", "/v1/review/queue", rtok, None, 200, "review queue")
        items = q.get("items") or q.get("queue") or []
        if not items:
            break
        for it in items[:3]:
            # queue rows key the item as review_item_id (the later drains
            # already resolve all three spellings; keep this loop consistent)
            iid = it.get("review_item_id") or it.get("id") or it.get("item_id")
            call("POST", f"/v1/review/items/{iid}/claim", rtok, {}, 200, f"claim {str(iid)[:8]}")
            call(
                "POST",
                f"/v1/review/items/{iid}/decision",
                rtok,
                {
                    "decision": "accept_full",
                    "rubric": {
                        "functionality": 1.0,
                        "root_cause": 1.0,
                        "code_quality": 1.0,
                        "testing": 1.0,
                        "evidence": 1.0,
                    },
                    "notes": "journey accept",
                },
                200,
                f"decide {str(iid)[:8]}",
            )
        jobs_drained(atok, event_id, label="review queue round drain")

    # --- L3/L4: real per-ticket artifacts, organizer test results, review ---
    specs = load_repair_ticket_specs()
    for level_no in (3, 4):
        repair_level_phase(atok, rtok, tok, event_id, level_no, specs)
        if level_no == 3:
            # The L4 team gate waits for every TEAM1 teammate's L3 status to
            # be submitted; the lead's detailed repair phase covers only the
            # lead. Teammates stage a minimal valid .patch (same pattern as
            # the embedded journey): the award units are already claimed by
            # the lead's submission and the per-ticket results are
            # team-scoped, so these submissions only mark the level done.
            for email in TEAM1[1:]:
                teammate_artifact_submit(3, email)
            jobs_drained(atok, event_id, label="L3 teammate submissions")

    # end + release every level stage (step-up refresh: the artifact phases
    # above can outlive the 300 s elevation window the phases last refreshed)
    call(
        "POST",
        "/v1/auth/step-up",
        atok,
        {"password": PASSWORD},
        200,
        "admin step-up refresh before release",
        base=STAFF_BASE,
    )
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
        # REM-006 barrier: the roster participants the team gates advanced
        # into this level (Team Vector, TEAM1 teammates) still owe the
        # deadline scanner an auto-submission; trigger the scan and wait for
        # it to drain them BEFORE the first release attempt, so no attempt
        # records a 422 pending_auto_submit_participants fail line.
        drain_auto_submissions(atok, levels, event_id, n, f"L{n} release")
        # REM-006 barrier: evaluation (and, for stages with a deadline, the
        # deadline scanner's auto-submissions) create review items; the
        # release helper drains and accepts them before every attempt.
        release_stage(atok, rtok, event_id, sid, f"L{n} release")
    for n in (1, 2, 3, 4):
        lv = next((entry for entry in levels["levels"] if entry["level_no"] == n), None)
        if not lv:
            continue
        sid = lv["stage_id"]
        poll_results(tok, sid, f"L{n} results")
        board = call("GET", f"/v1/leaderboard/{sid}", tok, None, 200, f"L{n} leaderboard")
        if n in (3, 4):
            # R4-M11: the leaderboard must reflect the released scores, not
            # just exist. The snapshot payload (scoring.build_leaderboard)
            # ranks rows with team_name + score; the team whose per-ticket
            # repair phase just paid the ledger must show a positive total.
            rows = ((board.get("snapshot") or {}).get("rows")) or []
            row = next((r for r in rows if r.get("team_name") == "Team Lambda"), None)
            try:
                board_total = float((row or {}).get("score"))
            except (TypeError, ValueError):
                board_total = 0.0
            check(
                row is not None and board_total > 0,
                f"L{n} leaderboard row for Team Lambda with a positive total ({board_total})",
                str(rows)[:200],
            )

    # --- non-zero ledger assertions for the L3/L4 repair scoring (AUD-002) --
    score = call("GET", "/v1/team/score", tok, None, 200, "team score after publication")
    by_level = {int(row.get("level_no") or 0): row for row in (score.get("levels") or [])}
    for n in (3, 4):
        row = by_level.get(n) or {}
        check(row.get("released") is True, f"L{n} score released after publication", str(row)[:200])
        try:
            total = float(row.get("total"))
        except (TypeError, ValueError):
            total = 0.0
        check(total > 0, f"L{n} ledger total is non-zero ({total})", str(row)[:200])
        components = row.get("components") or {}
        for component in ("code_review", "evidence_report", "functional_test"):
            try:
                paid = float(components.get(component) or 0)
            except (TypeError, ValueError):
                paid = 0.0
            check(paid > 0, f"L{n} {component} component paid ({paid})", str(components)[:200])

    failed = [label for ok, label in results if not ok]
    print(f"\n== four-level journey summary ==\n{sum(1 for ok, _ in results if ok)}/{len(results)} checks passed")
    if failed:
        print("FAILED:", failed)
        sys.exit(1)


if __name__ == "__main__":
    main()
