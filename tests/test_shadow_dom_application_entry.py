"""The two defects that cost a live SmartRecruiters application.

Measured on jobs.smartrecruiters.com (REXEL1) on 2026-09-07, on the real page:

* ``document.querySelectorAll(controls)`` returned 0 visible controls.
  ``__EAA.deepQueryAll`` returned 14.  Every "is there a form here?" probe used
  the first one, so a fully rendered application read as a landing page.
* The only apply-shaped control the light DOM had was "Apply with SEEK".  The
  engine pressed it, navigated to login.seek.com, and the application was gone.

These tests cover the parts that can be checked without a browser: the
vocabulary that decides what a label MEANS, and the file plumbing the split
into a package could silently break.  The composed-tree behaviour itself is
verified against the live page, which is where it failed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.external.local_engine.action_words import (  # noqa: E402
    is_apply_entry,
    is_decoy,
    is_third_party_apply,
)


# ---------------------------------------------------------------------------
# "Apply with <someone else>" is not the way into this application
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("label", [
    "Apply with SEEK",
    "Apply With Indeed",
    "Apply with LinkedIn",
    "Continue with Google",
    "Sign in with Apple",
    "Log in with Okta",
    "Autofill with SEEK",
    "Bewerben mit LinkedIn",
    "Postuler avec LinkedIn",
    "Solliciteren met LinkedIn",
    "Apply with Xing",
])
def test_a_third_party_channel_is_never_an_application_entry(label: str) -> None:
    """The SHAPE is the signal, never a list of vendor names.

    The old veto was such a list.  It had "indeed" and "linkedin" in it and not
    "seek", so the one button on the page that left the employer's site was the
    one button the engine was willing to press.
    """
    assert is_third_party_apply(label)
    assert is_decoy(label), "a third-party channel must also be refused as a decoy"
    assert not is_apply_entry(label)


@pytest.mark.parametrize("label", [
    # The routes that DO lead to a form this engine can fill.
    "Apply with e-mail",
    "Apply by email",
    "Apply manually",
    "Apply as guest",
    "Apply without an account",
    "Autofill with Resume",
    "Autofill with my resume",
    "Apply with your CV",
    "Continue with your profile",
    # Ordinary forward controls, which must not be swept up by the shape rule.
    "Apply",
    "Apply now",
    "Continue",
    "Next",
    "Submit application",
    "Devam et",
])
def test_our_own_channels_and_plain_actions_survive(label: str) -> None:
    assert not is_third_party_apply(label)


# ---------------------------------------------------------------------------
# The words sites actually put on the way in
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("label", [
    # SmartRecruiters does not write "Apply" on a posting. Its absence from the
    # old inline JavaScript list is why a live posting reported no way in.
    "I'm interested",
    "I am interested",
    "Apply",
    "Apply now",
    "Apply for this job",
    "Start application",
    "Jetzt bewerben",
    "Solliciteren",
    "Postuler",
    "Basvur",
    "Ilgileniyorum",
])
def test_a_real_application_entry_is_recognised(label: str) -> None:
    assert is_apply_entry(label)


@pytest.mark.parametrize("label", [
    "Refer a friend",
    "Show all jobs",
    "Privacy Notice",
    "Cookie Settings",
    "Save job",
    "Back to job posting",
])
def test_site_furniture_is_not_an_application_entry(label: str) -> None:
    assert not is_apply_entry(label)


# ---------------------------------------------------------------------------
# The plumbing the package split could break silently
# ---------------------------------------------------------------------------

def test_every_injected_browser_script_resolves() -> None:
    """``_browser_script`` must find its files from inside the package.

    ``_JS_DIR`` was anchored on ``Path(__file__).parent``.  That was right when
    the engine was one module beside ``js/`` and wrong the moment it became a
    package: it pointed at ``form_engine/js``, which does not exist.  No test
    called ``_browser_script``, so the suite stayed green and the live page
    raised FileNotFoundError on the first extraction.
    """
    from app.external.local_engine.form_engine.common import _browser_script

    for name in ("extract_fields.js",):
        assert _browser_script(name).strip(), f"{name} is empty"


def test_the_deep_dom_prelude_is_stamped_with_its_own_digest() -> None:
    """An open tab must pick up an edit to the prelude.

    The install guard returns early when the helpers are already present, so
    without a build stamp a tab opened before a fix keeps running the old code
    and the fix looks like it did nothing.
    """
    from app.external.local_engine.probe import prelude

    source = prelude()
    assert "__EAA_BUILD__" not in source, "the build stamp was never substituted"
    assert "NS.__build = " in source
    assert "deepQueryAll" in source


def test_the_engine_package_still_exports_what_the_module_did() -> None:
    from app.external.local_engine import form_engine

    assert form_engine.FormEngine.__name__ == "FormEngine"
    assert form_engine.COVER_LETTER_INTENTS
    for path in form_engine.SOURCE_FILES:
        assert path.is_file(), f"{path.name} is listed but missing"


# ---------------------------------------------------------------------------
# A job title is not a salutation
# ---------------------------------------------------------------------------

def _profile_kind(label: str, context: str) -> str:
    from app.external.local_engine.form_engine.answers import AnswerSelectionMixin
    from app.external.local_engine.models import DetectedField

    field = DetectedField(
        key="k", fingerprint="f", kind="text", label=label, options=[],
        required=True, value="", valid=True, error="",
        context_text=context, top=0.0, frame_url="",
    )
    return AnswerSelectionMixin._semantic_profile_kind_by_label(field)


@pytest.mark.parametrize("context", [
    # SmartRecruiters heads its employment card with this one word, which was
    # in no marker list -- so a bare "Title" beside Company / Office location /
    # From / To was read as an honorific and the applicant's SALUTATION was
    # written into the job-title box. Seen live, with "Title is required" still
    # showing underneath it.
    "Experience Fields marked with * are required. Title Company Office location",
    # And a card with no heading at all: the neighbouring question is the
    # evidence, because the heading is furniture.
    "Company Office location Description From To",
    "Work Experience 1 Job Title Company",
    "Berufserfahrung Titel Unternehmen",
])
def test_a_title_inside_an_employment_card_is_a_job_title(context: str) -> None:
    assert _profile_kind("Title", context) == "", (
        "PROFILE-FIRST claimed a job title; it would write the salutation"
    )


@pytest.mark.parametrize("context", [
    "Personal information First name Last name Email",
    "Salutation Mr Mrs Dr Prof",
])
def test_a_title_beside_personal_details_is_still_an_honorific(context: str) -> None:
    assert _profile_kind("Title", context) == "honorific"


# ---------------------------------------------------------------------------
# A whole employment card, not one field of it
# ---------------------------------------------------------------------------

SMARTRECRUITERS_CARD = (
    "Experience Fields marked with * are required. Title Company Office "
    "location Description From To I currently work here"
)


@pytest.mark.parametrize(("label", "intent"), [
    ("Title", "WORK_HISTORY_JOB_TITLE"),
    ("Company", "WORK_HISTORY_EMPLOYER"),
    ("Office location", "WORK_HISTORY_LOCATION"),
    ("Description", "WORK_HISTORY_DESCRIPTION"),
    ("From", "WORK_HISTORY_START_DATE"),
    ("To", "WORK_HISTORY_END_DATE"),
    ("I currently work here", "WORK_HISTORY_CURRENT"),
])
def test_every_field_of_the_card_binds_to_the_cv_row(label: str, intent: str) -> None:
    """Section ownership decides the whole card, or none of it.

    With only the heading list, EVERY one of these came back UNKNOWN on a live
    SmartRecruiters form: the card was unanswerable and the single box that did
    get filled was filled by the model, with the required Title left blank.
    """
    from app.external.local_engine.ai.form_agent_v2 import classify_intent

    assert classify_intent(
        label, SMARTRECRUITERS_CARD, kind="text", options=[],
    ) == intent


@pytest.mark.parametrize(("context", "expected"), [
    (SMARTRECRUITERS_CARD, True),
    ("Company Office location Description From To", True),
    ("Work Experience 1 Job Title Company", True),
    ("Berufserfahrung Titel Unternehmen", True),
    # One question about the applicant's present job is not an employment card.
    ("What is your current company and title?", False),
    ("Which company do you work for now?", False),
    ("Personal information First name Last name Email", False),
    # Facts about the EMPLOYER, asked of a recruiter form.
    ("Company size Company website Company industry", False),
    # The education card has its own binder and must not be claimed here.
    ("Education School Degree Field of study From To", False),
])
def test_what_counts_as_an_employment_card(context: str, expected: bool) -> None:
    from app.external.local_engine.ai.form_agent_v2 import employment_card_context

    assert employment_card_context(context) is expected
