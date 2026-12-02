"""Flag hygiene tests (AUD-041): event flag plaintexts must never be committed.

The side quest plaintexts and FLAG-1 are generated at packaging time into
untracked organizer-only manifests. These tests pin that contract:

- the generated manifests and the side quest pack stay untracked and no
  committed blob contains a live plaintext (verbatim or as a base64 fragment),
- the packaging generator produces well-formed high-entropy values without
  ever printing them,
- the fragment detector that backs scripts/flag_hygiene_lint.py catches both
  full-value encodings and split fragments while ignoring benign content.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts"


def load_script(name: str, mod_name: str):
    if mod_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(mod_name, SCRIPTS / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    return sys.modules[mod_name]


hygiene = load_script("flag_hygiene_lint", "flag_hygiene_lint_test_module")
builder = load_script("build_marina_challenge", "build_marina_challenge_test_module")


def test_generated_flag_material_is_not_tracked():
    tracked = set(hygiene.tracked_paths())
    for banned in hygiene.BANNED_TRACKED_PATHS:
        assert banned not in tracked, f"{banned} must stay untracked (generated answer material)"
    for prefix in hygiene.BANNED_TRACKED_PREFIXES:
        offenders = [path for path in tracked if path.startswith(prefix)]
        assert not offenders, f"generated pack files must stay untracked: {offenders[:3]}"


def test_no_committed_flag_plaintext_or_encoded_fragment():
    # With local manifests present this scans every committed blob against the
    # live values; without them (fresh clone before packaging) the tracked-file
    # exclusions above still hold. Either way a committed plaintext fails.
    findings = hygiene.collect_findings()
    assert findings == []


def test_lint_finds_tracked_generated_material(monkeypatch):
    # Negative test for the wiring itself: a tracked manifest or pack file
    # must produce a finding, so removing the tracking check cannot pass CI.
    monkeypatch.setattr(
        hygiene,
        "tracked_paths",
        lambda: ["backend/app/main.py", "organizer/sidequest-plaintext.json", "organizer/sidequest-pack/campus.png"],
    )
    findings = hygiene.collect_findings()
    assert any("organizer/sidequest-plaintext.json is tracked" in finding for finding in findings)
    assert any("organizer/sidequest-pack/campus.png is tracked" in finding for finding in findings)
    assert not any("backend/app/main.py" in finding for finding in findings)


def test_lint_finds_committed_plaintext_and_fragments(monkeypatch):
    # Negative test for the blob scan: a committed blob carrying a live
    # plaintext, verbatim or as a base64 fragment, must produce a finding.
    plaintext = "FLAG{00112233445566778899aabbccddeeff}"
    monkeypatch.setattr(hygiene, "load_flag_plaintexts", lambda: [plaintext])
    monkeypatch.setattr(hygiene, "tracked_paths", lambda: ["docs/notes.md"])
    monkeypatch.setattr(
        hygiene,
        "_head_blobs",
        lambda _paths: [
            ("docs/notes.md", f"the answer is {plaintext}".encode()),
            ("docs/other.md", base64.b64encode(plaintext[:12].encode())),
        ],
    )
    findings = hygiene.collect_findings()
    assert any("docs/notes.md" in finding and "live flag plaintext" in finding for finding in findings)
    assert any("docs/other.md" in finding and "base64 fragment" in finding for finding in findings)


def test_fragment_detector_flags_full_value_and_fragments():
    plaintext = "FLAG{0123456789abcdef0123456789abcdef}"
    encoded_full = base64.b64encode(plaintext.encode()).decode()
    encoded_first_half = base64.b64encode(plaintext[:16].encode()).decode()
    encoded_tail = base64.b64encode(plaintext[-8:].encode()).decode()

    assert hygiene.decoded_fragment_hits(f"seed token {encoded_full}", [plaintext]) == [encoded_full]
    assert set(hygiene.decoded_fragment_hits(f"{encoded_first_half} {encoded_tail}", [plaintext])) == {
        encoded_first_half,
        encoded_tail,
    }


def test_fragment_detector_ignores_benign_content():
    plaintext = "FLAG{00112233445566778899aabbccddeeff}"
    benign = (
        "participant submissions and ground truth isolation 2026-12-06\n"
        + base64.b64encode(b"dummy").decode()
        + "\n"
        + base64.b64encode(b"the library closes at nine tonight").decode()
        + "\n"
        + "not base64 at all, just words and idempotency_key headers\n"
        + base64.b64encode(b"FLAG{synthetic_fixture_value}").decode()
    )
    assert hygiene.decoded_fragment_hits(benign, [plaintext]) == []


def test_invalid_base64_tokens_are_skipped():
    plaintext = "FLAG{00112233445566778899aabbccddeeff}"
    # "!!!!" characters never match the token regex; a token with an invalid
    # middle character must be skipped, not crash the scan.
    text = "v@l!d?skipped ZHVtYm8= " + base64.b64encode(plaintext[:12].encode()).decode()
    assert hygiene.decoded_fragment_hits(text, [plaintext]) == [base64.b64encode(plaintext[:12].encode()).decode()]


def _patch_manifest_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(builder, "PLAINTEXT_MANIFEST", tmp_path / "sidequest-plaintext.json")
    monkeypatch.setattr(builder, "FLAG1_MANIFEST", tmp_path / "flag-1-plaintext.json")


def test_generation_produces_flag_shaped_values_without_printing_them(monkeypatch, tmp_path, capsys):
    _patch_manifest_paths(monkeypatch, tmp_path)
    flags, flag1 = builder.generate_flag_material(regenerate=True)
    captured = capsys.readouterr()

    assert [row["flag_key"] for row in flags] == [f"SQ-{index}" for index in range(1, 9)]
    for row in flags:
        assert re.fullmatch(r"FLAG\{[0-9a-f]{32}\}", row["plaintext"]), "generated flags must be 128-bit hex bodies"
    assert re.fullmatch(r"FLAG\{[0-9a-f]{32}\}", flag1["plaintext"])
    # Values must never reach stdout or logs (organizer-only custody).
    assert "FLAG{" not in captured.out
    assert all(row["plaintext"] not in captured.out for row in flags)
    # The manifests were written and carry the same values.
    written = json.loads((tmp_path / "sidequest-plaintext.json").read_text())
    assert [row["plaintext"] for row in written["flags"]] == [row["plaintext"] for row in flags]


def test_generation_is_idempotent_without_regenerate(monkeypatch, tmp_path):
    _patch_manifest_paths(monkeypatch, tmp_path)
    first_flags, first_flag1 = builder.generate_flag_material(regenerate=True)
    second_flags, second_flag1 = builder.generate_flag_material(regenerate=False)
    assert [row["plaintext"] for row in first_flags] == [row["plaintext"] for row in second_flags]
    assert first_flag1["plaintext"] == second_flag1["plaintext"]


def test_generation_refuses_half_present_manifests(monkeypatch, tmp_path):
    _patch_manifest_paths(monkeypatch, tmp_path)
    builder.generate_flag_material(regenerate=True)
    (tmp_path / "flag-1-plaintext.json").unlink()
    with pytest.raises(SystemExit):
        builder.generate_flag_material(regenerate=False)


def test_sidequest_loader_rejects_drifted_manifest_shape(monkeypatch, tmp_path):
    _patch_manifest_paths(monkeypatch, tmp_path)
    builder.generate_flag_material(regenerate=True)
    manifest = json.loads((tmp_path / "sidequest-plaintext.json").read_text())
    manifest["flags"] = manifest["flags"][:4]
    (tmp_path / "sidequest-plaintext.json").write_text(json.dumps(manifest))
    with pytest.raises(SystemExit):
        builder._load_sidequest_plaintexts()
