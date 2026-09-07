"""Where the form engine's source lives, for the tests that read it.

Several tests do not exercise the engine through its API: they parse its source
to pull an injected JavaScript literal out, or to assert that a specific guard
is still wired into a specific block.  They all used to open one file,
``form_engine.py``.

The engine is a package now -- one module per responsibility -- so a test that
wants "the engine's source" has to say so once, here, instead of naming a file
that no longer exists.  Adding a mixin needs no test change.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_PACKAGE = ROOT / "app" / "external" / "local_engine" / "form_engine"


def engine_files() -> list[Path]:
    """Every Python file the engine is made of, in a stable order."""
    return sorted(ENGINE_PACKAGE.glob("*.py"))


def engine_source() -> str:
    """The whole engine as one string."""
    return "\n".join(path.read_text(encoding="utf-8") for path in engine_files())


def find_script(marker: str, *, inside: str | None = None) -> str:
    """The injected JavaScript literal containing ``marker``.

    ``inside`` restricts the search to one function, which is what a test wants
    when two scripts share a selector.  Matching on content rather than on
    position means moving a literal cannot silently test nothing.
    """
    for path in engine_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        roots: list[ast.AST] = [tree]
        if inside is not None:
            roots = [
                node for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == inside
            ]
        for root in roots:
            for node in ast.walk(root):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and marker in node.value
                    # Docstrings quote these selectors too; a script is a
                    # function.
                    and "=>" in node.value
                ):
                    return node.value
    where = f" in {inside}()" if inside else ""
    raise AssertionError(f"no injected script containing {marker!r}{where}")
