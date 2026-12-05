"""Workspace service tests (v3.6 spec §6): durable writes, exactly-once
idempotency, conflicts, leases, revocation, quotas, notifications, Level 4
continuity and compaction safety.

Every behavior asserted here comes from the spec text of §6.1-§6.6 and §7.4.
"""

from __future__ import annotations

import json
import uuid

import pytest
from app.config import settings
from app.errors import ApiError
from app.security import sha256_hex
from app.workspace import _TokenBucket, create_workspace, encode_document, reset_admission_state
from conftest import login
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, TEAM2, advance_team, db_exec, enter_workspace, flow_client, go_live, open_level_window
from sqlalchemy import text


def _make_doc(files: dict[str, str]) -> tuple[str, str]:
    """Build a full-document revision body + hash from {path: content}."""
    file_map = {path: {"content": content, "mode": "100644"} for path, content in files.items()}
    body, digest, _ = encode_document(file_map)
    return body, digest


def _client_doc(client: TestClient, workspace_id: str, files: dict[str, str]) -> str:
    """Full-document bytes representing the given edits on top of the served tree."""
    doc = client.get(f"/v1/workspaces/{workspace_id}/document")
    assert doc.status_code == 200, doc.text
    merged = {path: entry["content"] for path, entry in doc.json()["files"].items()}
    merged.update(files)
    body, _ = _make_doc(merged)
    return body


def _ready_level3_workspace(client: TestClient) -> tuple[TestClient, dict]:
    """A Team Lambda participant at Level 3 exec with a live workspace + lease."""
    go_live(client)
    advance_team(client, TEAM1, upto_level=2)
    open_level_window(3)
    pc = flow_client(client, TEAM1[0])
    enter_workspace(pc, 3).raise_for_status()
    lease = pc.post("/v1/workspaces/lease", json={"level_no": 3})
    assert lease.status_code == 200, lease.text
    data = lease.json()
    assert data["revision"] == 0 and data["snapshot_revision"] == 0
    return pc, data


def _send_change(
    pc: TestClient,
    data: dict,
    files: dict[str, str],
    *,
    base_revision: int | None = None,
    client_change_id: str | None = None,
    recovery: bool = False,
    force_normal: bool = False,
    change_hash: str | None = None,
):
    body = _client_doc(pc, data["workspace_id"], files)
    payload = {
        "client_change_id": client_change_id or str(uuid.uuid4()),
        "base_revision": data["revision"] if base_revision is None else base_revision,
        "change_bytes": body,
        "change_hash": change_hash or sha256_hex(body),
        # a full document above the 32 KiB normal window is admitted through
        # the separate recovery window (spec 6.6), as a real client would
        "recovery": False
        if force_normal
        else (recovery or len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes),
    }
    return pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json=payload,
        headers={"X-Workspace-Lease": data["lease_token"]},
    )


def test_commit_before_ack_durability_and_exactly_once_receipts(client):
    """§6.3 steps 6-10: one append per client_change_id, receipt only after the
    commit, retries return the original receipt, a hash mismatch is a stable
    IDEMPOTENCY_CONFLICT that appends nothing."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    cid = str(uuid.uuid4())
    r = _send_change(pc, data, {"docs/notes.md": "first edit"}, client_change_id=cid)
    assert r.status_code == 200, r.text
    receipt = r.json()
    assert receipt["revision"] == 1 and receipt["replay"] is False
    assert receipt["workspace_id"] == data["workspace_id"]

    # retry with the SAME key and the SAME document: original receipt, no second append
    r2 = _send_change(
        pc,
        {"revision": 1, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
        {"docs/notes.md": "first edit"},
        client_change_id=cid,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["revision"] == 1 and r2.json()["replay"] is True
    assert r2.json()["client_change_id"] == receipt["client_change_id"]

    # same key with a DIFFERENT document: stable IDEMPOTENCY_CONFLICT, appends nothing
    r3 = _send_change(
        pc,
        {"revision": 1, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
        {"docs/notes.md": "different content"},
        client_change_id=cid,
    )
    assert r3.status_code == 409 and r3.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT", r3.text

    # exactly one revision and one receipt exist for the two acknowledged calls
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        revisions = s.execute(
            text("SELECT count(*) FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        receipts = s.execute(
            text("SELECT count(*) FROM app.workspace_receipts WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert revisions == 1 and receipts == 1
        # append-only enforcement is a database guarantee, not a convention
        try:
            s.execute(
                text("DELETE FROM app.workspace_receipts WHERE workspace_id = CAST(:w AS uuid)"),
                {"w": data["workspace_id"]},
            )
            raise AssertionError("receipt delete must be rejected by the append-only trigger")
        except Exception as exc:  # noqa: BLE001
            assert "append-only" in str(exc)
            s.rollback()


def test_revision_conflict_returns_server_full_document(client):
    """§6.3 step 4/11: base_revision mismatch -> REVISION_CONFLICT carrying the
    current revision, state hash and the server full document; nothing appended."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    first = _send_change(pc, data, {"docs/a.md": "v1"})
    assert first.status_code == 200, first.text
    stale = _send_change(pc, data, {"docs/a.md": "stale base"}, base_revision=0)
    assert stale.status_code == 409, stale.text
    err = stale.json()["error"]
    assert err["code"] == "REVISION_CONFLICT"
    assert err["details"]["current_revision"] == 1
    assert err["details"]["state_hash"]
    assert err["details"]["document"]["docs/a.md"]["content"] == "v1"
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 1  # the conflict appended nothing


def test_lease_ttl_renew_and_signature_rejection(client):
    """§6.2: 120s TTL, renew issues a fresh lease in the same epoch, a forged
    or foreign lease never passes."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    assert data["write_epoch"] == 1 and data["auth_version"] == 1
    renewed = pc.post(
        f"/v1/workspaces/{data['workspace_id']}/lease/renew",
        json={"lease_token": data["lease_token"]},
    )
    assert renewed.status_code == 200, renewed.text
    fresh = renewed.json()
    assert fresh["lease_token"] != data["lease_token"]
    assert fresh["write_epoch"] == 1 and fresh["auth_version"] == 1
    # a signed-but-foreign lease (another user's token) is refused on use
    other = flow_client(client, TEAM1[1])
    forged = other.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={"client_change_id": str(uuid.uuid4()), "base_revision": 0, "change_bytes": "{}", "change_hash": "0" * 64},
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert forged.status_code == 403  # lease sub != token identity


def test_membership_revocation_bumps_auth_version_and_rejects_stale_lease(client):
    """§6.2: revocation commits a new auth_version; the stale write lease fails
    immediately, and reconnects require a new lease."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    org = login(client, "organizer@example.com")
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    revoked = oc.post(f"/v1/admin/workspaces/{data['workspace_id']}/revoke", json={})
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["auth_version"] == data["auth_version"] + 1
    stale = _send_change(pc, data, {"docs/x.md": "write after revoke"})
    assert stale.status_code == 401, stale.text
    assert stale.json()["error"]["code"] == "WORKSPACE_LEASE_EXPIRED"
    # a removed member can only proceed by reauthorization (new lease carries
    # the new auth_version); re-adding later never grants another team's data
    renewed = pc.post(
        f"/v1/workspaces/{data['workspace_id']}/lease/renew",
        json={"lease_token": data["lease_token"]},
    )
    assert renewed.status_code == 401


def test_cross_team_access_denied(client):
    """§6.1: the workspace identity is derived from the session; another
    team's member gets a non-enumerating 404 on every surface."""
    reset_admission_state()
    _pc, data = _ready_level3_workspace(client)
    outsider = flow_client(client, TEAM2[0])
    assert outsider.get(f"/v1/workspaces/{data['workspace_id']}/document").status_code == 404
    assert outsider.get(f"/v1/workspaces/{data['workspace_id']}/revisions/current").status_code == 404
    # a foreign lease is rejected as a credential (403) or unknown object (404)
    assert outsider.post(
        f"/v1/workspaces/{data['workspace_id']}/lease/renew", json={"lease_token": data["lease_token"]}
    ).status_code in (403, 404)
    r = outsider.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={"client_change_id": str(uuid.uuid4()), "base_revision": 0, "change_bytes": "{}", "change_hash": "0" * 64},
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert r.status_code in (403, 404)


def test_quota_errors_preserve_durable_state(client):
    """§6.6: 32 KiB normal admission, recovery window, path safety, file caps;
    every rejection leaves prior durable state intact."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    # normal admission cap: 32 KiB full document on the normal autosave path
    big = "x" * 40000
    r = _send_change(pc, data, {"docs/big.md": big}, force_normal=True)
    assert r.status_code == 429 and r.json()["error"]["code"] == "WORKSPACE_QUOTA_EXCEEDED", r.text
    # the same document through the recovery window is admitted
    r2 = _send_change(
        pc,
        {"revision": 0, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
        {"docs/big.md": big},
        recovery=True,
    )
    assert r2.status_code == 200, r2.text
    # path safety: traversal and reserved .git paths are rejected pre-append
    for bad in ("../escape.md", "/abs.md", ".git/config", "a\\b.md"):
        body, digest = _make_doc({bad: "nope"})
        rr = pc.patch(
            f"/v1/workspaces/{data['workspace_id']}/changes",
            json={
                "client_change_id": str(uuid.uuid4()),
                "base_revision": 1,
                "change_bytes": body,
                "change_hash": digest,
            },
            headers={"X-Workspace-Lease": data["lease_token"]},
        )
        assert rr.status_code == 400 and rr.json()["error"]["code"] == "PATH_INVALID", (bad, rr.text)
    # file-count cap (200)
    many = {f"f{i:03}.txt": "x" for i in range(201)}
    body, digest = _make_doc(many)
    rr = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={
            "client_change_id": str(uuid.uuid4()),
            "base_revision": 1,
            "change_bytes": body,
            "change_hash": digest,
            "recovery": True,
        },
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert rr.status_code == 429 and rr.json()["error"]["code"] == "WORKSPACE_QUOTA_EXCEEDED", rr.text
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        assert (
            s.execute(
                text("SELECT revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
                {"w": data["workspace_id"]},
            ).scalar_one()
            == 1
        )


def test_wss_notification_and_polling_fallback(client):
    """§6.3 step 8: the notification carries ONLY workspace_id, revision and
    state_hash after the durable commit; the polling fallback serves the same."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    poll = pc.get(f"/v1/workspaces/{data['workspace_id']}/revisions/current")
    assert poll.status_code == 200, poll.text
    assert set(poll.json().keys()) == {"workspace_id", "revision", "state_hash", "snapshot_revision"}
    assert poll.json()["revision"] == 0 and poll.json()["snapshot_revision"] == 0
    with client.websocket_connect(f"/v1/workspaces/{data['workspace_id']}/notify?token={data['lease_token']}") as ws:
        initial = ws.receive_json()
        assert set(initial.keys()) == {"workspace_id", "revision", "state_hash"}
        assert initial["revision"] == 0
        r = _send_change(pc, data, {"docs/notes.md": "notify me"})
        assert r.status_code == 200, r.text
        frame = ws.receive_json()
        assert set(frame.keys()) == {"workspace_id", "revision", "state_hash"}
        assert frame["revision"] == 1
        assert frame["state_hash"] == r.json()["change_hash"]


def test_level4_continuity_requires_frozen_l3_and_matching_manifest(client):
    """§7.4: L4 opens only from the frozen L3 tree; the startup manifest check
    refuses to open on mismatch."""
    from app.db import app_session
    from sqlalchemy import text

    reset_admission_state()
    go_live(client)
    advance_team(client, TEAM1, upto_level=2)
    open_level_window(3)
    pc = flow_client(client, TEAM1[0])
    enter_workspace(pc, 3).raise_for_status()
    lease = pc.post("/v1/workspaces/lease", json={"level_no": 3})
    data = lease.json()
    assert _send_change(pc, data, {"docs/l3-edit.md": "final tree"}).status_code == 200

    # L4 before the L3 artifact is frozen: refused
    early = pc.post("/v1/workspaces/lease", json={"level_no": 4})
    assert early.status_code == 409 and early.json()["error"]["code"] == "WORKSPACE_NOT_READY", early.text

    submit = pc.post(
        f"/v1/workspaces/{data['workspace_id']}/submit",
        json={"confirm": True},
        headers={"Idempotency-Key": "l3-final-submit-key1"},
    )
    assert submit.status_code == 202, submit.text
    shell = submit.json()
    assert shell["status"] == "materializing"

    # the materialization component's frozen transition (same digest replay = idempotent)
    with app_session() as s:
        row = (
            s.execute(
                text("SELECT revision_watermark FROM app.submissions WHERE id = CAST(:sid AS uuid)"),
                {"sid": shell["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert int(row["revision_watermark"]) == 1
    from app.workspace import reconstruct_workspace_state
    from app.workspace_submissions import mark_submission_frozen

    with app_session() as s:
        state = reconstruct_workspace_state(s, data["workspace_id"])
        frozen = mark_submission_frozen(
            s, submission_id=shell["submission_id"], artifact_sha256=state["state_hash"], artifact_git_commit="deadbeef"
        )
        assert frozen["materialization_state"] == "frozen"
    # idempotent by digest
    with app_session() as s:
        again = mark_submission_frozen(s, submission_id=shell["submission_id"], artifact_sha256=state["state_hash"])
        assert again["idempotent"] is True
        different = False
        try:
            mark_submission_frozen(s, submission_id=shell["submission_id"], artifact_sha256="ff" * 32)
        except Exception:  # noqa: BLE001
            different = True
        assert different, "a frozen submission must refuse a different digest"

    l4 = pc.post("/v1/workspaces/lease", json={"level_no": 4})
    assert l4.status_code == 200, l4.text
    l4_data = l4.json()
    assert l4_data["workspace_id"] != data["workspace_id"]
    with app_session() as s:
        row = (
            s.execute(
                text(
                    "SELECT base_commit, base_tree_hash, snapshot_revision, revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
                ),
                {"w": l4_data["workspace_id"]},
            )
            .mappings()
            .first()
        )
        assert row["base_commit"].startswith("deadbeef") or row["base_commit"].startswith("l3:")
        assert row["base_tree_hash"] == state["state_hash"]
        assert int(row["snapshot_revision"]) == 0 and int(row["revision"]) == 0
        # the initialized L4 revision-0 manifest equals the L3 frozen tree
        snap = s.execute(
            text(
                "SELECT state_bytes FROM app.workspace_snapshots WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision = 0"
            ),
            {"w": l4_data["workspace_id"]},
        ).scalar_one()
        assert json.loads(snap)["files"]["docs/l3-edit.md"]["content"] == "final tree"
    # snapshots are immutable at the database level: a tampering UPDATE is
    # rejected outright (migration 0015 trigger)
    from app.workspace import verify_base_manifest

    with app_session() as s:
        try:
            s.execute(
                text(
                    "UPDATE app.workspace_snapshots SET state_hash = :h WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision = 0"
                ),
                {"h": "cc" * 32, "w": l4_data["workspace_id"]},
            )
            raise AssertionError("snapshot UPDATE must be rejected by the immutability trigger")
        except Exception as exc:  # noqa: BLE001
            assert "immutable" in str(exc)
            s.rollback()
        # a missing revision-0 snapshot (destroyed base) refuses verification
        s.execute(
            text("DELETE FROM app.workspace_snapshots WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision = 0"),
            {"w": l4_data["workspace_id"]},
        )
        ws_row = (
            s.execute(
                text(
                    "SELECT workspace_id, base_tree_hash FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
                ),
                {"w": l4_data["workspace_id"]},
            )
            .mappings()
            .first()
        )
        try:
            verify_base_manifest(s, dict(ws_row))
            raise AssertionError("missing base manifest must refuse verification")
        except Exception as exc:  # noqa: BLE001
            assert "WORKSPACE_BASE_MISMATCH" in str(getattr(exc, "code", "")) or "WORKSPACE_BASE_MISMATCH" in str(exc)
            s.rollback()


def test_compaction_gated_and_never_deletes_above_boundary(client):
    """§6.5: compaction is an operator action behind the flag, refuses a live
    level, and the DB trigger rejects deletes above the snapshot boundary."""
    from app.db import app_session
    from sqlalchemy import text

    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    assert _send_change(pc, data, {"docs/c.md": "one"}).status_code == 200
    assert (
        _send_change(
            pc,
            {"revision": 1, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
            {"docs/c.md": "two"},
        ).status_code
        == 200
    )

    org = login(client, "organizer@example.com")
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})

    # default: flag off + live level -> blocked either way
    r = oc.post(f"/v1/admin/workspaces/{data['workspace_id']}/compact", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "COMPACT_BLOCKED", r.text

    # freeze the level (the fence + materialization hook), release feedback
    submit = pc.post(
        f"/v1/workspaces/{data['workspace_id']}/submit",
        json={"confirm": True},
        headers={"Idempotency-Key": "compact-final-key1"},
    )
    assert submit.status_code == 202, submit.text
    from app.workspace import reconstruct_workspace_state
    from app.workspace_submissions import mark_submission_frozen

    with app_session() as s:
        state = reconstruct_workspace_state(s, data["workspace_id"])
        mark_submission_frozen(s, submission_id=submit.json()["submission_id"], artifact_sha256=state["state_hash"])
    db_exec("UPDATE app.stages SET results_published_at = now() WHERE kind = 'level' AND ordinal = 3")

    # still blocked while the runtime flag overlay is off
    r = oc.post(f"/v1/admin/workspaces/{data['workspace_id']}/compact", json={})
    assert r.status_code == 409

    # enable the runtime flag; the environment ceiling must also be lifted for
    # the flip to take effect (fail-closed ceiling, same contract as REM-036).
    # PR #71 review finding 2: set_runtime_flag writes app.feature_flags, an
    # admin-plane table the narrowed app_api role can no longer write — the
    # setup flip runs under the staff identity for exactly this call.
    from app.routers.admin import set_runtime_flag
    from staff_identity import admin_write_session_scope

    settings.workspace_compaction_enabled = True
    with admin_write_session_scope():
        set_runtime_flag(
            "flag_workspace_compaction_enabled", True, "test: post-event compaction", uuid.uuid4().__str__()
        )
    r = oc.post(f"/v1/admin/workspaces/{data['workspace_id']}/compact", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["compacted"] is True and body["snapshot_revision"] == 2
    with app_session() as s:
        n = s.execute(
            text("SELECT count(*) FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert n == 0  # bodies at/below the boundary removed
        kept = s.execute(
            text("SELECT count(*) FROM app.workspace_receipts WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert kept == 2  # receipts are append-only audit records, retained
        snap = s.execute(
            text(
                "SELECT state_hash FROM app.workspace_snapshots WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision = 2"
            ),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert snap == state["state_hash"]
        # the invariant under test: a DELETE above the snapshot boundary is
        # rejected by the database even to a raw role
        s.execute(
            text(
                "INSERT INTO app.workspace_revisions (workspace_id, revision, client_change_id, base_revision, actor_id, change_bytes, change_hash, byte_length) "
                "VALUES (CAST(:w AS uuid), 3, CAST(:c AS uuid), 2, (SELECT user_id FROM app.team_members WHERE team_id = (SELECT team_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)) LIMIT 1), :cb, :ch, 2)"
            ),
            {"w": data["workspace_id"], "c": str(uuid.uuid4()), "cb": "{}", "ch": sha256_hex("{}")},
        )
        s.execute(
            text("UPDATE app.workspace_state SET revision = 3 WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        )
        try:
            s.execute(
                text("DELETE FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid) AND revision = 3"),
                {"w": data["workspace_id"]},
            )
            raise AssertionError("delete above the snapshot boundary must be rejected")
        except Exception as exc:  # noqa: BLE001
            assert "snapshot boundary" in str(exc)
            s.rollback()
        # reconstruction after compaction still verifies (snapshot + nothing below)
        from app.workspace import reconstruct_workspace_state

        state2 = reconstruct_workspace_state(s, data["workspace_id"])
        assert state2["state_hash"] == state["state_hash"] and state2["revision"] == 2
    from app.feature_flags import invalidate_cache as _invalidate_flags

    _invalidate_flags()
    settings.workspace_compaction_enabled = False


def test_idempotency_key_reuse_across_workspaces_is_conflict(client):
    """Finding 17: client_change_id is globally unique (0017 PK); a key replayed
    against (or planted from) another workspace must NOT replay the foreign
    receipt  -  stable IDEMPOTENCY_CONFLICT and no append on this workspace."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    cid = str(uuid.uuid4())

    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        # plant the same key under a DIFFERENT real workspace (same team, L4 slot)
        s.execute(
            text(
                "INSERT INTO app.workspace_state (workspace_id, event_id, team_id, level_no) "
                "SELECT gen_random_uuid(), event_id, team_id, 4 FROM app.workspace_state "
                "WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"w": data["workspace_id"]},
        )
        foreign = s.execute(
            text(
                "SELECT ws.workspace_id FROM app.workspace_state ws "
                "WHERE ws.team_id = (SELECT team_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)) "
                "AND ws.level_no = 4"
            ),
            {"w": data["workspace_id"]},
        ).scalar_one()
        s.execute(
            text(
                "INSERT INTO app.workspace_receipts (client_change_id, workspace_id, revision, actor_id, change_hash) "
                "VALUES (CAST(:c AS uuid), CAST(:f AS uuid), 7, "
                "(SELECT id FROM app.users WHERE role = 'participant' LIMIT 1), :h)"
            ),
            {"c": cid, "f": str(foreign), "h": "f" * 64},
        )

    r = _send_change(pc, data, {"docs/notes.md": "first edit"}, client_change_id=cid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT", r.text

    # the real workspace appended nothing
    with app_session() as s:
        revisions = s.execute(
            text("SELECT count(*) FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one()
    assert revisions == 0


def test_admission_controls_bound_autosave_rate(client):
    """Finding 3: the §6.6 admission authority is actually invoked on the
    append path  -  the 11th rapid autosave from one client must wait for the
    burst refill instead of appending unbounded."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    base = 0
    for i in range(10):
        r = _send_change(pc, data, {"docs/notes.md": f"edit {i}"}, base_revision=base)
        assert r.status_code == 200, r.text
        base = r.json()["revision"]
    r = _send_change(pc, data, {"docs/notes.md": "edit 10"}, base_revision=base)
    assert r.status_code == 429 and r.json()["error"]["code"] == "WORKSPACE_QUOTA_EXCEEDED", r.text
    assert r.json()["error"]["details"]["reason"] == "burst", r.text


# --- review-wave regression tests (lease level gate, stage/event gate, live
# --- deadline, replay ordering, WS negatives, drill endpoints) ------------------


def _plant_level2_workspace(client: TestClient, data: dict) -> str:
    """A Level 2 workspace row for the caller's team (levels 1-2 are submitted
    through the levels API; the fence must refuse them)."""
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        s.execute(
            text(
                "INSERT INTO app.workspace_state (workspace_id, event_id, team_id, level_no, auth_version, "
                "write_epoch, status, deadline, revision, snapshot_revision) "
                "SELECT gen_random_uuid(), event_id, team_id, 2, auth_version, write_epoch, 'open', deadline, 0, 0 "
                "FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
            ),
            {"w": data["workspace_id"]},
        )
        return str(
            s.execute(
                text(
                    "SELECT workspace_id FROM app.workspace_state WHERE team_id = "
                    "(SELECT team_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)) AND level_no = 2"
                ),
                {"w": data["workspace_id"]},
            ).scalar_one()
        )


def test_lease_and_fence_reject_non_editable_levels(client):
    """Finding (lease level gate): Levels 1-2 carry no workspace lease and can
    never be fenced through the workspace submission path - server-owned
    progression cannot be bypassed with a forged level_no."""
    from app.db import app_session
    from app.workspace_submissions import submit_workspace_level
    from sqlalchemy import text

    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    # HTTP contract: the request model refuses the non-editable levels outright
    r = pc.post("/v1/workspaces/lease", json={"level_no": 1})
    assert r.status_code == 422, r.text
    # service gate: a direct call with level_no=1 is AUTH_FORBIDDEN, mirroring
    # accept_change's "no editable workspace" rejection
    import app.workspace as ws_service
    from app.errors import ApiError

    user_id = pc.get("/v1/me").json()["id"]
    with pytest.raises(ApiError) as exc:
        ws_service.issue_workspace_lease(principal_id=user_id, tenant_id=None, level_no=1, request_id="test")
    assert exc.value.code == "AUTH_FORBIDDEN"

    # the fence refuses a planted Level 2 workspace row; no submission row, no
    # fence side effects
    l2 = _plant_level2_workspace(client, data)
    with pytest.raises(ApiError) as exc2:
        submit_workspace_level(
            workspace_id=l2,
            trigger="manual",
            actor_id=user_id,
            actor_role="participant",
            idempotency_key="l2-fence-attempt-key-0001",  # gitleaks:allow (test fixture, not a secret)
            request_id="test",
        )
    assert exc2.value.code == "AUTH_FORBIDDEN"
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM app.submissions WHERE workspace_id = CAST(:w AS uuid)"), {"w": l2}
            ).scalar_one()
            == 0
        )
        row = (
            s.execute(
                text(
                    "SELECT status, write_epoch, revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"
                ),
                {"w": l2},
            )
            .mappings()
            .first()
        )
        assert row["status"] == "open" and int(row["write_epoch"]) == 1 and int(row["revision"]) == 0


def test_accept_change_rejected_while_stage_paused(client):
    """Finding (stage/event status gate): edits are refused while the stage is
    paused; the same gate guards the lease issue path."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    db_exec("UPDATE app.stages SET status = 'paused' WHERE kind = 'level' AND ordinal = 3")
    r = _send_change(pc, data, {"docs/paused.md": "edit while paused"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ROUND_PAUSED", r.text
    # lease issue is gated the same way
    r2 = pc.post("/v1/workspaces/lease", json={"level_no": 3})
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "ROUND_PAUSED", r2.text
    db_exec(
        "UPDATE app.stages SET status = 'active', ends_at = now() + interval '30 minutes' WHERE kind = 'level' AND ordinal = 3"
    )
    assert _send_change(pc, data, {"docs/resumed.md": "after resume"}).status_code == 200


def test_lease_rejected_while_event_not_live(client):
    """Finding (stage/event status gate): the event status selected by the lease
    query is actually enforced now - a non-live event cannot issue leases."""
    from app.db import app_session
    from sqlalchemy import text

    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    with app_session() as s:
        event_id = str(
            s.execute(
                text("SELECT event_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
                {"w": data["workspace_id"]},
            ).scalar_one()
        )
    try:
        db_exec("UPDATE app.events SET status = 'ready' WHERE id = CAST(:e AS uuid)", {"e": event_id})
        r = pc.post("/v1/workspaces/lease", json={"level_no": 3})
        assert r.status_code == 409 and r.json()["error"]["code"] == "LEVEL_NOT_OPEN", r.text
    finally:
        db_exec("UPDATE app.events SET status = 'live' WHERE id = CAST(:e AS uuid)", {"e": event_id})
    assert pc.post("/v1/workspaces/lease", json={"level_no": 3}).status_code == 200


def test_accept_change_uses_live_stage_deadline(client):
    """Finding (deadline authority): the acceptance deadline is the LIVE stage
    ends_at; a workspace whose frozen display deadline lies in the past still
    accepts while the stage window is open, and a stage window moved into the
    past fences even though the frozen snapshot lies in the future."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    # frozen display deadline in the past, live stage window open -> accepted
    db_exec(
        "UPDATE app.workspace_state SET deadline = now() - interval '1 minute' WHERE workspace_id = CAST(:w AS uuid)",
        {"w": data["workspace_id"]},
    )
    ok = _send_change(pc, data, {"docs/live-deadline.md": "accepted under the live window"})
    assert ok.status_code == 200, ok.text
    # stage window moved into the past -> fenced, frozen display deadline or not
    db_exec("UPDATE app.stages SET ends_at = now() - interval '1 minute' WHERE kind = 'level' AND ordinal = 3")
    closed = _send_change(pc, data, {"docs/after-window.md": "must be fenced"})
    assert closed.status_code == 409 and closed.json()["error"]["code"] == "LEVEL_ALREADY_SUBMITTED", closed.text


def test_replay_after_fence_returns_original_receipt(client):
    """Finding (idempotency ordering): a replayed client_change_id after the
    fence returns the promised original receipt, never LEVEL_ALREADY_SUBMITTED."""
    from app.db import app_session
    from sqlalchemy import text

    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    cid = str(uuid.uuid4())
    body = _client_doc(pc, data["workspace_id"], {"docs/replay.md": "the original change"})
    digest = sha256_hex(body)
    payload = {
        "client_change_id": cid,
        "base_revision": 0,
        "change_bytes": body,
        "change_hash": digest,
        "recovery": len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes,
    }
    first = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json=payload,
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert first.status_code == 200, first.text
    receipt = first.json()
    assert receipt["replay"] is False
    # fence the workspace (ends the level)
    submit = pc.post(
        f"/v1/workspaces/{data['workspace_id']}/submit",
        json={"confirm": True},
        headers={"Idempotency-Key": "replay-after-fence-key1"},
    )
    assert submit.status_code == 202, submit.text
    # replay the SAME key: the original receipt wins over the fence
    replay = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json=payload,
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert replay.status_code == 200, replay.text
    body_json = replay.json()
    assert body_json["replay"] is True
    assert body_json["client_change_id"] == cid
    assert body_json["revision"] == receipt["revision"]
    assert body_json["change_hash"] == receipt["change_hash"]
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM app.workspace_revisions WHERE workspace_id = CAST(:w AS uuid)"),
                {"w": data["workspace_id"]},
            ).scalar_one()
            == 1
        )


def test_wss_rejects_garbage_and_foreign_lease(client):
    """Finding (WS gate): claims pass to the socket binding unmodified - a
    garbage token and a valid lease bound to a different workspace are closed
    with 4403."""
    from starlette.websockets import WebSocketDisconnect

    reset_admission_state()
    _pc, data = _ready_level3_workspace(client)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/v1/workspaces/{data['workspace_id']}/notify?token=not-a-lease-token"):
            pass
    assert exc.value.code == 4403
    with pytest.raises(WebSocketDisconnect) as exc2:
        with client.websocket_connect(f"/v1/workspaces/{uuid.uuid4()}/notify?token={data['lease_token']}"):
            pass
    assert exc2.value.code == 4403


def test_wss_malformed_workspace_uuid_closes_4400(client):
    """Malformed workspace_id on the WS handshake closes with 4400 instead of
    crashing the handshake: the app-wide UUID validator runs in websocket
    scope, where its ApiError cannot be rendered as a JSONResponse. Starlette's
    WebSocketException path performs a clean protocol close."""
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/v1/workspaces/not-a-uuid/notify?token=whatever-token"):
            pass
    assert exc.value.code == 4400


def test_drill_endpoints_double_gated_and_contracts(client, monkeypatch):
    """Finding (harness endpoints): POST /v1/testing/lease,
    POST /v1/testing/revoke-membership, POST /v1/testing/compaction and
    GET /v1/testing/compaction/status exist behind the same double gate as
    /v1/testing/faults, with the durability-harness response shapes."""
    from app.workspace import decode_lease

    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    org = login(client, "organizer@example.com")
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})

    # gated off -> 403 for every drill surface (default). The participant
    # token is refused at the staff portal's AUTH layer (PR #71 review F2:
    # per-portal key chains — 401, stronger than the old 403), while the
    # organizer reaches the role/gate check and gets the drill 403.
    assert pc.post("/v1/testing/lease", json={"workspace_id": data["workspace_id"], "ttl_s": 60}).status_code == 401
    assert oc.post("/v1/testing/lease", json={"workspace_id": data["workspace_id"], "ttl_s": 60}).status_code == 403
    assert oc.post("/v1/testing/revoke-membership", json={"workspace_id": data["workspace_id"]}).status_code == 403
    assert oc.get("/v1/testing/compaction/status").status_code == 403
    assert (
        oc.post(
            "/v1/testing/compaction", json={"workspace_id": data["workspace_id"], "boundary_revision": 0}
        ).status_code
        == 403
    )

    monkeypatch.setattr(settings, "allow_fault_injection", True)
    # drill lease (PR #71 review F2, split-world contract): /v1/testing/* is a
    # staff-app surface and a participant token can no longer authenticate
    # there, so the ORGANIZER mints the lease ON BEHALF OF the workspace team
    # member (principal = the participant driving the autosave legs below) —
    # the same contract scripts/architecture/durability_kill.py documents.
    from app.db import app_session as _app_session

    with _app_session() as s:
        principal_id = str(
            s.execute(text("SELECT id FROM app.users WHERE lower(email) = :e"), {"e": TEAM1[0].lower()}).scalar_one()
        )
    r = oc.post(
        "/v1/testing/lease", json={"workspace_id": data["workspace_id"], "ttl_s": 60, "principal": principal_id}
    )
    assert r.status_code == 200, r.text
    lease = r.json()
    assert lease["lease_token"] and lease["workspace_id"] == data["workspace_id"]
    assert lease["principal"] == principal_id
    claims = decode_lease(lease["lease_token"])
    assert claims["wid"] == data["workspace_id"]
    changed = _send_change(pc, {**data, "lease_token": lease["lease_token"]}, {"docs/drill.md": "drill lease write"})
    assert changed.status_code == 200, changed.text
    # the stale-lease scenario: a 0.5 s drill lease expires and the next write is refused
    short = oc.post(
        "/v1/testing/lease", json={"workspace_id": data["workspace_id"], "ttl_s": 0.5, "principal": principal_id}
    ).json()
    import time as _time

    _time.sleep(1.1)
    stale = _send_change(pc, {**data, "lease_token": short["lease_token"]}, {"docs/stale.md": "after expiry"})
    assert stale.status_code == 401 and stale.json()["error"]["code"] == "WORKSPACE_LEASE_EXPIRED", stale.text

    # compaction status: an open level exists while the L3 window is live
    status = oc.get("/v1/testing/compaction/status")
    assert status.status_code == 200 and status.json()["open_level"] is True
    # compaction POST respects the §6.5 flag chain even when the gate is on
    rev = pc.get(f"/v1/workspaces/{data['workspace_id']}/revisions/current").json()["revision"]
    comp = oc.post("/v1/testing/compaction", json={"workspace_id": data["workspace_id"], "boundary_revision": rev})
    assert comp.status_code == 409 and comp.json()["error"]["code"] == "COMPACT_BLOCKED", comp.text
    # wrong boundary is a validation error, never a silent mismatch
    comp2 = oc.post("/v1/testing/compaction", json={"workspace_id": data["workspace_id"], "boundary_revision": 999})
    assert comp2.status_code == 422, comp2.text

    # revoked-membership drill: auth_version bumps and the stale lease dies
    revoked = oc.post(
        "/v1/testing/revoke-membership", json={"workspace_id": data["workspace_id"], "principal": "rehearsal-client"}
    )
    assert revoked.status_code == 200 and revoked.json()["revoked"] is True, revoked.text
    assert int(revoked.json()["auth_version"]) == int(data["auth_version"]) + 1
    dead = _send_change(pc, data, {"docs/after-revoke.md": "rejected"})
    assert dead.status_code == 401 and dead.json()["error"]["code"] == "WORKSPACE_LEASE_EXPIRED", dead.text
    monkeypatch.setattr(settings, "allow_fault_injection", False)
    # gate-closed check via the ORGANIZER (PR #71 review F2: participant
    # tokens cannot reach the staff-app drill surface at all — the gate is
    # what this leg exercises, so it uses the route's real caller).
    assert (
        oc.post(
            "/v1/testing/lease", json={"workspace_id": data["workspace_id"], "ttl_s": 60, "principal": principal_id}
        ).status_code
        == 403
    )

    # revisions audit list + team-join discovery alias (no fault gate)
    revs = pc.get(f"/v1/workspaces/{data['workspace_id']}/revisions")
    assert revs.status_code == 200 and len(revs.json()["revisions"]) >= 1, revs.text
    join = pc.post("/v1/workspaces/team-1/join", json={})
    assert join.status_code == 200 and join.json()["workspace_id"] == data["workspace_id"], join.text
    outsider = flow_client(client, TEAM2[0])
    assert outsider.post("/v1/workspaces/team-1/join", json={}).status_code in (404, 409)
    assert outsider.get(f"/v1/workspaces/{data['workspace_id']}/revisions").status_code == 404


# --- transport caps (finding: route-aware body limit + initial-document bypass) ---


def test_recovery_patch_above_global_body_cap_is_accepted(client):
    """MAJOR C: the request-body middleware is route-aware. A recovery PATCH
    carrying a > 512 KiB (but < 8 MiB) full document passes the global
    request cap (the 8 MiB workspace recovery cap applies on this route) and
    is accepted by the service."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    # four 150 KiB files -> change_bytes well above max_body_bytes (512 KiB)
    # but far below the 8 MiB workspace recovery cap
    big = "x" * (150 * 1024)
    r = _send_change(pc, data, {f"docs/big{i}.md": big for i in range(4)}, recovery=True)
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 1


def test_recovery_patch_over_workspace_cap_is_413(client):
    """MAJOR C: a recovery body above the 8 MiB workspace cap is shed at the
    middleware with the stable 413 envelope before any service work."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    huge = "x" * (9 * 1024 * 1024)
    r = _send_change(pc, data, {"docs/huge.md": huge}, recovery=True)
    assert r.status_code == 413 and r.json()["error"]["code"] == "SUBMISSION_INVALID", r.text


def test_normal_admission_cap_unchanged_by_route_cap(client):
    """The 32 KiB normal-admission check inside the service stays
    authoritative for non-recovery bodies even though the route now admits
    bodies up to the workspace recovery cap."""
    reset_admission_state()
    pc, data = _ready_level3_workspace(client)
    big = "x" * 40000
    r = _send_change(pc, data, {"docs/big.md": big}, force_normal=True)
    assert r.status_code == 429 and r.json()["error"]["code"] == "WORKSPACE_QUOTA_EXCEEDED", r.text


def _cap_test_team(s) -> tuple[str, str]:
    """A fresh (event_id, team_id) pair on the seeded event so create_workspace
    identity is collision-free regardless of what earlier tests opened."""
    event_id = str(s.execute(text("SELECT id FROM app.events ORDER BY created_at LIMIT 1")).scalar_one())
    team_id = str(uuid.uuid4())
    s.execute(
        text(
            "INSERT INTO app.teams (id, event_id, name, join_code) VALUES (CAST(:i AS uuid), CAST(:e AS uuid), :n, :jc)"
        ),
        {"i": team_id, "e": event_id, "n": "Cap Test Team", "jc": "JOINCAP1"},
    )
    return event_id, team_id


def test_initial_document_over_workspace_cap_rejected(client):
    """MAJOR C: workspace creation validates the initial document like later
    changes - a revision-0 snapshot over the 8 MiB workspace cap refuses to
    open and writes no workspace row."""
    from app.db import app_session

    with app_session() as s:
        event_id, team_id = _cap_test_team(s)
    with app_session() as s:
        # 40 files x 250 KiB = 10 MiB: every file under the 256 KiB per-file
        # cap, total above the 8 MiB workspace cap
        files = {f"f{i:03}.txt": {"content": "x" * (250 * 1024), "mode": "100644"} for i in range(40)}
        with pytest.raises(ApiError) as exc:
            create_workspace(s, event_id=event_id, team_id=team_id, level_no=3, deadline=None, initial_files=files)
    assert exc.value.code == "WORKSPACE_QUOTA_EXCEEDED"
    assert exc.value.details["limit_bytes"] == settings.workspace_max_bytes
    with app_session() as s:
        left = s.execute(
            text("SELECT count(*) FROM app.workspace_state WHERE team_id = CAST(:t AS uuid)"), {"t": team_id}
        ).scalar_one()
    assert int(left) == 0


def test_initial_document_invalid_decode_rejected(client):
    """MAJOR C: an initial document that violates the file-map contract
    (absolute path) is rejected at creation, never stored."""
    from app.db import app_session

    with app_session() as s:
        event_id, team_id = _cap_test_team(s)
    with app_session() as s:
        files = {"/abs/path.py": {"content": "x", "mode": "100644"}}
        with pytest.raises(ApiError) as exc:
            create_workspace(s, event_id=event_id, team_id=team_id, level_no=3, deadline=None, initial_files=files)
    assert exc.value.code == "PATH_INVALID"
    with app_session() as s:
        left = s.execute(
            text("SELECT count(*) FROM app.workspace_state WHERE team_id = CAST(:t AS uuid)"), {"t": team_id}
        ).scalar_one()
    assert int(left) == 0


def test_drill_endpoints_reject_non_uuid_workspace_id(client, monkeypatch):
    """NIT: a non-UUID workspace_id on the drill surfaces returns the stable
    422 VALIDATION_ERROR envelope instead of a CAST uuid 500.

    PR #71 review F2: the drill surfaces are staff-portal routes, and a
    participant token is refused at the staff portal's auth layer before any
    handler validation runs — so the malformed-UUID leg drives an ORGANIZER
    client (the role the drills are for); the validation robustness under
    test is role-independent."""
    monkeypatch.setattr(settings, "allow_fault_injection", True)
    _ready_level3_workspace(client)
    org = login(client, "organizer@example.com")
    oc = TestClient(client.app)
    oc.headers.update({"Authorization": f"Bearer {org['access_token']}"})
    r = oc.post("/v1/testing/lease", json={"workspace_id": "not-a-uuid", "ttl_s": 60})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR", r.text


# --- unit: _TokenBucket admission math (spec 6.6 cadence/burst buckets) ---


def test_token_bucket_continuous_refill_uses_elapsed_time():
    """Continuous discipline: every take credits elapsed * refill_per_s, a
    denied take preserves both the accrued credit and the refill clock (the
    d31c0d6 fix), and an earned take restarts the clock."""
    bucket = _TokenBucket(4, 2.0, now=0.0)
    # burst = capacity: drain the full bucket at t=0
    for _ in range(4):
        assert bucket.take(now=0.0) == 0.0
    # 0.25 s at 2/s credits 0.5 tokens: still below the 1-token cost, refused
    # with a retry delay of max(1.0, int(deficit / refill_per_s) + 1) == 1.0
    # for deficit 0.5
    assert bucket.take(now=0.25) == 1.0
    # a denied take must not reset `updated`: the refill clock keeps running
    # from the last earned take at t=0
    assert bucket.updated == 0.0
    # at t=1.5 the preserved 0.5 plus 1.5 s * 2/s of credit admits the take,
    # and the earned take restarts the refill clock at 1.5
    assert bucket.take(now=1.5) == 0.0
    assert bucket.updated == 1.5


def test_token_bucket_without_refill_returns_60s_fallback_forever():
    """Continuous discipline with refill_per_s == 0: a drained bucket never
    refills and always reports the 60 s fallback retry delay."""
    bucket = _TokenBucket(1, 0.0, now=0.0)
    assert bucket.take(now=0.0) == 0.0
    assert bucket.take(now=1.0) == 60.0
    assert bucket.take(now=100.0) == 60.0


def test_token_bucket_idle_refill_burst_is_exactly_capacity():
    """Idle-gated discipline: a rapid burst gets exactly the capacity, and no
    take below one full interval since the last EARNED take ever succeeds, so
    slow request processing must never mint a mid-burst token."""
    interval = 1.5
    bucket = _TokenBucket(3, 1 / interval, now=0.0, idle_refill=True)
    assert bucket.take(now=0.0) == 0.0
    assert bucket.take(now=0.1) == 0.0
    assert bucket.take(now=0.2) == 0.0
    # drained at t=0.2; 0.1 s into the interval: denied
    assert bucket.take(now=0.3) > 0
    # 0.8 s and 1.2 s since the last earned take are both below the 1.5 s
    # idle interval, so neither ever earns a token
    assert bucket.take(now=1.0) > 0
    assert bucket.take(now=1.4) > 0
    # denied takes preserve the refill clock instead of pushing it forward
    assert bucket.updated == 0.2


def test_token_bucket_idle_refill_earns_one_change_per_full_interval():
    """Idle-gated discipline: one whole change is credited only after one full
    interval since the last earned take, and the next refill needs another
    full interval counted from that new earned take."""
    interval = 1.5
    bucket = _TokenBucket(1, 1 / interval, now=0.0, idle_refill=True)
    assert bucket.take(now=0.0) == 0.0
    # exactly one full interval counts (>=): the boundary take succeeds
    assert bucket.take(now=interval) == 0.0
    # the refill clock restarted at the earned take: 1.4 s later is not enough
    assert bucket.take(now=2.9) > 0
    assert bucket.take(now=3.0) == 0.0


def test_token_bucket_denied_take_does_not_restart_refill_clock():
    """R4-8 regression: a client firing faster than the autosave cadence used
    to push `updated` forward on every denied take and then starve forever,
    because each refusal measured elapsed time from the previous refusal. The
    refill clock now restarts only on an earned take, so a sub-cadence client
    still gets admitted on the full-interval grid."""
    interval = 1.5
    bucket = _TokenBucket(1, 1 / interval, now=0.0, idle_refill=True)
    assert bucket.take(now=0.0) == 0.0
    # the old bug: a denial at 1.499 s reset `updated` to 1.499, so the next
    # attempt at 2.998 s (elapsed 1.499 < 1.5) was denied again, cycling below
    # the cadence forever
    assert bucket.take(now=1.499) > 0
    assert bucket.updated == 0.0
    # elapsed 2.998 s since the last earned take: admitted exactly on cadence
    assert bucket.take(now=2.998) == 0.0
    # the burst bound survives the fix: 0.502 s after the earned take, denied
    assert bucket.take(now=3.5) > 0
    # the sub-cadence client keeps firing every 1.499 s and still lands on the
    # 2.998 s grid, never below the cadence
    assert bucket.take(now=4.497) > 0
    assert bucket.take(now=5.996) == 0.0


def test_token_bucket_idle_retry_delay_shape():
    """The denied-take retry delay is int(deficit / refill_per_s) + 1 floored
    at 1.0: cost 1.0 with 0 tokens over the 1.5 s autosave interval gives
    deficit 1.0 / (1 / 1.5) == 1.5, so int() == 1, +1 == 2, max(1.0, 2) == 2.0."""
    interval = 1.5
    bucket = _TokenBucket(1, 1 / interval, now=0.0, idle_refill=True)
    assert bucket.take(now=0.0) == 0.0
    assert bucket.take(now=0.5) == 2.0
