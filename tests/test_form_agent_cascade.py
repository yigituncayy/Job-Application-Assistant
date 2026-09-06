"""Form Agent v2 provider cascade: what happens when a route misbehaves.

Every case here comes from one live run against career.qvest.com. The bot
reached an optional German free-text box ("Was Du uns noch von Dir erzaehlen
moechtest:"), asked three routes about it, printed nothing but their payload
lines, and sat on the fourth for more than five minutes until it was killed by
hand. Three separate defects produced that single symptom.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.external.local_engine.ai import cascade
from app.external.local_engine.ai import runtime as rt
from app.external.local_engine.ai.config import AIConfig, ModelConfig
from app.external.local_engine.ai.provider import ProviderTimeout


class _Memory:
    """Usage recording is not under test; it must simply not be the failure."""

    def record_usage(self, *args, **kwargs) -> None:
        return None


def _coordinator(routes, logger):
    config = AIConfig(
        enabled=True,
        routing={role: f"model_{role}" for role in routes},
        models={
            f"model_{role}": ModelConfig(
                name=role, model=f"test-{role}",
                base_url="https://example.invalid/v1", api_key_env="",
            )
            for role in routes
        },
    )
    return rt.RecoveryCoordinator(config, memory=_Memory(), logger=logger)


def _field(kind: str = "textarea", label: str = "Kommentar:"):
    return SimpleNamespace(
        label=label, kind=kind, required=False, value="", error="",
        options=[], context_text="",
    )


def _state(label: str = "Kommentar:", kind: str = "textarea"):
    return {
        "current_index": 0,
        "fields_in_dom_order": [{"index": 0, "label": label, "kind": kind}],
    }


@pytest.fixture
def routed(monkeypatch):
    """Install a stub provider factory and return (make_coordinator, log)."""
    lines: list[str] = []

    def install(response_or_error, routes=("fast",)):
        class _Provider:
            def complete(self, messages, **kwargs):
                _Provider.last_kwargs = kwargs
                if isinstance(response_or_error, Exception):
                    raise response_or_error
                return SimpleNamespace(
                    model="test", json=lambda: dict(response_or_error)
                )

        monkeypatch.setattr(
            rt, "build_provider_factory",
            lambda config, transport: (lambda route, model: _Provider()),
        )
        return _coordinator(routes, lines.append), _Provider

    return install, lines


def test_missing_status_is_read_from_the_action(routed):
    """A JSON-mode route may omit `status`; the plan is still a plan.

    Only gpt-oss and Gemini enforce the strict schema. Every other route -- and
    gpt-oss itself after a json_validate_failed relaxed retry -- answers in
    plain JSON mode, where nothing requires the key to exist. Dropping those
    responses cost a whole cascade and printed nothing at all.
    """
    install, lines = routed
    coordinator, _ = install({
        "intent": "UNKNOWN", "action": "fill_text",
        "value": "Ich arbeite seit vier Jahren als Systemadministrator.",
        "confidence": 0.91,
    })

    plan = coordinator.resolve_field_action(
        _field(), _state(), job_id="j1",
        known_facts={}, applicant_context={}, job_context={},
    )

    assert plan["status"] == "planned"
    assert plan["action"] == "fill_text"
    assert plan["value"].startswith("Ich arbeite")
    assert any("read as planned from action=fill_text" in line for line in lines)


def test_response_without_a_usable_action_is_logged_not_dropped(routed):
    install, lines = routed
    coordinator, _ = install({"status": "unsure", "reason": "no idea"})

    plan = coordinator.resolve_field_action(
        _field(), _state(), job_id="j2",
        known_facts={}, applicant_context={}, job_context={},
    )

    assert plan["status"] == "provider_unavailable"
    assert any("unusable response" in line for line in lines)


def test_a_plan_below_its_confidence_gate_beats_a_manual_stop(routed):
    """It passed the intent lock, the option check and the semantic firewall.

    The live DOM still verifies whatever is typed, so the only alternative to
    using it is stopping the run and asking the applicant.
    """
    install, lines = routed
    coordinator, _ = install(
        {
            "status": "planned", "intent": "UNKNOWN", "action": "fill_text",
            "value": "Gerne stelle ich mich im Gespraech vor.",
            "confidence": 0.31,
        },
        routes=("fast", "heavy"),
    )

    plan = coordinator.resolve_field_action(
        _field(), _state(), job_id="j3",
        known_facts={}, applicant_context={}, job_context={},
    )

    assert plan["status"] == "planned"
    assert plan["source"].endswith(":below_gate")
    assert any("below its route gate" in line for line in lines)


def test_the_cascade_stops_at_its_wall_clock_budget(routed, monkeypatch):
    """urllib's timeout is per socket read, not a deadline for the call.

    Eight unbounded routes in sequence is a run that looks dead with the form
    still on screen, which is exactly how the live run ended.
    """
    monkeypatch.setattr(rt, "_FORM_AGENT_CASCADE_BUDGET_SECONDS", 0.2)
    install, lines = routed

    class _Slow:
        def complete(self, messages, **kwargs):
            time.sleep(0.25)
            raise ProviderTimeout("stalled")

    monkeypatch.setattr(
        rt, "build_provider_factory",
        lambda config, transport: (lambda route, model: _Slow()),
    )
    coordinator = _coordinator(
        ("fast", "heavy", "gemini", "zai"), lines.append
    )

    started = time.monotonic()
    plan = coordinator.resolve_field_action(
        _field(), _state(), job_id="j4",
        known_facts={}, applicant_context={}, job_context={},
    )
    elapsed = time.monotonic() - started

    assert plan["status"] == "provider_unavailable"
    assert elapsed < 1.0, "the cascade kept calling past its budget"
    assert any("cascade budget" in line for line in lines)


def test_a_free_text_box_gets_room_for_a_paragraph(routed):
    """400 tokens cut a German paragraph mid-string.

    gpt-oss then answers HTTP 400 json_validate_failed against its own schema,
    and a JSON-mode route returns a truncated object. Both were observed on the
    same textarea.
    """
    install, _ = routed
    coordinator, provider = install({
        "status": "planned", "intent": "UNKNOWN", "action": "fill_text",
        "value": "x", "confidence": 0.95,
    })

    coordinator.resolve_field_action(
        _field(), _state(), job_id="j5",
        known_facts={}, applicant_context={}, job_context={},
    )
    assert provider.last_kwargs["max_tokens"] >= 1000

    # Same label, one-line control: the ordinary budget still applies. It is
    # 700 and not the original 400 because the reason for 400 turned out to be
    # false -- Groq bills ACTUAL completion tokens, not the requested ceiling
    # (asking for 6000 and using 202 cost 214 of budget), and the limit its 429
    # actually names is a per-model DAILY bucket. The tight ceiling bought no
    # throughput while a measured 391-token answer sat nine tokens from being
    # truncated.
    coordinator.resolve_field_action(
        _field(kind="text"), _state(kind="text"), job_id="j6",
        known_facts={}, applicant_context={}, job_context={},
    )
    assert provider.last_kwargs["max_tokens"] == 700


def test_compacting_actually_compacts_and_keeps_the_options(routed):
    """The log used to claim "oversized -> compacted" for a 7% reduction.

    A textarea ships the whole CV and the whole job description as professional
    evidence, and bounding each branch left 8,559 of 9,191 chars in place.
    """
    payload = {
        "execution_contract": "ONLY_CURRENT_FIELD",
        "structure_id": "abc", "host": "career.example.com", "ats": "custom",
        "context_mode": "DELTA_FROM_FORM_MANIFEST",
        "form_manifest": {
            "form_summary": "s" * 700,
            "relevant_fields": [
                {"index": i, "semantic_context": "c" * 300} for i in range(4)
            ],
        },
        "known_facts": {f"fact_{i}": "v" * 200 for i in range(20)},
        "applicant_evidence": {
            "work_experience": [
                {"title": f"Role {i}", "summary": "w" * 900} for i in range(9)
            ],
            "education": [{"school": "e" * 800}],
        },
        "job_evidence": {"title": "IT", "description": "d" * 4000},
        "live_delta": {"progress": {"answered": 8, "unanswered": 5}},
        "current_index": 0,
        "current_field": {
            "label": "Was Du uns noch von Dir erzaehlen moechtest:",
            "kind": "textarea", "required": False, "value": "", "error": "",
            "options": [], "context": "q" * 1200,
        },
    }

    compact = rt.compact_form_payload_for_provider(payload, "fast", force=True)
    assert rt._payload_chars(compact) <= rt._FORM_PAYLOAD_COMPACT_TARGET_CHARS
    assert compact["current_field"]["label"].startswith("Was Du uns")
    # Untouched for a strong route that was not forced.
    assert rt.compact_form_payload_for_provider(payload, "fast") is payload


def test_visible_options_are_never_trimmed_away():
    """A select answer must equal one visible option string exactly."""
    options = [f"Land {i} " + "n" * 120 for i in range(250)]
    payload = {
        "current_index": 0,
        "known_facts": {f"fact_{i}": "v" * 400 for i in range(30)},
        "applicant_evidence": {"history": ["h" * 900] * 10},
        "job_evidence": {"description": "d" * 5000},
        "current_field": {
            "label": "Country", "kind": "select", "required": True,
            "options": options, "context": "", "value": "", "error": "",
        },
    }

    compact = rt.compact_form_payload_for_provider(payload, "fast", force=True)
    assert compact["current_field"]["options"] == options


# ---------------------------------------------------------------------------
# V98: the cascade is a QUEUE, not a broadcast
# ---------------------------------------------------------------------------


def _per_role_factory(monkeypatch, behaviour, routes):
    """Give each role its own stub and record the order they were asked in."""
    asked: list[str] = []
    lines: list[str] = []

    class _Provider:
        def __init__(self, role: str) -> None:
            self.role = role

        def complete(self, messages, **kwargs):
            asked.append(self.role)
            outcome = behaviour(self.role)
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(model=self.role, json=lambda: dict(outcome))

    monkeypatch.setattr(
        rt, "build_provider_factory",
        lambda config, transport: (
            lambda route, model: _Provider(str(route).replace("model_", ""))
        ),
    )
    return _coordinator(routes, lines.append), asked, lines


_GOOD = {
    "action": "type", "value": "Ich freue mich auf das Gespraech.",
    "confidence": 0.93, "short_reason": "open free-text box",
}


def test_the_cascade_stops_at_the_first_route_that_answers(monkeypatch):
    """One field costs ONE provider when that provider answers.

    The list is long so a refusal always has somewhere to go, not so that every
    account is billed for every field. A cascade that kept asking after an
    accepted plan would turn twelve routes into twelve times the bill and
    twelve times the wall clock, for one answer that was already in hand.
    """
    routes = ("fast", "zai", "heavy", "gemini", "nvidia")
    coordinator, asked, _ = _per_role_factory(monkeypatch, lambda role: _GOOD, routes)

    plan = coordinator.resolve_field_action(_field(), _state(), job_id="j1")

    assert plan.get("action") == "fill_text"
    assert asked == ["fast"], f"later routes were asked anyway: {asked}"


def test_a_refusal_moves_to_the_next_route_and_only_the_next(monkeypatch):
    """A dead account costs its position in the queue, and nothing after it.

    This is the property the whole order exists for: Groq answers 429, the very
    next route is somebody else's account, and the field is answered there.
    """
    routes = ("fast", "zai", "heavy", "gemini", "nvidia")
    coordinator, asked, _ = _per_role_factory(
        monkeypatch,
        lambda role: (
            ProviderTimeout("groq rate limited") if role == "fast" else _GOOD
        ),
        routes,
    )

    plan = coordinator.resolve_field_action(_field(), _state(), job_id="j2")

    # Derived from the cascade rather than frozen here: the property under test
    # is "the NEXT configured route answers", and pinning a particular pair
    # would turn every future reordering into a failure of this test instead of
    # a check of that property.
    configured = [r for r in cascade.TEXT_CASCADE_ROLES if r in routes]
    assert plan.get("action") == "fill_text"
    assert asked == configured[:2], asked
    assert len(asked) == 2, "a refusal cost more than its own position"


def test_the_order_asked_is_the_order_written_down(monkeypatch):
    """When everything fails, the queue is walked once, in cascade order.

    A field that nobody can answer is the worst case, and it is bounded by the
    cascade's own wall clock rather than by luck.
    """
    routes = ("fast", "zai", "heavy", "gemini", "nvidia")
    coordinator, asked, _ = _per_role_factory(
        monkeypatch, lambda role: ProviderTimeout("down"), routes
    )

    coordinator.resolve_field_action(_field(), _state(), job_id="j3")

    expected = [role for role in cascade.TEXT_CASCADE_ROLES if role in routes]
    assert asked == expected, asked
    assert len(asked) == len(set(asked)), "a route was asked twice"


def test_an_unconfigured_route_costs_nothing(monkeypatch):
    """A provider the operator never bought is skipped without a round trip.

    This is why the list can be long. Only the accounts actually installed on
    the machine are ever dialled.
    """
    routes = ("fast", "openrouter")
    coordinator, asked, _ = _per_role_factory(
        monkeypatch,
        lambda role: (ProviderTimeout("down") if role == "fast" else _GOOD),
        routes,
    )

    coordinator.resolve_field_action(_field(), _state(), job_id="j4")

    assert asked == ["fast", "openrouter"], asked


def test_role_aliases_do_not_buy_the_same_failed_answer_twice(monkeypatch):
    coordinator, asked, _ = _per_role_factory(
        monkeypatch, lambda role: ProviderTimeout("down"), ("fast", "heavy"),
    )
    coordinator.config.models["model_heavy"] = coordinator.config.models["model_fast"]
    coordinator.resolve_field_action(_field(), _state(), job_id="alias")
    assert asked == ["fast"]


def test_working_json_compatibility_is_reused_within_a_job(monkeypatch):
    """The observed json_validate_failed must not cost two calls per field."""
    from dataclasses import replace
    from app.external.local_engine.ai.provider import ProviderBadRequest

    calls = []

    class Provider:
        def complete(self, messages, **kwargs):
            calls.append(kwargs)
            if kwargs.get("json_schema"):
                raise ProviderBadRequest("json_validate_failed")
            return SimpleNamespace(model="fast", json=lambda: dict(_GOOD))

    monkeypatch.setattr(rt, "build_provider_factory", lambda *args: lambda *args: Provider())
    coordinator = _coordinator(("fast",), lambda _: None)
    coordinator.config.models["model_fast"] = replace(
        coordinator.config.models["model_fast"], response_mode="strict_json_schema",
    )
    for label in ("Kommentar:", "Was Du uns noch von Dir erzaehlen moechtest:"):
        result = coordinator.resolve_field_action(_field(label=label), _state(label), job_id="json")
        assert result["action"] == "fill_text"
    assert len(calls) == 3  # strict + working JSON, then JSON directly
    assert calls[0]["json_schema"]
    assert calls[1]["json_schema"] is calls[2]["json_schema"] is None
    assert all(0 < call["time_budget_seconds"] <= 75 for call in calls)
    coordinator.start_job("json")
    coordinator.resolve_field_action(_field(), _state(), job_id="json")
    assert len(calls) == 5  # a later application may try strict again


def test_profile_correction_invalidates_cached_plan_without_extra_prompt_keys(monkeypatch):
    coordinator, asked, _ = _per_role_factory(monkeypatch, lambda _: _GOOD, ("fast",))
    for years in (4, 4, 5):
        coordinator.resolve_field_action(
            _field(), _state(), job_id="facts", known_facts={"experience_years": years},
        )
    assert asked == ["fast", "fast"]  # compression mode alone costs no call
    before = len(asked)
    coordinator.resolve_field_action(
        _field(), _state(), job_id="facts", known_facts={"experience_years": 6},
    )
    assert len(asked) == before + 1


def test_model_provenance_is_resolved_locally_not_character_by_character(routed):
    install, _ = routed
    coordinator, _ = install({**_GOOD, "grounding_keys": "work_experience"})
    result = coordinator.resolve_field_action(
        _field(), _state(), applicant_context={"work_experience": [{"role": "Systemadministrator"}]},
    )
    assert result["grounding_keys"] == ["work_experience"]


def test_non_finite_confidence_cannot_bypass_the_gate(routed):
    install, lines = routed
    coordinator, _ = install({**_GOOD, "confidence": "Infinity"})
    result = coordinator.resolve_field_action(_field(), _state())
    assert result["confidence"] == 0.0
    assert result["source"].endswith(":below_gate")
    assert any("below its route gate" in line for line in lines)


def _answer_provider(monkeypatch, data, *, content="", finish="stop"):
    calls = []

    class Provider:
        def complete(self, messages, **kwargs):
            calls.append((messages, kwargs))

            def parsed():
                if isinstance(data, Exception):
                    raise data
                return data

            return SimpleNamespace(
                model="fast", json=parsed, content=content, finish_reason=finish,
                usage=SimpleNamespace(input_tokens=0, output_tokens=0, cached_tokens=0),
                latency_ms=0, retries=0,
            )

    monkeypatch.setattr(rt, "build_provider_factory", lambda *args: lambda *args: Provider())
    return _coordinator(("fast",), lambda _: None), calls


def test_field_answer_does_not_misfile_authorization_as_sponsorship(monkeypatch):
    import json

    coordinator, calls = _answer_provider(monkeypatch, {
        "status": "answered", "answer": "No", "confidence": 0.99,
        "canonical_intent": "VISA_SPONSORSHIP", "reusable": True,
    })
    result = coordinator.resolve_field_answer(_field(
        kind="text", label="Are you legally authorized to work in the country in which this role is located?",
    ))
    assert result is None
    assert len(calls) == 1
    assert json.loads(calls[0][0][-1]["content"])["intent_hint"] == "WORK_AUTHORIZATION"


def test_truncated_json_never_becomes_a_cover_letter(monkeypatch):
    from app.external.local_engine.ai.provider import ProviderInvalidResponse

    coordinator, calls = _answer_provider(
        monkeypatch, ProviderInvalidResponse("truncated JSON"),
        content='{"status":"answered","answer":"Ich arbeite', finish="length",
    )
    assert coordinator.resolve_field_answer(_field()) is None
    assert len(calls) == 1


def test_zero_answer_and_string_false_provenance_are_not_truthiness_coerced(monkeypatch):
    coordinator, _ = _answer_provider(monkeypatch, {
        "status": "answered", "answer": 0, "confidence": 0.9,
        "canonical_intent": "UNKNOWN", "reusable": "false",
    })
    assert coordinator.resolve_field_answer(_field(kind="number")) == "0"
    assert coordinator.last_answer_meta["reusable"] is False


def test_manual_free_text_rescue_keeps_the_existing_call_budget(monkeypatch):
    from dataclasses import replace

    coordinator, calls = _answer_provider(monkeypatch, {
        "status": "manual_required", "answer": "", "confidence": 0.9,
    })
    coordinator.config.budget = replace(coordinator.config.budget, max_field_answer_calls_per_job=1)
    assert coordinator.resolve_field_answer(_field()) is None
    assert len(calls) == 1


def test_manual_free_text_rescue_is_one_targeted_attempt(monkeypatch):
    coordinator, calls = _answer_provider(monkeypatch, {
        "status": "manual_required", "answer": "", "confidence": 0.9,
    })
    assert coordinator.resolve_field_answer(_field()) is None
    assert len(calls) == 2  # original manual decision + one changed-prompt rescue
    assert calls[1][1]["time_budget_seconds"] <= calls[0][1]["time_budget_seconds"]
