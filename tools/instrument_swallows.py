from __future__ import annotations

"""Turn every ``except ...: pass`` into a logged, still-swallowed exception.

The project has 232 handlers whose entire body is ``pass``.  Each one discards
the only evidence of a failure that the engine then tries to paper over with a
``_rescue_*`` pass further down.  This rewriter makes them visible without
changing what they do::

    except Exception:                 except Exception as _obs_exc:
        pass                 ->           obs.swallowed(_obs_exc, "method_name")

The exception is still swallowed.  Control flow, timing and behaviour are
identical.  The only difference is that ``tools/logs.py swallows`` can now
rank the handlers by how often they actually fire against live ATS pages,
which is the measurement the refactor plan depends on.

Deliberately narrow, because it edits 61k lines of code that has no version
control:

* Only handlers whose body is *exactly* one ``Pass`` are touched.  A handler
  that logs, returns or re-raises is left alone.
* Edits are two precise character-range splices per handler (bind the name,
  replace the ``pass`` token), so surrounding comments survive.
* ``ast`` column offsets are byte offsets; this converts them properly, which
  matters because many of these files contain Turkish text.
* Dry run is the default.  ``--apply`` also verifies that every rewritten file
  still parses and that the rewrite changed nothing except the intended nodes.

Usage::

    python tools/instrument_swallows.py                 # rapor
    python tools/instrument_swallows.py --apply
    python tools/instrument_swallows.py --apply --path app/external/local_engine
"""

import argparse
import ast
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
EXC_NAME = "_obs_exc"

#: The observability package itself must never import itself.
SKIP_DIRS = {"obs", "__pycache__"}


class Edit(NamedTuple):
    start: int
    end: int
    replacement: str


def _line_starts(source: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(source):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _offset(source: str, starts: list[int], lineno: int, col: int) -> int:
    """Convert a 1-based ``ast`` (lineno, byte col) pair to a char index."""
    line_start = starts[lineno - 1]
    line_end = source.find("\n", line_start)
    if line_end == -1:
        line_end = len(source)
    line = source[line_start:line_end]
    prefix = line.encode("utf-8")[:col].decode("utf-8", errors="replace")
    return line_start + len(prefix)


def _enclosing_name(tree: ast.Module, target: ast.AST) -> str:
    """Nearest enclosing function name, used as the ``where`` label."""
    best = ""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.lineno <= target.lineno and (node.end_lineno or 0) >= target.lineno:
            best = node.name
    return best


def _import_dots(path: Path) -> int:
    """``app/external/local_engine/x.py`` -> 3 dots to reach ``app``."""
    relative = path.relative_to(APP)
    return 1 + len(relative.parts) - 1


def _insert_import(source: str, tree: ast.Module, dots: int) -> str:
    statement = f"from {'.' * dots} import obs\n"
    if f"{'.' * dots} import obs" in source or "\nfrom app import obs" in source:
        return source

    anchor = 0
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            anchor = max(anchor, node.end_lineno or node.lineno)
        elif anchor:
            # First non-import after the header block: stop scanning.
            break

    if anchor == 0:
        # No imports at all; place after a module docstring if present.
        if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(
            getattr(tree.body[0], "value", None), ast.Constant
        ):
            anchor = tree.body[0].end_lineno or 1

    lines = source.splitlines(keepends=True)
    lines.insert(anchor, statement)
    return "".join(lines)


def dominant_newline(raw: bytes) -> str:
    """Whichever line ending the file already uses.

    ``Path.write_text`` translates every ``\\n`` to ``os.linesep`` on Windows,
    which silently converted 22 LF files to CRLF on the first run of this tool
    and turned a 213-line change into a whole-file rewrite.  The repo is mixed,
    so the file's own style is the only correct answer.
    """
    crlf = raw.count(b"\r\n")
    lf = raw.count(b"\n") - crlf
    return "\r\n" if crlf >= lf else "\n"


def write_preserving(path: Path, text: str, newline: str) -> None:
    with path.open("w", encoding="utf-8", newline=newline) as handle:
        handle.write(text)


def rewrite(path: Path) -> tuple[str | None, int]:
    """Return (new_source, handler_count). ``None`` when nothing to do."""
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None, 0

    starts = _line_starts(source)
    edits: list[Edit] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if node.name is not None or node.type is None:
            continue
        if len(node.body) != 1 or not isinstance(node.body[0], ast.Pass):
            continue

        pass_node = node.body[0]
        where = _enclosing_name(tree, node)

        type_end = _offset(source, starts, node.type.end_lineno, node.type.end_col_offset)
        pass_start = _offset(source, starts, pass_node.lineno, pass_node.col_offset)
        pass_end = _offset(source, starts, pass_node.end_lineno, pass_node.end_col_offset)

        edits.append(Edit(type_end, type_end, f" as {EXC_NAME}"))
        edits.append(
            Edit(pass_start, pass_end, f'obs.swallowed({EXC_NAME}, "{where}")')
        )

    if not edits:
        return None, 0

    updated = source
    for edit in sorted(edits, key=lambda e: e.start, reverse=True):
        updated = updated[: edit.start] + edit.replacement + updated[edit.end :]

    updated = _insert_import(updated, tree, _import_dots(path))
    return updated, len(edits) // 2


def verify(original: str, updated: str) -> str:
    """Prove the rewrite changed only the intended handlers. Returns '' if OK."""
    try:
        new_tree = ast.parse(updated)
    except SyntaxError as exc:
        return f"yeni kaynak parse edilemiyor: {exc}"

    old_tree = ast.parse(original)

    def normalize(tree: ast.Module, strip_import: bool) -> str:
        body = list(tree.body)
        if strip_import:
            body = [
                node
                for node in body
                if not (
                    isinstance(node, ast.ImportFrom)
                    and any(alias.name == "obs" for alias in node.names)
                )
            ]
        clone = ast.Module(body=body, type_ignores=[])
        for node in ast.walk(clone):
            if isinstance(node, ast.ExceptHandler) and node.name == EXC_NAME:
                node.name = None
                node.body = [ast.Pass()]
        return ast.dump(clone)

    if normalize(old_tree, False) != normalize(new_tree, True):
        return "AST hedeflenen dugumler disinda degismis"
    return ""


def iter_files(base: Path) -> list[Path]:
    files = []
    for path in sorted(base.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        files.append(path)
    return files


def main() -> int:
    for name in ("stdout", "stderr"):
        try:
            getattr(sys, name).reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="degisiklikleri yaz")
    parser.add_argument("--path", default="app", help="taranacak klasor")
    args = parser.parse_args()

    base = (ROOT / args.path).resolve()
    if not base.exists():
        print(f"Klasor yok: {base}")
        return 1

    total_files = 0
    total_handlers = 0
    failures: list[str] = []

    for path in iter_files(base):
        updated, count = rewrite(path)
        if updated is None:
            continue
        original = path.read_text(encoding="utf-8")
        problem = verify(original, updated)
        if problem:
            failures.append(f"{path.relative_to(ROOT)}: {problem}")
            continue

        total_files += 1
        total_handlers += count
        rel = path.relative_to(ROOT)
        if args.apply:
            write_preserving(path, updated, dominant_newline(path.read_bytes()))
            print(f"  yazildi  {rel}  ({count})")
        else:
            print(f"  {count:>3}  {rel}")

    print()
    print(f"{total_handlers} handler / {total_files} dosya")
    if failures:
        print(f"\nATLANDI ({len(failures)}):")
        for item in failures:
            print(f"  {item}")
    if not args.apply:
        print("\nDeneme modu. Yazmak icin: --apply")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
