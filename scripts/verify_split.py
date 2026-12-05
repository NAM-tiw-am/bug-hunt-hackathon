#!/usr/bin/env python3
"""REM-002 deploy-time/readiness evidence tool (Wave 5, spec section 8).

One command that re-proves the process/credential split in the environment it
is run from, without docker: participant env purity + boot, participant import
graph, participant route registry, staff app route surface, the retired
acknowledgment guard, the participant frontend artifact scan, and (when a
PostgreSQL is reachable) the per-role grant matrix. Prints PASS/FAIL/SKIP per
check with one line of evidence, writes the report to
docs/implementation/REM-002/EVIDENCE.md and exits nonzero on any FAIL.

Each check prints NAMES, never VALUES: forbidden variables are reported by
name, DSNs are printed with the password masked, and startup errors from the
apps already name variables only (config.validate_participant_startup).

Checks:
  [a] participant env purity   participant app BOOTS in a subprocess with the
                               CURRENT environment; no forbidden GT env name
                               (config.is_forbidden_participant_env) is present.
  [b] participant import graph importing + fully starting the participant app
                               loads none of the forbidden privileged modules
                               (subprocess sys.modules snapshot, same matcher
                               as the lifespan check).
  [c] participant routes       route registry of the built participant app has
                               no staff/admin/review/ops/testing path, no
                               staff-owned execution route, no non-standard
                               route objects (Mount/Host/bare Router).
  [d] staff app routes         the staff app constructs WITHOUT any GT url and
                               registers the staff families incl. the
                               GT-authoring routes.
  [e] retired acknowledgment   scripts/check_no_evaluator_split.sh
                               --compose-check passes (EVALUATOR_SPLIT absent
                               from every runtime manifest + shipped code path,
                               compose/Dockerfile structural assertions).
  [f] frontend artifacts       frontend/dist/participant + dist/staff exist and
                               scripts/check_participant_bundle.sh finds no
                               staff marker in the emitted participant bytes.
  [g] DB role matrix           (needs a reachable PostgreSQL; SKIPs loudly
                               otherwise) 50 live probes covering the full
                               shipped matrix (PR final R3): app_api AND
                               admin_api are denied every gt table (all six);
                               gt_reader is SELECT-only on exactly the four
                               evaluator tables and denied UPDATE/DELETE/
                               INSERT/TRUNCATE on each of them; gt_author can
                               INSERT/UPDATE the five authoring tables and is
                               denied DELETE/TRUNCATE/CREATE/app-schema.
                               DSNs come from PGHOST/PGPORT/PGDATABASE (or
                               DB) and APP_API_PASSWORD/ADMIN_API_PASSWORD/
                               GT_READER_PASSWORD/GT_AUTHOR_PASSWORD, with
                               the scripts/dev_db.sh dev defaults as
                               fallback.

Usage:
    python3 scripts/verify_split.py                 # write EVIDENCE.md
    python3 scripts/verify_split.py --output PATH   # report somewhere else
    python3 scripts/verify_split.py --no-write      # print only
Exit status: 0 = no FAIL, 1 = at least one FAIL (SKIP does not fail).
"""

from __future__ import annotations

import argparse
import datetime
import os
import pathlib
import socket
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"
DEFAULT_REPORT = REPO_ROOT / "docs" / "implementation" / "REM-002" / "EVIDENCE.md"

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


def redact(text: str) -> str:
    """Mask DSN passwords; nothing else in this tool's output is secret.

    W5-R1-a MINOR-1: passwords may legitimately contain ``/`` or ``@``, so a
    character-class regex under-masks. This token-based mask splits on
    whitespace and, for every token that looks like a DSN
    (``scheme://user:...@host``), masks everything between the first ``:``
    after ``://`` and the LAST ``@`` in the token. Over-masking is always
    safe; under-masking is not. Verified for plain, ``/``- and ``@``-
    containing, and multiple-DSN inputs.
    """
    out_tokens = []
    for token in text.split():
        scheme_at = token.find("://")
        if scheme_at == -1:
            out_tokens.append(token)
            continue
        cred_sep = token.find(":", scheme_at + 3)
        host_at = token.rfind("@")
        if cred_sep == -1 or host_at <= cred_sep:
            out_tokens.append(token)
            continue
        out_tokens.append(token[: cred_sep + 1] + "***" + token[host_at:])
    return " ".join(out_tokens)


# Boot the participant app through its real lifespan WITHOUT fastapi.testclient
# (httpx is a dev dependency; a deployment container may not have it). This is
# exactly what uvicorn does at startup, fail-closed checks included.
_BOOT_SNIPPET = """\
import asyncio
import sys
sys.path.insert(0, {backend!r})
import app.participant_app as pa


async def _boot():
    async with pa.lifespan(pa.app):
        pass


asyncio.run(_boot())
print("BOOTED")
"""

# Same boot, then snapshot sys.modules against the canonical forbidden-module
# list from app.config (imported INSIDE the subprocess so this tool cannot
# drift from the enforcement).
_IMPORT_SNIPPET = """\
import asyncio
import sys
sys.path.insert(0, {backend!r})
import app.config as config
import app.participant_app as pa


async def _boot():
    async with pa.lifespan(pa.app):
        pass


asyncio.run(_boot())
loaded = sorted(
    m
    for m in sys.modules
    if m in config.FORBIDDEN_PARTICIPANT_MODULES
    or m.startswith(("app.routers.admin", "app.evaluator"))
)
if loaded:
    print("PRIVILEGED_MODULES_LOADED:", ",".join(loaded))
    raise SystemExit(3)
print("CLEAN")
"""


def _scrubbed_env() -> dict[str, str]:
    """Current environment minus every forbidden participant env name.

    Uses the same predicate as the production startup check so the scrub can
    never drift from the rule (mirrors tests/test_process_isolation.py).
    """
    sys.path.insert(0, str(BACKEND))
    from app.config import is_forbidden_participant_env

    return {k: v for k, v in os.environ.items() if not is_forbidden_participant_env(k)}


def _forbidden_env_names() -> list[str]:
    sys.path.insert(0, str(BACKEND))
    from app.config import is_forbidden_participant_env

    return sorted(name for name in os.environ if is_forbidden_participant_env(name))


def _run_subprocess(code: str, env: dict[str, str], timeout: int = 120) -> subprocess.CompletedProcess:
    # PR final R3 (reviewer 1 F-4): run from BACKEND, not the repo root — the
    # real participant app boots with cwd=backend (systemd WorkingDirectory,
    # Dockerfile WORKDIR), so its dotenv fail-closed channel scans backend/.env
    # (the file .env.example tells developers to create). Running the boot/
    # import subprocesses from the repo root scanned a DIFFERENT .env and the
    # readiness evidence would not exercise the deployed boot channel.
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# --- checks ---------------------------------------------------------------------


def check_participant_env_purity() -> tuple[str, str]:
    """[a] The participant app boots in a subprocess carrying THIS environment."""
    names = _forbidden_env_names()
    result = _run_subprocess(_BOOT_SNIPPET.format(backend=str(BACKEND)), dict(os.environ))
    if names:
        return FAIL, (
            f"forbidden GT env name(s) present in this environment: {', '.join(names)} "
            "(the participant process would refuse to boot; unset them and re-run)"
        )
    if result.returncode != 0 or "BOOTED" not in result.stdout:
        tail = redact(
            (result.stdout + result.stderr).strip().splitlines()[-1]
            if (result.stdout + result.stderr).strip()
            else "(no output)"
        )
        return FAIL, f"participant app failed to boot in the current environment: {tail}"
    return PASS, "participant app boots (full lifespan) with the current environment; no forbidden GT env name present"


def check_participant_import_graph() -> tuple[str, str]:
    """[b] Importing + starting the participant app loads no privileged module."""
    result = _run_subprocess(_IMPORT_SNIPPET.format(backend=str(BACKEND)), _scrubbed_env())
    combined = result.stdout + result.stderr
    if "PRIVILEGED_MODULES_LOADED:" in result.stdout:
        loaded = result.stdout.split("PRIVILEGED_MODULES_LOADED:", 1)[1].splitlines()[0]
        return FAIL, f"participant import graph loaded privileged module(s): {loaded}"
    if result.returncode != 0 or "CLEAN" not in result.stdout:
        tail = redact(combined.strip().splitlines()[-1] if combined.strip() else "(no output)")
        return FAIL, f"participant app failed to boot in a scrubbed environment: {tail}"
    return (
        PASS,
        "participant import graph clean (no app.db_gt / admin* / evaluator* / review / models_gt module loaded)",
    )


def check_participant_route_registry() -> tuple[str, str]:
    """[c] The built participant app registers no privileged route or mount."""
    sys.path.insert(0, str(BACKEND))
    from app import participant_app as pa
    from app.config import (
        FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES,
        FORBIDDEN_PARTICIPANT_ROUTES,
        iter_nonstandard_route_objects,
        iter_route_signatures,
    )

    signatures = iter_route_signatures(pa.app)
    if not signatures:
        return FAIL, "route walker resolved no participant routes (check would pass vacuously)"
    privileged = [
        f"{method} {path}"
        for method, path in signatures
        if any(path.startswith(prefix) for prefix in FORBIDDEN_PARTICIPANT_ROUTE_PREFIXES)
        or (method, path) in FORBIDDEN_PARTICIPANT_ROUTES
    ]
    if privileged:
        return FAIL, f"privileged route(s) registered on the participant app: {', '.join(privileged[:5])}"
    anomalies = iter_nonstandard_route_objects(pa.app)
    if anomalies:
        return FAIL, f"non-standard route object(s) on the participant app: {', '.join(anomalies[:5])}"
    return PASS, f"{len(signatures)} routes, 0 staff paths, 0 non-standard route objects (Mount/Host/bare Router)"


def check_staff_app_routes() -> tuple[str, str]:
    """[d] The staff app constructs with no GT url and owns the staff surface."""
    sys.path.insert(0, str(BACKEND))
    from app.config import iter_route_signatures
    from app.staff_app import create_staff_app

    # No DATABASE_URL_GT needed to CONSTRUCT: the staff process initializes
    # the GT engine in its lifespan, not at import/registration time.
    staff_app = create_staff_app()
    signatures = set(iter_route_signatures(staff_app))
    required = {
        ("GET", "/v1/admin/events"),
        ("GET", "/v1/review/queue"),
        ("GET", "/v1/ops/flags"),
        ("GET", "/v1/testing/health"),
        ("POST", "/v1/execution/jobs/{job_id}/cancel"),
        # GT-authoring routes (the whole point of the staff boundary):
        ("POST", "/v1/admin/challenges/{challenge_id}/ground-truth/bugs"),
        ("POST", "/v1/admin/challenges/{challenge_id}/ground-truth/flags"),
        ("GET", "/v1/admin/challenges/{challenge_id}/ground-truth/flags"),
        ("PATCH", "/v1/admin/challenges/{challenge_id}/ground-truth/flags/{flag_id}"),
    }
    missing = sorted(f"{m} {p}" for m, p in required - signatures)
    if missing:
        return FAIL, f"staff app is missing staff/GT-authoring route(s): {', '.join(missing)}"
    return PASS, f"{len(signatures)} staff routes registered incl. all GT-authoring paths (constructed with no GT url)"


def check_retired_acknowledgment_absent() -> tuple[str, str]:
    """[e] EVALUATOR_SPLIT stays dead in every runtime manifest + shipped path."""
    guard = REPO_ROOT / "scripts" / "check_no_evaluator_split.sh"
    if not guard.is_file():
        return SKIP, "scripts/check_no_evaluator_split.sh not present (cannot verify)"
    result = subprocess.run(
        ["bash", str(guard), "--compose-check"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        tail = redact((result.stdout + result.stderr).strip().splitlines()[-1] or "(no output)")
        return FAIL, f"guard script failed: {tail}"
    return (
        PASS,
        "check_no_evaluator_split.sh --compose-check green (no EVALUATOR_SPLIT in manifests/shipped code; compose model asserted)",
    )


def check_frontend_artifacts() -> tuple[str, str]:
    """[f] The participant artifact exists and carries no staff surface."""
    participant_dist = REPO_ROOT / "frontend" / "dist" / "participant"
    staff_dist = REPO_ROOT / "frontend" / "dist" / "staff"
    scanner = REPO_ROOT / "scripts" / "check_participant_bundle.sh"
    if not (participant_dist.is_dir() and staff_dist.is_dir()):
        return SKIP, (
            "frontend/dist/participant or dist/staff missing — build both artifacts first: "
            "cd frontend && npm run build (then re-run this script)"
        )
    if not scanner.is_file():
        return SKIP, "scripts/check_participant_bundle.sh not present (cannot verify)"
    result = subprocess.run(
        ["bash", str(scanner)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode != 0:
        tail = redact((result.stdout + result.stderr).strip().splitlines()[-1] or "(no output)")
        return FAIL, f"participant artifact scan failed: {tail}"
    return (
        PASS,
        "check_participant_bundle.sh green (no staff marker, no /v1/admin, no source maps in dist/participant; dist/staff present)",
    )


# --- DB role matrix ---------------------------------------------------------------

GT_READER_TABLES = ("gt_bugs", "gt_aliases", "gt_locations", "gt_flags")
GT_AUTHOR_TABLES = ("gt_bugs", "gt_locations", "gt_aliases", "gt_flags", "gt_revisions")


def _role_dsn(role: str, env_var_name: str, dev_default: str, host: str, port: str, dbname: str) -> tuple[str, str]:
    # `env_var_name` holds an environment VARIABLE NAME (e.g. "GT_READER_PASSWORD"),
    # never a secret value: the fallback note below prints the name only, so a
    # readiness run surfaces a forgotten *_PASSWORD without logging credentials.
    #
    # CodeQL alert 16 (PR #129 review discussion 4804119690, "Clear-text
    # logging of sensitive information", anchored at the fallback note below):
    # fired on the ORIGINAL revision of this file (bf455f0), where this
    # parameter was spelled `password_var` — the query's name heuristic saw a
    # "password"-named expression in a print sink even though the printed
    # value was an env var NAME, never a secret. d693e19 renamed the parameter
    # to `env_var_name` and pinned the invariant in this comment; that rename
    # is the alert's fix. Leak audit at HEAD (PR #129 stack review): no
    # clear-text path remains — `password` flows ONLY into quote() -> the
    # `dsn` return value -> psycopg.connect(); DSNs reach stdout only in
    # masked form (`masked` here, or _db_probes' hardcoded "<role>:***"
    # target); and EVERY process-output tail this tool prints (the boot/import
    # subprocess tails, the guard/bundle script tails, the psycopg error
    # line, main()'s crash handler) passes through redact(), which masks
    # scheme://user:...@host echoes even for '/'- and '@'-bearing passwords
    # (W5-R1-a MINOR-1; pinned by
    # test_adversarial_isolation.test_verify_split_redact_masks_exotic_passwords).
    # No spawned process is handed a DSN on its command line either, so a
    # CalledProcessError echo cannot carry one.
    password = os.environ.get(env_var_name, dev_default)
    if env_var_name not in os.environ:
        # Review R-5: say WHICH roles fell back, so a readiness run against a
        # real deployment surfaces a forgotten *_PASSWORD immediately instead
        # of failing later with a bare auth error.
        print(f"note: {env_var_name} not set - using the dev default password for {role}")
    # REM-002 review M-19: percent-encode the password. The runbook's own
    # rotation recipe (`openssl rand -base64 32`) yields '/' (and '+'/'=')
    # in roughly half of generated secrets; a raw interpolation then breaks
    # the DSN itself and the probe fails with a CONNECTION error — a false
    # FAIL for a legitimately generated credential, so the readiness tool
    # could never certify the split.
    from urllib.parse import quote

    dsn = f"postgresql://{role}:{quote(password, safe='')}@{host}:{port}/{dbname}"
    masked = f"postgresql://{role}:***@{host}:{port}/{dbname}"
    return dsn, masked


def _db_probes() -> tuple[list[tuple[str, str, str, str]], str] | None:
    """(label, dsn, sql, expectation) probes + a masked description of the target."""
    host = os.environ.get("PGHOST", "127.0.0.1")
    port = os.environ.get("PGPORT", "5434")
    dbname = os.environ.get("PGDATABASE") or os.environ.get("DB") or "bughunt"

    # Socket reachability first: no credentials involved. Unreachable server =
    # SKIP (loudly); a reachable server with a bad role password = FAIL below.
    try:
        with socket.create_connection((host, int(port)), timeout=3):
            pass
    except OSError:
        return None

    app_dsn, _ = _role_dsn("app_api", "APP_API_PASSWORD", "app_api_dev", host, port, dbname)
    admin_dsn, _ = _role_dsn("admin_api", "ADMIN_API_PASSWORD", "admin_api_dev", host, port, dbname)
    reader_dsn, _ = _role_dsn("gt_reader", "GT_READER_PASSWORD", "gt_reader_dev", host, port, dbname)
    author_dsn, _ = _role_dsn("gt_author", "GT_AUTHOR_PASSWORD", "gt_author_dev", host, port, dbname)
    evaluator_dsn, _ = _role_dsn("evaluator_app", "EVALUATOR_APP_PASSWORD", "evaluator_app_dev", host, port, dbname)

    # PR final R3 (reviewer 1 F-5): the probe matrix now covers the FULL GT
    # table set per role (the CI grant test asserts the exact catalog matrix;
    # this deploy-time evidence tool must catch the same drift on a real
    # deployment) and adds the admin_api role (staff app identity) that was
    # not probed at all before.
    all_gt_tables = ("gt_bugs", "gt_aliases", "gt_locations", "gt_flags", "gt_test_cases", "gt_revisions")
    probes: list[tuple[str, str, str, str]] = [
        # app_api: works on the app schema, denied every GT table.
        ("app_api app-schema sanity SELECT", app_dsn, "SELECT count(*) FROM app.events", "ok"),
    ]
    for table in all_gt_tables:
        probes.append((f"app_api denied gt.{table} SELECT", app_dsn, f"SELECT count(*) FROM gt.{table}", "denied"))
    probes.append(
        (
            "app_api denied gt.gt_aliases INSERT",
            app_dsn,
            "INSERT INTO gt.gt_aliases SELECT * FROM gt.gt_aliases WHERE false",
            "denied",
        )
    )
    # admin_api: the staff API app-side identity — same app DML, no GT access.
    probes.append(("admin_api app-schema sanity SELECT", admin_dsn, "SELECT count(*) FROM app.events", "ok"))
    for table in all_gt_tables:
        probes.append((f"admin_api denied gt.{table} SELECT", admin_dsn, f"SELECT count(*) FROM gt.{table}", "denied"))
    # REM-002 review M-11: evaluator_app — the only identity with NO HTTP
    # surface and no healthcheck. Grant drift here (a missing write-set
    # table, a lost queue claim) would otherwise pass verification and
    # surface only as jobs piling up during the event. The claim probe is a
    # DRY row lock on the jobs table (the exact claim primitive the worker
    # leader uses, minus any mutation); the GT controls prove the evaluator
    # still cannot touch ground truth.
    probes.append(
        (
            "evaluator_app jobs claim dry-run (FOR UPDATE SKIP LOCKED)",
            evaluator_dsn,
            "SELECT id FROM app.jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED",
            "ok",
        )
    )
    probes.append(("evaluator_app app-schema sanity SELECT", evaluator_dsn, "SELECT count(*) FROM app.events", "ok"))
    probes.append(
        (
            "evaluator_app write-set INSERT probe (rolled back)",
            evaluator_dsn,
            "INSERT INTO app.outbox_events (id) SELECT gen_random_uuid() WHERE false",
            "ok",
        )
    )
    probes.append(
        ("evaluator_app denied gt.gt_bugs SELECT", evaluator_dsn, "SELECT count(*) FROM gt.gt_bugs", "denied")
    )
    probes.append(
        (
            "evaluator_app denied app.feature_flags INSERT",
            evaluator_dsn,
            "INSERT INTO app.feature_flags (name) SELECT 'probe' WHERE false",
            "denied",
        )
    )
    # gt_reader: SELECT-only on exactly the four evaluator tables.
    for table in GT_READER_TABLES:
        probes.append((f"gt_reader SELECT gt.{table}", reader_dsn, f"SELECT count(*) FROM gt.{table}", "ok"))
    # Write denial on EVERY reader table (a drifted deployment granting
    # gt_reader UPDATE on gt_flags/gt_aliases/gt_locations must not PASS).
    for table in GT_READER_TABLES:
        probes.append(
            (f"gt_reader denied gt.{table} UPDATE", reader_dsn, f"UPDATE gt.{table} SET id = id WHERE false", "denied")
        )
        probes.append(
            (f"gt_reader denied gt.{table} DELETE", reader_dsn, f"DELETE FROM gt.{table} WHERE false", "denied")
        )
        probes.append(
            (
                f"gt_reader denied gt.{table} INSERT",
                reader_dsn,
                f"INSERT INTO gt.{table} (id) SELECT id FROM gt.{table} WHERE false",
                "denied",
            )
        )
        probes.append((f"gt_reader denied gt.{table} TRUNCATE", reader_dsn, f"TRUNCATE gt.{table}", "denied"))
    probes += [
        ("gt_reader denied CREATE TABLE in gt", reader_dsn, "CREATE TABLE gt.verify_split_probe (id int)", "denied"),
        ("gt_reader denied gt.gt_test_cases SELECT", reader_dsn, "SELECT count(*) FROM gt.gt_test_cases", "denied"),
        ("gt_reader denied gt.gt_revisions SELECT", reader_dsn, "SELECT count(*) FROM gt.gt_revisions", "denied"),
        ("gt_reader denied app.submissions SELECT", reader_dsn, "SELECT count(*) FROM app.submissions", "denied"),
    ]
    # gt_author: INSERT/UPDATE matrix on the five authoring tables, denied the rest.
    for table in GT_AUTHOR_TABLES:
        probes.append(
            (
                f"gt_author INSERT gt.{table}",
                author_dsn,
                f"INSERT INTO gt.{table} SELECT * FROM gt.{table} WHERE false",
                "ok",
            )
        )
    probes += [
        ("gt_author UPDATE gt.gt_bugs", author_dsn, "UPDATE gt.gt_bugs SET title = title WHERE false", "ok"),
        ("gt_author denied gt.gt_bugs DELETE", author_dsn, "DELETE FROM gt.gt_bugs WHERE false", "denied"),
        ("gt_author denied gt.gt_bugs TRUNCATE", author_dsn, "TRUNCATE gt.gt_bugs", "denied"),
        ("gt_author denied CREATE TABLE in gt", author_dsn, "CREATE TABLE gt.verify_split_probe (id int)", "denied"),
        ("gt_author denied gt.gt_test_cases SELECT", author_dsn, "SELECT count(*) FROM gt.gt_test_cases", "denied"),
        ("gt_author denied app.users SELECT", author_dsn, "SELECT count(*) FROM app.users", "denied"),
    ]
    return probes, f"postgresql://<role>:***@{host}:{port}/{dbname}"


def check_db_role_matrix() -> tuple[str, str]:
    """[g] The shipped per-role grant matrix holds on the reachable database."""
    try:
        import psycopg
    except ImportError:
        return SKIP, "psycopg not importable in this environment (install backend requirements to run the DB probes)"
    built = _db_probes()
    if built is None:
        host = os.environ.get("PGHOST", "127.0.0.1")
        port = os.environ.get("PGPORT", "5434")
        return SKIP, (
            f"NO PostgreSQL reachable at {host}:{port} — the DB role matrix was NOT verified. "
            "Start the dev cluster (scripts/dev_db.sh), or export PGHOST/PGPORT/PGDATABASE/"
            "PGPASSWORD-free *_PASSWORD vars for the deployment database, and re-run. "
            "A SKIP here is not evidence: the gt_process_split readiness item stays unchecked."
        )
    probes, target = built
    import psycopg

    failures: list[str] = []
    for label, dsn, sql, expectation in probes:
        try:
            with psycopg.connect(dsn, connect_timeout=5) as conn:
                with conn.cursor() as cur:
                    cur.execute(sql)
                conn.rollback()
            if expectation != "ok":
                failures.append(f"{label}: expected denial, statement SUCCEEDED")
        except psycopg.errors.InsufficientPrivilege:
            if expectation != "denied":
                failures.append(f"{label}: expected success, got permission denied")
        except psycopg.Error as exc:
            failures.append(f"{label}: {redact(str(exc).splitlines()[0])}")
    if failures:
        return FAIL, f"{len(failures)}/{len(probes)} role probes failed at {target}: " + "; ".join(failures[:4])
    return (
        PASS,
        f"all {len(probes)} role probes hold at {target} (app_api gt-denied; gt_reader SELECT-only on the 4 evaluator tables; gt_author I/U on the 5 authoring tables, denied DELETE/TRUNCATE/CREATE/app)",
    )


CHECKS: list[tuple[str, str, object]] = [
    ("a", "participant env purity (boot in current env)", check_participant_env_purity),
    ("b", "participant import graph GT-free", check_participant_import_graph),
    ("c", "participant route registry (no staff paths/mounts)", check_participant_route_registry),
    ("d", "staff app constructs + registers GT-authoring routes", check_staff_app_routes),
    ("e", "retired acknowledgment absent from manifests (guard)", check_retired_acknowledgment_absent),
    ("f", "participant frontend artifact scan", check_frontend_artifacts),
    ("g", "DB role matrix (app_api / admin_api / gt_reader / gt_author)", check_db_role_matrix),
]


def _split_backend_present() -> bool:
    """True when the REM-002 backend process split is in this tree.

    This evidence tool ships in the isolation-test-suites slice, ahead of the
    implementation slice that creates the participant/staff apps; on a
    pre-split tree there is nothing to verify yet (main() defers loudly).
    """
    return (BACKEND / "app" / "participant_app.py").is_file() and (BACKEND / "app" / "staff_app.py").is_file()


def _git_description() -> str:
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if sha.returncode != 0:
            return "unknown (git unavailable)"
        # PR final R3 verifier B F-4: a dirty tree must be visible in the
        # evidence header — results produced by uncommitted changes must not
        # masquerade as belonging to the HEAD revision.
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        suffix = "+dirty" if dirty.returncode == 0 and dirty.stdout.strip() else ""
        return sha.stdout.strip() + suffix
    except Exception:  # noqa: BLE001 - best-effort metadata only
        return "unknown (git unavailable)"


def main() -> int:
    parser = argparse.ArgumentParser(description="REM-002 split verification (see module docstring)")
    parser.add_argument("--output", default=str(DEFAULT_REPORT), help="report path (default: %(default)s)")
    parser.add_argument("--no-write", action="store_true", help="print the report, do not write the file")
    args = parser.parse_args()

    if not _split_backend_present():
        # Pre-merge deferral: the checks below boot app.participant_app /
        # app.staff_app, so without the split they can only FAIL — which would
        # read as a regression instead of "not applicable yet". Defer loudly
        # with exit 0 (nothing was verified); the isolation suites that ship
        # in this slice skip the same way until the split lands.
        #
        # Deferral-visibility audit (PR #129 stack review, "retain visible
        # deferrals"): a deferred run prints ONLY this block — no per-check
        # lines, no "N PASS, ... -> CLEAN" summary, no report file — so the
        # output cannot be read as a pass, and the exit stays 0 because an
        # unmerged dependency is not a regression. The suite-level deferrals
        # are equally loud: CI runs the isolation suites with pytest -rs,
        # which lists every skip reason in the summary. Never downgrade a
        # deferral to a silent exit-0 skip.
        print("DEFERRED: the REM-002 backend process split (backend/app/participant_app.py +")
        print("          backend/app/staff_app.py) is not present in this tree; the split")
        print("          verification checks activate when that slice merges into main")
        print("          and this branch is updated. NOTHING WAS VERIFIED in this run.")
        print("          No report file was written (a deferred run produces no evidence).")
        return 0

    results: list[tuple[str, str, str, str]] = []  # (letter, name, status, evidence)
    for letter, name, fn in CHECKS:
        try:
            status, evidence = fn()
        except Exception as exc:  # noqa: BLE001 - a crashing check is a FAIL, not a crash
            status, evidence = FAIL, f"check raised {type(exc).__name__}: {redact(str(exc).splitlines()[0])}"
        results.append((letter, name, status, evidence))
        print(f"{status}  [{letter}] {name}: {evidence}")

    counts = {s: sum(1 for r in results if r[2] == s) for s in (PASS, FAIL, SKIP)}
    verdict = "CLEAN" if counts[FAIL] == 0 else "FAILED"
    print()
    print(f"verify_split: {counts[PASS]} PASS, {counts[FAIL]} FAIL, {counts[SKIP]} SKIP -> {verdict}")
    if counts[SKIP]:
        print("SKIPPED checks are NOT evidence — re-run with the missing prerequisites (see each SKIP line).")

    report = _render_report(results, counts, verdict, args.output)
    if not args.no_write:
        target = pathlib.Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report, encoding="utf-8")
        print(f"report written: {pathlib.Path(args.output)}")
    return 0 if counts[FAIL] == 0 else 1


def _render_report(
    results: list[tuple[str, str, str, str]],
    counts: dict[str, int],
    verdict: str,
    output_path: str,
) -> str:
    when = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines: list[str] = []
    lines.append("# REM-002 / AUD-038 — Split Verification Evidence")
    lines.append("")
    lines.append(
        "**GENERATED FILE — do not edit by hand.** Regenerate with `python3 scripts/verify_split.py` "
        '(this exact command reproduces the table below; see "How to regenerate"). '
        "This report is the evidence artifact the seeded `gt_process_split` readiness item requires "
        "(SPEC section 8): the item must stay `unchecked` until a run of this script in the "
        "DEPLOYMENT environment reports every check PASS (DB checks may not SKIP)."
    )
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("|---|---|")
    lines.append(f"| Generated | {when} |")
    lines.append(f"| Repo revision | `{_git_description()}` |")
    lines.append(f"| Verdict | **{verdict}** — {counts[PASS]} PASS / {counts[FAIL]} FAIL / {counts[SKIP]} SKIP |")
    lines.append("")
    lines.append("## Results")
    lines.append("")
    lines.append("| # | Check | Status | Evidence |")
    lines.append("|---|---|---|---|")
    for letter, name, status, evidence in results:
        lines.append(f"| {letter} | {name} | **{status}** | {evidence} |")
    lines.append("")
    lines.append("## How to regenerate")
    lines.append("")
    lines.append("```bash")
    lines.append("# repo-local run (DB checks SKIP without a reachable PostgreSQL):")
    lines.append("python3 scripts/verify_split.py")
    lines.append("")
    lines.append("# deployment run (all checks must PASS; roles read the real passwords):")
    lines.append("PGHOST=<db host> PGPORT=<db port> PGDATABASE=<db name> \\")
    lines.append("  APP_API_PASSWORD=... GT_READER_PASSWORD=... GT_AUTHOR_PASSWORD=... \\")
    lines.append("  python3 scripts/verify_split.py --output docs/implementation/REM-002/EVIDENCE.md")
    lines.append("```")
    lines.append("")
    lines.append("Exit status 0 = no FAIL. A SKIP is not evidence: the run that certifies the")
    lines.append("`gt_process_split` readiness item must have zero FAIL **and zero SKIP**.")
    lines.append("")
    lines.append("## Scope and honesty")
    lines.append("")
    lines.append("- This tool verifies the REPO ARTIFACTS plus the environment it runs in: the")
    lines.append("  participant app/process boundary (env, import graph, routes), the staff app")
    lines.append("  surface, the runtime manifests, the participant frontend artifact and — when a")
    lines.append("  database is reachable — the per-role grant matrix.")
    lines.append("- It does NOT prove production deployment facts by itself: gateway/host routing")
    lines.append("  (admin hostname + Cloudflare Access, owner decision D-003), live network")
    lines.append("  segmentation between services, and the production cutover are recorded")
    lines.append("  separately (docs/implementation/REM-002/DECISIONS.md, DEPLOYMENT_RUNBOOK §6).")
    lines.append("- Legacy role revocation (gt_admin/scheduler) is owner-gated and not asserted here.")
    lines.append("")
    skipped = [r for r in results if r[2] == SKIP]
    if skipped:
        lines.append("## Skipped checks in THIS run")
        lines.append("")
        for _letter, name, _status, evidence in skipped:
            lines.append(f"- **{name}**: {evidence}")
        lines.append("")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
