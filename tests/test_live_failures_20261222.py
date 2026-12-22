"""Failures of the 2026-12-22 live runs, each proven on the real page first."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.external.local_engine.ai.intent_classification import classify_intent
from app.external.local_engine.ai.legal_claim import read_legal_claim
from app.external.local_engine.probe.starter import refuse_reason


@pytest.mark.parametrize("label, refused", [
    ("Application Hosting", True),
    ("Application Support Engineer", True),
    ("Apply for Application Support Engineer", False),
    ("Start application", False),
    ("Apply now", False),
])
def test_an_it_subject_is_not_the_way_in(label: str, refused: bool) -> None:
    assert (refuse_reason(label) == "not_an_entry") is refused


def test_abbreviation_does_not_cut_the_sponsorship_question() -> None:
    whole = ("Will you now or in the future require sponsorship for employment visa status "
             "(e.g. H-1B visa, work permit) to work for Overland AI in the United States?")
    plain = whole.replace("e.g. ", "")
    one, two = read_legal_claim(whole), read_legal_claim(plain)
    assert {k: v for k, v in vars(one).items() if k not in {"evidence", "question"}} \
        == {k: v for k, v in vars(two).items() if k not in {"evidence", "question"}}


def test_date_beside_disability_status_is_the_signature_date() -> None:
    assert classify_intent("Date", "Disability status Full Name Date", kind="date") == "SIGNATURE_DATE"


def test_hidden_counter_is_a_written_limit() -> None:
    source = Path("app/external/local_engine/form_engine/writing.py").read_text(encoding="utf-8")
    pattern = re.search(r"drawn\)\.matchAll\(/(.+?)/gi\)", source).group(1)
    found = re.search(pattern, "53 out of 30 characters", re.I)
    assert found and found.group(1) == "30"
