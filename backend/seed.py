"""Development seed for the Bug Hunt CTF platform (DEV/TEST PROFILES ONLY).

Creates deterministic demo data that exercises every role and state:
- tenant, users (5 staff: admin, 2 organizers, 2 reviewers; 9 participants in
  2 teams - Team Lambda with 4 members, Team Vector with 5)
- the "Fall Back" event with the official proposal preset (schedule, scoring
  weights, CTF policy) and readiness checklist
- one stage with frozen rule set, challenge "papyrus" ingested from
  ../challenge-app (the clean Marina source by default, or MARINA_CHALLENGE_DIR
  such as ../challenge-app-injected when seeding the injected tree; the file
  list comes from its PARTICIPANT_FILES.json, which never contains the answer key)
- a second challenge version "marina" ingested from ../challenge-app-option-b
  (the clean nginx + FastAPI + SQLite tree; its file list comes from
  challenge-app-option-b/PARTICIPANT_FILES.json through the same validation)
- ground truth for both options seeded from the generated manifests
  (organizer/gt-manifest.json and organizer/gt-manifest-option-b.json: level
  scoped, resolved 3-line locations, DAT-06 anchor hashes) plus the FLAG-1
  and side quest hashes from the packaging-time generated, untracked
  organizer manifests (organizer/flag-1-plaintext.json and
  organizer/sidequest-plaintext.json; flag plaintexts are never committed);
  option B (Marina) mirrors option A's 22-unit catalog and shares the 8 side
  quest flags (AUD-006 / DEC-2: both repository options are scoreable).
  Participant trees: MARINA_CHALLENGE_DIR / MARINA_CHALLENGE_DIR_B override
  the clean sources (e.g. with the generated injected trees)
- rules document, announcements, admin-managed participants (no invitation tokens)

Never run against a live deployment: known credentials are dev-only, and the
script refuses non-dev targets (a production ENVIRONMENT is a hard stop; a
non-dev-looking database name can be allowed with ALLOW_DEV_SEED=1 for seeding
or ALLOW_DEV_RESET=1 for --reset).

REM-002 identity model (Wave 3, spec section 5.5): seeding is an explicit
developer/CI operator workflow, never a runtime container process. The GT
writes run on the ``gt_author`` identity (SELECT/INSERT/UPDATE on the five
authoring tables, incl. gt_revisions — exactly what this script writes), the
app writes on the app DSN, and the --reset cleanup (app TRUNCATEs, audit
re-provisioning AND the gt DELETEs) on the privileged owner connection from
DATABASE_URL_ADMIN: gt_author deliberately holds no DELETE and cannot see
gt_test_cases, so a wholesale re-provision needs the owner. The roles are
created by scripts/dev_db.sh / scripts/ci_bootstrap_db.sh, the single source
of truth for grants.

Usage: python seed.py [--reset]

--reset wholesale re-provisions the database: the TRUNCATE statements (score
ledger, workspace tables, execution plane), the gt ground-truth DELETEs and
the append-only audit.entries cleanup run on the privileged owner connection
from DATABASE_URL_ADMIN (dev default: the pgadmin role of the local
scripts/dev_db.sh cluster), never on a runtime role, which holds no TRUNCATE
or gt DELETE (F-D-06/07, DB-5; REM-002 Wave 3).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

BACKEND = Path(__file__).resolve().parent
REPO_ROOT = BACKEND.parent


def _resolve_challenge_dir() -> Path:
    override = os.environ.get("MARINA_CHALLENGE_DIR", "").strip()
    if not override:
        return REPO_ROOT / "challenge-app"
    return _resolve_tree_override(override, "MARINA_CHALLENGE_DIR")


def _resolve_challenge_dir_b() -> Path:
    """Option B participant tree: the clean FastAPI source, or the generated
    injected tree via MARINA_CHALLENGE_DIR_B (mirrors MARINA_CHALLENGE_DIR)."""
    override = os.environ.get("MARINA_CHALLENGE_DIR_B", "").strip()
    if not override:
        return REPO_ROOT / "challenge-app-option-b"
    return _resolve_tree_override(override, "MARINA_CHALLENGE_DIR_B")


def _resolve_tree_override(override: str, env_name: str) -> Path:
    candidate = (REPO_ROOT / override).resolve() if not Path(override).is_absolute() else Path(override).resolve()
    if not candidate.is_relative_to(REPO_ROOT.resolve()) or not candidate.is_dir():
        raise SystemExit(f"invalid {env_name}: {override!r}")
    return candidate


CHALLENGE_DIR = _resolve_challenge_dir()
CHALLENGE_DIR_B = _resolve_challenge_dir_b()
ORGANIZER_DIR = REPO_ROOT / "organizer"
sys.path.insert(0, str(BACKEND))

from app import security  # noqa: E402
from app.audit import audit_write  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import uuid7  # noqa: E402
from app.db_gt import gt_session, init_gt_engine  # noqa: E402
from app.flow import init_participant_flow  # noqa: E402
from sqlalchemy import Engine, create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

# Every seeded account shares one development password. Hashing it per user
# costs about 150 ms of Argon2 work each, which dominated the per-test reset
# (14 users, so roughly 2 s of every reseed). The hash is a pure function of
# the password, so computing it once per process stores exactly the same value
# and login verifies identically.
_DEV_PASSWORD = "Dev-only!Passw0rd!"
_dev_password_hash: str | None = None


def _password_hash() -> str:
    """Return the cached Argon2 hash of the shared development password."""
    global _dev_password_hash
    if _dev_password_hash is None:
        _dev_password_hash = security.hash_password(_DEV_PASSWORD)
    return _dev_password_hash


# Participant-visible files for each challenge tree. Option A's list is a
# build artifact (scripts/build_marina_challenge.py); Option B's list is
# generated from the real tree. Neither contains the answer key, which lives
# outside both trees by construction.
def _load_participant_files(base_dir: Path) -> list[str]:
    """Load and validate a participant manifest for one challenge tree."""
    manifest = base_dir / "PARTICIPANT_FILES.json"
    if not manifest.exists():
        raise SystemExit(f"{base_dir.name}/PARTICIPANT_FILES.json is missing; generate it from the real tree first")
    files = list(json.loads(manifest.read_text())["files"])
    for rel in files:
        # Defense in depth: the list is a build artifact, but never trust it
        # with traversal, absolute paths, or organizer-only file names.
        if rel.startswith("/") or ".." in Path(rel).parts or "\\" in rel:
            raise SystemExit(f"unsafe participant file entry: {rel!r}")
        resolved = (base_dir / rel).resolve()
        if not resolved.is_relative_to(base_dir.resolve()):
            raise SystemExit(f"participant file escapes the tree: {rel!r}")
        if Path(rel).name.lower() in {"answer-key.md", "organizer_answer_key.md"}:
            raise SystemExit(f"restricted file in participant list: {rel!r}")
    return files


PARTICIPANT_FILES = _load_participant_files(CHALLENGE_DIR)

# Option B (Marina, nginx + FastAPI + SQLite): the clean source tree that
# mirrors Option A. Both participant lists use the same validation helper;
# both stay text-only. Production challenge packages are organizer deliverables.
PARTICIPANT_FILES_B = _load_participant_files(CHALLENGE_DIR_B)


def _load_sidequest_flags() -> list[dict]:
    """Side quest codes live in plaintext in untracked organizer-restricted
    storage generated at packaging time; seed derives the runtime HMAC so
    verification matches whatever JWT_SECRET the deployment runs under.
    organizer/sidequest-flags.json keeps baked hashes plus a secret fingerprint
    for ops verification."""
    path = ORGANIZER_DIR / "sidequest-flags.json"
    if not path.exists():
        raise SystemExit(
            "organizer/sidequest-flags.json is missing; run python scripts/build_marina_challenge.py --flags-only first"
        )
    # Seeding derives the HMAC from plaintext at runtime (untracked
    # organizer-restricted storage produced by the packaging step), so side
    # quest verification matches whatever JWT_SECRET the deployment runs
    # under. organizer/sidequest-flags.json keeps the baked hashes plus a
    # secret fingerprint for ops verification only.
    plaintext_path = ORGANIZER_DIR / "sidequest-plaintext.json"
    if not plaintext_path.exists():
        raise SystemExit(
            "organizer/sidequest-plaintext.json is missing; "
            "run python scripts/build_marina_challenge.py --flags-only first"
        )
    data = json.loads(plaintext_path.read_text())
    return [
        {
            "flag_key": f["flag_key"],
            "plaintext": f["plaintext"],
            "points": int(f["points"]),
            "max_awards": int(f["max_awards"]),
            "position_label": f["position_label"],
        }
        for f in data["flags"]
    ]


def _sidequest_material_fingerprint() -> str:
    """Version fingerprint over the frozen side-quest content package (AUD-002 side task).

    Backlog §3 (Level 3 side-quest content) requires the side-quest rubric /
    answer material to be present, versioned and organizer-only in the frozen
    package. The material already exists in RESTRICTED organizer storage
    (SIDEQUESTS_ROUND3.md = the SQ-1..SQ-8 rubric/answer reference;
    sidequest-plaintext.json = the seeded codes; l3-workspace-brief.md = the
    gate-delivered brief). This fingerprint hashes the exact bytes that were
    seeded so the event config records WHICH revision of the material an
    event ran with: rotating the pack produces a new fingerprint and an
    auditable config revision, which is the versioning the gap asked for
    short of a full authoring UI (owner decision on file: packaged content
    first, admin authoring later). No plaintext ever enters the fingerprint
    or the app schema."""
    parts = []
    for name in ("SIDEQUESTS_ROUND3.md", "sidequest-plaintext.json", "l3-workspace-brief.md"):
        path = ORGANIZER_DIR / name
        if not path.exists():
            raise SystemExit(f"organizer/{name} is missing; run python scripts/build_marina_challenge.py first")
        parts.append(f"{name}:{hashlib.sha256(path.read_bytes()).hexdigest()}")
    digest = hashlib.sha256("|".join(parts).encode()).hexdigest()
    return f"sha256:{digest}"


# Side-quest material fingerprint for the event config (Backlog §3 Level 3
# side-quest content item); see _sidequest_material_fingerprint.
SIDEQUEST_MATERIAL_FINGERPRINT = _sidequest_material_fingerprint()
# Award mapping for SQ-1..SQ-8 (organizer/sidequest-plaintext.json), kept
# beside the fingerprint so the config records the exact unit/points the
# event ran with. Dev points stay labeled provisional.
SIDEQUEST_AWARD_UNITS = {f["flag_key"]: int(f["points"]) for f in _load_sidequest_flags()}

EVENT_CONFIG = {
    "features": {"runner_enabled": False, "ai_assessment_enabled": False, "telemetry_enabled": False},
    "scoring": {
        "weights": {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2},
        "ctf_bonus_cap_points": 100,
        "default_review_quality": 0.8,
    },
    # Side-quest award mapping + cap, versioned with the frozen material
    # (Backlog §3 side-quest content item; SCORING_MODEL.md §4 documents the
    # 100-pt per-team per-stage cap enforced at verify_flag). The
    # fingerprint records which revision of the organizer-only rubric/answer
    # pack the event ran with; keys/points mirror what seed writes to
    # gt.gt_flags. Dev points stay labeled provisional.
    "sidequest": {
        "award_units": SIDEQUEST_AWARD_UNITS,
        "cap_points_per_team_per_stage": 100,
        "material_fingerprint": SIDEQUEST_MATERIAL_FINGERPRINT,
    },
    "schedule": [
        {"phase": "Registration and Technical Setup", "duration_minutes": 15},
        {"phase": "Event Briefing and Instructions", "duration_minutes": 10},
        {"phase": "Part 1: Setup and Bug Reconnaissance", "duration_minutes": 30},
        {"phase": "Part 2: Debugging and Root-Cause Analysis", "duration_minutes": 35},
        {"phase": "Part 3: Full-Stack Repair and CTF Side Quests", "duration_minutes": 60},
        {"phase": "Part 4: Testing, Verification and Demonstration", "duration_minutes": 25},
        {"phase": "Final Evaluation and Results", "duration_minutes": 5},
    ],
    "public_summary": {
        "mode": "offline",
        "team_size": "4-5 participants",
        "duration_minutes": 180,
        "main_score": "restoring application functionality",
        "ctf": "optional bonus, capped",
    },
    "capacity_note": "Provisional dev/test caps: 50 participants / 12 teams. Final caps must be load-tested (ADR-011).",
}

STAGE_CONFIG = {
    "feedback_mode": "hidden",
    "leaderboard_mode": "hidden",
    "leaderboard_delay_s": 600,
    "max_span": 25,
    "max_reports_per_file": 12,
    "max_reports_per_round": 80,
    "file_cooldown_s": 20,
    "location_tolerance_lines": 2,
    "ctf_bonus_cap_points": 100,
    "penalty": {"fp_factor": 0.25, "cap_fraction": 0.2, "applies": "at_release_only"},
}


# (code, file, line pattern, title, severity, category, points, root_cause_group, explanation, aliases, locations+)
def _load_manifest_bugs(manifest_path: Path | None = None) -> list[dict]:
    """Ground truth from a generated manifest (RESTRICTED storage).

    Each entry carries level, resolved 3-line locations with DAT-06 anchor
    hashes, aliases and points; produced by scripts/build_marina_challenge.py
    so the seeded truth cannot drift from the shipped participant tree."""
    path = manifest_path if manifest_path is not None else ORGANIZER_DIR / "gt-manifest.json"
    if not path.exists():
        raise SystemExit(
            f"{path.relative_to(REPO_ROOT)} is missing; run python scripts/build_marina_challenge.py first"
        )
    data = json.loads(path.read_text())
    bugs = []
    for b in data["bugs"]:
        bugs.append(
            {
                "code": b["code"],
                "ticket": b["ticket"],
                "level": int(b["level"]),
                "title": b["title"],
                "severity": b["severity"],
                "category": b["category"],
                "points": int(b["points"]),
                "root_cause_group": b["root_cause_group"],
                "explanation": b["explanation"],
                "aliases": [(a[0], float(a[1])) for a in b["aliases"]],
                "locations": [
                    {
                        "file_path": loc["file_path"],
                        "line_start": int(loc["line_start"]),
                        "line_end": int(loc["line_end"]),
                        "primary": bool(loc["primary"]),
                        "anchor_hash": loc.get("anchor_hash"),
                    }
                    for loc in b["locations"]
                ],
            }
        )
    return bugs


def _level3_workspace_brief() -> str:
    """The repair set, agent rules, prompt template and handoff draft are
    Level 3-only material. The repo file routes gate by level number, so they
    must not ship inside the participant tree and the explain read is
    intentionally ungated; the builder publishes them as
    organizer/l3-workspace-brief.md and seed stashes the brief in the Level 3
    stage config, which only the gate-checked workspace entry returns."""
    brief = ORGANIZER_DIR / "l3-workspace-brief.md"
    if not brief.exists():
        raise SystemExit(
            "organizer/l3-workspace-brief.md is missing; run python scripts/build_marina_challenge.py first"
        )
    return brief.read_text(encoding="utf-8")


def _load_flag1() -> tuple[str, str, int, int, str]:
    """FLAG-1 (admin corner, broken access control) is generated at packaging
    time into the untracked organizer-only manifest; it is never hardcoded
    here. Seed derives the runtime HMAC from the plaintext like the side
    quests do."""
    path = ORGANIZER_DIR / "flag-1-plaintext.json"
    if not path.exists():
        raise SystemExit(
            "organizer/flag-1-plaintext.json is missing; "
            "run python scripts/build_marina_challenge.py --flags-only first"
        )
    data = json.loads(path.read_text())
    flag1 = data["flag_1"]
    return (
        "FLAG-1",
        str(flag1["plaintext"]).strip(),
        int(flag1["points"]),
        int(flag1["max_awards"]),
        str(flag1["position_label"]),
    )


GT_BUGS = _load_manifest_bugs()

# Option A flags: the admin-corner flag (FLAG-1, obtainable through the
# injected client-side admin gate; its plaintext comes from the untracked
# packaging-time manifest, never from this file) plus the eight side quest
# flags. The old FLAG-2 artifact (a base64 token inside a participant file) is
# banned by the leakage rules for the generated tree, so it does not ship.
GT_FLAGS = [_load_flag1()]

# Option B flags: the eight side quest flags (SQ-1..SQ-5 pack plus SQ-6..SQ-8
# audit routes) are shared with Option A so both variants verify side quest
# submissions. FLAG-1 stays an Option A unit: its position label names the
# Option A admin overview surface, and the flag catalog is unchanged.
SIDEQUEST_FLAGS = _load_sidequest_flags()

# Repair set R (expansion spec 6.1): the tickets Level 3 and Level 4 score.
# Both options plant the same 22 units under the same ticket ids, so one
# repair set serves both challenge versions.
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


def _catalog_level_points(bugs: list[dict], level_no: int) -> int:
    if level_no in (1, 2):
        return sum(b["points"] for b in bugs if b["level"] == level_no)
    ticket_points = {b["ticket"]: b["points"] for b in bugs}
    return sum(ticket_points[t] for t in REPAIR_SET_TICKETS)


def _repair_ticket_points() -> dict[str, int]:
    """Ticket -> base points for the L3/L4 repair set (AUD-002).

    The same manifest derivation ``_level_max_points`` sums for levels 3 and
    4, kept as a mapping so the stage config can freeze the per-ticket award
    units the evaluator and the admin test-results router resolve at runtime
    (app.award_units). Sum over the values equals the seeded stage
    max_points for both levels by construction; dev values stay labeled
    provisional (production points are an organizer approval item)."""
    ticket_points = {b["ticket"]: b["points"] for b in GT_BUGS}
    return {t: ticket_points[t] for t in REPAIR_SET_TICKETS}


def _level_max_points(level_no: int) -> int:
    """Stage ceiling for the shared level stages.

    Both options carry the same award-unit catalog (22 units, identical
    points, levels and repair tickets), so one ceiling serves both; the seed
    asserts that rather than assuming it (AUD-006 / DEC-2)."""
    option_b = _catalog_level_points(GT_BUGS_B, level_no)
    option_a = _catalog_level_points(GT_BUGS, level_no)
    if option_b != option_a:
        raise SystemExit(
            "option A and option B level ceilings disagree "
            f"(level {level_no}: A={option_a}, B={option_b}); "
            "regenerate organizer/gt-manifest-option-b.json from scripts/challenge_content_option_b.py"
        )
    return option_a


# Option B (Marina) ground truth: the planted FastAPI catalog, generated by
# scripts/challenge_content_option_b.py into organizer/gt-manifest-option-b.json
# with the same bugs[] shape Option A uses (AUD-006 / DEC-2: both repository
# options are scoreable). Each unit mirrors Option A's code, ticket, level,
# points, category, aliases and anchor locations, translated to the Option B
# tree; pattern anchors were resolved against the generated
# challenge-app-option-b-injected tree at build time, so seeding never takes
# the legacy tuple path. GT_FLAGS_B shares the eight side quest flags with
# Option A (see SIDEQUEST_FLAGS above).
GT_BUGS_B = _load_manifest_bugs(ORGANIZER_DIR / "gt-manifest-option-b.json")

GT_FLAGS_B = list(SIDEQUEST_FLAGS)

# Four level stages with SYNTHETIC development windows (minutes). These are
# NOT event times; the production schedule is an organizer configuration task.
LEVEL_NAMES = {
    1: "Level 1: Find the Bugs",
    2: "Level 2: Trace the Cross-File Defect",
    3: "Level 3: Repair and Side Quest",
    4: "Level 4: Tests and Documentation",
}
LEVEL_EXPLAIN_MD = {
    1: (
        "The app ships with twelve failing checks and twelve matching hints. Run the checks "
        "(npm run tc:l1), reproduce each failure, find the single line responsible, and file one "
        "report per failure. A report needs a file, a line range, a category, and an explanation "
        "of why the line causes the failure."
    ),
    2: (
        "Ten defects each span two or three files. Error messages and logs are your trail. File one "
        "report per defect with the locations in the order you followed them. Naming only the "
        "visible failure is not enough."
    ),
    3: (
        "Fix the ten repair tickets in your editable workspace. The workspace brief (repair "
        "set, agent rules, prompt template, handoff draft) is delivered when your team enters "
        "the Level 3 workspace. Verify every change against the documented behaviour before "
        "you submit. The side quest pack is optional, is not part of this repository, and "
        "awards capped bonus points through the flag-code endpoint."
    ),
    4: (
        "Your Level 3 repairs are frozen. Add a regression test for each repaired ticket under "
        "test/regression/ and update the documentation so the repository tells the truth. A test "
        "that does not fail on the original defect does not count."
    ),
}
LEVEL_WINDOWS = {1: ("active", -30, 60), 2: ("armed", 15, 45), 3: ("draft", None, None), 4: ("draft", None, None)}

RULES_MD = """# Fall Back - Competition Rules

## 1. Participation
- Teams of 4-5 participants, registered by the Software Development Club, VIT Bhopal University.
- Accounts are personal; sharing an account between people is prohibited.
- The event is offline, at the venue, on 6 December 2026, for 180 minutes.

## 2. Main task
- Every team receives the same preconfigured full-stack application with
  intentionally planted defects. The competition runs as four levels, in order:
  Level 1: Find the Bugs, Level 2: Trace the Cross-File Defect, Level 3: Repair
  and Side Quest, Level 4: Tests and Documentation. There is no backtracking.
- The team lead locks one of the two repository options (A or B) before Level 1.
- A level opens for a participant only when every teammate has submitted (or been
  auto-submitted) the previous level.
- Level 1 and Level 2 reports need a target file, a line range (max 25 lines), a
  category, a title, and an explanation; Level 2 locations are ordered. Evidence
  is required for borderline matches.
- Level 3 and Level 4 accept a fix artifact (.zip, .diff, .patch); the platform
  stores and inspects it and never executes participant code.

## 3. Scoring (provisional, frozen before the event)
- Main score: functional tests 50%, code review 30%, evidence/report quality 20%.
- Verified CTF flags award bonus points, capped at 100 points total per team.
- Claimed severity is informational; points come from the ground truth.
- Definitively invalid reports may carry a small capped penalty, applied only
  at finalization. Plausible but unmatched reports go to human review.
- Tie-breakers: total score, then fewer invalid reports, then earlier last
  accepted finding.

## 4. Conduct and scope
- Attack ONLY the provided challenge application on your own machine.
- Attacking the platform, the venue network, other teams, or any external
  system is prohibited and grounds for disqualification.
- Do not share findings, code, or flags between teams. Screenshots of the
  challenge and external AI tools are prohibited for the main task.
- Feedback on reports is hidden until results are released; probing the
  evaluation with template reports is a violation.

## 5. Appeals
- After results are released, teams may dispute any result through the
  platform within the announced window. Resolutions are final.

## 6. Platform security safe harbor
- Found a vulnerability in the platform itself? Report it privately to the
  organizers immediately. Good-faith reports are welcomed and will not be
  penalized.
"""


def find_line(path: Path, pattern: str) -> int | None:
    rx = re.compile(pattern)
    for i, line in enumerate(path.read_text().splitlines(), start=1):
        if rx.search(line):
            return i
    return None


def anchor_hash(path: Path, lineno: int) -> str:
    lines = path.read_text().splitlines()
    window = "\n".join(lines[max(0, lineno - 2) : lineno + 1])
    return hashlib.sha256(window.encode()).hexdigest()


def _gt_anchor_alignment(base_dir: Path, bugs: list) -> tuple[int, int]:
    """Re-validate manifest GT primary anchors against the tree about to be served.

    Manifest bugs carry pre-resolved 3-line locations whose anchor hashes were
    resolved against the generated injected tree at build time: the hash covers
    the stored [line_start, line_end] window, centered on the defective line.
    This recomputes each primary anchor hash against the participant tree
    seeding is about to ingest, so a clean-source tree (the default when
    MARINA_CHALLENGE_DIR / MARINA_CHALLENGE_DIR_B are unset) is detected instead
    of silently scoring participants against coordinates for files they never
    see. Returns (matched, checked); only primary anchors with a resolved line
    range and hash are checked.
    """
    matched = checked = 0
    for bug in bugs:
        for loc in bug["locations"]:
            if not loc.get("primary") or loc.get("line_start") is None or not loc.get("anchor_hash"):
                continue
            checked += 1
            path = base_dir / loc["file_path"]
            if not path.is_file():
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            # Same 3-line window anchor_hash() hashes, expressed through the
            # stored range (line_start is the defective line minus one).
            window = "\n".join(lines[max(0, int(loc["line_start"]) - 1) : int(loc["line_end"])])
            if hashlib.sha256(window.encode()).hexdigest() == loc["anchor_hash"]:
                matched += 1
    return matched, checked


def _warn_on_unplanted_challenge_trees() -> None:
    """Warn when a served participant tree does not carry the planted defects.

    The GT manifests describe the generated injected trees. Seeding with the
    clean sources (default env) gives participants a defect-free app while the
    GT coordinates reference injected-tree lines, so a live event would have
    nothing to find. The warning never blocks seeding: dev/test profiles
    legitimately seed clean trees.
    """
    for label, base_dir, bugs in (
        ("option A", CHALLENGE_DIR, GT_BUGS),
        ("option B", CHALLENGE_DIR_B, GT_BUGS_B),
    ):
        matched, checked = _gt_anchor_alignment(base_dir, bugs)
        if checked and matched < checked:
            print(
                f"WARNING: {label}: only {matched}/{checked} ground-truth anchors resolve in the served "
                f"participant tree ({base_dir.name}); it does not carry the planted defects. For a live "
                "event, point MARINA_CHALLENGE_DIR / MARINA_CHALLENGE_DIR_B at the generated injected "
                "trees so participants hunt the defects the GT coordinates describe (dev/test seeding of "
                "the clean sources is fine)."
            )


def _target_db_name(app_url: str | None = None) -> str:
    """Database name from the effective app connection URL, without query parameters."""
    url = app_url or settings.database_url_app
    name = (url.rsplit("/", 1)[-1] or "").lower()
    return name.split("?")[0]


def _is_dev_db_name(name: str) -> bool:
    """Heuristic: does the database name look like a dev/test database?"""
    return name in ("bughunt", "bughunt_test") or name.endswith(("_test", "_dev")) or "scratch" in name


def _is_dev_environment() -> bool:
    """F-D-06/07: a production ENVIRONMENT is a hard stop for seed/reset.

    Demo credentials must never reach a real deployment, so this cannot be
    overridden with the ALLOW_DEV_* flags.
    """
    return settings.environment.strip().lower() != "production"


def _is_dev_reset_target(app_url: str | None = None) -> bool:
    """F-D-06/07: refuse a destructive reset on a production-looking database."""
    if not _is_dev_environment():
        return False
    if os.environ.get("ALLOW_DEV_RESET") == "1":
        return True
    return _is_dev_db_name(_target_db_name(app_url))


def _is_dev_seed_target(app_url: str | None = None) -> bool:
    """DB-5: plain seeding also refuses production targets.

    The seed writes known dev-only credentials, so it needs the same guard as
    the reset. ALLOW_DEV_RESET implies seed permission because --reset seeds
    after clearing, so one flag is enough to run it end to end.
    """
    if not _is_dev_environment():
        return False
    if os.environ.get("ALLOW_DEV_SEED") == "1" or os.environ.get("ALLOW_DEV_RESET") == "1":
        return True
    return _is_dev_db_name(_target_db_name(app_url))


# REM-002 Wave 1: the gt and privileged-admin URLs are no longer shared
# Settings fields. Resolution order for both: explicit ``main()`` parameter >
# environment (DATABASE_URL_GT / DATABASE_URL_ADMIN, the operator path) >
# derivation from the effective app URL (same cluster, same database, with
# the dev seed credentials from scripts/dev_db.sh). The derivation keeps a
# bare `python seed.py` and in-process test reseeds working exactly as the
# pre-split defaults did, while never embedding a second hardcoded host.
# REM-002 Wave 3 identity note: the derived GT credential is the GT-AUTHORING
# role (SELECT/INSERT/UPDATE on the five authoring tables incl. gt_revisions,
# which only this operator workflow writes at the GT layer). The legacy
# gt_admin still works when passed explicitly via DATABASE_URL_GT (frozen
# until the Wave 5 revocation).
_SEED_GT_USERINFO = "gt_author:gt_author_dev"
_SEED_ADMIN_USERINFO = "pgadmin"


def _derive_url(app_url: str, userinfo: str) -> str:
    """Same cluster/database as the app URL, different credentials."""
    parts = urlsplit(app_url)
    host = parts.hostname or "127.0.0.1"
    netloc = f"{userinfo}@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=netloc))


def _effective_urls(
    app_url: str | None = None, gt_url: str | None = None, admin_url: str | None = None
) -> tuple[str, str, str]:
    """Resolve the effective (app, gt, admin) URLs: explicit param > env > derived."""
    app = app_url or settings.database_url_app
    gt = gt_url or os.environ.get("DATABASE_URL_GT") or _derive_url(app, _SEED_GT_USERINFO)
    admin = admin_url or os.environ.get("DATABASE_URL_ADMIN") or _derive_url(app, _SEED_ADMIN_USERINFO)
    return app, gt, admin


# F-D-06/07 (DB-5): privileged (database-owner) engine, materialized lazily and
# used ONLY by the --reset path. The runtime API/worker processes never import
# it; keeping the engine here (not in app/db.py or app/db_gt.py) keeps the
# owner credential out of every runtime module.
_admin_engine: Engine | None = None
_admin_engine_url: str | None = None
_admin_session_factory = None


@contextmanager
def _admin_session(admin_url: str | None = None):
    """Yield a session on the privileged owner connection (DATABASE_URL_ADMIN).

    --reset uses this for the TRUNCATE statements and the append-only audit
    cleanup: the app_api role must not hold TRUNCATE (F-D-06/07), and no
    runtime role may DELETE from audit.entries. The URL comes from the
    explicit ``admin_url`` parameter (tests/scripts) or the env/default
    resolution in ``_effective_urls``.
    """
    global _admin_engine, _admin_engine_url, _admin_session_factory
    url = admin_url or _effective_urls()[2]
    if _admin_engine is None or _admin_engine_url != url:
        _admin_engine = create_engine(url, pool_pre_ping=True)
        _admin_engine_url = url
        _admin_session_factory = sessionmaker(bind=_admin_engine, expire_on_commit=False, autoflush=False)
    s = _admin_session_factory()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def main(
    reset: bool = False,
    *,
    app_url: str | None = None,
    gt_url: str | None = None,
    admin_url: str | None = None,
) -> None:
    """Seed demo data. Explicit URL params override the environment; the
    environment remains the default for operators (REM-002 Wave 1: the test
    suite seeds with explicit params so the pytest process never carries GT
    env vars). Seeding semantics are unchanged.
    """
    # DB-5: seed.py writes known dev-only demo credentials, so both entry
    # points refuse production-looking targets. The reset guard runs first so
    # a --reset refusal names the reset flag.
    if reset and not _is_dev_reset_target(app_url):
        raise SystemExit("refusing to reset: target is not a dev/test database (set ALLOW_DEV_RESET=1 to override)")
    if not _is_dev_seed_target(app_url):
        raise SystemExit("refusing to seed: target is not a dev/test database (set ALLOW_DEV_SEED=1 to override)")
    # REM-002 Wave 1: the gt engine is initialized EXPLICITLY for this
    # process (application_name=bughunt-seed) from the effective gt URL —
    # no ambient lazy engine anymore.
    _, effective_gt_url, effective_admin_url = _effective_urls(app_url, gt_url, admin_url)
    init_gt_engine(effective_gt_url, "bughunt-seed")
    if reset:
        with _admin_session(effective_admin_url) as s:
            # Migration 0023 rejects TRUNCATE on the score ledger for every
            # session, including the owner, so the reset bypasses it
            # explicitly. session_replication_role is a superuser-only
            # parameter (non-superuser roles cannot set it) and SET LOCAL
            # reverts at the end of this transaction, so the bypass is scoped
            # to exactly these re-provisioning statements. It must cover the
            # whole transaction: the workspace TRUNCATE's CASCADE transitively
            # includes the ledger (workspace_state <- submissions, and the
            # ledger references submissions), which would otherwise fire the
            # guard from the CASCADE itself.
            s.execute(text("SET LOCAL session_replication_role = replica"))
            for stmt in (
                # v3.6 execution plane (migration 0019): clear volatile
                # execution/artifact/advisory state so suites are isolated
                # (artifact_objects is content-addressed; a leaked tampered row
                # would otherwise poison every later run of the same digest),
                # then re-provision the seeded reference rows below.
                "TRUNCATE app.challenge_commands, app.execution_sessions, app.execution_jobs, "
                "app.execution_leases, app.execution_results, app.execution_job_events, "
                "app.execution_provenance, app.execution_output_index, app.artifact_objects, "
                "app.artifact_manifests, app.artifact_materializations, app.judging_passes, "
                "app.judging_verdicts, app.execution_capacity_state, app.advisory_jobs, "
                "app.advisory_budget, app.advisory_provider_registry, "
                "app.execution_worker_capabilities, app.toolchain_profiles CASCADE",
                # v3.6 workspace tables reference teams/events/submissions and
                # must clear before them (migration 0017_workspace_tables.sql). TRUNCATE, not
                # DELETE: workspace_receipts/workspace_revisions are append-only
                # (row-level triggers reject DELETE), and a seed reset is a
                # wholesale re-provision, not an event-time mutation. The
                # CASCADE reaches submissions and, through them, the score
                # ledger (see the bypass note above).
                "TRUNCATE app.workspace_state, app.workspace_revisions, app.workspace_receipts, "
                "app.workspace_snapshots CASCADE",
                # F-D-06/07 (DB-5): audit.entries is append-only for every
                # runtime role (INSERT/SELECT grants only) and was never cleared
                # before, so stale rows accumulated and could break audit_verify
                # (the HMAC chain is keyed by the current JWT_SECRET). The
                # privileged connection clears it and restarts the seq counter
                # so re-seeded chains start from seq 1.
                "TRUNCATE audit.entries RESTART IDENTITY",
                # entries_seq is a standalone sequence (not OWNED BY the
                # column), so TRUNCATE ... RESTART IDENTITY alone does not
                # restart it; reset it explicitly.
                "ALTER SEQUENCE audit.entries_seq RESTART WITH 1",
                # The explicit ledger truncation keeps the intent visible even
                # though the CASCADE above usually already includes it.
                "TRUNCATE app.score_ledger_entries RESTART IDENTITY CASCADE",
                # 0036: authored side-quest revisions are append-only for every
                # runtime role (the row trigger rejects DELETE), so the reset
                # clears them here under the same replica-role bypass the
                # append-only ledger uses. Referenced rows (events, stages,
                # users) are deleted later in the app-role pass.
                "DELETE FROM app.sidequest_revisions",
                # REM-002 Wave 3: the gt ground-truth DELETEs run on THIS
                # privileged owner connection, not on the gt_author session
                # below — the authoring role deliberately holds no DELETE and
                # cannot see gt_test_cases at all (DB_ROLE_MATRIX.md), so a
                # wholesale re-provision needs the owner. Children before
                # parents (FKs: aliases/locations/test_cases -> gt_bugs).
                "DELETE FROM gt.gt_aliases",
                "DELETE FROM gt.gt_locations",
                "DELETE FROM gt.gt_test_cases",
                "DELETE FROM gt.gt_bugs",
                "DELETE FROM gt.gt_flags",
                "DELETE FROM gt.gt_revisions",
            ):
                s.execute(text(stmt))
        # The reset now spans two transactions (privileged TRUNCATEs + gt
        # DELETEs above, then the app DELETEs here) instead of three: the
        # privileged statements must not run on the runtime roles, and the
        # roles cannot share a transaction. The gt re-inserts below run on the
        # gt_author session (its actual write set). A crash mid-reset leaves a
        # partially cleared dev database; recovery is simply running --reset
        # again.
        # PR #71 review finding 2 (P1): the app DELETEs run on the privileged
        # owner session too. The list clears app.users, app.sessions and
        # app.refresh_tokens, and the participant runtime role (app_api) no
        # longer holds DELETE/INSERT there — a wholesale re-provision is an
        # operator action, never a participant-code path, so the owner
        # connection is the honest credential for it (same reasoning as the
        # TRUNCATEs above).
        # DB-4 (migration 0030, constraint hardening): gt.gt_revisions carries
        # an ON DELETE RESTRICT FK to app.challenge_versions, so the gt rows
        # MUST clear before the app rows they reference — which this order
        # guarantees, because the privileged gt DELETEs commit in the first
        # transaction while app.challenge_versions is deleted in the second.
        # Deleting gt first is also safe in the other direction: no app table
        # carries an FK into gt.*.
        with _admin_session(effective_admin_url) as s:
            for stmt in (
                "DELETE FROM app.execution_workers",
                "INSERT INTO app.execution_workers (worker_id, vm_role, compute_state, execution_slots, no_inference_attested) "
                "VALUES ('fallback-vm', 'fallback', 'enrolled', 1, true) "
                "ON CONFLICT (worker_id) DO NOTHING",
                "INSERT INTO app.toolchain_profiles (toolchain_profile_id, toolchain_id, architecture, hardware_class, status, config_digest) "
                "VALUES ('node20', 'node20', 'x86_64', 'fallback-vm', 'draft', ''), "
                "('python312', 'python312', 'x86_64', 'fallback-vm', 'draft', '') "
                "ON CONFLICT (toolchain_profile_id) DO NOTHING",
                "DELETE FROM app.submission_artifacts",
                # AUD-002: per-ticket L3/L4 test outcomes reference
                # submissions/teams/stages and must clear before them.
                "DELETE FROM app.level_ticket_results",
                "DELETE FROM app.level_drafts",
                "DELETE FROM app.participant_progress",
                "DELETE FROM app.participant_pointers",
                "DELETE FROM app.team_repo_choices",
                "DELETE FROM app.repo_options",
                "DELETE FROM app.award_claims",
                "DELETE FROM app.reviews",
                "DELETE FROM app.review_items",
                "DELETE FROM app.disputes",
                "DELETE FROM app.submission_flag_results",
                "DELETE FROM app.submission_ticket_results",
                "DELETE FROM app.submission_scores",
                "DELETE FROM app.runner_evaluations",
                "DELETE FROM app.submissions",
                "DELETE FROM app.drafts",
                "DELETE FROM app.jobs",
                "DELETE FROM app.outbox_events",
                "DELETE FROM app.leaderboard_snapshots",
                "DELETE FROM app.assignments",
                "DELETE FROM app.challenge_file_lines",
                "DELETE FROM app.challenge_files",
                "DELETE FROM app.stage_transitions",
                "DELETE FROM app.time_adjustments",
                "DELETE FROM app.warnings",
                "DELETE FROM app.incidents",
                "DELETE FROM app.stages",
                "DELETE FROM app.team_members",
                "DELETE FROM app.teams",
                "DELETE FROM app.acceptances",
                "DELETE FROM app.refresh_tokens",
                "DELETE FROM app.sessions",
                "DELETE FROM app.announcements",
                "DELETE FROM app.exports",
                "DELETE FROM app.event_config_revisions",
                "DELETE FROM app.users",
                "DELETE FROM app.readiness_items",
                "DELETE FROM app.rules_documents",
                "DELETE FROM app.challenge_versions",
                "DELETE FROM app.events",
                "DELETE FROM app.tenants",
            ):
                s.execute(text(stmt))
        # (the gt DELETEs already ran on the privileged owner connection in
        # the first reset transaction above — REM-002 Wave 3: gt_author holds
        # no DELETE, so this gt_session block only ever INSERTs below)
        print("existing data cleared")

    now = datetime.now(UTC)
    # PR #71 review finding 2 (P1): the app-side seeding transaction runs on
    # the privileged owner session. It INSERTs app.users rows (staff and
    # participants), and the participant runtime role (app_api) must no longer
    # be able to INSERT users — an attacker with SQL execution through the
    # participant service could otherwise mint a staff account with a known
    # password. Account provisioning is a staff/operator action in the live
    # system (auth.staff_router on admin_api, admin.py user management), so
    # the seed — the operator form of the same action — uses the owner
    # credential. Keeping ONE transaction preserves the original all-or-
    # nothing seeding semantics (tenants/users/events/teams commit together).
    with _admin_session(effective_admin_url) as s:
        tenant_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.tenants (id, slug, name) VALUES (CAST(:i AS uuid), 'sdc-vitb', 'Software Development Club, VIT Bhopal University')"
            ),
            {"i": tenant_id},
        )

        users = {}
        for email, name, role in [
            ("admin@example.com", "Platform Admin", "admin"),
            ("organizer@example.com", "Kalpesh Parashar", "organizer"),
            ("organizer2@example.com", "Aashish Prasad", "organizer"),
            ("reviewer1@example.com", "Reviewer One", "reviewer"),
            ("reviewer2@example.com", "Reviewer Two", "reviewer"),
        ]:
            uid = str(uuid7())
            users[email] = uid
            s.execute(
                text(
                    "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :e, :n, :r, :p)"
                ),
                {
                    "i": uid,
                    "t": tenant_id,
                    "e": email,
                    "n": name,
                    "r": role,
                    "p": _password_hash(),
                },
            )

        event_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.events (id, tenant_id, slug, name, status, timezone, duration_minutes, "
                "max_participants, max_teams, rules_version, config) VALUES "
                "(CAST(:i AS uuid), CAST(:t AS uuid), 'fall-back-2026', 'Fall Back - Full-Stack Software Debugging Challenge', "
                "'configured', 'Asia/Kolkata', 180, 50, 12, 1, CAST(:c AS jsonb))"
            ),
            {"i": event_id, "t": tenant_id, "c": json.dumps(EVENT_CONFIG)},
        )
        s.execute(
            text(
                "INSERT INTO app.rules_documents (id, event_id, version, body_md, content_hash, frozen_at) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 1, :b, :h, now())"
            ),
            {"i": str(uuid7()), "e": event_id, "b": RULES_MD, "h": hashlib.sha256(RULES_MD.encode()).hexdigest()},
        )
        # Readiness items (REM-002 Wave 5): every item seeds state='unchecked'
        # (the column default) — gt_process_split deliberately so. It is an
        # EVIDENCE-DERIVED item, not an operator attestation (SPEC section 8):
        # the note names the command whose report is the only acceptable
        # evidence. The pre-existing readiness PUT endpoint permits manual
        # state changes by framework design (admin.py, staff-owned); the
        # derivation policy for THIS item is documented in its note and in
        # docs/implementation/REM-002/OPERATIONS.md.
        for key, label, owner, note in [
            ("load_test_50", "Load test at the approved cap passes thresholds", "infrastructure lead", None),
            ("gt_isolation", "app_api cannot read gt (tested with the real role)", "application lead", None),
            (
                "gt_process_split",
                "GT process split verified by evidence: run scripts/verify_split.py in the deployment "
                "environment — participant API holds no GT credential and no EVALUATOR_SPLIT bypass (REM-002)",
                "application lead",
                "DERIVED ITEM (REM-002 SPEC section 8): requires evidence, not operator attestation. "
                "Run `python3 scripts/verify_split.py` FROM THE DEPLOYMENT ENVIRONMENT (PGHOST/PGPORT/"
                "PGDATABASE + per-role passwords exported): every check must PASS and the DB role-matrix "
                "check may not SKIP. Attach the generated docs/implementation/REM-002/EVIDENCE.md before "
                "checking this item; it must remain unchecked while any check FAILs or SKIPs. The manual "
                "readiness state endpoint exists by pre-existing framework design — policy forbids using "
                "it to mark this item checked without attached verify_split evidence.",
            ),
            ("backup_restore", "Backup/restore rehearsal completed and measured", "infrastructure lead", None),
            ("pen_test", "Security review completed; high/critical closed", "application lead", None),
            (
                "challenge_audit",
                "Two independent reviewers certified the challenge (unplanned defects)",
                "review lead",
                None,
            ),
            ("dry_run", "Full dry run with real users on the venue network", "event lead", None),
            ("rules_published", "Rules, privacy notice and consent flows published", "organizer", None),
            ("runbooks", "Event-day runbook rehearsed; roles assigned", "event lead", None),
        ]:
            s.execute(
                text(
                    "INSERT INTO app.readiness_items (id, event_id, key, label, owner, note) VALUES (CAST(:i AS uuid), CAST(:e AS uuid), :k, :l, :o, :n)"
                ),
                {"i": str(uuid7()), "e": event_id, "k": key, "l": label, "o": owner, "n": note},
            )

        stage_id = str(uuid7())
        rsh = (
            "sha256:"
            + hashlib.sha256(json.dumps(STAGE_CONFIG, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        )
        s.execute(
            text(
                "INSERT INTO app.stages (id, event_id, name, kind, ordinal, status, config, rule_set_hash) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'Fall Back Main Challenge', 'main', 1, 'draft', CAST(:c AS jsonb), :rsh)"
            ),
            {"i": stage_id, "e": event_id, "c": json.dumps(STAGE_CONFIG), "rsh": rsh},
        )

        # --- challenge version from challenge-app/ --------------------------------
        challenge_id = str(uuid7())
        instructions = Path(CHALLENGE_DIR / "README.md").read_text()
        # The Option A slug stays "papyrus" as a stable internal identifier:
        # existing assignments, ground truth and tests reference it, and the
        # The clean Option B tree already owns the "marina" slug.
        s.execute(
            text(
                "INSERT INTO app.challenge_versions (id, event_id, slug, title, version, instructions_md) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'papyrus', 'Marina - Campus Notes (challenge edition)', 1, :inst)"
            ),
            {"i": challenge_id, "e": event_id, "inst": instructions},
        )
        _ingest_challenge(s, challenge_id, CHALLENGE_DIR, PARTICIPANT_FILES)
        s.execute(
            text(
                "UPDATE app.challenge_versions SET status='published', content_hash=:h, frozen_at=now(), published_at=now() WHERE id = CAST(:i AS uuid)"
            ),
            {
                "h": "sha256:" + hashlib.sha256(json.dumps(list(PARTICIPANT_FILES)).encode()).hexdigest(),
                "i": challenge_id,
            },
        )
        s.execute(
            text(
                "INSERT INTO app.assignments (id, event_id, stage_id, challenge_version_id, repo_url) VALUES "
                "(CAST(:i AS uuid), CAST(:e AS uuid), CAST(:s AS uuid), CAST(:c AS uuid), :repo)"
            ),
            {"i": str(uuid7()), "e": event_id, "s": stage_id, "c": challenge_id, "repo": None},
        )

        # --- four-level flow: repo options and level stages -----------------------
        # Option B challenge version (Marina FastAPI tree; clean source by
        # default, or the generated injected tree via MARINA_CHALLENGE_DIR_B).
        challenge_b_id = str(uuid7())
        instructions_b = Path(CHALLENGE_DIR_B / "README.md").read_text()
        s.execute(
            text(
                "INSERT INTO app.challenge_versions (id, event_id, slug, title, version, instructions_md) "
                "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'marina', 'Marina - Campus Notes (FastAPI edition)', 1, :inst)"
            ),
            {"i": challenge_b_id, "e": event_id, "inst": instructions_b},
        )
        _ingest_challenge(s, challenge_b_id, CHALLENGE_DIR_B, PARTICIPANT_FILES_B)
        s.execute(
            text(
                "UPDATE app.challenge_versions SET status='published', content_hash=:h, frozen_at=now(), published_at=now() WHERE id = CAST(:i AS uuid)"
            ),
            {
                "h": "sha256:" + hashlib.sha256(json.dumps(list(PARTICIPANT_FILES_B)).encode()).hexdigest(),
                "i": challenge_b_id,
            },
        )
        s.execute(
            text("UPDATE app.challenge_versions SET instructions_md = :inst WHERE id = CAST(:i AS uuid)"),
            {"inst": Path(CHALLENGE_DIR / "README.md").read_text(), "i": challenge_id},
        )
        for key, label, desc, cv_id in [
            (
                "A",
                "Option A: Marina (Node/Express + SQLite)",
                "MERN-style Node/Express campus notes app with the common frontend.",
                challenge_id,
            ),
            (
                "B",
                "Option B: Marina (FastAPI + SQLite)",
                "nginx + FastAPI + SQLite campus notes app with the same frontend.",
                challenge_b_id,
            ),
        ]:
            s.execute(
                text(
                    "INSERT INTO app.repo_options (id, event_id, option_key, label, description, challenge_version_id) "
                    "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), :k, :l, :d, CAST(:cv AS uuid))"
                ),
                {"i": str(uuid7()), "e": event_id, "k": key, "l": label, "d": desc, "cv": cv_id},
            )
        level_stage_ids = {}
        for n in range(1, 5):
            status, start_off, dur = LEVEL_WINDOWS[n]
            cfg = {
                "explain_title": LEVEL_NAMES[n],
                "explain_md": LEVEL_EXPLAIN_MD[n],
                # Level 3-only workspace materials, returned only by the
                # gate-checked workspace entry (never by the explain read).
                "workspace_brief_md": _level3_workspace_brief() if n == 3 else None,
                "max_span": 25,
                "max_flags_per_level": 12,
                # Stage ceilings come from the generated manifest: levels 1 and 2
                # sum their own award units; levels 3 and 4 score the repair set
                # (expansion spec 8.5). CTF bonuses accumulate outside this score.
                "max_points": _level_max_points(n),
                # AUD-002: levels 3 and 4 freeze the per-ticket award units
                # (ticket -> base points) into the stage config. This is the
                # runtime source of truth for app.award_units (the gt schema
                # carries no ticket column); the mapping sums to max_points.
                "repair_tickets": _repair_ticket_points() if n in (3, 4) else None,
                "feedback_mode": "hidden",
                "leaderboard_mode": "hidden",
            }
            starts = now + timedelta(minutes=start_off) if start_off is not None else None
            ends = (starts + timedelta(minutes=dur)) if dur is not None and starts is not None else None
            lid = str(uuid7())
            level_stage_ids[n] = lid
            s.execute(
                text(
                    "INSERT INTO app.stages (id, event_id, name, kind, ordinal, status, starts_at, ends_at, grace_seconds, config, rule_set_hash) "
                    "VALUES (CAST(:i AS uuid), CAST(:e AS uuid), :name, 'level', :n, :status, :starts, :ends, 3, CAST(:c AS jsonb), :rsh)"
                ),
                {
                    "i": lid,
                    "e": event_id,
                    "name": LEVEL_NAMES[n],
                    "n": n,
                    "status": status,
                    "starts": starts,
                    "ends": ends,
                    "c": json.dumps(cfg),
                    "rsh": "sha256:"
                    + hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                },
            )

        # --- teams and registered participants -----------------------------------
        teams = {}
        for team_name, member_emails in [
            (
                "Team Lambda",
                ["p1.team1@example.com", "p2.team1@example.com", "p3.team1@example.com", "p4.team1@example.com"],
            ),
            (
                "Team Vector",
                [
                    "p1.team2@example.com",
                    "p2.team2@example.com",
                    "p3.team2@example.com",
                    "p4.team2@example.com",
                    "p5.team2@example.com",
                ],
            ),
        ]:
            team_id = str(uuid7())
            join_code = secrets.token_hex(4).upper()
            teams[team_name] = team_id
            s.execute(
                text(
                    "INSERT INTO app.teams (id, event_id, name, join_code) VALUES (CAST(:i AS uuid), CAST(:e AS uuid), :n, :jc)"
                ),
                {"i": team_id, "e": event_id, "n": team_name, "jc": join_code},
            )
            for idx, email in enumerate(member_emails):
                uid = str(uuid7())
                users[email] = uid
                s.execute(
                    text(
                        "INSERT INTO app.users (id, tenant_id, email, name, role, password_hash) VALUES (CAST(:i AS uuid), CAST(:t AS uuid), :e, :n, 'participant', :p)"
                    ),
                    {
                        "i": uid,
                        "t": tenant_id,
                        "e": email,
                        "n": email.split("@")[0].replace(".", " ").title(),
                        "p": _password_hash(),
                    },
                )
                s.execute(
                    text(
                        "INSERT INTO app.team_members (id, team_id, user_id, is_lead) VALUES (CAST(:i AS uuid), CAST(:t AS uuid), CAST(:u AS uuid), :lead)"
                    ),
                    {"i": str(uuid7()), "t": team_id, "u": uid, "lead": idx == 0},
                )

        s.execute(
            text(
                "INSERT INTO app.announcements (id, event_id, severity, body, created_by) VALUES (CAST(:i AS uuid), CAST(:e AS uuid), 'info', :b, CAST(:u AS uuid))"
            ),
            {
                "i": str(uuid7()),
                "e": event_id,
                "b": "Welcome to Fall Back! Set up your environment before the briefing ends.",
                "u": users["organizer@example.com"],
            },
        )
        # initialize the four-level progression for every participant
        for email, uid in users.items():
            if email.endswith("@example.com") and email.startswith("p"):
                init_participant_flow(s, event_id, uid)

        audit_write(
            s,
            actor_id=None,
            actor_role="system",
            action="seed.completed",
            entity_type="event",
            entity_id=event_id,
            request_id="seed",
            details={"users": len(users), "teams": len(teams)},
        )

    _warn_on_unplanted_challenge_trees()
    with gt_session() as g:
        _seed_ground_truth(g, challenge_id, CHALLENGE_DIR, GT_BUGS, list(GT_FLAGS) + list(SIDEQUEST_FLAGS))
        _seed_ground_truth(g, challenge_b_id, CHALLENGE_DIR_B, GT_BUGS_B, GT_FLAGS_B)
        g.execute(
            text(
                "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) VALUES (CAST(:i AS uuid), CAST(:c AS uuid), 1, 'initial seed', CAST(:p AS jsonb))"
            ),
            {
                "i": str(uuid7()),
                "c": challenge_id,
                "p": json.dumps(
                    {
                        "bugs": [b["code"] for b in GT_BUGS],
                        "flags": [f[0] for f in GT_FLAGS] + [f["flag_key"] for f in SIDEQUEST_FLAGS],
                        "levels": sorted({b["level"] for b in GT_BUGS}),
                    }
                ),
            },
        )
        g.execute(
            text(
                "INSERT INTO gt.gt_revisions (id, challenge_version_id, revision_no, reason, payload) VALUES (CAST(:i AS uuid), CAST(:c AS uuid), 1, 'initial seed (option B)', CAST(:p AS jsonb))"
            ),
            {
                "i": str(uuid7()),
                "c": challenge_b_id,
                "p": json.dumps(
                    {
                        "bugs": [b["code"] for b in GT_BUGS_B],
                        "flags": [f["flag_key"] if isinstance(f, dict) else f[0] for f in GT_FLAGS_B],
                        "levels": sorted({int(b["level"]) for b in GT_BUGS_B}),
                    }
                ),
            },
        )

    print("seed complete:")
    print(f"  event fall-back-2026, stage {stage_id[:8]}, challenge marina ({len(PARTICIPANT_FILES)} files)")
    print(
        f"  option B marina ({len(PARTICIPANT_FILES_B)} files from {CHALLENGE_DIR_B.name}), four level stages (synthetic windows)"
    )
    option_a_points = sum(b["points"] for b in GT_BUGS)
    print(
        f"  ground truth: option A {len(GT_BUGS)} level-scoped bugs ({option_a_points} pts, "
        f"max_points L1={_level_max_points(1)} L2={_level_max_points(2)} L3={_level_max_points(3)} L4={_level_max_points(4)}), "
        f"option B: {len(GT_BUGS_B)} planted bugs ({sum(b['points'] for b in GT_BUGS_B)} pts), "
        f"{len(GT_FLAGS) + len(SIDEQUEST_FLAGS)} flags for option A (incl. {len(SIDEQUEST_FLAGS)} side quests), "
        f"{len(GT_FLAGS_B)} flags for option B"
    )
    print("  staff: admin@ / organizer@ / reviewer1@ / reviewer2@ example.com - password Dev-only!Passw0rd!")
    print(
        "  participants: p1..p4.team1@ / p1..p5.team2@ example.com - password Dev-only!Passw0rd! (first member is the team lead)"
    )


def _lang(rel: str) -> str:
    ext = rel.rsplit(".", 1)[-1]
    return {
        "js": "javascript",
        "html": "html",
        "css": "css",
        "json": "json",
        "md": "markdown",
        "py": "python",
        "sql": "sql",
    }.get(ext, "text")


def _ingest_challenge(app_session_, challenge_id: str, base_dir: Path, files: list[str]) -> int:
    """Insert participant-visible files and the search line index for one challenge version.

    Both inserts are batched (one executemany per table). The per-file and
    per-line round trips used to dominate the per-test reset; batching keeps
    the exact same rows while cutting thousands of network round trips.
    """
    file_rows = []
    line_index = []
    for rel in files:
        path = base_dir / rel
        content = path.read_text()
        sha = hashlib.sha256(content.encode()).hexdigest()
        file_rows.append(
            {
                "i": str(uuid7()),
                "c": challenge_id,
                "p": rel,
                "lang": _lang(rel),
                "content": content,
                "sha": sha,
                "size": len(content.encode()),
                "lines": content.count("\n") + 1,
            }
        )
        for ln, line in enumerate(content.splitlines()[:5000], start=1):
            line_index.append((rel, ln, line[:500]))
    # Guard the executemany calls so an empty tree stays a silent no-op (the
    # behaviour of the original per-row loop) instead of emitting SQLAlchemy's
    # empty-parameter-sequence deprecation warning.
    if file_rows:
        app_session_.execute(
            text(
                "INSERT INTO app.challenge_files (id, challenge_version_id, path, lang, content, sha256, size_bytes, line_count) "
                "VALUES (CAST(:i AS uuid), CAST(:c AS uuid), :p, :lang, :content, :sha, :size, :lines)"
            ),
            file_rows,
        )
    if line_index:
        app_session_.execute(
            text(
                "INSERT INTO app.challenge_file_lines (id, challenge_version_id, path, line_number, line_text) VALUES (CAST(:i AS uuid), CAST(:c AS uuid), :p, :ln, :lt)"
            ),
            [{"i": str(uuid7()), "c": challenge_id, "p": rel, "ln": ln, "lt": txt} for rel, ln, txt in line_index],
        )
    return len(line_index)


def _bug_to_dict(bug) -> dict:
    """Legacy tuple fixtures (option B) normalize into the manifest shape."""
    if isinstance(bug, dict):
        return bug
    code, filename, pattern, title, severity, category, points, rcg, explanation, aliases, extra_locs = bug
    locations = [{"file_path": filename, "pattern": pattern, "primary": True}]
    locations += [{"file_path": f, "pattern": p, "primary": bool(prim)} for f, p, prim in extra_locs]
    return {
        "code": code,
        "level": None,
        "title": title,
        "severity": severity,
        "category": category,
        "points": points,
        "root_cause_group": rcg,
        "explanation": explanation,
        "aliases": aliases,
        "locations": locations,
    }


def _seed_ground_truth(gt_session_, challenge_id: str, base_dir: Path, bugs: list, flags: list) -> None:
    """Insert the sealed ground truth for one challenge version (gt schema only).

    Manifest bugs carry level-scoped, already-resolved 3-line locations and
    anchor hashes; legacy tuple fixtures resolve their pattern here. A pattern
    that cannot be resolved is a hard failure: skipping it would silently
    create an unmatchable award unit. Option A uses pre-resolved locations and
    never takes that branch."""
    for raw in bugs:
        bug = _bug_to_dict(raw)
        bug_id = str(uuid7())
        gt_session_.execute(
            text(
                "INSERT INTO gt.gt_bugs (id, challenge_version_id, code, title, severity, category, points, "
                "root_cause_group, explanation, level, ticket) VALUES (CAST(:i AS uuid), CAST(:c AS uuid), :code, :t, :sev, :cat, :pts, :rcg, :expl, :lvl, :ticket)"
            ),
            {
                "i": bug_id,
                "c": challenge_id,
                "code": bug["code"],
                "t": bug["title"],
                "sev": bug["severity"],
                "cat": bug["category"],
                "pts": bug["points"],
                "rcg": bug["root_cause_group"],
                "expl": bug["explanation"],
                "lvl": bug.get("level"),
                # Manifest bugs carry the repair-set ticket id that Levels 3/4
                # score (expansion spec 6.1); legacy tuple fixtures have none.
                "ticket": bug.get("ticket"),
            },
        )
        for loc in bug["locations"]:
            if loc.get("line_start") is not None:
                ls, le, ah = int(loc["line_start"]), int(loc["line_end"]), loc.get("anchor_hash")
            else:
                path = base_dir / loc["file_path"]
                lineno = find_line(path, loc["pattern"])
                if lineno is None:
                    raise SystemExit(
                        f"ground-truth anchor miss for {bug['code']} in {loc['file_path']}: "
                        f"pattern {loc['pattern']!r} matched no line under {base_dir}"
                    )
                ls, le, ah = max(1, lineno - 1), lineno + 1, anchor_hash(path, lineno)
            gt_session_.execute(
                text(
                    "INSERT INTO gt.gt_locations (id, bug_id, file_path, line_start, line_end, is_primary, anchor_hash) VALUES (CAST(:i AS uuid), CAST(:b AS uuid), :fp, :ls, :le, :prim, :ah)"
                ),
                {
                    "i": str(uuid7()),
                    "b": bug_id,
                    "fp": loc["file_path"],
                    "ls": ls,
                    "le": le,
                    "prim": bool(loc["primary"]),
                    "ah": ah,
                },
            )
        for kw, w in bug["aliases"]:
            gt_session_.execute(
                text(
                    "INSERT INTO gt.gt_aliases (id, bug_id, keyword, weight) VALUES (CAST(:i AS uuid), CAST(:b AS uuid), :kw, :w)"
                ),
                {"i": str(uuid7()), "b": bug_id, "kw": kw, "w": w},
            )
    for flag in flags:
        if isinstance(flag, dict):
            flag_key, points, max_awards, note = (
                flag["flag_key"],
                flag["points"],
                flag["max_awards"],
                flag["position_label"],
            )
            code_hash = security.flag_code_hash(flag["plaintext"])
        else:
            flag_key, plaintext, points, max_awards, note = flag
            code_hash = security.flag_code_hash(plaintext)
        gt_session_.execute(
            text(
                "INSERT INTO gt.gt_flags (id, challenge_version_id, flag_key, code_hash, points, max_awards, position_label) VALUES (CAST(:i AS uuid), CAST(:c AS uuid), :k, :h, :p, :m, :n)"
            ),
            {
                "i": str(uuid7()),
                "c": challenge_id,
                "k": flag_key,
                "h": code_hash,
                "p": points,
                "m": max_awards,
                "n": note,
            },
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="clear existing rows first")
    args = parser.parse_args()
    main(args.reset)
