"""Submission fence tests (v3.6 spec §7.2/§7.3): the canonical fenced
transaction, manual-vs-auto single-submission races, NOT_DUE, epoch/watermark
behavior, the frozen transition hook, and fault-hook gating.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager as _admin_contextmanager

from app.config import settings
from app.workspace import encode_document, reset_admission_state
from conftest import ADMIN_URL, login
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, advance_team, db_exec, enter_workspace, flow_client, go_live, open_level_window
from sqlalchemy import create_engine as _admin_create_engine
from sqlalchemy.orm import sessionmaker as _admin_sessionmaker

# Fixture identity: main's PR #74 review fix revoked INSERT on app.users from
# the app_api runtime role, so account-provisioning fixtures below run on the
# privileged admin engine (the same identity seed.py uses for provisioning).
# admin_session mirrors app.db.app_session's commit-on-exit semantics.
_admin_engine_obj = _admin_create_engine(ADMIN_URL)
_AdminSessionMaker = _admin_sessionmaker(bind=_admin_engine_obj, expire_on_commit=False)


@_admin_contextmanager
def admin_session():
    s = _AdminSessionMaker()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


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
    (PR #72: the early-close base ended_at, tightened from ends_at) plus its
    grace window is still open stays NOT_DUE (the scan retries until due).
    The stage's grace is widened for the test so the window is deterministic
    wall-clock margin, not a milliseconds race with the statement clock."""
    from app.errors import ApiError
    from app.workspace_submissions import submit_workspace_level

    pc, data = _fenced_workspace(client)
    db_exec(
        "UPDATE app.stages SET status = 'ended', ended_at = now(), "
        "ends_at = now() + interval '30 minutes', grace_seconds = 300 "
        "WHERE kind = 'level' AND ordinal = 3"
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


def test_fence_deadline_contract_grace_window_and_early_close(client):
    """PR #72 fix (R5-3): the workspace fence applies the SAME deadline
    contract as every acceptance path - the stage's grace window on both
    triggers, and an early admin close (ended_at) tightening the base.

    Phase A (grace window): the deadline passed by 1 second while the
    stage's grace (default 3 s) still covers the instant. The fence must NOT
    fire (the auto scan finds nothing due), and a manual submit is ACCEPTED
    (202) - where the old fence refused with 409 ROUND_ENDED at the bare
    deadline while a levels-API submit in the same instant was accepted.

    Phase B (early close): a second team's stage is ended by an admin well
    before its scheduled end (ends_at stays 30 minutes out, ended_at is 1
    minute past). The fence must fire at the early-close base, not wait for
    the scheduled end - matching the legacy scanner and the participant
    gates.
    """
    from app.db import app_session
    from app.workspace_submissions import scan_and_submit_fenced
    from sqlalchemy import text

    # Phase A: grace window
    pc, data = _fenced_workspace(client)
    db_exec("UPDATE app.stages SET ends_at = now() - interval '1 second' WHERE kind = 'level' AND ordinal = 3")
    assert scan_and_submit_fenced() == 0, "the fence must not fire while the grace window is open"
    manual = _submit(pc, data["workspace_id"], "grace-window-manual-key-0001")
    assert manual.status_code == 202, manual.text
    assert manual.json()["replay"] is False

    # Phase B: early close on the second team's stage
    _pc2, data2 = _fenced_workspace(client, emails=__import__("flow_helpers").TEAM2)
    db_exec(
        "UPDATE app.stages SET status = 'ended', ended_at = now() - interval '1 minute', "
        "ends_at = now() + interval '30 minutes' WHERE kind = 'level' AND ordinal = 3"
    )
    assert scan_and_submit_fenced() == 1, "the fence must fire at the early-close base (ended_at), not ends_at"
    with app_session() as s:
        ws = (
            s.execute(
                text("SELECT status, write_epoch FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
                {"w": data2["workspace_id"]},
            )
            .mappings()
            .one()
        )
        assert ws["status"] == "materializing", "the early-closed stage's workspace was fenced"
        assert int(ws["write_epoch"]) == 2


def test_fence_closes_a_cold_member_whose_rows_were_preseeded_outside_the_transaction(client):
    """PR #72 fix (R8-1, adversarial round): the fence's flow-row pre-seed.

    _close_team_level initializes members with no flow rows INSIDE the fence
    transaction, under the stage and workspace locks. A cold member (an
    admin-added member who never opened the levels page; admin.py's add-member
    inserts only team_members) whose own manual submit inserts those rows
    pre-stage created an AB-BA cycle through the INSERT row lock: the fence's
    under-lock INSERT waited on the cold member's uncommitted insert while the
    manual transaction waited on the stage row the fence held. The pre-seed
    (submit_workspace_level -> _preseed_team_flow_rows) commits every member's
    rows BEFORE the fence transaction opens, so the in-transaction init
    becomes a no-op re-read and no pointer INSERT ever runs under the stage
    lock.

    This test builds the cold-member world and proves the fence closes them
    (the pre-seed is observable: the cold member's rows exist and are marked
    auto_submitted by the fence), and pins the pre-seed's call ordering.
    """
    import ast as _ast

    from sqlalchemy import text

    _pc, data = _fenced_workspace(client)

    # a cold member: in the team, with a user row, with NO participant rows
    # (the admin add-member shape - admin.py inserts only team_members)
    with admin_session() as s:
        lead = s.execute(text("SELECT id FROM app.users WHERE email = :e"), {"e": "p1.team1@example.com"}).scalar_one()
        cold = str(__import__("uuid").uuid4())
        s.execute(
            text(
                "INSERT INTO app.users (id, tenant_id, email, name, role) "
                "SELECT CAST(:id AS uuid), tenant_id, :email, 'Cold Member', 'participant' "
                "FROM app.users WHERE id = CAST(:lead AS uuid)"
            ),
            {"id": cold, "email": f"cold-{cold[:8]}@example.com", "lead": str(lead)},
        )
        s.execute(
            text(
                "INSERT INTO app.team_members (id, team_id, user_id, is_lead) "
                "SELECT CAST(:tm AS uuid), team_id, CAST(:u AS uuid), false "
                "FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"tm": str(__import__("uuid").uuid4()), "u": cold, "w": data["workspace_id"]},
        )
        have = s.execute(
            text("SELECT count(*) FROM app.participant_pointers WHERE user_id = CAST(:u AS uuid)"),
            {"u": cold},
        ).scalar_one()
        assert have == 0, "test setup: the cold member starts with no flow rows"

    # the deadline passes; the fence closes the level for the whole team
    db_exec("UPDATE app.stages SET ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3")
    from app.workspace_submissions import scan_and_submit_fenced

    assert scan_and_submit_fenced() == 1

    with admin_session() as s:
        rows = s.execute(
            text("SELECT count(*) FROM app.participant_pointers WHERE user_id = CAST(:u AS uuid)"),
            {"u": cold},
        ).scalar_one()
        assert rows == 1, "the cold member's flow rows were seeded by the fence path"
        status = s.execute(
            text("SELECT status FROM app.participant_progress WHERE user_id = CAST(:u AS uuid) AND level_no = 3"),
            {"u": cold},
        ).scalar_one()
        assert status == "auto_submitted", "the cold member's L3 was closed by the fence"

    # the pre-seed ordering pin: submit_workspace_level must call the
    # pre-seed BEFORE opening the fence transaction (with app_session()), and
    # no flow.init_participant_flow call may sit after the stage FOR UPDATE
    # inside submit_workspace_level's own body (the manual pre-stage init is
    # the allowed one; the belt-and-braces fallback lives in _close_team_level
    # and never INSERTs once the pre-seed ran).
    with open("app/workspace_submissions.py") as fh:
        src = fh.read()
    tree = _ast.parse(src)
    fn = next(n for n in _ast.walk(tree) if isinstance(n, _ast.FunctionDef) and n.name == "submit_workspace_level")
    preseed_line = tx_open_line = stage_line = -1
    for node in _ast.walk(fn):
        if (
            isinstance(node, _ast.Call)
            and isinstance(node.func, _ast.Name)
            and node.func.id == "_preseed_team_flow_rows"
        ):
            preseed_line = node.lineno
        if isinstance(node, _ast.With):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, _ast.Call) and isinstance(ctx.func, _ast.Name) and ctx.func.id == "app_session":
                    tx_open_line = node.lineno
        if (
            isinstance(node, _ast.Constant)
            and isinstance(node.value, str)
            and "FROM app.stages" in node.value
            and "FOR UPDATE" in node.value
        ):
            stage_line = max(stage_line, node.lineno)
    assert preseed_line > 0 and tx_open_line > 0 and stage_line > 0, "the fence transaction shape changed"
    assert preseed_line < tx_open_line, "the pre-seed must run before the fence transaction opens (R8-1)"
    for node in _ast.walk(fn):
        if (
            isinstance(node, _ast.Call)
            and isinstance(node.func, _ast.Attribute)
            and node.func.attr == "init_participant_flow"
        ):
            assert node.lineno < stage_line, (
                f"flow init at line {node.lineno} runs after the stage lock "
                "inside submit_workspace_level - an INSERT under the stage lock re-creates "
                "the R8-1 AB-BA cycle; use the pre-seed"
            )
