"""Level-submission domain helpers shared by the HTTP router and the worker
(AUD-017 / REM-050, baseline 7.5).

This module owns the level-submission contract that both the participant
router (``routers/levels.py``) and the deadline worker (``auto_submit.py``)
must agree on: the flag payload models and their validation against the
frozen repo version, the location cap, and the draft-to-diff artifact
staging. Both import from here; neither imports the other's internals.

The names keep their historical router spelling (leading underscores
included) so existing importers keep working unchanged. Helper behavior
and docstrings are behavior-identical to the router's last event-scoped
definitions (the deadline and router paths share one event-scoped
_compute_diff_from_draft since PR 99's follow-ups); this is a move, not a
redesign.

This module never touches the gt schema and never decides verdicts:
validation is structural (taxonomy, spans, file existence), and evaluation
stays in the evaluator workers.
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import storage
from .db import uuid7
from .errors import ApiError

CATEGORIES = {
    "logic",
    "input_validation",
    "authentication_authorization",
    "injection",
    "cryptography",
    "resource_handling",
    "concurrency",
    "error_handling",
    "configuration",
    "integration_api_contract",
    "data_handling",
    "other",
}

MAX_LOCATIONS = 5  # Level 2 ordered location list cap (spec 6.4)


def _file_exists(s: Session, challenge_version_id: str, path: str, max_line: int | None = None) -> int | None:
    """Return the file's line count when it exists in the frozen repo, else None."""
    row = s.execute(
        text("SELECT line_count FROM app.challenge_files WHERE challenge_version_id = CAST(:c AS uuid) AND path = :p"),
        {"c": challenge_version_id, "p": path},
    ).first()
    if row is None:
        return None
    return int(row[0])


def _validate_flag(s: Session, flag: FlagIn, level_no: int, challenge_version_id: str, cfg: dict) -> dict:
    """Validate one flag against the frozen repo version. Returns canonical dict."""
    # Review fix (round 3, nit 3): check the kind contract FIRST. The field
    # checks used to run before this guard, so a flags payload on Level 3/4
    # with a short title reported "title required" instead of the actual
    # error - flags cannot be submitted at L3/L4 at all. Unreachable via
    # today's callers (the router gates kind per level); keeps the error
    # honest for future callers.
    if level_no >= 3:
        raise ApiError("SUBMISSION_INVALID", details={"flags": "Levels 3 and 4 submit artifacts, not flags."})
    if not flag.title or len(flag.title.strip()) < 5:
        raise ApiError("SUBMISSION_INVALID", details={"title": "Required, 5-120 characters."})
    if len(flag.title) > 120:
        raise ApiError("SUBMISSION_INVALID", details={"title": "Required, 5-120 characters."})
    if not flag.description or len(flag.description.strip()) < 20:
        raise ApiError("SUBMISSION_INVALID", details={"description": "Required, at least 20 characters."})
    if flag.category not in CATEGORIES:
        raise ApiError("SUBMISSION_INVALID", details={"category": "Category must come from the taxonomy."})
    max_span = int(cfg.get("max_span", 25))
    if level_no == 1 and len(flag.locations) != 1:
        raise ApiError("LOCATION_INVALID", details={"locations": "Level 1 flags carry exactly one location."})
    if level_no == 2 and not (1 <= len(flag.locations) <= MAX_LOCATIONS):
        raise ApiError(
            "LOCATION_INVALID", details={"locations": f"Level 2 flags carry 1 to {MAX_LOCATIONS} ordered locations."}
        )
    canon_locations = []
    for loc in flag.locations:
        line_count = _file_exists(s, challenge_version_id, loc.file_path)
        if line_count is None:
            raise ApiError("FILE_NOT_FOUND", details={"file_path": loc.file_path})
        if loc.line_start > loc.line_end:
            raise ApiError("LOCATION_INVALID", details={"line_range": f"{loc.file_path}: start after end."})
        if loc.line_end - loc.line_start + 1 > max_span:
            raise ApiError("SUBMISSION_INVALID", details={"line_range": f"Span exceeds {max_span} lines."})
        if loc.line_end > max(line_count, 1) + int(cfg.get("location_tolerance_lines", 2)):
            raise ApiError("LOCATION_INVALID", details={"line_range": f"{loc.file_path}: range beyond end of file."})
        canon_locations.append({"file_path": loc.file_path, "line_start": loc.line_start, "line_end": loc.line_end})
    return {
        "title": flag.title.strip(),
        "category": flag.category,
        "claimed_severity": flag.claimed_severity,
        "description": flag.description,
        "evidence": flag.evidence,
        "locations": canon_locations,
        "file_path": canon_locations[0]["file_path"],
        "line_start": canon_locations[0]["line_start"],
        "line_end": canon_locations[0]["line_end"],
    }


def _compute_diff_from_draft(s: Session, user_id: str, event_id: str, level_no: int, challenge_version_id: str) -> str:
    """Unified diff between the frozen base repo and the participant's server
    draft for this level. Computed on the server from authoritative copies."""
    import difflib

    draft_row = (
        s.execute(
            text(
                "SELECT payload FROM app.level_drafts "
                "WHERE author_id = CAST(:u AS uuid) AND event_id = CAST(:e AS uuid) AND level_no = :l"
            ),
            {"u": user_id, "e": event_id, "l": level_no},
        )
        .mappings()
        .first()
    )
    files = (draft_row["payload"] or {}).get("files", {}) if draft_row else {}
    base_rows = (
        s.execute(
            text(
                "SELECT path, content FROM app.challenge_files WHERE challenge_version_id = CAST(:c AS uuid) ORDER BY path"
            ),
            {"c": challenge_version_id},
        )
        .mappings()
        .all()
    )
    base = {r["path"]: r["content"] for r in base_rows}
    out: list[str] = []
    touched = sorted(set(base.keys()) | set(files.keys()))
    for path in touched:
        before = (base.get(path) or "").splitlines(keepends=True)
        after = str(files.get(path) or "").splitlines(keepends=True)
        if before == after:
            continue
        out.extend(difflib.unified_diff(before, after, fromfile=f"a/{path}", tofile=f"b/{path}"))
    return "".join(out)


def _stage_computed_diff(s: Session, member: dict, user_id: str, level_no: int, diff_text: str) -> dict:
    saved = storage.save(user_id, level_no, "diff", f"level{level_no}-draft.diff", diff_text.encode())
    artifact_id = str(uuid7())
    s.execute(
        text(
            "INSERT INTO app.submission_artifacts (id, owner_id, event_id, level_no, kind, filename, sha256, "
            "size_bytes, entry_count, uncompressed_bytes, storage_key, status) "
            "VALUES (CAST(:id AS uuid), CAST(:o AS uuid), CAST(:e AS uuid), :l, 'diff', :fn, :sha, :sz, 0, :ub, :sk, 'staged')"
        ),
        {
            "id": artifact_id,
            "o": user_id,
            "e": str(member["event_id"]),
            "l": level_no,
            "fn": saved["filename"],
            "sha": saved["sha256"],
            "sz": saved["size_bytes"],
            "ub": len(diff_text.encode()),
            "sk": saved["storage_key"],
        },
    )
    return {
        "id": artifact_id,
        "kind": "diff",
        "filename": saved["filename"],
        "sha256": saved["sha256"],
        "size_bytes": saved["size_bytes"],
        "storage_key": saved["storage_key"],
    }


# --- payload models -----------------------------------------------------------


class FlagLocation(BaseModel):
    file_path: str = Field(max_length=500)
    line_start: int = Field(ge=1, le=100000)
    line_end: int = Field(ge=1, le=100000)


class FlagIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    category: str
    description: str = Field(min_length=1, max_length=2000)
    evidence: str | None = Field(default=None, max_length=2000)
    claimed_severity: str | None = Field(default=None, pattern="^(low|medium|high|critical)$")
    locations: list[FlagLocation] = Field(default_factory=list, max_length=MAX_LOCATIONS)
