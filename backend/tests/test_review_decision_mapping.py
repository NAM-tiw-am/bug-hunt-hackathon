"""Single-source review-decision mapping tests (AUD-017 / REM-050).

Pins the shared decision -> (submission status, review-item terminality)
mapping in ``app.review_decisions`` for every decision the review surface
accepts, proves both former duplication sites (the router's
``record_decision`` and the evaluator's ``apply_review_outcome``) consume
that one mapping, and enforces the import boundary that motivated the
extraction: worker/domain modules must not import router modules.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import pytest
from app.db import app_session
from app.review_decisions import (
    REVIEW_DECISIONS,
    REVIEW_ITEM_DECIDED_STATUS,
    requeues_second_review,
    submission_status_for,
)
from conftest import STAFF_PW, login, participant_client, worker_drain
from fastapi.testclient import TestClient
from sqlalchemy import text

APP_DIR = Path(__file__).resolve().parents[1] / "app"

#: decision -> terminal submission status, and whether the decision requeues
#: the item for a second reviewer. This is the exact table the inline dict in
#: routers/review.py::record_decision and the if/elif chain in
#: evaluator.py::apply_review_outcome both implemented before the
#: centralization; both call sites now read it from app.review_decisions.
EXPECTED_MAPPING = {
    "accept_full": ("decided", False),
    "accept_partial": ("decided", False),
    "duplicate": ("duplicate", False),
    "reject_invalid": ("rejected_auto", False),
    "unplanned_valid": ("decided", False),
    "needs_second_review": ("in_review", True),
}

# The router's DecisionIn pattern must accept exactly the shared vocabulary.
EXPECTED_PATTERN = "^(" + "|".join(EXPECTED_MAPPING) + ")$"


@pytest.mark.parametrize("decision", EXPECTED_MAPPING)
def test_shared_mapping_matches_the_historical_table(decision):
    """The single-source mapping returns the table both call sites used."""
    status, requeue = EXPECTED_MAPPING[decision]
    assert submission_status_for(decision) == status
    assert requeues_second_review(decision) is requeue


def test_mapping_covers_the_whole_decision_vocabulary():
    assert sorted(REVIEW_DECISIONS) == sorted(EXPECTED_MAPPING)
    assert REVIEW_ITEM_DECIDED_STATUS == "decided"


@pytest.mark.parametrize("bad", ["", "accept", "Accept_Full", "bogus", "needs_second_review "])
def test_mapping_fails_closed_on_unknown_decisions(bad):
    """A decision outside the vocabulary fails fast instead of silently mapping."""
    with pytest.raises(ValueError):
        submission_status_for(bad)
    with pytest.raises(ValueError):
        requeues_second_review(bad)


def test_router_decision_pattern_is_built_from_the_shared_vocabulary():
    """record_decision accepts exactly the decisions the mapping knows."""
    from app.routers.review import DecisionIn

    # PDF-NIT-23: scan the WHOLE metadata list instead of indexing [0] -
    # pydantic stacks validators (Annotated order, extra constraints) there,
    # and a decorator-order change must not break the pin. The field is
    # wrong the moment NO entry carries the shared-vocabulary pattern.
    metadata = DecisionIn.model_fields["decision"].metadata
    assert metadata, "the decision field must carry its pattern constraint"
    assert any(getattr(m, "pattern", None) == EXPECTED_PATTERN for m in metadata), metadata


# --- AUD-017 import boundary ---------------------------------------------------
#
# Worker/domain modules must not import router modules: the original violation
# was app/auto_submit.py importing MAX_LOCATIONS, FlagIn, _validate_flag,
# _compute_diff_from_draft and _stage_computed_diff from app/routers/levels.py.


def _imports_of(module_path: Path) -> set[str]:
    """Absolute module names imported (module-level and function-local)."""
    tree = ast.parse(module_path.read_text())
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
        elif isinstance(node, ast.ImportFrom) and node.level > 0:
            # Relative import (from . import x / from .. import x): resolve it
            # against the file's package so a router import cannot hide there.
            # A module lives IN its directory's package, so level=1 needs no
            # components stripped, level=2 strips one, and so on.
            parts = module_path.parent.relative_to(APP_DIR.parent).parts
            base = ".".join(parts[: len(parts) - (node.level - 1)])
            names.add(f"{base}.{node.module}" if node.module else base)
            for alias in node.names:  # from ..routers import levels
                names.add(f"{base}.{alias.name}")
    return names


def test_relative_import_resolution_understands_packages():
    """Guard the guard: the resolver maps the composition root's
    `from .routers import ...` (app/staff_app.py under the REM-002 split; the
    single-app app/main.py shim was deleted in Wave 4) to app.routers, so a
    regression here cannot make the boundary test vacuous."""
    imports = _imports_of(APP_DIR / "staff_app.py")
    assert any(imp == "app.routers" or imp.startswith("app.routers.") for imp in imports)


def test_worker_and_domain_modules_do_not_import_routers():
    """AUD-017: no worker/domain module under app/ imports app.routers.*.

    The composition roots mount the routers by design: app/staff_app.py and
    app/participant_app.py (REM-002 Wave 4 split; the single-app app/main.py
    shim they replaced was deleted). They are the exempted modules — matching
    the stricter importer allowlist in tests/test_process_isolation.py.
    """
    composition_roots = {("app", "staff_app.py"), ("app", "participant_app.py")}
    offenders: list[str] = []
    for path in sorted(APP_DIR.rglob("*.py")):
        rel = path.relative_to(APP_DIR.parent)
        if rel.parts[1] == "routers":
            continue  # routers importing routers is out of scope here
        if rel.parts in composition_roots:
            continue  # composition roots mount the routers by design
        for imported in _imports_of(path):
            if imported == "app.routers" or imported.startswith("app.routers."):
                offenders.append(f"{rel} imports {imported}")
    assert offenders == []


def test_level_submission_helpers_live_in_the_domain_module():
    """The shared level-submission contract moved out of the router."""
    from app import level_submission
    from app.routers import levels

    for symbol in (
        "MAX_LOCATIONS",
        "FlagIn",
        "FlagLocation",
        "_validate_flag",
        "_compute_diff_from_draft",
        "_stage_computed_diff",
    ):
        assert getattr(levels, symbol) is getattr(level_submission, symbol), symbol
    assert level_submission.MAX_LOCATIONS == 5


# --- integration: the mapping both call sites apply ----------------------------


def _insert_reviewable(client: TestClient) -> tuple[str, str]:
    """Insert a needs_review bug_report with an open review item (the same
    direct-fixture convention as test_review_second_review /
    test_release_barrier_and_late_mutations). Returns (item_id, submission_id)."""
    participant_client(client, "p1.team1@example.com")  # event live, stage active
    submission_id = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    with app_session() as s:
        context = (
            s.execute(
                text(
                    "SELECT u.id AS author_id, tm.team_id, t.event_id, e.tenant_id, cv.id AS challenge_version_id, "
                    "st.id AS stage_id "
                    "FROM app.users u "
                    "JOIN app.team_members tm ON tm.user_id = u.id "
                    "JOIN app.teams t ON t.id = tm.team_id "
                    "JOIN app.events e ON e.id = t.event_id "
                    "JOIN app.stages st ON st.event_id = t.event_id AND st.kind <> 'level' "
                    "JOIN app.challenge_versions cv ON cv.event_id = e.id "
                    "WHERE u.email = 'p1.team1@example.com' ORDER BY st.ordinal LIMIT 1"
                )
            )
            .mappings()
            .one()
        )
        s.execute(
            text(
                "INSERT INTO app.submissions "
                "(id, tenant_id, event_id, stage_id, challenge_version_id, team_id, author_id, "
                "kind, idempotency_key, payload, payload_hash, status, receipt_code, title, received_at) "
                "VALUES (CAST(:id AS uuid), CAST(:tenant AS uuid), CAST(:event AS uuid), "
                "CAST(:stage AS uuid), CAST(:challenge AS uuid), CAST(:team AS uuid), CAST(:author AS uuid), "
                "'bug_report', :key, '{}'::jsonb, :hash, 'needs_review', :receipt, 'Mapping fixture', now())"
            ),
            {
                "id": submission_id,
                "tenant": str(context["tenant_id"]),
                "event": str(context["event_id"]),
                "stage": str(context["stage_id"]),
                "challenge": str(context["challenge_version_id"]),
                "team": str(context["team_id"]),
                "author": str(context["author_id"]),
                "key": f"mapping-{uuid.uuid4().hex[:12]}",
                "hash": "a" * 64,
                "receipt": uuid.uuid4().hex[:16].upper(),
            },
        )
        s.execute(
            text(
                "INSERT INTO app.review_items (id, submission_id, status, priority, reason) "
                "VALUES (CAST(:id AS uuid), CAST(:submission AS uuid), 'open', 5, 'manual_review')"
            ),
            {"id": item_id, "submission": submission_id},
        )
    return item_id, submission_id


def _reviewer_client(client: TestClient, email: str = "reviewer1@example.com") -> TestClient:
    token = login(client, email, STAFF_PW)["access_token"]
    rc = TestClient(client.app)
    rc.headers.update({"Authorization": f"Bearer {token}"})
    return rc


def _decide(client: TestClient, item_id: str, decision: str) -> None:
    rc = _reviewer_client(client)
    assert rc.post(f"/v1/review/items/{item_id}/claim").status_code == 200
    r = rc.post(f"/v1/review/items/{item_id}/decision", json={"decision": decision, "rubric": {}})
    assert r.status_code == 200, r.text


def _submission_status(submission_id: str) -> str:
    with app_session() as s:
        return s.execute(
            text("SELECT status FROM app.submissions WHERE id = CAST(:s AS uuid)"), {"s": submission_id}
        ).scalar_one()


@pytest.mark.parametrize(
    "decision", ["accept_full", "accept_partial", "duplicate", "reject_invalid", "unplanned_valid"]
)
def test_record_decision_routes_through_the_shared_mapping(client, decision):
    """Router path: the recorded decision lands in the mapped terminal status
    and terminalizes every review item for the submission."""
    item_id, submission_id = _insert_reviewable(client)
    _decide(client, item_id, decision)
    with app_session() as s:
        item_statuses = (
            s.execute(
                text("SELECT status FROM app.review_items WHERE submission_id = CAST(:s AS uuid)"),
                {"s": submission_id},
            )
            .scalars()
            .all()
        )
    assert _submission_status(submission_id) == submission_status_for(decision)
    assert item_statuses == [REVIEW_ITEM_DECIDED_STATUS]


def test_record_decision_requeues_only_second_review(client):
    """needs_second_review keeps the submission in review and reopens the item."""
    item_id, submission_id = _insert_reviewable(client)
    _decide(client, item_id, "needs_second_review")
    with app_session() as s:
        item = s.execute(
            text("SELECT status, claimed_by FROM app.review_items WHERE id = CAST(:i AS uuid)"), {"i": item_id}
        ).first()
        open_items = s.execute(
            text(
                "SELECT count(*) FROM app.review_items "
                "WHERE submission_id = CAST(:s AS uuid) AND status = 'open' AND claimed_by IS NULL"
            ),
            {"s": submission_id},
        ).scalar_one()
    assert item[0] == "open"
    assert item[1] is None
    assert _submission_status(submission_id) == submission_status_for("needs_second_review")
    assert int(open_items) >= 1  # the reopened item plus the fresh second-review task


@pytest.mark.parametrize("decision", sorted(EXPECTED_MAPPING))
def test_apply_review_outcome_worker_path_uses_shared_mapping(client, decision):
    """Worker path: the async job drives the same mapped status as the router.

    The router already applied its mapping when the decision was recorded, so
    the worker re-delivery is idempotent: the submission stays in the single
    mapped status for that decision.
    """
    item_id, submission_id = _insert_reviewable(client)
    _decide(client, item_id, decision)
    worker_drain()
    assert _submission_status(submission_id) == submission_status_for(decision)


def test_both_call_sites_apply_the_same_terminal_status(client):
    """Router mapping, then a worker replay: identical status, one source."""
    item_id, submission_id = _insert_reviewable(client)
    _decide(client, item_id, "reject_invalid")
    router_status = _submission_status(submission_id)
    # Force the worker path: flip the status, replay apply_review_outcome on
    # the persisted review, and the shared mapping must restore the same one.
    with app_session() as s:
        review_id = s.execute(
            text("SELECT id FROM app.reviews WHERE submission_id = CAST(:s AS uuid)"), {"s": submission_id}
        ).scalar_one()
        s.execute(
            text("UPDATE app.submissions SET status='in_review' WHERE id = CAST(:s AS uuid)"), {"s": submission_id}
        )
    from app import evaluator

    evaluator.apply_review_outcome(
        {"submission_id": submission_id, "review_id": str(review_id), "decision": "accept_full"}
    )
    assert _submission_status(submission_id) == router_status == submission_status_for("reject_invalid")


def test_persisted_decision_overrides_mismatched_job_payload(client):
    """Both paths read the persisted review row, never the job payload."""
    item_id, submission_id = _insert_reviewable(client)
    _decide(client, item_id, "reject_invalid")
    with app_session() as s:
        review_id = s.execute(
            text("SELECT id FROM app.reviews WHERE submission_id = CAST(:s AS uuid)"), {"s": submission_id}
        ).scalar_one()
    from app import evaluator

    # a forged job payload carrying a different decision cannot change the outcome
    evaluator.apply_review_outcome(
        {"submission_id": submission_id, "review_id": str(review_id), "decision": "accept_full"}
    )
    assert _submission_status(submission_id) == submission_status_for("reject_invalid")
