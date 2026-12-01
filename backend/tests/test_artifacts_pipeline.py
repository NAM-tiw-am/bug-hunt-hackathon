"""Artifact pipeline tests (v3.6 spec §8): canonical-map rejection matrix,
manifest + content-addressed store, git plumbing, materialization idempotency
(crash-safe), tamper rejection before judging, and the frozen transition.
"""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest
from app import artifacts
from app.config import settings
from app.db import app_session
from app.workspace import encode_document, reset_admission_state
from fastapi.testclient import TestClient
from flow_helpers import TEAM1, advance_team, flow_client, go_live, open_level_window
from sqlalchemy import text


@pytest.fixture(autouse=True)
def _exec_enabled(monkeypatch):
    """The materialization scan is gated on the execution flag (§15.3)."""
    monkeypatch.setattr(settings, "execution_enabled", True)
    yield


def _fenced_submission(client: TestClient, team: list[str] = TEAM1) -> dict:
    """A Level 3 workspace with one acknowledged revision, fenced into a
    ``materializing`` submission shell (the Component-1 contract). ``team``
    selects the participants so a test can hold more than one submission
    (repo-lock choices are final per team, spec 7.1)."""
    reset_admission_state()
    go_live(client)
    advance_team(client, team, upto_level=2)
    open_level_window(3)
    pc = flow_client(client, team[0])
    # the change id is unique per team (client_change_id uniqueness is not
    # workspace-scoped), derived deterministically from the team's lead email
    change_id = "00000000-0000-7000-8000-" + hashlib.sha256(team[0].encode("utf-8")).hexdigest()[:12]
    enter = pc.post("/v1/workspaces/lease", json={"level_no": 3})
    assert enter.status_code == 200, enter.text
    data = enter.json()
    doc = pc.get(f"/v1/workspaces/{data['workspace_id']}/document").json()
    merged = {path: entry["content"] for path, entry in doc["files"].items()}
    merged["src/buggy.py"] = (merged.get("src/buggy.py", "") or "") + "\n# fenced work\n"
    file_map = {p: {"content": c, "mode": "100644"} for p, c in merged.items()}
    body, digest, _ = encode_document(file_map)
    r = pc.patch(
        f"/v1/workspaces/{data['workspace_id']}/changes",
        json={
            "client_change_id": change_id,
            "base_revision": 0,
            "change_bytes": body,
            "change_hash": digest,
            "recovery": len(body.encode("utf-8")) > settings.workspace_normal_admission_bytes,
        },
        headers={"X-Workspace-Lease": data["lease_token"]},
    )
    assert r.status_code == 200, r.text
    sub = pc.post(
        f"/v1/workspaces/{data['workspace_id']}/submit",
        json={"confirm": True},
        headers={"Idempotency-Key": "artifacts-materialize-key-0001"},  # gitleaks:allow (test fixture)
    )
    assert sub.status_code == 202, sub.text
    receipt = sub.json()
    assert receipt["status"] == "materializing"
    return {
        "submission_id": receipt["submission_id"],
        "workspace_id": data["workspace_id"],
        "pc": pc,
        "receipt": receipt,
    }


# --- §8 canonical-map rejection matrix (no DB needed) -----------------------------


@pytest.mark.parametrize(
    ("file_map", "reason"),
    [
        ({"/abs/path.py": {"content": "x"}}, "absolute path"),
        ({"a/../secret.py": {"content": "x"}}, "dotdot"),
        ({"..": {"content": "x"}}, "dotdot"),
        ({"a\\b.py": {"content": "x"}}, "backslash"),
        ({"na\x00l.py": {"content": "x"}}, "nul"),
        # NOTE: an exact duplicate key cannot exist in a Python dict input (the
        # later value silently wins); the case-collision case below covers the
        # same seen_lower guard for normalized-name duplicates.
        ({"Case.py": {"content": "x"}, "case.py": {"content": "y"}}, "case-collision"),
        ({"NUL.py": {"content": "x"}}, "windows device"),
        ({"COM1.txt": {"content": "x"}}, "windows device"),
        ({"LPT9.cfg": {"content": "x"}}, "windows device"),
        ({"aux.md": {"content": "x"}}, "windows device"),
        ({".git/config": {"content": "x"}}, "reserved .git"),
        ({"src/.git/hooks/x": {"content": "x"}}, "reserved .git"),
        ({"link.py": {"content": None}}, "non-regular file (no text content)"),
        ({"prog.py": {"content": "x", "mode": "40755"}}, "unapproved mode"),
        ({"prog.py": {"content": "x", "mode": "100664"}}, "unapproved mode"),
    ],
)
def test_canonical_map_rejection_matrix(file_map, reason):
    """§8: absolute paths, '..', backslashes, NULs, duplicate/case-colliding
    names, Windows device names, reserved .git paths, non-regular files and
    unapproved modes are rejected before any artifact byte is written."""
    with pytest.raises(Exception) as exc:
        artifacts.validate_canonical_file_map(file_map)
    assert exc.value.code in ("PATH_INVALID", "ARTIFACT_INVALID", "VALIDATION_ERROR"), reason


def test_canonical_map_accepts_approved_modes():
    out = artifacts.validate_canonical_file_map(
        {"src/a.py": {"content": "a", "mode": "100755"}, "b.md": {"content": "b"}}
    )
    assert set(out) == {"src/a.py", "b.md"}
    assert out["src/a.py"]["mode"] == "100755"


# --- end-to-end materialization ----------------------------------------------------


def test_materialization_freezes_manifest_tree_and_store(client):
    ctx = _fenced_submission(client)
    with app_session() as s:
        result = artifacts.materialize_submission(s, ctx["submission_id"])
    assert result["outcome"] == "frozen", result
    with app_session() as s:
        sub = (
            s.execute(
                text(
                    "SELECT materialization_state, artifact_sha256, artifact_tree_sha, artifact_git_commit, frozen_at "
                    "FROM app.submissions WHERE id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        assert sub["materialization_state"] == "frozen" and sub["frozen_at"] is not None
        manifest_row = (
            s.execute(
                text(
                    "SELECT manifest, file_count, total_bytes, canonical_tree_sha, artifact_sha256, artifact_byte_length, git_commit_pending FROM app.artifact_manifests WHERE submission_id = CAST(:s AS uuid)"
                ),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        files = manifest_row["manifest"]["files"]
        assert len(files) == int(manifest_row["file_count"]) >= 1
        # §8 manifest fields: normalized path, mode, byte length, per-file sha256
        entry = next(f for f in files if f["path"] == "src/buggy.py")
        assert entry["mode"] == "100644" and entry["byte_length"] > 0 and len(entry["sha256"]) == 64
        # sorted canonical order
        assert [f["path"] for f in files] == sorted(f["path"] for f in files)
        # content-addressed store row exists under the compressed digest
        blob = s.execute(
            text("SELECT byte_length FROM app.artifact_objects WHERE sha256 = :k"),
            {"k": manifest_row["artifact_sha256"]},
        ).first()
        assert blob is not None and int(blob[0]) == int(manifest_row["artifact_byte_length"]) > 0
        # append-only attempt audit recorded the frozen outcome
        attempts = s.execute(
            text("SELECT attempt, outcome FROM app.artifact_materializations WHERE submission_id = CAST(:s AS uuid)"),
            {"s": ctx["submission_id"]},
        ).all()
        assert ("1", "frozen") in {(str(a[0]), a[1]) for a in attempts}
        # git derivation (git binary present in this environment)
        if shutil.which("git"):
            assert manifest_row["git_commit_pending"] is False
            assert len(sub["artifact_git_commit"] or "") == 40
        else:
            assert manifest_row["git_commit_pending"] is True


def test_materialization_idempotent_and_crash_convergent(client):
    """§8 idempotency: a repeat call after the frozen flip is a no-op; a crash
    between the artifact write and the status flip re-derives the SAME digest
    and converges on the same frozen state."""
    ctx = _fenced_submission(client)

    # simulate the crash: write artifacts but never flip the submission
    import json as jsonlib

    from app.security import sha256_hex

    with app_session() as s:
        state = (
            s.execute(
                text("SELECT revision_watermark FROM app.submissions WHERE id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
        from app.workspace import reconstruct_workspace_state

        reconstructed = reconstruct_workspace_state(
            s, ctx["workspace_id"], upto_revision=int(state["revision_watermark"])
        )
        files = artifacts.validate_canonical_file_map(reconstructed["files"])
        manifest = artifacts.build_manifest(files)
        bundle = artifacts.artifact_bundle_bytes(files, manifest)
        digest, length = artifacts.store_artifact_object(s, bundle)
        s.execute(
            text(
                "INSERT INTO app.artifact_manifests (submission_id, manifest, file_count, total_bytes, canonical_tree_sha, "
                "artifact_sha256, artifact_byte_length, artifact_ref, lock_hash) "
                "VALUES (CAST(:s AS uuid), CAST(:m AS jsonb), :fc, :tb, :ct, :ad, :al, :ar, :lh)"
            ),
            {
                "s": ctx["submission_id"],
                "m": jsonlib.dumps(manifest),
                "fc": len(manifest["files"]),
                "tb": manifest["total_bytes"],
                "ct": artifacts.canonical_tree_hash(manifest),
                "ad": digest,
                "al": length,
                "ar": f"artifact:{digest}",
                "lh": reconstructed["state_hash"],
            },
        )
        assert sha256_hex(bundle) == digest

    # the worker re-runs on the next scan: same content-addressed digest
    with app_session() as s:
        outcome = artifacts.materialize_submission(s, ctx["submission_id"])
    assert outcome["outcome"] == "frozen"
    assert outcome["artifact_sha256"] == digest
    assert outcome["canonical_tree_sha"] == artifacts.canonical_tree_hash(manifest)

    # a third call after the frozen flip is a no-op
    with app_session() as s:
        repeat = artifacts.materialize_submission(s, ctx["submission_id"])
    assert repeat["outcome"] == "skipped" and repeat["reason"] == "already_frozen"


def test_tampered_artifact_bytes_fail_verification_before_judging(client):
    """§8 verify-before-finalize / §9 step 3: tampered store bytes must fail
    verification; judging never sees a corrupt artifact."""
    ctx = _fenced_submission(client)
    with app_session() as s:
        result = artifacts.materialize_submission(s, ctx["submission_id"])
    assert result["outcome"] == "frozen"
    digest = result["artifact_sha256"]

    # tamper directly in the artifact store (attacker model: a mutated row)
    with app_session() as s:
        row = s.execute(text("SELECT content FROM app.artifact_objects WHERE sha256 = :k"), {"k": digest}).first()
        tampered = bytearray(row[0])
        tampered[-10:] = b"TAMPERED!!"
        s.execute(
            text("UPDATE app.artifact_objects SET content = :c WHERE sha256 = :k"),
            {"c": bytes(tampered), "k": digest},
        )
    with app_session() as s:
        with pytest.raises(Exception) as exc:
            artifacts.verify_artifact_bundle(s, ctx["submission_id"])
    assert exc.value.code == "ARTIFACT_INVALID"
    with app_session() as s:
        sub = (
            s.execute(
                text("SELECT materialization_state, artifact_sha256 FROM app.submissions WHERE id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            )
            .mappings()
            .first()
        )
    # the submission identity/digest is untouched: the tampered bytes cannot
    # silently re-freeze or reach a judging container
    assert sub["materialization_state"] == "frozen" and str(sub["artifact_sha256"]) == digest


def test_canonical_map_rejects_manifest_drift(client):
    """§9: a manifest that does not match the stored bytes fails verification."""
    ctx = _fenced_submission(client)
    with app_session() as s:
        artifacts.materialize_submission(s, ctx["submission_id"])
        s.execute(
            text(
                "UPDATE app.artifact_manifests SET manifest = CAST(:m AS jsonb) WHERE submission_id = CAST(:s AS uuid)"
            ),
            {
                "m": json.dumps({"files": [{"path": "x.py", "mode": "100644", "byte_length": 1, "sha256": "0" * 64}]}),
                "s": ctx["submission_id"],
            },
        )
    with app_session() as s:
        with pytest.raises(Exception) as exc:
            artifacts.verify_artifact_bundle(s, ctx["submission_id"])
    assert exc.value.code == "ARTIFACT_INVALID"


def test_scan_gated_by_flag_and_enqueues_two_pass_jobs(client, monkeypatch):
    """The worker scan freezes materializing submissions and (§9) enqueues the
    two deterministic pass jobs; dormant while the flag ceiling is off."""
    ctx = _fenced_submission(client)
    with app_session() as s:
        s.execute(
            text("UPDATE app.submissions SET materialization_state = 'materializing' WHERE id = CAST(:s AS uuid)"),
            {"s": ctx["submission_id"]},
        )
    # Finding 4: the scan is VPS-core work gated by flag_submissions_enabled
    # (no execution dependency, §12.4); ONLY the official-judging enqueue
    # stays behind flag_execution_enabled.
    import app.feature_flags as feature_flags

    monkeypatch.setattr(feature_flags, "is_enabled", lambda name: name == "flag_submissions_enabled")
    assert artifacts.scan_materializations() == 1
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT materialization_state FROM app.submissions WHERE id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            ).scalar_one()
            == "frozen"
        )
        assert (
            int(
                s.execute(
                    text("SELECT count(*) FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid)"),
                    {"s": ctx["submission_id"]},
                ).scalar_one()
            )
            == 0
        )
    # execution gate ON: re-deriving the artifact enqueues both pass jobs
    monkeypatch.setattr(feature_flags, "is_enabled", lambda name: True)
    with app_session() as s:
        s.execute(
            text("UPDATE app.submissions SET materialization_state = 'materializing' WHERE id = CAST(:s AS uuid)"),
            {"s": ctx["submission_id"]},
        )
    frozen = artifacts.scan_materializations()
    assert frozen == 1
    with app_session() as s:
        jobs = s.execute(
            text(
                "SELECT pass_label, priority_class, task_type FROM app.execution_jobs "
                "WHERE submission_id = CAST(:s AS uuid) ORDER BY pass_label"
            ),
            {"s": ctx["submission_id"]},
        ).all()
        assert {j[0] for j in jobs} == {"pass_a", "pass_b"}
        assert all(j[1] == "P1_OFFICIAL_DETERMINISTIC" and j[2] == "official_deterministic" for j in jobs)
    # idempotent: a second scan creates no duplicate pass jobs
    assert artifacts.scan_materializations() == 0
    with app_session() as s:
        assert (
            int(
                s.execute(
                    text("SELECT count(*) FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid)"),
                    {"s": ctx["submission_id"]},
                ).scalar_one()
            )
            == 2
        )


def test_scan_unjudged_artifacts_backfills_after_flag_flip(client, monkeypatch):
    """Finding (backfill scan): a submission frozen while flag_execution_enabled
    was OFF gets its two-pass judging enqueued by scan_unjudged_artifacts once
    the flag flips on."""
    monkeypatch.setattr(settings, "execution_enabled", False)  # freeze while the flag is OFF
    ctx = _fenced_submission(client)
    with app_session() as s:
        result = artifacts.materialize_submission(s, ctx["submission_id"])
    assert result["outcome"] == "frozen", result
    with app_session() as s:
        assert (
            s.execute(
                text("SELECT count(*) FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            ).scalar_one()
            == 0
        )
        # flag off -> the scan is dormant
        assert artifacts.scan_unjudged_artifacts() == 0
    monkeypatch.setattr(settings, "execution_enabled", True)
    assert artifacts.scan_unjudged_artifacts() == 1
    with app_session() as s:
        jobs = s.execute(
            text("SELECT count(*) FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid)"),
            {"s": ctx["submission_id"]},
        ).scalar_one()
        labels = {
            str(r[0])
            for r in s.execute(
                text("SELECT pass_label FROM app.execution_jobs WHERE submission_id = CAST(:s AS uuid)"),
                {"s": ctx["submission_id"]},
            ).all()
        }
    assert int(jobs) == 2 and labels == {"pass_a", "pass_b"}
    # idempotent: a second scan enqueues nothing
    assert artifacts.scan_unjudged_artifacts() == 0
