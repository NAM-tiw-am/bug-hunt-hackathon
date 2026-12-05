"""REM-002 Wave 5 adversarial verification tests (NO database required).

Adversarial/static re-verification of the split from angles the Wave 1-4
suites do not pin: the deploy-time evidence tool itself (scripts/verify_split.py),
the deployment manifests (docker-compose.yml, deploy/systemd/*), the split-stack
e2e journey's 404-by-construction assertions, and the evidence-derived
gt_process_split readiness item.

Design rules (same as tests/test_process_isolation.py):

- Every test here runs WITHOUT PostgreSQL: the verify_split subprocesses get
  PGHOST/PGPORT pointed at the canonical nothing-listens port so the DB
  role-matrix check SKIPs deterministically; the real grant matrix stays
  asserted by tests/test_db_role_grants.py on the CI PostgreSQL shards.
- Compose/systemd assertions are STATIC manifest checks (yaml.safe_load /
  unit-file parsing). The live network test (participant service cannot
  resolve/connect staff-api on a real compose network) is CI/deployment
  evidence, not a sandbox fact — the residual same-network reachability is
  recorded as owner decision D-003 (WAVE_PLAN section 8 amendment 9).
- This file must not duplicate test_process_isolation.py (env fail-closed,
  import graph, route inventory, allowlists) — it verifies DIFFERENT
  artifacts: the evidence tool, the manifests, the journey script, the seed.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import sys

import pytest
import yaml

BACKEND = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND.parent
COMPOSE = REPO_ROOT / "docker-compose.yml"
SYSTEMD = REPO_ROOT / "deploy" / "systemd"
VERIFY_SPLIT = REPO_ROOT / "scripts" / "verify_split.py"

# Nothing listens here in any environment this suite runs in (same convention
# as test_process_isolation.DUMMY_APP_URL); it forces verify_split's DB
# role-matrix check to SKIP deterministically so the test asserts the tool's
# behavior, not the sandbox's database.
DEAD_PG_PORT = "5499"

# REM-002 gating: this suite verifies artifacts that land in separate slices
# of the same effort. The backend process split (participant/staff apps, the
# split compose/systemd manifests, the evidence-derived readiness item) is
# slice 4; the frontend evidence tooling (check_staff_graph_routes.py) and
# the participant bundle scanner are slice 10. The gates below probe the
# artifacts themselves — never branch names — so each test is active exactly
# when the code it pins exists, and skips with a loud reason until then.
REM002_SPLIT_PRESENT = (BACKEND / "app" / "participant_app.py").is_file() and (
    BACKEND / "app" / "staff_app.py"
).is_file()
STAFF_GRAPH_TOOL_PRESENT = (REPO_ROOT / "scripts" / "check_staff_graph_routes.py").is_file()


def _read_optional(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


# The staff route-family list has THREE pinned surfaces beyond the config
# lists themselves (slice 4): the vite dev-proxy keys (slice 7 rewrites
# frontend/vite.config.ts) and the runbook's gateway route map (slice 9).
# Gate on every source being present so the test activates exactly when the
# last of them lands, never before.
ROUTE_FAMILY_SOURCES_PRESENT = "const staffProxy" in _read_optional(
    REPO_ROOT / "frontend" / "vite.config.ts"
) and "`/v1/ops`" in _read_optional(REPO_ROOT / "docs" / "DEPLOYMENT_RUNBOOK.md")

requires_split = pytest.mark.skipif(
    not REM002_SPLIT_PRESENT,
    reason="requires the REM-002 backend process split (slice 4: the split compose/systemd "
    "manifests, e2e journey, seed readiness item and the config helpers verify_split drives); "
    "activates when that slice merges into main and this branch is updated",
)
requires_staff_graph_tool = pytest.mark.skipif(
    not STAFF_GRAPH_TOOL_PRESENT,
    reason="requires scripts/check_staff_graph_routes.py, which ships with the frontend "
    "artifact-gates slice; activates when that slice merges into main and this branch is updated",
)


def _scrubbed_env(**extra: str) -> dict[str, str]:
    """A participant-process-like environment: no GT-flavored variables.

    Uses the SAME matcher as the production startup check
    (config.is_forbidden_participant_env) so the scrub can never drift from
    the real rule (mirrors test_process_isolation._subprocess_env).
    """
    from app.config import is_forbidden_participant_env

    env = {k: v for k, v in os.environ.items() if not is_forbidden_participant_env(k)}
    env["PGHOST"] = "127.0.0.1"
    env["PGPORT"] = DEAD_PG_PORT
    env.update(extra)
    return env


def _run_verify_split(env: dict[str, str], *args: str, timeout: int = 240) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(VERIFY_SPLIT), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# --- the evidence tool itself ---------------------------------------------------


@requires_split
def test_verify_split_script_runs_and_exits_zero_in_clean_env(tmp_path):
    """In a scrubbed environment every non-DB check PASSes, DB checks SKIP,
    the report is written and the exit status is 0."""
    report = tmp_path / "EVIDENCE.md"
    result = _run_verify_split(_scrubbed_env(), "--output", str(report))
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"verify_split failed in a clean environment:\n{output[-3000:]}"

    # All checks that never depend on the build/DB state pass, each with a
    # check letter and one-line evidence.
    for letter in ("a", "b", "c", "d", "e"):
        assert f"PASS  [{letter}]" in result.stdout, f"check [{letter}] did not PASS:\n{result.stdout}"
    # The frontend artifact check is environment-dependent: dist/ is
    # gitignored, so a fresh CI checkout without a prior build SKIPs it
    # (honestly, with the build instruction) — in a tree where the artifacts
    # were built it must PASS. The scan script itself ships with the frontend
    # artifact-gates slice (10/10), so on THIS branch the check SKIPs whenever
    # the script is absent — including in a tree where a developer has already
    # built the artifacts locally. Gate the PASS expectation on BOTH the
    # artifacts and the script, matching what verify_split's [f] check itself
    # requires; otherwise a built-but-scriptless tree fails here spuriously.
    scan_script_present = (REPO_ROOT / "scripts" / "check_participant_bundle.sh").is_file()
    artifacts_built = (
        scan_script_present
        and (REPO_ROOT / "frontend" / "dist" / "participant").is_dir()
        and (REPO_ROOT / "frontend" / "dist" / "staff").is_dir()
    )
    if artifacts_built:
        assert "PASS  [f]" in result.stdout, result.stdout
    else:
        assert "SKIP  [f]" in result.stdout, result.stdout
    failed_lines = [line for line in result.stdout.splitlines() if line.startswith("FAIL")]
    assert not failed_lines, f"verify_split reported FAILs in a clean environment: {failed_lines}"
    # The DB check degrades EXPLICITLY (no PostgreSQL at the dead port).
    assert "SKIP  [g]" in result.stdout, f"DB check did not SKIP with no reachable PostgreSQL:\n{result.stdout}"
    assert "NOT verified" in result.stdout  # the loud skip message
    assert "-> CLEAN" in result.stdout and ", 0 FAIL," in result.stdout

    # The report file is written with the results table and the honesty terms.
    text = report.read_text(encoding="utf-8")
    assert "| a | participant env purity" in text
    assert "**SKIP**" in text and "**PASS**" in text
    assert "zero FAIL **and zero SKIP**" in text  # skip is not evidence
    assert "python3 scripts/verify_split.py" in text  # exact rerun instructions


@requires_split
def test_verify_split_fails_when_gt_env_present(tmp_path):
    """A forbidden GT variable in the environment makes the tool exit nonzero
    and NAME the variable (never its value)."""
    canary = "super-secret-canary-value"
    env = _scrubbed_env(DATABASE_URL_GT=f"postgresql+psycopg://gt_admin:{canary}@127.0.0.1:{DEAD_PG_PORT}/x")
    result = _run_verify_split(env, "--output", str(tmp_path / "EVIDENCE.md"), "--no-write")
    output = result.stdout + result.stderr
    assert result.returncode != 0, "verify_split exited 0 with DATABASE_URL_GT in the environment"
    assert "FAIL  [a]" in result.stdout, result.stdout
    # The failure names the variable ...
    assert "DATABASE_URL_GT" in output
    # ... and never echoes its value (canary leak check).
    assert canary not in output


# --- compose manifest: no participant -> staff path ------------------------------


def _compose_services() -> dict:
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    services = compose.get("services", {})
    assert services, "docker-compose.yml parsed to no services"
    return services


def _dsn_role(raw: str) -> str:
    """Role name from a (possibly ${VAR:-default} interpolated) DSN string."""
    match = re.match(r"[a-z+]+://([^:/@]+)", raw or "")
    return match.group(1) if match else ""


@requires_split
def test_participant_cannot_reach_staff_service_compose_network():
    """Static compose assertion: the participant api service carries NO
    address, variable or dependency naming the staff service, and the staff
    API publishes no port. (Live network reachability is CI/deployment
    evidence; the residual shared-network reachability is owner decision
    D-003 — this pins that the MANIFEST gives the participant process no path
    to the staff service.)"""
    services = _compose_services()
    api = services.get("api")
    staff = services.get("staff-api")
    assert api is not None, "compose: no 'api' (participant) service"
    assert staff is not None, "compose: no 'staff-api' service"

    # (a) No api env NAME or VALUE mentions the staff service: no URL, no
    # host, no credential that would let the participant process call it.
    # STAFF_PORTAL_URL is the ONE exempt name: it is the user-facing portal
    # link the login handoff renders (test_deploy_hardening pins it on the
    # systemd participant unit) - a destination for humans in a browser, not
    # a network path or credential the participant PROCESS can use - so the
    # blanket substring ban must not conflate it with real wiring.
    env = api.get("environment", {}) or {}
    for name, value in env.items():
        blob = f"{name}={value}"
        if name == "STAFF_PORTAL_URL":
            continue
        assert "staff" not in str(blob).lower(), (
            f"compose api: environment names the staff service ({name}) — the participant process "
            "must have no address or credential for the staff API"
        )
    # (b) The participant service does not depend on the staff service.
    depends = set(api.get("depends_on", {}) or {})
    assert "staff-api" not in depends, "compose api: depends_on wires the participant service to staff-api"
    # (c) The staff API is internal-network only: no published port at all.
    assert "ports" not in staff, (
        "compose staff-api: publishes a port — the admin-origin gateway must be the only route in"
    )
    # (d) The participant API's own published ports bind loopback only.
    for published in api.get("ports", []) or []:
        assert str(published).startswith("127.0.0.1:"), (
            f"compose api: published port {published} must bind loopback only"
        )


@requires_split
def test_staff_and_evaluator_manifests_use_distinct_identities():
    """The three runtime services each use exactly their pinned DB role pair
    (spec section 9: prove the processes use distinct identities): api =
    app_api; staff-api = admin_api + gt_author; worker = evaluator_app +
    gt_reader; the five roles are pairwise distinct across services."""
    services = _compose_services()
    api_env = services["api"].get("environment", {}) or {}
    staff_env = services["staff-api"].get("environment", {}) or {}
    worker_env = services["worker"].get("environment", {}) or {}

    api_roles = {_dsn_role(api_env["DATABASE_URL_APP"])}
    staff_roles = {_dsn_role(staff_env["DATABASE_URL_APP"]), _dsn_role(staff_env["DATABASE_URL_GT"])}
    worker_roles = {_dsn_role(worker_env["DATABASE_URL_APP"]), _dsn_role(worker_env["DATABASE_URL_GT"])}

    assert api_roles == {"app_api"}, f"compose api roles: {api_roles}"
    assert staff_roles == {"admin_api", "gt_author"}, f"compose staff-api roles: {staff_roles}"
    assert worker_roles == {"evaluator_app", "gt_reader"}, f"compose worker roles: {worker_roles}"

    # Distinctness: no role is shared between two services (a shared role
    # would re-couple the credential boundaries the split created).
    assert not (api_roles & staff_roles), "participant and staff services share a DB role"
    assert not (api_roles & worker_roles), "participant and evaluator services share a DB role"
    assert not (staff_roles & worker_roles), "staff and evaluator services share a DB role"
    # And the entrypoints are the split processes, not a combined app. The
    # api service has NO entrypoint override by design (the image ENTRYPOINT
    # IS the participant app — asserted on the Dockerfile by the guard
    # script); if an override ever appears it must still target the
    # participant app.
    api_entrypoint = " ".join(services["api"].get("entrypoint", []) or [])
    assert "app.staff_app:app" not in api_entrypoint and "evaluator_worker" not in api_entrypoint, (
        "compose api: entrypoint override points at a non-participant process"
    )
    if api_entrypoint:
        assert "app.participant_app:app" in api_entrypoint, (
            "compose api: entrypoint does not target app.participant_app:app"
        )
    assert "app.staff_app:app" in " ".join(services["staff-api"].get("entrypoint", []) or [])
    assert list(services["worker"].get("entrypoint", []) or []) == ["python", "evaluator_worker.py"]


# --- split-stack e2e journey pins the 404-by-construction contract ---------------


@requires_split
def test_e2e_journey_has_staff_base_404_assertions():
    """Source assertion: the e2e journey drives the split-stack contract —
    per-family 404 probes on the PARTICIPANT base (including /v1/testing and
    the staff-owned jobs-cancel path) and the staff-origin detail branch. If
    these probes are removed, the journey would pass against a combined
    stack again (the false-green risk WAVE_PLAN section 6 flags)."""
    source = (REPO_ROOT / "scripts" / "e2e_journey.py").read_text(encoding="utf-8")

    assert '"--staff-base"' in source, "e2e_journey.py lost the --staff-base parameter"
    assert "STAFF_BASE != BASE" in source, "e2e_journey.py lost the split-stack branch"
    # One representative probe per staff family (WAVE_PLAN amendment 1) —
    # pinned as literal (method, path) pairs.
    for probe in (
        '"/v1/admin/events"',
        '"/v1/review/queue"',
        '"/v1/ops/flags"',
        '"/v1/testing/health"',
        'f"/v1/execution/jobs/{uuid.uuid4()}/cancel"',
    ):
        assert probe in source, f"e2e_journey.py lost the participant-base 404 probe {probe}"
    # The probes must assert 404 (by construction), never 401/403/redirect.
    assert "probe.status_code == 404" in source
    # And the participant /health must ignore the staff-only detail branch.
    assert '"detail"' in source and '"full"' in source


# --- systemd units match the process model ----------------------------------------


def _unit_active_lines(path: pathlib.Path) -> str:
    """Unit text without comment lines (assertions must not be fooled by the
    explanatory comments, which legitimately mention the other services)."""
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )


@requires_split
def test_systemd_units_match_process_model():
    """deploy/systemd: three units, three entrypoints, three DISTINCT env
    files; the participant unit's active lines carry no GT DSN. Spec section
    8: every deployment entry point must use the same process/credential
    model as compose."""
    api = _unit_active_lines(SYSTEMD / "bughunt-api.service")
    staff = _unit_active_lines(SYSTEMD / "bughunt-staff-api.service")
    worker = _unit_active_lines(SYSTEMD / "bughunt-worker.service")

    def _execstart(unit: str, label: str) -> str:
        match = re.search(r"^ExecStart=(.*)$", unit, re.MULTILINE)
        assert match, f"{label} unit has no ExecStart"
        return match.group(1).strip()

    # Entrypoints: the split processes (no combined app anywhere).
    assert "app.participant_app:app" in _execstart(api, "api"), "bughunt-api.service does not run the participant app"
    assert "app.staff_app:app" in _execstart(staff, "staff"), "bughunt-staff-api.service does not run the staff app"
    assert _execstart(worker, "worker").endswith("evaluator_worker.py"), (
        "bughunt-worker.service does not run evaluator_worker.py (the legacy worker.py entrypoint is retired)"
    )
    assert "app.main" not in api + staff + worker, "a systemd unit still references the deleted combined app"

    # The staff API binds loopback only (the admin-origin gateway is the
    # sole intended route in; same model as compose's unpublished port).
    assert "--host 127.0.0.1" in _execstart(staff, "staff"), "staff API must bind loopback only"

    # No unit inlines environment values (secrets live in the env files).
    for unit, label in ((api, "api"), (staff, "staff"), (worker, "worker")):
        assert not re.search(r"^Environment=", unit, re.MULTILINE), f"{label} unit inlines Environment= values"

    # Distinct env files per process (Wave 4: no shared env file).
    def _env_file(unit: str) -> str:
        match = re.search(r"^EnvironmentFile=(\S+)", unit, re.MULTILINE)
        assert match, "unit has no EnvironmentFile directive"
        return match.group(1)

    api_env_file, staff_env_file, worker_env_file = _env_file(api), _env_file(staff), _env_file(worker)
    assert len({api_env_file, staff_env_file, worker_env_file}) == 3, (
        "the three runtime units must not share an environment file"
    )

    # The participant unit's active lines carry no GT credential: the reduced
    # env file plus the fail-closed startup is the whole boundary.
    assert "DATABASE_URL_GT" not in api, "bughunt-api.service active lines mention DATABASE_URL_GT"
    assert "DATABASE_URL_ADMIN" not in api, "bughunt-api.service active lines mention DATABASE_URL_ADMIN"


# --- the readiness item is evidence-derived ---------------------------------------


@requires_split
def test_gt_process_split_readiness_item_is_evidence_derived():
    """seed.py's gt_process_split item must demand verify_split evidence, not
    operator attestation (spec section 8): the label names the command, the
    note carries the zero-FAIL/zero-SKIP policy, and the seed INSERT never
    sets a checked state (there is no state column in the INSERT at all)."""
    source = (BACKEND / "seed.py").read_text(encoding="utf-8")

    # The item's label names the evidence command.
    assert '"gt_process_split"' in source
    label_start = source.index('"gt_process_split"')
    label_block = source[label_start : source.index("),", label_start)]
    assert "verify_split.py" in label_block, "gt_process_split label must name scripts/verify_split.py"
    # The note carries the derivation policy.
    note_start = source.index("DERIVED ITEM", label_start)
    note_block = source[note_start : source.index('",', note_start)]
    for required in (
        "SPEC section 8",
        "verify_split.py",
        "may not SKIP",
        "EVIDENCE.md",
        "unchecked",
    ):
        assert required in note_block, f"gt_process_split note must state {required!r}"
    # No readiness item is seeded satisfied: the INSERT has no state column,
    # so the schema default 'unchecked' applies to every item.
    insert_match = re.search(r"INSERT INTO app\.readiness_items \(([^)]*)\)", source)
    assert insert_match, "seed.py readiness INSERT not found"
    columns = insert_match.group(1)
    assert "state" not in columns and "checked_at" not in columns, (
        "seed.py must not seed a readiness state: items start unchecked and are satisfied by evidence"
    )


# --- guard: the file must stay listed in the CI matrix -----------------------------


def test_this_file_is_referenced_by_ci():
    """The ci.yml shard guard (REM-081) fails the build when a
    backend/tests/test_*.py file is not referenced by the workflow. The
    reference now exists (process-isolation job, added with this file):
    PR final R3 (reviewer 3 F-6) hardened the pre-wiring SKIP into a hard
    ASSERT so the test can never pass vacuously — removing the ci.yml
    reference (or this file's listing) fails here, not only in the guard."""
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "test_adversarial_isolation.py" in ci, (
        "test_adversarial_isolation.py must stay listed in .github/workflows/ci.yml "
        "(process-isolation job) — the REM-081 shard guard and this pin both fail otherwise"
    )


@pytest.mark.parametrize(
    "path",
    [
        "scripts/verify_split.py",
        "scripts/check_no_evaluator_split.sh",
        # check_participant_bundle.sh ships with the frontend artifact-gates
        # slice (10), not with the backend split: gate the parameter on the
        # script's own presence so the other toolchain checks stay active.
        pytest.param(
            "scripts/check_participant_bundle.sh",
            marks=pytest.mark.skipif(
                not (REPO_ROOT / "scripts" / "check_participant_bundle.sh").is_file(),
                reason="scripts/check_participant_bundle.sh ships with the frontend "
                "artifact-gates slice; activates when that slice merges into main and this "
                "branch is updated",
            ),
        ),
        "scripts/e2e_journey.py",
    ],
)
def test_evidence_toolchain_files_exist(path):
    """The evidence toolchain this suite verifies must actually be present —
    a silently deleted script would turn every check above into a lie."""
    assert (REPO_ROOT / path).is_file(), f"{path} is missing from the evidence toolchain"


def test_verify_split_redact_masks_exotic_passwords():
    """W5-R1-a MINOR-1 (durable pin): DSN passwords containing '/' or '@'
    must be fully masked; non-DSN text and password-less DSNs untouched."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "verify_split", pathlib.Path(__file__).resolve().parent.parent.parent / "scripts" / "verify_split.py"
    )
    vs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vs)
    assert vs.redact("postgresql://user:pa/ss@host/db") == "postgresql://user:***@host/db"
    assert vs.redact("postgresql://user:p@ssw0rd@host/db") == "postgresql://user:***@host/db"
    assert vs.redact("postgresql://user:plain@host:5434/db?x=1") == "postgresql://user:***@host:5434/db?x=1"
    assert vs.redact("a://u:p@h1/d b://u2:p2@h2/x") == "a://u:***@h1/d b://u2:***@h2/x"
    assert vs.redact("no-dsn plain text") == "no-dsn plain text"
    assert vs.redact("postgresql://user@host/db") == "postgresql://user@host/db"


# --- REM-002 review H-3: staff-graph route coverage check ----------------------
# The archetypal split-seam defect: a staff page calling an endpoint that
# lives only on the participant API 404s on the staff origin at runtime
# (render tests mock fetch; e2e drives raw HTTP, not the SPA).
# scripts/check_staff_graph_routes.py closes the class: it scans the BUILT
# staff bytes for /v1/ path literals and asserts each is served by the staff
# app. These tests pin the tool's contract without a database and without a
# frontend build (fixture dist trees + the in-process staff app).


def _run_staff_graph_check(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_staff_graph_routes.py"), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )


@requires_staff_graph_tool
def test_staff_graph_check_self_test_passes():
    """The matcher's own fixtures (H-3 shape, quoting styles, minified
    ternary fragments) all pass — the check is not vacuous."""
    result = _run_staff_graph_check("--self-test")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "all cases passed" in (result.stdout + result.stderr)


@requires_staff_graph_tool
def test_staff_graph_check_fails_on_participant_only_route(tmp_path):
    """The H-3 regression itself: a staff artifact that calls the
    participant-only /v1/assignments must FAIL (pre-split the Challenge
    Tools page shipped exactly this call and 404'd on the staff origin)."""
    dist = tmp_path / "dist" / "staff"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "staff-x.js").write_text(
        'var x=api("/v1/admin/system/health");var y=api("/v1/assignments");', encoding="utf-8"
    )
    result = _run_staff_graph_check("--dist", str(dist))
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "/v1/assignments" in combined, combined
    assert "/v1/admin/system/health" not in combined.split("does not serve", 1)[-1], combined


@requires_staff_graph_tool
def test_staff_graph_check_passes_real_staff_routes(tmp_path):
    """Template-literal calls to real staff routes (the shape the bundler
    emits) pass; a query string does not change the match."""
    dist = tmp_path / "dist" / "staff"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "staff-x.js").write_text(
        "var a=api(`/v1/admin/events/${e}/live`);var b=api(`/v1/leaderboard/${s}?detail=full`);",
        encoding="utf-8",
    )
    result = _run_staff_graph_check("--dist", str(dist))
    assert result.returncode == 0, result.stdout + result.stderr


@requires_staff_graph_tool
def test_staff_graph_check_is_wired_into_ci():
    """REM-081/contract: the frontend-quality job must run the check after
    building both artifacts, or the drift class returns to runtime-only
    detection."""
    text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "check_staff_graph_routes.py" in text, "ci.yml must run scripts/check_staff_graph_routes.py"


# --- REM-002 review L-13: the staff route-family list has ONE source ------------


@pytest.mark.skipif(
    not (REM002_SPLIT_PRESENT and ROUTE_FAMILY_SOURCES_PRESENT),
    reason="requires every source of the staff route-family list: the config route lists "
    "(slice 4), the vite staff dev-proxy (slice 7) and the runbook gateway route map "
    "(slice 9); activates when those slices have merged and this branch is updated",
)
def test_staff_route_family_lists_share_one_source():
    """L-13: the staff route-family list used to be enumerated in five places
    (config, test inventories, the vite dev proxy, the e2e probes, the
    runbook) with no single source of truth — the drift vector behind the
    H-3 class. app.config.FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES +
    FORBIDDEN_PARTICIPANT_ROUTES are now the canonical definition (the
    participant startup scan enforces them; the inventories pin the route
    unions); this test pins the remaining SURFACES to that definition so
    proxy or doc drift fails CI instead of surfacing at event time.
    """
    import re

    from app.config import FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES, FORBIDDEN_PARTICIPANT_ROUTES

    # (1) The vite dev proxy: plain prefix keys == the canonical prefixes.
    vite = (REPO_ROOT / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    start = vite.index("const staffProxy = {")
    proxy_block = vite[start : vite.index("const participantProxy", start)]
    plain_keys = set(re.findall(r"^\s*'(/v1/[a-z]+)':", proxy_block, re.MULTILINE))
    assert plain_keys == set(FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES), (
        f"vite staffProxy prefixes drifted from config: {plain_keys ^ set(FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES)}"
    )

    # (2) The vite dev proxy: one regex key per exact forbidden tuple
    # (FastAPI {param} placeholders -> [^/]+ segments), anchored with the
    # slice-7 stack-review P2 HARDENED anchor. Vite matches a ^-regex key
    # against the FULL request URL including the query string, so a bare
    # '$' anchor silently drops query-carrying requests (e.g.
    # /v1/auth/register?source=admin) through this table onto the
    # participant upstream; the keys therefore end in (\?|$) — written
    # (\\?|$) in the TS source. The pinning requires that hardened form:
    # a bare '$' key fails the first assert, a missing key fails the loop.
    raw_regex_keys = re.findall(r"'\^(/v1/[^']+)':", proxy_block)
    bare_anchors = [k for k in raw_regex_keys if k.endswith("$") and not k.endswith(r"(\\?|$)")]
    assert not bare_anchors, (
        "vite staffProxy regex keys lost the (\\?|$) query-string hardening "
        f"(a bare '$' anchor drops ?query requests onto the participant upstream): {bare_anchors}"
    )
    regex_keys = {m.group(1) for k in raw_regex_keys if (m := re.fullmatch(r"(.+)\(\\\\\?\|\$\)$", k))}
    for _method, path in FORBIDDEN_PARTICIPANT_ROUTES:
        vite_shape = re.sub(r"\{[^}]+\}", "[^/]+", path)
        assert vite_shape in regex_keys, f"vite staffProxy is missing the relocated staff route {path}"

    # (3) The runbook's gateway route map names every family and every
    # relocated route (operators route by this list).
    runbook = (REPO_ROOT / "docs" / "DEPLOYMENT_RUNBOOK.md").read_text(encoding="utf-8")
    for prefix in FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES:
        assert f"`{prefix}`" in runbook, f"RUNBOOK §6.6 no longer names the staff family {prefix}"
    for _method, path in FORBIDDEN_PARTICIPANT_ROUTES:
        assert path.split("{", 1)[0] in runbook, f"RUNBOOK §6.6 no longer names the relocated staff route {path}"

    # (4) The e2e journey probes one representative per family (pinned
    # separately above); the prefixes it probes must all be canonical.
    journey = (REPO_ROOT / "scripts" / "e2e_journey.py").read_text(encoding="utf-8")
    for prefix in FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES:
        assert f"{prefix}/" in journey, f"e2e_journey.py lost its {prefix} probe"
