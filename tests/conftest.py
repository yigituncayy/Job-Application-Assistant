from __future__ import annotations

"""Shared test setup.

Two things every test in this suite needs:

* the project root on ``sys.path``, because the engines are imported as
  ``app.*`` and pytest is run from the root;
* UTF-8 output, because assertion messages quote Turkish question labels and
  Windows hands pytest a cp1252 stream when its output is redirected -- the
  same failure that kept this project from ever capturing a run to a file.
"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# THE TESTS NEVER READ THE REAL PERSON. They run on an invented applicant from
# tests/fixtures and on the shipped configuration, so they pass on any computer.
FIXTURES = Path(__file__).resolve().parent / "fixtures"
os.environ["APPLICANT_PROFILE"] = str(FIXTURES / "applicant_turkiye.json")
os.environ["APPLICANT_KNOWLEDGE"] = str(ROOT / "app" / "external" / "career_knowledge.example.json")
os.environ["APPLICANT_SETTINGS"] = str(FIXTURES / "settings_empty.json")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name in ("stdout", "stderr"):
    _reconfigure = getattr(getattr(sys, _name, None), "reconfigure", None)
    if _reconfigure is not None:
        try:
            _reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


@pytest.fixture(scope="session")
def project_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def log_root(project_root: Path) -> Path:
    """Where real run logs land. Tests that mine them must skip when empty."""
    return project_root / "data" / "logs"
