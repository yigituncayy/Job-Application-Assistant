"""The final action of an application, and the vocabularies that name it.

A run stopped with every field answered, the form valid, and its submit button
visible on screen:

    Manuel müdahale gerekiyor: Güvenilir Apply/Continue/Next/Submit butonu
    bulunamadı.

The button was Recruitee's:

    <button type="submit" data-testid="submit-application-form-button">Send</button>

Every submit vocabulary in the engine demanded "send application"; none of them
knew the bare word. That is the recurring shape of this bug -- a word list is
always one site behind -- so these tests pin two things: the words that were
missing, and the structural rule that does not depend on words at all.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = Path(__file__).resolve().parent / "js"
ATS = ROOT / "app" / "external" / "local_engine" / "ats"


def extract_string(module: Path, function: str, marker: str) -> str:
    """Pull a string literal containing ``marker`` out of a Python function.

    Matching on content rather than position, so an edit that moves the literal
    within the function does not silently test nothing.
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
    raise AssertionError(f"{function}: no literal containing {marker!r}")


# --------------------------------------------------------------------------
# The word lists
# --------------------------------------------------------------------------

SUBMIT_LABELS = [
    "Send",
    "Send now",
    "Submit application",
    "Gönder",
    "GÖNDER",
    "Başvuruyu gönder",
    "Tamamla",
]

NEVER_SUBMIT_LABELS = [
    "Next",
    "Continue",
    "Cancel",
    "Back",
    "Search",
    "Save draft",
    "Sign in",
    "Send us a message",
    "Send me job alerts",
]


def _action_patterns(*, submit_only: bool):
    pytest.importorskip("playwright", reason="the ATS adapters import playwright")
    from app.external.local_engine.ats.base import ATSAdapter

    # Never touches self; calling it unbound keeps the adapter's browser,
    # database and config dependencies out of a pure vocabulary test.
    return ATSAdapter._action_patterns(None, submit_only=submit_only)


@pytest.mark.parametrize("label", SUBMIT_LABELS)
def test_submit_vocabulary_knows_the_label(label: str) -> None:
    patterns = _action_patterns(submit_only=True)
    assert any(re.search(pattern, label, re.I) for pattern in patterns), (
        f"{label!r} is a final application action and matched nothing"
    )


@pytest.mark.parametrize("label", NEVER_SUBMIT_LABELS)
def test_submit_vocabulary_refuses_the_label(label: str) -> None:
    """A false positive here submits a half-filled form or leaves the advert."""
    patterns = _action_patterns(submit_only=True)
    matched = [p for p in patterns if re.search(p, label, re.I)]
    assert not matched, f"{label!r} must not read as a final submit: {matched}"


@pytest.mark.parametrize(
    "label", ["Devam", "Devam et", "İleri", "Sonraki", "Başvur", "Başvuru yap"]
)
def test_turkish_transitions_are_recognised(label: str) -> None:
    patterns = _action_patterns(submit_only=False)
    assert any(re.search(pattern, label, re.I) for pattern in patterns), (
        f"{label!r} is a Turkish step control and matched nothing"
    )


# --------------------------------------------------------------------------
# The label gate that decides a click is final
# --------------------------------------------------------------------------

HARD_SUBMIT_RX = extract_string(
    ATS / "generic.py", "run", "confirm and submit|complete and submit"
)


@pytest.mark.parametrize("label", SUBMIT_LABELS)
def test_hard_submit_gate_treats_the_label_as_final(label: str) -> None:
    """``submit_like`` gates the pre-click CAPTCHA check and the post-submit
    verification. A final click misread as an ordinary transition skips both,
    so the vocabulary here has to stay in step with the finder's."""
    assert re.search(HARD_SUBMIT_RX, label, re.I), (
        f"{label!r} would be clicked as a plain Next, without submit handling"
    )


# --------------------------------------------------------------------------
# The divergence guard
# --------------------------------------------------------------------------

VOCABULARY_SITES = {
    "base._action_patterns": ATS / "base.py",
    "generic._fast_post_form_action": ATS / "generic.py",
    "ai.observer._FINAL_SUBMIT_RX": (
        ROOT / "app" / "external" / "local_engine" / "ai" / "observer.py"
    ),
}


@pytest.mark.parametrize("site, path", sorted(VOCABULARY_SITES.items()))
def test_every_submit_vocabulary_learned_send(site: str, path: Path) -> None:
    """Four independent lists name the final action; the bug was that a fix to
    one would not reach the others. This fails the moment they drift apart on
    the word that caused it."""
    source = path.read_text(encoding="utf-8")
    assert re.search(r"\^send\$|\|send\|", source), f"{site} still cannot read 'Send'"
    assert "gonder" in source or "gönder" in source, f"{site} has no Turkish submit"


# --------------------------------------------------------------------------
# The structural rules, driven under node against a stubbed DOM
# --------------------------------------------------------------------------

node_only = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)


def _script(tmp_path_factory, function: str, marker: str, name: str) -> Path:
    js = extract_string(ATS / "generic.py" if function == "_fast_post_form_action"
                        else ATS / "base.py", function, marker)
    out = tmp_path_factory.mktemp("js") / f"{name}.js"
    if function == "_fast_post_form_action":
        # The scan takes its vocabulary from Python now, so the harness hands
        # it the SAME words the engine injects. That is the point: a word
        # added to action_words.py has to reach this script, and a test
        # carrying its own copy of the list would never notice if it stopped.
        import json as _json

        from app.external.local_engine.action_words import (
            back_alternation,
            decoy_alternation,
            final_alternation,
            next_alternation,
            non_application_alternation,
            submit_alternation,
        )

        # EVERY key the engine injects, or the harness is testing a different
        # script from the one that ships. `decoy` was already missing here, so
        # the scan under test built its veto regex around the literal string
        # "undefined".
        words = _json.dumps({
            "next": next_alternation(),
            "final": final_alternation(),
            "submit": submit_alternation(),
            "back": back_alternation(),
            "decoy": decoy_alternation(),
            "furniture": non_application_alternation(),
        })
        out.write_text(
            f"const WORDS = {words};\n"
            "const impl = " + js.strip() + ";\n"
            "module.exports = (...args) => impl(args.length ? args[0] : WORDS);\n",
            encoding="utf-8",
        )
        return out
    out.write_text("module.exports = " + js.strip() + ";\n", encoding="utf-8")
    return out


@pytest.fixture(scope="module")
def fast_post_action_js(tmp_path_factory) -> Path:
    return _script(
        tmp_path_factory, "_fast_post_form_action",
        "data-eaa-fast-post-action", "fast_post_action",
    )


@pytest.fixture(scope="module")
def form_submit_js(tmp_path_factory) -> Path:
    return _script(
        tmp_path_factory, "_find_form_submit_control",
        "data-eaa-form-submit", "form_submit",
    )


def _run_node(script: Path, test_file: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, EAA_JS_UNDER_TEST=str(script), PYTHONIOENCODING="utf-8")
    return subprocess.run(
        ["node", str(JS_DIR / test_file)],
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(JS_DIR), env=env,
    )


@node_only
@pytest.mark.parametrize("script_name", ["fast_post_action_js", "form_submit_js"])
def test_scripts_are_syntactically_valid(script_name: str, request) -> None:
    script = request.getfixturevalue(script_name)
    result = subprocess.run(
        ["node", "--check", str(script)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@node_only
def test_fast_path_finds_the_recruitee_send(fast_post_action_js: Path) -> None:
    result = _run_node(fast_post_action_js, "test_post_form_action.js")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout


@node_only
def test_fallback_finds_the_form_its_own_submit(form_submit_js: Path) -> None:
    result = _run_node(form_submit_js, "test_form_submit_fallback.js")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout


# --------------------------------------------------------------------------
# What counts as proof that the submit landed
# --------------------------------------------------------------------------

# Both texts are from debug bundles of the same run, trimmed to the lines the
# detector reads. The first application succeeded and was captured as
# submit_unconfirmed anyway; the second never left step 1 and must stay
# unconfirmed, because a false SUBMITTED silently drops a real application.
RECEIPT_ACKNOWLEDGED = """
System administrator
Complete your application

Hello,
We acknowledge receipt of your application and thank you for your interest in
our company. We would like to know you better, for that, can you complete your
profile:

Civility
Availablity
Salary expectations (annually)
"""

WORKDAY_STILL_ON_STEP_ONE = """
Careers at Aristocrat
Sign In
Search for Jobs
Back to Job Posting
Systems Administrator
current step 1 of 5
My Information
step 2 of 5
My Experience
step 3 of 5
Application Questions
Loading
"""


def _assess(text: str, url: str = "", title: str = ""):
    pytest.importorskip("playwright", reason="submission_state imports playwright")
    from app.external.local_engine.submission_state import SubmissionSuccessDetector

    return SubmissionSuccessDetector.assess_text(
        text=text, url=url, title=title, submitted=True
    )


def test_receipt_acknowledgement_confirms_the_submit() -> None:
    """"We acknowledge receipt of your application" is a confirmation.

    It scored 30 as generic thanks, reaching 75 against a threshold of 85, and
    a finished application was written to data/external_debug as
    submit_unconfirmed for a human to check by hand.
    """
    evidence = _assess(RECEIPT_ACKNOWLEDGED)
    assert evidence.confirmed, evidence.reasons
    assert "strong_confirmation_text" in evidence.reasons


def test_a_form_still_on_step_one_is_not_a_submit() -> None:
    """The other half of the same guard, and the more expensive one to break."""
    evidence = _assess(WORKDAY_STILL_ON_STEP_ONE)
    assert not evidence.confirmed, evidence.reasons
    assert not evidence.probable, evidence.reasons
