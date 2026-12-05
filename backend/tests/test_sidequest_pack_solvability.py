"""Regression: the side quest pack and audit fixtures solve back to their
plaintexts (packaging infra, docs/PACKAGING_FLAG_GENERATION.md).

The packaging-time solvability gate (verify_sidequest_pack in
scripts/build_marina_challenge.py) is what proves a freshly packaged event
ships a pack whose answers can actually be recovered. These tests exercise the
gate offline: a disposable pack is built from runtime-generated synthetic
values (never committed, never the live manifests) into a tmp dir, then
re-solved; tampered variants must fail with the offending quest key.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import pathlib
import secrets

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
SCRIPTS = REPO_ROOT / "scripts"


def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_marina_challenge_solvability_test_module", SCRIPTS / "build_marina_challenge.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _load_builder()


def _synthetic_flags() -> list[dict]:
    """Runtime-generated pack inputs; the live packaging manifests are never
    read or written here."""
    return [
        {
            "flag_key": spec["flag_key"],
            "plaintext": f"FLAG{{{secrets.token_hex(16)}}}",
            "points": spec["points"],
            "max_awards": spec["max_awards"],
            "position_label": spec["position_label"],
        }
        for spec in builder.FLAG_SPECS
    ]


def _audit_seed_files(tmp_path: pathlib.Path, flags: list[dict]) -> tuple[pathlib.Path, pathlib.Path]:
    by_key = {flag["flag_key"]: flag["plaintext"] for flag in flags}
    pages = [by_key["SQ-6"][: len(by_key["SQ-6"]) // 2], "dummy", by_key["SQ-6"][len(by_key["SQ-6"]) // 2 :]]
    digest = builder._split_text(by_key["SQ-7"], 3)
    schedule = builder._split_text(by_key["SQ-8"], 2)
    audit_js = tmp_path / "audit.js"
    audit_py = tmp_path / "audit.py"
    audit_js.write_text(builder._audit_seed_js_content(pages, digest, schedule), encoding="utf-8")
    audit_py.write_text(builder._audit_seed_py_content(pages, digest, schedule), encoding="utf-8")
    return audit_js, audit_py


def test_pack_builds_and_solves_round_trip(tmp_path):
    flags = _synthetic_flags()
    pack_dir = tmp_path / "sidequest-pack"
    builder.build_sidequests(flags, pack_dir=pack_dir)
    audit_js, audit_py = _audit_seed_files(tmp_path, flags)

    builder.verify_sidequest_pack(flags, pack_dir=pack_dir, audit_js=audit_js, audit_py=audit_py)

    # Every promised artifact is present, including the pack README the
    # participants rely on for the per-quest tool notes.
    for name in (
        "README.md",
        "field-notes.txt",
        "gateway.log",
        "ghost.bundle",
        "notice.txt",
        "campus.png",
        "decode_lsb.py",
    ):
        assert (pack_dir / name).exists(), name


def test_tampered_pack_fragment_fails_with_the_quest_key(tmp_path):
    flags = _synthetic_flags()
    pack_dir = tmp_path / "sidequest-pack"
    builder.build_sidequests(flags, pack_dir=pack_dir)
    audit_js, audit_py = _audit_seed_files(tmp_path, flags)

    lines = (pack_dir / "field-notes.txt").read_text(encoding="utf-8").split("\n")
    assert lines[4].startswith("B: ")
    lines[4] = "B: " + base64.b64encode(base64.b64encode(b"not the answer").decode().encode()).decode()
    (pack_dir / "field-notes.txt").write_text("\n".join(lines), encoding="utf-8")

    with pytest.raises(builder.PackVerificationError, match="SQ-1"):
        builder.verify_sidequest_pack(flags, pack_dir=pack_dir, audit_js=audit_js, audit_py=audit_py)


def test_audit_fixture_drift_between_trees_is_caught(tmp_path):
    flags = _synthetic_flags()
    audit_js, audit_py = _audit_seed_files(tmp_path, flags)
    builder._solve_sq6_to_8(flags, audit_js, audit_py)

    # Rewrite the Option A fixture with one corrupted pages fragment: each
    # file alone still decodes, so only the tree-vs-tree comparison catches it.
    by_key = {flag["flag_key"]: flag["plaintext"] for flag in flags}
    pages = [by_key["SQ-6"][: len(by_key["SQ-6"]) // 2], "dummy", by_key["SQ-6"][len(by_key["SQ-6"]) // 2 :]]
    pages[0] = pages[0][:-1] + ("A" if pages[0][-1] != "A" else "B")
    drifted_js = tmp_path / "audit_drift.js"
    drifted_js.write_text(
        builder._audit_seed_js_content(
            pages, builder._split_text(by_key["SQ-7"], 3), builder._split_text(by_key["SQ-8"], 2)
        ),
        encoding="utf-8",
    )

    with pytest.raises(builder.PackVerificationError, match="different fragments"):
        builder._solve_sq6_to_8(flags, drifted_js, audit_py)


def test_verify_code_matches_plaintext_manifest(tmp_path, capsys):
    flags = _synthetic_flags()
    plaintext = tmp_path / "sidequest-plaintext.json"
    plaintext.write_text(json.dumps({"version": 1, "note": "test custody", "flags": flags}), encoding="utf-8")
    missing = tmp_path / "absent-flag-1.json"
    no_hash = tmp_path / "none.json"

    code = flags[3]["plaintext"]
    assert (
        builder.verify_flag_code(code, plaintext_manifest=plaintext, flag1_manifest=missing, hash_manifest=no_hash) == 0
    )
    assert "MATCH SQ-4" in capsys.readouterr().out

    assert (
        builder.verify_flag_code(
            "FLAG{0000}", plaintext_manifest=plaintext, flag1_manifest=missing, hash_manifest=no_hash
        )
        == 1
    )
    assert "NO MATCH" in capsys.readouterr().out


def test_verify_code_hash_manifest_path_and_secret_mismatch(tmp_path, capsys, monkeypatch):
    flags = _synthetic_flags()
    test_secret = f"test-secret-{secrets.token_hex(8)}"
    monkeypatch.setenv("JWT_SECRET", test_secret)
    hash_manifest = tmp_path / "sidequest-flags.json"
    hash_manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "secret_fingerprint": builder.hashlib.sha256(test_secret.encode()).hexdigest()[:16],
                "flags": [
                    {
                        "flag_key": f["flag_key"],
                        "code_hash": builder.flag_code_hash(f["plaintext"]),
                        "points": f["points"],
                    }
                    for f in flags
                ],
            }
        ),
        encoding="utf-8",
    )
    absent = tmp_path / "absent.json"

    code = flags[6]["plaintext"]
    assert (
        builder.verify_flag_code(code, plaintext_manifest=absent, flag1_manifest=absent, hash_manifest=hash_manifest)
        == 0
    )
    assert "MATCH SQ-7" in capsys.readouterr().out

    monkeypatch.setenv("JWT_SECRET", f"other-secret-{secrets.token_hex(8)}")
    assert (
        builder.verify_flag_code(code, plaintext_manifest=absent, flag1_manifest=absent, hash_manifest=hash_manifest)
        == 1
    )
    out = capsys.readouterr().out
    assert "NO MATCH" in out and "different JWT_SECRET" in out


def test_pack_verification_matches_the_real_pack_when_material_exists():
    """Where packaging actually ran (organizer machine, not --flags-only CI),
    the built pack and the synced audit fixtures must solve to the custody
    plaintexts. CI only bootstraps the manifests, so it skips."""
    plaintext_manifest = REPO_ROOT / "organizer" / "sidequest-plaintext.json"
    pack = REPO_ROOT / "organizer" / "sidequest-pack"
    if not plaintext_manifest.exists() or not (pack / "field-notes.txt").exists():
        pytest.skip("packaging-time pack material not generated in this environment")
    flags = json.loads(plaintext_manifest.read_text(encoding="utf-8"))["flags"]
    builder.verify_sidequest_pack(flags)


def test_flag1_manifest_shape_is_pinned():
    """FLAG-1 custody metadata: the answer key documents 30 points and the
    admin-corner surface; the spec block must not drift from that."""
    assert builder.FLAG1_SPEC["points"] == 30
    assert "admin overview API" in builder.FLAG1_SPEC["position_label"]
    assert len(builder.FLAG_SPECS) == 8
    assert [spec["flag_key"] for spec in builder.FLAG_SPECS] == [f"SQ-{n}" for n in range(1, 9)]
    nominal = sum(spec["points"] for spec in builder.FLAG_SPECS)
    assert nominal == 270  # spec 6.3: 8 quests, 270 nominal bonus points
