"""DEC-6: the data-driven role matrix on the review queue.

app/role_matrix.json (loaded and validated at boot by deps.load_role_matrix)
scopes review.claim / review.decide / review.release to reviewers, so
organizers and admins are monitor-only: they keep the queue and detail views
(review.view) and can no longer act. A malformed matrix fails closed at load,
and code requiring an action the matrix does not define fails at startup.

API cases run through the real endpoints; the validation cases load
temporary matrix files and never touch the committed role_matrix.json.
"""

from __future__ import annotations

import json
import pathlib
import uuid
from datetime import UTC, datetime

import pytest
from app.db import app_session
from app.deps import (
    ROLE_MATRIX,
    ROLE_MATRIX_PATH,
    RoleMatrixError,
    load_role_matrix,
    require_matrix_action,
)
from conftest import login
from fastapi.testclient import TestClient
from sqlalchemy import text

MONITOR_ONLY_MESSAGE = "Your role is not permitted to perform this action."


def _authenticated_client(client: TestClient, email: str) -> TestClient:
    token = login(client, email)["access_token"]
    authenticated = TestClient(client.app)
    authenticated.headers.update({"Authorization": f"Bearer {token}"})
    return authenticated


def _review_context() -> dict:
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT e.id AS event_id, e.tenant_id, st.id AS stage_id, cv.id AS challenge_id, "
                    "t.id AS team_id, u.id AS author_id, reviewer.id AS reviewer_id "
                    "FROM app.events e JOIN app.stages st ON st.event_id = e.id AND st.kind = 'main' "
                    "JOIN app.assignments a ON a.stage_id = st.id "
                    "JOIN app.challenge_versions cv ON cv.id = a.challenge_version_id "
                    "JOIN app.teams t ON t.event_id = e.id JOIN app.team_members tm ON tm.team_id = t.id "
                    "JOIN app.users u ON u.id = tm.user_id "
                    "JOIN app.users reviewer ON reviewer.email = 'reviewer1@example.com' "
                    "WHERE u.email = 'p1.team1@example.com' LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
    return {key: str(value) for key, value in row.items()}


def _insert_review_item(
    context: dict,
    *,
    status: str = "open",
    claimed_by: str | None = None,
    claimed_at: datetime | None = None,
) -> dict:
    submission_id = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    received_at = datetime(2026, 1, 1, tzinfo=UTC)
    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, kind, "
                "idempotency_key, payload, payload_hash, status, receipt_code, title, file_path, line_start, "
                "line_end, category, flag_code, received_at) VALUES "
                "(CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), CAST(:stage AS uuid), "
                "CAST(:challenge AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), 'bug_report', :key, "
                "CAST(:payload AS jsonb), :hash, :status, :receipt, :title, 'config/env.js', 10, 12, 'logic', "
                "NULL, :received)"
            ),
            {
                "id": submission_id,
                "tenant": str(context["tenant_id"]),
                "event": str(context["event_id"]),
                "stage": str(context["stage_id"]),
                "challenge": str(context["challenge_id"]),
                "team": str(context["team_id"]),
                "author": str(context["author_id"]),
                "key": f"matrix-{submission_id}",
                "payload": json.dumps(
                    {
                        "description": "Role matrix fixture participant text.",
                        "challenge_id": str(context["challenge_id"]),
                    }
                ),
                "hash": uuid.uuid4().hex,
                "status": "in_review" if status == "claimed" else "needs_review",
                "receipt": f"M-{submission_id[:12]}",
                "title": f"Matrix fixture {submission_id[:8]}",
                "received": received_at,
            },
        )
        s.execute(
            text(
                "INSERT INTO app.review_items "
                "(id, submission_id, status, claimed_by, claimed_at, priority, reason, created_at) VALUES "
                "(CAST(:id AS uuid), CAST(:submission AS uuid), :status, CAST(:claimed_by AS uuid), :claimed_at, "
                "5, 'PLAUSIBLE_UNMATCHED', :created)"
            ),
            {
                "id": item_id,
                "submission": submission_id,
                "status": status,
                "claimed_by": claimed_by,
                "claimed_at": claimed_at,
                "created": received_at,
            },
        )
    return {"item_id": item_id, "submission_id": submission_id}


def _act(staff: TestClient, action: str, item_id: str):
    if action == "claim":
        return staff.post(f"/v1/review/items/{item_id}/claim")
    if action == "release":
        return staff.post(f"/v1/review/items/{item_id}/release", json={"reason": "Monitor-only release attempt."})
    return staff.post(f"/v1/review/items/{item_id}/decision", json={"decision": "accept_full", "rubric": {}})


def _assert_no_side_effects(fixture: dict, expected_claimed_by: str | None) -> None:
    """A monitor-only 403 must leave the item, submission and reviews untouched."""
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT ri.status, ri.claimed_by, sub.status AS submission_status "
                    "FROM app.review_items ri JOIN app.submissions sub ON sub.id = ri.submission_id "
                    "WHERE ri.id = CAST(:i AS uuid)"
                ),
                {"i": fixture["item_id"]},
            )
            .mappings()
            .one()
        )
        reviews = s.execute(
            text("SELECT count(*) FROM app.reviews WHERE submission_id = CAST(:s AS uuid)"),
            {"s": fixture["submission_id"]},
        ).scalar_one()
        audit = s.execute(
            text(
                "SELECT count(*) FROM audit.entries WHERE entity_id = :i "
                "AND action IN ('review.claimed', 'review.claim_released', 'review.decided')"
            ),
            {"i": fixture["item_id"]},
        ).scalar_one()
    assert row["status"] in ("open", "claimed")
    assert (str(row["claimed_by"]) if row["claimed_by"] is not None else None) == expected_claimed_by
    assert row["submission_status"] == ("in_review" if row["status"] == "claimed" else "needs_review")
    assert int(reviews) == 0
    assert int(audit) == 0


# ------------------------------------------------------------- matrix unit ---


def test_committed_matrix_scopes_review_actions_to_reviewers():
    """The committed matrix encodes the approved DEC-6 policy."""
    assert ROLE_MATRIX["review.claim"] == frozenset({"reviewer"})
    assert ROLE_MATRIX["review.decide"] == frozenset({"reviewer"})
    assert ROLE_MATRIX["review.release"] == frozenset({"reviewer"})
    # Monitor-only: organizers/admins keep the read surface, not the actions.
    assert ROLE_MATRIX["review.view"] == frozenset({"reviewer", "organizer", "admin"})


def test_committed_matrix_is_valid_json():
    """The shipped matrix loads through the same fail-closed loader."""
    assert load_role_matrix(ROLE_MATRIX_PATH) == ROLE_MATRIX


def test_require_matrix_action_rejects_undefined_action():
    """Code requiring an action the matrix does not define fails at startup."""
    with pytest.raises(RoleMatrixError, match="does not define"):
        require_matrix_action("review.teleport")


@pytest.mark.parametrize(
    ("raw", "expected_fragment"),
    [
        ("not json at all", "not valid JSON"),
        ("[1, 2]", "top level"),
        ('{"review": {}}', "actions"),
        ('{"actions": {}}', "non-empty"),
        ('{"actions": {"": ["reviewer"]}}', "non-empty string"),
        ('{"actions": {"review.claim": []}}', "at least one role"),
        ('{"actions": {"review.claim": "reviewer"}}', "at least one role"),
        ('{"actions": {"review.claim": ["reviewer", "intern"]}}', "unknown role"),
        ('{"actions": {"review.claim": ["reviewer", "reviewer"]}}', "duplicate role"),
        ('{"actions": {"review.claim": ["reviewer"], "review.decide": ["judge"]}}', "unknown role"),
        ('{"actions": {"review.claim": ["reviewer"], "review.claim": ["admin"]}}', "duplicate key"),
        # review cycle 2: unhashable role elements must raise the documented
        # error (not a raw TypeError), and unknown top-level keys fail closed.
        ('{"actions": {"review.claim": [["reviewer"]]}}', "unknown role"),
        ('{"actions": {"review.claim": [null]}}', "unknown role"),
        ('{"action": {"review.claim": ["reviewer"]}}', "unknown top-level keys"),
        ('{"actions": {"review.claim": ["reviewer"]}, "roles": []}', "unknown top-level keys"),
    ],
)
def test_malformed_matrix_fails_closed(tmp_path, raw, expected_fragment):
    """Every malformed shape raises at load instead of widening access."""
    path = tmp_path / "role_matrix.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(RoleMatrixError, match=expected_fragment):
        load_role_matrix(path)


def test_missing_matrix_file_fails_closed(tmp_path):
    with pytest.raises(RoleMatrixError, match="cannot read"):
        load_role_matrix(tmp_path / "absent.json")


def test_valid_matrix_loads(tmp_path):
    path = tmp_path / "role_matrix.json"
    path.write_text('{"actions": {"review.claim": ["reviewer"]}}', encoding="utf-8")
    assert load_role_matrix(path) == {"review.claim": frozenset({"reviewer"})}


# ------------------------------------------------------- API-level DEC-6 -----


def test_reviewer_workflow_claim_release_decide_allowed(client):
    """The reviewer's intended workflow still passes end to end."""
    context = _review_context()
    fixture = _insert_review_item(context)
    reviewer = _authenticated_client(client, "reviewer1@example.com")

    claim = reviewer.post(f"/v1/review/items/{fixture['item_id']}/claim")
    assert claim.status_code == 200, claim.text
    assert claim.json() == {"ok": True}

    release = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/release", json={"reason": "Reviewer steps away for now."}
    )
    assert release.status_code == 200, release.text

    reclaim = reviewer.post(f"/v1/review/items/{fixture['item_id']}/claim")
    assert reclaim.status_code == 200, reclaim.text

    decision = reviewer.post(
        f"/v1/review/items/{fixture['item_id']}/decision", json={"decision": "accept_full", "rubric": {}}
    )
    assert decision.status_code == 200, decision.text
    assert decision.json() == {"ok": True, "decision": "accept_full"}

    with app_session() as s:
        review = (
            s.execute(
                text("SELECT reviewer_id, decision FROM app.reviews WHERE submission_id = CAST(:s AS uuid)"),
                {"s": fixture["submission_id"]},
            )
            .mappings()
            .one()
        )
        item_status = s.execute(
            text("SELECT status FROM app.review_items WHERE id = CAST(:i AS uuid)"), {"i": fixture["item_id"]}
        ).scalar_one()
    assert str(review["reviewer_id"]) == str(context["reviewer_id"])
    assert review["decision"] == "accept_full"
    assert item_status == "decided"


@pytest.mark.parametrize("action", ["claim", "decide", "release"])
def test_organizer_is_monitor_only_on_review_actions(client, action):
    """Organizers get 403 AUTH_FORBIDDEN on claim/decide/release (DEC-6)."""
    context = _review_context()
    fixture = _insert_review_item(
        context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=datetime.now(UTC)
    )
    organizer = _authenticated_client(client, "organizer@example.com")

    response = _act(organizer, action, fixture["item_id"])
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert response.json()["error"]["message"] == MONITOR_ONLY_MESSAGE
    _assert_no_side_effects(fixture, str(context["reviewer_id"]))


@pytest.mark.parametrize("action", ["claim", "decide", "release"])
def test_admin_is_monitor_only_on_review_actions(client, action):
    """Admins get 403 AUTH_FORBIDDEN on claim/decide/release (DEC-6)."""
    context = _review_context()
    fixture = _insert_review_item(
        context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=datetime.now(UTC)
    )
    admin = _authenticated_client(client, "admin@example.com")

    response = _act(admin, action, fixture["item_id"])
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert response.json()["error"]["message"] == MONITOR_ONLY_MESSAGE
    _assert_no_side_effects(fixture, str(context["reviewer_id"]))


def test_admin_cannot_decide_without_claiming_even_on_an_open_item(client):
    """DEC-6 override removal: the former admin bypass on record_decision is
    gone, so an admin deciding an unclaimed item fails instead of succeeding."""
    context = _review_context()
    fixture = _insert_review_item(context)  # open, unclaimed
    admin = _authenticated_client(client, "admin@example.com")

    response = admin.post(
        f"/v1/review/items/{fixture['item_id']}/decision", json={"decision": "accept_full", "rubric": {}}
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"
    _assert_no_side_effects(fixture, None)


@pytest.mark.parametrize("action", ["claim", "decide", "release"])
def test_participant_still_forbidden_on_review_actions(client, action):
    """Participants were never staff on these routes; the matrix keeps it so."""
    context = _review_context()
    fixture = _insert_review_item(
        context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=datetime.now(UTC)
    )
    participant = _authenticated_client(client, "p1.team1@example.com")

    response = _act(participant, action, fixture["item_id"])
    # PR #71 review F2: participant tokens cannot authenticate on the staff
    # portal (per-portal key chains + audiences) — 401 at the auth layer,
    # strictly stronger than the old role-check 403. The no-side-effects
    # assertion below still proves the refusal left the claim untouched.
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "AUTH_SESSION_REVOKED"
    _assert_no_side_effects(fixture, str(context["reviewer_id"]))


def test_monitor_roles_still_view_queue_and_detail(client):
    """Monitor-only means view, not act: organizers/admins keep both GETs."""
    context = _review_context()
    fixture = _insert_review_item(
        context, status="claimed", claimed_by=str(context["reviewer_id"]), claimed_at=datetime.now(UTC)
    )
    for email in ("organizer@example.com", "admin@example.com", "reviewer1@example.com"):
        staff = _authenticated_client(client, email)

        queue = staff.get("/v1/review/queue")
        assert queue.status_code == 200, queue.text
        queued = [i for i in queue.json()["items"] if i["review_item_id"] == fixture["item_id"]]
        assert len(queued) == 1

        detail = staff.get(f"/v1/review/items/{fixture['item_id']}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["claimed_by_me"] is (email == "reviewer1@example.com")


def test_worker_imports_deps_to_validate_role_matrix():
    """PDF-MIN-24: worker.py validates role_matrix.json at boot via its
    noqa'd deps import (DEC-6 fail-closed); if that import disappears the
    worker silently stops validating the matrix while the API keeps enforcing
    it. AST guard in the style of test_review_decision_mapping.py."""
    import ast

    worker_path = pathlib.Path(__file__).resolve().parent.parent / "worker.py"
    tree = ast.parse(worker_path.read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module and (node.module == "app" or node.module.startswith("app.")):
                imported.add(node.module)
                base = "app" if node.module == "app" else node.module
                for alias in node.names:
                    imported.add(f"{base}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
    assert any(imp == "app.deps" or imp.endswith(".deps") for imp in imported), (
        "worker.py no longer imports app.deps; the role matrix would stop "
        "being validated at worker boot (DEC-6 fail-closed)"
    )
