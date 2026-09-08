"""Stable source-version fingerprint for the External engine only."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterable

_DEFAULT_ROOTS = (
    "app/external/local_engine",
    "app/external/ats_router.py",
    "app/external/local_fallback.py",
)
_EXCLUDE_PARTS = {"__pycache__", "data", ".git", ".venv", "venv"}
_EXCLUDE_NAMES = {"easy_main.py", "config.json"}


def iter_external_sources(project_root: Path, roots: Iterable[str] = _DEFAULT_ROOTS):
    root = Path(project_root)
    seen: set[str] = set()
    for rel in roots:
        target = root / rel
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            # DOM probes were extracted into JavaScript files. A changed probe
            # must invalidate old learned repairs just like a Python change.
            candidates = sorted(
                path for path in target.rglob("*")
                if path.is_file() and path.suffix in {".py", ".js"}
            )
        else:
            continue
        for path in candidates:
            if any(part in _EXCLUDE_PARTS for part in path.parts):
                continue
            if path.name in _EXCLUDE_NAMES:
                continue
            relative = path.relative_to(root).as_posix()
            if relative in seen:
                continue
            seen.add(relative)
            yield relative, path


def external_code_version(project_root: Path) -> str:
    """Return a content-only SHA256 over External Python and DOM scripts.

    Stable ordering + relative paths make copies of the same tree hash alike.
    User data, DBs, mtimes and screenshots are not inputs.
    """
    digest = hashlib.sha256()
    count = 0
    for relative, path in iter_external_sources(Path(project_root)):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(data).digest())
        count += 1
    if not count:
        return "unknown"
    return digest.hexdigest()
