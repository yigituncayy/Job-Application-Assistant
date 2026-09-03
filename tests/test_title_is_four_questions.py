"""One word, four questions: what a "Title" control is actually asking.

Every string here was read off a live form. Infoniqa labels a chooser "Title"
and offers DI (FH) / Dipl.-Ing. / Eng. / Mag. (FH) / Mast. / PhD -- academic
titles, not Mr/Mrs -- and labels the next one "Master´s degree" while offering
BA / BSc / MSc / MBA, which is a degree list and not a master's question.

PROFILE-FIRST claimed the first one as the honorific, went looking for the
profile's "Mr" among those options, did not find it, and skipped the field, so
the planner that knows the applicant's degree never saw it. Both boxes reached
a real employer empty.

The rule these pin: A LIST IS EVIDENCE AND A LABEL IS NOT. And the one that
must never bend -- a degree is answered from the applicant's own record and
never above it.
"""

from __future__ import annotations

import pytest

from app.external.local_engine.ai.form_agent_v2 import (
    classify_intent,
    degree_option,
    looks_like_degree_options,
    looks_like_salutation_options,
    policy_action,
)
from app.external.local_engine.form_engine import FormEngine
from app.external.local_engine.models import DetectedField

#: The applicant's real record: one bachelor's degree, nothing above it.
APPLICANT = {
    "personal": {"honorific": "Mr"},
    "education": [
        {
            "school": "Anadolu University",
            "degree": "B.Sc.",
            "major": "Computer Engineering",
            "description": "Bachelor's degree in Computer Engineering.",
        }
    ],
}

INFONIQA_TITLE = ["DI (FH)", "Dipl.-Ing.", "Eng.", "GBA (TU)", "Mag. (FH)", "Mast.", "PhD", "PhD BA"]
INFONIQA_DEGREE = ["BA", "BA/MA", "BSc", "BSc, MSc", "MAS", "MBA", "MSc", "MSc BA"]
SALUTATIONS = ["Mr", "Mrs", "Ms", "Dr"]
AUSTRIAN_MIXED = ["Herr", "Frau", "Mag.", "Dr.", "DI"]


def _field(label: str, options: list[str], kind: str = "select") -> DetectedField:
    return DetectedField(key="k", fingerprint="x", kind=kind, label=label, options=options)


def _answer(label: str, options: list[str]) -> str:
    intent = classify_intent(label, "", kind="select", options=options)
    plan = policy_action(
        intent, options=options, facts={}, applicant=APPLICANT, job={},
        required=False, question=label, kind="select",
    )
    return str((plan or {}).get("value") or "")


# ---------------------------------------------------------------------------
# The firewall releases what it cannot answer
# ---------------------------------------------------------------------------

def test_a_title_offering_degrees_is_not_the_honorific():
    """The failure itself: PROFILE-FIRST claimed it and then skipped it."""
    assert FormEngine._semantic_profile_kind(_field("Title", INFONIQA_TITLE)) == ""


def test_a_title_offering_forms_of_address_still_is_the_honorific():
    assert FormEngine._semantic_profile_kind(_field("Title", SALUTATIONS)) == "honorific"


def test_a_free_text_title_is_untouched():
    """With no options to read, the label beside First Name is the evidence."""
    assert FormEngine._semantic_profile_kind(
        _field("Title", [], kind="text")
    ) == "honorific"


def test_an_unrecognised_title_list_is_released_rather_than_skipped():
    """A job-title chooser must reach the planner, not be answered "Mr"."""
    assert FormEngine._semantic_profile_kind(
        _field("Title", ["Senior Engineer", "Team Lead", "Manager"])
    ) == ""


# ---------------------------------------------------------------------------
# The options decide, in every language the label happens to be in
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("label", ["Title", "Titel", "Titolo", "Titre"])
def test_the_degree_list_wins_over_the_salutation_wording(label):
    assert classify_intent(label, "", kind="select", options=INFONIQA_TITLE) == "ACADEMIC_DEGREE_TITLE"


def test_a_mixed_austrian_salutation_list_stays_a_salutation():
    """Herr/Frau beside Mag./Dr./DI is asking how to address the person."""
    assert looks_like_salutation_options(AUSTRIAN_MIXED)
    assert classify_intent("Title", "", kind="select", options=AUSTRIAN_MIXED) != "ACADEMIC_DEGREE_TITLE"


def test_a_country_list_is_not_a_degree_list():
    assert not looks_like_degree_options(["Austria", "Germany", "Turkey", "Switzerland"])


def test_plain_salutations_are_not_a_degree_list():
    assert not looks_like_degree_options(SALUTATIONS)


# ---------------------------------------------------------------------------
# A degree is never overstated
# ---------------------------------------------------------------------------

def test_the_applicants_own_abbreviation_wins_when_it_is_offered():
    assert _answer("Master´s degree", INFONIQA_DEGREE) == "BSc"


def test_the_nearest_honest_title_is_taken_when_the_abbreviation_is_absent():
    assert _answer("Title", INFONIQA_TITLE) == "Eng."


def test_a_list_of_only_higher_degrees_declines():
    """Dipl.-Ing./MSc/PhD for a bachelor holder is a false credential. An
    empty optional box is the honest outcome; there is no smallest lie."""
    assert degree_option(["Dipl.-Ing.", "Mag.", "MSc", "PhD"], {}, APPLICANT) == ""


def test_a_combined_option_claiming_a_master_is_refused():
    """"BSc, MSc" says both. Only the plain bachelor rows are truthful."""
    assert degree_option(["BSc, MSc", "MSc BA", "BA/MA"], {}, APPLICANT) == ""


def test_an_option_the_table_cannot_read_is_never_guessed():
    """"GBA (TU)" means nothing here, and an unearned credential is the one
    thing this engine may not put on an application."""
    assert degree_option(["GBA (TU)"], {}, APPLICANT) == ""


def test_level_words_are_understood_as_well_as_abbreviations():
    assert _answer("Highest education level", ["High school", "Bachelor", "Master", "PhD"]) == "Bachelor"
    assert _answer("Education level", ["Lisans", "Yüksek Lisans", "Doktora"]) == "Lisans"


def test_an_applicant_with_no_recorded_degree_declines():
    assert degree_option(INFONIQA_DEGREE, {}, {"education": []}) == ""
