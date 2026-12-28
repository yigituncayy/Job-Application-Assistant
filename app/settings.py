"""The program's configuration with the applicant's own choices on top.

``config.json`` and ``external_config.json`` ship with the program and hold
neutral defaults: timeouts, budgets, model routes. What one person wants --
which roles and countries to search, which titles, places and companies to
skip, what pay to ask, which CV files to send -- lives in
``my_settings.json`` (ignored by git, written by ``setup.bat``). It repeats
only the keys that differ::

    {"external_config.json": {"external": {"skip_locations": ["Greece"]}},
     "config.json": {"linkedin": {"resumes": {"default_filename": "My_CV.pdf"}}}}

Sections are merged key by key; a list or a value replaces the default.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FILE_NAME = "my_settings.json"


def settings_path(root: Path | None = None) -> Path:
    """The personal file; ``APPLICANT_SETTINGS`` names another (tests)."""
    override = os.environ.get("APPLICANT_SETTINGS")
    return Path(override) if override else (root or ROOT) / FILE_NAME


def merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def _read(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return data if isinstance(data, dict) else {}


def personal(root: Path | None = None) -> dict[str, Any]:
    """The whole personal file, {} when there is none.

    A file that exists and does not parse is an error the person must see:
    running with the neutral defaults would apply to roles they excluded.
    """
    path = settings_path(root)
    if not path.is_file():
        return {}
    try:
        return _read(path)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc


def load(path: Path | str) -> dict[str, Any]:
    """One shipped config file with the personal overrides applied."""
    path = Path(path)
    base = _read(path)
    override = personal(path.parent).get(path.name)
    return merge(base, override) if isinstance(override, dict) else base


def load_all(root: Path | None = None) -> dict[str, Any]:
    """``config.json`` and ``external_config.json`` as one merged config."""
    root = root or ROOT
    external = root / "external_config.json"
    return merge(load(root / "config.json"), load(external) if external.exists() else {})


def accepts_arbitration() -> bool:
    """``local_fallback.accept_arbitration``: the applicant's standing yes to a
    required arbitration agreement; without it the question waits for them."""
    section = (personal().get("external_config.json") or {}).get("local_fallback") or {}
    return section.get("accept_arbitration") is True


def remember(file_name: str, changes: dict[str, Any], root: Path | None = None) -> Path:
    """Write ``changes`` into the personal overrides of ``file_name``."""
    path = settings_path(root)
    data = personal(root)
    data[file_name] = merge(data.get(file_name) or {}, changes)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path
