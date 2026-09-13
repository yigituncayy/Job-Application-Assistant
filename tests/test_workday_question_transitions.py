"""Regressions from live Workday questionnaires and the user's Apex capture."""
from dataclasses import replace
from app.external.local_engine.ai.intent_classification import dependency_hint, asks_for_detail
from app.external.local_engine.form_engine.agent import FieldAgentMixin
from app.external.local_engine.form_engine.answers import AnswerSelectionMixin
from app.external.local_engine.models import DetectedField

CONSENT = 'Would you like to receive interview scheduling assistance and application updates via digital messaging, in addition to email? If “Yes,” you consent to receive messages through SMS or WhatsApp, depending on Aristocrat’s setup in your country. You can opt out at any time. For more information on your privacy rights, please see our Privacy Notice.'

def test_workday_sms_question_is_not_language_dependent_or_an_email_address():
    field = DetectedField("e6", "sms", "combobox", CONSENT,
        options=["Yes - SMS/WhatsApp and Email", "No - Email Only"])
    assert dependency_hint(CONSENT) == {}
    assert AnswerSelectionMixin._semantic_profile_kind(field) == ""

def test_real_visa_followup_still_depends_on_yes_and_requires_detail():
    question = "if yes, what visa sponsorship would you require?"
    assert dependency_hint(question)["condition"] == "PARENT_YES"
    assert asks_for_detail(question)

def test_workday_select_one_questions_cannot_share_option_cache():
    field = DetectedField("e4", "noncompete", "combobox", "Select One", dom_id="primaryQuestionnaire--noncompete")
    other = replace(field, key="e5", fingerprint="language", dom_id="primaryQuestionnaire--language")
    assert FieldAgentMixin._agent_option_semantic_key(field) != FieldAgentMixin._agent_option_semantic_key(other)
