"""Every standing question the engine has got wrong on a live form.

Crossjoin (Ashby, Portugal) answered "Are you legally authorized and fully
completed the legalization process to work and live in Portugal?" with Yes,
and a French Workday page answered "Possedez-vous une autorisation de travail
en France ?" with Oui. Both were read by phrase lists that had never seen that
wording. The reader in ``legal_claim`` decides structurally instead, and these
cases pin what it must keep deciding.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.external.local_engine.ai.intent_classification import classify_intent
from app.external.local_engine.ai.legal_claim import (
    answer_asserts_standing,
    legal_truth,
    read_legal_claim,
)
from app.external.local_engine.ai.policy_rules import policy_action

ROOT = Path(__file__).resolve().parents[1]
PROFILE = json.loads((ROOT / "app/external/profile.json").read_text(encoding="utf-8"))
FACTS = dict(PROFILE.get("facts") or {})
APPLICANT = {
    "personal": dict(PROFILE.get("personal") or {}),
    "preferences": dict(PROFILE.get("preferences") or {}),
    "facts": FACTS,
}
YESNO = ["Yes", "No"]


def _plan(question: str, options: list[str], location: str) -> str:
    job = {"title": "IT Engineer", "company": "ACME", "location": location, "description": ""}
    intent = classify_intent(question, "", kind="radio", options=list(options))
    plan = policy_action(
        intent, options=list(options), facts=FACTS, applicant=APPLICANT, job=job,
        required=True, question=question, kind="radio",
    )
    return str((plan or {}).get("value") or "").strip()


@pytest.mark.parametrize(("question", "options", "location", "expected"), [
    # He holds no standing outside Türkiye, in any wording or language.
    ("Are you legally authorized and fully completed the legalization process to work and live in Portugal?", YESNO, "Lisbon, Portugal", "No"),
    ("Have you completed the legalization process to work in Portugal?", YESNO, "Lisbon, Portugal", "No"),
    ("Do you have the legal right to work in Germany?", YESNO, "Munich, Germany", "No"),
    ("Do you hold a valid residence permit for Spain?", YESNO, "Madrid, Spain", "No"),
    ("Can you legally live and work in Portugal without restrictions?", YESNO, "Porto, Portugal", "No"),
    ("Are you eligible to work in Canada without sponsorship?", YESNO, "Toronto, Canada", "No"),
    ("Sind Sie berechtigt, in Deutschland zu arbeiten?", ["Ja", "Nein"], "Berlin, Germany", "Nein"),
    ("Possedez-vous une autorisation de travail en France?", ["Oui", "Non"], "Paris, France", "Non"),
    ("Tem autorizacao legal para trabalhar em Portugal?", ["Sim", "Nao"], "Lisbon, Portugal", "Nao"),
    ("Beschikt u over een geldige werkvergunning voor Nederland?", ["Ja", "Nee"], "Amsterdam, Netherlands", "Nee"),
    # Where he lives is a fact about him, not about the role.
    ("Do you currently live in Portugal?", YESNO, "Lisbon, Portugal", "No"),
    ("Are you currently residing in Germany?", YESNO, "Berlin, Germany", "No"),
    ("Do you currently live in Istanbul?", YESNO, "Istanbul, Turkiye", "Yes"),
    # Needing a permit is the mirror image, and stays Yes.
    ("Will you now or in the future require visa sponsorship?", YESNO, "Munich, Germany", "Yes"),
    ("Benotigen Sie eine Arbeitserlaubnis fur Deutschland?", ["Ja", "Nein"], "Berlin, Germany", "Ja"),
    ("Do you require sponsorship to work in Turkiye?", YESNO, "Istanbul, Turkiye", "No"),
    # Türkiye is where he may work.
    ("Are you legally authorized to work in Turkiye?", YESNO, "Istanbul, Turkiye", "Yes"),
    # The sentence's own country wins over the role's.
    ("Can you work in the UK without sponsorship?", YESNO, "Istanbul, Turkiye", "No"),
    # Not standing questions: the reader must keep its hands off them.
    ("Are you willing to relocate to Portugal?", YESNO, "Lisbon, Portugal", "Yes"),
    ("Can you communicate confidently in English (B2 level or higher)?", YESNO, "Lisbon, Portugal", "Yes"),
    ("Do you have a driving licence?", YESNO, "Munich, Germany", "Yes"),
    ("Do you live within commuting distance of the office in Munich?", YESNO, "Munich, Germany", "No"),
])
def test_standing_question_answers(question, options, location, expected):
    assert _plan(question, options, location) == expected


@pytest.mark.parametrize(("question", "location"), [
    ("Do you have experience working with residents in a care home?", "Dublin, Ireland"),
    ("Do you permit us to contact your references?", "Dublin, Ireland"),
    ("How many years of experience do you have working with firewalls?", "Munich, Germany"),
    ("What is your country of citizenship?", "Munich, Germany"),
    ("Would you be willing to relocate to Spain and work from our Madrid office?", "Madrid, Spain"),
])
def test_not_a_standing_question(question, location):
    assert read_legal_claim(question) is None


@pytest.mark.parametrize(("answer", "asserts"), [
    ("Work Permit", True),
    ("I have a valid right to work that is not tied to a specific company.", True),
    ("I am a non-EU citizen and hold a valid work permit that allows me to work in Luxembourg", True),
    ("Non-EU citizen - work permit required", False),
    ("No, I required sponsorship or work permit", False),
    ("I do not have a work permit", False),
    ("I have 3 years of experience with firewalls", False),
])
def test_answer_asserts_standing(answer, asserts):
    assert answer_asserts_standing(answer) is asserts


def test_named_country_beats_the_role_country():
    claim = read_legal_claim("Can you work in the UK without sponsorship?")
    job = {"title": "IT", "company": "ACME", "location": "Istanbul, Turkiye", "description": ""}
    assert claim is not None and claim.country == "united kingdom"
    assert legal_truth(claim, facts=FACTS, applicant=APPLICANT, job=job) is False
