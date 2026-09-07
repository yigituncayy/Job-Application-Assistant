"""Run the injected browser scripts against a stubbed DOM, without a browser.

The engine ships a lot of logic as JavaScript strings evaluated inside the
page. That code was previously unreachable from any test: exercising it meant
driving a real ATS, which is a five-to-fifteen minute loop against a page that
will not hold still. So the browser scripts were the least-tested and
highest-churn part of the codebase.

This extracts the script from its Python source, hands it a minimal DOM stub
under node, and asserts what it clicks. The stub implements only what the
selection logic reads -- text, role, aria-expanded, visibility, ancestry -- and
nothing else; it is a jig for the decision, not a browser.

Skipped when node is unavailable, so it never blocks the Python suite.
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

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)


def extract_script(module: Path, function: str, marker: str) -> str:
    """Pull the JS string literal out of a Python method.

    Matching on a marker inside the script rather than on position, so an edit
    that moves the literal within the method does not silently test nothing.
    """
    tree = ast.parse(module.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != function:
            continue
        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Constant)
                and isinstance(sub.value, str)
                and marker in sub.value
            ):
                return sub.value
    raise AssertionError(f"{function}: no script containing {marker!r}")


@pytest.fixture(scope="module")
def expand_sections_js(tmp_path_factory) -> Path:
    js = extract_script(
        ROOT / "app" / "external" / "local_engine" / "form_engine.py",
        "_expand_collapsed_sections",
        "EXPAND_ALL",
    )
    out = tmp_path_factory.mktemp("js") / "under_test.js"
    out.write_text("module.exports = " + js + ";\n", encoding="utf-8")
    return out


def test_script_is_syntactically_valid(expand_sections_js: Path) -> None:
    result = subprocess.run(
        ["node", "--check", str(expand_sections_js)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_expands_the_successfactors_screen(expand_sections_js: Path) -> None:
    """The screen from the report: two collapsed panels the engine never opened.

    "My Documents" was expanded while "Profile Information" and "Job-Specific
    Information" were shut, so the engine saw a three-control form and treated
    it as complete. Scrolling cannot reveal those; only a click can.
    """
    env = dict(os.environ, EAA_JS_UNDER_TEST=str(expand_sections_js))
    result = subprocess.run(
        ["node", str(JS_DIR / "test_expand_sections.js")],
        capture_output=True,
        text=True,
        cwd=str(JS_DIR),
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout


@pytest.mark.parametrize(
    "label, should_expand",
    [
        ("+ Expand all sections", True),
        ("Expand all", True),
        ("Tümünü genişlet", True),
        # The dangerous neighbours. A wrong click here submits a half-filled
        # application, so each of these must be refused by name.
        ("- Collapse all sections", False),
        ("Apply", False),
        ("Submit application", False),
        ("Save", False),
        ("Kaydet", False),
        ("Withdraw application", False),
        ("Profile Information", False),
    ],
)
def test_expand_all_matcher_is_narrow(label: str, should_expand: bool) -> None:
    """Mirror of the in-script regexes, kept in Python so the intent is pinned.

    If the script's patterns are edited, the node test above catches behaviour;
    this catches the specific words that must never match.
    """
    import re

    never = re.compile(
        r"(submit|apply|save|send|delete|remove|sign\s*out|log\s*out|cancel"
        r"|withdraw|collapse|back|previous|gonder|kaydet|sil|iptal|geri)",
        re.I,
    )
    expand_all = re.compile(
        r"^\s*[+\-]?\s*(expand all( sections)?|alle (bereiche )?(ein|auf)klappen"
        r"|tout d(e|é)velopper|expandir todo|espandi tutto|tumunu genislet"
        r"|tümünü genişlet)\s*$",
        re.I,
    )
    matched = bool(expand_all.match(label)) and not never.search(label)
    assert matched is should_expand


@pytest.fixture(scope="module")
def upload_menu_js(tmp_path_factory) -> Path:
    js = extract_script(
        ROOT / "app" / "external" / "local_engine" / "form_engine.py",
        "_open_upload_menu",
        "NEVER",
    )
    out = tmp_path_factory.mktemp("js") / "upload_menu.js"
    out.write_text("module.exports = " + js + ";\n", encoding="utf-8")
    return out


def test_upload_menu_script_is_valid(upload_menu_js: Path) -> None:
    result = subprocess.run(
        ["node", "--check", str(upload_menu_js)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_opens_the_successfactors_upload_menu(upload_menu_js: Path) -> None:
    """The "+" tile is not the input.

    Clicking it opens a menu and the real input[type=file] is mounted only
    afterwards, so the tagged element is detached by the time the fill runs.
    Three identical "Alan DOM'dan kayboldu" failures in one run came from
    retrying that same vanished key.
    """
    env = dict(os.environ, EAA_JS_UNDER_TEST=str(upload_menu_js))
    result = subprocess.run(
        ["node", str(JS_DIR / "test_upload_menu.js")],
        capture_output=True,
        text=True,
        cwd=str(JS_DIR),
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout


EXTRACT_JS = ROOT / "app" / "external" / "local_engine" / "js" / "extract_fields.js"


def test_group_labels_route_through_the_guard():
    """Both group fallbacks must use usableLabelText, not raw container text.

    A run stopped for manual intervention with a 1112-character label -- the
    entire form's text -- attached to a two-option consent checkbox group:

        Profil değeri bu alanın görünür seçeneklerinde yok:
        First name* Last name* Email* Phone* Prefix Number Your resume* ...

    The radio and checkbox group paths both fell back to
    ``clean(container.innerText).split('\n')[0]``. clean() collapses every
    whitespace run into a single space, so that split never split anything and
    the expression returned the whole container. usableLabelText exists to
    refuse exactly that shape and neither path called it.
    """
    source = EXTRACT_JS.read_text(encoding="utf-8")
    assert "clean(container?.innerText).split" not in source, (
        "unguarded group-label fallback is back"
    )
    assert source.count("usableLabelText(container?.innerText") == 2, (
        "radio and checkbox group fallbacks must both use the guard"
    )


def test_label_guard_rejects_the_captured_form_blob() -> None:
    """Runs the real usableLabelText against the label that stopped the run."""
    result = subprocess.run(
        ["node", str(JS_DIR / "test_label_guard.js")],
        capture_output=True,
        text=True,
        cwd=str(JS_DIR),
        env=dict(os.environ, EAA_JS_SOURCE=str(EXTRACT_JS)),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout


def test_a_styled_icon_is_not_a_second_choice() -> None:
    """Runs the real mirrorsNativeControl against the markup that broke a run.

    Jobvite writes every option as <label><i role="checkbox"/><input>Yes</label>.
    The icon carried its own role and aria-checked, so a two-option question
    arrived as four controls -- and the sponsorship question came out as two
    fields: the real inputs plus a phantom group built from the icons alone.
    Filling the phantom failed with "Alan DOM'dan kayboldu".
    """
    result = subprocess.run(
        ["node", str(JS_DIR / "test_mirror_control.js")],
        capture_output=True,
        text=True,
        cwd=str(JS_DIR),
        env=dict(os.environ, EAA_JS_SOURCE=str(EXTRACT_JS)),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout


def test_extract_script_is_syntactically_valid() -> None:
    result = subprocess.run(
        ["node", "--check", str(EXTRACT_JS)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
