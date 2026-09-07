"""Nothing in the engine may read a name that was never bound.

WHY THIS TEST EXISTS.

Splitting a 1072-line ``run()`` into phases moved variable assignments out of
the loop while leaving readers of those variables behind.  Python does not
notice: a function body compiles fine with a name that is never assigned, and
the NameError only arrives when that branch is reached -- on a live employer's
application form, three minutes into a run, with the tab already open.

The whole suite stayed green through two such breaks.  It cannot catch them,
because it does not drive a browser, and the branches in question only run
against a real page.

So this walks every function in the engine and checks, statically, that each
name it loads is bound SOMEWHERE it could come from: a parameter, an assignment
in the same function, a comprehension or ``with``/``except``/``for`` target, an
enclosing function, the module, or a builtin.  It is deliberately permissive
about everything else -- it is not a type checker and not a style gate. It
answers exactly one question, and it is the question that shipped a bug.
"""

from __future__ import annotations

import ast
import builtins
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "app" / "external" / "local_engine"

BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__"}


def _bound_names(node: ast.AST) -> set[str]:
    """Every name this scope binds, without descending into nested scopes."""
    bound: set[str] = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        args = node.args
        for group in (args.posonlyargs, args.args, args.kwonlyargs):
            bound.update(a.arg for a in group)
        if args.vararg:
            bound.add(args.vararg.arg)
        if args.kwarg:
            bound.add(args.kwarg.arg)

    def walk(inner: ast.AST) -> None:
        for child in ast.iter_child_nodes(inner):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.Lambda)):
                bound.add(getattr(child, "name", ""))
                continue  # its body is a different scope
            if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
                bound.add(child.id)
            elif isinstance(child, ast.arg):
                bound.add(child.arg)
            elif isinstance(child, ast.ExceptHandler) and child.name:
                bound.add(child.name)
            elif isinstance(child, ast.alias):
                bound.add((child.asname or child.name).split(".")[0])
            elif isinstance(child, ast.Global) or isinstance(child, ast.Nonlocal):
                bound.update(child.names)
            walk(child)

    walk(node)
    bound.discard("")
    return bound


def _loaded_names(node: ast.AST) -> set[str]:
    """Every bare name this scope reads, without descending into nested scopes."""
    loaded: set[str] = set()

    def walk(inner: ast.AST) -> None:
        for child in ast.iter_child_nodes(inner):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                loaded.add(child.id)
            walk(child)

    walk(node)
    return loaded


def _module_scope(tree: ast.Module) -> set[str]:
    return _bound_names(tree) | {
        node.name for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _undefined_in(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    module_names = _module_scope(tree) | BUILTINS
    problems: list[str] = []

    def visit(node: ast.AST, enclosing: set[str]) -> None:
        for child in ast.walk(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if child is node:
                continue
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, enclosing | _bound_names(child))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scope = enclosing | _bound_names(child)
                for name in _loaded_names(child) - scope:
                    problems.append(f"{path.name}:{child.lineno} {child.name}() -> {name}")
                visit(child, scope)
            else:
                visit(child, enclosing)

    visit(tree, module_names)
    return problems


ENGINE_FILES = sorted(
    path for path in ENGINE.rglob("*.py")
    if "__pycache__" not in path.parts
)


@pytest.mark.parametrize("path", ENGINE_FILES, ids=lambda p: str(p.relative_to(ENGINE)))
def test_every_name_a_function_reads_is_bound_somewhere(path: Path) -> None:
    problems = _undefined_in(path)
    assert not problems, "reads a name nothing binds:\n  " + "\n  ".join(problems)
