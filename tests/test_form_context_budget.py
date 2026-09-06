"""Local packet checks for the observed Workday dependent-field contract.

These exercise serialized model input, not an invented employer webpage.
"""

from copy import deepcopy

import pytest

from app.external.local_engine.ai.form_context import prepare_payload
from app.external.local_engine.ai.form_contract import (
    compact_json, grounding_references, scalar_answer,
)


def _packet(state, manifest=None):
    return prepare_payload(
        form_state=state, current_field={"label": "Please specify", "kind": "text"},
        facts={}, applicant={}, job={}, host="workday", ats="workday",
        rejected=[], manifest=manifest,
    )[0]


def test_changed_parent_value_is_a_delta_but_changed_option_is_a_new_structure():
    state = {"current_index": 1, "fields_in_dom_order": [
        {"index": 0, "label": "Have you previously worked at Flex?",
         "kind": "radio", "options": ["Yes", "No"], "value": "No"},
        {"index": 1, "label": "Please specify", "kind": "text",
         "dependency": {"parent_index": 0, "parent_value": "No"}},
    ]}
    before = _packet(state)
    changed = deepcopy(state)
    changed["fields_in_dom_order"][0]["value"] = "Yes"
    changed["fields_in_dom_order"][1]["dependency"]["parent_value"] = "Yes"
    assert _packet(changed).structure_id == before.structure_id
    changed["fields_in_dom_order"][0]["options"] = ["Ja", "Nein"]
    assert _packet(changed).structure_id != before.structure_id


def test_a_distant_parent_at_index_zero_remains_in_the_delta():
    state = {"current_index": 3, "fields_in_dom_order": [
        {"index": 0, "label": "Have you previously worked at Flex?",
         "kind": "radio", "options": ["Yes", "No"], "value": "No"},
        {"index": 3, "label": "Please specify", "kind": "text",
         "dependency": {"parent_index": 0, "parent_value": "No"}},
    ]}
    payload = _packet(state, {}).payload
    assert {row["index"] for row in payload["form_manifest"]["relevant_fields"]} == {0, 3}
    assert payload["live_delta"]["structured_parent_values"][0]["value"] == "No"


def test_json_compression_preserves_values_and_stable_prefix():
    import json

    stable = {"known_facts": {"city": "İstanbul", "experience_years": 0}}
    first = {**stable, "current_field": {"label": "Please specify", "value": "No"}}
    second = {**stable, "current_field": {"label": "Kommentar:", "value": ""}}
    encoded = compact_json(first)
    assert json.loads(encoded) == first
    assert len(encoded) < len(json.dumps(first, ensure_ascii=False))
    assert encoded.split(',"current_field":')[0] == compact_json(second).split(',"current_field":')[0]


@pytest.mark.parametrize("value,expected", [(0, "0"), (False, "false"), (None, ""), ("Hayır", "Hayır")])
def test_scalar_answers_keep_zero_and_boolean_values(value, expected):
    assert scalar_answer(value) == expected


@pytest.mark.parametrize("value", [{"answer": "No"}, ["No"], float("inf"), float("nan")])
def test_an_object_or_non_finite_number_is_never_typed_as_an_answer(value):
    with pytest.raises(ValueError):
        scalar_answer(value)


def test_grounding_filters_unknown_references_without_inventing_a_source():
    facts = {"skills_years": {"Active Directory": 4}}
    assert grounding_references("skills_years.Active Directory", facts) == ["skills_years.Active Directory"]
    assert grounding_references(["skills_years", "invented.metric", {"key": "skills_years"}], facts) == ["skills_years"]
