"""The Helion application on Ashby, question by question.

Read off the live page after the run: three of the answers on it were wrong
and each one failed somewhere different.

* The export-control toggle is a hidden checkbox between two buttons. Its
  question mark sits mid-paragraph, so the label recovery found no question,
  took the last thing in the context blob -- the "No" button -- and a control
  labelled "No" was answered Yes for an applicant who is not a US person.
* Race and Veteran Status were declined on behalf of an applicant whose
  profile says White.
* Citizenship is a plain text box; NATIONALITY counted as "searchable", so the
  engine spent five spellings of Türkiye hunting a suggestion list that does
  not exist.
"""

from __future__ import annotations

from pathlib import Path

import pytest


EXPORT_CONTROL = (
    "The Company complies with U.S. export-control laws and may need to "
    "determine whether export authorization is required for this role. For "
    'export-control purposes only, are you a "U.S. person"? For this purpose, '
    'a "U.S. person" includes a U.S. citizen, U.S. national, lawful permanent '
    "resident/green card holder, person granted asylum or refugee status, or "
    "other protected individual under 8 U.S.C. 1324b(a)(3)."
)


def _toggle_field(context_text: str):
    from app.external.local_engine.models import DetectedField

    return DetectedField(
        key="k1", fingerprint="f1", kind="checkbox", label="Yes No",
        options=["Yes", "No"], required=True, value="", valid=True, error="",
        context_text=context_text, top=0, frame_url="", dom_id="", accept="",
    )


def test_the_whole_question_is_recovered_not_the_button_underneath_it():
    from app.external.local_engine.form_engine import FormEngine

    label = FormEngine._context_question_label(
        _toggle_field(f"{EXPORT_CONTROL}*|Yes|No")
    )
    assert 'are you a "U.S. person"?' in label
    assert "export-control" in label
    assert label.strip().lower() not in {"no", "yes"}


def test_a_context_of_nothing_but_answer_captions_yields_no_label():
    from app.external.local_engine.form_engine import FormEngine

    assert FormEngine._context_question_label(_toggle_field("Yes|No")) == ""


@pytest.mark.parametrize(
    "location", ["Everett, WA, United States", "Istanbul, Türkiye"]
)
def test_a_us_person_question_is_answered_from_citizenship_not_from_the_role(location):
    """It asks who the applicant IS. The role's country cannot answer it."""
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent(
        EXPORT_CONTROL, EXPORT_CONTROL, kind="checkbox", options=["Yes", "No"]
    )
    plan = policy_action(
        intent, options=["Yes", "No"],
        facts={}, applicant={"personal": {"country_citizenship": "Türkiye"}},
        job={"location": location}, required=True,
        question=EXPORT_CONTROL, kind="checkbox",
    )
    assert plan is not None
    assert plan["value"] == "No"


RACE_OPTIONS = [
    "Hispanic or Latino",
    "White (Not Hispanic or Latino)",
    "Black or African American (Not Hispanic or Latino)",
    "Asian (Not Hispanic or Latino)",
    "Two or More Races (Not Hispanic or Latino)",
    "Decline to self-identify",
]

VETERAN_OPTIONS = [
    "I identify as one or more of the classifications of protected veteran listed above",
    "I am not a protected veteran",
    "I decline to self-identify for protected veteran status",
]


@pytest.mark.parametrize(
    "question, options, stated, expected",
    [
        ("Race", RACE_OPTIONS, {"race": "White"}, "White (Not Hispanic or Latino)"),
        (
            "Veteran Status", VETERAN_OPTIONS,
            {"veteran_status": "I am not a protected veteran"},
            "I am not a protected veteran",
        ),
        ("Gender", ["Male", "Female", "Decline to self-identify"], {"gender": "Male"}, "Male"),
    ],
)
def test_a_recorded_demographic_fact_is_used_instead_of_declining(
    question, options, stated, expected
):
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent(question, "", kind="radio", options=options)
    plan = policy_action(
        intent, options=options, facts={}, applicant={"personal": dict(stated)},
        job={"location": "Everett, WA, United States"}, required=True,
        question=question, kind="radio",
    )
    assert plan is not None
    assert plan["value"] == expected


def test_an_unrecorded_demographic_is_still_declined_never_guessed():
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    question = "Voluntary Self-Identification of Disability"
    options = [
        "Yes, I have a disability", "No, I do not have a disability",
        "I do not want to answer",
    ]
    intent = classify_intent(question, "", kind="radio", options=options)
    plan = policy_action(
        intent, options=options, facts={}, applicant={"personal": {"race": "White"}},
        job={"location": "Everett, WA, United States"}, required=True,
        question=question, kind="radio",
    )
    assert plan is not None
    assert plan["value"] == "I do not want to answer"


def test_a_free_text_country_box_gets_the_english_name():
    """No option list to match, so the only thing that matters is that the
    form and its ASCII validator accept what is typed."""
    from app.external.local_engine.ai.form_agent_v2 import policy_action

    plan = policy_action(
        "NATIONALITY", options=[], facts={},
        applicant={"personal": {"country_citizenship": "Türkiye"}},
        job={"location": "Everett, WA, United States"}, required=True,
        question="Nationality", kind="text",
    )
    assert plan is not None
    assert plan["value"] == "Turkey"


def test_an_option_list_still_takes_the_form_s_own_spelling():
    from app.external.local_engine.ai.form_agent_v2 import policy_action

    plan = policy_action(
        "CITIZENSHIP_COUNTRY", options=["Germany", "Türkiye", "United States"],
        facts={}, applicant={"personal": {"country_citizenship": "Türkiye"}},
        job={"location": "Everett, WA, United States"}, required=True,
        question="Country of citizenship", kind="select",
    )
    assert plan is not None
    assert plan["value"] == "Türkiye"

#: The federal disability section, in four of the wordings it actually ships
#: with. One recorded string has to answer all of them.
DISABILITY_OPTION_SETS = [
    [
        "Yes, I have a disability, or have had one in the past",
        "No, I do not have a disability and have not had one in the past",
        "I do not want to answer",
    ],
    [
        "Yes, I have a disability, or have had one in the past",
        "No, I don't have a disability, or a history/record of having a disability",
        "I don't wish to answer",
    ],
    [
        "Yes, I have a disability (or previously had a disability)",
        "No, I do not have a disability",
        "I do not wish to answer",
    ],
    ["Yes", "No", "I do not wish to answer"],
]


@pytest.mark.parametrize("options", DISABILITY_OPTION_SETS)
def test_one_recorded_disability_answer_matches_every_wording(options):
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action
    from app.answer_engine import AnswerEngine

    question = "Voluntary Self-Identification of Disability"
    stated = {"disability_status": "No, I do not have a disability"}
    intent = classify_intent(question, "", kind="radio", options=options)
    plan = policy_action(
        intent, options=options, facts={}, applicant={"personal": stated},
        job={"location": "Everett, WA, United States"}, required=True,
        question=question, kind="radio",
    )
    assert plan is not None
    assert plan["value"].casefold().startswith("no")
    # The Easy Apply engine keeps its own copy of this rule and must agree.
    assert AnswerEngine._stated_spellings("No, I do not have a disability")

#: Questions that used to stop the run or take a decline, now answered from
#: what the applicant recorded. "Convicted of a felony" is here because it
#: carries neither of the words the classifier used to look for.
RECORDED_FACT_QUESTIONS = [
    ("Have you ever been convicted of a felony?", ["Yes", "No"], "No"),
    ("Have you ever been convicted of a misdemeanor?", ["Yes", "No"], "No"),
    (
        "Are you related to or in a relationship with anyone who works at Helion?",
        ["Yes", "No"], "No",
    ),
    ("Are you a politically exposed person?", ["Yes", "No"], "No"),
    ("Were you referred from a government official?", ["Yes", "No"], "No"),
]

RECORDED_PERSONAL = {
    "criminal_record": "No",
    "related_to_employee": "No",
    "politically_exposed": "No",
    "government_official": "No",
    "pronouns": "He/Him",
}


@pytest.mark.parametrize("question, options, expected", RECORDED_FACT_QUESTIONS)
def test_a_recorded_answer_settles_the_question_in_both_engines(
    question, options, expected
):
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent(question, question, kind="radio", options=options)
    plan = policy_action(
        intent, options=options, facts={},
        applicant={"personal": dict(RECORDED_PERSONAL)},
        job={"location": "Everett, WA, United States"}, required=True,
        question=question, kind="radio",
    )
    assert plan is not None
    assert plan["value"] == expected


def test_a_pronouns_box_is_not_an_unknown_question():
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    question = (
        "In order for us to create a more inclusive environment, we would "
        "like to know what are your pronouns?"
    )
    intent = classify_intent(question, question, kind="text", options=[])
    assert intent == "VOLUNTARY_DEMOGRAPHICS"
    plan = policy_action(
        intent, options=[], facts={},
        applicant={"personal": dict(RECORDED_PERSONAL)}, job={},
        required=False, question=question, kind="text",
    )
    assert plan is not None
    assert plan["value"] == "He/Him"


def test_an_unrecorded_pronouns_box_is_still_left_alone():
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    question = "What are your pronouns?"
    intent = classify_intent(question, question, kind="text", options=[])
    plan = policy_action(
        intent, options=[], facts={}, applicant={}, job={},
        required=False, question=question, kind="text",
    )
    assert plan is not None
    assert plan["action"] == "skip_optional"

# ---------------------------------------------------------------------------
# The Devis application on JazzHR, read off the live page
# ---------------------------------------------------------------------------


def test_a_no_answer_select_is_not_an_answer():
    """JazzHR parks every questionnaire select on "-- No answer --" and its
    citizenship select on "No answer". Both counted as answered, so four
    required questions were never asked and the gate called the form clean."""
    from app.external.local_engine.form_engine import FormEngine

    for placeholder in ("No answer", "-- No answer --", "no answer"):
        assert FormEngine._looks_like_placeholder(placeholder)
    # A decline is a real answer and must stay one.
    assert not FormEngine._looks_like_placeholder("Decline to answer")


@pytest.mark.parametrize(
    "question",
    [
        "This position is performed on-site in Washington, DC five days per "
        "week. Do you have any concerns with a full-time on-site schedule?",
        "Our client requires all contractor personnel to pass a federal "
        "five-year background investigation (SF-85P). Do you have any "
        "concerns with the background investigation process?",
    ],
)
def test_a_concerns_question_is_about_the_objection_not_its_subject(question):
    """Both were answered Yes -- the applicant objecting to the job's own
    terms -- because the words inside carried the classification."""
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    options = ["Yes", "No"]
    intent = classify_intent(question, question, kind="select", options=options)
    assert intent == "NO_CONCERNS"
    plan = policy_action(
        intent, options=options, facts={}, applicant={},
        job={"location": "Washington, DC"}, required=True,
        question=question, kind="select",
    )
    assert plan is not None
    assert plan["value"] == "No"


def test_a_citizenship_status_list_names_the_applicant_s_status():
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    question = "What's your citizenship / employment eligibility?"
    options = [
        "I am a U.S. Citizen/Permanent Resident",
        "Non-citizen allowed to work for any employer",
        "Non-citizen allowed to work for current employer",
        "Non-citizen seeking work authorization",
        "I am a Canadian Citizen/Permanent Resident",
        "Other",
    ]
    intent = classify_intent(question, question, kind="select", options=options)
    plan = policy_action(
        intent, options=options,
        facts={"eu_work_authorized": False},
        applicant={"personal": {"country_citizenship": "Türkiye"}},
        job={"location": "Washington, DC"}, required=True,
        question=question, kind="select",
    )
    assert plan is not None
    assert plan["value"] == "Non-citizen seeking work authorization"


def test_a_commute_question_with_three_rows_takes_the_truthful_one():
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    question = "Do you live within commuting distance to Washington, D.C.?"
    options = [
        "I live within commuting distance to D.C.",
        "I do not live within commuting distance to D.C. but am open to "
        "self-relocation (no relocation stipend is provided for this role).",
        "I do not live within commuting distance to D.C. and am not open to "
        "self-relocation.",
    ]
    intent = classify_intent(question, question, kind="select", options=options)
    plan = policy_action(
        intent, options=options, facts={"willing_to_relocate": True},
        applicant={"personal": {"city": "Istanbul", "country_residence": "Türkiye"}},
        job={"location": "Washington, DC"}, required=True,
        question=question, kind="select",
    )
    assert plan is not None
    assert plan["value"].startswith("I do not live within commuting distance")
    assert "but am open to self-relocation" in plan["value"]


def test_a_signature_date_is_today_not_the_applicant_s_birthday():
    from datetime import date

    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent("Date", "Name Date", kind="date", options=[])
    assert intent == "SIGNATURE_DATE"
    plan = policy_action(
        intent, options=[], facts={},
        applicant={"personal": {"date_of_birth": "2000-01-15"}}, job={},
        required=False, question="Date", kind="date",
    )
    assert plan is not None
    assert plan["value"] == date.today().isoformat()


def test_a_start_date_is_still_not_a_signature_date():
    from app.external.local_engine.ai.form_agent_v2 import classify_intent

    assert classify_intent(
        "Date", "When can you start? | Start date", kind="date", options=[]
    ) == "START_AVAILABILITY"

def test_a_decorated_country_row_is_still_the_country():
    """Insight's phone widget commits "🇹🇷 (+90) Türkiye". The engine had asked
    for Turkey, the committed row matched nothing, and a control that was
    already correct took the run to a manual checkpoint."""
    from app.external.local_engine.utils import canonical_country_option

    assert canonical_country_option("🇹🇷 (+90) Türkiye") == "turkiye"
    assert canonical_country_option("Turkey (+90)") == "turkiye"
    assert canonical_country_option("Türkiye") == canonical_country_option("Turkey")
    # Decoration only: a sentence that merely mentions a country is not one.
    assert canonical_country_option("I am not a citizen of Turkey") is None
    assert canonical_country_option("🇺🇸 (+1) United States") != "turkiye"


def test_a_prose_box_asks_the_model_for_a_paragraph():
    """"Why Nascent?" came back as one generic sentence that would have read
    the same for any employer."""
    import inspect

    # The prompt moved out of runtime.py when the coordinator was split into
    # runtime_* mixins; the instruction itself is unchanged, and it lives with
    # the code that answers a field.
    from app.external.local_engine.ai import runtime_answers

    source = inspect.getsource(runtime_answers)
    assert "THIS BOX WANTS A PARAGRAPH" in source
    assert "4-8 sentences" in source

# ---------------------------------------------------------------------------
# The same rules, in the Easy Apply engine
# ---------------------------------------------------------------------------


UKG_DISABILITY_OPTIONS = [
    "Yes, I have a disability, or have had one in the past",
    "No, I do not have a disability and have not had one in the past",
    "I do not want to answer",
]


def test_a_label_that_says_nothing_lets_its_rows_speak():
    """UKG puts the disability statement in a heading and labels the control
    "Please choose one of the options below:". Both engines read UNKNOWN from
    that label, and the dropdown took "I do not want to answer"."""
    from app.answer_engine import AnswerEngine
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    question = "Please choose one of the options below:"
    assert AnswerEngine._stated_demographic_answer(
        question, UKG_DISABILITY_OPTIONS
    ) == "No, I do not have a disability and have not had one in the past"

    intent = classify_intent(
        question, question, kind="select", options=UKG_DISABILITY_OPTIONS
    )
    plan = policy_action(
        intent, options=UKG_DISABILITY_OPTIONS, facts={},
        applicant={"personal": {"disability_status": "No, I do not have a disability"}},
        job={}, required=True, question=question, kind="select",
    )
    assert plan is not None
    assert plan["value"].casefold().startswith("no")


def test_a_bare_yes_no_chooser_is_not_classified_from_its_rows():
    """The rows may only speak when the label is pure furniture AND they name
    a subject. "Yes/No" names nothing."""
    from app.external.local_engine.ai.form_agent_v2 import classify_intent

    assert classify_intent(
        "Please select an option", "", kind="select", options=["Yes", "No"]
    ) == "UNKNOWN"


def test_easy_apply_has_no_concerns_either():
    from app.answer_engine import AnswerEngine, Question

    engine = AnswerEngine.__new__(AnswerEngine)
    for label in (
        "Do you have any concerns with a full-time on-site schedule in Washington, DC?",
        "Do you have any concerns with the background investigation process?",
    ):
        question = Question(
            label=label, field_type="radio", options=["Yes", "No"], required=True
        )
        assert engine._fixed_global_answer(label, question) == "No"


def test_years_question_with_a_typo_still_wants_a_number():
    """Live LinkedIn Easy Apply, 2026-09-07 (Fort Belvoir / DHA GSP TO7).

    The form asked "How may years of working with DISA STIGs do you have?" --
    its own typo. No fixed marker matched "how may years", so the 3-year record
    fell through to the "do you have" branch and the number box was filled
    "Yes". The page answered "Enter a decimal number larger than 0.0".
    """
    from app.answer_engine import AnswerEngine, Question

    engine = AnswerEngine.__new__(AnswerEngine)
    label = "How may years of working with DISA STIGs do you have?"
    question = Question(label=label, field_type="text", options=[], required=True)

    assert engine._derive_experience_answer(question, 3.0) == "3"
    assert engine._stored_answer_fits("Yes", label, question) is False


def test_no_skill_is_claimed_beyond_three_years():
    """The same page reported 6 years of Linux and 5 of scripting.

    Total work experience is fixed at 3 years, so a skill record older than the
    career it sits in is not a claim this applicant makes.
    """
    from app.answer_engine import AnswerEngine, Question

    engine = AnswerEngine.__new__(AnswerEngine)
    for label, years in (
        ("How many years of Linux administration do you have?", 6.0),
        ("How many years of Scripting do you have?", 5.0),
    ):
        question = Question(label=label, field_type="text", options=[], required=True)
        assert engine._derive_experience_answer(question, years) == "3"

    # A threshold above the cap is answered honestly, not talked up.
    threshold = Question(
        label="Do you have at least 5 years of experience with Linux?",
        field_type="radio",
        options=["Yes", "No"],
        required=True,
    )
    assert engine._derive_experience_answer(threshold, 6.0) == "No"


def test_ethnic_origin_is_answered_from_the_recorded_race():
    """Live LinkedIn Easy Apply, 2026-09-07.

    "Ethnic Origin*" offered Hispanic/Latino, Not Hispanic/Latino and "I
    decline to say". The record says White -- neither spelling -- so the match
    failed and the decline was taken for a fact the applicant had written down.
    """
    from app.answer_engine import AnswerEngine

    options = ["Hispanic/Latino", "Not Hispanic/Latino", "I decline to say"]
    assert AnswerEngine._stated_demographic_answer(
        "Ethnic Origin*", options
    ) == "Not Hispanic/Latino"

    # The EEO race list is a different question: the race name picks the row.
    eeo = [
        "Hispanic or Latino",
        "White (Not Hispanic or Latino)",
        "Asian (Not Hispanic or Latino)",
        "Two or More Races (Not Hispanic or Latino)",
        "I decline to self-identify",
    ]
    assert AnswerEngine._stated_demographic_answer(
        "Race/Ethnicity", eeo
    ) == "White (Not Hispanic or Latino)"


def test_external_engine_answers_ethnic_origin_too():
    """The same question on an external ATS, planned without a token."""
    import json
    from types import SimpleNamespace

    from app.external.local_engine.ai.form_agent_v2 import (
        classify_intent,
        plan_from_profile_object,
    )

    raw = json.loads(Path("app/external/profile.json").read_text(encoding="utf-8"))
    profile = SimpleNamespace(
        personal=dict(raw["personal"]), preferences=dict(raw["preferences"])
    )
    options = ["Hispanic/Latino", "Not Hispanic/Latino", "I decline to say"]
    intent = classify_intent(
        "Ethnic Origin*",
        "Voluntary self identification Ethnic Origin",
        kind="select",
        options=options,
    )
    plan = plan_from_profile_object(
        intent,
        options=options,
        profile=profile,
        job=None,
        required=True,
        question="Ethnic Origin*",
        profile_data=raw,
        kind="select",
    )
    assert plan is not None
    assert plan["value"] == "Not Hispanic/Latino"


@pytest.mark.parametrize("label,options,expected", [
    ("What is your sexual orientation?",
     ["Heterosexual/Straight", "Gay or Lesbian", "Bisexual", "I decline to say"],
     "Heterosexual/Straight"),
    # A form that lists only the other spelling of the same fact.
    ("Sexual Orientation",
     ["Straight", "Gay", "Lesbian", "Bisexual", "Prefer not to say"],
     "Straight"),
    # "Transgender" and "gender identity" both contain the word "gender": the
    # gender row used to claim them and answer "Male".
    ("Do you identify as transgender?", ["Yes", "No", "I decline to say"], "No"),
    ("Gender Identity", ["Male", "Female", "Non-binary", "I decline to say"], "Male"),
    ("Do you identify as a member of the LGBTQ+ community?",
     ["Yes", "No", "I decline to say"], "No"),
])
def test_self_identification_never_declines_a_recorded_fact(label, options, expected):
    from app.answer_engine import AnswerEngine

    assert AnswerEngine._stated_demographic_answer(label, options) == expected


@pytest.mark.parametrize("label,options,expected", [
    ("What is your sexual orientation?",
     ["Heterosexual/Straight", "Gay or Lesbian", "Bisexual", "I decline to say"],
     "Heterosexual/Straight"),
    ("Sexual Orientation",
     ["Straight", "Gay", "Lesbian", "Bisexual", "Prefer not to say"],
     "Straight"),
    ("Do you identify as transgender?", ["Yes", "No", "I decline to say"], "No"),
    ("Gender Identity", ["Male", "Female", "Non-binary", "I decline to say"], "Male"),
])
def test_external_self_identification_never_declines_either(label, options, expected):
    import json
    from types import SimpleNamespace

    from app.external.local_engine.ai.form_agent_v2 import (
        classify_intent,
        plan_from_profile_object,
    )

    raw = json.loads(Path("app/external/profile.json").read_text(encoding="utf-8"))
    profile = SimpleNamespace(
        personal=dict(raw["personal"]), preferences=dict(raw["preferences"])
    )
    intent = classify_intent(
        label, "Voluntary self identification", kind="select", options=options
    )
    plan = plan_from_profile_object(
        intent, options=options, profile=profile, job=None, required=True,
        question=label, profile_data=raw, kind="select",
    )
    assert plan is not None and plan["value"] == expected
