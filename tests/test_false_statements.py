"""Answers that were not merely wrong but untrue, and the loops around them.

Every case is from two live runs on 2026-09-02 (23:16 Workday/Flex, 23:19
onlyfy/Springtime). Between them the bot claimed EU citizenship it does not
have, said it had worked at a company it never worked for, reported a name it
never typed as typed, and went round a Workday sign-in wall three times.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest


def _profile() -> dict:
    return json.loads(Path("app/external/profile.json").read_text(encoding="utf-8"))


def _facts() -> dict:
    profile = _profile()
    return {
        **profile["personal"],
        **profile.get("preferences", {}),
        **profile.get("facts", {}),
        "education": profile["education"],
        "work_experience": profile["work_experience"],
    }


def _applicant() -> dict:
    profile = _profile()
    return {
        "personal": profile["personal"],
        "preferences": profile.get("preferences", {}),
        "education": profile["education"],
        "work_experience": profile["work_experience"],
        "skills_years": profile.get("skills_years", {}),
    }


def _plan(question, options, *, location="Vienna, Austria", kind="select", required=True):
    from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action

    intent = classify_intent(question, "", kind=kind, options=list(options))
    plan = policy_action(
        intent, options=list(options), facts=_facts(), applicant=_applicant(),
        job={"location": location, "company": "Springtime Technologies"},
        required=required, question=question, kind=kind,
    )
    return intent, plan


# ---------------------------------------------------------------------------
# "EU citizen - no need to for work permit"
# ---------------------------------------------------------------------------


AUSTRIAN_PERMIT_OPTIONS = [
    "EU citizen - no need to for work permit",
    "Work permit for Austria available",
    "Work permit required",
    "Other",
]


def test_a_permit_status_never_claims_a_right_that_does_not_exist():
    """The live answer was the first row. The applicant is a Turkish citizen."""
    _intent, plan = _plan("Work permit status", AUSTRIAN_PERMIT_OPTIONS)
    assert plan is not None
    assert plan["value"] == "Work permit required"


@pytest.mark.parametrize(
    "options",
    [
        ["EU citizen - no need to for work permit", "Other"],
        ["I am an EU/EEA citizen", "I am a Swiss citizen"],
        ["Permanent resident", "Citizen of this country"],
    ],
)
def test_a_list_with_no_truthful_row_declines(options):
    """Declining sends the question on. Picking the only row would lie."""
    _intent, plan = _plan("Work permit status", options)
    assert plan is None or plan.get("value") not in options


def test_a_bare_no_never_matches_a_sentence_that_merely_contains_it():
    """find_option scored "No" at 0.72 against "...no need to for work permit"."""
    from app.external.local_engine.utils import find_option

    assert find_option("No", AUSTRIAN_PERMIT_OPTIONS) is None
    # A real boolean list is untouched, and so is a sentence that OPENS with
    # the word.
    assert find_option("No", ["Yes", "No"]) == "No"
    assert find_option("No", ["Ja", "Nein"]) == "Nein"
    assert find_option(
        "No", ["Yes, I have a disability", "No, I do not have a disability"]
    ) == "No, I do not have a disability"


@pytest.mark.parametrize(
    "option, expected",
    [
        ("EU citizen - no need to for work permit", True),
        ("I am an EU national", True),
        ("Permanent resident", True),
        ("Non-EU citizen - work permit required", False),
        ("Work permit required", False),
        ("Third country national", False),
        ("US Citizen", False),
    ],
)
def test_the_free_movement_veto_knows_which_rows_are_claims(option, expected):
    from app.external.local_engine.ai.form_agent_v2 import _claims_free_movement

    assert _claims_free_movement(option) is expected


# ---------------------------------------------------------------------------
# A legal answer left over from an earlier session
# ---------------------------------------------------------------------------


def test_a_prefilled_legal_answer_that_contradicts_policy_is_corrected():
    """Workday keeps a draft server-side. "Have you previously worked at
    Flex?" came back already selected Yes, and `answered=true` meant nothing
    re-examined it."""
    from app.external.local_engine.form_engine import FormEngine

    engine = FormEngine.__new__(FormEngine)
    engine._prefill_decisions = {}
    engine.profile_data = _profile()
    engine.job = SimpleNamespace(
        title="IT Systems Administrator", company="Flex",
        location="Tczew, Poland", description="",
    )
    engine.answer_engine = SimpleNamespace(
        profile=SimpleNamespace(
            personal=_profile()["personal"],
            preferences=_profile().get("preferences", {}),
        )
    )

    def field(label, value):
        return SimpleNamespace(
            label=label, context_text="", kind="radio", options=["Yes", "No"],
            value=value, answered=True, valid=True, error="", required=True,
            fingerprint=f"{label}|{value}",
        )

    assert engine._should_correct_prefilled(field("Have you previously worked at Flex?", "Yes"))
    assert not engine._should_correct_prefilled(field("Have you previously worked at Flex?", "No"))
    assert engine._should_correct_prefilled(
        field("Are you legally authorized to work in Poland?", "Yes")
    )


@pytest.mark.parametrize(
    "label, intent",
    [
        # NAGA (PeopleForce, Bucharest) asked it this way. Neither phrase list
        # had "authorization to work", the model got it and said Yes.
        ("Do you have current authorization to work in the location where "
         "this role is based?", "WORK_AUTHORIZATION"),
        ("Do you have permission to work in the UK?", "WORK_AUTHORIZATION"),
        # Needing it is the other question, and is answered Yes.
        ("Will you need authorization to work in Germany?", "VISA_SPONSORSHIP"),
    ],
)
def test_holding_versus_needing_work_authorization(label, intent):
    from app.external.local_engine.ai.intent_classification import classify_intent

    assert classify_intent(label, "", kind="combobox", options=["Yes", "No"]) == intent


# ---------------------------------------------------------------------------
# A value read from a control that is no longer this field
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, identity, same",
    [
        ("First Name", "First Name | firstName", True),
        ("Last Name", "Family Name | lastName", True),
        ("Email", "Email Address | email", True),
        ("City", "City | city-input", True),
        ("Notice period:", "Notice period | notice", True),
        # The one that mattered: Workday replaced the First Name input and the
        # marker landed on the preferred-name control, whose value then read
        # back as "already written correctly" for a box the form called empty.
        ("First Name", "I have a preferred name | preferredName", False),
        # No identity at all is not a contradiction, and neither is a machine
        # id: "candidateIsPreviousWorker" shares no word with "Have you
        # previously worked at Flex?" and IS that control. Refusing it blocked
        # the answer three times in a row and stopped the run -- worse than
        # the false confirmation this guard exists to catch, so only a
        # positive contradiction between two KNOWN facts counts.
        ("First Name", "", True),
        ("Have you previously worked at Flex?",
         "candidateIsPreviousWorker | previousWorker--candidateIsPrevious", True),
        ("First Name", "legalNameSection_firstName", True),
        ("Notice period:", "input-42", True),
    ],
)
def test_a_live_value_is_only_trusted_from_the_right_control(label, identity, same):
    from app.external.local_engine.form_engine import FormEngine

    engine = FormEngine.__new__(FormEngine)
    field = SimpleNamespace(label=label, kind="text")
    assert engine._live_state_is_this_field(
        field, {"identity": identity, "value": "x"}
    ) is same


# ---------------------------------------------------------------------------
# A checkbox is a claim, not a place to put a name
# ---------------------------------------------------------------------------


def test_a_checkbox_never_receives_a_text_fact():
    """"I have a preferred name" was filled with "Yigit", which ticked it."""
    from app.external.local_engine.form_engine import FormEngine

    box = SimpleNamespace(
        label="I have a preferred name", context_text="", kind="checkbox", options=[]
    )
    assert FormEngine._semantic_profile_kind(box) == ""

    text_box = SimpleNamespace(
        label="Preferred Name", context_text="", kind="text", options=[]
    )
    assert FormEngine._semantic_profile_kind(text_box) == "preferred_name"


# ---------------------------------------------------------------------------
# "Phone Number" that wants a device type
# ---------------------------------------------------------------------------


def test_a_device_type_picker_is_not_the_number_box():
    """The engine tried to select 5301234566 among Mobile/Telephone/VoIP and
    stopped the run for manual intervention."""
    from app.external.local_engine.form_engine import FormEngine

    picker = SimpleNamespace(
        label="Phone Number", context_text="", kind="combobox",
        options=["Select One", "Mobile", "Telephone", "VoIP"],
    )
    assert FormEngine._semantic_profile_kind(picker) == "phone_type"

    number = SimpleNamespace(label="Phone Number", context_text="", kind="tel", options=[])
    assert FormEngine._semantic_profile_kind(number) == "phone"

    dial = SimpleNamespace(
        label="Phone Number", context_text="", kind="select",
        options=["+90 Türkiye", "+49 Deutschland", "+1 United States"],
    )
    assert FormEngine._semantic_profile_kind(dial) == "phone"


# ---------------------------------------------------------------------------
# The Workday loop
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label",
    [
        "Use My Last Application", "Back to Job Posting", "Sign In",
        "Search for All Opportunities", "Create Account", "Save Job",
    ],
)
def test_a_decoy_is_never_a_way_forward(label):
    from app.external.local_engine.action_words import is_decoy
    from app.external.local_engine.ats.base import ATSAdapter
    import re

    assert is_decoy(label)
    patterns = ATSAdapter._action_patterns(None)
    assert not any(re.search(pattern, label, re.I) for pattern in patterns), label


@pytest.mark.parametrize("label", ["Apply Manually", "Next", "Submit", "Continue"])
def test_a_real_action_is_not_mistaken_for_a_decoy(label):
    from app.external.local_engine.action_words import is_decoy

    assert not is_decoy(label)


def test_workday_recognises_its_manual_door():
    from app.external.local_engine.ats.workday import WorkdayAdapter

    for label in ("Apply Manually", "apply manually", "Manuell bewerben"):
        assert WorkdayAdapter.APPLY_MANUALLY.match(label)
    for label in ("Use My Last Application", "Autofill with Resume", "Apply"):
        assert not WorkdayAdapter.APPLY_MANUALLY.match(label)


# ---------------------------------------------------------------------------
# The fields that were left empty
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question, options, expected",
    [
        ("Level of English:", ["Native", "Professional fluency", "Advance", "Basic Knowledge"],
         "Professional fluency"),
        ("Level of English:", ["A1", "A2", "B1", "B2", "C1", "C2"], "C1"),
        ("Sprachkenntnisse in Deutsch",
         ["Muttersprache", "Verhandlungssicher", "Gut", "Grundkenntnisse", "Keine"],
         "Grundkenntnisse"),
    ],
)
def test_a_language_scale_is_answered_from_the_documented_level(question, options, expected):
    """It is not a yes/no question, so the yes/no matcher found nothing and
    five providers were spent leaving the field empty."""
    _intent, plan = _plan(question, options, kind="radio", required=False)
    assert plan is not None and plan["value"] == expected


def test_a_language_level_is_never_overstated():
    """B1 German may answer "Gut"; it may never answer "Muttersprache"."""
    from app.external.local_engine.ai.form_agent_v2 import language_level_option

    scale = ["Muttersprache", "Verhandlungssicher", "Gut", "Grundkenntnisse"]
    assert language_level_option(scale, "Basic", "A1") == "Grundkenntnisse"
    assert language_level_option(scale, "Professional", "C1") == "Verhandlungssicher"
    assert language_level_option(scale, "", "") is None


def test_the_free_text_questions_that_stayed_empty_are_answered():
    _intent, plan = _plan("Highest completed education", [], kind="text")
    assert plan is not None and plan["value"] == "Bachelor's degree"

    _intent, plan = _plan(
        "This position requires relocation - are you willing to relocate to Vienna?",
        [], kind="text",
    )
    assert plan is not None and plan["value"] == "Yes"


# ---------------------------------------------------------------------------
# Five providers on one optional question
# ---------------------------------------------------------------------------


def test_an_action_word_outside_the_enum_is_read_not_discarded():
    from app.external.local_engine.ai.runtime import _FORM_AGENT_ACTION_SYNONYMS

    assert _FORM_AGENT_ACTION_SYNONYMS["skip"] == "skip_optional"
    assert _FORM_AGENT_ACTION_SYNONYMS["select"] == "select_option"
    assert _FORM_AGENT_ACTION_SYNONYMS["type"] == "fill_text"
    assert _FORM_AGENT_ACTION_SYNONYMS["manual"] == "manual_required"


def test_two_routes_agreeing_to_skip_an_optional_question_ends_the_cascade():
    from types import SimpleNamespace as NS

    from app.external.local_engine.ai import runtime as rt
    from app.external.local_engine.ai.config import AIConfig, ModelConfig

    class _Memory:
        def record_usage(self, *args, **kwargs):
            return None

    class _Provider:
        calls = 0

        def complete(self, messages, **kwargs):
            _Provider.calls += 1
            return NS(model="t", json=lambda: {"action": "skip", "reason": "optional"})

    config = AIConfig(
        enabled=True,
        routing={role: f"m_{role}" for role in ("fast", "heavy", "gemini", "zai")},
        models={
            f"m_{role}": ModelConfig(
                name=role, model=f"t-{role}",
                base_url="https://example.invalid/v1", api_key_env="",
            )
            for role in ("fast", "heavy", "gemini", "zai")
        },
    )
    lines: list[str] = []
    original = rt.build_provider_factory
    rt.build_provider_factory = lambda cfg, transport: (lambda route, model: _Provider())
    try:
        coordinator = rt.RecoveryCoordinator(config, memory=_Memory(), logger=lines.append)
        # A question with no policy answer at all. "Anything else you would
        # like us to know?" used to stand here and now has one -- an open
        # invitation on a real application is answered, not skipped -- which
        # would make this test pass before the cascade it exists to exercise
        # is ever reached.
        field = NS(
            label="Which of our product lines interests you most?", kind="textarea",
            required=False, value="", error="", options=[], context_text="",
        )
        plan = coordinator.resolve_field_action(
            field,
            {"current_index": 0, "fields_in_dom_order": [{"index": 0, "label": field.label, "kind": "textarea"}]},
            job_id="j", known_facts={}, applicant_context={}, job_context={},
        )
    finally:
        rt.build_provider_factory = original

    assert plan["action"] == "skip_optional"
    assert _Provider.calls == 2, "the cascade kept asking after the routes agreed"
    assert any("read as skip_optional" in line for line in lines)


# ---------------------------------------------------------------------------
# The pause key that was never registered
# ---------------------------------------------------------------------------


def test_overlapping_runs_each_get_a_working_pause_key():
    """A run at 23:16 printed "could not be registered", and every later
    "press Ctrl+Alt+P to continue" was then untrue.

    RegisterHotKey is exclusive, so overlapping runs used to be pushed onto
    different combinations and eventually onto none at all.  The low level
    keyboard hook is not exclusive: every concurrent run now sees the SAME
    advertised key, and the label is true for all of them."""
    from app.external.manual_pause import ManualPauseController

    controllers = [ManualPauseController() for _ in range(3)]
    try:
        started = [(controller.start(), controller.HOTKEY_LABEL) for controller in controllers]
        if not started[0][0]:
            pytest.skip("global hotkeys are unavailable in this environment")
        assert all(ok for ok, _ in started), started
        # Whoever lost RegisterHotKey still has a global route, so it must not
        # advertise a fallback combination it does not actually own.
        for controller, (_, label) in zip(controllers, started):
            if controller._hooked:
                assert label == "Ctrl+Alt+P", label
            assert controller.registered, controller.error
    finally:
        for controller in controllers:
            controller.stop()


def test_one_press_is_one_pause_when_both_routes_see_it():
    """RegisterHotKey and the low level hook both report the same keystroke.

    Without the debounce that is pause-then-resume in a few milliseconds: the
    key looks completely dead."""
    from app.external.manual_pause import ManualPauseController

    controller = ManualPauseController()
    try:
        controller._trigger("hotkey")
        controller._trigger("hook")
        assert controller.paused is True
        assert controller.pause_count == 1
    finally:
        controller._paused.clear()


def test_a_pause_with_no_hotkey_still_tells_the_truth():
    from app.external.manual_pause import ManualPauseController

    controller = ManualPauseController()
    controller._registered = False
    try:
        assert controller.toggle() is True
    finally:
        controller.toggle()


def test_enter_in_the_console_is_not_a_pause_key():
    """"Any key pauses" made ENTER a pause key.

    The operator types in this window constantly - a stray ENTER paused the
    run, and the next console read a checkpoint later resumed it. Only P is a
    command now; everything else is swallowed."""
    from app.external.manual_pause import ManualPauseController

    controller = ManualPauseController()
    controller._drain_console = staticmethod(lambda: "\r\n")  # type: ignore[method-assign]
    assert controller._console_key_pressed() is False
    controller._drain_console = staticmethod(lambda: "P")  # type: ignore[method-assign]
    assert controller._console_key_pressed() is True


def test_a_pause_is_not_undone_by_the_echo_of_its_own_press():
    """A held Ctrl+Alt+P repeats, and the console copy of the press arrives at
    the next checkpoint. Both used to resume the run by themselves, seconds
    after it had paused, and the operator's half-finished edit was overwritten."""
    from app.external.manual_pause import ManualPauseController

    controller = ManualPauseController()
    try:
        controller._trigger("hotkey")
        assert controller.paused is True
        controller._last_trigger = 0.0  # past the debounce, still inside the dwell
        controller._trigger("console")
        assert controller.paused is True, "an echo resumed the run"
    finally:
        controller._paused.clear()


def test_what_the_operator_filled_during_a_pause_is_left_alone():
    """The reset after a resume reopens every give-up ledger. Without this lock
    it reopened the fields the human had just fixed too: the engine walked back
    over them, disagreed with the operator's value and rewrote it.

    Measured on a live Paylocity form: 18 filled controls locked, and the
    ordered pass started at Country - the only empty required field."""
    from types import SimpleNamespace

    from app.external.local_engine.form_engine.core import FormEngineCore
    from app.external.local_engine.form_engine.extraction import FieldExtractionMixin

    def field(value):
        return SimpleNamespace(label="LinkedIn URL", kind="url", value=value)

    stub = SimpleNamespace(
        _manual_locked_operations={"k": "https://www.linkedin.com/in/candidate-handle"},
        _manual_lock_logged=set(),
        _operation_key=lambda _field: "k",
        _looks_like_placeholder=FieldExtractionMixin._looks_like_placeholder,
    )
    active = FormEngineCore._manual_lock_active
    assert active(stub, field("https://www.linkedin.com/in/candidate-handle")) is True
    # An ATS that reformats the value still holds the operator's answer.
    assert active(stub, field("linkedin.com/in/candidate-handle")) is True
    # A control that went blank again belongs to the engine once more.
    assert active(stub, field("")) is False
    assert "k" not in stub._manual_locked_operations


def test_a_placeholder_row_is_not_an_operator_answer():
    """A select sitting on "--" reads back non-empty. Locking it would retire a
    required question nobody had answered."""
    from types import SimpleNamespace

    from app.external.local_engine.form_engine.core import FormEngineCore
    from app.external.local_engine.form_engine.extraction import FieldExtractionMixin

    stub = SimpleNamespace(
        _manual_locked_operations={"k": "--"},
        _manual_lock_logged=set(),
        _operation_key=lambda _field: "k",
        _looks_like_placeholder=FieldExtractionMixin._looks_like_placeholder,
    )
    field = SimpleNamespace(
        label="Have you worked with us before?", kind="combobox", value="--",
    )
    assert FormEngineCore._manual_lock_active(stub, field) is False
