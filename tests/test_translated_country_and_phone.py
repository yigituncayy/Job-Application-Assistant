"""A form in another language still names the applicant's country and phone.

Both failures below were measured on the live Dutch page
https://www.synergiecareers.be/nl/jobs/.../technical-support/ :

  * the phone widget's country select offered 245 rows, none of them with a
    dial code and Türkiye spelled "Turkije"; no probe matched it, so the
    number would have been written under Belgium's +32;
  * the advert's attribute list says "WERKERVARING 1-2 jaar", that advert is
    the context every field on the page inherits, and the applicant's own
    "Phone Number" was classified as an employer's phone -- a fact no profile
    holds, so the policy stopped the whole application with manual_required.

    .venv/Scripts/python.exe -m unittest tests.test_translated_country_and_phone
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.country_names import (  # noqa: E402
    is_turkiye_option,
    turkiye_js,
)
from app.external.local_engine.ai.intent_classification import classify_intent  # noqa: E402
from app.external.local_engine.ai.intent_history import employment_card_context  # noqa: E402


#: The advert, as the extractor handed it to every field on that page.
DUTCH_ADVERT = (
    "Vacatures Kantoren Werknemers Werkgevers Wie zijn wij Aanmelden Terug "
    "naar resultaten Opslaan Delen TECHNICAL SUPPORT LOCATIE 2480 DESSEL "
    "JOBCATEGORIE bouw CONTRACTTYPE vaste job SHIFT(EN) Dagwerk WERKREGIME "
    "voltijds WERKERVARING 1-2 jaar LAATSTE AANPASSING 21/09/2026 Wat zal je "
    "job inhouden? Heb je een technische achtergrond? Wat zoeken we? Als "
    "technical support medewerker heb je een bachelor Elektromechanica."
)

EMPLOYMENT_CARD = (
    "Work experience Employer Job title Start date End date "
    "Reason for leaving Supervisor phone"
)


class TranslatedCountryRowTests(unittest.TestCase):
    """The row's ISO value speaks before its wording does."""

    def test_a_translated_row_is_still_turkiye(self):
        for shown, value in (
            ("Turkije", "TR"),      # nl, as the live select spells it
            ("Türkei", "TR"),       # de
            ("Turquie", ""),        # fr, name only
            ("Turkiet", ""),        # sv
            ("Turcja", ""),         # pl
            ("Türkiye", "792"),
            ("Bilinmeyen", "TR"),   # the value alone is enough
            ("+90 TR - Türkiye", ""),
        ):
            with self.subTest(option=shown):
                self.assertTrue(is_turkiye_option(shown, value))

    def test_a_neighbouring_country_is_not_turkiye(self):
        for shown, value in (
            ("Turkmenistan", "TM"),
            ("Turks- en Caicoseilanden", "TC"),
            ("België", "BE"),
            ("Duitsland", "DE"),
            ("Tunesië", "TN"),
        ):
            with self.subTest(option=shown):
                self.assertFalse(is_turkiye_option(shown, value))

    def test_the_browser_side_test_is_one_expression(self):
        script = turkiye_js()
        self.assertIn("const isTurkiye=", script)
        self.assertIn("turkije", script)
        # No probe may keep a private copy of the list any more.
        for module in (
            "app/external/local_engine/form_engine/phone.py",
            "app/external/local_engine/account_flow.py",
        ):
            source = (ROOT / module).read_text(encoding="utf-8")
            self.assertNotIn("turkey|turkiye|turquia", source, module)


class AdvertIsNotAnEmploymentCardTests(unittest.TestCase):
    """A word in the job advert does not own the applicant's own fields."""

    def test_the_advert_is_not_a_card(self):
        self.assertFalse(employment_card_context(DUTCH_ADVERT))

    def test_a_real_card_still_is_one(self):
        self.assertTrue(employment_card_context(EMPLOYMENT_CARD))

    def test_the_applicants_phone_stays_his_own(self):
        self.assertNotEqual(
            classify_intent("Phone Number", DUTCH_ADVERT, kind="tel", options=[]),
            "WORK_HISTORY_PHONE",
        )

    def test_a_card_phone_is_still_the_employers(self):
        self.assertEqual(
            classify_intent("Phone", EMPLOYMENT_CARD, kind="tel", options=[]),
            "WORK_HISTORY_PHONE",
        )


if __name__ == "__main__":
    unittest.main()
