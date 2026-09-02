from __future__ import annotations

"""Regression tests for the false security hold.

The bug, observed in a real run: a Recruitee application form
(career.quantum-systems.com, an ordinary "My information" page with no
challenge on it) was reported as

    Manuel mudahale gerekiyor: CAPTCHA / e-posta dogrulamasi / 2FA
    [SECURITY-HOLD] challenge still active (two_factor); waiting continues.

and the run sat waiting for a human who had nothing to solve.

Two independent defects produced it, and each is pinned below:

1. ``_compute_security_challenge`` read ``body.inner_text()`` from every frame.
   Chrome returns ``textContent`` -- script source included -- for a body with
   no layout box, so the page's 0x0 YouTube embed and the invisible hCaptcha
   iframe together handed the classifier ~220 KB of base64 and minified
   JavaScript as if the page had shown it.

2. ``"2fa"`` was matched with ``in``. Three characters, no word boundary: it
   hits inside any random token, and ``normalize_text`` turns a
   percent-encoded ``%2Fapi`` into ``2fapi`` as well.
"""

import re

import pytest

from app.external.local_engine.dom_utils import (
    _rendered_body_text,
    classify_security_challenge_text,
)


# --------------------------------------------------------------------------
# 1. text that only looks like a challenge


NOISE = [
    # base64 from the YouTube embed's player payload, verbatim shape
    "kohyomvxfsgf9tksrhdrvtyyyogox6avv7usguoz2fabw1z /owb8d05jaaammpcsmvokvvybkn7",
    # percent-encoded URLs from the hCaptcha frame config: %2Fapi -> "2fapi"
    "assethost=https%3A%2F%2Fapi.example.com&imghost=https%3A%2F%2Fads.example.com",
    # the passive reCAPTCHA notice that Join/Recruitee render on every page
    "This site is protected by reCAPTCHA and the Google Privacy Policy apply.",
    # ordinary application copy
    "Please indicate your German level. Do you currently hold a valid work permit?",
    # a word that merely starts with the marker
    "We use the 2fabric platform for identity.",
    # a marker preceded by a digit
    "Read section 12FA of the policy before applying.",
]


@pytest.mark.parametrize("text", NOISE)
def test_noise_is_not_a_challenge(text: str) -> None:
    assert classify_security_challenge_text(text) is None


# --------------------------------------------------------------------------
# 2. text that really is one, including the hyphenated spellings that the
#    space-separated markers could never match before


REAL = [
    ("Enter the 2FA code from your authenticator app", "two_factor"),
    ("Please enter your two-factor authentication code", "two_factor"),
    ("Enter the one-time password we just sent", "two_factor"),
    ("Zwei-Faktor-Authentifizierung erforderlich", "two_factor"),
    ("Bitte geben Sie den Bestatigungscode ein", "email_verification"),
    ("bekraeft din e-mail", "email_verification"),
    ("Check your email for a verification code", "email_verification"),
    ("I'm not a robot", "captcha"),
    ("Please drag the element to the place", "captcha"),
    ("Robot olmadiginizi dogrulayin", "captcha"),
]


@pytest.mark.parametrize("text,kind", REAL)
def test_real_challenge_is_classified(text: str, kind: str) -> None:
    assert classify_security_challenge_text(text) == kind


def test_active_captcha_dom_wins_without_any_text() -> None:
    """A visible widget is a challenge even on a page that says nothing."""
    assert classify_security_challenge_text("", active_captcha=True) == "captcha"


# --------------------------------------------------------------------------
# 3. only rendered text may be classified


class _Scope:
    """Minimal stand-in for a Playwright Page/Frame."""

    def __init__(self, result=None, raises: Exception | None = None) -> None:
        self.result = result
        self.raises = raises
        self.script = ""

    def evaluate(self, script: str, *args, **kwargs):
        self.script = script
        if self.raises is not None:
            raise self.raises
        return self.result


def test_rendered_body_text_measures_the_body_before_reading_it() -> None:
    """The zero-size guard is the fix; innerText alone reintroduces the bug."""
    scope = _Scope(result="visible copy")
    assert _rendered_body_text(scope) == "visible copy"
    assert "getBoundingClientRect" in scope.script
    assert re.search(r"rect\.width\s*<\s*1", scope.script)
    assert "innerText" in scope.script


def test_rendered_body_text_is_capped() -> None:
    scope = _Scope(result="x" * 500_000)
    assert len(_rendered_body_text(scope)) == 120_000


def test_rendered_body_text_survives_a_dead_frame() -> None:
    """A frame that navigated away must not take the run down with it."""
    scope = _Scope(raises=RuntimeError("Execution context was destroyed"))
    assert _rendered_body_text(scope) == ""
