"""The program answers for whoever the profile describes.

Everything here runs in a child process on a German accountant: an EU citizen,
no IT record, a 30 day notice period. A fact of any other person left in the
code shows up as a wrong answer. The profile is read once per process by
several caches, so it cannot be swapped inside this one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"

SCRIPT = r'''
import json, sys
from app import applicant
from app.external.local_engine.ai.intent_classification import classify_intent
from app.external.local_engine.ai.policy_rules import policy_action
from app.external.local_engine.ai import form_contract
from app.external.local_engine.country_names import dial_search_terms
from app.external.language_gate import required_language
from app.external.linkedin_scanner import title_demands_language
from app.external.job_filters import blocked_title_word
from app.external.manual_tabs import detect_region
from app.external.salary_policy import salary_answer, shortlist_profile_values
from app.external.local_fallback import _general_letter
from app.answer_engine import AnswerEngine
from app import easy_ai, job_cover_letter, setup_wizard

P = applicant.profile()
FACTS = dict(P["facts"])
WHO = {k: P.get(k) for k in ("personal", "preferences", "facts", "work_experience", "education", "skills_years")}

def plan(question, options, location, kind="radio"):
    job = {"title": "Accountant", "company": "ACME", "location": location, "description": ""}
    intent = classify_intent(question, "", kind=kind, options=list(options))
    out = policy_action(intent, options=list(options), facts={**P["personal"], **P["preferences"], **FACTS},
                        applicant=WHO, job=job, required=True, question=question, kind=kind)
    return str((out or {}).get("value") or "")

YN = ["Yes", "No"]
out = {
    "right_de": plan("Do you have the legal right to work in Germany?", YN, "Berlin, Germany"),
    "right_fr": plan("Are you legally authorized to work in France?", YN, "Paris, France"),
    "sponsor_nl": plan("Do you require visa sponsorship to work in the Netherlands?", YN, "Amsterdam, Netherlands"),
    "right_us": plan("Are you legally authorized to work in the United States?", YN, "New York, NY"),
    "sponsor_us": plan("Will you now or in the future require sponsorship?", YN, "New York, NY"),
    "right_tr": plan("Are you legally authorized to work in Turkiye?", YN, "Istanbul, Turkiye"),
    "lives_de": plan("Do you currently live in Germany?", YN, "Berlin, Germany"),
    "easy_eu": AnswerEngine._claimed_citizenship_answer("Are you an EU citizen?"),
    "easy_de": AnswerEngine._claimed_citizenship_answer("Are you a German citizen?"),
    "easy_tr": AnswerEngine._claimed_citizenship_answer("Are you a Turkish citizen?"),
    "easy_us": AnswerEngine._claimed_citizenship_answer("Are you a citizen of the United States?"),
    "dial": list(dial_search_terms()),
    "german_required": required_language("Fluent German (C1) is required for this position."),
    "turkish_required": required_language("Fluent Turkish is required for this position."),
    "title_german": title_demands_language("Accountant with German"),
    "title_turkish": title_demands_language("Accountant with Turkish"),
    "title_word": blocked_title_word("Accountant", {}),
    "region_home": detect_region("https://jobs.example.de", "Buchhalter in München"),
    "region_tr": detect_region("https://jobs.example.com", "Accountant, Istanbul, Turkiye"),
    "prefill_vienna": shortlist_profile_values(location="Vienna, Austria"),
    "prefill_istanbul": shortlist_profile_values(location="Istanbul, Turkiye")["authorizedWork"],
    "relocation_fr": job_cover_letter._relocation_sentence("Paris, France"),
    "relocation_de": job_cover_letter._relocation_sentence("Berlin, Germany"),
    "letter": _general_letter(),
    "legal_lines": easy_ai._legal_lines(),
    "prompts": "\n".join(str(v) for k, v in vars(form_contract).items() if isinstance(v, str)),
    "easy_profile": applicant.easy_profile(),
}
sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
'''


@pytest.fixture(scope="module")
def said() -> dict:
    env = {**os.environ, "APPLICANT_PROFILE": str(FIXTURES / "applicant_germany.json"),
           "APPLICANT_SETTINGS": str(FIXTURES / "settings_empty.json"), "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, env=env, capture_output=True, timeout=180)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")[-3000:]
    text = done.stdout.decode("utf-8")
    return json.loads(text[text.index("{"):])


@pytest.mark.parametrize(("key", "expected"), [
    ("right_de", "Yes"), ("right_fr", "Yes"), ("sponsor_nl", "No"), ("right_us", "No"), ("sponsor_us", "Yes"),
    ("right_tr", "No"), ("lives_de", "Yes"),
    ("easy_eu", "Yes"), ("easy_de", "Yes"), ("easy_tr", "No"), ("easy_us", "No"),
    ("german_required", ""), ("turkish_required", "turkish"), ("title_german", ""), ("title_turkish", "tr"),
    ("title_word", ""), ("region_home", "HOME"), ("region_tr", "UNKNOWN"), ("prefill_istanbul", False),
])
def test_answers_follow_the_profile(said: dict, key: str, expected: object) -> None:
    assert (said[key] or ("" if expected == "" else said[key])) == expected


def test_the_phone_and_pay_are_their_own(said: dict) -> None:
    assert said["dial"][0] == "+49"
    assert said["prefill_vienna"]["authorizedWork"] is True
    assert said["prefill_vienna"]["requireSponsorship"] is False


def test_letters_state_the_record(said: dict) -> None:
    assert "permit" not in said["relocation_fr"] and "30 days" in said["relocation_fr"]
    assert "Munich" in said["relocation_de"] and "relocate" not in said["relocation_de"]
    assert "Beispiel GmbH" in said["letter"] and "Munich" in said["letter"]
    assert said["easy_profile"]["eu_work_authorization"] is True
    assert said["easy_profile"]["german_cefr_level"] == "C2"


def test_no_other_person_reaches_the_model(said: dict) -> None:
    text = said["prompts"] + said["letter"] + "\n".join(said["legal_lines"])
    for word in ("Turkish citizen", "Istanbul", "İstanbul", "+90"):
        assert word not in text, word
