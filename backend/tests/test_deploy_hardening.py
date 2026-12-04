"""PR #71 review findings 1 and 6: deploy-manifest hardening, pinned statically.

Finding 1 (P1): all three systemd services ran as the SAME ``User=bughunt``
with no ``ProtectProc``, so a compromised participant API process could read
``/proc/<pid>/environ`` of the staff API and steal its credentials, and could
reach the staff API on the same VM's loopback (decision D-003). The fix is
per-service OS identities, a hardened directive baseline on every unit, an
idempotent bootstrap script and an nftables owner-matching ruleset. This file
fails the build when any of that regresses: a shared or renamed service user,
a dropped hardening directive, swapped or shared env files, a missing or
non-executable bootstrap script, or a ruleset that stopped matching the
participant and evaluator identities.

Finding 6 (P3): ``scripts/run_dev.sh`` used a fixed sleep plus bare curls,
which made transient curl failures kill the launcher (set -euo pipefail) and
never checked the evaluator. The launcher must now poll ``/readyz`` on both
APIs with ``curl --fail``, verify the worker actually started, and trap
failures so it cleans up only its own processes.

Also pins the decision D-005 env contract on the units and the bootstrap
templates: the staff unit names ``JWT_SECRET_STAFF`` (never plain
``JWT_SECRET``), the worker names ``VERIFICATION_SECRET`` and no portal
signing root at all, and ``run_dev.sh`` passes ``VERIFICATION_SECRET`` to the
worker process only.

Static by design: plain-text parsing of ``deploy/`` and ``scripts/``, no
database, no app imports. This runs in the CI process-isolation job next to
``test_process_isolation.py``.
"""

from __future__ import annotations

import os
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
SYSTEMD_DIR = REPO / "deploy" / "systemd"
FIREWALL_DIR = REPO / "deploy" / "firewall"
RUN_DEV = REPO / "scripts" / "run_dev.sh"

# Unit map: service user -> unit file. The worker unit keeps its historical
# file name; the user it runs as is what the assertions pin.
UNITS = {
    "bughunt-api": SYSTEMD_DIR / "bughunt-api.service",
    "bughunt-staff": SYSTEMD_DIR / "bughunt-staff-api.service",
    "bughunt-worker": SYSTEMD_DIR / "bughunt-worker.service",
}
SERVICE_USERS = ("bughunt-api", "bughunt-staff", "bughunt-worker")

# REM-002 gating: the split deploy manifests this file pins — per-service OS
# identities and the hardening baseline on all three systemd units, the
# bootstrap script, the nftables ruleset, and the split run_dev.sh launcher —
# land with the backend process split (slice 4). Main's pre-split deploy/
# tree cannot satisfy them, so those tests skip until the split merges into
# main and this branch is updated with it. The pre-split launcher invariant
# that DOES hold on main (every executed curl probe fails on HTTP errors)
# stays active below.
SPLIT_UNITS_PRESENT = (SYSTEMD_DIR / "bughunt-staff-api.service").is_file()
SPLIT_LAUNCHER_PRESENT = "PARTICIPANT_PID=$(launch_bg" in RUN_DEV.read_text(encoding="utf-8")

requires_split_units = pytest.mark.skipif(
    not SPLIT_UNITS_PRESENT,
    reason="requires the REM-002 split deploy manifests (slice 4: the per-service systemd "
    "units incl. bughunt-staff-api.service, setup-service-users.sh and the firewall ruleset); "
    "activates when that slice merges into main and this branch is updated",
)
requires_split_launcher = pytest.mark.skipif(
    not SPLIT_LAUNCHER_PRESENT,
    reason="requires the REM-002 split run_dev.sh launcher (slice 4: participant/worker launch "
    "blocks with PID capture, VERIFICATION_SECRET wiring, trap cleanup and /readyz polling); "
    "activates when that slice merges into main and this branch is updated",
)


def read_unit(user: str) -> str:
    path = UNITS[user]
    assert path.is_file(), f"missing systemd unit: {path}"
    return path.read_text(encoding="utf-8")


def directives(text: str, key: str) -> list[str]:
    """Every value assigned to ``key=`` in a unit file, comments excluded.

    Mirrors systemd's unit-file rule (systemd.syntax(7)): a line is a comment
    when it starts with ``#`` or when ``#`` is preceded by whitespace (a
    trailing comment), so ``UMask=0027  # note`` yields ``0027`` exactly as
    systemd would parse it. ``re.fullmatch`` keeps prefix keys apart (a
    ``ProtectSystem`` lookup never matches some other directive that merely
    starts with the same letters).
    """
    values: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = re.split(r"\s#", line, maxsplit=1)[0].strip()
        match = re.fullmatch(rf"{re.escape(key)}\s*=\s*(.*)", line)
        if match:
            values.append(match.group(1).strip())
    return values


# --- finding 1: per-service OS identities ---------------------------------------


@requires_split_units
def test_units_run_as_three_distinct_service_users() -> None:
    """One OS identity per service; the P1 regression was all three shared."""
    users: dict[str, str] = {}
    for user, path in UNITS.items():
        text = read_unit(user)
        got_user = directives(text, "User")
        got_group = directives(text, "Group")
        assert got_user == [user], f"{path.name}: User= must be exactly {user}, got {got_user}"
        assert got_group == [user], f"{path.name}: Group= must be exactly {user}, got {got_group}"
        users[user] = got_user[0]
    assert sorted(users.values()) == sorted(SERVICE_USERS)
    assert len(set(users.values())) == len(SERVICE_USERS), "service users must be pairwise distinct"


@requires_split_units
def test_units_share_only_the_artifacts_group() -> None:
    """The only shared group is bughunt-data (the shared artifact volume)."""
    for user in UNITS:
        supp = directives(read_unit(user), "SupplementaryGroups")
        assert supp == ["bughunt-data"], f"{UNITS[user].name}: SupplementaryGroups={supp}"


# --- finding 1: hardening directive baseline ------------------------------------


@requires_split_units
def test_all_units_carry_the_hardening_baseline() -> None:
    """The review's directive baseline must be present in all three units."""
    expected = {
        "NoNewPrivileges": "true",
        "PrivateTmp": "true",
        "ProtectSystem": "strict",
        "ProtectHome": "true",
        "ProtectProc": "invisible",
        "LockPersonality": "true",
        "MemoryDenyWriteExecute": "true",
        "SystemCallArchitectures": "native",
        "ProtectKernelTunables": "true",
        "ProtectKernelModules": "true",
        "ProtectKernelLogs": "true",
        "ProtectControlGroups": "true",
        "ProtectClock": "true",
        "RestrictRealtime": "true",
        "RestrictSUIDSGID": "true",
        "RemoveIPC": "true",
        "UMask": "0027",
        "PrivateDevices": "true",
        "DevicePolicy": "closed",
    }
    for user in UNITS:
        text = read_unit(user)
        for key, value in expected.items():
            got = directives(text, key)
            assert got == [value], f"{UNITS[user].name}: expected {key}={value}, got {got}"
        assert directives(text, "SystemCallFilter") == ["@system-service"]
        assert directives(text, "RestrictAddressFamilies") == ["AF_UNIX AF_INET AF_INET6"]
        # Empty assignments clear the sets entirely (no capabilities at all).
        assert directives(text, "CapabilityBoundingSet") == [""]
        assert directives(text, "AmbientCapabilities") == [""]
        assert directives(text, "ReadWritePaths") == ["/opt/bughunt/data"]


@requires_split_units
def test_each_unit_names_a_distinct_environment_file() -> None:
    """No two units may inject the same env file (credential separation)."""
    env_files: dict[str, str] = {}
    for user in UNITS:
        envs = directives(read_unit(user), "EnvironmentFile")
        assert len(envs) == 1, f"{UNITS[user].name}: expected exactly one EnvironmentFile, got {envs}"
        env_files[user] = envs[0]
    assert len(set(env_files.values())) == len(UNITS), f"env files must be distinct: {env_files}"


@requires_split_units
def test_worker_unit_keeps_the_graceful_drain_contract() -> None:
    """SIGTERM + 300 s stop window (REM-070) must survive future edits."""
    text = read_unit("bughunt-worker")
    assert directives(text, "KillSignal") == ["SIGTERM"]
    assert directives(text, "TimeoutStopSec") == ["300"]
    assert directives(read_unit("bughunt-api"), "TimeoutStopSec") == ["60"]
    assert directives(read_unit("bughunt-staff"), "TimeoutStopSec") == ["60"]


# --- decision D-005: unit env contracts -----------------------------------------


@requires_split_units
def test_staff_unit_documents_the_staff_only_secret_contract() -> None:
    """Staff signs with JWT_SECRET_STAFF; plain JWT_SECRET is not staff config."""
    text = read_unit("bughunt-staff")
    assert "JWT_SECRET_STAFF" in text
    assert "VERIFICATION_SECRET" in text
    assert "PARTICIPANT_PORTAL_URL" in text
    assert not re.search(r"JWT_SECRET(?!_STAFF)", text), (
        "bughunt-staff-api.service must not name plain JWT_SECRET anywhere: "
        "the participant-portal token root is deliberately absent from the staff service"
    )


@requires_split_units
def test_worker_unit_documents_the_verification_root_contract() -> None:
    """The worker names VERIFICATION_SECRET and no portal signing root."""
    text = read_unit("bughunt-worker")
    for var in ("DATABASE_URL_APP", "DATABASE_URL_GT", "VERIFICATION_SECRET", "ENVIRONMENT"):
        assert var in text, f"bughunt-worker.service must name {var}"
    assert "JWT_SECRET" not in text, "bughunt-worker.service must not name any portal signing root (D-005)"


@requires_split_units
def test_participant_unit_keeps_the_reduced_env_contract() -> None:
    """The participant env adds VERIFICATION_SECRET + STAFF_PORTAL_URL, nothing staff-side."""
    text = read_unit("bughunt-api")
    for var in ("DATABASE_URL_APP", "JWT_SECRET", "VERIFICATION_SECRET", "STAFF_PORTAL_URL"):
        assert var in text, f"bughunt-api.service must name {var}"
    assert "JWT_SECRET_STAFF" not in text


# --- finding 1: bootstrap script and firewall ruleset ---------------------------


@requires_split_units
def test_setup_service_users_script_exists_and_is_executable() -> None:
    path = SYSTEMD_DIR / "setup-service-users.sh"
    assert path.is_file(), f"missing bootstrap script: {path}"
    assert os.access(path, os.X_OK), "setup-service-users.sh must carry the executable bit in git"
    text = path.read_text(encoding="utf-8")
    for user in SERVICE_USERS:
        assert user in text, f"the bootstrap script must create {user}"
    assert "bughunt-data" in text
    assert "chmod" in text, "the bootstrap script must set the env-file modes explicitly"
    for env_name in ("bughunt.env", "bughunt-staff.env", "bughunt-worker.env"):
        assert env_name in text, f"the bootstrap script must template {env_name}"


@requires_split_units
def test_setup_script_env_templates_match_the_d005_contract() -> None:
    """The root-owned env templates list variable names only, per the new contract."""
    text = (SYSTEMD_DIR / "setup-service-users.sh").read_text(encoding="utf-8")
    participant_anchor = '"${ENV_DIR}/bughunt.env"'
    staff_anchor = '"${ENV_DIR}/bughunt-staff.env"'
    worker_anchor = '"${ENV_DIR}/bughunt-worker.env"'
    for anchor in (participant_anchor, staff_anchor, worker_anchor):
        assert anchor in text, f"the bootstrap script must create {anchor}"
    after_participant = text.split(participant_anchor, 1)[1]
    participant_block = after_participant.split(staff_anchor, 1)[0]
    staff_block = after_participant.split(staff_anchor, 1)[1].split(worker_anchor, 1)[0]
    worker_block = text.split(worker_anchor, 1)[1]
    # Participant: its own token root, the verification root, the staff link.
    for var in ("JWT_SECRET", "VERIFICATION_SECRET", "STAFF_PORTAL_URL"):
        assert var in participant_block, f"participant template must list {var}"
    # Staff: JWT_SECRET_STAFF only; plain JWT_SECRET must stay out of the file.
    assert "JWT_SECRET_STAFF" in staff_block
    assert "VERIFICATION_SECRET" in staff_block
    assert not re.search(r"JWT_SECRET(?!_STAFF)", staff_block), (
        "the staff env template must not list plain JWT_SECRET as staff config"
    )
    # Worker: verification root only, no signing root at all.
    assert "VERIFICATION_SECRET" in worker_block
    assert "JWT_SECRET" not in worker_block


@requires_split_units
def test_firewall_ruleset_closes_the_staff_port_for_service_users() -> None:
    """D-003: the nftables ruleset blocks the participant/evaluator identities on 8101."""
    path = FIREWALL_DIR / "staff-api-isolation.nft"
    assert path.is_file(), f"missing ruleset: {path}"
    text = path.read_text(encoding="utf-8")
    assert "skuid" in text, "the ruleset must match on the sending socket identity"
    for user in ("bughunt-api", "bughunt-worker"):
        assert f'"{user}"' in text, f"the ruleset must match the {user} service user"
    assert "dport 8101" in text
    assert "drop" in text
    # The staff identity itself is not a blocked sender (it is not a rule match).
    assert '"bughunt-staff"' not in text


# --- finding 6: run_dev.sh launcher contract ------------------------------------


def _curl_line_fails_on_http_errors(line: str) -> bool:
    """Accept --fail or its short form -f (standalone or in a cluster like -fsS).

    wait_for_api probes with `curl -fsS` (fail + silent + show-error bundled),
    wait_for_readyz with the spelled-out `curl --fail --silent --show-error`;
    both must satisfy the rule, so the check recognizes the short flag inside
    a bundled cluster instead of only the literal long option.
    """
    # Boundary match (review R-5): --fail-early alone does NOT fail on HTTP
    # errors, so the literal check must not accept it.
    if re.search(r"--fail(?!-)", line):
        return True
    # A short-flag cluster starting with f (-f, -fsS, -fs ...): the token must
    # be a flag (preceded by start-of-line or whitespace), never a path or a
    # URL fragment that merely contains "-f".
    return re.search(r"(?:^|\s)-f[A-Za-z]*\b", line) is not None


def test_run_dev_sh_curl_probes_fail_on_http_errors() -> None:
    """Every EXECUTED curl invocation fails on HTTP errors.

    Active on the pre-split launcher too (main's wait_for_api already probes
    with `curl -fsS`): only EXECUTED curl lines are subject to the --fail
    rule — comments may legitimately mention curl while documenting why the
    flag exists (the wait_for_api header recounts the old `sleep 2; curl ...`
    failure mode), and flagging those made the assertion a false positive.
    """
    assert RUN_DEV.is_file()
    text = RUN_DEV.read_text(encoding="utf-8")
    curl_lines = [
        line for line in text.splitlines() if re.search(r"\bcurl\b", line) and not line.lstrip().startswith("#")
    ]
    assert curl_lines, "run_dev.sh must probe readiness with curl"
    for line in curl_lines:
        assert _curl_line_fails_on_http_errors(line), f"run_dev.sh: curl without --fail (or -f): {line.strip()}"


@requires_split_launcher
def test_run_dev_sh_fails_closed_on_curl_and_traps() -> None:
    """Every curl fails on HTTP errors; a trap cleans up on failure/interrupt."""
    assert RUN_DEV.is_file()
    text = RUN_DEV.read_text(encoding="utf-8")
    # Only EXECUTED curl lines are subject to the --fail rule: comments may
    # legitimately mention curl while documenting why the flag exists (the
    # wait_for_api header recounts the old `sleep 2; curl ...` failure mode),
    # and flagging those made the assertion a false positive.
    curl_lines = [
        line for line in text.splitlines() if re.search(r"\bcurl\b", line) and not line.lstrip().startswith("#")
    ]
    assert curl_lines, "run_dev.sh must probe readiness with curl"
    for line in curl_lines:
        assert _curl_line_fails_on_http_errors(line), f"run_dev.sh: curl without --fail (or -f): {line.strip()}"
    assert re.search(r"^trap ", text, re.MULTILINE), "run_dev.sh must install a trap"
    assert "/readyz" in text, "run_dev.sh must poll readiness (/readyz), not just liveness"


@requires_split_launcher
def test_run_dev_sh_passes_verification_secret_to_the_worker_only() -> None:
    """D-005: the worker launch sets VERIFICATION_SECRET and no signing root."""
    text = RUN_DEV.read_text(encoding="utf-8")
    # Paragraph blocks are separated by blank lines; the worker launch block is
    # the one that assigns WORKER_PID.
    blocks = [b for b in text.split("\n\n") if "WORKER_PID=$(launch_bg" in b]
    assert blocks, "run_dev.sh must launch the evaluator and capture its PID"
    worker_block = blocks[-1]
    assert "evaluator_worker.py" in worker_block
    assert "VERIFICATION_SECRET=" in worker_block, "the worker process must receive VERIFICATION_SECRET (D-005)"
    assert "not-for-production" in worker_block, "the dev default must be marked not-for-production"
    assert "JWT_SECRET" not in worker_block, "the worker process env must not name any signing root (D-005)"
    # The participant launch keeps stripping the GT/admin variables (fail-closed boundary).
    participant_blocks = [b for b in text.split("\n\n") if "PARTICIPANT_PID=$(launch_bg" in b]
    assert participant_blocks, "run_dev.sh must launch the participant API and capture its PID"
    participant_block = participant_blocks[-1]
    for stripped in ("-u DATABASE_URL_GT", "-u DATABASE_URL_ADMIN", "-u GT_ADMIN_PASSWORD"):
        assert stripped in participant_block, f"the participant launch must keep {stripped}"
    # The worker readiness check uses the real startup marker + process liveness.
    assert "kill -0" in text
    assert "worker starting (handlers:" in text
