"""Workday: the sections that were never opened, and the fields that lied.

Every case here is from one live run against a Workday form (Flex, IT Systems
Administrator). The application reached the review step with a work-history
row whose Job Title read "Mr", a "Have you previously worked at Flex?" answered
Yes, the applicant's personal email in the box reserved for a former worker's
company address, and Education, Languages and Skills still empty.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

JS_DIR = Path(__file__).parent / "js"

node_only = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)


def _profile() -> dict:
    return json.loads(
        Path("app/external/profile.json").read_text(encoding="utf-8")
    )


def _plan(question: str, *, company: str, options=None, required=True, kind="text"):
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    profile = _profile()
    applicant = {
        "personal": profile["personal"],
        "work_experience": profile["work_experience"],
        "education": profile["education"],
    }
    facts = {
        **profile["personal"],
        **profile.get("facts", {}),
        "work_experience": profile["work_experience"],
    }
    intent = classify_intent(question, "", kind=kind, options=list(options or []))
    plan = policy_action(
        intent,
        options=list(options or []),
        facts=facts,
        applicant=applicant,
        job={"location": "Tczew, Poland", "company": company, "title": "IT Systems Administrator"},
        required=required,
        question=question,
        kind=kind,
    )
    return intent, plan


# ---------------------------------------------------------------------------
# "Have you previously worked at Flex?"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "Have you previously worked at Flex?",
        "Have you ever worked for our company?",
        "Are you a former employee?",
        "Have you been employed by this organization before?",
        "Are you a rehire?",
    ],
)
def test_a_company_absent_from_the_history_is_answered_no(question):
    """It was left to a model, which answered Yes on a live application."""
    intent, plan = _plan(question, company="Flex", options=["Yes", "No"], kind="radio")
    assert intent == "FORMER_EMPLOYEE"
    assert plan is not None and plan["value"] == "No"
    assert "work_experience" in plan["grounding_keys"]


def test_a_company_that_IS_in_the_history_is_not_answered_automatically():
    """Claiming a past employment is not a guess worth making either way."""
    _intent, plan = _plan(
        "Have you previously worked at NORTHWIND?",
        company="NORTHWIND IT and Software A.Ş.",
        options=["Yes", "No"],
        kind="radio",
    )
    assert plan is None


def test_legal_suffixes_do_not_hide_a_real_employer():
    from app.external.local_engine.ai.form_agent_v2 import _worked_for_company

    applicant = {"work_experience": _profile()["work_experience"]}
    assert _worked_for_company(applicant, {}, {"company": "NORTHWIND IT and Software A.Ş."})
    assert _worked_for_company(applicant, {}, {"company": "Contoso"})
    assert not _worked_for_company(applicant, {}, {"company": "Flex"})
    assert not _worked_for_company(applicant, {}, {"company": "Flextronics International"})


def test_an_unknown_company_is_never_answered():
    """No company name and no history means no grounds for either answer."""
    from app.external.local_engine.ai.form_agent_v2 import _worked_for_company

    assert _worked_for_company({"work_experience": []}, {}, {"company": "Flex"})
    assert _worked_for_company({"work_experience": [{"company": "X"}]}, {}, {"company": ""})


# ---------------------------------------------------------------------------
# ...and the boxes that open underneath it
# ---------------------------------------------------------------------------


PRIOR_WORKER_FIELDS = [
    "Please provide your prior Worker ID (optional)",
    "Please provide your Flex email address that you used when you were a worker (optional)",
    "Worker ID",
    "Employee ID",
]


@pytest.mark.parametrize("question", PRIOR_WORKER_FIELDS)
def test_an_optional_former_worker_detail_is_left_alone(question):
    intent, plan = _plan(question, company="Flex", required=False)
    assert intent == "FORMER_EMPLOYEE_DETAIL"
    assert plan is not None and plan["action"] == "skip_optional"


def test_a_required_former_worker_detail_says_so():
    _intent, plan = _plan("Worker ID", company="Flex", required=True)
    assert plan is not None and plan["value"] == "N/A"


def test_the_profile_firewall_does_not_fill_a_former_worker_email():
    """It runs before every planner, so guarding the classifier is too late."""
    from app.external.local_engine.form_engine import FormEngine

    field = SimpleNamespace(
        label="Please provide your Flex email address that you used when you were a worker (optional)",
        context_text="", kind="email", options=[],
    )
    assert FormEngine._semantic_profile_kind(field) == ""

    ordinary = SimpleNamespace(
        label="Email Address", context_text="", kind="email", options=[]
    )
    assert FormEngine._semantic_profile_kind(ordinary) == "email"


# ---------------------------------------------------------------------------
# Job Title is not an honorific
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, context",
    [
        ("Job Title", "Work Experience 1 Job Title Company Location"),
        ("Job Title", ""),
        ("Title", "Work Experience 1 Job Title Company"),
        ("Current Job Title", ""),
        ("Position Title", ""),
        ("Role Title", ""),
    ],
)
def test_a_job_title_never_resolves_to_the_honorific(label, context):
    """A live Workday work-history row was submitted with Job Title = "Mr"."""
    from app.external.local_engine.form_engine import FormEngine

    field = SimpleNamespace(label=label, context_text=context, kind="text", options=[])
    assert FormEngine._semantic_profile_kind(field) != "honorific"


@pytest.mark.parametrize("label", ["Title", "Salutation"])
def test_a_bare_title_outside_a_history_section_is_still_the_honorific(label):
    from app.external.local_engine.form_engine import FormEngine

    field = SimpleNamespace(
        label=label, context_text="Personal Information", kind="select",
        options=["Mr", "Ms", "Mx"],
    )
    assert FormEngine._semantic_profile_kind(field) == "honorific"


@pytest.mark.parametrize(
    "label",
    ["Company", "Location", "Role Description", "City", "Job Title"],
)
def test_a_work_history_row_owns_its_own_fields(label):
    """PROFILE-FIRST must release them to the canonical CV rows."""
    from app.external.local_engine.form_engine import FormEngine

    field = SimpleNamespace(
        label=label, context_text="Work Experience 1", kind="text", options=[]
    )
    assert FormEngine._semantic_profile_kind(field) == ""


def test_contact_city_is_still_filled_from_the_profile():
    from app.external.local_engine.form_engine import FormEngine

    field = SimpleNamespace(
        label="City", context_text="Contact Information", kind="text", options=[]
    )
    assert FormEngine._semantic_profile_kind(field) == "city"


# ---------------------------------------------------------------------------
# The sections that are empty until an "Add" is pressed
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def section_add_js(tmp_path_factory) -> Path:
    from app.external.local_engine.form_engine import FormEngine

    sections = json.dumps(FormEngine._REPEATABLE_SECTION_WORDS)
    out = tmp_path_factory.mktemp("js") / "section_add.js"
    out.write_text(
        f"const SECTIONS = {sections};\n"
        "const impl = " + FormEngine._SECTION_ADD_JS.strip() + ";\n"
        "module.exports = section => impl({\n"
        "  section, wanted: SECTIONS[section][0], forbidden: SECTIONS[section][1],\n"
        "});\n",
        encoding="utf-8",
    )
    return out


@node_only
def test_the_section_scan_is_valid_javascript(section_add_js: Path) -> None:
    result = subprocess.run(
        ["node", "--check", str(section_add_js)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@node_only
def test_each_section_opens_its_own_add_button(section_add_js: Path) -> None:
    env = dict(os.environ, EAA_JS_UNDER_TEST=str(section_add_js), PYTHONIOENCODING="utf-8")
    result = subprocess.run(
        ["node", str(JS_DIR / "test_section_add.js")],
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(JS_DIR), env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TUM KONTROLLER GECTI" in result.stdout


def test_every_repeatable_section_has_a_vocabulary():
    from app.external.local_engine.form_engine import FormEngine

    for section, (wanted, forbidden) in FormEngine._REPEATABLE_SECTION_WORDS.items():
        assert wanted and forbidden, section
        # A section must never exclude itself.
        import re

        assert not re.search(forbidden, section.replace("_", " "), re.I), section


# ---------------------------------------------------------------------------
# What actually goes in those sections
# ---------------------------------------------------------------------------


def test_the_education_row_is_anadolu_only():
    rows = _profile()["education"]
    assert len(rows) == 1
    assert rows[0]["school"] == "Anadolu University"
    assert rows[0]["degree"] and rows[0]["major"]


def test_every_work_row_has_the_fields_a_workday_card_asks_for():
    for row in _profile()["work_experience"]:
        for key in ("job_title", "company", "location", "start_date", "end_date"):
            assert str(row.get(key) or "").strip(), f"{row.get('company')}: {key}"
        assert isinstance(row.get("is_current"), bool)


# ---------------------------------------------------------------------------
# The labels a Workday card actually renders
# ---------------------------------------------------------------------------


EDUCATION_CARD = (
    "Education School or University Degree Field of Study "
    "Overall Result (GPA) From To"
)
WORK_CARD = (
    "Work Experience 1 Job Title Company Location "
    "I currently work here From To Role Description"
)


@pytest.mark.parametrize(
    "label, context, expected",
    [
        ("From (YYYY)", EDUCATION_CARD, "EDUCATION_HISTORY_START_DATE"),
        ("To (Actual or Expected)", EDUCATION_CARD, "EDUCATION_HISTORY_END_DATE"),
        ("Degree", EDUCATION_CARD, "EDUCATION_HISTORY_DEGREE"),
        ("Field of Study", EDUCATION_CARD, "EDUCATION_HISTORY_MAJOR"),
        ("From (MM/YYYY)", WORK_CARD, "WORK_HISTORY_START_DATE"),
        ("To (MM/YYYY)", WORK_CARD, "WORK_HISTORY_END_DATE"),
        ("I currently work here", WORK_CARD, "WORK_HISTORY_CURRENT"),
        ("Job Title", WORK_CARD, "WORK_HISTORY_JOB_TITLE"),
        ("Company", WORK_CARD, "WORK_HISTORY_EMPLOYER"),
        ("Role Description", WORK_CARD, "WORK_HISTORY_DESCRIPTION"),
    ],
)
def test_a_repeatable_card_label_finds_its_row(label, context, expected):
    """"From (YYYY)" belonged to no section, so the degree dates stayed empty."""
    from app.external.local_engine.ai.form_agent_v2 import classify_intent

    assert classify_intent(label, context, kind="text", options=[]) == expected


def test_a_standalone_degree_question_is_still_the_highest_level():
    from app.external.local_engine.ai.form_agent_v2 import classify_intent

    assert classify_intent(
        "Degree", "What is your highest level of education?", kind="select",
        options=["High school", "Bachelor's degree", "Master's degree"],
    ) == "HIGHEST_EDUCATION"


# ---------------------------------------------------------------------------
# ...and the dates that go in them
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stored, expected",
    [
        ("April 2025", (2025, 4, 0)),
        ("May 2026", (2026, 5, 0)),
        ("01/01/2020", (2020, 1, 1)),
        ("2020-09-15", (2020, 9, 15)),
        ("09/2020", (2020, 9, 0)),
        ("2020", (2020, 0, 0)),
        ("Eylül 2023", (2023, 9, 0)),
        ("not a date", None),
    ],
)
def test_a_cv_date_is_read_whatever_shape_it_was_written_in(stored, expected):
    from app.external.local_engine.form_engine import _parse_history_date

    assert _parse_history_date(stored) == expected


@pytest.mark.parametrize(
    "stored, label, placeholder, kind, expected",
    [
        ("April 2025", "From (MM/YYYY)", "", "text", "04/2025"),
        ("April 2025", "From", "MM/YYYY", "text", "04/2025"),
        ("01/01/2020", "From (YYYY)", "", "text", "2020"),
        ("01/01/2025", "To (Actual or Expected)", "YYYY", "text", "2025"),
        ("May 2026", "End Date", "", "date", "2026-05-01"),
        ("01/01/2020", "From (DD/MM/YYYY)", "", "text", "01/01/2020"),
        # No hint at all: the stored value is left exactly as written.
        ("April 2025", "Start Date", "", "text", "April 2025"),
    ],
)
def test_a_cv_date_is_written_in_the_shape_the_control_asks_for(
    stored, label, placeholder, kind, expected
):
    from app.external.local_engine.form_engine import _format_history_date_for_field

    field = SimpleNamespace(
        kind=kind, label=label, placeholder=placeholder, context_text=""
    )
    assert _format_history_date_for_field(stored, field) == expected


# ---------------------------------------------------------------------------
# A widget that only commits what you pick from its popup
# ---------------------------------------------------------------------------


def test_a_multiselect_goes_through_the_suggestion_commit_path():
    """Workday's "Type to Add Skills" matched no intent, so the engine typed
    into it and never picked the row -- and the widget still read
    "0 items selected"."""
    from app.external.local_engine.form_engine import FormEngine

    class _Target:
        def __init__(self, attrs):
            self._attrs = attrs

        def evaluate(self, _script):
            return self._attrs

    engine = FormEngine.__new__(FormEngine)
    field = SimpleNamespace(
        label="Type to Add Skills", context_text="Skills", kind="text", options=[]
    )
    combobox = _Target({
        "role": "combobox", "auto": "list", "haspopup": "listbox",
        "expanded": "false", "cls": "", "owns": "skills-listbox", "multi": "1",
    })
    assert FormEngine._text_autocomplete_expected(engine, combobox, field) is True

    plain = _Target({
        "role": "", "auto": "", "haspopup": "", "expanded": "",
        "cls": "", "owns": "", "multi": "",
    })
    ordinary = SimpleNamespace(
        label="Additional comments", context_text="", kind="textarea", options=[]
    )
    assert FormEngine._text_autocomplete_expected(engine, plain, ordinary) is False


# ---------------------------------------------------------------------------
# A Workday date is two spinbuttons, not a formatted box
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, dom_id, stored, expected_part, expected_role, expected_value",
    [
        ("Month", "workExperience-51--startDate-dateSectionMonth-input",
         "April 2025", "month", "start", "04"),
        ("Year", "workExperience-51--startDate-dateSectionYear-input",
         "April 2025", "year", "start", "2025"),
        ("Month", "workExperience-51--endDate-dateSectionMonth-input",
         "May 2026", "month", "end", "05"),
        ("Year", "education-80--firstYearAttended-dateSectionYear-input",
         "01/01/2020", "year", "start", "2020"),
        ("Year", "education-80--lastYearAttended-dateSectionYear-input",
         "01/01/2025", "year", "end", "2025"),
    ],
)
def test_each_half_of_a_split_date_finds_its_own_value(
    label, dom_id, stored, expected_part, expected_role, expected_value
):
    """Read off the live Flex form: role="spinbutton", aria-label "Month",
    id "workExperience-51--startDate-dateSectionMonth-input". There is no
    "From (MM/YYYY)" box to format, so the card reached Review with empty
    dates."""
    from app.external.local_engine.form_engine import FormEngine

    field = SimpleNamespace(
        label=label, dom_id=dom_id, kind="text", context_text="", options=[]
    )
    assert FormEngine._date_section_part(field) == expected_part
    assert FormEngine._date_section_role(field) == expected_role
    assert FormEngine._date_section_value(stored, field) == expected_value


def test_an_ordinary_field_is_not_mistaken_for_a_date_section():
    from app.external.local_engine.form_engine import FormEngine

    field = SimpleNamespace(
        label="Job Title", dom_id="workExperience-51--jobTitle", kind="text",
        context_text="", options=[],
    )
    assert FormEngine._date_section_part(field) == ""
    assert FormEngine._date_section_value("April 2025", field) is None


def test_the_extractor_carries_the_control_id():
    """The id is the only thing that says start date from end date."""
    from app.external.local_engine.models import DetectedField

    field = DetectedField(key="e1", fingerprint="f", kind="text", label="Month")
    assert field.dom_id == ""
    assert "dom_id" in DetectedField.__dataclass_fields__

    source = Path("app/external/local_engine/js/extract_fields.js").read_text(
        encoding="utf-8"
    )
    assert "dom_id:" in source, "extraction must emit the id it now carries"
