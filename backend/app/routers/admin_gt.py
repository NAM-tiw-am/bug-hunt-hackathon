"""GT-authoring endpoints — the answer-key write surface (REM-002 Wave 2).

Moved VERBATIM from ``routers/admin.py`` (Wave 2): identical route paths,
decorators, dependencies (``step_up_verified``), request models, status codes
and handler bodies — only the module boundary changed, so the admin UI and
every API contract stay exactly as before. These routes are mounted ONLY in
the staff app (``app/staff_app.py`` STAFF_ROUTERS, after ``admin``) and in the
transitional combined shim; never in the participant app (enforced by
``backend/tests/test_process_isolation.py`` and
``config.validate_participant_startup``).

Writes go through the process-isolated ``gt_session`` (``app/db_gt.py``; the
staff app lifespan initializes it with the staff GT DSN). The two-session
transaction boundary (app-session ``FOR UPDATE`` lock on
``app.challenge_versions`` + separate GT-session write — serialized but NOT
atomic, spec §5.4), the step-up + organizer auth, the freeze rules
(``GROUND_TRUTH_LOCKED`` unless draft/reviewed), tenant scoping and the
GT-session audit writes are documented in and enforced via
``app/gt_authoring.py``. Wave 3 swaps the credential behind ``gt_session`` to
the narrowly scoped ``gt_author`` role.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ..audit import audit_write
from ..db import app_session, uuid7
from ..db_gt import gt_session
from ..deps import Principal, step_up_verified
from ..errors import ApiError
from ..gt_authoring import _compute_anchor_hash, _editable_challenge_lock
from ..tenancy import require_challenge_in_tenant

router = APIRouter(tags=["admin"])


class BugLocationIn(BaseModel):
    """F-C-18: bug locations were untyped dicts; malformed or missing keys
    raised KeyError/DB errors inside the gt session (500). The fields mirror
    gt.gt_locations: file_path VARCHAR(500), positive line integers."""

    file_path: str = Field(min_length=1, max_length=500)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    is_primary: bool = True


class BugAliasIn(BaseModel):
    """F-C-18: aliases were untyped dicts; weights must fit NUMERIC(3,2)."""

    keyword: str = Field(min_length=1, max_length=120)
    weight: float = Field(default=1.0, ge=0, le=9.99)


class BugIn(BaseModel):
    code: str = Field(max_length=40)
    title: str
    severity: str = Field(pattern="^(low|medium|high|critical)$")
    category: str
    points: float = Field(gt=0, le=1000)
    root_cause_group: str
    explanation: str
    fix_guidance: str | None = None
    locations: list[BugLocationIn] = Field(default_factory=list, max_length=8)
    aliases: list[BugAliasIn] = Field(default_factory=list, max_length=12)


@router.post("/admin/challenges/{challenge_id}/ground-truth/bugs", status_code=201)
def add_bug(challenge_id: str, body: BugIn, request: Request, p: Principal = Depends(step_up_verified)):
    """Writes ground truth via the process-isolated GT authoring identity (Wave 3: gt_author) only (DAT-03)."""
    # REM-008: validate every location against the challenge's uploaded files.
    # The file must exist in app.challenge_files and the line range must fit
    # inside its line_count. We compute a canonical anchor_hash for each
    # location so a revision can re-verify the bug is still anchored.
    with app_session() as s:
        require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
        file_rows = (
            s.execute(
                text("SELECT path, line_count FROM app.challenge_files WHERE challenge_version_id = CAST(:c AS uuid)"),
                {"c": challenge_id},
            )
            .mappings()
            .all()
        )
    file_index: dict[str, int] = {str(r["path"]): int(r["line_count"]) for r in file_rows}
    for loc in body.locations:
        if loc.line_end < loc.line_start:
            raise ApiError("VALIDATION_ERROR", details={"locations": "line_end must be >= line_start."})
        line_count = file_index.get(loc.file_path)
        if line_count is None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"locations": f"file_path '{loc.file_path}' is not part of this challenge."},
            )
        if loc.line_start < 1 or loc.line_end > line_count:
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "locations": (
                        f"line range {loc.line_start}-{loc.line_end} is out of bounds for "
                        f"'{loc.file_path}' (file has {line_count} lines)."
                    )
                },
            )
    with _editable_challenge_lock(challenge_id, p.tenant_id), gt_session() as gts:
        bug_id = str(uuid7())
        gts.execute(
            text(
                "INSERT INTO gt.gt_bugs (id, challenge_version_id, code, title, severity, category, points, root_cause_group, explanation, fix_guidance) "
                "VALUES (CAST(:id AS uuid), CAST(:c AS uuid), :code, :title, :sev, :cat, :pts, :rcg, :expl, :fix)"
            ),
            {
                "id": bug_id,
                "c": challenge_id,
                "code": body.code,
                "title": body.title,
                "sev": body.severity,
                "cat": body.category,
                "pts": body.points,
                "rcg": body.root_cause_group,
                "expl": body.explanation,
                "fix": body.fix_guidance,
            },
        )
        for loc in body.locations:
            if loc.line_end < loc.line_start:
                raise ApiError(
                    "VALIDATION_ERROR", details={"locations": f"line_end < line_start for '{loc.file_path}'."}
                )
            anchor = _compute_anchor_hash(loc.file_path, loc.line_start, loc.line_end)
            gts.execute(
                text(
                    "INSERT INTO gt.gt_locations (id, bug_id, file_path, line_start, line_end, is_primary, anchor_hash) "
                    "VALUES (CAST(:id AS uuid), CAST(:b AS uuid), :fp, :ls, :le, :prim, :ah)"
                ),
                {
                    "id": str(uuid7()),
                    "b": bug_id,
                    "fp": loc.file_path,
                    "ls": loc.line_start,
                    "le": loc.line_end,
                    "prim": loc.is_primary,
                    "ah": anchor,
                },
            )
        for al in body.aliases:
            gts.execute(
                text(
                    "INSERT INTO gt.gt_aliases (id, bug_id, keyword, weight) VALUES (CAST(:id AS uuid), CAST(:b AS uuid), :kw, :w)"
                ),
                {"id": str(uuid7()), "b": bug_id, "kw": al.keyword, "w": al.weight},
            )
        audit_write(
            gts,
            actor_id=p.id,
            actor_role=p.role,
            action="gt.bug_added",
            entity_type="gt_bug",
            entity_id=bug_id,
            request_id=request.state.request_id,
            details={"code": body.code},
            event_scope=f"challenge:{challenge_id}",
        )

    return {"bug_id": bug_id}


class FlagIn(BaseModel):
    flag_key: str = Field(min_length=1, max_length=40)
    code: str = Field(min_length=4, max_length=200)
    points: float = Field(gt=0, le=500)
    max_awards: int = Field(default=99, ge=1)


class FlagPatchIn(BaseModel):
    flag_key: str | None = Field(default=None, min_length=1, max_length=40)
    code: str | None = Field(default=None, min_length=4, max_length=200)
    points: float | None = Field(default=None, gt=0, le=500)
    max_awards: int | None = Field(default=None, ge=1)


@router.get("/admin/challenges/{challenge_id}/ground-truth/flags")
def list_ground_truth_flags(challenge_id: str, p: Principal = Depends(step_up_verified)):
    """Return editable flag metadata only; neither plaintext codes nor hashes are exposed."""
    with app_session() as s:
        require_challenge_in_tenant(s, challenge_id, p.tenant_id)  # REM-001 tenant scope
    with gt_session() as gts:
        rows = (
            gts.execute(
                text(
                    "SELECT id, flag_key, points, max_awards, position_label, created_at "
                    "FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                    "ORDER BY created_at, flag_key"
                ),
                {"c": challenge_id},
            )
            .mappings()
            .all()
        )
    return {"flags": [dict(row) for row in rows]}


@router.post("/admin/challenges/{challenge_id}/ground-truth/flags", status_code=201)
def add_flag(challenge_id: str, body: FlagIn, request: Request, p: Principal = Depends(step_up_verified)):
    """F-C-07: flags are ground truth and must obey the same challenge-status
    lock as add_bug. The status check and the insert run in ONE gt transaction:
    the challenge row is locked FOR UPDATE, so a concurrent freeze/publish is
    serialized against the flag write and can no longer interleave (TOCTOU).
    """
    from ..security import flag_code_hash

    with _editable_challenge_lock(challenge_id, p.tenant_id):
        try:
            with gt_session() as gts:
                code_hash = flag_code_hash(body.code)
                # Exact re-post (same flag key AND same code) is idempotent (F-C-07).
                exact_duplicate = gts.execute(
                    text(
                        "SELECT id FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND flag_key = :k AND code_hash = :h"
                    ),
                    {"c": challenge_id, "k": body.flag_key, "h": code_hash},
                ).first()
                if exact_duplicate is not None:
                    return {"flag_id": str(exact_duplicate[0]), "ok": True}
                # Same flag key with a DIFFERENT code is rejected.
                duplicate_key = gts.execute(
                    text(
                        "SELECT 1 FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND flag_key = :k AND code_hash <> :h"
                    ),
                    {"c": challenge_id, "k": body.flag_key, "h": code_hash},
                ).first()
                if duplicate_key:
                    raise ApiError("VALIDATION_ERROR", details={"flag_key": "This flag key already exists."})
                flag_id = gts.execute(
                    text(
                        "INSERT INTO gt.gt_flags (id, challenge_version_id, flag_key, code_hash, points, max_awards) "
                        "VALUES (CAST(:id AS uuid), CAST(:c AS uuid), :k, :h, :pts, :ma) "
                        "ON CONFLICT DO NOTHING RETURNING id"
                    ),
                    {
                        "id": str(uuid7()),
                        "c": challenge_id,
                        "k": body.flag_key,
                        "h": code_hash,
                        "pts": body.points,
                        "ma": body.max_awards,
                    },
                ).scalar_one_or_none()
                if flag_id is None:
                    raise ApiError(
                        "VALIDATION_ERROR", details={"code": "This flag code already exists for this challenge."}
                    )
                audit_write(
                    gts,
                    actor_id=p.id,
                    actor_role=p.role,
                    action="gt.flag_added",
                    entity_type="gt_flag",
                    entity_id=str(flag_id),
                    request_id=request.state.request_id,
                    details={"flag_key": body.flag_key},
                    event_scope=f"challenge:{challenge_id}",
                )
        except IntegrityError:
            raise ApiError("VALIDATION_ERROR", details={"flag": "This flag key or code already exists."}) from None
        return {"flag_id": str(flag_id), "ok": True}


@router.patch("/admin/challenges/{challenge_id}/ground-truth/flags/{flag_id}")
def update_ground_truth_flag(
    challenge_id: str,
    flag_id: str,
    body: FlagPatchIn,
    request: Request,
    p: Principal = Depends(step_up_verified),
):
    from ..security import flag_code_hash

    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise ApiError("VALIDATION_ERROR", details={"body": "Provide at least one field to update."})
    if any(value is None for value in changes.values()):
        raise ApiError("VALIDATION_ERROR", details={"body": "Fields may be omitted, but cannot be null."})
    with _editable_challenge_lock(challenge_id, p.tenant_id):
        try:
            with gt_session() as gts:
                current = (
                    gts.execute(
                        text(
                            "SELECT id, flag_key, code_hash, points, max_awards "
                            "FROM gt.gt_flags WHERE id = CAST(:id AS uuid) "
                            "AND challenge_version_id = CAST(:c AS uuid) FOR UPDATE"
                        ),
                        {"id": flag_id, "c": challenge_id},
                    )
                    .mappings()
                    .first()
                )
                if current is None:
                    raise ApiError("NOT_FOUND")

                flag_key = changes.get("flag_key", current["flag_key"])
                code_hash = flag_code_hash(changes["code"]) if "code" in changes else current["code_hash"]
                points = changes.get("points", current["points"])
                max_awards = changes.get("max_awards", current["max_awards"])

                duplicate_key = gts.execute(
                    text(
                        "SELECT 1 FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND flag_key = :k AND id <> CAST(:id AS uuid)"
                    ),
                    {"c": challenge_id, "k": flag_key, "id": flag_id},
                ).first()
                if duplicate_key:
                    raise ApiError("VALIDATION_ERROR", details={"flag_key": "This flag key already exists."})
                duplicate_code = gts.execute(
                    text(
                        "SELECT 1 FROM gt.gt_flags WHERE challenge_version_id = CAST(:c AS uuid) "
                        "AND code_hash = :h AND id <> CAST(:id AS uuid)"
                    ),
                    {"c": challenge_id, "h": code_hash, "id": flag_id},
                ).first()
                if duplicate_code:
                    raise ApiError("VALIDATION_ERROR", details={"code": "This flag code already exists."})

                gts.execute(
                    text(
                        "UPDATE gt.gt_flags SET flag_key = :k, code_hash = :h, points = :pts, max_awards = :ma "
                        "WHERE id = CAST(:id AS uuid) AND challenge_version_id = CAST(:c AS uuid)"
                    ),
                    {"k": flag_key, "h": code_hash, "pts": points, "ma": max_awards, "id": flag_id, "c": challenge_id},
                )
                audit_write(
                    gts,
                    actor_id=p.id,
                    actor_role=p.role,
                    action="gt.flag_updated",
                    entity_type="gt_flag",
                    entity_id=flag_id,
                    request_id=request.state.request_id,
                    event_scope=f"challenge:{challenge_id}",
                    details={"flag_key": flag_key, "code_changed": "code" in changes},
                )
        except IntegrityError:
            raise ApiError("VALIDATION_ERROR", details={"flag": "This flag key or code already exists."}) from None
        return {"ok": True, "flag_id": flag_id}
