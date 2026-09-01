"""The employer blocklist: one config list, two gates.

Haystack used to be refused by two separate hard-coded checks -- one in the
scanner, one in the apply path -- so "stop skipping Haystack" needed both to be
found. The list now lives in ``external_config.json`` under
``local_fallback.skip_companies`` and both gates read it.

The two gates are not redundant. The scanner matches the LinkedIn listing and
costs no page load. micro1 is the case that needs the second one: those
listings carry the client's name, and micro1 identifies itself only by the
wordmark in the top-left corner of the application page.
"""

import ast
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = Path(__file__).resolve().parent / "js"


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
def test_blocklist_is_configured_as_a_list():
    """Shape, not membership.

    An earlier version of this test asserted Haystack was absent. That encoded
    a preference as an invariant, and it broke the moment the user changed
    their mind and asked for Haystack back -- which is exactly the kind of edit
    the config list exists to make free. Who is on the list is the user's call;
    the test's job is that the mechanism works.
    """
    cfg = json.loads((ROOT / "external_config.json").read_text(encoding="utf-8"))
    names = cfg["local_fallback"]["skip_companies"]
    assert isinstance(names, list)
    assert all(isinstance(n, str) and n.strip() for n in names)
    assert all(n == n.strip() and n == n.casefold() for n in names), (
        "entries are matched casefolded; store them that way"
    )


def test_no_hardcoded_company_skip_remains():
    """The whole point of the config list: no employer named in live code.

    Comments and docstrings may still mention Haystack as history -- that is
    why it was removed and is worth recording. A string the code actually
    compares against may not.
    """
    for name in ("linkedin_scanner.py", "local_fallback.py"):
        tree = ast.parse((ROOT / "app" / "external" / name).read_text(encoding="utf-8"))
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                body = getattr(node, "body", None) or []
                if body and isinstance(body[0], ast.Expr) and isinstance(
                    getattr(body[0], "value", None), ast.Constant
                ):
                    docstrings.add(id(body[0].value))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
            ):
                assert "haystack" not in node.value.casefold(), f"{name}: {node.value[:60]!r}"


# ---------------------------------------------------------------------------
# gate 1: the listing, before any page load
# ---------------------------------------------------------------------------
from app.external.linkedin_scanner import ExternalLinkedInScanner  # noqa: E402


class _Scanner:
    """Just enough of the scanner to exercise _blocked_company.

    Borrowing the real method rather than reimplementing it, so the test fails
    if the production logic drifts. __init__ is bypassed because the real one
    wants a browser.
    """

    def __init__(self, names):
        self.config = {"local_fallback": {"skip_companies": names}}

    _blocked_company = ExternalLinkedInScanner._blocked_company


@pytest.mark.parametrize(
    "company, expected",
    [
        ("micro1", "micro1"),
        ("Micro1", "micro1"),
        ("  MICRO1  Inc. ", "micro1"),
        ("micro1 (via Acme)", "micro1"),
        ("Haystack", ""),          # explicitly allowed again
        ("Acme Corp", ""),
        ("", ""),
    ],
)
def test_listing_gate(company, expected):
    assert _Scanner(["micro1"])._blocked_company(company) == expected


def test_listing_gate_defaults_to_micro1_when_unconfigured():
    scanner = _Scanner(None)
    scanner.config = {"local_fallback": {}}
    assert scanner._blocked_company("micro1 GmbH") == "micro1"


def test_empty_list_blocks_nothing():
    assert _Scanner([])._blocked_company("micro1") == ""


# ---------------------------------------------------------------------------
# gate 2: the opened page's own branding
# ---------------------------------------------------------------------------
@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_page_branding_gate():
    """Runs the injected script under node against a stubbed page.

    Covers the reported case (wordmark top-left) and, just as importantly, the
    false positives: a name mentioned in the job description or sitting below
    the fold must not block an unrelated employer.
    """
    source = (ROOT / "app" / "external" / "local_fallback.py").read_text(encoding="utf-8")
    js = None
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == "_blocked_employer_on_page":
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Constant)
                    and isinstance(sub.value, str)
                    and "og:site_name" in sub.value
                ):
                    js = sub.value
    assert js, "branding script not found"

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "brand.js"
        script.write_text("module.exports = " + js + ";\n", encoding="utf-8")
        result = subprocess.run(
            ["node", str(JS_DIR / "test_employer_branding.js")],
            capture_output=True,
            text=True,
            cwd=str(JS_DIR),
            env=dict(os.environ, EAA_JS_UNDER_TEST=str(script)),
        )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout
