"""A date picker's own month/year selects are not the question.

From a captured run against a live ATS::

    combobox 'When are you available to start working with...'  answer='Immediately'
       -> Dropdown eşleşmedi/seçilemedi: Immediately; seçenekler=[]
    combobox 'September'  answer='2024'
       -> Alan DOM'dan kayboldu

and the supervisor followed it in: ``action=run_form target='Switch to next
month'``. The engine was writing a semantic answer into a calendar's furniture,
corrupting the widget, leaving the real question unanswered and burning model
calls wandering between months.

``FormEngine._is_calendar_part`` classifies an option list as a calendar's month
or year control so the policy layer can set today instead. These tests pin that
classifier, including the cases where it must stay quiet: a false positive here
would hijack a genuine dropdown that happens to contain a month name.
"""

import pytest

from app.external.local_engine.form_engine import FormEngine

MONTHS_EN = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def test_month_list_is_recognised():
    assert FormEngine._is_calendar_part(MONTHS_EN) == "month"


def test_year_list_is_recognised():
    years = [str(y) for y in range(2018, 2032)]
    assert FormEngine._is_calendar_part(years) == "year"


def test_a_real_dropdown_is_not_a_calendar():
    """The classifier must not capture ordinary questions."""
    assert FormEngine._is_calendar_part(
        ["Immediately", "1 month", "2 months", "3 months or more"]
    ) == ""
    assert FormEngine._is_calendar_part(
        ["Yes", "No", "Prefer not to say"]
    ) == ""
    assert FormEngine._is_calendar_part(
        ["None", "Conversational", "Professional", "Native or bilingual"]
    ) == ""


def test_a_single_month_name_among_choices_is_not_a_calendar():
    """"May" is also a word. One month name does not make a date picker."""
    assert FormEngine._is_calendar_part(
        ["May", "Might", "Will not", "Undecided"]
    ) == ""


def test_short_lists_are_ignored():
    assert FormEngine._is_calendar_part([]) == ""
    assert FormEngine._is_calendar_part(["January", "February"]) == ""


def test_empty_options_are_not_a_calendar():
    """The first failed attempt saw options=[]; that must not classify."""
    assert FormEngine._is_calendar_part(["", "  ", None]) == ""


@pytest.mark.parametrize("options", [MONTHS_EN, MONTHS_SHORT])
def test_month_variants(options):
    assert FormEngine._is_calendar_part(options) == "month"


def test_year_list_rejects_non_year_numbers():
    """Quantities are not years."""
    assert FormEngine._is_calendar_part(["1", "2", "3", "4", "5", "10"]) == ""


def test_abbreviations_do_not_create_false_positives():
    """Adding 3-letter forms must not hijack ordinary short-code dropdowns.

    "may", "mar", "sep" and "dec" are also ordinary words and prefixes, so the
    60% threshold is what keeps this safe. These are lists a real ATS offers.
    """
    assert FormEngine._is_calendar_part(["USD", "EUR", "GBP", "JPY", "CHF"]) == ""
    assert FormEngine._is_calendar_part(["Mr", "Mrs", "Ms", "Dr", "Prof"]) == ""
    assert FormEngine._is_calendar_part(
        ["BSc", "MSc", "PhD", "MBA", "Other"]
    ) == ""
    assert FormEngine._is_calendar_part(
        ["Remote", "Hybrid", "On-site", "Flexible"]
    ) == ""
    # A list where exactly one entry collides must stay under the threshold.
    assert FormEngine._is_calendar_part(
        ["May", "June bug", "Something", "Another", "Fifth"]
    ) == ""
