"""REM-002 Wave 1 process-isolation tests (NO database required).

Structural proof that the participant app cannot import, configure or
register anything GT/privileged, and that gt access is explicit per process.
Every test here runs without PostgreSQL: subprocesses get a dummy
DATABASE_URL_APP, SQLAlchemy engines are constructed lazily and never
connected, and the fail-closed checks are pure Python. CI runs this file in
the dedicated `process-isolation` job with NO database service; it also runs
inside the normal shards' environment unchanged.
"""

from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys

import pytest
from app import config

BACKEND = pathlib.Path(__file__).resolve().parent.parent
# Nothing listens here; engines are created (lazily) but never connected.
DUMMY_APP_URL = "postgresql+psycopg://app_api:dummy@127.0.0.1:5499/no_such_db"

# REM-002 gating: every test in this module pins the backend process split —
# the participant/staff app factories, the evaluator worker entrypoint and
# the config fail-closed helpers (is_forbidden_participant_env,
# validate_participant_startup, the DSN identity pinning). The split lands as
# slice 4 of the same effort; this slice ships the suites ahead of it. Skip
# the whole module on a pre-split tree; the skip lifts automatically once the
# split merges into main and this branch is updated with it.
REM002_SPLIT_PRESENT = (BACKEND / "app" / "participant_app.py").is_file() and (
    BACKEND / "app" / "staff_app.py"
).is_file()

pytestmark = pytest.mark.skipif(
    not REM002_SPLIT_PRESENT,
    reason="requires the REM-002 backend process split (slice 4: app.participant_app, "
    "app.staff_app, evaluator_worker.py and the config fail-closed helpers); activates when "
    "that slice merges into main and this branch is updated",
)

# Names that must never be present in a participant process environment.
FORBIDDEN_ENV_CASES = [
    ("DATABASE_URL_GT", "postgresql+psycopg://gt_admin:forbidden-value@127.0.0.1:5499/x"),
    ("DATABASE_URL_ADMIN", "postgresql+psycopg://pgadmin:forbidden-value@127.0.0.1:5499/x"),
    ("EVALUATOR_SPLIT", "1"),
    ("GT_ADMIN_PASSWORD", "forbidden-value"),
    ("GT_READER_PASSWORD", "forbidden-value"),
    ("GT_AUTHOR_PASSWORD", "forbidden-value"),
    # Pattern rule: any *GT* name (case-insensitive) or GT_ prefix is refused.
    ("MY_GT_FLAG", "forbidden-value"),
    ("gt_reader_token", "forbidden-value"),
]

BOOT_SNIPPET = """\
import app.participant_app as pa
from fastapi.testclient import TestClient
with TestClient(pa.app):
    pass
print("BOOTED")
"""


def _subprocess_env(**extra: str) -> dict[str, str]:
    """A participant-process-like environment: no GT-flavored variables.

    Uses the SAME matcher as the production startup check
    (config.is_forbidden_participant_env) so test scrubbing can never drift
    from the real rule (W1-R2-a MINOR-3). BUGHUNT_PROCESS is scrubbed too:
    the in-process pytest environment may carry a marker set by whichever
    app module was imported first (module-level setdefault), and a leaked
    marker would silently change which production secret floors the
    subprocess enforces — each subprocess must declare its own identity,
    exactly like a production unit/compose service.
    """
    env = {k: v for k, v in os.environ.items() if not config.is_forbidden_participant_env(k)}
    env.pop("BUGHUNT_PROCESS", None)
    env["DATABASE_URL_APP"] = DUMMY_APP_URL
    env.update(extra)
    return env


def _run(code: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND),
        env=env if env is not None else _subprocess_env(),
        capture_output=True,
        text=True,
        timeout=90,
    )


# --- participant app: clean boot ------------------------------------------------


def test_participant_app_boots_in_clean_env():
    """Full startup (lifespan included) succeeds with no GT variables set."""
    result = _run(BOOT_SNIPPET)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BOOTED" in result.stdout


# --- import graph ---------------------------------------------------------------


def test_participant_import_graph_excludes_gt_modules():
    """Importing + creating the participant app loads no privileged module."""
    code = """\
import sys
import app.participant_app as pa
pa.create_participant_app()
forbidden_prefixes = ("app.routers.admin", "app.evaluator")
forbidden_exact = {
    "app.db_gt",
    "app.config_staff",
    "app.config_evaluator",
    "app.models_gt",
    "app.routers.review",
    "app.routers.workspace_admin",
    "app.routers.execution_admin",
}
loaded = [
    m
    for m in sys.modules
    if m in forbidden_exact or m.startswith(forbidden_prefixes)
]
assert not loaded, "participant import graph loaded privileged modules: %s" % sorted(loaded)
print("CLEAN")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CLEAN" in result.stdout


# --- route registry -------------------------------------------------------------


def test_participant_router_registry_excludes_privileged_paths():
    """No staff/admin/review/ops/testing route is registered on the participant app.

    Uses the shared lazy-include-resolving walker (config.iter_route_signatures)
    so the check cannot pass vacuously on FastAPI >= 0.165, where
    include_router mounts routes lazily.
    """
    import app.participant_app as pa

    signatures = config.iter_route_signatures(pa.app)
    assert signatures, "route walker resolved no participant routes (check would pass vacuously)"
    for method, path in signatures:
        assert not any(path.startswith(prefix) for prefix in config.FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES), (
            f"privileged route registered on participant app: {method} {path}"
        )
        assert (method, path) not in config.FORBIDDEN_PARTICIPANT_ROUTES, (
            f"staff route registered on participant app: {method} {path}"
        )


def test_staff_paths_404_on_participant_app():
    """Staff paths 404 by construction on the participant app (never 401/403/redirect)."""
    import app.participant_app as pa
    from fastapi.testclient import TestClient

    client = TestClient(pa.app)  # routing facts only; lifespan proven in subprocesses
    for path in (
        "/v1/admin/events",
        "/v1/admin/challenges/00000000-0000-0000-0000-000000000000/ground-truth/flags",
        "/v1/review/queue",
        "/v1/ops/flags",
        "/v1/testing/health",
    ):
        response = client.get(path)
        assert response.status_code == 404, (path, response.status_code)
    response = client.post("/v1/execution/jobs/00000000-0000-0000-0000-000000000000/cancel")
    assert response.status_code == 404, response.status_code


def test_participant_health_has_no_staff_detail_branch():
    """The participant /health is the public probe: no worker/queue signals.

    Runs without a database (probe reports degraded) — the assertion is that
    the staff-only detail payload never appears, not that the DB is up.
    """
    import app.participant_app as pa
    from fastapi.testclient import TestClient

    client = TestClient(pa.app)
    response = client.get("/health", params={"detail": "full"})
    assert response.status_code in (200, 503)
    body = response.json()
    assert "jobs" not in body
    assert "worker_lease_owners" not in body
    assert "scheduler_leader_lock" not in body


# --- settings -------------------------------------------------------------------


def test_participant_settings_have_no_gt_fields():
    """The shared Settings object is participant-safe: GT/admin fields deleted."""
    forbidden = {"database_url_gt", "database_url_admin", "gt_credential_required", "evaluator_split_acknowledged"}
    fields = set(config.Settings.model_fields)
    assert not fields & forbidden, f"GT fields still on shared Settings: {sorted(fields & forbidden)}"


# --- fail-closed startup --------------------------------------------------------


@pytest.mark.parametrize(("name", "value"), FORBIDDEN_ENV_CASES)
def test_participant_startup_forbidden_env_fails_closed(name, value):
    """Any forbidden environment variable aborts participant startup (nonzero exit)."""
    result = _run(BOOT_SNIPPET, env=_subprocess_env(**{name: value}))
    assert result.returncode != 0, f"participant app booted with {name} set"
    combined = result.stdout + result.stderr
    assert "BOOTED" not in result.stdout
    # The violation message names the variable but never echoes its value.
    # (Short values like EVALUATOR_SPLIT=1 appear incidentally in tracebacks,
    # so the leak assertion only applies to distinctive canary values.)
    assert name in combined, f"startup error does not name the forbidden variable {name}: {combined[-800:]}"
    if len(value) >= 12:
        assert value not in combined, "startup error leaked the forbidden variable's VALUE"


# --- gt engine boundary ---------------------------------------------------------


def test_gt_engine_unavailable_in_participant_process():
    """gt_session raises unless the process entrypoint called init_gt_engine."""
    code = """\
from app.db_gt import gt_session
try:
    with gt_session():
        pass
except RuntimeError as e:
    print("RAISED:", e)
else:
    raise SystemExit("gt_session did not raise without init_gt_engine")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "gt engine not initialized" in result.stdout


def test_gt_engine_accessor_raises_before_init():
    code = """\
from app.db_gt import get_gt_engine
try:
    get_gt_engine()
except RuntimeError:
    print("ok")
else:
    raise SystemExit("get_gt_engine did not raise before init")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr


def test_gt_engine_init_is_idempotent_per_process():
    """A second init_gt_engine call never replaces the initialized engine."""
    code = """\
from app.db_gt import get_gt_engine, init_gt_engine
init_gt_engine("postgresql+psycopg://gt_admin:first@127.0.0.1:5499/none", "probe")
first = get_gt_engine()
init_gt_engine("postgresql+psycopg://gt_admin:second@127.0.0.1:5499/other", "probe2")
assert get_gt_engine() is first, "re-init replaced the engine"
assert first.url.username == "gt_admin"
print("ok")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr


# --- evaluator worker wiring ------------------------------------------------------


def test_evaluator_worker_refuses_to_start_without_gt_url():
    """worker.main() initializes the gt engine explicitly or fails fast."""
    code = "import worker\nworker.main()\n"
    result = _run(code)
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "DATABASE_URL_GT" in combined


def test_evaluator_worker_initializes_gt_engine_with_process_label():
    """worker.main() passes the bughunt-evaluator application_name to init_gt_engine."""
    source = (BACKEND / "worker.py").read_text()
    tree = ast.parse(source)
    labels = [
        node.args[1].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", "") == "init_gt_engine"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
    ]
    assert "bughunt-evaluator" in labels, f"worker.py does not init the gt engine as bughunt-evaluator: {labels}"


# --- hidden-test runner env scrub (contract with agent B) ------------------------


def test_hidden_test_runner_env_is_scrubbed(monkeypatch):
    """The hidden-test runner child process env is an allowlist (PATH/LANG/TZ/HOME).

    Agreed Wave 1 contract: ``app.routers.levels`` exports
    ``_build_runner_env()`` which returns the subprocess environment for the
    hidden-test runner. Participant-triggered children must never inherit
    DATABASE_URL*/JWT_SECRET or any other privileged variable.
    """
    from app.routers import levels

    assert hasattr(levels, "_build_runner_env"), (
        "app.routers.levels must export _build_runner_env() (agreed Wave 1 contract); "
        "the hidden-test runner subprocess env scrub is missing"
    )
    # Poison the environment the way a merged dev process would carry it.
    monkeypatch.setenv("DATABASE_URL_GT", "postgresql+psycopg://gt_admin:SECRETVALUE@127.0.0.1/db")
    monkeypatch.setenv("DATABASE_URL_APP", "postgresql+psycopg://app_api:SECRETVALUE@127.0.0.1/db")
    monkeypatch.setenv("DATABASE_URL_ADMIN", "postgresql+psycopg://pgadmin@127.0.0.1/db")
    monkeypatch.setenv("JWT_SECRET", "secret-jwt-value")
    monkeypatch.setenv("EVALUATOR_SPLIT", "1")
    env = levels._build_runner_env()
    assert isinstance(env, dict)
    assert set(env) <= {"PATH", "LANG", "TZ", "HOME"}, f"runner env carries non-allowlisted keys: {sorted(env)}"
    for key, value in env.items():
        assert "SECRETVALUE" not in str(value), f"runner env leaked a value via {key}"
        assert "secret-jwt-value" not in str(value), f"runner env leaked the JWT secret via {key}"


# --- gt import allowlist (repo-wide AST scan) -------------------------------------


def test_gt_session_import_allowlist():
    """Only the allowlisted modules may import db_gt or reference gt_session."""
    allowed = {
        "app/db_gt.py",
        "app/routers/admin_gt.py",  # GT-authoring endpoints (Wave 2 move out of admin.py)
        "app/gt_authoring.py",  # GT-authoring helpers (two-session boundary; no direct gt import today)
        "app/evaluator.py",
        "app/evaluator_level.py",
        "seed.py",
        "worker.py",
        "evaluator_worker.py",
        "app/staff_app.py",
        "app/config_evaluator.py",
    }
    scanned = sorted(str(p.relative_to(BACKEND)) for p in BACKEND.rglob("*.py") if "__pycache__" not in p.parts)
    files = [p for p in scanned if p.startswith("app/") or "/" not in p]
    assert files, "AST scan found no backend sources"
    violations = []
    for rel in files:
        if rel in allowed:
            continue
        tree = ast.parse((BACKEND / rel).read_text(), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "db_gt" or alias.name == "app.db_gt" or alias.name.endswith(".db_gt"):
                        violations.append(f"{rel}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "db_gt" or module == "app.db_gt" or module.endswith(".db_gt"):
                    violations.append(f"{rel}: from {module} import ...")
                for alias in node.names:
                    if alias.name == "db_gt":
                        violations.append(f"{rel}: from {module} import db_gt")
                    if alias.name == "gt_session":
                        violations.append(f"{rel}: from {module} import gt_session")
            elif isinstance(node, ast.Name) and node.id == "gt_session":
                violations.append(f"{rel}: references gt_session")
            elif isinstance(node, ast.Attribute) and node.attr == "gt_session":
                violations.append(f"{rel}: references .gt_session")
    assert not violations, "modules importing db_gt / referencing gt_session outside the allowlist:\n" + "\n".join(
        violations
    )


# --- GT authoring module isolation (Wave 2) ---------------------------------------


def _iter_import_targets(tree: ast.AST, rel: str):
    """Yield every dotted module name ``rel``'s AST can possibly import.

    Relative imports (``from ..gt_authoring import x``) are resolved against
    the file's own package, so targets are comparable across modules. Targets
    include both the imported module itself and ``module.name`` pairs (an
    ``from X import Y`` may import the submodule X.Y).
    """
    parts = rel.removesuffix(".py").split("/")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = parts[:-1]  # the file's package
                drop = node.level - 1
                if drop > len(base):
                    continue  # relative import above the repo root — not a local module
                base = base[: len(base) - drop]
            else:
                base = []
            module_parts = base + ([node.module] if node.module else [])
            if not module_parts:
                continue
            module = ".".join(module_parts)
            yield module
            for alias in node.names:
                yield f"{module}.{alias.name}"


def _module_file(dotted: str):
    """Map a dotted module name to its backend source file, if it exists.

    PR final R3 (reviewer 3 F-8): packages resolve to their ``__init__.py``
    so a future refactor of a privileged module into a package (e.g.
    ``app/routers/admin_gt/``) keeps the import-graph walker traversing INTO
    it instead of silently stopping at the directory boundary.
    """
    candidate = BACKEND / (dotted.replace(".", "/") + ".py")
    if candidate.is_file():
        return candidate
    package_init = BACKEND / dotted.replace(".", "/") / "__init__.py"
    return package_init if package_init.is_file() else None


def _local_import_graph(entry_rel: str) -> set[str]:
    """All backend files transitively importable from ``entry_rel`` (AST walk)."""
    seen: set[str] = set()
    stack = [entry_rel]
    while stack:
        rel = stack.pop()
        if rel in seen:
            continue
        seen.add(rel)
        tree = ast.parse((BACKEND / rel).read_text(), filename=rel)
        for target in _iter_import_targets(tree, rel):
            module_file = _module_file(target)
            if module_file is not None:
                stack.append(str(module_file.relative_to(BACKEND)))
    return seen


def test_gt_authoring_isolated_from_participant_and_admin_modules():
    """REM-002 Wave 2: ``app/routers/admin_gt.py`` is GT authoring's only home.

    (a) No backend module may import ``app.routers.admin_gt`` except the staff
        app factory (the transitional combined shim was DELETED in Wave 4;
        re-introducing a combined importer must fail this test) —
        in particular the mixed admin router (``app/routers/admin.py``) must
        NOT regain GT capability by importing it.
    (b) The participant app's import graph has no path to GT authoring:
        transitively walking every local import from ``app/participant_app.py``
        reaches neither ``app/routers/admin_gt.py`` nor ``app/gt_authoring.py``.
    """
    allowed_importers = {
        "app/staff_app.py",  # the staff app factory (STAFF_ROUTERS mount) — the ONLY allowed importer post-Wave 4
    }
    scanned = sorted(str(p.relative_to(BACKEND)) for p in BACKEND.rglob("*.py") if "__pycache__" not in p.parts)
    files = [p for p in scanned if p.startswith("app/") or "/" not in p]
    assert files, "AST scan found no backend sources"
    importers = []
    for rel in files:
        tree = ast.parse((BACKEND / rel).read_text(), filename=rel)
        if any(
            t == "app.routers.admin_gt" or t.startswith("app.routers.admin_gt.")
            for t in _iter_import_targets(tree, rel)
        ):
            importers.append(rel)
    assert "app/routers/admin.py" not in importers, (
        "the mixed admin router must NOT import admin_gt (GT capability stays in admin_gt.py)"
    )
    unexpected = sorted(set(importers) - allowed_importers)
    assert not unexpected, f"app.routers.admin_gt imported outside the staff app factory: {unexpected}"
    assert "app/staff_app.py" in importers, "the staff app factory must mount admin_gt"

    reachable = _local_import_graph("app/participant_app.py")
    forbidden = {"app/routers/admin_gt.py", "app/gt_authoring.py"}
    leaked = sorted(forbidden & reachable)
    assert not leaked, f"participant import graph reaches GT authoring modules: {leaked}"


# --- route inventory (Wave 4: the combined shim is deleted; the split apps ---
# --- are pinned by committed inventories) --------------------------------------


def _route_signatures(app) -> set[tuple[str, str]]:
    """All registered (method, path) signatures, lazy includes resolved.

    PR final R3: websocket signatures carry the include_router prefix (the
    served path) — the FastAPI >= 0.165 lazy-include shape surfaces websocket
    candidates with an empty path and only the unprefixed original route.
    """
    return set(config.iter_route_signatures(app))


# FastAPI registers its documentation routes only in development (docs_url /
# openapi_url are None in other environments). They are framework chrome, not
# app surface: the committed inventories below include them (tests run with
# ENVIRONMENT=development), and the comparison drops them if the app under
# test was built in a non-development environment.
_FRAMEWORK_DOC_ROUTES = frozenset(
    {
        ("GET", "/docs"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/redoc"),
        ("GET", "/v1/docs"),
        ("GET", "/v1/openapi.json"),
        ("HEAD", "/docs/oauth2-redirect"),
        ("HEAD", "/redoc"),
        ("HEAD", "/v1/docs"),
        ("HEAD", "/v1/openapi.json"),
    }
)

# Committed PARTICIPANT route inventory (REM-002 Wave 4; 79 signatures in
# development mode — PR final R3 moved the admin-only auth/register and the
# organizer step-up official-run-signature to the staff app, and re-pinned
# the WS signature to its served /v1 path). Exact equality is asserted:
# adding, moving or removing ANY route on the public participant surface
# requires updating this set in the same PR — the participant mount list is
# frozen (WAVE_PLAN §3.4) and
# changes need lead review plus a matching update here.
_PARTICIPANT_ROUTE_INVENTORY = frozenset(
    {
        ("DELETE", "/v1/me/sessions/{session_id}"),
        ("DELETE", "/v1/uploads/{artifact_id}"),
        ("GET", "/"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/health"),
        ("GET", "/readyz"),
        ("GET", "/redoc"),
        ("GET", "/v1/announcements"),
        ("GET", "/v1/assignments"),
        ("GET", "/v1/challenges/{challenge_id}/files/content"),
        ("GET", "/v1/challenges/{challenge_id}/search"),
        ("GET", "/v1/config"),
        ("GET", "/v1/docs"),
        ("GET", "/v1/drafts/{challenge_id}"),
        ("GET", "/v1/execution/challenges/{challenge_version_id}/commands"),
        ("GET", "/v1/execution/practice/{job_id}"),
        ("GET", "/v1/leaderboard/{stage_id}"),
        ("GET", "/v1/levels"),
        ("GET", "/v1/levels/{level_no}/content"),
        ("GET", "/v1/levels/{level_no}/draft"),
        ("GET", "/v1/levels/{level_no}/gate"),
        ("GET", "/v1/levels/{level_no}/workspace"),
        ("GET", "/v1/me"),
        ("GET", "/v1/me/events"),
        ("GET", "/v1/me/sessions"),
        ("GET", "/v1/openapi.json"),
        ("GET", "/v1/progress"),
        ("GET", "/v1/public/event"),
        ("GET", "/v1/public/rules"),
        ("GET", "/v1/repo/files/{path:path}"),
        ("GET", "/v1/repo/tree"),
        ("GET", "/v1/results/{stage_id}"),
        ("GET", "/v1/runs/{run_id}"),
        ("GET", "/v1/state"),
        ("GET", "/v1/submissions"),
        ("GET", "/v1/submissions/{submission_id}"),
        ("GET", "/v1/team"),
        ("GET", "/v1/team/score"),
        ("GET", "/v1/time"),
        ("GET", "/v1/uploads"),
        ("GET", "/v1/uploads/{artifact_id}"),
        ("GET", "/v1/workspaces"),
        ("GET", "/v1/workspaces/{workspace_id}/document"),
        ("GET", "/v1/workspaces/{workspace_id}/revisions"),
        ("GET", "/v1/workspaces/{workspace_id}/revisions/current"),
        ("GET", "/v1/workspaces/{workspace_id}/state"),
        ("HEAD", "/docs/oauth2-redirect"),
        ("HEAD", "/redoc"),
        ("HEAD", "/v1/docs"),
        ("HEAD", "/v1/openapi.json"),
        ("PATCH", "/v1/workspaces/{workspace_id}/changes"),
        ("POST", "/v1/auth/login"),
        ("POST", "/v1/auth/logout"),
        ("POST", "/v1/auth/refresh"),
        ("POST", "/v1/auth/step-up"),
        ("POST", "/v1/execution/practice"),
        ("POST", "/v1/execution/practice/{job_id}/cancel"),
        ("POST", "/v1/execution/sessions"),
        ("POST", "/v1/execution/sessions/lease"),
        ("POST", "/v1/levels/{level_no}/recover"),
        ("POST", "/v1/levels/{level_no}/submit"),
        ("POST", "/v1/levels/{level_no}/tests/run"),
        ("POST", "/v1/malpractice/events"),
        ("POST", "/v1/me/acceptances"),
        ("POST", "/v1/me/events/active/clear"),
        ("POST", "/v1/me/events/{event_id}/activate"),
        ("POST", "/v1/runs"),
        ("POST", "/v1/submissions"),
        ("POST", "/v1/submissions/{submission_id}/dispute"),
        ("POST", "/v1/team/repo-lock"),
        ("POST", "/v1/uploads"),
        ("POST", "/v1/workspaces/lease"),
        ("POST", "/v1/workspaces/{team_ref}/join"),
        ("POST", "/v1/workspaces/{workspace_id}/lease/renew"),
        ("POST", "/v1/workspaces/{workspace_id}/resolve-conflict"),
        ("POST", "/v1/workspaces/{workspace_id}/submit"),
        ("PUT", "/v1/drafts/{challenge_id}"),
        ("PUT", "/v1/levels/{level_no}/draft"),
        # PR final R3: the WS signature carries the include prefix — this is
        # the actually served path (frontend notifications.ts connects to
        # /v1/workspaces/{id}/notify), fixing the pinned drift from the
        # FastAPI >= 0.165 lazy-include prefix drop.
        ("WS", "/v1/workspaces/{workspace_id}/notify"),
    }
)

# Committed STAFF route inventory (REM-002 Wave 4; 112 signatures in
# development mode — PR #67's reviewer claim-release flow added
# POST /v1/review/items/{item_id}/release at the #71/#67 merge; PR final R3
# added the §13.3 official-run-signature moved from the participant
# surface; the REM-002 comprehensive review H-3 added the staff-side
# GET /v1/admin/events/{event_id}/assignment for the Challenge Tools
# panel; the main-merge of the admin console (PR #104, 2026-12-05) added
# GET /v1/admin/users (staff directory), POST /v1/admin/sessions/{session_id}/revoke
# (session revocation) and GET /v1/admin/events/{event_id}/ledger (score
# ledger export) — all under the /v1/admin forbidden prefix on the
# participant surface — and dual-mounted the GT-free announcements read
# (GET /v1/announcements) for the staff notification bell/centre).
# Same contract on the staff side: any change to the staff
# surface (a new admin/review/GT-authoring route, a moved testing route)
# must consciously update this set in the same PR.
_STAFF_ROUTE_INVENTORY = frozenset(
    {
        ("DELETE", "/v1/admin/events/{event_id}/participants/{user_id}"),
        ("DELETE", "/v1/me/sessions/{session_id}"),
        ("GET", "/"),
        ("GET", "/docs/oauth2-redirect"),
        ("GET", "/health"),
        ("GET", "/readyz"),
        ("GET", "/redoc"),
        ("GET", "/v1/admin/audit"),
        ("GET", "/v1/admin/audit/verify"),
        ("GET", "/v1/admin/challenges/{challenge_id}/ground-truth/flags"),
        ("GET", "/v1/admin/disputes"),
        ("GET", "/v1/admin/events"),
        ("GET", "/v1/admin/events/{event_id}/assignment"),
        ("GET", "/v1/admin/events/{event_id}/challenges"),
        ("GET", "/v1/admin/events/{event_id}/config/revisions"),
        ("GET", "/v1/admin/events/{event_id}/export/{kind}"),
        ("GET", "/v1/admin/events/{event_id}/incidents"),
        ("GET", "/v1/admin/events/{event_id}/ledger"),
        ("GET", "/v1/admin/events/{event_id}/live"),
        ("GET", "/v1/admin/events/{event_id}/participants"),
        ("GET", "/v1/admin/events/{event_id}/progress"),
        ("GET", "/v1/admin/events/{event_id}/readiness"),
        ("GET", "/v1/admin/events/{event_id}/sidequest/revisions"),
        ("GET", "/v1/admin/events/{event_id}/sidequest/revisions/{version_no}"),
        ("GET", "/v1/admin/events/{event_id}/sidequest/revisions/{version_no}/preview"),
        ("GET", "/v1/admin/events/{event_id}/teams"),
        ("GET", "/v1/admin/execution/challenges/{challenge_version_id}/commands"),
        ("GET", "/v1/admin/execution/health"),
        ("GET", "/v1/admin/execution/submissions/{submission_id}/passes"),
        ("GET", "/v1/admin/execution/toolchains"),
        ("GET", "/v1/admin/incidents/{incident_id}"),
        ("GET", "/v1/admin/malpractice/event-types"),
        ("GET", "/v1/admin/system/health"),
        ("GET", "/v1/admin/users"),
        ("GET", "/v1/admin/workspaces"),
        ("GET", "/v1/announcements"),
        ("GET", "/v1/docs"),
        ("GET", "/v1/leaderboard/{stage_id}"),
        ("GET", "/v1/me"),
        ("GET", "/v1/me/events"),
        ("GET", "/v1/me/sessions"),
        ("GET", "/v1/openapi.json"),
        ("GET", "/v1/ops/flags"),
        ("GET", "/v1/results/{stage_id}"),
        ("GET", "/v1/review/items/{item_id}"),
        ("GET", "/v1/review/queue"),
        ("GET", "/v1/testing/append-counts"),
        ("GET", "/v1/testing/compaction/status"),
        ("GET", "/v1/testing/health"),
        ("GET", "/v1/testing/official-jobs"),
        ("GET", "/v1/testing/queue-state"),
        ("HEAD", "/docs/oauth2-redirect"),
        ("HEAD", "/redoc"),
        ("HEAD", "/v1/docs"),
        ("HEAD", "/v1/openapi.json"),
        ("PATCH", "/v1/admin/challenges/{challenge_id}/ground-truth/flags/{flag_id}"),
        ("PATCH", "/v1/admin/events/{event_id}/participants/{user_id}/team"),
        ("PATCH", "/v1/admin/incidents/{incident_id}/status"),
        ("POST", "/v1/admin/adjustments"),
        ("POST", "/v1/admin/challenges/{challenge_id}/files"),
        ("POST", "/v1/admin/challenges/{challenge_id}/freeze"),
        ("POST", "/v1/admin/challenges/{challenge_id}/ground-truth/bugs"),
        ("POST", "/v1/admin/challenges/{challenge_id}/ground-truth/flags"),
        ("POST", "/v1/admin/challenges/{challenge_id}/ground-truth/test-results"),
        ("POST", "/v1/admin/challenges/{challenge_id}/publish"),
        ("POST", "/v1/admin/disputes/{dispute_id}/resolve"),
        ("POST", "/v1/admin/events"),
        ("POST", "/v1/admin/events/{event_id}/announcements"),
        ("POST", "/v1/admin/events/{event_id}/challenges"),
        ("POST", "/v1/admin/events/{event_id}/config"),
        ("POST", "/v1/admin/events/{event_id}/levels/bootstrap"),
        ("POST", "/v1/admin/events/{event_id}/participants"),
        ("POST", "/v1/admin/events/{event_id}/readiness/{key}"),
        ("POST", "/v1/admin/events/{event_id}/repo-options"),
        ("POST", "/v1/admin/events/{event_id}/sidequest/import"),
        ("POST", "/v1/admin/events/{event_id}/sidequest/revisions"),
        ("POST", "/v1/admin/events/{event_id}/sidequest/revisions/{version_no}/publish"),
        ("POST", "/v1/admin/events/{event_id}/stages"),
        ("POST", "/v1/admin/events/{event_id}/status"),
        ("POST", "/v1/admin/events/{event_id}/teams"),
        ("POST", "/v1/admin/events/{event_id}/time-adjustment"),
        ("POST", "/v1/admin/execution/challenges/{challenge_version_id}/commands"),
        ("POST", "/v1/admin/execution/fallback/heartbeat"),
        ("POST", "/v1/admin/execution/jobs/{job_id}/requeue"),
        ("POST", "/v1/admin/execution/toolchains/{toolchain_profile_id}"),
        ("POST", "/v1/admin/execution/toolchains/{toolchain_profile_id}/status"),
        ("POST", "/v1/admin/incidents/{incident_id}/notes"),
        ("POST", "/v1/admin/incidents/{incident_id}/penalty"),
        ("POST", "/v1/admin/incidents/{incident_id}/warning"),
        ("POST", "/v1/admin/integrity/scan"),
        ("POST", "/v1/admin/jobs/auto-submit"),
        ("POST", "/v1/admin/jobs/{job_id}/requeue"),
        ("POST", "/v1/admin/ops/flags/{name}"),
        ("POST", "/v1/admin/sessions/{session_id}/revoke"),
        ("POST", "/v1/admin/stages/{stage_id}/control"),
        ("POST", "/v1/admin/stages/{stage_id}/release"),
        ("POST", "/v1/admin/submissions/{submission_id}/rescore"),
        ("POST", "/v1/admin/teams/{team_id}/repo-lock"),
        ("POST", "/v1/admin/users/{user_id}/password-reset"),
        ("POST", "/v1/admin/workspaces/{workspace_id}/compact"),
        ("POST", "/v1/admin/workspaces/{workspace_id}/revoke"),
        ("POST", "/v1/auth/login"),
        ("POST", "/v1/auth/logout"),
        ("POST", "/v1/auth/refresh"),
        ("POST", "/v1/auth/register"),
        ("POST", "/v1/auth/step-up"),
        ("POST", "/v1/execution/jobs/{job_id}/cancel"),
        # PR final R3 (reviewer 2 F-1): the §13.3 organizer/admin step-up
        # signature moved verbatim from the participant router to
        # execution_admin.py — staff surface only.
        ("POST", "/v1/execution/submissions/{submission_id}/official-run-signature"),
        ("POST", "/v1/me/acceptances"),
        ("POST", "/v1/me/events/active/clear"),
        ("POST", "/v1/me/events/{event_id}/activate"),
        ("POST", "/v1/review/items/{item_id}/claim"),
        ("POST", "/v1/review/items/{item_id}/decision"),
        ("POST", "/v1/review/items/{item_id}/release"),
        ("POST", "/v1/testing/compaction"),
        ("POST", "/v1/testing/faults"),
        ("POST", "/v1/testing/lease"),
        ("POST", "/v1/testing/revoke-membership"),
        ("PUT", "/v1/admin/events/{event_id}/sidequest/revisions/{version_no}"),
    }
)

# Routes intentionally mounted on BOTH apps (WAVE_PLAN §4.2 decision 8: staff
# log in and refresh on their own origin — no cross-origin cookies; the
# leaderboard staff branch is server-side JWT role, no GT. The 2026-12-05
# main merge added the announcements read family: the staff notification
# bell/centre reads the same role-branched, GT-free feed on its own origin).
# Anything else appearing on both surfaces is drift and fails the test.
_DUAL_MOUNT_ALLOWED_PREFIXES = (
    "/v1/auth/",  # login/logout/refresh/step-up on both origins (PR final
    # R3: admin-only register moved to the staff-only auth.staff_router)
    "/v1/me",  # shared account surface (profile, sessions, acceptances)
    "/v1/leaderboard/",  # role-branched server-side, no GT access
    "/v1/results/",
    "/v1/announcements",  # GT-free public read feed; staff bell/centre reads
    # it on the staff origin (2026-12-05 main merge, main's NotificationCentre)
    "/health",
    "/readyz",
    "/",
    "/docs",
    "/redoc",
)


def _expected_routes(inventory: frozenset) -> set[tuple[str, str]]:
    expected = set(inventory)
    if config.settings.environment != "development":
        expected -= _FRAMEWORK_DOC_ROUTES
    return expected


def _inventory_violations(actual: set, expected: set) -> list[str]:
    added = sorted(actual - expected)
    removed = sorted(expected - actual)
    problems = []
    if added:
        problems.append(f"routes registered but NOT in the committed inventory: {added}")
    if removed:
        problems.append(f"routes in the committed inventory but no longer registered: {removed}")
    return problems


def test_participant_route_inventory_matches_committed_set():
    """The participant app's route set equals the committed inventory exactly.

    Replaces the Wave 1 shim-equality test (the combined ``app.main`` was
    deleted in Wave 4, so there is no combined app to diff against): with the
    split now the only deployment shape, the regression guard is a pinned
    inventory — nothing appears on or disappears from the public participant
    surface without a conscious, lead-reviewed edit to the committed set.
    """
    import app.participant_app as pa

    actual = _route_signatures(pa.app)
    expected = _expected_routes(_PARTICIPANT_ROUTE_INVENTORY)
    problems = _inventory_violations(actual, expected)
    assert not problems, "participant route inventory drifted (update the committed set in this file):\n" + "\n".join(
        problems
    )
    assert len(actual) == len(_PARTICIPANT_ROUTE_INVENTORY), (
        f"participant route count changed: committed {len(_PARTICIPANT_ROUTE_INVENTORY)} (development mode), "
        f"actual {len(actual)}"
    )


def test_staff_route_inventory_matches_committed_set():
    """The staff app's route set equals the committed inventory exactly.

    Mirrors the participant inventory test on the staff side: the staff route
    table (explicit, per WAVE_PLAN amendment 1 — including /v1/testing/* and
    POST /v1/execution/jobs/{job_id}/cancel) is pinned; a new admin/review/
    GT-authoring route must update the committed set in the same PR.
    """
    import app.staff_app as sa

    actual = _route_signatures(sa.app)
    expected = _expected_routes(_STAFF_ROUTE_INVENTORY)
    problems = _inventory_violations(actual, expected)
    assert not problems, "staff route inventory drifted (update the committed set in this file):\n" + "\n".join(
        problems
    )
    assert len(actual) == len(_STAFF_ROUTE_INVENTORY), (
        f"staff route count changed: committed {len(_STAFF_ROUTE_INVENTORY)} (development mode), actual {len(actual)}"
    )


def test_dual_mounted_routes_are_the_intentional_shared_set():
    """Only the agreed shared families may exist on BOTH apps (WAVE_PLAN §4.2).

    The two inventories must be disjoint except for the deliberately
    dual-mounted routes (auth, /v1/me*, leaderboard, results, and the
    framework/health endpoints). A staff route leaking onto the participant
    app (or a participant route copied onto the staff app) is drift even when
    each inventory individually matches some committed set.
    """
    shared = _PARTICIPANT_ROUTE_INVENTORY & _STAFF_ROUTE_INVENTORY
    drifted = sorted(
        f"{method} {path}"
        for method, path in shared
        # Segment-boundary match only (review R-5): a plain startswith would
        # let '/v1/me' whitelist a future '/v1/metrics' - the prefix must end
        # at a path segment boundary or match the whole path.
        if not any(
            path == prefix.rstrip("/") or path.startswith(prefix.rstrip("/") + "/")
            for prefix in _DUAL_MOUNT_ALLOWED_PREFIXES
        )
    )
    assert not drifted, (
        "routes mounted on BOTH apps outside the agreed dual-mount families "
        f"(auth, me, leaderboard, results, framework/health): {drifted}"
    )


def test_staff_app_registers_staff_endpoints_without_gt():
    """The staff app constructs (no GT URL needed) and registers staff endpoints."""
    from app.staff_app import create_staff_app

    staff_app = create_staff_app()
    signatures = _route_signatures(staff_app)
    assert ("GET", "/v1/admin/events") in signatures
    assert ("GET", "/v1/ops/flags") in signatures
    assert ("GET", "/v1/review/queue") in signatures


# --- Wave 1 review round 1 regression tests (W1-R1-a / W1-R1-b findings) ----


def test_participant_app_boots_in_production_config():
    """W1-R1-a/b MAJOR-1: the participant app MUST be bootable in production.

    Pre-fix deadlock: validate_production_config required EVALUATOR_SPLIT=1 in
    production while validate_participant_startup forbids that variable in
    every environment — the isolated participant app could never boot in
    production while the GT-holding combined shim could. The acknowledgment
    applied to that shim only until Wave 4 deleted it; no live gate requires
    the variable anymore (see test_evaluator_split_acknowledgment_is_dead_code).
    """
    code = "\n".join(
        [
            "import os, sys",
            "sys.path.insert(0, '.')",
            # A realistic production participant configuration: real secrets, "
            # real app DSN, deployed origin — and NO GT variables at all.
            # VERIFICATION_SECRET (PR-71 review / D-005): the participant API
            # mints submission receipts and writes audit-chain entries, so it
            # carries the verification root alongside the participant JWT
            # root. It deliberately does NOT carry JWT_SECRET_STAFF.
            "os.environ.update({",
            "    'ENVIRONMENT': 'production',",
            "    'PROFILE': 'd1-free-vm',",
            "    'JWT_SECRET': 'prod-secret-0123456789abcdef0123456789abcdef',",
            "    'VERIFICATION_SECRET': 'prod-verification-0123456789abcdef0123456789abcdef',",
            "    'DATABASE_URL_APP': 'postgresql+psycopg://app_api:prod-pass@db.internal:5432/bughunt',",
            "    'FRONTEND_ORIGIN': 'https://bughunt.example.com',",
            "})",
            "for forbidden in ('DATABASE_URL_GT', 'DATABASE_URL_ADMIN', 'EVALUATOR_SPLIT'):",
            "    os.environ.pop(forbidden, None)",
            "from fastapi.testclient import TestClient",
            "import app.participant_app as pa",
            "# Entering the TestClient context runs the FULL lifespan (both",
            "# production validation and the REM-002 fail-closed checks).",
            "# /health would 503 here because no database exists in this",
            "# subprocess — boot success is the assertion, not DB health.",
            "with TestClient(pa.app):",
            "    pass",
            "print('participant production boot OK')",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=pathlib.Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
        env=_subprocess_env(),
    )
    assert proc.returncode == 0, f"participant app failed to boot in production:\n{proc.stderr[-2000:]}"
    assert "participant production boot OK" in proc.stdout


def test_evaluator_split_acknowledgment_is_dead_code():
    """Wave 4+5: the EVALUATOR_SPLIT acknowledgment is dead — nothing live reads it.

    W1-R1-a/b MAJOR-1 kept the acknowledgment gate alive on the transitional
    combined shim; Wave 4 deleted the shim, and Wave 5 removed the orphaned
    combined gate (config.validate_combined_app_production_config) entirely.
    validate_production_config (the gate both split factories call) must not
    require it, app/main.py must stay deleted, and no entrypoint module may
    reference the variable or the removed combined gate (only config.py's
    fail-closed forbid list — which names the variable precisely to reject it
    — its deletion-history docstrings, and tests may still name it).
    """
    import inspect

    src = inspect.getsource(config.validate_production_config)
    assert 'os.environ.get("EVALUATOR_SPLIT"' not in src, (
        "participant/staff production gate must not require the acknowledgment"
    )
    # Wave 5 dead-code removal: the orphaned combined gate is gone for good.
    assert not hasattr(config, "validate_combined_app_production_config"), (
        "config.validate_combined_app_production_config exists: the gate was orphaned when Wave 4 "
        "deleted the app.main shim and removed in the Wave 5 legacy cleanup — do not resurrect it"
    )
    # The combined shim stays deleted: a re-created app/main.py would be a
    # combined GT-holding entrypoint again.
    assert not (BACKEND / "app" / "main.py").exists(), (
        "backend/app/main.py exists again: the transitional combined shim was deleted in Wave 4 "
        "and must not return (the split factories are the only entrypoints)"
    )
    # No live entrypoint may wire a legacy acknowledgment gate (or read the
    # variable) back in. seed.py is exempt from the blunt string check only:
    # its gt_process_split readiness item's DESCRIPTION names the retired
    # acknowledgment ("boots without the EVALUATOR_SPLIT acknowledgment") —
    # descriptive text, not a config read; the functional checks still apply.
    entrypoints = (
        "app/participant_app.py",
        "app/staff_app.py",
        "worker.py",
        "evaluator_worker.py",
        "seed.py",
    )
    for rel in entrypoints:
        source = (BACKEND / rel).read_text()
        assert "validate_combined_app_production_config" not in source, (
            f"{rel} wires the legacy combined-app production gate: that gate died with the app.main shim in Wave 4 "
            "and was removed in Wave 5"
        )
        assert 'os.environ.get("EVALUATOR_SPLIT"' not in source, (
            f"{rel} reads the EVALUATOR_SPLIT environment variable: the acknowledgment "
            "is retired (Wave 4); the participant app forbids the variable outright"
        )
        if rel != "seed.py":
            assert "EVALUATOR_SPLIT" not in source, (
                f"{rel} references EVALUATOR_SPLIT: the acknowledgment is retired (Wave 4); "
                "the participant app forbids the variable and no other entrypoint may read it"
            )


def test_route_scan_detects_mounted_subapplication():
    """W1-R1-a MAJOR-2 + W1-R2-a MAJOR-2: the fail-closed route check must
    not be blind to Mount objects — direct mounts, mounts nested INSIDE an
    included router, and bare Router/Host objects are all violations even
    though no top-level route path starts with /v1/admin."""
    from app.routers import admin  # privileged router available in the test process
    from fastapi import APIRouter, FastAPI
    from starlette.routing import Router

    # (a) direct mount under an arbitrary prefix
    victim = FastAPI()
    victim.mount("/internal", admin.router)
    violations = config.validate_participant_startup(victim)
    assert any("non-standard route object" in v and "Mount" in v for v in violations), violations

    # (b) mount nested inside an included router (escapes naive top-level walks)
    victim2 = FastAPI()
    smuggler = APIRouter()
    smuggler.mount("/gt-leak", admin.router)
    victim2.include_router(smuggler, prefix="/v1")
    violations2 = config.validate_participant_startup(victim2)
    assert any("non-standard route object" in v for v in violations2), (
        f"mount inside included router not detected: {violations2}"
    )

    # (c) bare Router appended directly to the route list
    victim3 = FastAPI()
    victim3.router.routes.append(Router())
    violations3 = config.validate_participant_startup(victim3)
    assert any("non-standard route object" in v and "Router" in v for v in violations3), violations3

    # The real apps must produce zero anomalies.
    from app import participant_app as pa_module

    assert config.iter_nonstandard_route_objects(pa_module.app) == []


def test_route_scan_flags_privileged_websocket_inside_included_router():
    """PR final R3 (reviewers 2 F-3 / 3 F-1): the fail-closed route scan must
    not be blind to WebSocket routes. Under FastAPI >= 0.165 lazy includes, a
    websocket candidate surfaces with an empty path and only the UNPREFIXED
    original route — before the walker composed the include prefix, a WS
    route declared at /admin/... inside a /v1-included router was scanned as
    /admin/... and matched no forbidden prefix, so the boot would NOT fail
    closed. Regression shape (realistic: no router-level prefix)."""
    from fastapi import APIRouter, FastAPI

    smuggler = APIRouter()

    @smuggler.websocket("/admin/gt-feed")
    async def _ws():  # pragma: no cover - never connected, only registered
        pass  # pragma: no cover

    victim = FastAPI()
    victim.include_router(smuggler, prefix="/v1")

    # (a) the walker reports the SERVED path (include prefix composed) ...
    signatures = config.iter_route_signatures(victim)
    assert ("WS", "/v1/admin/gt-feed") in signatures, signatures
    # (b) ... so the fail-closed startup check flags it.
    violations = config.validate_participant_startup(victim)
    assert any("privileged route registered on participant app: /v1/admin/gt-feed" in v for v in violations), violations


def test_participant_ws_signature_is_the_served_path():
    """PR final R3: the committed participant inventory's WS entry must be
    the actually served path (the frontend connects to
    /v1/workspaces/{id}/notify), not the prefix-dropped lazy-include form."""
    import app.participant_app as pa

    assert ("WS", "/v1/workspaces/{workspace_id}/notify") in _route_signatures(pa.app)


def test_participant_app_pins_app_dsn_role():
    """PR final R3 (reviewer 1 F-1): the participant app refuses to boot when
    DATABASE_URL_APP carries a GT-capable role (legacy gt_admin, gt_reader,
    gt_author) or a user= identity override — the env-NAME check alone cannot
    catch a GT credential hidden under the allowed variable name."""
    code = """\
import sys
sys.path.insert(0, '.')
import os
os.environ["DATABASE_URL_APP"] = "postgresql+psycopg://gt_admin:real-pass@db.internal:5432/bughunt"
os.environ["JWT_SECRET"] = "prod-random-secret-" + "a" * 40
from fastapi.testclient import TestClient
import app.participant_app as pa
try:
    with TestClient(pa.app):
        pass
except RuntimeError as e:
    assert "Participant identity pinning failed" in str(e), str(e)
    assert "app_api" in str(e), str(e)
    print("REFUSED")
else:
    raise SystemExit("participant app booted on a GT-capable app DSN")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "REFUSED" in result.stdout


def test_participant_app_pins_app_dsn_identity_override():
    """PR final R3 (reviewer 1 F-1): a ?user= query parameter that would
    override the connect role is refused even when the userinfo role is
    correct (mirrors the evaluator/staff pins)."""
    code = """\
import sys
sys.path.insert(0, '.')
import os
os.environ["DATABASE_URL_APP"] = (
    "postgresql+psycopg://app_api:real-pass@db.internal:5432/bughunt?user=gt_admin"
)
os.environ["JWT_SECRET"] = "prod-random-secret-" + "a" * 40
from fastapi.testclient import TestClient
import app.participant_app as pa
try:
    with TestClient(pa.app):
        pass
except RuntimeError as e:
    assert "user=/username=" in str(e), str(e)
    print("REFUSED")
else:
    raise SystemExit("participant app booted on a user= identity override")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "REFUSED" in result.stdout


def test_staff_app_pins_app_dsn_role():
    """PR final R3 (reviewer 1 F-3): the staff app refuses to boot when its
    app-schema DSN is not the bounded admin_api role (a legacy gt_admin or
    evaluator_app credential under DATABASE_URL_APP must not boot silently),
    and accepts the pinned pair (admin_api app DSN + gt_author GT DSN)."""
    code = """\
import sys
sys.path.insert(0, '.')
import os
os.environ["DATABASE_URL_APP"] = "postgresql+psycopg://app_api:real-pass@db.internal:5432/bughunt"
os.environ["JWT_SECRET"] = "prod-random-secret-" + "a" * 40
from fastapi.testclient import TestClient
from app.staff_app import create_staff_app
try:
    with TestClient(create_staff_app()):
        pass
except RuntimeError as e:
    assert "Staff identity pinning failed" in str(e), str(e)
    assert "admin_api" in str(e), str(e)
    print("REFUSED")
else:
    raise SystemExit("staff app booted on a non-admin_api app DSN")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "REFUSED" in result.stdout


def test_staff_app_boots_on_pinned_role_pair():
    """PR final R3: the staff app boots cleanly on the pinned pair
    (admin_api app DSN + gt_author GT DSN) — the pin is a guard, not a
    deadlock (mirrors the participant production-boot proof)."""
    code = """\
import sys
sys.path.insert(0, '.')
import os
os.environ["DATABASE_URL_APP"] = "postgresql+psycopg://admin_api:prod-pass@db.internal:5432/bughunt"
os.environ["JWT_SECRET"] = "prod-random-secret-" + "a" * 40
from app.config_staff import StaffSettings
from fastapi.testclient import TestClient
from app.staff_app import create_staff_app
staff_settings = StaffSettings(
    database_url_gt="postgresql+psycopg://gt_author:prod-pass@db.internal:5432/bughunt"
)
with TestClient(create_staff_app(staff_settings)):
    pass
print("BOOTED")
"""
    result = _run(code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BOOTED" in result.stdout


def _bind_shared_test_gt_engine() -> None:
    """Bind the process-wide GT engine to the REAL test DSN before a
    worker.main()/evaluator_worker.main() call that would otherwise init it
    with a fake unreachable DSN (init_gt_engine is first-init-wins, so the
    fake would poison every later GT-needing test in the same process —
    REM-002 review M-6 test hygiene, found via test-file interleaving).
    Same DSN as conftest._gt_engine, so whichever runs first wins and the
    other becomes a no-op."""
    from app import db_gt

    db_gt.init_gt_engine(
        f"postgresql+psycopg://gt_author:gt_author_dev@127.0.0.1:"
        f"{os.environ.get('PGPORT', '5434')}/{os.environ.get('TEST_DB', 'bughunt_test')}"
        "?options=-c%20timezone%3DUTC",
        "bughunt-test",
    )


def test_legacy_worker_pins_gt_reader_role(monkeypatch):
    """PR final R3 (reviewer 1 F-2, D-004 amendment): the legacy worker.main()
    entrypoint refuses a GT DSN whose role is not gt_reader (muscle-memory
    `python worker.py` must not resurrect a broad-credential evaluator)."""
    import worker as worker_module

    class _FakeEvaluatorSettings:
        database_url_gt = "postgresql+psycopg://gt_admin:real-pass@db.internal:5432/bughunt"

    _bind_shared_test_gt_engine()
    # REM-002 review M-6: the app side is pinned too — pre-pin it to the
    # evaluator_app test DSN so the GT-side refusal is what is under test.
    monkeypatch.setattr(
        config.settings,
        "database_url_app",
        "postgresql+psycopg://evaluator_app:real-pass@db.internal:5432/bughunt",
        raising=False,
    )
    real_get = worker_module.get_evaluator_settings
    worker_module.get_evaluator_settings = lambda: _FakeEvaluatorSettings()
    try:
        with pytest.raises(SystemExit, match="Legacy evaluator identity pinning failed"):
            worker_module.main()
    finally:
        worker_module.get_evaluator_settings = real_get


def test_legacy_worker_pins_evaluator_app_role(monkeypatch):
    """REM-002 review M-6: the legacy entrypoint must refuse to run the job
    loop on a non-evaluator_app app DSN — in the STAFF environment
    DATABASE_URL_APP carries admin_api, and a muscle-memory `python worker.py`
    there would evaluate jobs as the over-privileged staff identity."""
    import worker as worker_module

    class _FakeEvaluatorSettings:
        database_url_gt = "postgresql+psycopg://gt_reader:real-pass@db.internal:5432/bughunt"

    _bind_shared_test_gt_engine()
    monkeypatch.setattr(
        config.settings,
        "database_url_app",
        "postgresql+psycopg://admin_api:real-pass@db.internal:5432/bughunt",
        raising=False,
    )
    real_get = worker_module.get_evaluator_settings
    worker_module.get_evaluator_settings = lambda: _FakeEvaluatorSettings()
    try:
        with pytest.raises(SystemExit, match=r"app DSN must use the evaluator_app role.*evaluator_worker"):
            worker_module.main()
    finally:
        worker_module.get_evaluator_settings = real_get


def test_legacy_worker_pins_gt_dsn_identity_override(monkeypatch):
    """PR final R3 (reviewer 1 F-2): worker.main() refuses a ?user= override
    even when the userinfo role is the pinned gt_reader."""
    import worker as worker_module

    class _FakeEvaluatorSettings:
        database_url_gt = "postgresql+psycopg://gt_reader:real-pass@db.internal:5432/bughunt?user=gt_admin"

    _bind_shared_test_gt_engine()
    monkeypatch.setattr(
        config.settings,
        "database_url_app",
        "postgresql+psycopg://evaluator_app:real-pass@db.internal:5432/bughunt",
        raising=False,
    )
    real_get = worker_module.get_evaluator_settings
    worker_module.get_evaluator_settings = lambda: _FakeEvaluatorSettings()
    try:
        with pytest.raises(SystemExit, match="user=/username="):
            worker_module.main()
    finally:
        worker_module.get_evaluator_settings = real_get


def test_staff_gt_engine_wiring_refuses_dev_credential_in_production(monkeypatch):
    """W1-R2-a MAJOR-1 (post-Wave 4 form): init_staff_gt_engine — the single
    GT wiring point every staff-process caller goes through — performs the
    DSN sentinel validation, so a production boot with the dev GT credential
    is refused. (The transitional combined shim was the second caller until
    Wave 4 deleted it; the guarantee now rests on the staff app alone.)"""
    from app.config import validate_gt_dsn_for_production
    from app.staff_app import init_staff_gt_engine

    monkeypatch.setattr(config.settings, "environment", "production", raising=False)
    try:
        import pytest as _pytest

        with _pytest.raises(RuntimeError, match="insecure GT configuration"):
            init_staff_gt_engine(
                "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt",
                application_name="bughunt-api",
            )
        # Sanity: the validator itself is the source of the refusal.
        assert validate_gt_dsn_for_production(
            "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt", process_name="x"
        )
    finally:
        monkeypatch.setattr(config.settings, "environment", "development", raising=False)


def test_evaluator_worker_validates_gt_dsn(monkeypatch):
    """W1-R2-a MAJOR-3 / W1-R2-b MINOR-1: the evaluator worker entrypoint
    refuses a production boot on the dev-only GT credential (worker.main
    validates before init_gt_engine)."""
    import worker as worker_module

    class _FakeEvaluatorSettings:
        database_url_gt = "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt"

    monkeypatch.setattr(config.settings, "environment", "production", raising=False)
    monkeypatch.setattr(worker_module, "get_evaluator_settings", lambda: _FakeEvaluatorSettings())
    # worker.main would run the whole job loop on success; SystemExit proves
    # the refusal happens before any loop/DB work starts.
    with pytest.raises(SystemExit, match="insecure GT configuration"):
        worker_module.main()


def test_forbidden_env_scan_uses_token_boundaries():
    """W1-R1-a MINOR-3/4, W1-R1-b MINOR-4: GROUND_TRUTH_* spellings are
    forbidden; innocent names containing the letters GT (PGTARGETSESSIONATTRS,
    TARGET, PGTZ) must NOT brick the participant boot."""
    from app.config import _forbidden_env_violations, is_forbidden_participant_env

    base = {"PATH": "/usr/bin", "HOME": "/root", "TARGET": "release", "PGTZ": "UTC", "PGTARGETSESSIONATTRS": "primary"}
    # The ambient pytest environment deliberately carries a harness secret
    # (conftest sets JWT_SECRET_STAFF so the staff fixtures can exercise key
    # separation exactly like production), so the fixture copies it with every
    # forbidden name scrubbed out — the same convention as the subprocess
    # launcher at the top of this file. What this test pins is the SCANNER's
    # token-boundary precision, not the ambient environment's purity; without
    # the scrub the copied harness secret would make the clean-env assertion
    # below fail for a reason unrelated to what it exists to prove.
    monkeypatch_env = {k: v for k, v in os.environ.items() if not is_forbidden_participant_env(k)}
    for name in ("TARGET", "PGTZ", "PGTARGETSESSIONATTRS"):
        monkeypatch_env.pop(name, None)
    monkeypatch_env.update(base)
    original = os.environ.copy()
    try:
        os.environ.clear()
        os.environ.update(monkeypatch_env)
        assert _forbidden_env_violations() == [], "innocent GT-letter variables must not be flagged"
        os.environ["GROUND_TRUTH_DB"] = "postgresql://x/y"
        os.environ["GT_URL"] = "postgresql://x/y"
        os.environ["SECRET_FOR_GT"] = "x"
        # Review-audit round 1 also forbids the staff signing root (the shared
        # Settings carries it, and the GT token-boundary scan cannot see it) —
        # pin its detection here explicitly, since the harness environment is
        # exactly the shape this check exists to catch: a staff root that
        # reached a participant-shaped environment.
        os.environ["JWT_SECRET_STAFF"] = "harness-value-never-a-real-secret"
        flagged = _forbidden_env_violations()
        assert any("GROUND_TRUTH_DB" in v for v in flagged)
        assert any("GT_URL" in v for v in flagged)
        assert any("SECRET_FOR_GT" in v for v in flagged)
        assert any("JWT_SECRET_STAFF" in v for v in flagged)
    finally:
        os.environ.clear()
        os.environ.update(original)


def test_evaluator_prefixed_modules_are_forbidden():
    """W1-R1-a MINOR-5: any app.evaluator* module in sys.modules is a
    participant startup violation (prefix match, not just exact names)."""
    import types

    from fastapi import FastAPI

    fake = types.ModuleType("app.evaluator_future_helper")
    try:
        sys.modules["app.evaluator_future_helper"] = fake
        # Module checks run when an app instance is passed (as the lifespan does).
        violations = config.validate_participant_startup(FastAPI())
        assert any("app.evaluator_future_helper" in v for v in violations)
    finally:
        sys.modules.pop("app.evaluator_future_helper", None)


def test_staff_app_refuses_dev_gt_credential_in_production(monkeypatch):
    """W1-R1-b MAJOR-3: a production staff app must refuse to boot on the
    dev-only GT DSN (sentinel check moved to the process-specific settings)."""
    from app.config import validate_gt_dsn_for_production

    monkeypatch.setattr(config.settings, "environment", "production", raising=False)
    try:
        violations = validate_gt_dsn_for_production(
            "postgresql+psycopg://gt_admin:gt_admin_dev@127.0.0.1:5434/bughunt", process_name="staff-api"
        )
        assert violations, "dev GT DSN must be refused in production"
        violations = validate_gt_dsn_for_production(
            "postgresql+psycopg://gt_author:prod-pass@db.internal:5432/bughunt", process_name="staff-api"
        )
        assert violations == [], f"legit production GT DSN refused: {violations}"
    finally:
        monkeypatch.setattr(config.settings, "environment", "development", raising=False)


# --- W23-R2-a M1 / W23-R2-b: evaluator identity pinning regression tests ----


def test_evaluator_pinning_rejects_wrong_app_role(monkeypatch):
    """The evaluator entrypoint must refuse a DATABASE_URL_APP whose role is
    not evaluator_app (e.g. the broad app_api credential)."""
    import evaluator_worker

    class _S:
        database_url_app = "postgresql+psycopg://app_api:pw@127.0.0.1:5499/bughunt"
        database_url_gt = "postgresql+psycopg://gt_reader:pw@127.0.0.1:5499/bughunt"

    # D-005 (resolved): the worker's own boot gate requires VERIFICATION_SECRET
    # before the identity pinning runs; satisfy it so THIS test still asserts
    # the pinning refusal (the secret gate has its own dedicated tests below).
    monkeypatch.setattr(evaluator_worker.shared_settings, "verification_secret", "x" * 48)
    # evaluator_worker imported the function into its own namespace — patch
    # THAT reference (patching the source module would not affect it).
    monkeypatch.setattr(evaluator_worker, "get_evaluator_settings", lambda: _S())
    with pytest.raises(SystemExit, match="identity pinning failed"):
        evaluator_worker.main()


def test_evaluator_pinning_rejects_identity_override_query(monkeypatch):
    """A ?user= query parameter overrides the psycopg connect role and would
    silently bypass pinning — such DSNs are rejected outright (W23-R2-a M1)."""
    from app.config import dsn_has_identity_override

    assert dsn_has_identity_override("postgresql://evaluator_app:pw@h/db?user=app_api")
    assert dsn_has_identity_override("postgresql://evaluator_app:pw@h/db?username=app_api")
    assert not dsn_has_identity_override("postgresql://evaluator_app:pw@h/db?options=-c%20timezone%3DUTC")
    assert not dsn_has_identity_override("postgresql://evaluator_app:pw@h/db")


def test_dsn_identity_override_rejects_options_role_tokens():
    """REM-002 review L-8 (+ reviewer follow-up): every spelling of a
    connect-time role override inside ?options is rejected — the short form
    (-c role=, incl. percent-encoded, glued, multi-space and case variants)
    and the libpq long form (--role=, reviewer-verified honored by the
    server) — while ordinary libpq options keep passing."""
    from app.config import dsn_has_identity_override

    for dsn in (
        "postgresql://evaluator_app:pw@h/db?options=-c role=app_api",
        "postgresql://evaluator_app:pw@h/db?options=-c%20role%3Dapp_api",
        "postgresql://evaluator_app:pw@h/db?options=-crole=app_api",
        "postgresql://evaluator_app:pw@h/db?options=-c  role=app_api",
        "postgresql://evaluator_app:pw@h/db?options=-c statement_timeout=30 -c role=app_api",
        "postgresql://evaluator_app:pw@h/db?options=--role=app_api",
        "postgresql://evaluator_app:pw@h/db?options=--role%3Dapp_api",
        "postgresql://evaluator_app:pw@h/db?OPTIONS=-C%20ROLE%3Dapp_api",
        "postgresql://evaluator_app:pw@h/db?options=-c ROLE=app_api",
    ):
        assert dsn_has_identity_override(dsn), f"role-override DSN must be rejected: {dsn}"
    for dsn in (
        "postgresql://evaluator_app:pw@h/db?options=-c%20timezone%3DUTC",
        "postgresql://evaluator_app:pw@h/db?options=-c statement_timeout=30000 -c lock_timeout=10000",
        "postgresql://evaluator_app:pw@h/db?sslmode=require",
        "postgresql://evaluator_app:pw@h/db",
    ):
        assert not dsn_has_identity_override(dsn), f"legitimate DSN must pass: {dsn}"


def test_evaluator_pinning_decodes_percent_encoded_roles():
    """A percent-encoded username must still compare equal to the pinned
    role (no false positives from encoding)."""
    from app.config import _dsn_role

    assert _dsn_role("postgresql+psycopg://evaluator%5Fapp:pw@h/db") == "evaluator_app"
    assert _dsn_role("postgresql+psycopg://app%5Fapi:pw@h/db") == "app_api"
    assert _dsn_role("not a url") == ""


# --- REM-002 review H-1/M-2: evaluator production boot + boot-time probes -----


def _worker_env(**extra: str) -> dict[str, str]:
    """An evaluator-worker-process environment (NOT participant-scrubbed):
    the worker legitimately carries both DSNs. Non-dev passwords and an
    unreachable port so the production sentinel checks pass and the boot
    reaches the engine probe instead of the DB. BUGHUNT_PROCESS is scrubbed
    so the subprocess's own entrypoint sets it (a marker leaked from the
    in-process pytest environment would change which secret floors the
    subprocess enforces — the worker sets "evaluator" itself at import)."""
    env = {k: v for k, v in os.environ.items() if k.upper() != "DATABASE_URL_APP" and k.upper() != "DATABASE_URL_GT"}
    env.update(
        {
            "DATABASE_URL_APP": "postgresql+psycopg://evaluator_app:not-a-dev-password@127.0.0.1:1/bughunt",
            "DATABASE_URL_GT": "postgresql+psycopg://gt_reader:not-a-dev-password@127.0.0.1:1/bughunt",
            "ENVIRONMENT": "production",
        }
    )
    env.pop("JWT_SECRET", None)
    env.pop("JWT_SECRET_STAFF", None)
    env.pop("BUGHUNT_PROCESS", None)
    env.update(extra)
    return env


def test_evaluator_worker_production_boot_requires_verification_secret():
    """D-005 (resolved) regression: the documented production worker env
    (DATABASE_URL_APP + DATABASE_URL_GT + ENVIRONMENT=production) minus
    VERIFICATION_SECRET refuses to boot. The gate that fires in production is
    the IMPORT-TIME shared config gate (every process writes or verifies
    receipt/flag/audit-chain material, so the verification root is required
    everywhere); the evaluator's own main() gate (below) is the belt that
    also covers development boots. JWT_SECRET is NOT part of the worker env
    at all anymore — the process marker set by the entrypoint exempts the
    worker from the shared JWT_SECRET floor (compose/systemd/.env templates
    require VERIFICATION_SECRET instead)."""
    result = _run("import evaluator_worker\nevaluator_worker.main()\n", env=_worker_env())
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "VERIFICATION_SECRET configuration is invalid for production" in combined, combined[-800:]
    # The failure is the import-time gate, before main() runs at all.
    assert "SystemExit" not in combined.split("ValueError")[0], combined[-800:]


def test_evaluator_worker_dev_boot_requires_verification_secret_at_its_own_gate(monkeypatch):
    """D-005 belt: in DEVELOPMENT the shared config gate does not run (the
    secret floors are production semantics), so the evaluator entrypoint
    carries its own fail-fast check — a dev worker without verification
    material refuses to boot instead of minting receipt codes under the
    development fallback root (run_dev.sh and compose both set the variable,
    so this only fires on hand-rolled launches)."""
    import evaluator_worker

    class _S:
        database_url_app = "postgresql+psycopg://evaluator_app:pw@127.0.0.1:1/bughunt"
        database_url_gt = "postgresql+psycopg://gt_reader:pw@127.0.0.1:1/bughunt"

    monkeypatch.setattr(evaluator_worker.shared_settings, "verification_secret", "")
    monkeypatch.setattr(evaluator_worker, "get_evaluator_settings", lambda: _S())
    with pytest.raises(SystemExit, match="VERIFICATION_SECRET is not configured") as excinfo:
        evaluator_worker.main()
    # The refusal names the retired variable too: an operator migrating a
    # pre-split env file learns JWT_SECRET is no longer the worker's secret.
    assert "JWT_SECRET is no longer part of this process's requirements" in str(excinfo.value)


def test_evaluator_worker_production_boot_with_verification_secret_reaches_engine_probe():
    """D-005/M-2: WITH VERIFICATION_SECRET (and NO JWT_SECRET at all — the
    worker env never carries the JWT root anymore) the production boot passes
    the config gate and the identity pinning, and dies at the boot-time engine
    PROBE (M-2) with a named-variable diagnostic — not per-job, not at a
    secret gate. Proves both that the shipped env shape boots past config and
    that a bad DB credential/host is a boot failure."""
    result = _run(
        "import evaluator_worker\nevaluator_worker.main()\n",
        env=_worker_env(VERIFICATION_SECRET="x" * 48),
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "VERIFICATION_SECRET is not configured" not in combined, combined[-800:]
    assert "identity pinning failed" not in combined, combined[-800:]
    assert "the app (evaluator_app) engine could not connect" in combined, combined[-800:]
    assert "DATABASE_URL_APP" in combined, combined[-800:]


def test_evaluator_worker_boot_probe_catches_bad_credentials():
    """REM-002 review M-2: a wrong password (engine builds lazily, connects
    never) must fail the BOOT via the SELECT 1 probe, not surface as a
    per-job failure with the process looking up to the supervisor."""
    import evaluator_worker
    from sqlalchemy import create_engine

    unreachable = create_engine("postgresql+psycopg://evaluator_app:pw@127.0.0.1:1/none")
    with pytest.raises(SystemExit, match=r"engine could not connect.*DATABASE_URL_APP"):
        evaluator_worker._probe_engine(unreachable, label="app (evaluator_app)", env_var="DATABASE_URL_APP")


# --- PR final review R1 NOTE-2: staff GT identity pinning regression tests ---


def test_staff_pinning_rejects_wrong_gt_role():
    """PR final review R1 NOTE-2: a wrong-but-present staff GT DSN (e.g. the
    over-privileged legacy gt_admin credential) must not boot silently — the
    staff GT DSN is pinned to gt_author in EVERY environment, mirroring the
    evaluator worker's pinning (development here, so the production sentinel
    is inert and only the pin can refuse)."""
    from app.staff_app import init_staff_gt_engine

    with pytest.raises(RuntimeError, match=r"Staff identity pinning failed.*gt_author"):
        init_staff_gt_engine("postgresql+psycopg://gt_admin:not-the-dev-password@127.0.0.1:5499/bughunt")


def test_staff_pinning_rejects_identity_override_query():
    """A ?user= query parameter overrides the psycopg connect role and would
    silently bypass staff pinning — rejected outright (W23-R2-a M1 pattern)."""
    from app.staff_app import init_staff_gt_engine

    with pytest.raises(RuntimeError, match="user=/username="):
        init_staff_gt_engine("postgresql+psycopg://gt_author:pw@127.0.0.1:5499/bughunt?user=gt_admin")


def test_staff_pinning_accepts_gt_author_and_initializes_engine(monkeypatch):
    """The pinned role initializes the GT engine through the single wiring
    point (engine creation stubbed so the test never mutates global state)."""
    import app.staff_app as staff_app_module
    from app.staff_app import init_staff_gt_engine

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(staff_app_module, "init_gt_engine", lambda url, name: calls.append((url, name)))

    assert init_staff_gt_engine("postgresql+psycopg://gt_author:pw@127.0.0.1:5499/bughunt") is True
    assert calls == [("postgresql+psycopg://gt_author:pw@127.0.0.1:5499/bughunt", "bughunt-staff-api")]


# --- REM-002 review H-6: evaluator write set derived from reachable SQL --------


def _evaluator_granted_tables() -> tuple[set[str], set[str], set[str]]:
    """Parse the evaluator_app write grants out of the bootstrap SQL.

    scripts/ci_bootstrap_db.sh is the single source of truth for grants (the
    block is byte-identical in scripts/dev_db.sh), so deriving the allowed
    write set here — instead of restating the hand list — means the check
    fails if a grant is REMOVED while worker-reachable code still writes the
    table, and (with the derivation below) if a worker-reachable module
    starts writing an ungranted table.
    """
    import re

    sql = (BACKEND.parent / "scripts" / "ci_bootstrap_db.sh").read_text(encoding="utf-8")
    insert: set[str] = set()
    update: set[str] = set()
    delete: set[str] = set()
    # GRANT <ops> ON TABLE <table list> TO evaluator_app;
    for ops, tables in re.findall(
        r"GRANT\s+((?:INSERT|UPDATE|DELETE)(?:\s*,\s*(?:INSERT|UPDATE|DELETE))*)\s+ON\s+TABLE\s+(.*?)\s+TO\s+evaluator_app\s*;",
        sql,
        re.DOTALL,
    ):
        names = {t.strip().removeprefix("app.") for t in tables.split(",") if t.strip()}
        if "INSERT" in ops:
            insert |= names
        if "UPDATE" in ops:
            update |= names
        if "DELETE" in ops:
            delete |= names
    # The audit-writers block grants INSERT on the audit schema to a role
    # list that includes evaluator_app (audit.entries is the only table).
    for ops, roles in re.findall(
        r"GRANT\s+((?:INSERT|UPDATE|DELETE)(?:\s*,\s*(?:INSERT|UPDATE|DELETE)|\s*,\s*SELECT)*)\s+ON\s+ALL\s+TABLES\s+IN\s+SCHEMA\s+audit\s+TO\s+([^;]+);",
        sql,
    ):
        if "INSERT" in ops and "evaluator_app" in roles:
            insert.add("audit.entries")
    return insert, update, delete


def _evaluator_reachable_sources() -> dict[str, str]:
    """Transitive import closure of the evaluator entrypoints (static AST).

    Starts from evaluator_worker.py and worker.py, resolves every import —
    module-level AND function-level, absolute `import x` / `from x import y`,
    `from pkg import submodule` AND relative `from . import y` (the app
    package's dominant style) — to files under backend/, and returns
    {module_name: source}. Third-party/stdlib modules resolve to no repo
    file and are skipped. The closure is the honest boundary of what the
    evaluator PROCESS can execute, so a handler module added later is
    covered without touching this test.

    Reviewer follow-up (H-6): the first version of this resolver followed
    only `node.module`, which resolved `from app import evaluator` to the
    empty app/__init__.py and skipped relative imports entirely — a 10-module
    closure that silently missed evaluator.py, scoring.py, flow.py,
    artifacts.py and the whole execution plane (the net was largely
    vacuous). Both forms are resolved now, and the caller asserts a closure
    floor so under-resolution fails loudly instead of passing green.
    """

    def _module_file(name: str) -> pathlib.Path | None:
        if name.startswith("app.") or name == "app":
            rel = name.replace(".", "/")
            for candidate in (BACKEND / f"{rel}.py", BACKEND / rel / "__init__.py"):
                if candidate.exists():
                    return candidate
        else:
            candidate = BACKEND / f"{name.split('.')[0]}.py"
            if candidate.exists():
                return candidate
        return None

    def _module_name_for(path: pathlib.Path) -> str:
        # Path-relative naming: nested packages keep their dotted prefix
        # (app/execution/control.py -> app.execution.control — a flat
        # app.{stem} collapsed the execution plane into app.control etc.
        # and broke both the closure names and relative-import resolution).
        rel = path.relative_to(BACKEND).with_suffix("")
        return ".".join(rel.parts)

    entrypoints = [BACKEND / "evaluator_worker.py", BACKEND / "worker.py"]
    seen: dict[str, str] = {}
    stack: list[tuple[str, pathlib.Path]] = [(_module_name_for(p), p) for p in entrypoints]
    while stack:
        name, path = stack.pop()
        if name in seen or not path.exists():
            continue
        source = path.read_text(encoding="utf-8")
        seen[name] = source
        # Relative imports resolve against the containing package. A plain
        # module app.execution.control lives IN app.execution; a package
        # __init__ (app/execution/__init__.py, module name app.execution) IS
        # the package itself, so `from . import practice` there means
        # app.execution.practice.
        package = name if path.name == "__init__.py" else (name.rsplit(".", 1)[0] if "." in name else "")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0:
                    # `from X import y` may import the submodule X.y (the
                    # app package's handler-registration idiom).
                    if node.module:
                        targets.append(node.module)
                        targets.extend(f"{node.module}.{alias.name}" for alias in node.names)
                    else:
                        targets.extend(alias.name for alias in node.names)
                else:
                    # Relative import: resolve against this module's package.
                    base_parts = package.split(".") if package else []
                    drop = node.level - 1
                    if drop > len(base_parts):
                        continue  # beyond top-level package: not resolvable here
                    base = ".".join(base_parts[: len(base_parts) - drop]) if base_parts else ""
                    prefix = f"{base}." if base else ""
                    if node.module:
                        targets.append(f"{prefix}{node.module}")
                        targets.extend(f"{prefix}{node.module}.{alias.name}" for alias in node.names)
                    else:
                        targets.extend(f"{prefix}{alias.name}" for alias in node.names)
            for target in targets:
                if not target:
                    continue
                file = _module_file(target)
                if file is not None:
                    stack.append((_module_name_for(file), file))
    return seen


def _is_package_module(name: str) -> bool:
    return (BACKEND / pathlib.Path(*name.split(".")) / "__init__.py").exists()


def _worker_call_graph_writes(sources: dict[str, str]) -> tuple[dict[tuple[str, str], str], set[str]]:
    """Derive the evaluator's ACTUAL write set from a static call graph.

    Returns ({(op, table) -> "module.function"}, covered_modules). Seeds:
    worker.run_loop and every @jobs.handler-decorated function in the closure
    (registry dispatch is dynamic, so every registered handler is an entry
    point). Edges: direct calls, imported-function calls and module-attribute
    calls (flow.get_pointer_for_update style), resolved through each module's
    import bindings (absolute, `from pkg import name`, and relative). SQL
    writes are extracted per reached function, so uncalled HTTP/staff-only
    functions in shared modules do not count (the raw module closure
    over-approximates: it flagged practice/control/workspace writes that only
    the HTTP routes or not-yet-wired functions perform).
    """
    import re as _re

    insert_re = _re.compile(r"\bINSERT\s+INTO\s+([a-zA-Z_][\w.]*)", _re.IGNORECASE)
    update_re = _re.compile(r"\bUPDATE\s+([a-zA-Z_][\w.]*)\s+SET\b", _re.IGNORECASE)
    delete_re = _re.compile(r"\bDELETE\s+FROM\s+([a-zA-Z_][\w.]*)", _re.IGNORECASE)

    functions: dict[str, dict[str, ast.AST]] = {}
    bindings: dict[str, dict[str, str]] = {}
    handler_functions: set[str] = set()

    for module, source in sources.items():
        tree = ast.parse(source)
        funcs: dict[str, ast.AST] = {}
        binds: dict[str, str] = {}
        package = module if _is_package_module(module) else (module.rsplit(".", 1)[0] if "." in module else "")

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs[node.name] = node
                if any(
                    (isinstance(d, ast.Call) and getattr(d.func, "id", "") == "handler")
                    or (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "handler")
                    or (isinstance(d, ast.Attribute) and d.attr == "handler")
                    for d in node.decorator_list
                ):
                    handler_functions.add(f"{module}.{node.name}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    binds[alias.asname or alias.name.split(".")[0]] = f"__module__{alias.name}"
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    local = alias.asname or alias.name
                    if node.level == 0:
                        base = node.module or ""
                    else:
                        parts = package.split(".") if package else []
                        drop = node.level - 1
                        if drop > len(parts):
                            continue
                        prefix = ".".join(parts[: len(parts) - drop]) if parts else ""
                        base = f"{prefix}.{node.module}" if (prefix and node.module) else (prefix or node.module or "")
                    if not base:
                        continue
                    binds[local] = f"__member__{base}.{alias.name}"
        functions[module] = funcs
        bindings[module] = binds

    def _resolve(call_name: str, module: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if "." in call_name:
            head, attr = call_name.split(".", 1)
            bind = bindings[module].get(head, "")
            if bind.startswith("__module__"):
                out.append((bind[len("__module__") :], attr))
            elif bind.startswith("__member__"):
                target = bind[len("__member__") :]
                if target in sources:
                    out.append((target, attr))
                else:
                    out.append((target.rsplit(".", 1)[0], target.rsplit(".", 1)[1]))
            return out
        bind = bindings[module].get(call_name, "")
        if bind.startswith("__module__"):
            return []
        if bind.startswith("__member__"):
            target = bind[len("__member__") :]
            out.append((target.rsplit(".", 1)[0], target.rsplit(".", 1)[1]))
            return out
        if call_name in functions.get(module, {}):
            out.append((module, call_name))
        return out

    seeds: set[tuple[str, str]] = {("worker", "run_loop")} | {
        tuple(h.rsplit(".", 1)) for h in handler_functions if h.rsplit(".", 1)[0] in sources
    }
    assert seeds, "no entry functions found (neither run_loop nor @handler functions)"

    writes: dict[tuple[str, str], str] = {}
    covered: set[str] = set()
    seen_funcs: set[tuple[str, str]] = set()
    work = sorted(seeds)
    while work:
        module, func = work.pop()
        if (module, func) in seen_funcs or module not in functions or func not in functions[module]:
            continue
        seen_funcs.add((module, func))
        covered.add(module)
        node = functions[module][func]
        label = f"{module}.{func}"
        for sub in ast.walk(node):
            value = None
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                value = sub.value
            elif isinstance(sub, ast.JoinedStr):
                value = "".join(
                    part.value for part in sub.values if isinstance(part, ast.Constant) and isinstance(part.value, str)
                )
            if value:
                for regex, op in ((insert_re, "INSERT"), (update_re, "UPDATE"), (delete_re, "DELETE")):
                    for m in regex.finditer(value):
                        table = m.group(1).strip()
                        if table.startswith("app."):
                            table = table[len("app.") :]
                        writes.setdefault((op, table), label)
            if isinstance(sub, ast.Call):
                if isinstance(sub.func, ast.Name):
                    work.extend(_resolve(sub.func.id, module))
                elif isinstance(sub.func, ast.Attribute) and isinstance(sub.func.value, ast.Name):
                    work.extend(_resolve(f"{sub.func.value.id}.{sub.func.attr}", module))
    return writes, covered


def test_evaluator_write_set_is_derived_from_reachable_sql():
    """REM-002 review H-6: the evaluator least-privilege write set must be
    DERIVED from the SQL the evaluator process can actually reach — the
    hand-maintained grant list bound the manifest direction only, so a new
    INSERT/UPDATE in a worker-reachable module on a table outside the grants
    passed the whole suite and failed only as a production
    InsufficientPrivilege during the live event.

    Static, no database: the granted set is parsed from the bootstrap SQL
    (the single source of truth) and the reachable set from the transitive
    import closure of the evaluator entrypoints. Belt to the braces: the
    closure must contain no router module (a router in the worker graph
    would drag participant-surface writes into this derivation).
    """

    granted_insert, granted_update, granted_delete = _evaluator_granted_tables()
    assert granted_insert and granted_update and granted_delete, (
        "failed to parse the evaluator grants from the bootstrap SQL"
    )

    sources = _evaluator_reachable_sources()
    assert sources, "evaluator import closure resolved to nothing (check the entrypoints)"

    # Closure floor (H-6 reviewer follow-up): the resolver once silently
    # under-resolved (only `node.module`, no relative imports) and the whole
    # check stayed green while missing every real handler module. If any of
    # these load-bearing modules drops out of the closure, the test fails
    # loudly instead of scanning a vacuous subset.
    closure_floor = {
        "worker",
        "app.evaluator",
        "app.evaluator_level",
        "app.scoring",
        "app.flow",
        "app.artifacts",
        "app.workspace",
        "app.workspace_submissions",
        "app.jobs",
        "app.level_submission",
        "app.audit",
        "app.execution.control",
        "app.execution.practice",
        "app.execution.judging",
    }
    missing_floor = sorted(closure_floor - sources.keys())
    assert not missing_floor, (
        f"the evaluator import closure lost module(s) {missing_floor} — the write-set "
        "derivation would be vacuous; fix the resolver in _evaluator_reachable_sources"
    )

    routers = sorted(name for name in sources if name.startswith("app.routers."))
    assert not routers, f"router module(s) reached from the evaluator entrypoints: {routers}"

    # Writes are derived from the worker's CALL GRAPH, not the raw module
    # closure: the closure over-approximates because shared modules
    # (app.workspace, app.execution.practice/control, app.execution.advisory)
    # carry HTTP/staff-only or not-yet-wired write functions the worker never
    # calls. Seeds: run_loop (both entrypoints run it) and every
    # @jobs.handler-registered function (registry dispatch is dynamic).
    writes, coverage = _worker_call_graph_writes(sources)
    assert coverage >= closure_floor, (
        f"the worker call graph only covered {sorted(coverage)} — expected at least the closure floor"
    )
    assert writes, "no writes derived from the worker call graph (the derivation is vacuous — check the extractors)"

    ungranted = {
        f"{op} {table} (worker-reachable via {origin})": None
        for (op, table), origin in sorted(writes.items())
        if (op == "INSERT" and table not in granted_insert)
        or (op == "UPDATE" and table not in granted_update)
        or (op == "DELETE" and table not in granted_delete)
    }
    assert not ungranted, (
        "worker-reachable SQL writes tables the evaluator_app role is NOT granted "
        "(extend the grant in scripts/ci_bootstrap_db.sh + scripts/dev_db.sh, or move the write):\n  "
        + "\n  ".join(ungranted)
    )


# --- REM-002 review M-1/M-3: staff boot probe + engine label -------------------


def test_staff_app_refuses_unreachable_gt_engine_in_production():
    """M-1: in production a wrong gt_author password (or unreachable GT host)
    must fail the BOOT — not pass /readyz and surface as 500s on the
    GT-authoring routes at first organizer use mid-event. The env is a valid
    production staff shape (admin_api app DSN, non-local profile/CORS) so the
    refusal comes from the GT boot probe specifically."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in {"DATABASE_URL_APP", "DATABASE_URL_GT", "PROFILE", "FRONTEND_ORIGIN"}
    }
    # The subprocess must declare its own process identity (a marker leaked
    # from the in-process pytest environment would skew the secret floors).
    env.pop("BUGHUNT_PROCESS", None)
    env.pop("JWT_SECRET_STAFF", None)
    env.update(
        {
            "DATABASE_URL_APP": "postgresql+psycopg://admin_api:real-pass@127.0.0.1:1/bughunt",
            "ENVIRONMENT": "production",
            "JWT_SECRET": "x" * 48,
            # PR-71 review F2/D-005: the production staff env carries its own
            # signing root (distinct from the participant root) and the shared
            # verification root — both validated staff-side at boot.
            "JWT_SECRET_STAFF": "y" * 48,
            "VERIFICATION_SECRET": "z" * 48,
            "PROFILE": "d1-free-vm",
            "FRONTEND_ORIGIN": "https://event.example.edu",
        }
    )
    code = """\
from fastapi.testclient import TestClient
from app.config_staff import StaffSettings
from app.staff_app import create_staff_app
try:
    with TestClient(create_staff_app(StaffSettings(
        database_url_gt="postgresql+psycopg://gt_author:real-pass@db.internal:5432/bughunt"))):
        pass
except RuntimeError as exc:
    assert "Refusing to start the staff API" in str(exc), exc
    assert "DATABASE_URL_GT" in str(exc), exc
    print("REFUSED")
else:
    raise SystemExit("staff app booted in production with an unreachable GT engine")
"""
    result = _run(code, env=env)
    assert "REFUSED" in result.stdout, result.stdout + result.stderr[-1200:]


def test_staff_lifespan_rebinds_app_engine_with_staff_label():
    """M-3: the staff lifespan rebinds the app-schema engine with its own
    pg_stat_activity label (AST pin, same pattern as the evaluator's
    init_gt_engine label test) — staff connections must be distinguishable
    from the participant API's in pg_stat_activity."""
    source = (BACKEND / "app" / "staff_app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "init_app_engine"
    ]
    assert calls, "staff_app.py never calls db.init_app_engine (M-3 regression)"
    labels = []
    for call in calls:
        labels.extend(a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
        labels.extend(kw.value.value for kw in call.keywords if isinstance(kw.value, ast.Constant))
    assert "bughunt-staff-api" in labels, f"staff app engine label missing: {labels}"
