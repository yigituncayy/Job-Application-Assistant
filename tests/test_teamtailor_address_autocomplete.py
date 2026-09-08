"""Teamtailor's address box: why "Kadikoy" was typed fifty times and never picked.

Live evidence, Inventio.IT (Danish Teamtailor, Google Places behind the box):

    [AUTOCOMPLETE] Address: arama Enter ile çalıştırıldı; 4 satır
    [AUTOCOMPLETE] Address: 'Kadikoy, İstanbul, Türkiye' ile yeniden aranıyor
    [AUTOCOMPLETE] Address: 'Kadikoy Istanbul Turkiye' ile yeniden aranıyor
    [AUTOCOMPLETE] Address: 'Kadikoy' ile yeniden aranıyor
    [AUTOCOMPLETE] Address: arama bütçesi doldu

The four rows were never suggestions. Read off the live tab, the engine's
document-wide option sweep returned the SITE NAVIGATION -- ['Start', 'Job',
'Data og privatliv', 'Administrer cookies'] -- which is option-shaped, always
visible, and therefore ended every "wait for the list" in zero milliseconds
while the Places list was still on its way. Three defects, one field:

* the rows were read from the page instead of from the control's own listbox
  (``aria-controls="id_…-location-listbox"``);
* a district is not a place a places API knows -- "Kadikoy, Istanbul, Türkiye"
  answers with a shopping centre and a beach, "Istanbul" answers with
  "Istanbul, Turkey" on the first try;
* the row was clicked and then compared 110ms later, before the widget had
  written its own value back.

    .venv/Scripts/python.exe -m pytest tests/test_teamtailor_address_autocomplete.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.form_engine import FormEngine  # noqa: E402
from app.external.local_engine.models import DetectedField  # noqa: E402

#: What Google Places answers "Istanbul" with, in the order the live tab showed.
PLACES_ROWS = ["Istanbul, Turkey", "Istanbul Airport, 34275 Arnavutköy, Turkey"]

#: Teamtailor's own navigation, which the document-wide sweep used to return.
SITE_CHROME = ["Start", "Job", "Data og privatliv", "Administrer cookies"]


class FakePage:
    def wait_for_timeout(self, ms: int) -> None:
        pass


class OwnPopupLocator:
    """A control whose ``aria-controls`` listbox answers, or does not exist."""

    def __init__(self, rows):
        self.rows = rows

    def evaluate(self, script: str, arg=None):
        if "cfg.containers" in script:      # _own_popup_option_texts
            return self.rows
        raise AssertionError(f"unexpected script: {script[:60]}")


class PageWideScope:
    def evaluate(self, script: str, arg=None):
        return list(SITE_CHROME)


def engine_with(rows) -> tuple[FormEngine, OwnPopupLocator]:
    engine = FormEngine.__new__(FormEngine)
    engine.page = FakePage()
    engine._scope = PageWideScope()
    return engine, OwnPopupLocator(rows)


class OwnPopupTests(unittest.TestCase):
    def test_the_controls_own_listbox_is_what_is_read(self) -> None:
        engine, target = engine_with(PLACES_ROWS)
        self.assertEqual(engine._visible_dropdown_option_texts(target), PLACES_ROWS)

    def test_an_empty_own_listbox_is_an_answer_not_a_reason_to_sweep(self) -> None:
        # THE DEFECT. Its list had not arrived yet; the page had a navigation
        # bar; the engine matched the address against "Administrer cookies".
        engine, target = engine_with([])
        self.assertEqual(engine._visible_dropdown_option_texts(target), [])

    def test_a_control_that_owns_nothing_still_falls_back_to_the_page(self) -> None:
        # react-select portals and Lever's bare divs have no aria-controls;
        # None means "cannot attribute a popup", and they keep the old read.
        engine, target = engine_with(None)
        self.assertEqual(engine._visible_dropdown_option_texts(target), SITE_CHROME)

    def test_the_wait_no_longer_ends_on_someone_elses_menu(self) -> None:
        engine, target = engine_with([])
        engine._check_cancelled = lambda: None
        self.assertEqual(engine._wait_for_real_dropdown_options(300, target), [])


class TermMatchTests(unittest.TestCase):
    """A places API answers the SEARCH, not the applicant's full address."""

    def test_a_row_that_contains_the_searched_term_is_accepted(self) -> None:
        engine = FormEngine.__new__(FormEngine)
        engine.page = FakePage()
        clicked: list[str] = []

        def click(target, choice, aliases):
            clicked.append(choice)
            return choice in PLACES_ROWS

        engine._click_visible_dropdown_choice = click
        engine._await_dropdown_commit = lambda target, expected, budget_ms=900: True
        engine._dropdown_aliases = staticmethod(lambda answer: [])

        picked = engine._pick_matching_option(
            None, "Kadikoy, Istanbul, Türkiye", "Istanbul", PLACES_ROWS
        )
        self.assertTrue(picked)
        self.assertEqual(clicked[-1], "Istanbul, Turkey")

    def test_a_short_term_cannot_drag_in_an_unrelated_row(self) -> None:
        engine = FormEngine.__new__(FormEngine)
        engine.page = FakePage()
        engine._click_visible_dropdown_choice = lambda *a, **k: False
        engine._dropdown_aliases = staticmethod(lambda answer: [])
        self.assertIsNone(
            engine._pick_matching_option(None, "Berlin", "Ist", PLACES_ROWS)
        )


class ProfileAddress:
    personal = {
        "first_name": "Yigit", "last_name": "Tuncay",
        "country_residence": "Türkiye", "city": "Istanbul",
        "district": "Kadikoy", "street_address": "Kadikoy, Istanbul, Türkiye",
    }


class Job:
    def __init__(self, location: str):
        self.location = location


class AnswerEngine:
    profile = ProfileAddress()


ADDRESS_FIELD = DetectedField(
    key="e4",
    fingerprint="teamtailor-address",
    kind="combobox",
    label="Address",
    required=True,
    context_text="Personlige oplysninger Fornavn Efternavn E-mail Telefon Adresse",
)


class AddressAnswerTests(unittest.TestCase):
    """A district is only read where it means something."""

    def _answer(self, job_location: str) -> str:
        engine = FormEngine.__new__(FormEngine)
        engine.answer_engine = AnswerEngine()
        engine.job = Job(job_location)
        return engine._deterministic_profile_answer(ADDRESS_FIELD)

    def test_a_foreign_advert_is_answered_with_the_city(self) -> None:
        self.assertEqual(self._answer("Viby J, Denmark"), "Istanbul")

    def test_an_advert_with_no_location_is_not_home(self) -> None:
        self.assertEqual(self._answer(""), "Istanbul")

    def test_a_turkish_advert_keeps_the_full_address(self) -> None:
        self.assertEqual(
            self._answer("Istanbul, Türkiye"), "Kadikoy, Istanbul, Türkiye"
        )


if __name__ == "__main__":
    unittest.main()
