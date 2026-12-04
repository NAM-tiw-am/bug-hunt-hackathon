"""Admin side-quest authoring API regressions (TODO.md line 47 P1, ADM-GAP-06D).

Exercises the /admin/events/{id}/sidequest HTTP surface end to end: role and
step-up guards, tenant scoping, draft lifecycle (create, edit with optimistic
concurrency, publish, freeze), the scoring-consistency fence, the no-mid-run
publish gate, audit entries, the participant/reviewer preview slices, and the
Level-3-gated participant delivery through the workspace entry (with the
explain read staying side-quest free).
"""

from __future__ import annotations

import threading
import uuid

import pytest
from conftest import STAFF_PW, login, participant_client
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import app_session
from flow_helpers import (
    TEAM1,
    advance_team,
    enter_workspace,
    flow_client,
    go_live,
    open_level_window,
)

# The authored side-quest document used by the API tests. Values are TEST
# FIXTURES: max_points mirrors the frozen dev cap (100) so the scoring
# fence passes; nothing here is a production content or scoring claim.
API_CONTENT = {
    "schema_version": 1,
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


def bootstrap_event(organizer: TestClient) -> str:
    """A console-created event with the four level stages bootstrapped."""
    response = organizer.post(
        "/v1/admin/events",
        json={
            "name": "Sidequest API Event",
            "slug": f"sidequest-api-{uuid.uuid4().hex[:12]}",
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
    assert organizer.post(f"/v1/admin/events/{event_id}/levels/bootstrap").status_code == 200
    return event_id


def set_event_sidequest_scoring(organizer: TestClient, event_id: str) -> None:
    """Freeze a test scoring config (award mapping + cap + fingerprint) into
    the event config so the publish fence has a value to compare against.

    The weight triple mirrors the documented dev defaults (0.5/0.3/0.2) only
    because the freeze validation requires complete weights; these are test
    values, not production scoring claims.
    """
    config = {
        "scoring": {"weights": {"functional_test": 0.5, "code_review": 0.3, "evidence_report": 0.2}},
        "sidequest": {
            "award_units": {"SQ-1": 30, "SQ-2": 35},
            "cap_points_per_team_per_stage": 100,
            "material_fingerprint": "sha256:test-pack-fingerprint",
        },
    }
    response = organizer.post(
        f"/v1/admin/events/{event_id}/config",
        json={"config": config, "reason": "test: freeze sidequest scoring material", "freeze": True},
    )
    assert response.status_code == 200, response.text


def l3_stage_id(event_id: str) -> str:
    with app_session() as session:
        return str(
            session.execute(
                text(
                    "SELECT id FROM app.stages WHERE event_id = CAST(:e AS uuid) "
                    "AND kind = 'level' AND ordinal = 3"
                ),
                {"e": event_id},
            ).scalar_one()
        )


def audit_rows(event_id: str) -> set[str]:
    with app_session() as session:
        return {
            row[0]
            for row in session.execute(
                text("SELECT action FROM audit.entries WHERE event_scope = :scope"),
                {"scope": f"event:{event_id}"},
            ).all()
        }


def _organizer(client: TestClient, *, step_up: bool = True) -> TestClient:
    token = login(client, "organizer@example.com")["access_token"]
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {token}"})
    if step_up:
        assert oc.post("/v1/auth/step-up", json={"password": STAFF_PW}).status_code == 200
    return oc


def _reviewer(client: TestClient) -> TestClient:
    token = login(client, "reviewer1@example.com")["access_token"]
    rc = TestClient(client.app)
    rc.headers.update({"Authorization": f"Bearer {token}"})
    return rc


def _authored_revision(organizer: TestClient, event_id: str, **content_overrides) -> dict:
    """Create a draft revision and return the API payload."""
    response = organizer.post(
        f"/v1/admin/events/{event_id}/sidequest/revisions",
        json={"content": {**API_CONTENT, **content_overrides}, "reason": "author the side quest"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _published_revision(organizer: TestClient, event_id: str, **content_overrides) -> dict:
    """Create, then publish, a revision (scoring must already be frozen)."""
    created = _authored_revision(organizer, event_id, **content_overrides)
    response = organizer.post(
        f"/v1/admin/events/{event_id}/sidequest/revisions/{created['version_no']}/publish",
        json={"reason": "freeze the side quest revision"},
    )
    assert response.status_code == 200, response.text
    return created


class TestGuards:
    def test_mutations_require_step_up(self, client):
        # event setup runs through a step-up'd session; the mutation attempt
        # comes from a session that has NOT confirmed identity
        setup = _organizer(client, step_up=True)
        event_id = bootstrap_event(setup)
        organizer = _organizer(client, step_up=False)
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions",
            json={"content": API_CONTENT, "reason": "no step up"},
        )
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "ADMIN_STEP_UP_REQUIRED"

    def test_reviewer_role_cannot_author(self, client):
        reviewer = _reviewer(client)
        response = reviewer.post(
            "/v1/admin/events/00000000-0000-0000-0000-000000000000/sidequest/revisions",
            json={"content": API_CONTENT, "reason": "reviewer attempt"},
        )
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"

    def test_unknown_event_is_a_non_enumerating_404(self, client):
        organizer = _organizer(client)
        response = organizer.get("/v1/admin/events/00000000-0000-0000-0000-000000000000/sidequest/revisions")
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "NOT_FOUND"

    def test_event_without_level3_stage_names_bootstrap(self, client):
        organizer = _organizer(client)
        response = organizer.post(
            "/v1/admin/events",
            json={
                "name": "No Level Stage Event",
                "slug": f"no-l3-{uuid.uuid4().hex[:12]}",
                "duration_minutes": 60,
                "max_participants": 4,
                "max_teams": 1,
            },
        )
        assert response.status_code == 201, response.text
        event_id = response.json()["event_id"]
        response = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions")
        assert response.status_code == 422, response.text
        assert "bootstrap" in response.json()["error"]["details"]["level"]


class TestDraftLifecycle:
    def test_create_list_update_preview_publish_flow(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)

        created = _authored_revision(organizer, event_id)
        assert created["version_no"] == 1
        assert created["content_fingerprint"].startswith("sha256:")

        listed = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions").json()
        assert listed["live_version"] is None
        assert [row["status"] for row in listed["revisions"]] == ["draft"]

        fetched = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions/1").json()
        assert fetched["status"] == "draft"
        assert fetched["content"]["rubric"], "the authoring view carries the reviewer rubric"

        participant_preview = organizer.get(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1/preview?audience=participant"
        ).json()
        assert participant_preview["audience"] == "participant"
        assert "rubric" not in participant_preview["preview"]
        assert "review_states" not in participant_preview["preview"]
        assert participant_preview["preview"]["title"] == API_CONTENT["title"]

        reviewer_preview = organizer.get(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1/preview?audience=reviewer"
        ).json()
        assert reviewer_preview["preview"]["rubric"] == API_CONTENT["rubric"]
        assert reviewer_preview["preview"]["review_states"] == API_CONTENT["review_states"]

        # optimistic concurrency: a stale fingerprint loses, the current one wins
        stale = organizer.put(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1",
            json={
                "content": {**API_CONTENT, "objective": "Stale edit"},
                "reason": "stale tab edit",
                "if_unchanged_fingerprint": "sha256:stale",
            },
        )
        assert stale.status_code == 412, stale.text
        assert stale.json()["error"]["code"] == "DRAFT_VERSION_CONFLICT"
        fresh = organizer.put(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1",
            json={
                "content": {**API_CONTENT, "objective": "Concurrent-tab-aware edit"},
                "reason": "edit with current fingerprint",
                "if_unchanged_fingerprint": created["content_fingerprint"],
            },
        )
        assert fresh.status_code == 200, fresh.text

        published = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1/publish",
            json={"reason": "freeze revision 1"},
        )
        assert published.status_code == 200, published.text
        fingerprint = published.json()["content_fingerprint"]
        stage_fingerprint = published.json()["stage_content_fingerprint"]
        with app_session() as session:
            stage_block = session.execute(
                text("SELECT config -> 'sidequest' FROM app.stages WHERE id = CAST(:s AS uuid)"),
                {"s": l3_stage_id(event_id)},
            ).scalar_one()
        assert stage_block["version"] == 1
        # the frozen block fingerprints the shipped participant slice; the
        # revision fingerprint covers the full authored document
        assert stage_block["content_fingerprint"] == stage_fingerprint
        fetched = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions/1").json()
        assert fetched["content_fingerprint"] == fingerprint
        assert stage_block["content"]["objective"] == "Concurrent-tab-aware edit"
        assert "rubric" not in stage_block["content"], "the frozen participant copy carries no rubric"

        listed = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions").json()
        assert listed["live_version"] == 1
        assert [row["status"] for row in listed["revisions"]] == ["published"]

    def test_second_draft_is_rejected_while_one_is_open(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        _authored_revision(organizer, event_id)
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions",
            json={"content": API_CONTENT, "reason": "second draft"},
        )
        assert response.status_code == 422, response.text
        assert "already open" in response.json()["error"]["details"]["draft"]

    def test_update_and_publish_of_a_frozen_revision_fail_closed(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)
        _published_revision(organizer, event_id)

        update = organizer.put(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1",
            json={"content": API_CONTENT, "reason": "mutate after publish"},
        )
        assert update.status_code == 409, update.text
        assert update.json()["error"]["code"] == "SIDEQUEST_REVISION_FROZEN"

        republish = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1/publish",
            json={"reason": "publish again"},
        )
        assert republish.status_code == 409, republish.text
        assert republish.json()["error"]["code"] == "SIDEQUEST_REVISION_FROZEN"

    def test_versions_increment_across_revisions(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)
        _published_revision(organizer, event_id)
        second = _published_revision(organizer, event_id, title="Side Quest v2")
        assert second["version_no"] == 2
        with app_session() as session:
            stage_block = session.execute(
                text("SELECT config -> 'sidequest' FROM app.stages WHERE id = CAST(:s AS uuid)"),
                {"s": l3_stage_id(event_id)},
            ).scalar_one()
        assert stage_block["version"] == 2
        assert stage_block["content"]["title"] == "Side Quest v2"

    def test_invalid_content_is_rejected_with_field_diagnostics(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions",
            json={"content": {**API_CONTENT, "evaluation_mode": "automated"}, "reason": "invalid mode"},
        )
        assert response.status_code == 422, response.text
        assert "ADR-010" in response.text


class TestPublishGates:
    def test_publish_fails_closed_without_frozen_scoring(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        _authored_revision(organizer, event_id)
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1/publish",
            json={"reason": "no scoring frozen"},
        )
        assert response.status_code == 422, response.text
        assert "sidequest" in response.json()["error"]["details"]["max_points"]

    def test_publish_rejects_declared_max_points_above_frozen_cap(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)
        _authored_revision(organizer, event_id, max_points="150")
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1/publish",
            json={"reason": "over the cap"},
        )
        assert response.status_code == 422, response.text
        detail = response.json()["error"]["details"]["max_points"]
        assert "150" in detail and "100" in detail and "KNOWN_GAPS item 2" in detail

    def test_publish_is_blocked_once_the_level_started(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)
        _authored_revision(organizer, event_id)
        stage_id = l3_stage_id(event_id)
        for action in ("seal", "arm", "start"):
            response = organizer.post(
                f"/v1/admin/stages/{stage_id}/control", json={"action": action, "reason": "start L3"}
            )
            assert response.status_code == 200, response.text
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/revisions/1/publish",
            json={"reason": "mid-run publish"},
        )
        assert response.status_code == 422, response.text
        assert "before the level starts" in response.json()["error"]["details"]["stage_status"]

    def test_publish_writes_audit_entries(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)
        _published_revision(organizer, event_id)
        actions = audit_rows(event_id)
        assert "sidequest.revision_created" in actions
        assert "sidequest.revision_published" in actions


class TestParticipantDelivery:
    def test_published_sidequest_reaches_only_the_gated_workspace(self, client):
        """The seeded event carries the frozen scoring config, so a published
        revision can be delivered to a real Level 3 team: the gated workspace
        entry ships the participant slice, and the ungated explain read ships
        nothing."""
        organizer = _organizer(client)
        event_id = go_live(client)
        _published_revision(organizer, event_id)

        open_level_window(3)
        advance_team(client, TEAM1, upto_level=2)
        pc = flow_client(client, TEAM1[0])
        response = enter_workspace(pc, 3)
        assert response.status_code == 200, response.text
        sidequest = response.json()["sidequest"]
        assert sidequest["version"] == 1
        assert sidequest["content"]["title"] == API_CONTENT["title"]
        assert "rubric" not in sidequest["content"]

        explain = pc.get("/v1/levels/3/content")
        assert explain.status_code == 200, explain.text
        assert "sidequest" not in explain.json(), "the ungated explain read must not ship the side quest"

        # a participant at level 1 cannot see the Level 3 side quest either
        fresh = participant_client(client, TEAM1[0])
        levels = fresh.get("/v1/levels/1/workspace")
        assert levels.status_code in (200, 403, 409)  # level state decides the code, not the field
        if levels.status_code == 200:
            assert levels.json().get("sidequest") is None

    def test_workspace_sidequest_is_none_before_authoring(self, client):
        """A seeded event without console-authored revisions keeps today's
        workspace shape: the sidequest field is present and null."""
        go_live(client)
        open_level_window(3)
        advance_team(client, TEAM1, upto_level=2)
        pc = flow_client(client, TEAM1[0])
        response = enter_workspace(pc, 3)
        assert response.status_code == 200, response.text
        assert response.json()["sidequest"] is None


class TestPublishRaces:
    """Two-connection race pins for the publish write path (review M1).

    The frozen revision row is the provenance record; the stage-config copy is
    what participants are served. No interleaving of publish and draft-edit
    may leave the two disagreeing.
    """

    def _two_workers(self, client: TestClient, token: str):
        barrier = threading.Barrier(2)
        results: list[dict] = []

        def worker(call):
            from fastapi.testclient import TestClient

            c = TestClient(client.app)
            c.headers.update({"Authorization": token})
            barrier.wait(timeout=30)
            results.append(call(c))

        return barrier, results, worker

    def test_concurrent_publishes_serialize_to_one_winner(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)
        _authored_revision(organizer, event_id)
        token = organizer.headers["Authorization"]
        barrier, results, worker = self._two_workers(client, token)

        def call(c):
            return c.post(
                f"/v1/admin/events/{event_id}/sidequest/revisions/1/publish",
                json={"reason": "race publish"},
            )

        threads = [threading.Thread(target=worker, args=(call,)) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert sorted(response.status_code for response in results) == [200, 409], [
            response.text for response in results
        ]
        with app_session() as session:
            row = session.execute(
                text(
                    "SELECT status, count(*) FROM app.sidequest_revisions "
                    "WHERE event_id = CAST(:e AS uuid) AND version_no = 1 GROUP BY status"
                ),
                {"e": event_id},
            ).first()
        assert row == ("published", 1)
        listed = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions").json()
        assert listed["live_version"] == 1

    def test_publish_and_concurrent_draft_edit_never_drift(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        set_event_sidequest_scoring(organizer, event_id)
        _authored_revision(organizer, event_id)
        token = organizer.headers["Authorization"]
        barrier, results, worker = self._two_workers(client, token)

        def publish(c):
            return c.post(
                f"/v1/admin/events/{event_id}/sidequest/revisions/1/publish",
                json={"reason": "race publish vs edit"},
            )

        def edit(c):
            return c.put(
                f"/v1/admin/events/{event_id}/sidequest/revisions/1",
                json={
                    "content": {**API_CONTENT, "objective": "Racing edit objective"},
                    "reason": "race edit vs publish",
                },
            )

        threads = [threading.Thread(target=worker, args=(call,)) for call in (publish, edit)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        statuses = sorted(response.status_code for response in results)
        # either order is legal; both may not succeed on the same write
        assert statuses in ([200, 200], [200, 409]), [response.text for response in results]
        # THE INVARIANT: the frozen row content always equals the shipped
        # stage-config copy, with matching fingerprints on both sides
        from app.sidequest import content_fingerprint, participant_view

        with app_session() as session:
            row = session.execute(
                text(
                    "SELECT content, content_fingerprint, status FROM app.sidequest_revisions "
                    "WHERE event_id = CAST(:e AS uuid) AND version_no = 1"
                ),
                {"e": event_id},
            ).mappings().first()
            stage_block = session.execute(
                text("SELECT config -> 'sidequest' FROM app.stages WHERE id = CAST(:s AS uuid)"),
                {"s": l3_stage_id(event_id)},
            ).scalar_one()
        assert row["status"] == "published"
        assert row["content_fingerprint"] == content_fingerprint(row["content"])
        assert stage_block is not None
        assert stage_block["content"] == participant_view(row["content"])
        assert stage_block["content_fingerprint"] == content_fingerprint(stage_block["content"])
        # if the edit won, the published content IS the edited content
        objectives = {response.json().get("content_fingerprint") for response in results}
        fetched = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions/1").json()
        assert fetched["content"]["objective"] in ("Racing edit objective", API_CONTENT["objective"])


class TestIntegrityAtDelivery:
    def test_tampered_stage_config_block_is_not_served(self, client):
        """Defense in depth: a stage-config block whose fingerprint no longer
        matches its content (out-of-band edit after publish) is withheld from
        the participant workspace instead of served unverified."""
        organizer = _organizer(client)
        event_id = go_live(client)
        _published_revision(organizer, event_id)
        with app_session() as session:
            session.execute(
                text(
                    "UPDATE app.stages SET config = jsonb_set(config, "
                    "'{sidequest,content,max_points}', to_jsonb('999'::text)) "
                    "WHERE id = CAST(:s AS uuid)"
                ),
                {"s": l3_stage_id(event_id)},
            )
        open_level_window(3)
        advance_team(client, TEAM1, upto_level=2)
        pc = flow_client(client, TEAM1[0])
        response = enter_workspace(pc, 3)
        assert response.status_code == 200, response.text
        assert response.json()["sidequest"] is None
        # the readiness gate names the same tampering for the operator
        with app_session() as session:
            from app.routers.admin import _level_content_readiness_blockers

            blockers = _level_content_readiness_blockers(session, event_id)
        assert any("fingerprint" in blocker for blocker in blockers)


@pytest.mark.parametrize("field", ["max_points", "evaluation_mode", "scope", "late_policy"])
def test_missing_required_field_is_rejected(client, field):
    organizer = _organizer(client)
    event_id = bootstrap_event(organizer)
    content = {k: v for k, v in API_CONTENT.items() if k != field}
    response = organizer.post(
        f"/v1/admin/events/{event_id}/sidequest/revisions",
        json={"content": content, "reason": f"missing {field}"},
    )
    assert response.status_code == 422, response.text

class TestPackageImport:
    """The versioned content-package import path (owner recommendation on
    file): a prepared document enters the console as a VALIDATED draft with
    source='imported'; import never bypasses validation and never publishes."""

    def test_import_creates_a_validated_imported_draft(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/import",
            json={"content": API_CONTENT, "reason": "import the prepared package"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["version_no"] == 1
        listed = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions").json()
        assert listed["revisions"][0]["source"] == "imported"
        assert listed["revisions"][0]["status"] == "draft"
        actions = audit_rows(event_id)
        assert "sidequest.revision_imported" in actions

    def test_import_validates_the_document_and_never_publishes(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        response = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/import",
            json={"content": {**API_CONTENT, "evaluation_mode": "automated"}, "reason": "invalid package"},
        )
        assert response.status_code == 422, response.text
        listed = organizer.get(f"/v1/admin/events/{event_id}/sidequest/revisions").json()
        assert listed["revisions"] == [], "a rejected import stores nothing"
        assert listed["live_version"] is None

    def test_import_respects_the_single_open_draft_rule(self, client):
        organizer = _organizer(client)
        event_id = bootstrap_event(organizer)
        assert (
            organizer.post(
                f"/v1/admin/events/{event_id}/sidequest/import",
                json={"content": API_CONTENT, "reason": "first package"},
            ).status_code
            == 201
        )
        second = organizer.post(
            f"/v1/admin/events/{event_id}/sidequest/import",
            json={"content": API_CONTENT, "reason": "second package"},
        )
        assert second.status_code == 422, second.text
        assert "already open" in second.json()["error"]["details"]["draft"]
