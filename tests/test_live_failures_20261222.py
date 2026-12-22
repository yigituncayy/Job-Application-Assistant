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


def test_successfactors_host_is_not_a_receipt() -> None:
    """Scania 35638: stored as sent on "success" inside "successfactors.eu"."""
    from app.external.local_engine.submission_state import SubmissionSuccessDetector as Detector

    page = dict(text="Thank you for your interest in Scania, let's keep in touch! Save Apply", submitted=True)
    host = "https://career5.successfactors.eu/portalcareer?company=x"
    assert not Detector.assess_text(url=host, **page).confirmed
    assert not Detector.assess_text(url=host, before_field_count=20, after_field_count=0, text="Save Apply", submitted=True).confirmed
    assert Detector.assess_text(url="https://jobs.example.com/apply/thank-you", **page).confirmed


@pytest.mark.parametrize("text, url", [
    ("We couldn't submit your application Thank you for your interest in opportunities with us.", "https://jobs.ashbyhq.com/x/application"),
    ("Thanks, you have successfully joined our talent community", "https://jobs.proximus.com/be/en/jtcthankyou"),
    ("Thank you for your interest. Please correct the errors below. Save Apply", "https://career5.successfactors.eu/portalcareer"),
    ("merci de cliquer sur le bouton ci-dessous. Vérifiez votre adresse email", "https://careers.consort-group.com/x"),
])
def test_a_refusal_or_a_talent_pool_is_not_a_sent_application(text: str, url: str) -> None:
    from app.external.local_engine.submission_state import SubmissionSuccessDetector as Detector

    assert not Detector.assess_text(text=text, url=url, before_field_count=20, after_field_count=0, submitted=True).confirmed


@pytest.mark.parametrize("text, href, refused", [
    ("Apply spontaneously", "https://jobs.proximus.com/be/en/apply-spontaneously", True),
    ("Join us", "https://jobs.msd.com/gb/en/jointalentcommunity?applyType=JTC", True),
    ("Apply Now", "https://career5.successfactors.eu/talentcommunity/apply/123", False),
])
def test_a_talent_pool_is_not_the_way_in(text: str, href: str, refused: bool) -> None:
    from app.external.local_engine.probe.starter import refuse_reason

    assert bool(refuse_reason(text, href)) is refused


def test_section_jumper_go_is_not_next() -> None:
    from app.external.local_engine.probe.form_action import refuse_reason

    assert refuse_reason("Go", typed_submit=True, tag="input")
    assert not refuse_reason("Save & Continue", typed_submit=True, tag="input")


def test_long_row_read_back_short_is_the_same_answer() -> None:
    from app.external.local_engine.form_engine.core import _same_answer

    row = "I consent to receive additional email communications from the company " * 5
    assert _same_answer(row[:300], row)
    assert not _same_answer("I consent", row)


@pytest.mark.parametrize("line", [
    "sorry the job you re looking for is not available",
    "this job posting could not be found or is no longer available",
    "we re sorry the job you are trying to apply for is no longer available",
])
def test_closed_posting_lines(line: str) -> None:
    from app.external.local_fallback import LocalFallbackProcessor

    assert LocalFallbackProcessor._CLOSED_POSTING_RX.search(line)


def test_five_active_applications_is_a_cap() -> None:
    from app.external.local_fallback import LocalFallbackProcessor

    assert LocalFallbackProcessor._APPLICATION_CAP_RX.search(
        "You've reached the limit of five active applications for UAE-based jobs.")


def test_product_list_is_claimed_as_far_as_the_record_goes() -> None:
    from app.external.local_engine.ai.skill_checklist import skill_checklist_value

    got = skill_checklist_value("Which container technologies have you used professionally?",
                                ["Docker", "Docker Compose", "Kubernetes", "Nomad", "Podman"], "checkbox_group")
    assert got == "Docker||Docker Compose||Kubernetes"
    areas = ["Networking", "Scripting", "Linux Administration"]
    assert skill_checklist_value("Please select all fields you have experience with:", areas, "checkbox_group") == "||".join(areas)
