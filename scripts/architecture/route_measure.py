#!/usr/bin/env python3
"""route_measure.py  -  editor-route bundle outside-judge harness (§20.2).

Parses the built Vite manifest, inspects entry/shared/editor-route/language
chunk/CSS/font/worker assets, computes per-asset raw / gzip-9 / Brotli-11
bytes, classifies origins, and evaluates the §20.2 predicates:

- incremental editor plus one language <= 250 KiB compressed;
- total cold required assets <= 2 MiB/client;
- 100% of required assets from the VPS;
- zero unrequested language/worker fetches;
- zero captured runtime errors;
- no in-browser CRDT dependency on the route (manifest scan for yjs /
  y-codemirror / y-indexeddb  -  any hit fails the run).

The budget predicates run on Brotli-11 bytes when the ``brotli`` module is
available and on gzip-9 bytes otherwise; ``compression_basis`` always states
the basis the arithmetic actually used. The result envelope carries
``set_digests.route_set_sha256``: a sha256 over the sorted measured route set.

CLI (§20.2): --frontend-dist --manifest --url --browser {chrome,edge,firefox}
--cache {cold,warm} --out [--errors-json capture.json] [--operator <id>]

A browser driver is not required: runtime evidence (observed requests,
transferred bytes, captured runtime errors) is read from an optional JSON
capture file passed via --errors-json.  Missing capture is recorded and the
capture-dependent predicates fail (missing evidence is a failure, §17.1).
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evidence
from evidence import EvidenceRun, finish

try:  # brotli is optional at runtime; the fallback is recorded, not silent
    import brotli  # type: ignore[import-untyped]

    BROTLI_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only on minimal images
    brotli = None
    BROTLI_AVAILABLE = False

CRDT_PACKAGES = ("yjs", "y-codemirror", "y-indexeddb", "y-protocols", "y-websocket", "lib0")
FONT_EXTENSIONS = (".woff2", ".woff", ".ttf", ".otf")
CSS_URL_PATTERN = re.compile(rb"""url\(\s*["']?([^"')]+)["']?\s*\)""")
CSS_IMPORT_PATTERN = re.compile(rb"""@import\s+url\(\s*["']?([^"')]+)["']?\s*\)""")
JS_FETCH_PATTERN = re.compile(rb"""(?:fetch|import)\(\s*["'](https?://[^"']+)["']""")
JS_WORKER_PATTERN = re.compile(rb"""new\s+Worker\(\s*["'](https?://[^"']+)["']""")
HTML_REF_PATTERN = re.compile(rb"""(?:src|href)=["'](https?://[^"']+)["']""")
LANGUAGE_NAME_PATTERN = re.compile(r"(?:^|[-_./])(?:language|lang)(?:[-_.]|[a-z]|$)", re.IGNORECASE)
KNOWN_LANGUAGE_TOKENS = (
    "javascript",
    "typescript",
    "python",
    "cpp",
    "rust",
    "go",
    "java",
    "kotlin",
    "swift",
    "php",
    "ruby",
    "sql",
    "shell",
    "bash",
    "html",
    "json",
    "markdown",
    "xml",
    "yaml",
    "toml",
    "graphql",
    "dart",
    "scala",
    "haskell",
    "lua",
    "perl",
    "lezer",
)
WORKER_PATTERN = re.compile(r"worker", re.IGNORECASE)

GATE_EDITOR_BUDGET = "ROUTE_EDITOR_BUDGET"
GATE_COLD_BUDGET = "ROUTE_COLD_BUDGET"
GATE_ORIGIN_VPS = "ROUTE_ORIGIN_VPS"
GATE_UNREQUESTED_FETCHES = "ROUTE_NO_UNREQUESTED_FETCHES"
GATE_RUNTIME_ERRORS = "ROUTE_NO_RUNTIME_ERRORS"
GATE_NO_CRDT = "ROUTE_NO_CRDT"


def gzip9_bytes(data: bytes) -> int:
    return len(gzip.compress(data, compresslevel=9, mtime=0))


def brotli11_bytes(data: bytes) -> int | None:
    if not BROTLI_AVAILABLE:
        return None
    return len(brotli.compress(data, quality=11))  # type: ignore[union-attr]


def compressed_size(data: bytes) -> tuple[int, int | None]:
    """(gzip-9 bytes, brotli-11 bytes or None). Predicate basis is gzip-9 when brotli is absent."""
    return gzip9_bytes(data), brotli11_bytes(data)


def classify_chunk(key: str, meta: dict[str, Any]) -> str:
    """Manifest classification heuristic (documented; names come from the built bundle)."""
    haystack = " ".join([key, str(meta.get("file", "")), str(meta.get("src", ""))]).lower()
    if meta.get("isEntry") and "editor" not in haystack:
        return "entry"
    if WORKER_PATTERN.search(haystack):
        return "worker"
    if LANGUAGE_NAME_PATTERN.search(haystack) or (
        any(tok in haystack for tok in KNOWN_LANGUAGE_TOKENS) and "codemirror" in haystack
    ):
        return "language"
    if "editor" in haystack:
        return "editor"
    if meta.get("isEntry"):
        return "entry"
    return "shared" if meta.get("imports") or meta.get("isDynamicEntry") else "other"


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def build_graph(manifest: dict[str, Any]) -> dict[str, list[str]]:
    return {key: list(meta.get("imports", [])) + list(meta.get("dynamicImports", [])) for key, meta in manifest.items()}


def closure(graph: dict[str, list[str]], start: str) -> set[str]:
    """All chunks reachable from ``start`` through static + dynamic imports."""
    seen: set[str] = set()
    stack = [start]
    while stack:
        key = stack.pop()
        if key in seen or key not in graph:
            continue
        seen.add(key)
        stack.extend(graph[key])
    return seen


def static_closure(static_graph: dict[str, list[str]], start: str) -> set[str]:
    """Chunks reachable through static imports only."""
    seen: set[str] = set()
    stack = [start]
    while stack:
        key = stack.pop()
        if key in seen or key not in static_graph:
            continue
        seen.add(key)
        stack.extend(static_graph[key])
    return seen


def resolve_asset(dist: Path, ref: str) -> Path | None:
    """Resolve an asset reference from CSS/HTML against the dist root."""
    ref = ref.strip().decode("utf-8", "replace") if isinstance(ref, bytes) else str(ref)
    ref = ref.lstrip("/")
    candidates = [dist / ref, dist / "assets" / ref]
    for cand in candidates:
        if cand.is_file():
            return cand
    match = re.search(r"[A-Za-z0-9._-]+\.(?:woff2?|ttf|otf)$", ref)
    if match:
        hits = list(dist.rglob(match.group(0)))
        if hits:
            return hits[0]
    return None


def scan_absolute_fetch_urls(data: bytes) -> list[str]:
    """Absolute URLs at actual fetch sites (css url(), @import, fetch/import(), new Worker())."""
    found: list[str] = []
    for pattern in (CSS_IMPORT_PATTERN, CSS_URL_PATTERN, JS_FETCH_PATTERN, JS_WORKER_PATTERN, HTML_REF_PATTERN):
        for match in pattern.findall(data):
            url = match.decode("utf-8", "replace") if isinstance(match, bytes) else str(match)
            if url.startswith(("http://", "https://")):
                found.append(url)
    return found


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return parts.netloc.lower()


def measure_asset(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    gz, br = compressed_size(data)
    return {
        "file": str(path),
        "raw_bytes": len(data),
        "gzip9_bytes": gz,
        "brotli11_bytes": br,
    }


def predicate_basis_bytes(data: bytes) -> int:
    """Compressed size on the recorded predicate basis (F3c): Brotli-11 bytes
    when the brotli module is available, gzip-9 bytes otherwise. The basis the
    budgets actually used is stated in ``compression_basis``  -  the label must
    never claim brotli-11 while the arithmetic ran on gzip-9 (or vice versa)."""
    gz, br = compressed_size(data)
    return br if br is not None else gz


def route_set_digest(assets: list[dict[str, Any]]) -> str:
    """F3a: sha256 over the sorted route set actually measured  -  one
    ``key|file|category|raw_bytes`` line per measured asset, so the digest
    changes whenever the measured set changes."""
    lines = sorted(f"{a.get('key')}|{a.get('file')}|{a.get('category')}|{a.get('raw_bytes')}" for a in assets)
    return evidence.bytes_sha256("\n".join(lines).encode("utf-8"))


# ---------------------------------------------------------------------------
# Predicates (§20.2 verbatim)
# ---------------------------------------------------------------------------


def predicate_editor_budget(per_language: dict[str, int], budget_bytes: int) -> tuple[bool, str]:
    """Incremental editor plus one language <= 250 KiB compressed (checked for every language)."""
    over = {lang: total for lang, total in per_language.items() if total > budget_bytes}
    if not per_language:
        return False, "no language chunks classified in the manifest"
    if over:
        return False, f"languages over {budget_bytes}B compressed: {over}"
    worst = max(per_language.values())
    return True, f"editor + every single language <= {budget_bytes}B (worst {worst}B)"


def predicate_cold_budget(cold_bytes: int, budget_bytes: int) -> tuple[bool, str]:
    """Total cold required assets <= 2 MiB/client compressed."""
    if cold_bytes > budget_bytes:
        return False, f"cold required {cold_bytes}B > {budget_bytes}B ({cold_bytes - budget_bytes}B over)"
    return True, f"cold required {cold_bytes}B <= {budget_bytes}B"


def predicate_no_crdt(hits: list[dict[str, str]]) -> tuple[bool, str]:
    """No in-browser CRDT dependency on the route (yjs / y-codemirror / y-indexeddb / ...)."""
    if hits:
        return False, "CRDT package references found: " + "; ".join(
            f"{h['package']} in {h['where']}" for h in hits[:10]
        )
    return True, "no yjs/y-codemirror/y-indexeddb/y-protocols/y-websocket/lib0 references on the route"


def predicate_origin_vps(non_vps_origins: list[str], capture_origins: list[str] | None) -> tuple[bool, str]:
    """100% of required assets from the VPS."""
    all_origins = list(dict.fromkeys(non_vps_origins + (capture_origins or [])))
    if all_origins:
        return False, f"non-VPS origins detected: {sorted(set(all_origins))}"
    if capture_origins is None:
        return (
            False,
            "no runtime capture provided; static fetch-site scan found no non-VPS origin but runtime proof is missing",
        )
    return True, "all fetch-site URLs and captured requests resolve to the VPS origin"


def predicate_no_unrequested_fetches(
    language_fetches: list[str], worker_fetches: list[str], built_language_files: set[str], built_worker_files: set[str]
) -> tuple[bool, str]:
    """Zero unrequested language/worker fetches (one language; only built workers)."""
    problems = []
    distinct_languages = {f for f in language_fetches if f in built_language_files}
    if len(distinct_languages) > 1:
        problems.append(
            f"{len(distinct_languages)} language assets fetched (route must load exactly one): {sorted(distinct_languages)}"
        )
    unbuilt_language = [f for f in language_fetches if f not in built_language_files]
    if unbuilt_language:
        problems.append(f"language fetches not in the built manifest: {unbuilt_language}")
    unbuilt_worker = [f for f in worker_fetches if f not in built_worker_files]
    if unbuilt_worker:
        problems.append(f"worker fetches not in the built manifest: {unbuilt_worker}")
    if problems:
        return False, "; ".join(problems)
    return True, (
        f"{len(set(language_fetches))} language fetch(es) and {len(set(worker_fetches))} worker fetch(es), all built assets, single language"
    )


def predicate_zero_runtime_errors(runtime_errors: list[dict[str, Any]], capture_provided: bool) -> tuple[bool, str]:
    """Zero captured runtime errors."""
    if not capture_provided:
        return False, "no browser capture provided (--errors-json); zero-error claim unproven"
    if runtime_errors:
        return False, f"{len(runtime_errors)} runtime errors captured: {runtime_errors[:5]}"
    return True, "capture provided and contains zero runtime errors"


# ---------------------------------------------------------------------------
# Main measurement
# ---------------------------------------------------------------------------


def build_route_view(manifest: dict[str, Any], dist: Path) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Classify chunks, resolve CSS/font/worker assets, compute route closure sizes."""
    graph = {
        key: list(meta.get("imports", [])) + list(meta.get("dynamicImports", [])) for key, meta in manifest.items()
    }
    {key: list(meta.get("imports", [])) for key, meta in manifest.items()}

    entries = [key for key, meta in manifest.items() if meta.get("isEntry")]
    editor_keys = [k for k, meta in manifest.items() if classify_chunk(k, meta) == "editor"]
    editor_entry = next((k for k in entries if "editor" in k.lower()), None)
    editor_key = editor_entry or (editor_keys[0] if editor_keys else None)

    crdt_hits: list[dict[str, str]] = []
    manifest_text = json.dumps(manifest).lower()
    for pkg in CRDT_PACKAGES:
        if pkg in manifest_text:
            crdt_hits.append({"package": pkg, "where": "manifest"})

    problems: list[dict[str, str]] = []
    if editor_key is None:
        problems.append({"package": "editor-route", "where": "manifest: no editor chunk classified"})

    route_keys: set[str] = set()
    core_keys: set[str] = set()
    per_language: dict[str, int] = {}
    language_keys: list[str] = []
    worker_keys: list[str] = []
    cold_bytes = 0
    core_bytes = 0
    absolute_fetch_urls: list[str] = []

    def chunk_file(key: str) -> Path | None:
        meta = manifest.get(key, {})
        f = meta.get("file")
        return dist / str(f) if f else None

    def css_files(key: str) -> list[Path]:
        return [dist / c for c in manifest.get(key, {}).get("css", [])]

    if editor_key is not None:
        seen_assets: set[Path] = set()

        def add_bytes(path: Path | None) -> int:
            """Compressed size of a route asset on the recorded predicate basis;
            also scans CRDT refs and absolute fetch URLs."""
            if path is None or not path.is_file() or path in seen_assets:
                return 0
            seen_assets.add(path)
            data = path.read_bytes()
            lowered = data.lower()
            for pkg in CRDT_PACKAGES:
                if pkg.encode() in lowered or pkg in path.name.lower():
                    crdt_hits.append({"package": pkg, "where": path.name})
            for url in scan_absolute_fetch_urls(data):
                absolute_fetch_urls.append(url)
            return predicate_basis_bytes(data)

        route_keys = closure(graph, editor_key) | set(entries)
        for key in route_keys:
            if key != editor_key and classify_chunk(key, manifest.get(key, {})) == "language":
                language_keys.append(key)
            elif classify_chunk(key, manifest.get(key, {})) == "worker":
                worker_keys.append(key)
        # core = route minus language chunks (each language counts separately)
        core_keys = route_keys - set(language_keys)
        font_files: list[Path] = []
        for key in sorted(core_keys):
            for css_path in css_files(key):
                if css_path.is_file():
                    for ref in CSS_URL_PATTERN.findall(css_path.read_bytes()):
                        resolved = resolve_asset(dist, ref)
                        if resolved is None:
                            problems.append(
                                {
                                    "package": "asset-reference",
                                    "where": f"{css_path.name}: unresolved {ref.decode('utf-8', 'replace')!r}",
                                }
                            )
                        elif resolved.suffix.lower() in FONT_EXTENSIONS:
                            font_files.append(resolved)
        core_bytes = 0
        for key in sorted(core_keys):
            core_bytes += add_bytes(chunk_file(key))
            for css_path in css_files(key):
                core_bytes += add_bytes(css_path)
        for font_path in font_files:
            core_bytes += add_bytes(font_path)
        cold_bytes = core_bytes
        for lang in language_keys:
            lang_assets = (closure(graph, lang) - set(language_keys)) | {lang}
            lang_bytes = 0
            for key in sorted(lang_assets):
                lang_bytes += add_bytes(chunk_file(key))
                for css_path in css_files(key):
                    lang_bytes += add_bytes(css_path)
            per_language[lang] = core_bytes + lang_bytes
            cold_bytes = max(cold_bytes, core_bytes + lang_bytes)

    return {
        "editor_key": editor_key,
        "entries": entries,
        "route_keys": sorted(route_keys),
        "core_keys": sorted(core_keys),
        "language_keys": sorted(language_keys),
        "worker_keys": sorted(worker_keys),
        "core_compressed_bytes": core_bytes,
        "per_language_compressed_bytes": per_language,
        "cold_required_compressed_bytes": cold_bytes,
        "crdt_hits": crdt_hits,
        "absolute_fetch_site_urls": absolute_fetch_urls,
        "problems": problems,
    }, problems


def read_capture(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--frontend-dist", required=True, help="built frontend dist directory")
    parser.add_argument(
        "--manifest", required=True, help="built Vite manifest JSON (usually <dist>/.vite/manifest.json)"
    )
    parser.add_argument("--url", required=True, help="route URL under measurement, e.g. https://vps.example.com/editor")
    parser.add_argument("--browser", required=True, choices=("chrome", "edge", "firefox"))
    parser.add_argument("--cache", required=True, choices=("cold", "warm"))
    parser.add_argument("--errors-json", default=None, help="optional runtime capture: requests + runtime errors")
    parser.add_argument(
        "--operator",
        default=None,
        help="operator identity recorded on the §17.1 evidence run (default: harness-self when omitted)",
    )
    parser.add_argument(
        "--out", required=True, help="result JSON path; recommended docs/architecture-evidence/<run-id>/result.json"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # FINDING 6: --operator no longer defaults to the "unrecorded" sentinel (a
    # truthy value that silently bypassed the hard completeness check). An
    # omitted flag records the explicit harness-self identity instead, so the
    # evidence record documents the missing operator instead of hiding it.
    run = EvidenceRun(
        script="route_measure",
        run_id=evidence.new_run_id("route"),
        operator=args.operator or evidence.OPERATOR_HARNESS_SELF,
    )
    # F3a: populate the §17.1 run digests like every other harness (repo
    # architecture/code/config digests) - route_measure never called set_digests.
    run.set_digests(evidence.default_repo_digests(evidence.resolve_repo_root()))
    run.thresholds = {
        "incremental_editor_budget_bytes": evidence.THRESHOLDS["incremental_editor_budget_bytes"],
        "cold_assets_budget_bytes_per_client": evidence.THRESHOLDS["cold_assets_budget_bytes_per_client"],
    }
    run.browser_versions = {"requested": args.browser, "capture": None}
    dist = Path(args.frontend_dist)
    manifest_path = Path(args.manifest)
    vps_origin = origin_of(args.url)
    capture = None
    capture_provided = False

    try:
        manifest = load_manifest(manifest_path)
        run.editor_bundle_manifest = {"path": str(manifest_path), "chunks": len(manifest)}
    except (OSError, ValueError) as exc:
        run.evaluate_gate("INPUT_VALIDATION", "manifest_parsed", evidence.GATE_FAIL, f"manifest unreadable: {exc}")
        result = {"script": "route_measure", "run_id": run.run_id, "status": None, "gates": run.gates}
        # write_run finalizes the status into the result envelope before hashing (F3b)
        exit_code, paths = finish(run, result, Path(args.out))
        print(f"[route_measure] status={run.status} evidence={paths['evidence']}")
        return exit_code

    run.evaluate_gate("INPUT_VALIDATION", "manifest_parsed", evidence.GATE_PASS, f"{len(manifest)} chunks")

    if args.errors_json:
        try:
            capture = read_capture(Path(args.errors_json))
            capture_provided = True
            run.browser_versions["capture"] = capture.get("browser")
        except (OSError, ValueError) as exc:
            run.evaluate_gate("INPUT_VALIDATION", "capture_readable", evidence.GATE_FAIL, f"capture unreadable: {exc}")

    route_view, build_problems = build_route_view(manifest, dist)
    run.editor_bundle_manifest["route"] = {k: v for k, v in route_view.items() if k not in ("crdt_hits", "problems")}
    for problem in build_problems:
        run.evaluate_gate("INPUT_VALIDATION", "dist_consistent", evidence.GATE_FAIL, str(problem))
    if not build_problems:
        run.evaluate_gate(
            "INPUT_VALIDATION", "dist_consistent", evidence.GATE_PASS, "editor route, css, fonts resolved"
        )

    # -- per-asset table (§20.2 output) -------------------------------------
    assets: list[dict[str, Any]] = []
    requested_files: set[str] = set()
    language_fetches: list[str] = []
    worker_fetches: list[str] = []
    capture_origins: list[str] | None = None
    runtime_errors: list[dict[str, Any]] = []
    if capture:
        capture_provided = True
        capture_origins = []
        for req in capture.get("requests", []):
            url = req.get("url", "")
            if origin_of(url) != vps_origin:
                capture_origins = (capture_origins or []) + [origin_of(url)]
            path_tail = urlsplit(url).path.rsplit("/", 1)[-1]
            requested_files.add(path_tail)
            if LANGUAGE_NAME_PATTERN.search(path_tail):
                language_fetches.append(path_tail)
            if WORKER_PATTERN.search(path_tail):
                worker_fetches.append(path_tail)
        runtime_errors = capture.get("runtime_errors", [])
        run.measurements["observed_transfer_bytes"] = sum(
            int(r.get("transferred_bytes", 0)) for r in capture.get("requests", [])
        )

    language_files = set()
    worker_files = set()
    for key, meta in manifest.items():
        file_name = Path(str(meta.get("file", ""))).name
        category = classify_chunk(key, meta)
        fpath = dist / str(meta.get("file", "")) if meta.get("file") else None
        raw = fpath.stat().st_size if fpath and fpath.is_file() else None
        gz = br = None
        if fpath and fpath.is_file():
            gz, br = compressed_size(fpath.read_bytes())
        assets.append(
            {
                "key": key,
                "file": meta.get("file"),
                "category": category,
                "raw_bytes": raw,
                "gzip9_bytes": gz,
                "brotli11_bytes": br,
                "requested": file_name in requested_files if capture else None,
                "origin": vps_origin,
            }
        )
        if category == "language":
            language_files.add(file_name)
        if category == "worker":
            worker_files.add(file_name)
    run.measurements["assets"] = assets
    # F3a: digest of the route set actually measured, recorded on the run and
    # in the result envelope (sha256 over sorted key|file|category|raw_bytes
    # lines - changes whenever the measured set changes).
    route_digest = route_set_digest(assets)
    run.editor_bundle_manifest["route_set_sha256"] = route_digest

    # -- gates (§20.2 verbatim) ---------------------------------------------
    budget = evidence.THRESHOLDS["incremental_editor_budget_bytes"]
    ok, detail = predicate_editor_budget(route_view["per_language_compressed_bytes"], budget)
    run.evaluate_gate(
        GATE_EDITOR_BUDGET,
        "incremental_editor_plus_one_language",
        evidence.GATE_PASS if ok else evidence.GATE_FAIL,
        detail,
    )

    cold_budget = evidence.THRESHOLDS["cold_assets_budget_bytes_per_client"]
    ok, detail = predicate_cold_budget(route_view["cold_required_compressed_bytes"], cold_budget)
    run.evaluate_gate(
        GATE_COLD_BUDGET, "cold_required_assets_per_client", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )

    absolute_urls = route_view["absolute_fetch_site_urls"]
    static_origins = [origin_of(u) for u in absolute_urls if origin_of(u) != vps_origin]
    ok, detail = predicate_origin_vps(static_origins, capture_origins)
    run.evaluate_gate(
        GATE_ORIGIN_VPS, "all_required_assets_from_vps", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )

    ok, detail = predicate_no_unrequested_fetches(language_fetches, worker_fetches, language_files, worker_files)
    run.evaluate_gate(
        GATE_UNREQUESTED_FETCHES,
        "zero_unrequested_language_worker_fetches",
        evidence.GATE_PASS if ok else evidence.GATE_FAIL,
        detail
        if capture_provided
        else "no runtime capture provided; fetch behavior unproven" + (f"; static: {detail}" if not ok else ""),
    )
    if not capture_provided:
        run.gates[GATE_UNREQUESTED_FETCHES]["dimensions"]["zero_unrequested_language_worker_fetches"]["outcome"] = (
            evidence.GATE_FAIL
        )
        run.gates[GATE_UNREQUESTED_FETCHES]["passed"] = False

    ok, detail = predicate_zero_runtime_errors(runtime_errors, capture_provided)
    run.evaluate_gate(
        GATE_RUNTIME_ERRORS, "zero_captured_runtime_errors", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )

    ok, detail = predicate_no_crdt(route_view["crdt_hits"])
    run.evaluate_gate(
        GATE_NO_CRDT, "no_in_browser_crdt_dependency", evidence.GATE_PASS if ok else evidence.GATE_FAIL, detail
    )

    result = {
        "script": "route_measure",
        "run_id": run.run_id,
        "frontend_dist": args.frontend_dist,
        "manifest": args.manifest,
        "url": args.url,
        "browser": args.browser,
        "cache": args.cache,
        "brotli_available": BROTLI_AVAILABLE,
        # F3c: the label states the basis the budget predicates actually used:
        # Brotli-11 when the module is available, gzip-9 otherwise.
        "compression_basis": "brotli-11"
        if BROTLI_AVAILABLE
        else "gzip-9 fallback (brotli module unavailable; predicate computed on gzip-9)",
        "set_digests": {
            "route_set_sha256": route_digest,
            "basis": "sha256 over sorted 'key|file|category|raw_bytes' lines of the measured route set",
        },
        "editor_route": route_view["editor_key"],
        "route_chunks": route_view["route_keys"],
        "language_chunks": route_view["language_keys"],
        "worker_chunks": route_view["worker_keys"],
        "editor_core_compressed_bytes": route_view["core_compressed_bytes"],
        "per_language_compressed_bytes": route_view["per_language_compressed_bytes"],
        "cold_required_compressed_bytes": route_view["cold_required_compressed_bytes"],
        "budgets": {
            "incremental_editor_bytes": budget,
            "cold_required_bytes_per_client": cold_budget,
        },
        "assets": assets,
        "non_vps_origins": sorted(set(static_origins + (capture_origins or []))),
        "absolute_fetch_site_urls": absolute_urls,
        "runtime_errors": runtime_errors,
        "capture_provided": capture_provided,
        "language_fetches": language_fetches,
        "worker_fetches": worker_fetches,
        "crdt_hits": route_view["crdt_hits"],
        "gates": run.gates,
        "status": None,
    }
    out_path = Path(args.out)
    # write_run finalizes the status and injects it into the result envelope
    # BEFORE hashing result.json (F3b: the artifact hash never covers a stale
    # status) - no post-finish rewrite here.
    exit_code, paths = finish(run, result, out_path)
    print(f"[route_measure] status={run.status} evidence={paths['evidence']}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
