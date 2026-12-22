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
        # Applitrak "Eignung:" -- the truthful row, vetoed until 2026-09-14.
        ("Nein, ich habe keine Arbeitserlaubnis..", False),
        ("Keine Arbeitserlaubnis erforderlich", True),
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


def test_a_misspelt_or_foreign_rung_keeps_its_level():
    """Orbital (live): "Proffesional" matched no rung and C1 answered Conversational."""
    from app.external.local_engine.ai.form_agent_v2 import language_level_option

    orbital = ["None", "Conversational", "Proffesional", "Native or Bilingual"]
    assert language_level_option(orbital, "Professional", "C1") == "Proffesional"
    assert language_level_option(orbital, "Intermediate", "B1") == "Conversational"
    spanish = ["Básico", "Intermedio", "Avanzado", "Nativo"]
    assert language_level_option(spanish, "Professional", "C1") == "Avanzado"
    assert language_level_option(spanish, "Basic", "A2") == "Básico"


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
                assert label == "P", label
            assert controller.registered, controller.error
    finally:
        for controller in controllers:
            controller.stop()


def test_ctrl_c_during_a_log_write_does_not_freeze_the_run(tmp_path):
    """Ctrl+C "closed" a live run: no HOT-SKIP line, no process.end, nothing.

    Python runs the SIGINT handler on the main thread between two bytecodes -
    here, inside the log sink's write. The handler prints, the print is
    logged, the sink lock was a plain Lock: the run froze for good. Measured
    6 hangs out of 6 with Ctrl+C sent during logging."""
    import threading

    from app.obs.sink import JsonlSink

    sink = JsonlSink(tmp_path / "run.jsonl")
    real = sink._handle

    class HandlerFiresMidWrite:
        fired = False

        def write(self, text):
            if not HandlerFiresMidWrite.fired:
                HandlerFiresMidWrite.fired = True
                sink.write({"event": "console", "msg": "[HOT-SKIP] Ctrl+C"})
            return real.write(text)

        def flush(self):
            real.flush()

        def close(self):
            real.close()

    sink._handle = HandlerFiresMidWrite()
    worker = threading.Thread(target=sink.write, args=({"event": "dom"},), daemon=True)
    worker.start()
    worker.join(5)
    assert not worker.is_alive(), "a printing signal handler deadlocked the log sink"
    sink.close()
    assert (tmp_path / "run.jsonl").read_text(encoding="utf-8").count("\n") == 2


def test_p_typed_inside_a_word_is_not_the_pause_key():
    """P is a plain letter. The operator fixes fields during a pause; "Python"
    typed there must not resume the run under their hands, and a P in a word
    must not pause it. Only a lone tap - quiet before and after - toggles."""
    from app.external.manual_pause import ManualPauseController as C

    c = C()

    def key(vk, t, ctrl=False, alt=False, other=False):
        posted = c._key_event(vk, True, ctrl, alt, other, t)
        c._key_event(vk, False, False, False, False, t + 0.01)
        return posted

    H, P = 0x48, C._VK_P

    # "help": the P follows L within typing rhythm -> echo only.
    assert key(H, 10.0) == 0
    assert key(P, 10.2) == C._WM_APP_P_ECHO
    # "up" then space right after: the tap is posted, but the next key
    # bumps the sequence, so the confirmation never toggles.
    assert key(P, 20.0) == C._WM_APP_P_TAP
    seq = c._key_seq
    key(0x20, 20.1)
    c._confirm_tap(seq)
    assert c.paused is False
    # A lone tap toggles; Shift+P (capital letter) and Ctrl+P do not.
    assert key(P, 30.0) == C._WM_APP_P_TAP
    c._confirm_tap(c._key_seq)
    assert c.paused is True
    c._paused.clear()
    assert key(P, 40.0, other=True) == C._WM_APP_P_ECHO
    assert key(P, 50.0, ctrl=True) == C._WM_APP_P_ECHO
    assert key(P, 60.0, ctrl=True, alt=True) == C._WM_APP_TOGGLE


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


def test_an_open_console_prompt_keeps_its_keystrokes():
    """The manual prompt's ENTER was drained by the pause poll every 50 ms, so
    only the 20 s timeout ever answered it."""
    from app.external.manual_pause import ManualPauseController

    controller = ManualPauseController()
    drained = []
    controller._drain_console = staticmethod(lambda: drained.append(1) or "\r")  # type: ignore[method-assign]
    with controller.console_prompt():
        assert controller._console_key_pressed() is False
    assert not drained
    controller._console_key_pressed()
    assert drained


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


# ---------------------------------------------------------------------------
# "This role requires EU/German citizenship ... Do you meet this requirement?"
# ---------------------------------------------------------------------------
#
# Live run, 2026-09-12, a German ATS. The log line was
#
#   [FORM-AGENT] policy intent=VISA_SPONSORSHIP action=select_option value=Yes
#
# and the Yes went to an employer as a claim to an EU passport. The sentence
# names a residence permit, so the "do you need a permit" rule classified it,
# and needing a permit IS answered Yes.


GERMAN_CITIZENSHIP_WALL = (
    "This role requires EU/German citizenship (EU/German passport required "
    "\u2014 a work or residence permit does not qualify). "
    "Do you meet this requirement?"
)


def test_a_citizenship_requirement_is_not_the_sponsorship_question():
    intent, plan = _plan(GERMAN_CITIZENSHIP_WALL, ["Yes", "No"], location="Berlin, Germany")
    assert intent == "CITIZENSHIP_REQUIREMENT"
    assert plan is not None
    assert plan["value"] == "No"


@pytest.mark.parametrize(
    "question, expected",
    [
        # Every one of these is answered from the applicant's own passport.
        ("Are you an EU citizen?", "No"),
        ("Do you hold an EU/EEA passport?", "No"),
        ("Do you have German citizenship?", "No"),
        ("Besitzen Sie die deutsche Staatsb\u00fcrgerschaft?", "No"),
        ("Are you a citizen of the United States?", "No"),
        # ...including when it is true. The guard is a fact check, not a
        # reflex that says No to anything with the word citizenship in it.
        ("Are you a Turkish citizen?", "Yes"),
        ("T\u00fcrkiye Cumhuriyeti vatanda\u015f\u0131 m\u0131s\u0131n\u0131z?", "Yes"),
    ],
)
def test_a_named_citizenship_is_checked_against_the_one_he_has(question, expected):
    _intent, plan = _plan(question, ["Yes", "No"])
    assert plan is not None
    assert plan["value"] == expected


def test_the_sponsorship_question_still_answers_yes():
    """The fix must not invert the question it was confused with."""
    _intent, plan = _plan(
        "Will you now or in the future require visa sponsorship?", ["Yes", "No"],
    )
    assert plan is not None
    assert plan["value"] == "Yes"


@pytest.mark.parametrize(
    "question",
    [
        # Neither of these asserts a nationality, so neither is this question.
        "Do you have a valid passport?",
        "What is your country of citizenship?",
    ],
)
def test_a_passport_question_that_claims_nothing_is_left_alone(question):
    from app.external.local_engine.ai.intent_legal import asks_citizenship_requirement

    assert asks_citizenship_requirement(question) is False


def _guard_engine():
    from app.external.local_engine.form_engine import FormEngine

    engine = FormEngine.__new__(FormEngine)
    engine.profile_data = _profile()
    engine.job = SimpleNamespace(
        title="IT Support Specialist", company="Springtime",
        location="Berlin, Germany", description="",
    )
    engine.answer_engine = SimpleNamespace(
        profile=SimpleNamespace(
            personal=_profile()["personal"],
            preferences=_profile().get("preferences", {}),
        )
    )
    return engine


def _guard_field(label, options=("Yes", "No"), context=""):
    return SimpleNamespace(
        label=label, context_text=context, kind="radio", options=list(options),
        value="", answered=False, valid=True, error="", required=True,
        fingerprint=label,
    )


@pytest.mark.parametrize(
    "label, context, answer, blocked",
    [
        (GERMAN_CITIZENSHIP_WALL, "", "Yes", True),
        (GERMAN_CITIZENSHIP_WALL, "", "No", False),
        # The requirement is often a paragraph above a bare control.
        ("Do you meet this requirement?",
         "This position requires German citizenship.", "Yes", True),
        # A neighbouring citizenship sentence may not veto an unrelated Yes.
        ("Are you willing to relocate?",
         "We also hire EU citizens for our Berlin office.", "Yes", False),
        # An option that states the claim itself, however it was matched.
        ("Work permit status", "", "EU citizen - no need to for work permit", True),
        # The same lie told backwards.
        ("Do you require visa sponsorship in Germany?", "", "No", True),
        ("Do you require visa sponsorship in Germany?", "", "Yes", False),
        # True statements are untouched.
        ("Are you a Turkish citizen?", "", "Yes", False),
        ("Do you have a valid passport?", "", "Yes", False),
    ],
)
def test_the_truth_guard_reads_the_sentence_the_answer_lands_on(label, context, answer, blocked):
    """The last gate before a control, blind to which layer produced the answer."""
    from app.external.local_engine.form_engine.answer_selection import _false_legal_claim

    engine = _guard_engine()
    field = _guard_field(label, context=context)
    assert bool(_false_legal_claim(engine, field, answer)) is blocked


def test_a_blocked_yes_is_replaced_by_the_truthful_row():
    from app.external.local_engine.form_engine.answer_selection import _truthful_replacement

    engine = _guard_engine()
    assert _truthful_replacement(engine, _guard_field(GERMAN_CITIZENSHIP_WALL)) == "No"


def test_a_list_with_no_truthful_citizenship_row_is_not_answered():
    """Declining raises the manual checkpoint; picking the row would lie."""
    from app.external.local_engine.form_engine.answer_selection import _truthful_replacement

    engine = _guard_engine()
    field = _guard_field(GERMAN_CITIZENSHIP_WALL, options=["Yes, I am an EU citizen"])
    assert _truthful_replacement(engine, field) == ""


@pytest.mark.parametrize(
    "question",
    [
        # A NEGATED CITIZENSHIP IS THE OPPOSITE QUESTION, and its honest
        # answer is Yes. Reading these as claims would refuse the only
        # truthful answer on the page.
        "If you are not an EU citizen, will you require sponsorship?",
        "As a non-EU citizen, do you need a work permit?",
    ],
)
def test_a_negated_citizenship_is_not_a_claim(question):
    from app.external.local_engine.ai.intent_legal import (
        answer_claims_unheld_citizenship,
    )

    assert answer_claims_unheld_citizenship(
        question, "", "Yes", citizenship="T\u00fcrkiye",
    ) is False


def test_the_truthful_row_is_not_vetoed_as_a_claim():
    """"I am not an EU citizen" states the fact; only the claim is refused."""
    from app.external.local_engine.ai.intent_legal import _claims_free_movement

    assert _claims_free_movement("I am not an EU citizen") is False
    assert _claims_free_movement("I am an EU citizen") is True


@pytest.mark.parametrize(
    "question, expected",
    [
        # These forms are not written in English.
        ("Sind Sie EU-B\u00fcrger?", "No"),
        ("Besitzen Sie die deutsche Staatsangeh\u00f6rigkeit?", "No"),
        ("Heeft u de Nederlandse nationaliteit?", "No"),
        ("AB vatanda\u015f\u0131 m\u0131s\u0131n\u0131z?", "No"),
        ("T\u00fcrkiye Cumhuriyeti vatanda\u015f\u0131 m\u0131s\u0131n\u0131z?", "Yes"),
    ],
)
def test_a_citizenship_question_is_read_in_its_own_language(question, expected):
    _intent, plan = _plan(question, ["Yes", "No"])
    assert plan is not None
    assert plan["value"] == expected


# ---------------------------------------------------------------------------
# The Easy Apply engine carries its own copy of the same rule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question, expected",
    [
        (GERMAN_CITIZENSHIP_WALL, "No"),
        ("Are you an EU citizen?", "No"),
        ("Are you a citizen or permanent resident of the United States?", "No"),
        ("Are you a Turkish citizen?", "Yes"),
        # Not this question: no nationality is named, or it is negated.
        ("Do you have a valid passport?", ""),
        ("What is your country of citizenship?", ""),
        ("Do you require visa sponsorship?", ""),
        ("If you are not an EU citizen, do you require sponsorship?", ""),
    ],
)
def test_easy_apply_reads_a_citizenship_before_a_permit(question, expected):
    from app.answer_engine import AnswerEngine

    assert AnswerEngine._claimed_citizenship_answer(question) == expected


def test_easy_apply_files_a_citizenship_under_its_own_memory_key():
    """A stored sponsorship Yes must never be replayed onto this question."""
    from app.answer_engine import AnswerEngine

    engine = AnswerEngine.__new__(AnswerEngine)
    assert engine._semantic_key(GERMAN_CITIZENSHIP_WALL) == "citizenship_requirement"
    assert engine._semantic_key("Do you require visa sponsorship?") == "visa_sponsorship"


# ---------------------------------------------------------------------------
# The same questions, in the language the form is written in
# ---------------------------------------------------------------------------
#
# Live French Workday page (Concentrix, Boulogne-Billancourt), read through
# CDP while it stood already filled: "Etes-vous legalement autorise a
# travailler dans ce pays ?" answered **Oui**. No legal phrase list had the
# French wording, so the lexicon classified it from the word "pays" and it
# became a country question that a model then answered.


@pytest.mark.parametrize(
    "question, intent, answer",
    [
        ("Êtes-vous légalement autorisé à travailler dans ce pays ?",
         "WORK_AUTHORIZATION", "Non"),
        ("Avez-vous besoin aujourd'hui ou à l'avenir d'un parrainage pour "
         "continuer à travailler dans ce pays ?", "VISA_SPONSORSHIP", "Oui"),
        ("Bent u wettelijk bevoegd om in dit land te werken?",
         "WORK_AUTHORIZATION", "Nee"),
        ("¿Está legalmente autorizado a trabajar en este país?",
         "WORK_AUTHORIZATION", "No"),
    ],
)
def test_a_legal_question_is_not_a_country_question(question, intent, answer):
    options = {"Non": ["Oui", "Non"], "Oui": ["Oui", "Non"],
               "Nee": ["Ja", "Nee"], "No": ["Sí", "No"]}[answer]
    got_intent, plan = _plan(question, options, location="Boulogne-Billancourt, France")
    assert got_intent == intent
    assert plan is not None
    assert plan["value"] == answer


def test_a_bare_yes_no_still_refuses_a_sentence_that_contains_the_word():
    """The multilingual rung matches bare rows only."""
    from app.external.local_engine.ai.semantic_base import find_option

    assert find_option("No", ["Oui", "Non"]) == "Non"
    assert find_option("Yes", ["Ja", "Nein"]) == "Ja"
    assert find_option("No", AUSTRIAN_PERMIT_OPTIONS) is None


# Labels sent wrong between 2026-12-17 and 2026-12-21, read from the live logs.
@pytest.mark.parametrize("question, expected", [
    ("Are you someone with trans experience?", "no"),
    ("Do you currently work with our Principal Accountant PWC?", "no"),
    ("Do you have experience in installing stairlifts, wheelchair lifts, home elevators, and other mobility products?", "no"),
    ("Are you currently working towards a Bachelors or Master's Degree?", "no"),
    ("Do you have at least five years of experience as an IT Business Analyst, or in a similar role?", "no"),
    ("Have you completed the twelfth (12th) school grade, or GED?", "yes"),
    # An age is not a career: the years rule must not answer these.
    ("Are you 16 years of age or over?", "yes"),
    ("Are you less than 65 years old?", "yes"),
    ("Do you have experience with infrastructure monitoring and backup?", "yes"),
    ("Do you have any holidays planned over the next 6 months?", None),
])
def test_the_record_answers_closed_questions(question, expected):
    from app.external.local_engine.ai.answer_truth import expected_yes_no

    verdict = expected_yes_no(question, _profile())
    assert (verdict and verdict[0]) == expected


@pytest.mark.parametrize("question", [
    "Are you legal to work in the country where the position is located?",
    "Are you currently located in the National Capital Region?",
    "Can you provide verification of both your identity and authorization to work in Canada, to the extent required by law?",
])
def test_standing_abroad_is_not_claimed(question):
    _intent, plan = _plan(question, ["Yes", "No"], location="Ottawa, ON, Canada", kind="radio")
    assert plan is not None and plan["value"] == "No"


# Live labels, 2026-12-19..22 (Pinsent Masons, Enovos).
@pytest.mark.parametrize("question, expected", [
    ("Do you require any adjustments to the recruitment process?", "no"),
    ("Are you able to perform the essential functions with or without reasonable accommodation?", "yes"),
    ("If you are hired, will you need visa sponsorship or any other work authorization to continue employment?", None),
])
def test_adjustments_and_other_work_authorization(question, expected):
    from app.external.local_engine.ai.answer_truth import expected_yes_no

    verdict = expected_yes_no(question, _profile())
    assert (verdict[0] if verdict else None) == expected


def test_own_phone_beside_own_name_is_not_an_employers_phone():
    from app.external.local_engine.ai.intent_classification import classify_intent

    page = "Experience First Name Last Name Phone Number current employer start date end date job title"
    assert classify_intent("Phone Number", page, kind="tel", options=[]) == "PROFILE_PHONE"


def test_live_labels_of_2026_12_22():
    # Enovos: a diploma scale is no dial-code list. Three Ireland: no benefits
    # without a job; pronoun rows under "gender".
    from app.external.local_engine.utils import looks_like_dial_option_list

    scale = ["BAC", "BAC +1", "BAC +2", "BAC +3", "BAC +4", "BAC +5", "BAC +8"]
    assert not looks_like_dial_option_list(scale)
    assert _plan("* Highest diploma", scale, kind="combobox")[1]["value"] == "BAC +3"
    assert _plan("What other benefits do you receive? (eg, annual bonus)", [], kind="textarea")[0] == "CURRENT_BENEFITS"
    rows = ["She/Her", "He/Him", "They/Them", "Other", "Decline to self-identify"]
    assert _plan("What is your gender?", rows, kind="radio")[1]["value"] == "He/Him"


def test_page_agent_country_row_is_the_applicants():
    # dormakaba, 2026-12-20: "Algeria" chosen in the applicant's own Country list.
    from app.external.local_engine.ai.runtime_page_agent import _foreign_country

    assert _foreign_country("Algeria", "click Please select (in: Country*)")
    assert not _foreign_country("Turkey", "Country*")
    assert not _foreign_country("Germany", "In which country do you want to work")


def test_already_applied_line_is_not_a_condition():
    from app.external.local_engine.ats.flow.entry import _ALREADY_APPLIED

    assert _ALREADY_APPLIED.search("Airbus\nYou applied for this job on December 20, 2026.\nView Application")
    assert not _ALREADY_APPLIED.search("If you have already applied for this position, please log in.")


def test_board_id_is_read_from_parameter_and_path():
    from app.external.board_lookup import names_board_job

    assert names_board_job("https://www.solita.fi/positions/?gh_jid=6001473003")
    assert names_board_job("https://www.solita.fi/positions/cloud-engineer-aws-azure-6001473003/")
    assert not names_board_job("https://job-boards.greenhouse.io/solita/jobs/6001473003")
    assert not names_board_job("https://www.solita.fi/join-us/")
