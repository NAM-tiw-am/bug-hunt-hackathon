"""Workspace service tests (v3.6 spec §6): durable writes, exactly-once
idempotency, conflicts, leases, revocation, quotas, notifications, Level 4
continuity and compaction safety.

Every behavior asserted here comes from the spec text of §6.1-§6.6 and §7.4.
"""

from __future__ import annotations

import json
import uuid

from app.config import settings
from app.security import sha256_hex
from app.workspace import encode_document, reset_admission_state
from conftest import STAFF_PW
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, TEAM2, advance_team, db_exec, enter_workspace, flow_client, go_live, open_level_window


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


def _send_change(pc: TestClient, data: dict, files: dict[str, str], *, base_revision: int | None = None,
                 client_change_id: str | None = None, recovery: bool = False, force_normal: bool = False,
                 change_hash: str | None = None):
    body = _client_doc(pc, data["workspace_id"], files)
    payload = {
        "client_change_id": client_change_id or str(uuid.uuid4()),
        "base_revision": data["revision"] if base_revision is None else base_revision,
        "change_bytes": body,
        "change_hash": change_hash or sha256_hex(body),
        # a full document above the 32 KiB normal window is admitted through
        # the separate recovery window (spec 6.6), as a real client would
        "recovery": False if force_normal else (recovery or len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes),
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
    r2 = _send_change(pc, {"revision": 1, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
                      {"docs/notes.md": "first edit"}, client_change_id=cid)
    assert r2.status_code == 200, r2.text
    assert r2.json()["revision"] == 1 and r2.json()["replay"] is True
    assert r2.json()["client_change_id"] == receipt["client_change_id"]

    # same key with a DIFFERENT document: stable IDEMPOTENCY_CONFLICT, appends nothing
    r3 = _send_change(pc, {"revision": 1, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
                      {"docs/notes.md": "different content"}, client_change_id=cid)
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
    org = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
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
    r2 = _send_change(pc, {"revision": 0, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
                      {"docs/big.md": big}, recovery=True)
    assert r2.status_code == 200, r2.text
    # path safety: traversal and reserved .git paths are rejected pre-append
    for bad in ("../escape.md", "/abs.md", ".git/config", "a\\b.md"):
        body, digest = _make_doc({bad: "nope"})
        rr = pc.patch(
            f"/v1/workspaces/{data['workspace_id']}/changes",
            json={"client_change_id": str(uuid.uuid4()), "base_revision": 1, "change_bytes": body, "change_hash": digest},
            headers={"X-Workspace-Lease": data["lease_token"]},
        )
        assert rr.status_code == 400 and rr.json()["error"]["code"] == "PATH_INVALID", (bad, rr.text)
    # file-count cap (200)
    many = {f"f{i:03}.txt": "x" for i in range(201)}
    body, digest = _make_doc(many)
    rr = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={"client_change_id": str(uuid.uuid4()), "base_revision": 1, "change_bytes": body, "change_hash": digest, "recovery": True},
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert rr.status_code == 429 and rr.json()["error"]["code"] == "WORKSPACE_QUOTA_EXCEEDED", rr.text
    from app.db import app_session
    from sqlalchemy import text

    with app_session() as s:
        assert s.execute(
            text("SELECT revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": data["workspace_id"]},
        ).scalar_one() == 1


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
        row = s.execute(
            text("SELECT revision_watermark FROM app.submissions WHERE id = CAST(:sid AS uuid)"),
            {"sid": shell["submission_id"]},
        ).mappings().first()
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
        row = s.execute(
            text("SELECT base_commit, base_tree_hash, snapshot_revision, revision FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": l4_data["workspace_id"]},
        ).mappings().first()
        assert row["base_commit"].startswith("deadbeef") or row["base_commit"].startswith("l3:")
        assert row["base_tree_hash"] == state["state_hash"]
        assert int(row["snapshot_revision"]) == 0 and int(row["revision"]) == 0
        # the initialized L4 revision-0 manifest equals the L3 frozen tree
        snap = s.execute(
            text("SELECT state_bytes FROM app.workspace_snapshots WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision = 0"),
            {"w": l4_data["workspace_id"]},
        ).scalar_one()
        assert json.loads(snap)["files"]["docs/l3-edit.md"]["content"] == "final tree"
    # snapshots are immutable at the database level: a tampering UPDATE is
    # rejected outright (migration 0015 trigger)
    from app.workspace import verify_base_manifest

    with app_session() as s:
        try:
            s.execute(
                text("UPDATE app.workspace_snapshots SET state_hash = :h WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision = 0"),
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
        ws_row = s.execute(
            text("SELECT workspace_id, base_tree_hash FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)"),
            {"w": l4_data["workspace_id"]},
        ).mappings().first()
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
    assert _send_change(pc, {"revision": 1, "workspace_id": data["workspace_id"], "lease_token": data["lease_token"]},
                        {"docs/c.md": "two"}).status_code == 200

    org = client.post("/v1/auth/login", json={"email": "organizer@example.com", "password": STAFF_PW}).json()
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
    # the flip to take effect (fail-closed ceiling, same contract as REM-036)
    from app import feature_flags

    settings.workspace_compaction_enabled = True
    feature_flags.set_flag("flag_workspace_compaction_enabled", True, "test: post-event compaction", uuid.uuid4().__str__())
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
            text("SELECT state_hash FROM app.workspace_snapshots WHERE workspace_id = CAST(:w AS uuid) AND snapshot_revision = 2"),
            {"w": data["workspace_id"]},
        ).scalar_one()
        assert snap == state["state_hash"]
        # the invariant under test: a DELETE above the snapshot boundary is
        # rejected by the database even to a raw role
        s.execute(text("INSERT INTO app.workspace_revisions (workspace_id, revision, client_change_id, base_revision, actor_id, change_bytes, change_hash, byte_length) "
                       "VALUES (CAST(:w AS uuid), 3, CAST(:c AS uuid), 2, (SELECT user_id FROM app.team_members WHERE team_id = (SELECT team_id FROM app.workspace_state WHERE workspace_id = CAST(:w AS uuid)) LIMIT 1), :cb, :ch, 2)"),
                  {"w": data["workspace_id"], "c": str(uuid.uuid4()), "cb": "{}", "ch": sha256_hex("{}")})
        s.execute(text("UPDATE app.workspace_state SET revision = 3 WHERE workspace_id = CAST(:w AS uuid)"), {"w": data["workspace_id"]})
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
    feature_flags.invalidate_cache()
    settings.workspace_compaction_enabled = False


def test_idempotency_key_reuse_across_workspaces_is_conflict(client):
    """Finding 17: client_change_id is globally unique (0017 PK); a key replayed
    against (or planted from) another workspace must NOT replay the foreign
    receipt — stable IDEMPOTENCY_CONFLICT and no append on this workspace."""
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
    append path — the 11th rapid autosave from one client must wait for the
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
