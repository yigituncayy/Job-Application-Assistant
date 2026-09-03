"""A confirmation the engine refused to believe.

Aplitrak answers a finished application with the whole form gone and one
line:

    Thank you for submitting your application.

The strong-confirmation list held "thank you for your application" and "thank
you for applying"; that phrasing is neither. The page scored 30 as a generic
thanks against a threshold of 85, so a submitted application was recorded as
LOCAL_UNCONFIRMED and the LinkedIn card was never dismissed -- which is how
the operator noticed: the advert was still in the results the next morning.

A literal list is always one site behind, so the rule pinned here is the
SHAPE: thanks, a verb of having sent, then the word application, within one
sentence.
"""

from __future__ import annotations

import pytest

from app.external.local_engine.submission_state import SubmissionSuccessDetector


def _assess(text: str, **kwargs):
    return SubmissionSuccessDetector.assess_text(
        text=text,
        url=kwargs.pop("url", ""),
        title=kwargs.pop("title", ""),
        before_url=kwargs.pop("before_url", ""),
        before_field_count=kwargs.pop("before_field_count", 0),
        after_field_count=kwargs.pop("after_field_count", None),
        submitted=kwargs.pop("submitted", True),
        **kwargs,
    )


def test_the_aplitrak_page_that_was_refused():
    """The whole page, as captured: a heading and one sentence."""
    evidence = _assess(
        "Junior IT Support Engineer (TR/4071536) Breda, Netherlands\n"
        "Thank you for submitting your application.",
        url="https://www.aplitrak.com/?adid=bXZkcC43NTAwNy4xNTUw",
        before_url="https://www.aplitrak.com/?adid=bXZkcC43NTAwNy4xNTUw",
        before_field_count=5,
        after_field_count=0,
    )
    assert evidence.confirmed
    assert "strong_confirmation_text" in evidence.reasons


@pytest.mark.parametrize(
    "text",
    [
        "Thank you for submitting your application.",
        "Thanks for sending your application",
        "Thank you for completing your application",
        "Vielen Dank fur die Einreichung Ihrer Bewerbung",
        "Merci pour l envoi de votre candidature",
        "Bedankt voor het verzenden van je sollicitatie",
    ],
)
def test_a_thanks_that_names_the_submission_is_strong(text):
    assert "strong_confirmation_text" in _assess(text).reasons


@pytest.mark.parametrize(
    "text",
    [
        # The reason the pattern stops at a sentence boundary: this page is
        # ASKING for an application, not acknowledging one.
        "Thank you for your interest. Please complete your application.",
        "Thanks! Sign up for job alerts.",
        "Thank you for visiting our careers page",
        "Thank you for your interest in working with us",
    ],
)
def test_a_thanks_that_names_no_submission_is_not(text):
    assert "strong_confirmation_text" not in _assess(text).reasons


def test_the_wordings_the_literal_list_already_knew_still_pass():
    """The regex is an addition, not a replacement."""
    for text in (
        "Thank you for your application",
        "Thank you for applying",
        "Your application has been received",
        "We have received your application",
    ):
        assert "strong_confirmation_text" in _assess(text).reasons, text
