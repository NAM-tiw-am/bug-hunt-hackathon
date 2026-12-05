#!/usr/bin/env python3
"""Two-tree build pipeline for the Marina challenge (RESTRICTED).

challenge-app/ (clean, tested)  ->  challenge-app-injected/ (generated, injected)

Steps (spec 3.2):
  1. wipe + copy the reference tree
  2. apply injection-manifest.json patches in order (loud failure on drift)
  3. generate the Level 1 test-case runner, hints and repair set from the manifest
  4. run the leakage lint over the participant trees
  5. write PARTICIPANT_FILES.json for challenge-app-injected/, challenge-app/, and challenge-app-option-b/
  6. resolve anchors to line ranges + 3-line window hashes -> organizer/gt-manifest.json
  7. generate organizer/hidden_tests/ and organizer/answer-key.md
  8. generate packaging-time flag material (SQ-1..SQ-8 + FLAG-1) into the
     untracked organizer-only plaintext manifests, sync the audit-seed
     fragments in both challenge trees, build the side quest pack and write
     the HMAC hash manifest (8 quests: SQ-1..SQ-8)
  9. run the gates (npm test on both trees, hidden tests red/green)
 10. print the diff summary for the two-reviewer audit

Flag plaintexts are never committed: they are generated fresh at packaging
time (or loaded from the local manifests when present) and stay under
organizer-only custody. See docs/PACKAGING_FLAG_GENERATION.md and
scripts/flag_hygiene_lint.py, which fails when a plaintext or an encoded
fragment reaches a committed blob.

Usage: python scripts/build_marina_challenge.py [--skip-tests] [--sidequests-only]
       python scripts/build_marina_challenge.py --flags-only [--regenerate-flags]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REFERENCE = REPO / "challenge-app"
OPTION_B = REPO / "challenge-app-option-b"
OUTPUT = REPO / "challenge-app-injected"
OPTION_B_INJECTED = REPO / "challenge-app-option-b-injected"
ORGANIZER = REPO / "organizer"
FRONTEND = REPO / "frontend"
MANIFEST_PATH = ORGANIZER / "injection-manifest.json"
MANIFEST_B_PATH = ORGANIZER / "injection-manifest-option-b.json"
GT_MANIFEST_B_PATH = ORGANIZER / "gt-manifest-option-b.json"
HIDDEN_DIR_B = ORGANIZER / "hidden_tests_option_b"
BACKEND = REPO / "backend"
PLAINTEXT_MANIFEST = ORGANIZER / "sidequest-plaintext.json"
FLAG1_MANIFEST = ORGANIZER / "flag-1-plaintext.json"

TC_TEMPLATE = """"use strict";
// Generated Level 1 check {tc_id}: {title}
// Each check prints a symptom and an assertion; a failing check is a bug to
// report, not a broken test. Run all of them with: npm run tc:l1
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {{ pathToFileURL }} = require("node:url");

const APP_ROOT = path.resolve(__dirname, "..", "..", "..");
const {{ startApp, registerUser, cookieMaxAge }} = require(path.join(APP_ROOT, "test", "helpers", "http.js"));

test("{tc_id}: {title}", async () => {{
  const app = await startApp();
  try {{
{body}
  }} finally {{
    await app.close();
  }}
}});
"""

HIDDEN_TEMPLATE = """"use strict";
// Organizer-side hidden test for {ticket} ({gt_code}). Generated artifact.
// Gate: fails on the injected build, passes on the repaired reference build.
process.env.MARINA_DB = ":memory:";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {{ pathToFileURL }} = require("node:url");

const APP_ROOT = process.env.APP_ROOT;
if (!APP_ROOT) {{
  throw new Error("Set APP_ROOT to the challenge tree under test.");
}}
const {{ startApp, registerUser, cookieMaxAge }} = require(path.join(APP_ROOT, "test", "helpers", "http.js"));

test("{hidden_id}: {title}", async () => {{
  const app = await startApp();
  try {{
{body}
  }} finally {{
    await app.close();
  }}
}});
"""

PY_HTTP_TC_TEMPLATE = '''"""Generated Level 1 check {tc_id}: {title}

Each check prints a symptom and an assertion; a failing check is a bug to
report, not a broken test. Run all of them with: pytest test/cases/level1
"""

from test.helpers.http import cookie_max_age, register_user, start_app


def test_{tc_id_lower}() -> None:
    app = start_app()
    try:
{body}
    finally:
        app.close()
'''

PY_MODULE_TC_TEMPLATE = '''"""Generated Level 1 check {tc_id}: {title}

Each check prints a symptom and an assertion; a failing check is a bug to
report, not a broken test. Run all of them with: pytest test/cases/level1
"""

from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[3]


def test_{tc_id_lower}() -> None:
{body}
'''

PY_HIDDEN_HEADER = '''"""Organizer-side hidden test for {ticket} ({gt_code}). Generated artifact.

Gate: fails on the injected build, passes on the repaired reference build.
"""

import os
import sys
from pathlib import Path

APP_ROOT = Path(os.environ["APP_ROOT"]).resolve()
os.environ["MARINA_DB"] = ":memory:"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# Mirror the tree's test/conftest.py import-time setup, widened to the whole
# stdlib http family: pytest has already imported http.client etc. from the
# stdlib package, and the challenge's http package (which extends its path to
# the stdlib one) must win every later `import http.*` with a clean parent.
for _name in [k for k in sys.modules if k == "http" or k.startswith("http.")]:
    del sys.modules[_name]
import test.conftest  # noqa: F401  (import-time setup, no fixtures needed)

from test.helpers.db import open_db
from test.helpers.http import cookie_max_age, register_user, start_app


def test_{hidden_id_lower}() -> None:
    app = start_app()
    try:
{body}
    finally:
        app.close()
'''

PY_HINTS_HEADER = """# Level 1 hints

One hint per check, phrased at concept level. Hints never name a file or a
line. Match the hint number to the check number from `pytest test/cases/level1`.
"""

LINT_TOKENS = ["BUG-", "FLAG{", "answer key", "answer-key", "ground truth", "decoy patch", "root cause", "root-cause"]
# Award-unit codes and flag markers are uppercase; check them case-sensitively
# so dependency names like the `debug` package do not trip the lint.
LINT_CASE_SENSITIVE = {"BUG-", "FLAG{"}
LINT_SKIP_DIRS = {"node_modules", "data", ".git", "__pycache__", ".pytest_cache"}
HINTS_HEADER = """# Level 1 hints

One hint per check, phrased at concept level. Hints never name a file or a
line. Match the hint number to the check number from `npm run tc:l1`.
"""


NPM_BIN = shutil.which("npm") or "npm"


def fail(msg: str) -> None:
    print(f"BUILD FAILED: {msg}", file=sys.stderr)
    sys.exit(1)


def run(cmd: list[str], cwd: Path, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        fail(f"command {' '.join(cmd)} exited {proc.returncode} in {cwd}\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    return proc


def copy_tree(reference: Path = REFERENCE, output: Path = OUTPUT, *, npm_install: bool = True) -> None:
    if output.exists():
        shutil.rmtree(output)
    shutil.copytree(
        reference,
        output,
        ignore=shutil.ignore_patterns("node_modules", "data", "*.log", "__pycache__", ".pytest_cache"),
    )
    # Level 3-only workspace materials. The repo routes gate by level number,
    # so anything shipped in the participant tree is readable from Level 1;
    # these are delivered through the level-gated Level 3 brief instead
    # (organizer/l3-workspace-brief.md -> seed LEVEL_EXPLAIN_MD[3]).
    shutil.rmtree(output / "agent", ignore_errors=True)
    (output / "REPAIR_SET.md").unlink(missing_ok=True)
    if not npm_install:
        return
    # The generated tree gets its own dependency install so every gate (and
    # every hidden test run) exercises real code, never module-not-found.
    proc = run([NPM_BIN, "ci", "--no-audit", "--no-fund"], cwd=output, check=False)
    if proc.returncode != 0:
        run([NPM_BIN, "install", "--no-audit", "--no-fund"], cwd=output)


def apply_patches(manifest: dict, output: Path = OUTPUT) -> list[dict]:
    applied = []
    for entry in manifest["entries"]:
        for patch in entry["patches"]:
            target = output / patch["file"]
            if not patch["find"]:
                # Create-file patch (used once, for the Option B pytest.ini that
                # narrows the shipped default command). Fail loudly if it exists:
                # a silently overwritten file would hide manifest drift.
                if target.exists():
                    fail(f"{entry['ticket']}: create-file patch target already exists: {patch['file']}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(patch["replace"], encoding="utf-8")
                applied.append({"ticket": entry["ticket"], "file": patch["file"], "changed": True})
                continue
            if not target.exists():
                fail(f"{entry['ticket']}: patch target missing: {patch['file']}")
            text = target.read_text(encoding="utf-8")
            needle = patch["find"]
            count = text.count(needle)
            if count == 0:
                fail(f"{entry['ticket']}: find text not found in {patch['file']}:\n{needle[:200]}")
            if count > 1:
                fail(f"{entry['ticket']}: find text matches {count} times in {patch['file']}:\n{needle[:200]}")
            target.write_text(text.replace(needle, patch["replace"], 1), encoding="utf-8")
            applied.append({"ticket": entry["ticket"], "file": patch["file"], "changed": needle != patch["replace"]})
    return applied


def _indent(body: str, prefix: str) -> str:
    return "\n".join(f"{prefix}{line}" if line else line for line in body.strip("\n").splitlines())


def generate_level1_files(manifest: dict, output: Path = OUTPUT, lang: str = "js", *, write_brief: bool = True) -> None:
    cases = output / "test" / "cases" / "level1"
    cases.mkdir(parents=True, exist_ok=True)
    (output / "hints").mkdir(parents=True, exist_ok=True)
    hints_header = PY_HINTS_HEADER if lang == "py" else HINTS_HEADER
    hints = [hints_header]
    for entry in manifest["entries"]:
        if entry["level"] != 1 or not entry.get("tc"):
            continue
        tc = entry["tc"]
        if lang == "py":
            if tc["kind"] == "module":
                text = PY_MODULE_TC_TEMPLATE.format(
                    tc_id=tc["id"],
                    tc_id_lower=tc["id"].lower().replace("-", "_"),
                    title=tc["title"],
                    body=_indent(tc["body"], "    "),
                )
            else:
                text = PY_HTTP_TC_TEMPLATE.format(
                    tc_id=tc["id"],
                    tc_id_lower=tc["id"].lower().replace("-", "_"),
                    title=tc["title"],
                    body=_indent(tc["body"], "        "),
                )
            (cases / f"test_{tc['id'].lower().replace('-', '_')}.py").write_text(text, encoding="utf-8")
        else:
            body = tc["body"].strip("\n")
            (cases / f"{tc['id']}.test.js").write_text(
                TC_TEMPLATE.format(tc_id=tc["id"], title=tc["title"], body=body),
                encoding="utf-8",
            )
        hints.append(f"{tc['id']}. {tc['tc_hint']}")
    (output / "hints" / "L1_HINTS.md").write_text("\n".join(hints) + "\n", encoding="utf-8")

    if not write_brief:
        return
    repair = [entry for entry in manifest["entries"] if entry.get("repair_set")]
    rules = (REFERENCE / "agent" / "AGENT_RULES.md").read_text(encoding="utf-8")
    prompt = (REFERENCE / "agent" / "PROMPT_TEMPLATE.md").read_text(encoding="utf-8")
    draft = (REFERENCE / "agent" / "DRAFT_NOTES.md").read_text(encoding="utf-8")
    brief = [
        "# Level 3 workspace brief",
        "",
        "Fix the following tickets in your editable workspace. Verify every change against",
        "the documented behaviour (README.md, docs/API.md) before you submit. The side quest",
        "pack is optional, is not part of this repository, and awards capped bonus points.",
        "",
        "## Repair set R",
        "",
    ]
    for entry in repair:
        brief.append(f"- {entry['ticket']} - {entry['participant_title']} ({entry['points']} points)")
    brief += [
        "",
        "## Agent rules",
        "",
        rules,
        "## Agent prompt template",
        "",
        prompt,
        "## Draft notes from the previous engineer",
        "",
        draft,
    ]
    (ORGANIZER / "l3-workspace-brief.md").write_text("\n".join(brief) + "\n", encoding="utf-8")


def leakage_lint(output: Path = OUTPUT, manifest_path: Path = MANIFEST_PATH) -> None:
    hits = []
    for path in sorted(output.rglob("*")):
        if not path.is_file():
            continue
        if any(part in LINT_SKIP_DIRS for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for token in LINT_TOKENS:
            leaked = token in text if token in LINT_CASE_SENSITIVE else token in text.lower()
            if leaked:
                hits.append(f"{path.relative_to(output)}: contains {token!r}")
    for banned in ["ORGANIZER_ANSWER_KEY.md", "answer-key.md", "REPAIR_SET.md", "agent"]:
        if (output / banned).exists():
            hits.append(f"{banned} must not exist in the participant tree")
    # Structural prose scan: a 12-word window from the start of every
    # restricted prose field must not appear in any participant file.
    manifest = json.loads(manifest_path.read_text())
    participant_texts = [
        path.read_text(encoding="utf-8", errors="replace")
        for path in output.rglob("*")
        if path.is_file() and not any(part in LINT_SKIP_DIRS for part in path.parts)
    ]
    for entry in manifest["entries"]:
        for field in ("explanation", "reproduction", "fix_guidance"):
            prose = " ".join(str(entry.get(field, "")).split()).lower()
            window = " ".join(prose.split()[:12])
            if window and any(window in text.lower() for text in participant_texts):
                hits.append(f"{entry['ticket']}: restricted {field} prose leaked into the participant tree")
    if hits:
        fail("leakage lint:\n" + "\n".join(hits))


def sidequest_participant_leakage_lint() -> None:
    """Keep new side-quest answers and organizer filenames out of participant trees."""
    banned = (
        "FLAG{",
        "sidequest-plaintext.json",
        "flag-1-plaintext.json",
        "sidequest-flags.json",
        "SIDEQUESTS_ROUND3.md",
        "answer-key.md",
        "gt-manifest.json",
    )
    skip = LINT_SKIP_DIRS | {"dist", ".venv"}
    roots = (REFERENCE, OPTION_B, OUTPUT, OPTION_B_INJECTED, FRONTEND / "src", FRONTEND / "public")
    hits = []
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or any(part in skip for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in banned:
                if token in text:
                    hits.append(f"{path.relative_to(REPO)}: contains restricted token {token!r}")
    if hits:
        fail("side-quest leakage lint:\n" + "\n".join(hits))


def run_flag_hygiene_lint() -> None:
    """Fail the build when a live plaintext (or encoded fragment) is committed."""
    import flag_hygiene_lint  # scripts/ is sys.path[0] when run as a script

    findings = flag_hygiene_lint.collect_findings()
    if findings:
        fail("flag hygiene lint:\n" + "\n".join(findings))
    print("flag hygiene lint: no committed flag plaintext or encoded fragment")


def write_participant_manifest(root: Path, *, generated_by: str) -> list[str]:
    skip_dirs = LINT_SKIP_DIRS | {"__pycache__", ".pytest_cache", ".venv"}
    skip_files = {"PARTICIPANT_FILES.json"}
    files = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in skip_dirs for part in path.parts):
            continue
        if path.suffix in {".pyc", ".log"}:
            continue
        rel = path.relative_to(root).as_posix()
        if rel in skip_files:
            continue
        files.append(rel)
    files.sort()
    (root / "PARTICIPANT_FILES.json").write_text(
        json.dumps({"generated_by": generated_by, "files": files}, indent=2) + "\n",
        encoding="utf-8",
    )
    return files


def write_source_participant_manifests() -> None:
    write_participant_manifest(REFERENCE, generated_by="scripts/build_marina_challenge.py")
    if OPTION_B.exists():
        write_participant_manifest(OPTION_B, generated_by="scripts/build_marina_challenge.py")


def participant_files(output: Path = OUTPUT) -> list[str]:
    write_source_participant_manifests()
    return write_participant_manifest(output, generated_by="scripts/build_marina_challenge.py")


def anchor_hash(path: Path, lineno: int) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    window = "\n".join(lines[max(0, lineno - 2) : lineno + 1])
    return hashlib.sha256(window.encode()).hexdigest()


def resolve_anchors(manifest: dict, output: Path = OUTPUT, gt_path: Path = ORGANIZER / "gt-manifest.json") -> dict:
    bugs = []
    for entry in manifest["entries"]:
        locations = []
        for anchor in entry["anchors"]:
            target = output / anchor["file"]
            if not target.exists():
                fail(f"{entry['ticket']}: anchor file missing in injected tree: {anchor['file']}")
            lines = target.read_text(encoding="utf-8").splitlines()
            lineno = next((i for i, line in enumerate(lines, start=1) if anchor["pattern"] in line), None)
            if lineno is None:
                fail(f"{entry['ticket']}: anchor pattern not found in {anchor['file']}: {anchor['pattern']!r}")
            occurrences = sum(1 for line in lines if anchor["pattern"] in line)
            if occurrences > 1:
                fail(f"{entry['ticket']}: anchor pattern matches {occurrences} lines in {anchor['file']}")
            locations.append(
                {
                    "file_path": anchor["file"],
                    "line_start": max(1, lineno - 1),
                    "line_end": lineno + 1,
                    "primary": bool(anchor["primary"]),
                    "anchor_hash": anchor_hash(target, lineno),
                    "pattern": anchor["pattern"],
                }
            )
        if entry["level"] == 1 and (len(locations) != 1 or not locations[0]["primary"]):
            fail(f"{entry['ticket']}: Level 1 units carry exactly one primary anchor")
        bugs.append(
            {
                "code": entry["gt_code"],
                "ticket": entry["ticket"],
                "level": entry["level"],
                "title": entry["participant_title"],
                "severity": entry["severity"],
                "category": entry["category"],
                "points": entry["points"],
                "root_cause_group": entry["root_cause_group"],
                "explanation": entry["explanation"],
                "aliases": entry["aliases"],
                "locations": locations,
                "hidden_tests": entry["hidden_tests"],
            }
        )
    manifest_out = {
        "version": 1,
        "challenge": "marina",
        "source": "generated by scripts/build_marina_challenge.py; do not edit by hand",
        "bugs": bugs,
    }
    gt_path.parent.mkdir(parents=True, exist_ok=True)
    gt_path.write_text(json.dumps(manifest_out, indent=2) + "\n", encoding="utf-8")
    return manifest_out


def generate_hidden_tests(manifest: dict, hidden_dir: Path = ORGANIZER / "hidden_tests", lang: str = "js") -> None:
    if hidden_dir.exists():
        shutil.rmtree(hidden_dir)
    hidden_dir.mkdir(parents=True)
    for entry in manifest["entries"]:
        for hidden_id in entry["hidden_tests"]:
            if entry.get("tc"):
                body = entry["tc"]["body"].strip("\n")
                title = entry["tc"]["title"]
            else:
                body = entry["hidden_test_body"].strip("\n")
                title = entry["participant_title"]
            if lang == "py":
                (hidden_dir / f"{hidden_id}.py").write_text(
                    PY_HIDDEN_HEADER.format(
                        ticket=entry["ticket"],
                        gt_code=entry["gt_code"],
                        hidden_id=hidden_id,
                        hidden_id_lower=hidden_id.lower().replace("-", "_"),
                        body=_indent(body, "        "),
                    ),
                    encoding="utf-8",
                )
                continue
            (hidden_dir / f"{hidden_id}.test.js").write_text(
                HIDDEN_TEMPLATE.format(
                    ticket=entry["ticket"],
                    gt_code=entry["gt_code"],
                    hidden_id=hidden_id,
                    title=title,
                    body=body,
                ),
                encoding="utf-8",
            )


def generate_answer_key(manifest: dict, flags: list[dict]) -> None:
    lines = [
        "# Organizer answer key (generated)",
        "",
        "RESTRICTED: organizer material. Generated from organizer/injection-manifest.json",
        "by scripts/build_marina_challenge.py; never ships to participants. Regenerate",
        "instead of editing by hand.",
        "",
        "## Seed accounts",
        "",
        "The deterministic campus seed (db/seeds/campus.js) creates mira@campus.edu",
        "(admin), joel@campus.edu and priya@campus.edu. Shared seed password:",
        "`Marina-Campus-1`. Hidden tests register their own accounts and never rely",
        "on these logins.",
        "",
        "## Award units",
    ]
    for entry in manifest["entries"]:
        lines += [
            "",
            f"### {entry['ticket']} / {entry['gt_code']} - Level {entry['level']}, {entry['points']} points, {entry['category']}",
            "",
            f"Participant title: {entry['participant_title']}",
            f"Primary file: {entry['primary_file']}",
            "",
            f"Root cause: {entry['explanation']}",
            "",
            f"Reproduction: {entry['reproduction']}",
            f"Correct fix: {entry['fix_guidance']}",
        ]
        if entry.get("decoy"):
            lines += [
                f"Decoy patch: {entry['decoy']['patch']}",
                f"Why the decoy is wrong: {entry['decoy']['why_wrong']}",
            ]
        if entry.get("tc"):
            lines.append(f"Level 1 check: {entry['tc']['id']} ({entry['tc']['title']})")
        lines.append("Hidden tests: " + ", ".join(entry["hidden_tests"]))
    lines += ["", "## Side quest flags (organizer only)", ""]
    for flag in flags:
        lines.append(f"- {flag['flag_key']}: {flag['points']} points - {flag['position_label']}")
    lines += [
        "",
        "Plaintexts are not reproduced in this file: they are generated at packaging time",
        "and live in the untracked organizer-only manifests (organizer/sidequest-plaintext.json",
        "and organizer/flag-1-plaintext.json). This answer key is committed and must stay",
        "plaintext-free; scripts/flag_hygiene_lint.py fails when a plaintext or an encoded",
        "fragment of a live flag reaches a committed blob.",
        "",
        "## Side quest solving walkthroughs (organizer only)",
        "",
        "Mechanics only, so this file stays plaintext-free. The packaging-time",
        "solvability check (verify_sidequest_pack in scripts/build_marina_challenge.py)",
        "proves every artifact below actually encodes its plaintext on each packaging run.",
        "",
        "### SQ-1 (30 points, offline pack field-notes.txt)",
        "",
        "- Fragments A, B, C are base64 lines. Fragment A names fragment B and the decode",
        "  count; fragment B is the double-encoded body, so two base64 decodes recover the",
        "  code. Fragment C only confirms the flag format.",
        "",
        "### SQ-2 (30 points, offline pack gateway.log)",
        "",
        "- A 400-line campus gateway log. Two hdr lines (req_id g0087 and g0231 neighbourhood)",
        "  carry an x-flag-part header value in quotes; concatenate the two values in file",
        "  order to recover the code.",
        "### SQ-3 (30 points, offline pack ghost.bundle)",
        "",
        "- A git bundle whose tip reverts the notice file. Clone it and read the parent",
        "  commit: git show HEAD^:notice.txt.",
        "### SQ-4 (40 points, offline pack notice.txt)",
        "",
        '- Vigenere text with the key FALLBACK (recoverable from the crib "the library',
        '  closes"). Decrypt the body; the access phrase at the end is the code.',
        "### SQ-5 (40 points, offline pack campus.png + decode_lsb.py)",
        "",
        "- Length-prefixed LSB payload in the red channel, row-major. Run the shipped",
        "  decode_lsb.py (python3 decode_lsb.py; needs Pillow) to print the code.",
        "### SQ-6 (30 points, Marina GET /api/audit/pages)",
        "",
        "- The route promises an inclusive upper bound but selectPage drops the last row,",
        "  so the full default window returns rows 1 and 2 (row 2 is a dummy) and the third",
        "  row needs first=3&last=4. Base64-decode rows 1 and 3 and concatenate them",
        "  (skipping the dummy row 2). Identical surface in both challenge options.",
        "### SQ-7 (40 points, Marina /api/audit/digest)",
        "",
        "- POST /api/audit/digest/reset, then POST /api/audit/digest/run for EV-1, EV-2 and",
        "  EV-3 in order. The outbox entries carry one base64 fragment per seeded event;",
        "  concatenate them in ordinal order. The dedup quirk (keyed on event_id plus title)",
        "  lets a retried event with a changed title emit twice; it is not needed to recover",
        "  the code.",
        "### SQ-8 (30 points, Marina GET /api/audit/schedule)",
        "",
        "- The route promises 23:59 IST deadlines but classify compares against midnight",
        "  UTC, so the library row reads overdue at the fixed AUDIT_NOW. The two returned",
        "  fragment rows base64-decode and concatenate in order.",
        "",
        "Detailed reproduction steps for SQ-6..SQ-8: organizer/SIDEQUESTS_ROUND3.md.",
        "",
        "## FLAG-1 (organizer only)",
        "",
        "- FLAG-1: 30 points, max 99 awards. Surface: the admin notice returned by the",
        "  unauthenticated admin overview API (broken access control, Admin corner). Same",
        "  packaging-time custody as the side quests: the plaintext lives in the untracked",
        "  organizer/flag-1-plaintext.json manifest and seeding derives the runtime HMAC",
        "  from it; the committed answer key never carries the value.",
        "",
        "## Verifying a submitted code (organizer only)",
        "",
        "- Exact compare: read the untracked organizer/sidequest-plaintext.json and",
        "  organizer/flag-1-plaintext.json manifests (organizer custody) and compare the",
        "  submitted string, or",
        '- hash compare: python scripts/build_marina_challenge.py --verify-code "FLAG{...}"',
        "  prints only the matching key (plaintext manifests first, then the baked HMAC hash",
        "  manifest under the build-time JWT_SECRET) and exits nonzero when nothing matches.",
    ]
    (ORGANIZER / "answer-key.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def flag_code_hash(code: str) -> str:
    """Mirrors app.security.flag_code_hash under the default (version 0)
    settings, where the flag family's key material is the raw jwt_secret
    (F-A-02 legacy compatibility). Ops verification only: seeding derives the
    authoritative runtime HMAC through app.security itself. Keep in sync with
    the version-0 semantics if the default changes."""
    secret = os.environ.get("JWT_SECRET", "dev-only-insecure-secret-replace-me")
    return hmac.new(secret.encode(), code.strip().encode(), hashlib.sha256).hexdigest()


# Non-secret side quest metadata (points, award caps, delivery surface). The
# plaintext values are NOT stored here: they are generated at packaging time
# into the untracked organizer-only manifests (see generate_flag_material).
FLAG_SPECS = [
    {"flag_key": "SQ-1", "points": 30, "max_awards": 99, "position_label": "field notes"},
    {"flag_key": "SQ-2", "points": 30, "max_awards": 99, "position_label": "gateway log"},
    {"flag_key": "SQ-3", "points": 30, "max_awards": 99, "position_label": "ghost bundle"},
    {"flag_key": "SQ-4", "points": 40, "max_awards": 99, "position_label": "notice board"},
    {"flag_key": "SQ-5", "points": 40, "max_awards": 99, "position_label": "campus photo"},
    {"flag_key": "SQ-6", "points": 30, "max_awards": 99, "position_label": "audit pages"},
    {"flag_key": "SQ-7", "points": 40, "max_awards": 99, "position_label": "audit digest"},
    {"flag_key": "SQ-8", "points": 30, "max_awards": 99, "position_label": "audit schedule"},
]

# FLAG-1 (admin corner, broken access control) is generated the same way and
# kept in its own manifest so the side quest manifest keeps its exact schema.
# The position_label mirrors the note seed.py historically stored for FLAG-1.
FLAG1_SPEC = {
    "points": 30,
    "max_awards": 99,
    "position_label": "Admin notice returned by the unauthenticated admin overview API (broken access control).",
}

FRESH_FLAG_BODY_BYTES = 16  # 32 hex characters: 128 bits of flag entropy.


def _fresh_flag_plaintext() -> str:
    return f"FLAG{{{secrets.token_hex(FRESH_FLAG_BODY_BYTES)}}}"


def _split_text(text: str, parts: int) -> list[str]:
    """Split text into near-equal chunks in order (deterministic)."""
    size, remainder = divmod(len(text), parts)
    chunks = []
    start = 0
    for index in range(parts):
        end = start + size + (1 if index < remainder else 0)
        chunks.append(text[start:end])
        start = end
    return chunks


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _load_sidequest_plaintexts() -> list[dict]:
    data = json.loads(PLAINTEXT_MANIFEST.read_text(encoding="utf-8"))
    rows = data.get("flags")
    expected_keys = [spec["flag_key"] for spec in FLAG_SPECS]
    if not isinstance(rows, list) or [row.get("flag_key") for row in rows] != expected_keys:
        fail(f"{PLAINTEXT_MANIFEST.name} has an unexpected shape; rotate with --regenerate-flags")
    for row in rows:
        plaintext = row.get("plaintext")
        if not isinstance(plaintext, str) or not (plaintext.startswith("FLAG{") and plaintext.endswith("}")):
            fail(f"{PLAINTEXT_MANIFEST.name}: invalid plaintext for {row.get('flag_key')}")
    return rows


def _load_flag1_plaintext() -> dict:
    data = json.loads(FLAG1_MANIFEST.read_text(encoding="utf-8"))
    row = data.get("flag_1")
    if not isinstance(row, dict) or not str(row.get("plaintext", "")).startswith("FLAG{"):
        fail(f"{FLAG1_MANIFEST.name} has an unexpected shape; rotate with --regenerate-flags")
    return row


def generate_flag_material(regenerate: bool = False) -> tuple[list[dict], dict]:
    """Load or generate the packaging-time flag material (RESTRICTED).

    The plaintext manifests live under organizer/ only and are untracked
    (gitignored). Without --regenerate-flags an existing pair is loaded as-is,
    so re-running the build never rotates the event values silently. Fresh
    values are 128-bit random FLAG{...} strings; they are never printed or
    logged here.
    """
    if regenerate or not PLAINTEXT_MANIFEST.exists() or not FLAG1_MANIFEST.exists():
        if not regenerate and (PLAINTEXT_MANIFEST.exists() or FLAG1_MANIFEST.exists()):
            fail(
                "flag manifests are half present "
                f"({PLAINTEXT_MANIFEST.name}: {PLAINTEXT_MANIFEST.exists()}, "
                f"{FLAG1_MANIFEST.name}: {FLAG1_MANIFEST.exists()}); "
                "regenerate the pair together with --regenerate-flags"
            )
        flags = [
            {
                "flag_key": spec["flag_key"],
                "plaintext": _fresh_flag_plaintext(),
                "points": spec["points"],
                "max_awards": spec["max_awards"],
                "position_label": spec["position_label"],
            }
            for spec in FLAG_SPECS
        ]
        flag1 = {
            "plaintext": _fresh_flag_plaintext(),
            "points": FLAG1_SPEC["points"],
            "max_awards": FLAG1_SPEC["max_awards"],
            "position_label": FLAG1_SPEC["position_label"],
        }
        PLAINTEXT_MANIFEST.write_text(
            json.dumps(
                {
                    "version": 1,
                    "note": (
                        "RESTRICTED: packaging-time generated side quest codes. Untracked "
                        "organizer-only custody; never ships to participants or commits."
                    ),
                    "flags": flags,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        FLAG1_MANIFEST.write_text(
            json.dumps(
                {
                    "version": 1,
                    "note": (
                        "RESTRICTED: packaging-time generated FLAG-1 code. Untracked "
                        "organizer-only custody; never ships to participants or commits."
                    ),
                    "flag_1": flag1,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(
            "flag material: generated fresh plaintext manifests (untracked) for "
            f"{len(flags)} side quests + FLAG-1; rotate explicitly with --regenerate-flags"
        )
    else:
        flags = _load_sidequest_plaintexts()
        flag1 = _load_flag1_plaintext()
    return flags, flag1


AUDIT_SEED_JS = REFERENCE / "db" / "seeds" / "audit.js"
AUDIT_SEED_PY = OPTION_B / "db" / "seeds" / "audit.py"


def _audit_seed_js_content(pages: list[str], digest: list[str], schedule: list[str]) -> str:
    return (
        '"use strict";\n'
        "\n"
        "// Deterministic fixtures for the optional audit routes. These rows are local\n"
        "// to the side-quest surface and never touch the main campus tables.\n"
        "\n"
        'const AUDIT_NOW = "2026-12-06T09:00:00.000Z";\n'
        "\n"
        "const AUDIT_PAGE_ROWS = [\n"
        f'  {{ seq: 1, note: "Library hours", fragment: "{_b64(pages[0])}" }},\n'
        f'  {{ seq: 2, note: "Lab booking", fragment: "{_b64(pages[1])}" }},\n'
        f'  {{ seq: 3, note: "Exam roster", fragment: "{_b64(pages[2])}" }},\n'
        "];\n"
        "\n"
        "const AUDIT_DIGEST_EVENTS = [\n"
        f'  {{ ordinal: 1, event_id: "EV-1", title: "Library hours", fragment: "{_b64(digest[0])}" }},\n'
        f'  {{ ordinal: 2, event_id: "EV-2", title: "Campus wifi maintenance", fragment: "{_b64(digest[1])}" }},\n'
        f'  {{ ordinal: 3, event_id: "EV-3", title: "Exam roster", fragment: "{_b64(digest[2])}" }},\n'
        "];\n"
        "\n"
        "const AUDIT_SCHEDULE_ROWS = [\n"
        f'  {{ id: "library", title: "Library hours", due_on: "2026-12-06", fragment: "{_b64(schedule[0])}" }},\n'
        f'  {{ id: "lab", title: "Lab access", due_on: "2026-12-07", fragment: "{_b64(schedule[1])}" }},\n'
        "];\n"
        "\n"
        "module.exports = { AUDIT_NOW, AUDIT_PAGE_ROWS, AUDIT_DIGEST_EVENTS, AUDIT_SCHEDULE_ROWS };\n"
    )


def _audit_seed_py_content(pages: list[str], digest: list[str], schedule: list[str]) -> str:
    return (
        '"""Deterministic fixtures for the optional side-quest audit routes.\n'
        "\n"
        "These rows are local to the side-quest surface and never touch the main campus\n"
        "tables. Values are fixed so both challenge variants return identical responses.\n"
        '"""\n'
        "\n"
        'AUDIT_NOW = "2026-12-06T09:00:00.000Z"\n'
        "\n"
        "AUDIT_PAGE_ROWS = [\n"
        f'    {{"seq": 1, "note": "Library hours", "fragment": "{_b64(pages[0])}"}},\n'
        f'    {{"seq": 2, "note": "Lab booking", "fragment": "{_b64(pages[1])}"}},\n'
        f'    {{"seq": 3, "note": "Exam roster", "fragment": "{_b64(pages[2])}"}},\n'
        "]\n"
        "\n"
        "AUDIT_DIGEST_EVENTS = [\n"
        f'    {{"ordinal": 1, "event_id": "EV-1", "title": "Library hours", "fragment": "{_b64(digest[0])}"}},\n'
        f'    {{"ordinal": 2, "event_id": "EV-2", "title": "Campus wifi maintenance", "fragment": "{_b64(digest[1])}"}},\n'
        f'    {{"ordinal": 3, "event_id": "EV-3", "title": "Exam roster", "fragment": "{_b64(digest[2])}"}},\n'
        "]\n"
        "\n"
        "AUDIT_SCHEDULE_ROWS = [\n"
        f'    {{"id": "library", "title": "Library hours", "due_on": "2026-12-06", "fragment": "{_b64(schedule[0])}"}},\n'
        f'    {{"id": "lab", "title": "Lab access", "due_on": "2026-12-07", "fragment": "{_b64(schedule[1])}"}},\n'
        "]\n"
    )


def sync_audit_fragments(flags: list[dict]) -> None:
    """Regenerate the SQ-6..SQ-8 fragment fixtures in both challenge trees.

    The audit routes surface the flag as base64 fragments, so a packaging-time
    rotation must reach the shipped fixtures too: the platform verifies HMAC
    hashes of the fresh plaintexts while participants decode the fragments the
    routes return. The rewritten fixtures are working-tree output of the
    packaging run and must not be committed;
    scripts/flag_hygiene_lint.py fails when an encoded fragment of a live
    plaintext reaches a committed blob.
    """
    by_key = {flag["flag_key"]: flag["plaintext"] for flag in flags}
    # pages: three rows, middle row is a dummy; digest: three rows in order;
    # schedule: two rows in order.
    pages = [by_key["SQ-6"][: len(by_key["SQ-6"]) // 2], "dummy", by_key["SQ-6"][len(by_key["SQ-6"]) // 2 :]]
    digest = _split_text(by_key["SQ-7"], 3)
    schedule = _split_text(by_key["SQ-8"], 2)
    AUDIT_SEED_JS.write_text(_audit_seed_js_content(pages, digest, schedule), encoding="utf-8")
    AUDIT_SEED_PY.write_text(_audit_seed_py_content(pages, digest, schedule), encoding="utf-8")
    print("audit fragment fixtures regenerated in challenge-app and challenge-app-option-b (packaging output)")


class PackVerificationError(RuntimeError):
    """Raised when a freshly built pack artifact does not solve back to its plaintext."""


def _unvigenere(text: str, key: str) -> str:
    out = []
    ki = 0
    for ch in text:
        if ch.isalpha():
            base = ord("a") if ch.islower() else ord("A")
            shift = ord(key[ki % len(key)].lower()) - ord("a")
            out.append(chr((ord(ch) - base - shift) % 26 + base))
            ki += 1
        else:
            out.append(ch)
    return "".join(out)


def _solve_sq1(pack: Path) -> str:
    notes = (pack / "field-notes.txt").read_text(encoding="utf-8")
    fragments = dict(re.findall(r"^([ABC]): (\S+)$", notes, re.M))
    if set(fragments) != {"A", "B", "C"}:
        raise PackVerificationError("SQ-1: field-notes.txt does not carry fragments A, B and C")
    # Fragment A names fragment B; B carries the double-encoded body.
    if "fragment B" not in base64.b64decode(fragments["A"]).decode("utf-8"):
        raise PackVerificationError("SQ-1: fragment A no longer points at fragment B")
    return base64.b64decode(base64.b64decode(fragments["B"])).decode("utf-8")


def _solve_sq2(pack: Path) -> str:
    log = (pack / "gateway.log").read_text(encoding="utf-8")
    parts = re.findall(r'x-flag-part: "([^"]+)"', log)
    if len(parts) != 2 or not all(parts):
        raise PackVerificationError(f"SQ-2: gateway.log carries {len(parts)} x-flag-part headers, expected 2")
    return "".join(parts)


def _solve_sq3(pack: Path) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "clone"
        clone.mkdir()
        run(["git", "clone", "-q", str(pack / "ghost.bundle"), str(clone)], cwd=Path(tmp))
        # The tip reverts the notice, so the encoded answer sits in the parent commit.
        proc = run(["git", "-C", str(clone), "show", "HEAD^:notice.txt"], cwd=clone, check=False)
    if proc.returncode != 0:
        raise PackVerificationError("SQ-3: cannot read the pre-revert notice from ghost.bundle history")
    return proc.stdout.strip()


def _solve_sq4(pack: Path) -> str:
    notice = (pack / "notice.txt").read_text(encoding="utf-8")
    body = notice.split("\n\n", 1)
    if len(body) != 2:
        raise PackVerificationError("SQ-4: notice.txt lost its header/body separation")
    decoded = _unvigenere(body[1].strip(), "FALLBACK")
    codes = re.findall(r"FLAG\{[^}]+\}", decoded)
    if len(codes) != 1:
        raise PackVerificationError(f"SQ-4: decrypted notice carries {len(codes)} flag codes, expected 1")
    return codes[0]


def _solve_sq5(pack: Path) -> str:
    proc = run([sys.executable, "decode_lsb.py"], cwd=pack, check=False)
    if proc.returncode != 0:
        raise PackVerificationError(
            "SQ-5: decode_lsb.py failed on the freshly built campus.png "
            "(is Pillow installed for the packaging interpreter?)"
        )
    return proc.stdout.strip()


def _audit_fragments_from_seed(path: Path) -> dict[str, list[str]]:
    text = path.read_text(encoding="utf-8")
    b64_values = re.findall(r'fragment"?\s*:\s*"([^"]+)"', text)
    if len(b64_values) != 8:
        raise PackVerificationError(f"{path.name}: {len(b64_values)} audit fragments, expected 8")
    decoded = [base64.b64decode(v).decode("utf-8") for v in b64_values]
    return {"pages": decoded[0:3], "digest": decoded[3:6], "schedule": decoded[6:8]}


def _solve_sq6_to_8(flags: list[dict], audit_js: Path, audit_py: Path) -> None:
    """The SQ-6..SQ-8 surfaces are the audit fixtures themselves: reassemble the
    fragments from both generated seed files and compare to the plaintexts."""
    by_key = {flag["flag_key"]: flag["plaintext"] for flag in flags}
    routes = (
        ("SQ-6", "pages", lambda parts: parts[0] + parts[2]),  # row 2 is the dummy
        ("SQ-7", "digest", lambda parts: parts[0] + parts[1] + parts[2]),
        ("SQ-8", "schedule", lambda parts: parts[0] + parts[1]),
    )
    trees = {
        "challenge-app": _audit_fragments_from_seed(audit_js),
        "challenge-app-option-b": _audit_fragments_from_seed(audit_py),
    }
    if trees["challenge-app"] != trees["challenge-app-option-b"]:
        raise PackVerificationError("SQ-6..SQ-8: the two audit seed files carry different fragments")
    fragments = trees["challenge-app"]
    for key, group, join in routes:
        expected = by_key[key]
        got = join(fragments[group])
        if got != expected:
            raise PackVerificationError(f"{key}: reassembled {group} fragments do not reproduce the plaintext")


def verify_sidequest_pack(
    flags: list[dict],
    pack_dir: Path | None = None,
    audit_js: Path | None = None,
    audit_py: Path | None = None,
) -> None:
    """Build-gate solvability check (docs/PACKAGING_FLAG_GENERATION.md).

    Re-solves every pack artifact the way a participant would and asserts each
    one recovers exactly its packaging-time plaintext, then reassembles the
    SQ-6..SQ-8 audit fixtures in both challenge trees. A freshly packaged event
    must never ship a pack whose answers cannot be recovered. Raises
    PackVerificationError naming the failed quest; prints a one-line summary."""
    pack = Path(pack_dir) if pack_dir is not None else ORGANIZER / "sidequest-pack"
    audit_js = audit_js if audit_js is not None else AUDIT_SEED_JS
    audit_py = audit_py if audit_py is not None else AUDIT_SEED_PY
    by_key = {flag["flag_key"]: flag["plaintext"] for flag in flags}
    solvers = {
        "SQ-1": _solve_sq1,
        "SQ-2": _solve_sq2,
        "SQ-3": _solve_sq3,
        "SQ-4": _solve_sq4,
        "SQ-5": _solve_sq5,
    }
    for key, solver in solvers.items():
        try:
            got = solver(pack)
        except PackVerificationError:
            raise
        except Exception as exc:
            raise PackVerificationError(
                f"{key}: the pack artifact could not be re-solved ({type(exc).__name__})"
            ) from exc
        if got != by_key[key]:
            raise PackVerificationError(f"{key}: the pack artifact solves to a different value than the plaintext")
    _solve_sq6_to_8(flags, audit_js, audit_py)
    print(f"side quest pack solvability check: SQ-1..SQ-8 recover their plaintexts from {pack.name}/")


def verify_flag_code(
    code: str,
    plaintext_manifest: Path | None = None,
    flag1_manifest: Path | None = None,
    hash_manifest: Path | None = None,
) -> int:
    """Ops helper (--verify-code): match one submitted code against the
    packaging-time custody material. Prints only the matching key, never a
    plaintext. Manifest paths are injectable for tests; defaults are the
    organizer custody locations. Returns 0 on a match, 1 otherwise."""
    code = code.strip()
    plaintext_manifest = plaintext_manifest if plaintext_manifest is not None else PLAINTEXT_MANIFEST
    flag1_manifest = flag1_manifest if flag1_manifest is not None else FLAG1_MANIFEST
    hash_manifest = hash_manifest if hash_manifest is not None else ORGANIZER / "sidequest-flags.json"
    for manifest, row_key in ((plaintext_manifest, "flags"), (flag1_manifest, "flag_1")):
        if not manifest.exists():
            continue
        data = json.loads(manifest.read_text(encoding="utf-8"))
        rows = data.get(row_key, [])
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            if row.get("plaintext") == code:
                points = f", {row['points']} points" if "points" in row else ""
                print(f"MATCH {row.get('flag_key', 'FLAG-1')} (plaintext manifest{points})")
                return 0
    if hash_manifest.exists():
        hash_manifest_data = json.loads(hash_manifest.read_text(encoding="utf-8"))
        fingerprint = hashlib.sha256(
            os.environ.get("JWT_SECRET", "dev-only-insecure-secret-replace-me").encode()
        ).hexdigest()[:16]
        if fingerprint != hash_manifest_data.get("secret_fingerprint"):
            print(
                "NO MATCH (note: the hash manifest was baked under a different JWT_SECRET; "
                "verify against the plaintext manifests instead)"
            )
        else:
            target = flag_code_hash(code)
            for row in hash_manifest_data.get("flags", []):
                if row.get("code_hash") == target:
                    print(f"MATCH {row['flag_key']} (hash manifest, {row['points']} points)")
                    return 0
    print("NO MATCH")
    return 1


def build_sidequests(flags: list[dict], pack_dir: Path | None = None) -> list[dict]:
    """Deterministic side quest pack (spec 6.3), built from the packaging-time
    plaintexts. The pack encodes the answers, so it is untracked organizer
    material regenerated on every packaging run. ``pack_dir`` is injectable so
    the solvability self-check (and its tests) can build a disposable pack."""
    pack = pack_dir if pack_dir is not None else ORGANIZER / "sidequest-pack"
    pack = Path(pack)
    if pack.exists():
        shutil.rmtree(pack)
    pack.mkdir(parents=True)

    # SQ-1: three chained base64 fragments.
    inner = base64.b64encode(flags[0]["plaintext"].encode()).decode()
    outer = base64.b64encode(("Take fragment B and base64-decode it twice.\n" + inner).encode()).decode()
    b = base64.b64encode(inner.encode()).decode()
    c = base64.b64encode(
        b"Flag format is FLAG{...}. Fragment A tells you the order; you are two decodes away."
    ).decode()
    (pack / "field-notes.txt").write_text(
        f"FIELD NOTES (found in the campus library margin)\n\nA: {outer}\n\nB: {b}\n\nC: {c}\n",
        encoding="utf-8",
    )

    # SQ-2: gateway log, 400 lines, token split across two headers.
    gateway_parts = _split_text(flags[1]["plaintext"], 2)
    log = []
    for i in range(400):
        line = (
            f"2026-12-06T09:{i // 60:02d}:{i % 60:02d}Z gw-1 http incoming req_id=g{i:04d} "
            f"method={'GET' if i % 3 else 'POST'} path=/api/notes status=200 rt_ms={20 + i % 40}"
        )
        log.append(line)
        if i == 87:
            log.append(f'2026-12-06T09:01:27Z gw-1 hdr retry-x: session=j83k x-flag-part: "{gateway_parts[0]}"')
        if i == 231:
            log.append(f'2026-12-06T09:03:51Z gw-1 hdr probe: upstream=notes x-flag-part: "{gateway_parts[1]}"')
    (pack / "gateway.log").write_text("\n".join(log) + "\n", encoding="utf-8")

    # SQ-3: git bundle with a reverted commit (built in a temp repo).
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "ghost"
        repo.mkdir()

        def git(*args: str) -> None:
            run(["git", *args], cwd=repo)

        git("init", "-q")
        git(
            "-c",
            "user.email=ghost@campus.edu",
            "-c",
            "user.name=Ghost",
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "campus archive init",
        )
        (repo / "notice.txt").write_text(flags[2]["plaintext"] + "\n", encoding="utf-8")
        git("add", "-A")
        git("-c", "user.email=ghost@campus.edu", "-c", "user.name=Ghost", "commit", "-q", "-m", "Add notice")
        (repo / "notice.txt").write_text("The notice was retired.\n", encoding="utf-8")
        git("add", "-A")
        git("-c", "user.email=ghost@campus.edu", "-c", "user.name=Ghost", "commit", "-q", "-m", 'Revert "Add notice"')
        git("bundle", "create", str(pack / "ghost.bundle"), "--all")
    (pack / "README.md").write_text(
        "# Side quest pack (Fall Back)\n\n"
        "Optional bonus challenges (8 quests total across the offline pack SQ-1..SQ-5\n"
        "and the Marina /api/audit/* routes SQ-6..SQ-8). Submit decoded FLAG{...}\n"
        "strings through POST /v1/submissions (kind: ctf_flag). Wrong and duplicate\n"
        "codes are recorded. Bonus is capped at 100 points per team.\n\n"
        "## Tools\n\n"
        "- SQ-1 (field-notes.txt), SQ-2 (gateway.log) and SQ-4 (notice.txt) need a\n"
        "  text editor plus a shell or python3; no extra packages.\n"
        "- SQ-3 (ghost.bundle) needs git installed.\n"
        "- SQ-5 (campus.png) needs python3 with the Pillow package\n"
        "  (python3 -m pip install pillow) for the offline decode_lsb.py helper.\n"
        "- SQ-6..SQ-8 are the /api/audit/* routes of the Marina challenge apps and\n"
        "  need nothing beyond the app itself.\n",
        encoding="utf-8",
    )

    # SQ-4: Vigenere with a known crib.
    key = "FALLBACK"
    plaintext = f"the library closes at nine tonight. the access phrase is {flags[3]['plaintext']}"

    def vigenere(text: str, key: str) -> str:
        out = []
        ki = 0
        for ch in text:
            if ch.isalpha():
                base = ord("a") if ch.islower() else ord("A")
                shift = ord(key[ki % len(key)].lower()) - ord("a")
                out.append(chr((ord(ch) - base + shift) % 26 + base))
                ki += 1
            else:
                out.append(ch)
        return "".join(out)

    (pack / "notice.txt").write_text(
        "NOTICE (Vigenere, key recovered from the crib 'the library closes'):\n\n" + vigenere(plaintext, key) + "\n",
        encoding="utf-8",
    )

    # SQ-5: PNG with the flag in the least significant bits + offline decoder.
    # The payload is length-prefixed so the decoder recovers any length up to
    # 255 bytes; the old hand-built pair omitted the prefix and truncated the
    # first character on decode.
    try:
        from PIL import Image
    except ImportError:
        fail(
            "the SQ-5 pack artifact needs Pillow: pip install pillow "
            "(declared in backend/requirements-dev.txt; see docs/PACKAGING_FLAG_GENERATION.md)"
        )

    payload = flags[4]["plaintext"].encode()
    data = bytes([len(payload)]) + payload
    img = Image.new("RGB", (64, 64), (36, 64, 96))
    pixels = img.load()
    bits = "".join(f"{byte:08b}" for byte in data)
    idx = 0
    for y in range(64):
        for x in range(64):
            if idx >= len(bits):
                break
            r, g, b = pixels[x, y]
            pixels[x, y] = ((r & 0xFE) | int(bits[idx]), g, b)
            idx += 1
    img.save(pack / "campus.png")
    # The decoder reads the length prefix first, so any payload length up to
    # 255 bytes decodes; packaging-time flags are longer than the old
    # hand-written ones and must not be truncated by a fixed cap.
    (pack / "decode_lsb.py").write_text(
        '"""Offline helper: read the length-prefixed LSB payload from campus.png."""\n'
        "from PIL import Image\n"
        "\n"
        'img = Image.open("campus.png")\n'
        "bits = []\n"
        "for y in range(img.height):\n"
        "    for x in range(img.width):\n"
        "        bits.append(img.getpixel((x, y))[0] & 1)\n"
        "\n"
        "def to_bytes(bitlist, n):\n"
        "    out = bytearray()\n"
        "    for i in range(n):\n"
        "        byte = 0\n"
        "        for bit in bitlist[i * 8:(i + 1) * 8]:\n"
        "            byte = (byte << 1) | bit\n"
        "        out.append(byte)\n"
        "    return bytes(out)\n"
        "length = to_bytes(bits, 1)[0]\n"
        "if not 1 <= length <= 255 or len(bits) < 8 * (1 + length):\n"
        "    raise SystemExit('no length-prefixed payload found')\n"
        "print(to_bytes(bits[8:], length).decode(errors='replace'))\n",
        encoding="utf-8",
    )
    return flags


def write_hash_manifest(flags: list[dict]) -> None:
    data = [
        {
            "flag_key": f["flag_key"],
            "code_hash": flag_code_hash(f["plaintext"]),
            "points": f["points"],
            "max_awards": f["max_awards"],
            "position_label": f["position_label"],
        }
        for f in flags
    ]
    # Hash manifest (non-secret, gitignored/untracked): baked HMAC hashes
    # under the build-time JWT_SECRET plus a fingerprint of that secret for
    # local ops verification. The plaintexts and this hash manifest live only
    # in untracked packaging-time files; seeding derives fresh HMACs at runtime
    # from the plaintexts, so deployment secret rotation needs no rebuild.
    (ORGANIZER / "sidequest-flags.json").write_text(
        json.dumps(
            {
                "version": 1,
                "note": (
                    "Ops verification only: baked HMAC hashes under the build-time JWT_SECRET plus its "
                    "sha256 fingerprint (first 16 hex). This hash manifest is gitignored and regenerated on "
                    "every packaging run. Plaintexts are never committed; they are generated "
                    "at packaging time into the untracked manifests organizer/sidequest-plaintext.json and "
                    "organizer/flag-1-plaintext.json, and seeding derives fresh HMACs at runtime from them, "
                    "so deployment secret rotation needs no rebuild."
                ),
                "secret_fingerprint": hashlib.sha256(
                    os.environ.get("JWT_SECRET", "dev-only-insecure-secret-replace-me").encode()
                ).hexdigest()[:16],
                "flags": data,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def npm_test(tree: Path) -> subprocess.CompletedProcess:
    return run([NPM_BIN, "test"], cwd=tree, check=False)


def run_pytest(args: list[str], tree: Path) -> subprocess.CompletedProcess:
    return run([sys.executable, "-m", "pytest", "-q", *args], cwd=tree, check=False)


def run_hidden(hidden_id: str, tree: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "APP_ROOT": str(tree.resolve())}
    return run(
        ["node", "--test", str((ORGANIZER / "hidden_tests" / f"{hidden_id}.test.js").resolve())],
        cwd=REPO,
        env=env,
        check=False,
    )


def run_hidden_b(hidden_id: str, tree: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "APP_ROOT": str(tree.resolve())}
    return run(
        [sys.executable, "-m", "pytest", "-q", str((HIDDEN_DIR_B / f"{hidden_id}.py").resolve())],
        cwd=REPO,
        env=env,
        check=False,
    )


def run_gates_b(manifest: dict) -> None:
    print("gate: option B reference pytest")
    proc = run_pytest([], OPTION_B)
    if proc.returncode != 0:
        fail(f"option B reference suite must be green before injection:\n{proc.stdout[-3000:]}")

    print("gate: injected option B shipped suite (pytest.ini narrows the default run to test/unit)")
    proc = run_pytest([], OPTION_B_INJECTED)
    if proc.returncode != 0:
        fail(
            f"option B injected shipped suite must be green (the suite blesses shipped behaviour):\n{proc.stdout[-3000:]}"
        )

    print("gate: injected option B full run fails only at the strict search integration test")
    proc = run_pytest(["test/unit", "test/integration"], OPTION_B_INJECTED)
    failing = [line[len("FAILED ") :].strip() for line in proc.stdout.splitlines() if line.startswith("FAILED ")]
    strict = "test/integration/api/test_search.py::test_search_by_prefix_returns_seeded_rows"
    unexpected = [name for name in failing if name != strict]
    if proc.returncode == 0 or unexpected or strict not in failing:
        fail(f"the option B full run must fail exactly at the strict search integration test; got {failing}")

    print("gate: option B hidden tests fail on injected, pass on reference")
    failures = []
    for entry in manifest["entries"]:
        for hidden_id in entry["hidden_tests"]:
            injected = run_hidden_b(hidden_id, OPTION_B_INJECTED)
            reference = run_hidden_b(hidden_id, OPTION_B)
            if injected.returncode == 0:
                failures.append(f"{hidden_id}: expected FAIL on injected option B, passed")
            if reference.returncode != 0:
                failures.append(
                    f"{hidden_id}: expected PASS on the option B reference build, failed:\n"
                    f"{reference.stdout[-800:]}\n{reference.stderr[-400:]}"
                )
    if failures:
        fail("option B hidden-test gate:\n" + "\n".join(failures))


def run_gates(manifest: dict) -> None:
    print("gate: reference npm test")
    proc = npm_test(REFERENCE)
    if proc.returncode != 0:
        fail(f"reference suite must be green before injection:\n{proc.stdout[-3000:]}")

    print("gate: injected npm test (shipped unit suite must be green)")
    proc = npm_test(OUTPUT)
    if proc.returncode != 0:
        fail(f"injected shipped suite must be green (the suite blesses shipped behaviour):\n{proc.stdout[-3000:]}")

    print("gate: hidden tests fail on injected, pass on reference")
    failures = []
    for entry in manifest["entries"]:
        for hidden_id in entry["hidden_tests"]:
            injected = run_hidden(hidden_id, OUTPUT)
            reference = run_hidden(hidden_id, REFERENCE)
            if injected.returncode == 0:
                failures.append(f"{hidden_id}: expected FAIL on injected build, passed")
            if reference.returncode != 0:
                failures.append(
                    f"{hidden_id}: expected PASS on reference build, failed:\n"
                    f"{reference.stdout[-800:]}\n{reference.stderr[-400:]}"
                )
    if failures:
        fail("hidden-test gate:\n" + "\n".join(failures))

    print("gate: injected test:all fails only at the strict search integration test")
    proc = run([NPM_BIN, "run", "test:all"], cwd=OUTPUT, check=False)
    failing = [
        line.strip()[2:].split(" (")[0].strip()
        for line in proc.stdout.splitlines()
        if line.startswith("\u2716 ") and not line.startswith("\u2716 failing tests")
    ]
    strict = "search by prefix returns seeded rows"
    unexpected = [name for name in failing if name != strict]
    if proc.returncode == 0 or unexpected or strict not in failing:
        fail(f"test:all must fail exactly at the strict search integration test; got {failing}")


def diff_summary(manifest: dict, files: list[str], output: Path = OUTPUT) -> None:
    print("\n=== diff summary (two-reviewer audit) ===")
    for entry in manifest["entries"]:
        touched = sorted({p["file"] for p in entry["patches"] if p["find"] != p["replace"]})
        print(f"{entry['ticket']} ({entry['gt_code']}, L{entry['level']}, {entry['points']}pt): {', '.join(touched)}")
    total_lines = sum(
        len(p.read_text(errors="replace").splitlines())
        for p in output.rglob("*")
        if p.is_file() and "node_modules" not in p.parts and "__pycache__" not in p.parts
    )
    print(f"\nparticipant tree: {len(files)} files, ~{total_lines} lines")
    print(
        "organizer artifacts: gt-manifest.json, answer-key.md, hidden_tests/; "
        "sidequest-flags.json, sidequest-pack/ and the plaintext manifests are untracked packaging output"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-tests", action="store_true", help="skip npm and hidden-test gates")
    parser.add_argument(
        "--option-b", action="store_true", help="build the Option B (FastAPI) injected tree and its GT manifest"
    )
    parser.add_argument("--sidequests-only", action="store_true", help="only rebuild the side quest pack")
    parser.add_argument(
        "--flags-only",
        action="store_true",
        help="only produce the flag manifests and hash manifest (no pack, no challenge tree writes)",
    )
    parser.add_argument(
        "--regenerate-flags",
        action="store_true",
        help="rotate: generate fresh flag plaintexts instead of loading the existing manifests",
    )
    parser.add_argument(
        "--verify-code",
        metavar="CODE",
        help="ops: verify one submitted flag code against the packaging-time manifests; "
        "prints only the matching key and exits nonzero when nothing matches",
    )
    args = parser.parse_args()

    if args.verify_code:
        sys.exit(verify_flag_code(args.verify_code))

    if args.flags_only:
        sidequest_participant_leakage_lint()
        flags, _flag1 = generate_flag_material(args.regenerate_flags)
        write_hash_manifest(flags)
        generate_answer_key(json.loads(MANIFEST_PATH.read_text()), flags)
        run_flag_hygiene_lint()
        print("flag material ready: plaintext manifests are untracked organizer-only files")
        return

    if args.option_b:
        if not OPTION_B.exists() or not MANIFEST_B_PATH.exists():
            fail("challenge-app-option-b/ and organizer/injection-manifest-option-b.json must exist")
        manifest_b = json.loads(MANIFEST_B_PATH.read_text())
        # Keep the audit-fragment fixtures in both clean trees in sync with the
        # current packaging-time material, exactly like the Option A flow, so a
        # same-material pair of builds yields observationally identical trees.
        flags_b, _flag1_b = generate_flag_material(args.regenerate_flags)
        sync_audit_fragments(flags_b)
        copy_tree(OPTION_B, OPTION_B_INJECTED, npm_install=False)
        apply_patches(manifest_b, OPTION_B_INJECTED)
        generate_level1_files(manifest_b, OPTION_B_INJECTED, lang="py", write_brief=False)
        leakage_lint(OPTION_B_INJECTED, MANIFEST_B_PATH)
        sidequest_participant_leakage_lint()
        files = participant_files(OPTION_B_INJECTED)
        resolve_anchors(manifest_b, OPTION_B_INJECTED, GT_MANIFEST_B_PATH)
        generate_hidden_tests(manifest_b, HIDDEN_DIR_B, lang="py")

        if not args.skip_tests:
            run_gates_b(manifest_b)

        diff_summary(manifest_b, files, output=OPTION_B_INJECTED)
        run_flag_hygiene_lint()
        print("\nbuild complete: challenge-app-option-b-injected/ regenerated deterministically")
        return

    if args.sidequests_only:
        sidequest_participant_leakage_lint()
        write_source_participant_manifests()
        flags, _flag1 = generate_flag_material(args.regenerate_flags)
        sync_audit_fragments(flags)
        build_sidequests(flags)
        verify_sidequest_pack(flags)
        write_hash_manifest(flags)
        generate_answer_key(json.loads(MANIFEST_PATH.read_text()), flags)
        run_flag_hygiene_lint()
        print("side quest pack rebuilt")
        return

    if not REFERENCE.exists() or not MANIFEST_PATH.exists():
        fail("challenge-app/ and organizer/injection-manifest.json must exist")

    manifest = json.loads(MANIFEST_PATH.read_text())
    flags, _flag1 = generate_flag_material(args.regenerate_flags)
    sync_audit_fragments(flags)
    copy_tree()
    apply_patches(manifest)
    generate_level1_files(manifest)
    leakage_lint()
    sidequest_participant_leakage_lint()
    files = participant_files()
    resolve_anchors(manifest)
    build_sidequests(flags)
    verify_sidequest_pack(flags)
    write_hash_manifest(flags)
    generate_hidden_tests(manifest)
    generate_answer_key(manifest, flags)

    if not args.skip_tests:
        run_gates(manifest)

    diff_summary(manifest, files)
    run_flag_hygiene_lint()
    print("\nbuild complete: challenge-app-injected/ regenerated deterministically")


if __name__ == "__main__":
    main()
