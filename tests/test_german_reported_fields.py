from app.external.local_engine.utils import german_profile_name_kind
from app.external.local_engine.ai.intent_profile import _own_profile_intent
from app.external.local_engine.models import DetectedField
from app.external.local_engine.form_engine.answers import AnswerSelectionMixin
from app.country_pay import currency_in_question


def test_reported_combined_german_name_is_not_surname():
    for label in ("Vor- und Nachname", "Vorname und Nachname", "Vor-/Nachname"):
        assert german_profile_name_kind(label) == "full_name"
        assert _own_profile_intent(label, "text") == "PROFILE_FULL_NAME"
        field = DetectedField("name", "name", "text", label)
        assert AnswerSelectionMixin._semantic_profile_kind(field) == "full_name"


def test_all_fields_is_not_albanian_currency():
    assert currency_in_question("Expected salary All fields are required") == ""
    assert currency_in_question("Expected salary (in ALL)") == "ALL"
    assert currency_in_question("Expected salary (in EUR)") == "EUR"
