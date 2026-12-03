"""Import-boundary tests (AUD-017 / REM-050).

Dependency direction: domain modules (level_submission, review_decisions)
and the worker (auto_submit) must never import from ``app.routers``; the
HTTP router and the worker both import the shared flag contract and draft/
diff helpers from ``app.level_submission``, and both review decision call
sites (router + evaluator) use the single-sourced
``review_decisions.REVIEW_DECISION_OUTCOMES`` mapping.

Everything here AST-parses the source files; no module is imported or
executed, so the tests cannot be fooled by import-time side effects and do
not need a database.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"

# The domain modules and the worker that must stay router-free (AUD-017).
ROUTER_FREE_MODULES = ("level_submission.py", "review_decisions.py", "auto_submit.py")


def _parse(rel_path: str) -> ast.Module:
    source = (APP_DIR / rel_path).read_text(encoding="utf-8")
    return ast.parse(source, filename=rel_path)


def _resolved_imports(tree: ast.Module) -> list[tuple[str, int]]:
    """Every (module, level) pair imported by the parsed tree.

    ``level`` is the relative-import depth (0 for absolute imports), so
    callers can resolve the target module against the importer's package.
    """
    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append((alias.name, 0))
        elif isinstance(node, ast.ImportFrom):
            out.append((node.module or "", node.level))
    return out


def _imports_from(tree: ast.Module, target_suffix: str) -> set[str]:
    """Names imported via ``from ...<target_suffix> import ...`` (module
    suffix match on the resolved dotted path, e.g. app.review_decisions)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and (node.module == target_suffix or node.module.endswith("." + target_suffix)):
            names.update(alias.name for alias in node.names)
    return names


def _references(tree: ast.Module, name: str) -> bool:
    return any(isinstance(node, ast.Name) and node.id == name for node in ast.walk(tree))


def _defines(tree: ast.Module, name: str) -> bool:
    def _target_has_name(target: ast.expr) -> bool:
        return isinstance(target, ast.Name) and target.id == name

    top_level_definitions = (
        isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        for node in tree.body
    )
    assignments = (
        isinstance(node, (ast.Assign, ast.AnnAssign))
        and (
            _target_has_name(node.targets[0])
            if isinstance(node, ast.Assign)
            else _target_has_name(node.target)
        )
        for node in tree.body
    )
    return any(top_level_definitions) or any(assignments)


# --- boundary 1: no domain/worker module imports app.routers -------------------


def test_domain_and_worker_modules_do_not_import_routers():
    for rel in ROUTER_FREE_MODULES:
        tree = _parse(rel)
        for module, level in _resolved_imports(tree):
            # resolve relative imports against the importer's package
            # (level=1 -> app.<module>'s package 'app')
            resolved = module
            if level:
                assert level == 1, f"{rel}: unexpected relative depth {level}"
            assert not (resolved == "app.routers" or resolved.startswith("app.routers.") or resolved.endswith(".routers")), (
                f"{rel} imports {module!r}: domain/worker code must not depend on app.routers (AUD-017)"
            )


def test_auto_submit_imports_flag_contract_from_domain_module():
    """auto_submit must import the flag contract and draft/diff helpers from
    app.level_submission, not from routers.levels (REM-050)."""
    tree = _parse("auto_submit.py")
    names = _imports_from(tree, "level_submission")
    for required in ("MAX_LOCATIONS", "FlagIn", "_validate_flag", "_compute_diff_from_draft", "_stage_computed_diff"):
        assert required in names, f"auto_submit.py does not import {required} from app.level_submission"
    # and the old router import is gone entirely
    for module, _level in _resolved_imports(tree):
        assert "routers.levels" not in (module or ""), f"auto_submit.py still imports {module!r}"


def test_levels_router_imports_flag_contract_from_domain_module():
    """The HTTP router consumes the shared domain module (router -> domain
    direction) and no longer defines the moved contract locally."""
    tree = _parse("routers/levels.py")
    names = _imports_from(tree, "level_submission")
    for required in ("MAX_LOCATIONS", "FlagIn", "_validate_flag", "_compute_diff_from_draft", "_stage_computed_diff"):
        assert required in names, f"routers/levels.py does not import {required} from app.level_submission"
    for moved in ("FlagIn", "MAX_LOCATIONS", "_validate_flag", "_compute_diff_from_draft", "_stage_computed_diff"):
        assert not _defines(tree, moved), f"routers/levels.py still defines {moved} locally"


# --- boundary 2: review decision mapping is single-sourced ---------------------


def test_review_decisions_module_owns_the_mapping():
    tree = _parse("review_decisions.py")
    assert _defines(tree, "REVIEW_DECISION_OUTCOMES"), "review_decisions.py must own REVIEW_DECISION_OUTCOMES"
    assert _defines(tree, "LEGAL_REVIEW_DECISIONS"), "review_decisions.py must own LEGAL_REVIEW_DECISIONS"


def test_both_review_call_sites_use_the_shared_mapping():
    """record_decision (router) AND apply_review_outcome (evaluator) consume
    review_decisions.REVIEW_DECISION_OUTCOMES; neither keeps a local copy."""
    for rel in ("routers/review.py", "evaluator.py"):
        tree = _parse(rel)
        imported = _imports_from(tree, "review_decisions")
        assert "REVIEW_DECISION_OUTCOMES" in imported, f"{rel} does not import REVIEW_DECISION_OUTCOMES"
        assert _references(tree, "REVIEW_DECISION_OUTCOMES"), f"{rel} never uses REVIEW_DECISION_OUTCOMES"
    router_tree = _parse("routers/review.py")
    assert not _defines(router_tree, "REVIEW_DECISION_OUTCOMES")
    evaluator_tree = _parse("evaluator.py")
    assert not _defines(evaluator_tree, "REVIEW_DECISION_OUTCOMES")


def test_decision_pattern_is_built_from_the_legal_set():
    """DecisionIn's regex must be generated from LEGAL_REVIEW_DECISIONS so the
    legal set cannot drift from the validation pattern."""
    source = (APP_DIR / "routers" / "review.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    decision_in = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "DecisionIn"
    )
    pattern_assign = None
    for node in decision_in.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "decision":
            pattern_assign = node.value
    assert pattern_assign is not None, "DecisionIn.decision has no annotated assignment"
    joined = ast.unparse(pattern_assign)
    assert "LEGAL_REVIEW_DECISIONS" in joined, f"DecisionIn pattern is not derived from the legal set: {joined}"


# --- boundary 3: the auto-submit diff call carries every argument --------------


def test_auto_submit_diff_call_passes_event_id():
    """Regression for the latent AUD-017 finding: _auto_payload_for called
    _compute_diff_from_draft with 4 of its 5 positional parameters (missing
    event_id), so every Level 3/4 deadline auto-submit raised TypeError and
    dead-lettered. The call must pass exactly (session, user_id, event_id,
    level_no, challenge_version_id)."""
    tree = _parse("auto_submit.py")
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_compute_diff_from_draft"
    ]
    assert calls, "auto_submit.py never calls _compute_diff_from_draft"
    for call in calls:
        assert not call.keywords, "unexpected keyword arguments in _compute_diff_from_draft call"
        assert len(call.args) == 5, (
            "_compute_diff_from_draft takes (session, user_id, event_id, level_no, challenge_version_id); "
            f"auto_submit.py passes {len(call.args)} argument(s) — the event_id drop dead-letters L3/4 auto-submits"
        )
