"""Applying to the United States and Canada.

Both markets were unreachable rather than merely untuned: the pay table was
Europe-only, so a New York role was quoted 28000 -- a European number an
American employer reads as dollars -- and a Toronto role the same. The
questions those two markets ask are different too: hourly rates, EEO and
veteran/disability self-identification, "are you entitled to work", "do you
require a permit", and dates written month first.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# the pay table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "location, country, currency",
    [
        ("New York, NY, United States", "united states", "USD"),
        ("Austin, TX", "united states", "USD"),
        ("San Francisco Bay Area", "united states", "USD"),
        ("Remote - United States", "united states", "USD"),
        ("Toronto, Ontario, Canada", "canada", "CAD"),
        ("Vancouver, British Columbia", "canada", "CAD"),
        ("Ottawa, ON", "canada", "CAD"),
    ],
)
def test_north_american_locations_resolve_and_are_priced(location, country, currency):
    from app.country_pay import annual_for, country_of

    assert country_of(location) == country
    amount, code = annual_for(country)
    assert code == currency
    assert amount > 40_000, "a European figure would read as dollars here"


def test_georgia_the_country_still_outranks_georgia_the_state():
    """Both are in the table; the longest matching alias decides."""
    from app.country_pay import annual_for, country_of

    assert country_of("Tbilisi, Georgia") == "georgia"
    assert annual_for("georgia")[1] == "GEL"
    assert country_of("Atlanta, Georgia, United States") == "united states"


def test_an_hourly_rate_is_the_annual_figure_over_2080_hours():
    from app.country_pay import FULL_TIME_HOURS_PER_YEAR, annual_for, hourly_from_annual

    assert FULL_TIME_HOURS_PER_YEAR == 2080
    annual, currency = annual_for("united states")
    assert hourly_from_annual(annual, currency) == round(annual / 2080)


def test_a_bare_dollar_sign_means_the_role_country_currency():
    """In Toronto "$" is CAD. Reading it as USD understates the ask by a third."""
    from app.country_pay import currency_in_question

    assert currency_in_question("Expected salary ($)", local_currency="CAD") == "CAD"
    assert currency_in_question("Expected salary ($)", local_currency="USD") == "USD"
    # An explicit code is never overridden by the role's country.
    assert currency_in_question("Expected salary (USD)", local_currency="CAD") == "USD"
    assert currency_in_question("Expected salary (C$)", local_currency="USD") == "CAD"
    assert currency_in_question("Expected salary (in EUR)", local_currency="USD") == "EUR"


# ---------------------------------------------------------------------------
# both engines answer the same pay question the same way
# ---------------------------------------------------------------------------


def _easy_engine(tmp: str):
    from app.answer_engine import AnswerEngine
    from app.database import Database

    config = json.loads(Path("config.json").read_text(encoding="utf-8"))
    return AnswerEngine(Database(Path(tmp) / "t.db"), config)


@pytest.mark.parametrize(
    "location, question, expected",
    [
        ("New York, NY, United States", "What is your expected annual salary?", "78000"),
        ("New York, NY, United States", "What is your expected hourly rate?", "38"),
        ("Toronto, Ontario, Canada", "Expected annual salary ($)", "78000"),
        ("Toronto, Ontario, Canada", "Expected hourly rate", "38"),
    ],
)
def test_both_engines_quote_the_same_north_american_figure(location, question, expected):
    from app.answer_engine import JobContext
    from app.external.local_engine.ai.form_agent_v2 import policy_action

    with tempfile.TemporaryDirectory() as tmp:
        engine = _easy_engine(tmp)
        try:
            easy = engine._country_salary(
                JobContext("1", "Systems Administrator", "X", location),
                annual="annual" in question.casefold(),
                hourly="hourly" in question.casefold(),
                label=question,
            )
        finally:
            engine.db.close()

    plan = policy_action(
        "SALARY_EXPECTATION",
        options=[],
        facts={},
        applicant={},
        job={"location": location, "title": "Systems Administrator"},
        question=question,
    )

    assert easy == expected
    assert plan is not None and plan["value"] == expected


# ---------------------------------------------------------------------------
# legal status: two questions that share a vocabulary and have opposite answers
# ---------------------------------------------------------------------------


NEEDS_A_PERMIT = (
    "Do you require support for a work permit for the country you're applying for?",
    "Do you need a work permit to work in the United States?",
    "Do you require a work permit for Canada?",
    "Will you now or in the future require sponsorship for an employment visa (H-1B)?",
)

IS_ALREADY_AUTHORISED = (
    "Are you legally authorized to work in the United States?",
    "Are you legally entitled to work in Canada?",
    "Are you a U.S. citizen or permanent resident?",
    "Do you currently hold a valid work permit for this country?",
)


@pytest.mark.parametrize("question", NEEDS_A_PERMIT)
def test_needing_a_permit_is_answered_yes(question):
    """The external engine answered No to one of these on a live Spanish
    application and stored it as VERIFIED: it meant "not authorized" and it
    said "needs no sponsorship"."""
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent(question, "", kind="radio", options=["Yes", "No"])
    assert intent == "VISA_SPONSORSHIP"
    plan = policy_action(
        intent, options=["Yes", "No"], facts={}, applicant={},
        job={"location": "New York, NY, United States"},
        required=True, question=question,
    )
    assert plan is not None and plan["value"] == "Yes"


@pytest.mark.parametrize("question", IS_ALREADY_AUTHORISED)
def test_being_authorised_is_answered_no(question):
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent(question, "", kind="radio", options=["Yes", "No"])
    assert intent == "WORK_AUTHORIZATION"
    plan = policy_action(
        intent, options=["Yes", "No"], facts={}, applicant={},
        job={"location": "New York, NY, United States"},
        required=True, question=question,
    )
    assert plan is not None and plan["value"] == "No"


def test_easy_apply_answers_the_same_pair_the_same_way():
    from app.answer_engine import JobContext, Question

    with tempfile.TemporaryDirectory() as tmp:
        engine = _easy_engine(tmp)
        try:
            job = JobContext("1", "Systems Administrator", "X", "Austin, TX")
            for question in NEEDS_A_PERMIT:
                asked = Question(question, "select", ["Yes", "No"], True)
                assert engine._preset_answer(question, asked, job) == "Yes"
                assert engine._semantic_key(question) == "visa_sponsorship"
            for question in IS_ALREADY_AUTHORISED:
                asked = Question(question, "select", ["Yes", "No"], True)
                assert engine._preset_answer(question, asked, job) == "No"
                assert engine._semantic_key(question) == "work_authorization"
        finally:
            engine.db.close()


def test_a_legal_question_is_never_filed_as_a_skill():
    """"ad" is an Active Directory alias matched as a bare substring, so every
    question containing "Canada" used to be remembered as a skill answer."""
    with tempfile.TemporaryDirectory() as tmp:
        engine = _easy_engine(tmp)
        try:
            assert engine._semantic_key("Are you legally entitled to work in Canada?") == (
                "work_authorization"
            )
            assert engine._semantic_key(
                "Do you have experience with Active Directory?"
            ) == "skill::active_directory"
        finally:
            engine.db.close()


# ---------------------------------------------------------------------------
# EEO / self-identification, on nearly every American application
# ---------------------------------------------------------------------------


REAL_ATS_OPTION_SETS = [
    (
        "Are you a protected veteran?",
        [
            "I identify as one or more of the classifications of a protected veteran",
            "I am not a protected veteran",
            "I don't wish to answer",
        ],
        "I don't wish to answer",
    ),
    (
        "Voluntary Self-Identification of Disability",
        [
            "Yes, I have a disability, or have had one in the past",
            "No, I do not have a disability and have not had one in the past",
            "I do not want to answer",
        ],
        "I do not want to answer",
    ),
    (
        "Gender",
        ["Male", "Female", "I do not wish to self-identify"],
        "I do not wish to self-identify",
    ),
    (
        "Race / Ethnicity",
        ["Asian", "White", "Two or More Races", "Decline To Self Identify"],
        "Decline To Self Identify",
    ),
]


@pytest.mark.parametrize("question, options, expected", REAL_ATS_OPTION_SETS)
def test_a_required_us_demographic_takes_the_decline_option(question, options, expected):
    """The section exists so it can be declined. Stopping the run to ask a
    human for an identity fact the applicant may withhold is the wrong end."""
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent(question, "", kind="radio", options=options)
    plan = policy_action(
        intent, options=options, facts={}, applicant={},
        job={"location": "New York, NY, United States"},
        required=True, question=question,
    )
    assert plan is not None
    assert plan["action"] == "select_option"
    assert plan["value"] == expected


@pytest.mark.parametrize("question, options, expected", REAL_ATS_OPTION_SETS)
def test_easy_apply_declines_the_same_required_demographic(question, options, expected):
    from app.answer_engine import AnswerEngine

    assert AnswerEngine._declined_demographic_option(options) == expected


def test_a_yes_no_question_with_no_decline_option_is_still_asked():
    from app.answer_engine import AnswerEngine

    assert AnswerEngine._declined_demographic_option(["Yes", "No"]) is None


# ---------------------------------------------------------------------------
# dates, written month first
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, placeholder, location, expected",
    [
        ("Date of Birth (MM/DD/YYYY)", "", "New York, NY, United States", "01/15/2000"),
        ("Date of Birth", "", "New York, NY, United States", "01/15/2000"),
        ("Date of Birth", "", "Toronto, Ontario, Canada", "01/15/2000"),
        ("Geburtsdatum", "TT.MM.JJJJ", "Berlin, Germany", "15.01.2000"),
        ("Doğum tarihi", "", "Istanbul, Türkiye", "15/01/2000"),
    ],
)
def test_the_birth_date_is_written_the_way_the_country_reads_it(
    label, placeholder, location, expected
):
    from types import SimpleNamespace

    from app.external.local_engine.form_engine import _format_birth_date_for_field

    field = SimpleNamespace(kind="text", label=label, placeholder=placeholder)
    assert _format_birth_date_for_field("2000-01-15", field, location) == expected


def test_a_native_date_input_still_gets_iso():
    from types import SimpleNamespace

    from app.external.local_engine.form_engine import _format_birth_date_for_field

    # A NATIVE date input is `input_type="date"`, not merely a control this
    # engine classified as one -- `kind="date"` is given to any text box whose
    # label writes a format, and that box needs the format converted, not ISO.
    # Infoniqa's "Birthday (MM/DD/YYYY)" was such a box: it received
    # 2000-01-15 and answered "Date of birth must be a valid date".
    field = SimpleNamespace(
        kind="date", input_type="date", label="Date of Birth", placeholder=""
    )
    assert _format_birth_date_for_field(
        "2000-01-15", field, "New York, NY, United States"
    ) == "2000-01-15"


# ---------------------------------------------------------------------------
# discovery: the titles those markets actually post
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "Desktop Support Technician",
        "IT Support Specialist",
        "Technical Support Specialist",
        "Systems Administrator",
        "IT Technician",
        "Help Desk Analyst",
        "IT Operations Technician",
    ],
)
def test_american_job_titles_are_accepted(title):
    from app.external.shortlist_matcher import evaluate_job

    decision = evaluate_job(
        title=title,
        location="Austin, TX, United States",
        requested_location="United States",
    )
    assert decision.accepted, f"{title} scored {decision.score}"


@pytest.mark.parametrize(
    "title",
    ["Senior Systems Administrator", "Sales Manager", "Java Developer"],
)
def test_seniority_and_unrelated_titles_are_still_rejected(title):
    from app.external.shortlist_matcher import evaluate_job

    decision = evaluate_job(
        title=title,
        location="Austin, TX, United States",
        requested_location="United States",
    )
    assert not decision.accepted


# ---------------------------------------------------------------------------
# the Shortlist prefill path must not skip the application it can answer
# ---------------------------------------------------------------------------


def _external_config() -> dict:
    return json.loads(Path("external_config.json").read_text(encoding="utf-8"))


def test_a_dollar_salary_question_no_longer_skips_the_application():
    from app.external.shortlist_risk import assess_prefill_risk

    config = _external_config()
    assert assess_prefill_risk(
        "What is your expected annual salary (USD)?",
        location="New York, NY, United States",
        config=config,
    ) == []
    # Europe is untouched: a pound figure is still outside this path's policy.
    assert assess_prefill_risk(
        "Expected salary (GBP)",
        location="London, United Kingdom",
        config=config,
    ) != []


def test_a_clearance_requirement_is_still_skipped():
    from app.external.shortlist_risk import assess_prefill_risk

    reasons = assess_prefill_risk(
        "Must be a US citizen with an active security clearance",
        location="Washington, DC, United States",
        config=_external_config(),
    )
    assert reasons, "a job the applicant cannot legally take must not be applied to"


def test_europe_keeps_its_flat_default():
    """This module is the Türkiye/Europe prefill policy; only the two North
    American countries were added to it."""
    from app.external.salary_policy import salary_answer

    policy = _external_config()["salary_policy"]
    assert salary_answer("Expected annual salary", "Berlin, Germany", policy) == str(
        policy["europe_default"]["annual"]
    )
    assert salary_answer("Maaş beklentiniz", "Istanbul, Türkiye", policy) == str(
        policy["turkiye"]["monthly"]
    )
    assert salary_answer(
        "Expected annual salary", "New York, NY, United States", policy
    ) == "78000"


def test_the_search_covers_both_countries():
    autopilot = _external_config()["shortlist_autopilot"]
    for country in ("United States", "Canada"):
        assert country in autopilot["locations"]


def test_answer_scopes_can_tell_the_two_countries_apart():
    """Without these the memory files every unrecognised country under one
    "unknown" bucket, and a work-authorization answer learned for one country
    is replayed for another."""
    from app.external.local_engine.profile import ProfileStore

    for location, country in (
        ("New York, United States", "united states"),
        ("Toronto, Canada", "canada"),
        ("Berlin, Germany", "germany"),
    ):
        assert ProfileStore.country_from_text(location) == country


def test_the_new_aliases_steal_nothing_from_the_history():
    """711 real job locations, three changes, all of them Canadian.

    "us" is a two-letter alias and city names are ambiguous across countries,
    so the guard is the run history itself: adding the two countries must not
    move any location that already resolved somewhere else. Skips when the
    local databases are not present.
    """
    import sqlite3

    import app.country_pay as policy

    locations: set[str] = set()
    for db, sql in (
        ("data/linkedin_apply.db", "select distinct location from jobs"),
        ("data/external_apply.db", "select distinct location from external_jobs"),
    ):
        if not Path(db).exists():
            continue
        connection = sqlite3.connect(db)
        try:
            locations |= {str(row[0]) for row in connection.execute(sql) if row[0]}
        except sqlite3.DatabaseError:  # pragma: no cover - schema drift
            pass
        finally:
            connection.close()
    if len(locations) < 50:
        pytest.skip("no local run history to check against")

    after = {loc: policy.country_of(loc) for loc in locations}
    removed = {
        key: policy.COUNTRY_ALIASES.pop(key)
        for key in ("united states", "canada")
    }
    try:
        before = {loc: policy.country_of(loc) for loc in locations}
    finally:
        policy.COUNTRY_ALIASES.update(removed)

    # A location that NAMES the new country is not stolen, it is finally read
    # correctly: "Georgia, United States (Remote)" is the American state, and
    # without the alias it resolved to the country Georgia.
    stolen = {
        loc: (before[loc], after[loc])
        for loc in locations
        if before[loc] and before[loc] != after[loc]
        and after[loc] not in {
            alias for alias in (after[loc],)
            if any(
                name in loc.casefold()
                for name in policy.COUNTRY_ALIASES.get(after[loc], (after[loc],))
            )
        }
    }
    assert not stolen, f"the new aliases took locations that already resolved: {stolen}"
