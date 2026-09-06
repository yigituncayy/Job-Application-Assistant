"""Regressions from the actual Lenovo and Rippling forms (September 2026)."""
from types import SimpleNamespace

import pytest

from app.external.local_engine.answer_engine import AnswerEngine
from app.external.local_engine.form_engine import FormEngine
from app.external.local_engine.models import DetectedField
from app.external.local_engine.ai.form_agent_v2 import classify_intent


@pytest.mark.parametrize("label,hint,expected", [
    ("Country/Region *", "country/region * 8160 8160", "Country"),
    ("State *", "state * 8161 8161 address-level1", "Province / State"),
    ("City *", "city * 8163", "City"),
])
def test_live_location_label_survives_repair(label, hint, expected):
    repaired = FormEngine._repair_extracted_label(
        label, kind="select", semantic_hint=hint, context="Personal Information",
    )
    assert repaired == expected


def test_workday_authorization_question_is_not_renamed_country():
    label = "Do you currently have the right/entitlement to work in the country where the job is located?"
    assert FormEngine._repair_extracted_label(
        label, kind="radio", semantic_hint="country", context="Application Questions",
    ) == label


def test_missing_portfolio_does_not_fall_through_to_german_city_alias():
    engine = AnswerEngine.__new__(AnswerEngine)
    engine.profile = SimpleNamespace(personal={"city": "Istanbul"}, preferences={})
    request = SimpleNamespace(context_text="", required=False)
    assert engine._profile_answer("Website / Portfolio", request, None) is None


def test_rippling_website_stays_a_website_profile_fact():
    field = DetectedField(key="website", fingerprint="website", kind="url", label="Website / Portfolio")
    assert FormEngine._semantic_profile_kind_by_label(field) == "website"


def test_current_position_in_avature_dataset_is_work_history():
    context = "Company Position title Is current position? Select an option Yes No Start date Remove Add Another"
    assert classify_intent("Is current position?", context, kind="select", options=["Yes", "No"]) == "WORK_HISTORY_CURRENT"


def test_major_does_not_borrow_availability_from_adjacent_start_date():
    context = "Major/Field of Study Degree Type University Start date End date Remove Add Another"
    assert classify_intent("Major/Field of Study", context, kind="text") == "EDUCATION_HISTORY_MAJOR"


def test_skill_chips_do_not_turn_search_box_into_language_question():
    assert classify_intent("Type to add skills", "English German Technical Proficiency", kind="text") == "UNKNOWN"
