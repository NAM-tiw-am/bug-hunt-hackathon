"""Submission fence tests (v3.6 spec §7.2/§7.3): the canonical fenced
transaction, manual-vs-auto single-submission races, NOT_DUE, epoch/watermark
behavior, the frozen transition hook, and fault-hook gating.
"""

from __future__ import annotations

import uuid

from app.config import settings
from app.workspace import encode_document, reset_admission_state
from conftest import login
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, advance_team, db_exec, enter_workspace, flow_client, go_live, open_level_window


def _fenced_workspace(client: TestClient, emails=None):
    """A Level 3 workspace with one acknowledged revision, plus its shell data.

    Pass a different team's emails for a second, independent workspace inside
    one test: after a fence the team pointer has moved to Level 4, so the same
    team cannot open another Level 3 workspace."""
    emails = emails or TEAM1
    reset_admission_state()
    go_live(client)
    advance_team(client, emails, upto_level=2)
    open_level_window(3)
    pc = flow_client(client, emails[0])
    enter_workspace(pc, 3).raise_for_status()
    data = pc.post("/v1/workspaces/lease", json={"level_no": 3}).json()
    doc = pc.get(f"/v1/workspaces/{data['workspace_id']}/document").json()
    merged = {path: entry["content"] for path, entry in doc["files"].items()}
    merged["docs/fence.md"] = "work before the fence"
    file_map = {p: {"content": c, "mode": "100644"} for p, c in merged.items()}
    body, digest, _ = encode_document(file_map)
    r = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={
            "client_change_id": str(uuid.uuid4()),
            "base_revision": 0,
            "change_bytes": body,
            "change_hash": digest,
            # the seeded tree exceeds the 32 KiB normal window: recovery admission
            "recovery": len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes,
        },
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert r.status_code == 200, r.text
    data["revision"] = 1
    return pc, data


def _submit(pc: TestClient, workspace_id: str, key: str):
    return pc.post(
        f"/v1/workspaces/{workspace_id}/submit",
        json={"confirm": True},
        headers={"Idempotency-Key": key},
    )


def test_manual_fence_single_clock_epoch_watermark_and_shell(client):
    """§7.2: one transaction advances the epoch, records the watermark, sets
    materializing, and inserts the immutable shell + job + outbox + audit."""
    from app.db import app_session
    from sqlalchemy import text

    pc, data = _fenced_workspace(client)
    r = _submit(pc, data["workspace_id"], "fence-manual-key-0001")
    assert r.status_code == 202, r.text
    receipt = r.json()
    assert receipt["status"] == "materializing"
    assert receipt["revision_watermark"] == 1  # the acknowledged revision is the cutoff
    assert receipt["freeze_epoch"] == 1 and receipt["write_epoch"] == 2
    with app_session() as s:
        sub = (
            s.execute(
                text(
                    "SELECT workspace_id, freeze_epoch, revision_watermark, trigger_kind, trigger_actor_id, "
                    "trigger_request_id, materialization_state, status, base_commit, received_at "
                    "FROM app.submissions WHERE id = CAST(:sid AS uuid)"
                ),
                {"sid": receipt["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert str(sub["workspace_id"]) == data["workspace_id"]
        assert int(sub["freeze_epoch"]) == 1 and int(sub["revision_watermark"]) == 1
        assert sub["trigger_kind"] == "manual" and sub["trigger_actor_id"] is not None
        assert sub["materialization_state"] == "materializing" and sub["status"] == "received"
        ws = (
            s.execute(
                text(
                    "SELECT write_epoch, status, revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
                ),
                {"w": data["workspace_id"]},
            )
            .mappings()
            .first()
        )
        assert int(ws["write_epoch"]) == 2 and ws["status"] == "materializing" and int(ws["revision"]) == 1
        # evaluation job + outbox + append-only attempt audit in the same commit
        job = s.execute(
            text(
                "SELECT count(*) FROM app.jobs WHERE payload ->> 'submission_id' = :sid AND kind = 'evaluate_level_submission'"
            ),
            {"sid": receipt["submission_id"]},
        ).scalar_one()
        assert job == 1
        outbox = s.execute(
            text(
                "SELECT count(*) FROM app.outbox_events WHERE payload ->> 'submission_id' = :sid AND event_type = 'level_submission'"
            ),
            {"sid": receipt["submission_id"]},
        ).scalar_one()
        assert outbox == 1
        attempt = s.execute(
            text("SELECT count(*) FROM audit.entries WHERE action = 'submission.attempt' AND entity_id = :sid"),
            {"sid": receipt["submission_id"]},
        ).scalar_one()
        assert attempt >= 1


def test_fence_race_manual_vs_auto_single_submission(client):
    """§7.2 properties: if manual wins, auto returns the same submission; if
    auto wins, manual returns that same submission. One final tree."""
    from app.db import app_session
    from sqlalchemy import text

    pc, data = _fenced_workspace(client)

    # manual wins; deadline passes (the LIVE stage ends_at is the acceptance
    # authority); the auto scan must not create a second submission
    manual = _submit(pc, data["workspace_id"], "race-manual-key-0001")
    assert manual.status_code == 202, manual.text
    db_exec(
        "UPDATE app.stages SET ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3",
    )
    from app.workspace_submissions import scan_and_submit_fenced

    assert scan_and_submit_fenced() == 0  # already fenced: nothing to do
    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 1

    # reverse race (independent team): auto wins at the deadline; a later manual
    # submit returns the same submission + the losing-race attempt audit
    pc2, data2 = _fenced_workspace(client, emails=__import__("flow_helpers").TEAM2)
    # _fenced_workspace re-opens the L3 window, so the LIVE stage deadline is
    # moved past again for the reverse race; the frozen ws.deadline display
    # snapshot stays in the future to prove the live stage read is the
    # acceptance authority (finding: deadline live-read).
    db_exec(
        "UPDATE app.workspace_state SET deadline = now() + interval '30 minutes' WHERE workspace_id = CAST(:w AS uuid)",
        {"w": data2["workspace_id"]},
    )
    db_exec("UPDATE app.stages SET ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3")
    auto = scan_and_submit_fenced()
    assert auto == 1
    manual2 = _submit(pc2, data2["workspace_id"], "race-manual-key-0002")
    assert manual2.status_code == 202, manual2.text
    assert manual2.json()["replay"] is True
    assert manual2.json()["submission_id"] != manual.json()["submission_id"]
    with app_session() as s:
        subs = s.execute(
            text("SELECT id, trigger_kind FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data2["workspace_id"]},
        ).all()
        assert len(subs) == 1 and subs[0][1] == "auto"
        loss = s.execute(
            text("SELECT count(*) FROM audit.entries WHERE action = 'submission.attempt' AND entity_id = :sid"),
            {"sid": str(subs[0][0])},
        ).scalar_one()
        assert loss >= 1  # the losing manual attempt is in the append-only audit


def test_auto_submit_not_due_before_deadline(client):
    """§7.2: auto-submit before the deadline returns NOT_DUE and appends nothing."""
    pc, data = _fenced_workspace(client)
    from app.errors import ApiError
    from app.workspace_submissions import submit_workspace_level

    try:
        submit_workspace_level(
            workspace_id=data["workspace_id"],
            trigger="auto",
            actor_id=pc.get("/v1/me").json()["id"],
            actor_role="participant",
            idempotency_key=f"auto-notdue-{uuid.uuid4()}",
            request_id="test",
        )
        raise AssertionError("auto-submit before the deadline must be NOT_DUE")
    except ApiError as exc:
        assert exc.code == "NOT_DUE"
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 0


def test_old_epoch_writes_rejected_after_fence(client):
    """§7.1/§7.2: after the fence commits, old-epoch changes are rejected and
    the editor surface is read-only; a stale expected_epoch fails closed."""
    pc, data = _fenced_workspace(client)
    fence = _submit(pc, data["workspace_id"], "epoch-fence-key-0001")
    assert fence.status_code == 202, fence.text
    doc = pc.get(f"/v1/workspaces/{data['workspace_id']}/document").json()
    merged = {p: e["content"] for p, e in doc["files"].items()}
    merged["docs/post-fence.md"] = "must be rejected"
    fm = {p: {"content": c, "mode": "100644"} for p, c in merged.items()}
    body, digest, _ = encode_document(fm)
    r = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={
            "client_change_id": str(uuid.uuid4()),
            "base_revision": 1,
            "change_bytes": body,
            "change_hash": digest,
            "recovery": len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes,
        },
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert r.status_code == 409, r.text  # workspace no longer open (materializing)
    assert r.json()["error"]["code"] == "LEVEL_ALREADY_SUBMITTED"
    # a genuine attempt carrying a stale expected epoch is refused (no final
    # submission for a different workspace here, so the epoch check applies)
    from app.errors import ApiError
    from app.workspace_submissions import submit_workspace_level

    pc3, data3 = _fenced_workspace(client, emails=__import__("flow_helpers").TEAM2)
    try:
        submit_workspace_level(
            workspace_id=data3["workspace_id"],
            trigger="manual",
            actor_id=pc3.get("/v1/me").json()["id"],
            actor_role="participant",
            idempotency_key=f"stale-epoch-{uuid.uuid4()}",
            request_id="test",
            expected_epoch=99,
        )
        raise AssertionError("stale expected_epoch must fail closed")
    except ApiError as exc:
        assert exc.code == "WORKSPACE_NOT_OPEN"


def test_idempotency_key_reuse_with_different_payload_conflicts(client):
    """§7.2: a reused key with different content returns IDEMPOTENCY_CONFLICT
    and appends nothing."""
    from app.db import app_session
    from sqlalchemy import text

    pc, data = _fenced_workspace(client)
    key = "idem-conflict-key-0001"
    first = _submit(pc, data["workspace_id"], key)
    assert first.status_code == 202, first.text
    # same key + same payload: the original receipt replays
    replay = _submit(pc, data["workspace_id"], key)
    assert replay.status_code == 202 and replay.json()["replay"] is True, replay.text
    # same key with DIFFERENT content: stable IDEMPOTENCY_CONFLICT, nothing appended
    from app.errors import ApiError
    from app.workspace_submissions import submit_workspace_level

    try:
        submit_workspace_level(
            workspace_id=data["workspace_id"],
            trigger="manual",
            actor_id=pc.get("/v1/me").json()["id"],
            actor_role="participant",
            idempotency_key=key,
            request_id="test",
            payload_hash="ab" * 32,  # a different payload hash for the same key
        )
        raise AssertionError("key reuse with different content must conflict")
    except ApiError as exc:
        assert exc.code == "IDEMPOTENCY_CONFLICT"
    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 1


def test_manual_submit_requires_explicit_confirmation(client):
    """O12: manual submit is final and ends the level; the server requires the
    explicit confirmation flag."""
    pc, data = _fenced_workspace(client)
    r = pc.post(
        f"/v1/workspaces/{data['workspace_id']}/submit",
        json={"confirm": False},
        headers={"Idempotency-Key": "unconfirmed-key-001"},
    )
    assert r.status_code == 422, r.text


def test_deadline_enforcement_uses_live_stage_deadline(client):
    """§7.1 (finding: deadline authority): the acceptance deadline is the LIVE
    stage ends_at; a manual submit past it is refused even though the frozen
    workspace_state.deadline display snapshot still lies in the future."""
    from flow_helpers import db_exec

    pc, data = _fenced_workspace(client)
    db_exec(
        "UPDATE app.workspace_state SET deadline = now() + interval '30 minutes' WHERE workspace_id = CAST(:w AS uuid)",
        {"w": data["workspace_id"]},
    )
    db_exec("UPDATE app.stages SET ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3")
    r = _submit(pc, data["workspace_id"], "past-deadline-key-001")
    assert r.status_code == 409 and r.json()["error"]["code"] == "ROUND_ENDED", r.text


def test_frozen_hook_second_transaction_and_l4_gate(client):
    """§7.3 step 7 + §7.4: mark_submission_frozen is the second transaction,
    idempotent by digest; the frozen artifact gates Level 4 initialization."""
    from app.db import app_session
    from sqlalchemy import text

    pc, data = _fenced_workspace(client)
    shell = _submit(pc, data["workspace_id"], "frozen-hook-key-0001").json()
    from app.workspace import reconstruct_workspace_state
    from app.workspace_submissions import mark_submission_frozen

    with app_session() as s:
        state = reconstruct_workspace_state(s, data["workspace_id"])
        out = mark_submission_frozen(
            s,
            submission_id=shell["submission_id"],
            artifact_sha256=state["state_hash"],
            artifact_tree_sha=state["state_hash"],
        )
        assert out["materialization_state"] == "frozen"
        sub = (
            s.execute(
                text(
                    "SELECT frozen_at, artifact_sha256, materialization_state FROM app.submissions WHERE id = CAST(:sid AS uuid)"
                ),
                {"sid": shell["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert sub["materialization_state"] == "frozen" and sub["frozen_at"] is not None
        ws_status = s.execute(
            text("SELECT status FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert ws_status == "frozen"
    # Level 4 initialization from the frozen tree succeeds afterwards
    l4 = pc.post("/v1/workspaces/lease", json={"level_no": 4})
    assert l4.status_code == 200, l4.text
    assert l4.json()["workspace_id"] != data["workspace_id"]


def test_fault_hook_gating_403_when_disabled(client):
    """Fault injection is 403 unless allow_fault_injection AND non-production;
    when enabled, a conflict point fires ONCE, deterministically."""
    from app.db import app_session
    from sqlalchemy import text

    pc, data = _fenced_workspace(client)
    org = login(client, "organizer@example.com")
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    # default off -> 403
    r = oc.post("/v1/testing/faults", json={"point": "post_commit", "workspace_id": data["workspace_id"]})
    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "AUTH_FORBIDDEN"
    # enabled (dev environment) -> armed once; revision_conflict fires
    # deterministically at the next change and is ONE-SHOT
    settings.allow_fault_injection = True
    try:
        arm = oc.post("/v1/testing/faults", json={"point": "revision_conflict", "workspace_id": data["workspace_id"]})
        assert arm.status_code == 200, arm.text
        doc = pc.get(f"/v1/workspaces/{data['workspace_id']}/document").json()
        merged = {p: e["content"] for p, e in doc["files"].items()}
        merged["docs/fault-probe.md"] = "probe"
        fm = {p: {"content": c, "mode": "100644"} for p, c in merged.items()}
        fbody, fdigest, _ = encode_document(fm)
        fired = pc.patch(
            f"/v1/workspaces/{data['workspace_id']}/changes",
            json={
                "client_change_id": str(uuid.uuid4()),
                "base_revision": 1,
                "change_bytes": fbody,
                "change_hash": fdigest,
                "recovery": len(fbody.encode("utf-8")) > settings.workspace_normal_admission_bytes,
            },
            headers={"X-Workspace-Lease": data["lease_token"]},
        )
        assert fired.status_code == 409 and fired.json()["error"]["code"] == "REVISION_CONFLICT", fired.text
        # one-shot: the next change is processed normally
        doc = pc.get(f"/v1/workspaces/{data['workspace_id']}/document").json()
        merged = {p: e["content"] for p, e in doc["files"].items()}
        merged["docs/after-fault.md"] = "processed"
        fm = {p: {"content": c, "mode": "100644"} for p, c in merged.items()}
        body, digest, _ = encode_document(fm)
        ok = pc.patch(
            f"/v1/workspaces/{data['workspace_id']}/changes",
            json={
                "client_change_id": str(uuid.uuid4()),
                "base_revision": 1,
                "change_bytes": body,
                "change_hash": digest,
                "recovery": len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes,
            },
            headers={"X-Workspace-Lease": data["lease_token"]},
        )
        assert ok.status_code == 200, ok.text
        # unknown point rejected at arm time
        bad = oc.post("/v1/testing/faults", json={"point": "not_a_point", "workspace_id": data["workspace_id"]})
        assert bad.status_code == 422
        # participant role can never arm, even when enabled
        part = pc.post("/v1/testing/faults", json={"point": "before_commit", "workspace_id": data["workspace_id"]})
        # PR #71 review F2: participant tokens cannot authenticate on the
        # staff portal — 401 at the auth layer, stronger than the old 403.
        assert part.status_code == 401
        assert part.json()["error"]["code"] == "AUTH_SESSION_REVOKED"
    finally:
        settings.allow_fault_injection = False
    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 2  # the deterministic-conflict revision appended nothing extra


def test_ended_stage_auto_fence_completes_the_submission(client):
    """Finding (ended-stage fence): an admin end (stage moved past 'active')
    before the deadline must not strand open workspaces. The deadline scan
    qualifies the workspace, the AUTO fence gets 'ended' semantics and
    completes the submission instead of failing forever."""
    from app.db import app_session
    from app.workspace_submissions import scan_and_submit_fenced
    from sqlalchemy import text

    _pc, data = _fenced_workspace(client)
    # simulate the admin end AFTER the level window has passed: the stage is
    # 'ended' while the workspace is still open with no final submission
    db_exec(
        "UPDATE app.stages SET status = 'ended', ended_at = now(), "
        "ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3"
    )
    with app_session() as s:
        st = (
            s.execute(text("SELECT status, ends_at FROM app.stages WHERE kind = 'level' AND ordinal = 3"))
            .mappings()
            .first()
        )
        assert st["status"] == "ended"
        ws = s.execute(
            text("SELECT status FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert ws == "open"
    # the scan completes the workspace instead of failing on ROUND_ENDED
    assert scan_and_submit_fenced() == 1
    with app_session() as s:
        sub = s.execute(
            text("SELECT trigger_kind, status FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).first()
        assert sub is not None and sub[0] == "auto", sub
        ws = s.execute(
            text("SELECT status FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert ws == "materializing"
    # idempotent: a second scan finds nothing to do
    assert scan_and_submit_fenced() == 0


def test_ended_stage_manual_submit_still_refused(client):
    """Finding (ended-stage fence, both directions): the 'ended' semantics
    belong to the AUTO trigger only - a manual submit after the stage ended is
    still refused with ROUND_ENDED, both after and before the deadline."""
    from app.db import app_session
    from sqlalchemy import text

    pc, data = _fenced_workspace(client)
    db_exec(
        "UPDATE app.stages SET status = 'ended', ended_at = now(), "
        "ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3"
    )
    r = _submit(pc, data["workspace_id"], "ended-manual-key-0001")
    assert r.status_code == 409 and r.json()["error"]["code"] == "ROUND_ENDED", r.text
    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 0
    # the stage ended BEFORE the deadline: manual is still refused by the
    # status gate (ROUND_ENDED), never by silently completing the level
    db_exec(
        "UPDATE app.stages SET status = 'ended', ended_at = now(), "
        "ends_at = now() + interval '30 minutes' WHERE kind = 'level' AND ordinal = 3"
    )
    r2 = _submit(pc, data["workspace_id"], "ended-manual-key-0002")
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "ROUND_ENDED", r2.text
    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 0


def test_ended_stage_auto_still_respects_not_due(client):
    """Finding (ended-stage fence): the 'ended' semantics do not bypass the
    §7.2 deadline gate - an auto fence on an ended stage whose live deadline
    is still in the future stays NOT_DUE (the scan retries until due)."""
    from app.errors import ApiError
    from app.workspace_submissions import submit_workspace_level

    pc, data = _fenced_workspace(client)
    db_exec(
        "UPDATE app.stages SET status = 'ended', ended_at = now(), "
        "ends_at = now() + interval '30 minutes' WHERE kind = 'level' AND ordinal = 3"
    )
    try:
        submit_workspace_level(
            workspace_id=data["workspace_id"],
            trigger="auto",
            actor_id=pc.get("/v1/me").json()["id"],
            actor_role="participant",
            idempotency_key=f"auto-ended-notdue-{uuid.uuid4()}",
            request_id="test",
        )
        raise AssertionError("auto fence on an ended stage before the deadline must be NOT_DUE")
    except ApiError as exc:
        assert exc.code == "NOT_DUE"
