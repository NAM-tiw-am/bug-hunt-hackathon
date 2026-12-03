"""Regression: the test bootstrap reconciles a stale or missing hash manifest.

AUD-041: ``organizer/sidequest-flags.json`` is untracked packaging output. The
bootstrap in ``backend/tests/conftest.py`` must regenerate it when it is missing
or out of sync with the plaintexts (for example a leftover generated under a
different ``JWT_SECRET``); otherwise
``test_sidequest_manifests_and_participant_trees_are_consistent`` fails on that
leftover artifact instead of a real inconsistency.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
CONFTEST_PATH = REPO_ROOT / "backend" / "tests" / "conftest.py"


def _load_bootstrap():
    """Load conftest.py as a module so its bootstrap helpers are callable."""
    spec = importlib.util.spec_from_file_location("_flag_bootstrap_conftest", CONFTEST_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bootstrap_heals_stale_hash_manifest():
    bootstrap = _load_bootstrap()
    manifest_path = REPO_ROOT / "organizer" / "sidequest-flags.json"
    plaintext_path = REPO_ROOT / "organizer" / "sidequest-plaintext.json"
    if not manifest_path.exists() or not plaintext_path.exists():
        pytest.skip("flag material not generated in this environment")

    original = manifest_path.read_text(encoding="utf-8")
    try:
        stale = json.loads(original)
        stale["flags"][0]["code_hash"] = "0" * 64
        manifest_path.write_text(json.dumps(stale), encoding="utf-8")
        assert not bootstrap._flag_manifest_in_sync(plaintext_path, manifest_path)

        bootstrap._ensure_packaging_flag_manifests()

        assert bootstrap._flag_manifest_in_sync(plaintext_path, manifest_path)
    finally:
        manifest_path.write_text(original, encoding="utf-8")
