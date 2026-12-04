"""Structured side-quest authoring regressions (register line 47 P1, ADM-GAP-06D).

Covers the versioned side-quest content schema, the participant/reviewer view
slicing, the stage-config fingerprint provenance, the append-only revision
table (migration 0030), and the fail-closed behavior of the live-transition
content readiness gate when a published revision exists but never reached the
frozen stage config (or drifted / was tampered with).

The scoring fence holds throughout: nothing here writes award units, caps or
weights; the published max_points is validated to EQUAL the frozen cap so a
published promise can never exceed what the ledger enforces.
"""

from __future__ import annotations

import json
import uuid

import pytest
from app.db import app_session
from app.routers.admin import _level_content_readiness_blockers
from app.sidequest import (
    SIDEQUEST_CONTENT_SCHEMA_VERSION,
    SidequestContent,
    content_fingerprint,
    participant_view,
    scoring_consistency_problems,
    stage_config_block,
    validate_stage_config_sidequest,
)
from conftest import STAFF_PW, login
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

VALID_CONTENT = {
    "schema_version": SIDEQUEST_CONTENT_SCHEMA_VERSION,
    "title": "Side Quest: The Silent Stale Cache",
    "participant_instructions": "Find and document the stale-cache behaviour, then submit your notes.",
    "objective": "Locate the cache invalidation defect and record a reproducible walkthrough.",
    "allowed_files": ["src/cache.js", "docs/hints.md"],
    "deliverables": ["A short walkthrough note", "The patch snippet you would apply"],
    "deadline_mode": "level_window",
    "explicit_deadline": None,
    "max_points": "100.00",
    "evaluation_mode": "manual_review",
    "scope": "team",
    "eligibility": "Open to every team that reached Level 3.",
    "max_submissions": 2,
    "late_policy": "not_accepted",
    "review_states": ["submitted", "in_review", "decided"],
    "appeal_handling": "File a dispute in the workspace within 15 minutes of feedback release.",
    "rubric": [{"criterion": "Correct root cause", "guidance": "The walkthrough names the real invalidation gap."}],
    "rubric_notes": "Accept partial notes that identify the file but miss the line.",
}


def _content(**overrides) -> dict:
    return {**VALID_CONTENT, **overrides}


class TestSidequestContentSchema:
    def test_valid_content_parses_and_defaults_are_honored(self):
        parsed = SidequestContent.model_validate(VALID_CONTENT)
        assert parsed.max_submissions == 2
        assert parsed.scope == "team"

    def test_unknown_fields_are_rejected(self):
        with pytest.raises(ValidationError):
            SidequestContent.model_validate(_content(award_units={"SQ-1": 30}))

    def test_automated_evaluation_mode_is_not_publishable(self):
        # ADR-010: the automated runner is unimplemented and untested, so the
        # schema must not let an organizer publish a promise the platform
        # cannot keep. The message must name the reason.
        with pytest.raises(ValueError, match="ADR-010"):
            SidequestContent.model_validate(_content(evaluation_mode="automated"))

    def test_blank_core_fields_are_rejected(self):
        for field in ("title", "participant_instructions", "objective", "eligibility", "appeal_handling"):
            with pytest.raises(ValidationError):
                SidequestContent.model_validate(_content(**{field: "   "}))

    def test_deadline_mode_explicit_requires_a_timestamp(self):
        with pytest.raises(Exception, match="explicit_deadline"):
            SidequestContent.model_validate(_content(deadline_mode="explicit", explicit_deadline=None))
        parsed = SidequestContent.model_validate(
            _content(deadline_mode="explicit", explicit_deadline="2026-12-06T10:30:00+00:00")
        )
        assert parsed.explicit_deadline.startswith("2026-12-06T10:30:00")

    def test_deadline_mode_level_window_rejects_a_timestamp(self):
        with pytest.raises(Exception, match="level_window"):
            SidequestContent.model_validate(
                _content(deadline_mode="level_window", explicit_deadline="2026-12-06T10:30:00+00:00")
            )

    def test_max_points_bounds_and_precision(self):
        with pytest.raises(ValidationError):
            SidequestContent.model_validate(_content(max_points="0"))
        with pytest.raises(ValidationError):
            SidequestContent.model_validate(_content(max_points="10.555"))
        parsed = SidequestContent.model_validate(_content(max_points="100"))
        assert str(parsed.max_points) == "100"

    def test_duplicate_or_blank_list_items_are_rejected(self):
        with pytest.raises(Exception, match="repeat"):
            SidequestContent.model_validate(_content(allowed_files=["a.js", "a.js"]))
        with pytest.raises(Exception, match="blank"):
            SidequestContent.model_validate(_content(deliverables=["  "]))


class TestViewsAndFingerprints:
    def test_participant_view_strips_reviewer_material(self):
        view = participant_view(VALID_CONTENT)
        assert "rubric" not in view
        assert "rubric_notes" not in view
        assert "review_states" not in view
        # everything participant-visible survives the slice
        for key in ("title", "participant_instructions", "objective", "max_points", "scope", "appeal_handling"):
            assert view[key] == VALID_CONTENT[key]

    def test_fingerprint_is_stable_and_covers_the_whole_document(self):
        full = content_fingerprint(VALID_CONTENT)
        assert full.startswith("sha256:") and len(full) == len("sha256:") + 64
        assert full == content_fingerprint(json.loads(json.dumps(VALID_CONTENT)))
        # a reviewer-side edit changes the fingerprint of the full document
        edited = _content(rubric_notes="changed")
        assert content_fingerprint(edited) != full

    def test_stage_config_block_fingerprints_the_shipped_slice(self):
        block = stage_config_block(VALID_CONTENT, version_no=2, published_at="2026-12-04T09:00:00+00:00")
        assert block["version"] == 2
        assert block["content"] == participant_view(VALID_CONTENT)
        # the gate recomputes the fingerprint from the block alone
        assert block["content_fingerprint"] == content_fingerprint(block["content"])
        assert validate_stage_config_sidequest(block) == []

    def test_validate_stage_config_sidequest_names_tampering_and_missing_fields(self):
        block = stage_config_block(VALID_CONTENT, version_no=1, published_at="2026-12-04T09:00:00+00:00")
        tampered = json.loads(json.dumps(block))
        tampered["content"]["max_points"] = "999"
        problems = validate_stage_config_sidequest(tampered)
        assert any("fingerprint" in problem for problem in problems)
        gutted = {"version": 1, "published_at": "2026-12-04T09:00:00+00:00", "content_fingerprint": "sha256:x"}
        problems = validate_stage_config_sidequest(gutted)
        assert any("content object" in problem for problem in problems)
        incomplete = json.loads(json.dumps(block))
        del incomplete["content"]["objective"]
        problems = validate_stage_config_sidequest(incomplete)
        assert any("objective" in problem for problem in problems)

    def test_scoring_consistency_requires_declared_max_points_equal_frozen_cap(self):
        frozen = {"cap_points_per_team_per_stage": 100, "award_units": {"SQ-1": 30}}
        assert scoring_consistency_problems(_content(), frozen) == []
        problems = scoring_consistency_problems(_content(max_points="150"), frozen)
        assert len(problems) == 1
        assert "150" in problems[0] and "100" in problems[0]
        assert "KNOWN_GAPS item 2" in problems[0]
        # no frozen scoring block at all -> fail closed, never silently pass
        assert scoring_consistency_problems(_content(), None) != []
        assert scoring_consistency_problems(_content(), {"award_units": {"SQ-1": 30}}) != []


def _seeded_event_ids() -> tuple[str, str]:
    with app_session() as session:
        row = session.execute(
            text(
                "SELECT e.id, s.id FROM app.events e "
                "JOIN app.stages s ON s.event_id = e.id AND s.kind = 'level' AND s.ordinal = 3 "
                "ORDER BY e.created_at DESC LIMIT 1"
            )
        ).first()
        assert row is not None, "seeded event with a Level 3 stage is required"
        return str(row[0]), str(row[1])


def _tenant_and_user() -> tuple[str, str]:
    with app_session() as session:
        tenant_id = session.execute(text("SELECT id FROM app.tenants LIMIT 1")).scalar_one()
        user_id = session.execute(text("SELECT id FROM app.users ORDER BY created_at LIMIT 1")).scalar_one()
        return str(tenant_id), str(user_id)


def _insert_revision(
    stage_id: str,
    version_no: int,
    tenant_id: str,
    event_id: str,
    user_id: str,
    *,
    status: str = "draft",
    content: dict | None = None,
) -> str:
    content = content or _content()
    revision_id = str(uuid.uuid4())
    with app_session() as session:
        session.execute(
            text(
                "INSERT INTO app.sidequest_revisions "
                "(id, tenant_id, event_id, stage_id, version_no, status, content, content_fingerprint, "
                "source, reason, created_by, published_by, published_at, frozen_at) "
                "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:e AS uuid), CAST(:s AS uuid), :v, "
                "CAST(:st AS varchar), CAST(:c AS jsonb), :fp, 'authored', 'test revision', CAST(:u AS uuid), "
                "CASE WHEN CAST(:st AS varchar) = 'published' THEN CAST(:u AS uuid) END, "
                "CASE WHEN CAST(:st AS varchar) = 'published' THEN now() END, "
                "CASE WHEN CAST(:st AS varchar) = 'published' THEN now() END)"
            ),
            {
                "id": revision_id,
                "t": tenant_id,
                "e": event_id,
                "s": stage_id,
                "v": version_no,
                "st": status,
                "c": json.dumps(content),
                "fp": content_fingerprint(content),
                "u": user_id,
            },
        )
    return revision_id


def _publish_revision(revision_id: str, user_id: str) -> None:
    with app_session() as session:
        session.execute(
            text(
                "UPDATE app.sidequest_revisions SET status = 'published', published_by = CAST(:u AS uuid), "
                "published_at = now(), frozen_at = now() WHERE id = CAST(:id AS uuid)"
            ),
            {"u": user_id, "id": revision_id},
        )


def _update_draft_content(revision_id: str, content: dict) -> None:
    with app_session() as session:
        session.execute(
            text(
                "UPDATE app.sidequest_revisions SET content = CAST(:c AS jsonb), "
                "content_fingerprint = :fp WHERE id = CAST(:id AS uuid)"
            ),
            {"c": json.dumps(content), "fp": content_fingerprint(content), "id": revision_id},
        )


def _set_stage_sidequest_block(stage_id: str, block: dict | None) -> None:
    with app_session() as session:
        session.execute(
            text(
                "UPDATE app.stages SET config = jsonb_set(COALESCE(config, '{}'::jsonb), '{sidequest}', "
                "COALESCE(CAST(:b AS jsonb), 'null'::jsonb)) WHERE id = CAST(:s AS uuid)"
            ),
            {"b": json.dumps(block) if block is not None else None, "s": stage_id},
        )


def _clear_sidequest_block(stage_id: str) -> None:
    with app_session() as session:
        session.execute(
            text("UPDATE app.stages SET config = config - 'sidequest' WHERE id = CAST(:s AS uuid)"),
            {"s": stage_id},
        )


class TestRevisionTableImmutability:
    def test_draft_edits_then_publish_transition_then_frozen(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        revision_id = _insert_revision(stage_id, 1, tenant_id, event_id, user_id)
        # a draft may be edited
        _update_draft_content(revision_id, _content(title="Edited while draft"))
        # draft -> published is the one allowed transition
        _publish_revision(revision_id, user_id)
        # any further change to the published row must be rejected by trigger
        with pytest.raises(Exception, match="published and frozen"):
            _update_draft_content(revision_id, _content(title="Mutation after publish"))
        # and the frozen content survived
        with app_session() as session:
            stored = session.execute(
                text("SELECT content ->> 'title' FROM app.sidequest_revisions WHERE id = CAST(:id AS uuid)"),
                {"id": revision_id},
            ).scalar_one()
        assert stored == "Edited while draft"

    def test_delete_is_rejected_on_draft_and_published_rows(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        draft_id = _insert_revision(stage_id, 2, tenant_id, event_id, user_id)
        published_id = _insert_revision(stage_id, 3, tenant_id, event_id, user_id, status="published")
        for revision_id in (draft_id, published_id):
            with app_session() as session, pytest.raises(Exception, match="append-only"):
                session.execute(
                    text("DELETE FROM app.sidequest_revisions WHERE id = CAST(:id AS uuid)"),
                    {"id": revision_id},
                )

    def test_duplicate_stage_version_inserts_are_rejected_by_unique(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        _insert_revision(stage_id, 4, tenant_id, event_id, user_id)
        with pytest.raises(IntegrityError):
            _insert_revision(stage_id, 4, tenant_id, event_id, user_id)

    def test_published_row_requires_publisher_and_freeze_stamps(self, seeded_db):
        # The table CHECK must reject a hand-crafted published row without
        # provenance (the same invariant the publish endpoint guarantees).
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        with app_session() as session, pytest.raises(IntegrityError):
            session.execute(
                text(
                    "INSERT INTO app.sidequest_revisions "
                    "(id, tenant_id, event_id, stage_id, version_no, status, content, content_fingerprint, "
                    "source, reason, created_by) "
                    "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), CAST(:e AS uuid), CAST(:s AS uuid), 9, "
                    "'published', CAST(:c AS jsonb), :fp, 'authored', 'no provenance', CAST(:u AS uuid))"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "t": tenant_id,
                    "e": event_id,
                    "s": stage_id,
                    "c": json.dumps(_content()),
                    "fp": content_fingerprint(_content()),
                    "u": user_id,
                },
            )


class TestReadinessGate:
    def test_seeded_event_has_no_sidequest_revision_blockers(self, seeded_db):
        # The seed provisions the frozen material through the build pipeline;
        # before the editor is used the new structured check must add nothing.
        event_id, _stage_id = _seeded_event_ids()
        with app_session() as session:
            assert _level_content_readiness_blockers(session, event_id) == []

    def test_draft_revision_is_not_a_live_blocker(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        _insert_revision(stage_id, 10, tenant_id, event_id, user_id, status="draft")
        with app_session() as session:
            assert _level_content_readiness_blockers(session, event_id) == []

    def test_published_revision_missing_from_stage_config_blocks(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        revision_id = _insert_revision(stage_id, 11, tenant_id, event_id, user_id)
        _publish_revision(revision_id, user_id)
        with app_session() as session:
            blockers = _level_content_readiness_blockers(session, event_id)
        assert any("published but" in blocker and "does not carry it" in blocker for blocker in blockers)

    def test_matching_published_revision_passes_readiness(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        revision_id = _insert_revision(stage_id, 12, tenant_id, event_id, user_id)
        _publish_revision(revision_id, user_id)
        with app_session() as session:
            row = (
                session.execute(
                    text(
                        "SELECT version_no, published_at, content FROM app.sidequest_revisions "
                        "WHERE id = CAST(:id AS uuid)"
                    ),
                    {"id": revision_id},
                )
                .mappings()
                .first()
            )
        block = stage_config_block(row["content"], row["version_no"], row["published_at"])
        _set_stage_sidequest_block(stage_id, block)
        with app_session() as session:
            assert _level_content_readiness_blockers(session, event_id) == []

    def test_stale_stage_config_version_blocks(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        v1 = _insert_revision(stage_id, 13, tenant_id, event_id, user_id)
        _publish_revision(v1, user_id)
        with app_session() as session:
            row = (
                session.execute(
                    text(
                        "SELECT version_no, published_at, content FROM app.sidequest_revisions "
                        "WHERE id = CAST(:id AS uuid)"
                    ),
                    {"id": v1},
                )
                .mappings()
                .first()
            )
        _set_stage_sidequest_block(stage_id, stage_config_block(row["content"], row["version_no"], row["published_at"]))
        v2 = _insert_revision(stage_id, 14, tenant_id, event_id, user_id)
        _publish_revision(v2, user_id)
        with app_session() as session:
            blockers = _level_content_readiness_blockers(session, event_id)
        assert any("revision 13" in blocker and "14" in blocker for blocker in blockers)

    def test_tampered_stage_config_block_blocks_with_fingerprint_diagnostic(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        tenant_id, user_id = _tenant_and_user()
        revision_id = _insert_revision(stage_id, 15, tenant_id, event_id, user_id)
        _publish_revision(revision_id, user_id)
        with app_session() as session:
            row = (
                session.execute(
                    text(
                        "SELECT version_no, published_at, content FROM app.sidequest_revisions "
                        "WHERE id = CAST(:id AS uuid)"
                    ),
                    {"id": revision_id},
                )
                .mappings()
                .first()
            )
        block = stage_config_block(row["content"], row["version_no"], row["published_at"])
        block["content"]["max_points"] = "999"
        _set_stage_sidequest_block(stage_id, block)
        with app_session() as session:
            blockers = _level_content_readiness_blockers(session, event_id)
        assert any("fingerprint" in blocker for blocker in blockers)

    def test_stage_block_without_revision_blocks(self, seeded_db):
        event_id, stage_id = _seeded_event_ids()
        block = stage_config_block(_content(), version_no=1, published_at="2026-12-04T09:00:00+00:00")
        _set_stage_sidequest_block(stage_id, block)
        try:
            with app_session() as session:
                blockers = _level_content_readiness_blockers(session, event_id)
            assert any("no published revision exists" in blocker for blocker in blockers)
        finally:
            _clear_sidequest_block(stage_id)

    def test_non_object_stage_block_is_a_named_blocker_not_a_500(self, seeded_db):
        # A hand-edited non-object block must fail closed with a named
        # diagnostic on the live transition, never as an AttributeError 500
        # from the version comparison.
        event_id, stage_id = _seeded_event_ids()
        _set_stage_sidequest_block(stage_id, "junk-string")
        with app_session() as session:
            blockers = _level_content_readiness_blockers(session, event_id)
        assert any("must be an object" in blocker for blocker in blockers)


class TestLiveTransitionHttp:
    def _bootstrap_event(self, organizer: TestClient) -> str:
        response = organizer.post(
            "/v1/admin/events",
            json={
                "name": "Sidequest Gate Event",
                "slug": f"sidequest-gate-{uuid.uuid4().hex[:12]}",
                "duration_minutes": 90,
                "max_participants": 8,
                "max_teams": 2,
            },
        )
        assert response.status_code == 201, response.text
        event_id = response.json()["event_id"]
        for status in ("configured", "ready"):
            response = organizer.post(
                f"/v1/admin/events/{event_id}/status", json={"status": status, "reason": f"sidequest {status}"}
            )
            assert response.status_code == 200, response.text
        response = organizer.post(f"/v1/admin/events/{event_id}/levels/bootstrap")
        assert response.status_code == 200, response.text
        return event_id

    def test_published_revision_without_stage_config_blocks_the_live_transition(self, client):
        organizer = TestClient(client.app)
        token = login(client, "organizer@example.com")["access_token"]
        organizer.headers.update({"Authorization": f"Bearer {token}"})
        assert organizer.post("/v1/auth/step-up", json={"password": STAFF_PW}).status_code == 200
        event_id = self._bootstrap_event(organizer)

        with app_session() as session:
            stage_id = session.execute(
                text("SELECT id FROM app.stages WHERE event_id = CAST(:e AS uuid) AND kind = 'level' AND ordinal = 3"),
                {"e": event_id},
            ).scalar_one()
        tenant_id, user_id = _tenant_and_user()
        _insert_revision(str(stage_id), 20, tenant_id, event_id, str(user_id), status="published")

        response = organizer.post(
            f"/v1/admin/events/{event_id}/status", json={"status": "live", "reason": "sidequest gate live"}
        )
        assert response.status_code == 422, response.text
        blockers = response.json()["error"]["details"]["level_content"]
        assert any("revision 20" in blocker and "does not carry it" in blocker for blocker in blockers)
        with app_session() as session:
            assert (
                session.execute(
                    text("SELECT status FROM app.events WHERE id = CAST(:e AS uuid)"), {"e": event_id}
                ).scalar_one()
                == "ready"
            )
        _clear_sidequest_block(str(stage_id))
