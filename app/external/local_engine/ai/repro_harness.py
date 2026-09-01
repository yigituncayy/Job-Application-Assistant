"""Declarative, non-executable reproduction specs for source repair.

The model supplies JSON data only.  No model-authored Python is executed.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_SPEC_DEPTH = 6
MAX_ASSERTIONS = 12
MAX_STRING = 4000
SUPPORTED_KINDS = frozenset({"source_assertion", "ast_assertion"})
SUPPORTED_OPS = frozenset({"contains", "not_contains", "regex", "not_regex", "eq", "gte", "lte"})


class ReproSpecError(ValueError):
    pass


@dataclass(slots=True)
class ReproResult:
    passed: bool
    detail: str


def _bounded(value: Any, depth: int = 0) -> None:
    if depth > MAX_SPEC_DEPTH:
        raise ReproSpecError("reproduction spec is too deeply nested")
    if isinstance(value, str):
        if len(value) > MAX_STRING:
            raise ReproSpecError("reproduction string exceeds limit")
    elif isinstance(value, dict):
        if len(value) > 32:
            raise ReproSpecError("reproduction object exceeds limit")
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 120:
                raise ReproSpecError("invalid reproduction key")
            _bounded(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 32:
            raise ReproSpecError("reproduction list exceeds limit")
        for item in value:
            _bounded(item, depth + 1)
    elif value is not None and not isinstance(value, (bool, int, float)):
        raise ReproSpecError("reproduction spec must be JSON-safe")


def validate_repro_spec(spec: Any, *, eligible_paths: list[str]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ReproSpecError("reproduction must be an object")
    _bounded(spec)
    kind = str(spec.get("kind") or "")
    if kind not in SUPPORTED_KINDS:
        raise ReproSpecError(f"unsupported reproduction kind: {kind or '<empty>'}")
    path = str(spec.get("path") or "").replace("\\", "/").strip()
    if path not in set(eligible_paths):
        raise ReproSpecError("reproduction path is not an eligible patch target")
    assertions = spec.get("assertions")
    if not isinstance(assertions, list) or not assertions or len(assertions) > MAX_ASSERTIONS:
        raise ReproSpecError("reproduction assertions must be a bounded non-empty list")
    cleaned: list[dict[str, Any]] = []
    for assertion in assertions:
        if not isinstance(assertion, dict):
            raise ReproSpecError("malformed assertion")
        op = str(assertion.get("op") or "")
        if op not in SUPPORTED_OPS:
            raise ReproSpecError(f"unsupported assertion op: {op}")
        value = assertion.get("value")
        if isinstance(value, str) and len(value) > MAX_STRING:
            raise ReproSpecError("assertion value too large")
        cleaned.append({"op": op, "value": value, "query": str(assertion.get("query") or "")[:200]})
    return {"kind": kind, "path": path, "assertions": cleaned, "rationale": str(spec.get("rationale") or "")[:500]}


def _compare(actual: Any, op: str, expected: Any) -> bool:
    if op == "eq":
        return actual == expected
    if op in {"gte", "lte"}:
        try:
            left = float(actual)
            right = float(expected)
        except (TypeError, ValueError):
            return False
        return left >= right if op == "gte" else left <= right
    if op == "contains":
        return str(expected) in str(actual)
    if op == "not_contains":
        return str(expected) not in str(actual)
    if op == "regex":
        return re.search(str(expected), str(actual), flags=re.MULTILINE) is not None
    if op == "not_regex":
        return re.search(str(expected), str(actual), flags=re.MULTILINE) is None
    return False


def run_repro_spec(root: Path, spec: dict[str, Any]) -> ReproResult:
    path = root / spec["path"]
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        return ReproResult(False, f"cannot read target: {type(exc).__name__}")

    kind = spec["kind"]
    actuals: list[Any] = []
    if kind == "source_assertion":
        actuals = [source for _ in spec["assertions"]]
    elif kind == "ast_assertion":
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return ReproResult(False, f"syntax error: {exc.msg}")
        functions = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        classes = {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
        for assertion in spec["assertions"]:
            query = assertion.get("query") or ""
            if query == "function_count":
                actuals.append(len(functions))
            elif query == "class_count":
                actuals.append(len(classes))
            elif query == "functions":
                actuals.append("\n".join(sorted(functions)))
            elif query == "classes":
                actuals.append("\n".join(sorted(classes)))
            elif query == "imports":
                actuals.append("\n".join(sorted(imports)))
            else:
                return ReproResult(False, f"unsupported AST query: {query}")
    else:
        return ReproResult(False, "unsupported reproduction kind")

    for index, (assertion, actual) in enumerate(zip(spec["assertions"], actuals), start=1):
        try:
            ok = _compare(actual, assertion["op"], assertion.get("value"))
        except re.error:
            return ReproResult(False, f"assertion {index}: invalid regex")
        if not ok:
            return ReproResult(False, f"assertion {index} failed")
    return ReproResult(True, f"{len(spec['assertions'])} assertions passed")
