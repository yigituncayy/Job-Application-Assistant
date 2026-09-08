"""Prove every import in this repository can actually be resolved.

WHY THIS EXISTS.

Module-level imports fail loudly the first time anything touches the file, so
they are found immediately. An import written INSIDE a function does not: it
runs only when that branch runs, which on this engine can mean one particular
ATS, one field kind, one prefilled control. Splitting the big modules into
packages moved several of those one level deeper without moving the dots with
them, and each became a landmine:

    form_engine/answers.py:208   from .utils import canonical_country_option

which is ``form_engine.utils`` -- a module that does not exist -- and which
fired for the first time on a live SmartRecruiters screening page, mid
application, as ModuleNotFoundError.

This walks every .py file, finds every import at any depth, and resolves it the
way Python will. Nothing is executed: a check that imports the code cannot be
run against code that fails to import.

    python tools/import_check.py            # whole repo
    python tools/import_check.py app/mailbox
"""

from __future__ import annotations

import ast
import sys
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".venv", "__pycache__", "data", ".git", "node_modules", "README"}


def module_name(path: Path) -> str:
    """The dotted name Python would give this file."""
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def resolve(name: str, level: int, package: str) -> str:
    """The absolute module a relative import refers to."""
    if not level:
        return name
    base = package.split(".")
    # A relative import counts from the containing PACKAGE, so one dot inside
    # a module means "my package", not "me".
    base = base[: len(base) - (level - 1)] if level > 1 else base
    return ".".join([*base, name]) if name else ".".join(base)


def check(paths: list[Path]) -> list[tuple[Path, int, str, str]]:
    problems: list[tuple[Path, int, str, str]] = []
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            problems.append((path, exc.lineno or 0, "<syntax>", str(exc)))
            continue
        name = module_name(path)
        package = name.rsplit(".", 1)[0] if "." in name else name
        if (path.name == "__init__.py"):
            package = name
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                target = resolve(node.module or "", node.level, package)
            elif isinstance(node, ast.Import):
                target = node.names[0].name
                if not target.startswith(("app", "tools")):
                    continue
            else:
                continue
            if not target:
                continue
            head = target.split(".")[0]
            if head not in {"app", "tools"}:
                continue
            try:
                found = find_spec(target)
            except (ImportError, ValueError, AttributeError):
                found = None
            if found is None:
                problems.append((path, node.lineno, target, "cannot be resolved"))
    return problems


def main() -> int:
    roots = [ROOT / arg for arg in sys.argv[1:]] or [ROOT / "app", ROOT / "tools"]
    files: list[Path] = []
    for root in roots:
        if root.is_file():
            files.append(root)
            continue
        files.extend(
            path for path in root.rglob("*.py")
            if not SKIP & set(path.relative_to(ROOT).parts)
        )
    sys.path.insert(0, str(ROOT))
    problems = check(sorted(files))
    for path, line, target, why in problems:
        print(f"{path.relative_to(ROOT)}:{line}: {target} {why}")
    print(f"{len(files)} dosya, {len(problems)} cozulemeyen import.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
