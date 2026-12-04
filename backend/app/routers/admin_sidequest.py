"""Admin authoring API for the versioned Level 3 side quest (ADM-GAP-06D).

Organizers author the side quest as VERSIONED revisions: create a draft,
edit it while draft, preview it as participant and reviewer, then publish it
with an audited reason. Publishing freezes the revision (append-only trigger,
migration 0030) and copies the participant-visible slice into the Level 3
stage config, where the gate-checked workspace entry delivers it.

Guards (AGENTS.md invariants):

- organizer role plus fresh step-up on every mutation; reads stay
  organizer-scoped without step-up (same split as the event-config routes);
- every query and mutation is tenant-scoped through require_event_in_tenant;
- no ground-truth access: this module touches app schema rows only, never
  gt, flags, answer keys or hidden tests;
- no scoring values are written: the published max_points must EQUAL the
  frozen event-config cap (owner-ratified scoring, KNOWN_GAPS item 2), and
  publishing is blocked once the Level 3 stage has started so a live rubric
  is never silently mutated (corrections are new revisions).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..audit import audit_write
from ..db import app_session, uuid7
from ..deps import Principal, require_organizer, step_up_verified
from ..errors import ApiError
from ..sidequest import (
    PUBLISHABLE_STAGE_STATUSES,
    SidequestContent,
    canonical_content,
    content_fingerprint,
    participant_view,
    scoring_consistency_problems,
    stage_config_block,
)
from ..tenancy import require_event_in_tenant

router = APIRouter(tags=["admin-sidequest"])


class SidequestRevisionIn(BaseModel):
    content: SidequestContent
    reason: str = Field(min_length=4, max_length=500)


class SidequestRevisionUpdateIn(BaseModel):
    content: SidequestContent
    reason: str = Field(min_length=4, max_length=500)
    # Optimistic-concurrency guard: when the client supplies the fingerprint
    # it based its edit on, a stale tab gets 412 DRAFT_VERSION_CONFLICT
    # instead of silently overwriting a concurrent editor's draft.
    if_unchanged_fingerprint: str | None = Field(default=None, max_length=80)


class SidequestPublishIn(BaseModel):
    reason: str = Field(min_length=4, max_length=500)


def _level3_stage_for_event(session, event_id: str) -> dict:
    """The event's Level 3 stage row, locked for the revision read-modify-write."""
    row = (
        session.execute(
            text(
                "SELECT id, name, status, config, starts_at FROM app.stages "
                "WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal = 3 "
                "FOR UPDATE"
            ),
            {"e": event_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError(
            "VALIDATION_ERROR",
            details={"level": "no Level 3 stage for this event; run level bootstrap first"},
        )
    return dict(row)


def _revision_tenant_scoped(session, event_id: str, version_no: int) -> dict:
    row = (
        session.execute(
            text(
                "SELECT id, version_no, status, content, content_fingerprint, source, reason, "
                "created_by, created_at, published_by, published_at, frozen_at "
                "FROM app.sidequest_revisions "
                "WHERE event_id = CAST(:e AS uuid) AND version_no = :v"
            ),
            {"e": event_id, "v": version_no},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError("NOT_FOUND")
    return dict(row)


@router.post("/admin/events/{event_id}/sidequest/revisions", status_code=201)
def create_sidequest_revision(
    event_id: str, body: SidequestRevisionIn, request: Request, p: Principal = Depends(require_organizer)
):
    """Open a new draft side-quest revision (one open draft at a time)."""
    p = step_up_verified(request, p)
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        stage = _level3_stage_for_event(s, event_id)
        open_draft = s.execute(
            text(
                "SELECT version_no FROM app.sidequest_revisions "
                "WHERE stage_id = CAST(:s AS uuid) AND status = 'draft'"
            ),
            {"s": str(stage["id"])},
        ).first()
        if open_draft is not None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "draft": (
                        f"revision {int(open_draft[0])} is already open for this side quest; "
                        "edit it or publish it before opening another"
                    )
                },
            )
        version_no = (
            s.execute(
                text(
                    "SELECT COALESCE(MAX(version_no), 0) + 1 FROM app.sidequest_revisions "
                    "WHERE stage_id = CAST(:s AS uuid)"
                ),
                {"s": str(stage["id"])},
            ).scalar_one()
        )
        content = body.content.model_dump(mode="json")
        fingerprint = content_fingerprint(content)
        revision_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.sidequest_revisions "
                "(id, tenant_id, event_id, stage_id, version_no, status, content, content_fingerprint, "
                "source, reason, created_by) "
                "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:e AS uuid), CAST(:s AS uuid), :v, "
                "'draft', CAST(:c AS jsonb), :fp, 'authored', :reason, CAST(:u AS uuid))"
            ),
            {
                "id": revision_id,
                "t": p.tenant_id,
                "e": event_id,
                "s": str(stage["id"]),
                "v": int(version_no),
                "c": canonical_content(content),
                "fp": fingerprint,
                "reason": body.reason,
                "u": p.id,
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="sidequest.revision_created",
            entity_type="sidequest_revision",
            entity_id=revision_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"version_no": int(version_no), "content_fingerprint": fingerprint, "reason": body.reason},
        )
    return {"ok": True, "revision_id": revision_id, "version_no": int(version_no), "content_fingerprint": fingerprint}


class SidequestImportIn(BaseModel):
    """A prepared versioned content package (the same validated document the
    editor produces). Import never bypasses schema validation and never
    publishes: the imported revision lands as a draft the organizer previews
    and publishes through the standard flow."""

    content: SidequestContent
    reason: str = Field(min_length=4, max_length=500)


@router.post("/admin/events/{event_id}/sidequest/import", status_code=201)
def import_sidequest_package(
    event_id: str, body: SidequestImportIn, request: Request, p: Principal = Depends(require_organizer)
):
    """Import a prepared content package as a new DRAFT side-quest revision.

    Owner recommendation on file: a validated versioned content-package import
    path alongside the in-console editor. The document is validated by the same
    SidequestContent model, fingerprinted server-side and recorded with
    source='imported' so the audit trail distinguishes console authoring from
    package import. One open draft at a time; publishing stays the separate,
    audited freeze action.
    """
    p = step_up_verified(request, p)
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        stage = _level3_stage_for_event(s, event_id)
        open_draft = s.execute(
            text(
                "SELECT version_no FROM app.sidequest_revisions "
                "WHERE stage_id = CAST(:s AS uuid) AND status = 'draft'"
            ),
            {"s": str(stage["id"])},
        ).first()
        if open_draft is not None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "draft": (
                        f"revision {int(open_draft[0])} is already open for this side quest; "
                        "edit it or publish it before importing another"
                    )
                },
            )
        version_no = (
            s.execute(
                text(
                    "SELECT COALESCE(MAX(version_no), 0) + 1 FROM app.sidequest_revisions "
                    "WHERE stage_id = CAST(:s AS uuid)"
                ),
                {"s": str(stage["id"])},
            ).scalar_one()
        )
        content = body.content.model_dump(mode="json")
        fingerprint = content_fingerprint(content)
        revision_id = str(uuid7())
        s.execute(
            text(
                "INSERT INTO app.sidequest_revisions "
                "(id, tenant_id, event_id, stage_id, version_no, status, content, content_fingerprint, "
                "source, reason, created_by) "
                "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:e AS uuid), CAST(:s AS uuid), :v, "
                "'draft', CAST(:c AS jsonb), :fp, 'imported', :reason, CAST(:u AS uuid))"
            ),
            {
                "id": revision_id,
                "t": p.tenant_id,
                "e": event_id,
                "s": str(stage["id"]),
                "v": int(version_no),
                "c": canonical_content(content),
                "fp": fingerprint,
                "reason": body.reason,
                "u": p.id,
            },
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="sidequest.revision_imported",
            entity_type="sidequest_revision",
            entity_id=revision_id,
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"version_no": int(version_no), "content_fingerprint": fingerprint, "reason": body.reason},
        )
    return {"ok": True, "revision_id": revision_id, "version_no": int(version_no), "content_fingerprint": fingerprint}


@router.get("/admin/events/{event_id}/sidequest/revisions")


@router.get("/admin/events/{event_id}/sidequest/revisions")
def list_sidequest_revisions(event_id: str, p: Principal = Depends(require_organizer)):
    """Revision metadata plus which revision the frozen stage config carries."""
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        stage = s.execute(
            text(
                "SELECT id, config FROM app.stages "
                "WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal = 3"
            ),
            {"e": event_id},
        ).mappings().first()
        if stage is None:
            raise ApiError(
                "VALIDATION_ERROR",
                details={"level": "no Level 3 stage for this event; run level bootstrap first"},
            )
        rows = (
            s.execute(
                text(
                    "SELECT id, version_no, status, source, reason, content_fingerprint, "
                    "created_at, published_at, frozen_at "
                    "FROM app.sidequest_revisions WHERE stage_id = CAST(:s AS uuid) "
                    "ORDER BY version_no DESC"
                ),
                {"s": str(stage["id"])},
            )
            .mappings()
            .all()
        )
    stage_cfg = stage["config"] or {}
    live = stage_cfg.get("sidequest") or {}
    return {
        "event_id": event_id,
        "stage_id": str(stage["id"]),
        "live_version": live.get("version") if isinstance(live, dict) else None,
        "revisions": [dict(row) for row in rows],
    }


@router.get("/admin/events/{event_id}/sidequest/revisions/{version_no}")
def get_sidequest_revision(event_id: str, version_no: int, p: Principal = Depends(require_organizer)):
    """Full revision content (authoring view; reviewer rubric included)."""
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        row = _revision_tenant_scoped(s, event_id, version_no)
    return {
        "event_id": event_id,
        "version_no": row["version_no"],
        "status": row["status"],
        "source": row["source"],
        "reason": row["reason"],
        "content": row["content"],
        "content_fingerprint": row["content_fingerprint"],
        "created_at": row["created_at"].isoformat(),
        "published_at": row["published_at"].isoformat() if row["published_at"] else None,
        "frozen_at": row["frozen_at"].isoformat() if row["frozen_at"] else None,
    }


@router.put("/admin/events/{event_id}/sidequest/revisions/{version_no}")
def update_sidequest_revision(
    event_id: str,
    version_no: int,
    body: SidequestRevisionUpdateIn,
    request: Request,
    p: Principal = Depends(require_organizer),
):
    """Edit a DRAFT revision; published revisions are immutable (migration 0030)."""
    p = step_up_verified(request, p)
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        row = _revision_tenant_scoped(s, event_id, version_no)
        if (
            body.if_unchanged_fingerprint is not None
            and body.if_unchanged_fingerprint != row["content_fingerprint"]
        ):
            raise ApiError(
                "DRAFT_VERSION_CONFLICT",
                message="This side-quest draft was changed in another tab.",
            )
        content = body.content.model_dump(mode="json")
        fingerprint = content_fingerprint(content)
        # The status='draft' predicate rides in the UPDATE itself (not just the
        # pre-read above): a publish committing between the read and this write
        # must surface as SIDEQUEST_REVISION_FROZEN, not as a 500 from the
        # immutability trigger re-evaluating the now-published row.
        updated = s.execute(
            text(
                "UPDATE app.sidequest_revisions SET content = CAST(:c AS jsonb), "
                "content_fingerprint = :fp WHERE id = CAST(:id AS uuid) AND status = 'draft' "
                "RETURNING id"
            ),
            {"c": canonical_content(content), "fp": fingerprint, "id": str(row["id"])},
        ).first()
        if updated is None:
            raise ApiError(
                "SIDEQUEST_REVISION_FROZEN",
                details={"version_no": f"revision {version_no} is published and frozen."},
            )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="sidequest.revision_updated",
            entity_type="sidequest_revision",
            entity_id=str(row["id"]),
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={"version_no": int(version_no), "content_fingerprint": fingerprint, "reason": body.reason},
        )
    return {"ok": True, "version_no": int(version_no), "content_fingerprint": fingerprint}


@router.post("/admin/events/{event_id}/sidequest/revisions/{version_no}/publish")
def publish_sidequest_revision(
    event_id: str,
    version_no: int,
    body: SidequestPublishIn,
    request: Request,
    p: Principal = Depends(require_organizer),
):
    """Freeze a draft revision and copy it into the Level 3 stage config.

    Fail-closed checks before any write: the Level 3 stage must not have
    started (PUBLISHABLE_STAGE_STATUSES), and the declared max_points must
    equal the frozen event-config cap so the published promise never exceeds
    what the ledger enforces. The stage row is locked FOR UPDATE across the
    revision flip and the config copy, so concurrent publishes serialize.
    """
    p = step_up_verified(request, p)
    with app_session() as s:
        event = require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        stage = _level3_stage_for_event(s, event_id)
        if stage["status"] not in PUBLISHABLE_STAGE_STATUSES:
            raise ApiError(
                "VALIDATION_ERROR",
                details={
                    "stage_status": (
                        f"Level 3 stage is {stage['status']!r}; a revision can only be published "
                        "before the level starts. Corrections go into a new revision."
                    )
                },
            )
        row = _revision_tenant_scoped(s, event_id, version_no)
        if row["status"] != "draft":
            raise ApiError(
                "SIDEQUEST_REVISION_FROZEN",
                details={"version_no": f"revision {version_no} is already published."},
            )
        problems = scoring_consistency_problems(row["content"], (event["config"] or {}).get("sidequest"))
        if problems:
            raise ApiError("VALIDATION_ERROR", details={"max_points": problems[0]})
        published_at = s.execute(text("SELECT now()")).scalar_one()
        # draft -> published is the ONE update the immutability trigger allows.
        # The status='draft' predicate and RETURNING keep the flip atomic: a
        # draft edit committing between the unlocked read above and this write
        # is the content that gets frozen AND shipped (the block is built from
        # the RETURNING row), so the provenance record can never disagree with
        # the participant package; a concurrent publish loses here with 409.
        flipped = s.execute(
            text(
                "UPDATE app.sidequest_revisions SET status = 'published', "
                "published_by = CAST(:u AS uuid), published_at = :pa, frozen_at = :pa "
                "WHERE id = CAST(:id AS uuid) AND status = 'draft' "
                "RETURNING content, content_fingerprint"
            ),
            {"u": p.id, "pa": published_at, "id": str(row["id"])},
        ).mappings().first()
        if flipped is None:
            raise ApiError(
                "SIDEQUEST_REVISION_FROZEN",
                details={"version_no": f"revision {version_no} was published by another action."},
            )
        content = flipped["content"]
        fingerprint = flipped["content_fingerprint"]
        block = stage_config_block(content, int(version_no), published_at)
        s.execute(
            text(
                "UPDATE app.stages SET config = jsonb_set(COALESCE(config, '{}'::jsonb), "
                "'{sidequest}', CAST(:b AS jsonb)) WHERE id = CAST(:s AS uuid)"
            ),
            {"b": canonical_content(block), "s": str(stage["id"])},
        )
        audit_write(
            s,
            actor_id=p.id,
            actor_role=p.role,
            action="sidequest.revision_published",
            entity_type="sidequest_revision",
            entity_id=str(row["id"]),
            request_id=request.state.request_id,
            event_scope=f"event:{event_id}",
            details={
                "version_no": int(version_no),
                "stage_id": str(stage["id"]),
                "content_fingerprint": fingerprint,
                "reason": body.reason,
            },
        )
    return {
        "ok": True,
        "version_no": int(version_no),
        # fingerprint over the full authored document (matches GET revision)
        "content_fingerprint": fingerprint,
        # fingerprint over the participant slice the frozen stage config ships
        # (matches the stage-config block the readiness gate recomputes)
        "stage_content_fingerprint": block["content_fingerprint"],
        "stage_id": str(stage["id"]),
    }


@router.get("/admin/events/{event_id}/sidequest/revisions/{version_no}/preview")
def preview_sidequest_revision(
    event_id: str,
    version_no: int,
    audience: str = Query(default="participant", pattern="^(participant|reviewer)$"),
    p: Principal = Depends(require_organizer),
):
    """Exactly what the chosen audience will see for this revision.

    The participant slice is the content the frozen stage config ships through
    the Level-3-gated workspace entry; the reviewer slice adds the rubric,
    rubric notes and review states. No state changes.
    """
    with app_session() as s:
        require_event_in_tenant(s, event_id, p.tenant_id)  # REM-001 tenant scope
        row = _revision_tenant_scoped(s, event_id, version_no)
    content = row["content"]
    if audience == "reviewer":
        view = dict(content)
        view["status"] = row["status"]
        view["version_no"] = row["version_no"]
        return {"audience": "reviewer", "preview": view}
    return {
        "audience": "participant",
        "preview": {**participant_view(content), "status": row["status"], "version_no": row["version_no"]},
    }
