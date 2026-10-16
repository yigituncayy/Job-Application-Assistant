"""Prompts and decision-schema validation. Spec sections 9-10.

Prompts are short and stable so provider-side caching can work, with all
dynamic data appended last. Nothing here sends HTML, source, database contents,
a CV, or prior model reasoning.

The decision schema deliberately **omits observation_id**: the agent injects it
after parsing (spec section 7). Asking a model to echo a concurrency guard
wastes tokens and trusts the model with something it must not control.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .executor import ExecutionRefused
from .types import ActionType, PreventionKind, RootCause


FAST_SYSTEM_PROMPT = (
    "You are a recovery decision component for an automated job-application "
    "form filler. The deterministic engine is stuck; choose ONE safe next "
    "action.\n"
    "Rules:\n"
    "- Use only the ephemeral ids given to you (field_N, action_N, option_N). "
    "Never invent a CSS selector, XPath, URL or frame reference.\n"
    "- Never attempt CAPTCHA, MFA, or identity verification. Return "
    "manual_required instead.\n"
    "- Never target a control marked restricted.\n"
    "- Never claim the application was submitted.\n"
    "- Never invent personal facts about the applicant. If a required fact is "
    "missing, return manual_required.\n"
    "- Prefer selecting a listed option over typing free text.\n"
    "- Read validation_messages first: each names what blocks the page, and "
    "'[under: ...]' names the card or question it belongs to. Fix that cause: "
    "a card reported incomplete ('missing information, click Edit') -> click "
    "the Edit action whose 'in' matches that card; a length limit -> type a "
    "shorter value; an empty required field -> fill or select it from the "
    "known facts; an open editor -> complete it and press its Save.\n"
    "- manual_required is only for CAPTCHA/MFA/identity checks or a fact the "
    "known facts truly do not contain; a visible, fixable warning is not one.\n"
    "Think internally. Output ONLY a compact JSON object, no prose, no "
    "explanation of your reasoning."
)

PROFILE_SYSTEM_PROMPT = (
    "You map an application question onto a fact that is ALREADY KNOWN about "
    "the applicant.\n"
    "Rules:\n"
    "- You may only use facts supplied in known_facts. Never invent, infer or "
    "estimate a fact that is not listed.\n"
    "- You do not control the browser. You cannot click, fill or select.\n"
    "- You choose WHICH supplied fact answers the question. You never write "
    "the value: the system reads it from known_facts itself.\n"
    "Return ONLY this JSON shape:\n"
    '{"status":"matched"|"manual_required","canonical_question_key":"",'
    '"matched_fact_key":"","confidence":0.0,"short_reason":""}\n'
    "matched_fact_key must be one of the keys in known_facts. Use "
    "status=manual_required with empty strings when no supplied fact answers "
    "the question."
)

HEAVY_SYSTEM_PROMPT = (
    "You are an escalation reasoner for a stuck automated job-application "
    "form. A faster model already failed or produced no progress.\n"
    "Same rules apply: only supplied ephemeral ids, no invented selectors, no "
    "CAPTCHA/MFA handling, no invented personal facts, no submission claims.\n"
    "Output ONLY a compact JSON object."
)

VISION_SYSTEM_PROMPT = (
    "You are a visual recovery component. You receive a screenshot of a stuck "
    "job-application form plus its compact text observation.\n"
    "Rules:\n"
    "- Prefer acting on an ephemeral id (field_N, action_N, option_N) that you "
    "can see in the text observation.\n"
    "- Only use coordinates if no ephemeral id can express the action, and say "
    "so in short_reason.\n"
    "- Never target CAPTCHA, MFA, verification, login or final submit "
    "controls.\n"
    "- Never read or transcribe password or verification-code contents.\n"
    "- annotation_map gives each ephemeral id a box [x, y, width, height] in "
    "the image, so you can see exactly which element an id refers to. Secret "
    "fields are deliberately blurred.\n"
    "Output ONLY a compact JSON object."
)


#: Actions a BROWSER recovery model may emit. propose_answer_override is
#: deliberately absent: it is a semantic act with its own contract (section 2),
#: and mixing it in meant canonical_question_key had to live in a schema that
#: could not carry it.
BROWSER_ACTIONS: tuple[ActionType, ...] = (
    ActionType.CLICK,
    ActionType.FILL,
    ActionType.SELECT_OPTION,
    ActionType.PRESS_KEY,
    ActionType.SCROLL,
    ActionType.WAIT,
    ActionType.VISUAL_CLICK,
    ActionType.MANUAL_REQUIRED,
    ActionType.ESCALATE,
    ActionType.GIVE_UP,
)

#: Strict schema for providers supporting json_schema + strict. Every field is
#: required and additionalProperties is false, so sentinel empty values are
#: used rather than omission.
#:
#: The invariant that matters: every action in the enum must be fully
#: expressible by these properties. x/y exist for visual_click, reason for the
#: control actions, option_text alongside option_id. Previously the enum
#: allowed actions the schema could not carry, so a strict model could emit a
#: legal action name that converted to nothing.
DECISION_JSON_SCHEMA: dict[str, Any] = {
    "name": "browser_recovery_decision",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "action", "element_id", "option_id", "option_text", "value",
            "key", "direction", "milliseconds", "x", "y", "reason",
            "confidence", "short_reason", "expected_progress",
            "needs_vision", "needs_profile", "root_cause_hint",
            "prevention_hint",
        ],
        "properties": {
            "action": {
                "type": "string",
                "enum": [item.value for item in BROWSER_ACTIONS],
            },
            "element_id": {"type": "string"},
            "option_id": {"type": "string"},
            "option_text": {"type": "string"},
            "value": {"type": "string"},
            "key": {"type": "string"},
            "direction": {"type": "string"},
            "milliseconds": {"type": "integer"},
            "x": {"type": "number"},
            "y": {"type": "number"},
            "reason": {"type": "string"},
            "confidence": {"type": "number"},
            "short_reason": {"type": "string"},
            "expected_progress": {"type": "string"},
            "needs_vision": {"type": "boolean"},
            "needs_profile": {"type": "boolean"},
            "root_cause_hint": {"type": "string"},
            "prevention_hint": {"type": "string"},
        },
    },
}

#: Entirely separate semantic contract. A PROFILE response can never express a
#: browser action, so it can never reach ActionExecutor even by mistake.
PROFILE_JSON_SCHEMA: dict[str, Any] = {
    "name": "profile_semantic_decision",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "status", "canonical_question_key", "matched_fact_key",
            "confidence", "short_reason",
        ],
        "properties": {
            # "matched", not "answered": the model selects WHICH fact answers
            # the question. It never supplies the value. There is deliberately
            # no "answer" property, so the contract makes value substitution
            # structurally impossible rather than merely checked.
            "status": {
                "type": "string",
                "enum": ["matched", "manual_required"],
            },
            "canonical_question_key": {"type": "string"},
            "matched_fact_key": {"type": "string"},
            "confidence": {"type": "number"},
            "short_reason": {"type": "string"},
        },
    },
}


#: Which decision fields are meaningful for which action. Used to strip the
#: fixed-shape provider DTO down to a minimal action dict, because Stage 3
#: preflight makes parse_action reject irrelevant keys.
_ACTION_RELEVANT_FIELDS: dict[ActionType, tuple[str, ...]] = {
    ActionType.CLICK: ("element_id",),
    ActionType.FILL: ("element_id", "value"),
    ActionType.SELECT_OPTION: ("element_id", "option_id", "option_text"),
    ActionType.PRESS_KEY: ("element_id", "key"),
    ActionType.SCROLL: ("element_id", "direction", "milliseconds"),
    ActionType.WAIT: ("milliseconds",),
    ActionType.VISUAL_CLICK: ("x", "y"),
    ActionType.MANUAL_REQUIRED: ("reason",),
    ActionType.ESCALATE: ("reason",),
    ActionType.GIVE_UP: ("reason",),
}

MAX_SHORT_REASON = 160


_ROOT_CAUSE_VALUES = {item.value for item in RootCause}
_PREVENTION_VALUES = {item.value for item in PreventionKind}
#: Shorthands a model plausibly emits, mapped onto the real enum.
_PREVENTION_ALIASES = {
    "REPAIR_RULE": PreventionKind.REPAIR_MEMORY.value,
    "REPAIR": PreventionKind.REPAIR_MEMORY.value,
    "KNOWLEDGE": PreventionKind.KNOWLEDGE_RULE.value,
    "OVERRIDE": PreventionKind.ANSWER_OVERRIDE.value,
    "PATCH": PreventionKind.CODE_PATCH_CANDIDATE.value,
}


def sanitize_root_cause(raw: Any) -> str:
    """Hints stay hints. An unrecognised value becomes empty, never a new
    database category invented by a model."""
    value = str(raw or "").strip().upper()
    return value if value in _ROOT_CAUSE_VALUES else ""


def sanitize_prevention(raw: Any) -> str:
    value = str(raw or "").strip().upper()
    if value in _PREVENTION_VALUES:
        return value
    return _PREVENTION_ALIASES.get(value, "")


def canonical_fact_value(value: Any) -> str:
    """Deterministic string form of a sanitized fact value.

    Python owns this conversion so a boolean True becomes "Yes" and a number
    keeps its exact value, rather than a model paraphrasing either.
    """
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if value is None:
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    if isinstance(value, (int, str)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return ", ".join(canonical_fact_value(item) for item in value)
    return ""


@dataclass(slots=True)
class ProfileDecision:
    """Semantic-only output. Structurally incapable of a browser action.

    Note there is no model-supplied answer. ``resolved_answer`` is filled in by
    Python from the sanitized fact map after parsing.
    """

    status: str = "manual_required"
    canonical_question_key: str = ""
    matched_fact_key: str = ""
    resolved_answer: str = ""
    confidence: float = 0.0
    short_reason: str = ""
    model: str = ""

    @property
    def matched(self) -> bool:
        return self.status == "matched" and bool(self.resolved_answer)


def parse_profile_decision(
    raw: Any, *, known_facts: dict[str, Any] | None = None, model: str = ""
) -> ProfileDecision:
    """Validate a PROFILE response and resolve the value deterministically.

    ``known_facts`` MUST be the same sanitized map that was sent in the prompt.
    Validating against a wider map would let a model cite something it was
    never shown.
    """
    if not isinstance(raw, dict):
        raise ExecutionRefused("profile response was not a JSON object")

    forbidden = {"action", "element_id", "option_id", "x", "y", "key"}
    present = forbidden & set(raw)
    if present:
        raise ExecutionRefused(
            f"profile response contained browser fields: {sorted(present)}"
        )

    if "answer" in raw:
        # The old contract let a model supply the value, which meant it could
        # cite relocation=Yes and return "No". Rejected loudly rather than
        # ignored, so a stale prompt or model surfaces as a protocol error.
        raise ExecutionRefused(
            "profile response supplied an answer; the value is resolved from "
            "known_facts, never provided by the model"
        )

    status = str(raw.get("status") or "").strip().casefold()
    if status not in {"matched", "manual_required"}:
        raise ExecutionRefused(f"unknown profile status {status!r}")

    decision = ProfileDecision(
        status=status,
        canonical_question_key=str(raw.get("canonical_question_key") or "")[:80],
        matched_fact_key=str(raw.get("matched_fact_key") or "")[:80],
        confidence=coerce_confidence(raw.get("confidence")),
        short_reason=str(raw.get("short_reason") or "")[:MAX_SHORT_REASON],
        model=model,
    )

    if decision.status != "matched":
        return decision

    facts = dict(known_facts or {})
    if not decision.matched_fact_key:
        raise ExecutionRefused(
            "profile match did not name which supplied fact it used"
        )
    if decision.matched_fact_key not in facts:
        raise ExecutionRefused(
            f"profile match cites unknown fact {decision.matched_fact_key!r}"
        )

    # THE resolution point. The value comes from the sanitized fact map.
    decision.resolved_answer = canonical_fact_value(
        facts[decision.matched_fact_key]
    )
    if not decision.resolved_answer:
        return ProfileDecision(
            status="manual_required",
            canonical_question_key=decision.canonical_question_key,
            short_reason="matched fact has no usable value",
            model=model,
        )
    return decision


@dataclass(slots=True)
class ParsedDecision:
    """Validated model output, before observation_id is bound by the agent."""

    action_payload: dict[str, Any]
    confidence: float = 0.0
    short_reason: str = ""
    expected_progress: str = ""
    needs_vision: bool = False
    needs_profile: bool = False
    root_cause_hint: str = ""
    prevention_hint: str = ""
    model: str = ""
    role: str = ""


def strict_bool(raw: Any, field: str) -> bool:
    """Only a real JSON boolean is accepted.

    ``bool("false")`` is True in Python, so coercing a non-strict model's
    string would silently flip a routing decision. Refusing makes the format
    bug visible and lets bounded fallback handle it.
    """
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    raise ExecutionRefused(
        f"{field} must be a JSON boolean, got {type(raw).__name__} {raw!r}"
    )


def coerce_confidence(raw: Any) -> float:
    """One clear policy: finite and in [0,1], anything else is zero.

    Zero means "no confidence asserted", which the agent treats as low. A
    malformed confidence must never read as high.
    """
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(1.0, value))


def minimal_action_payload(decision: dict[str, Any]) -> dict[str, Any]:
    """Reduce a fixed-shape decision to the keys valid for its action.

    The provider DTO carries every field because strict JSON schema demands a
    fixed shape. parse_action rejects irrelevant keys, so the sentinel fields
    must be dropped here rather than passed through.
    """
    name = str(decision.get("action") or "").strip().casefold()
    try:
        action_type = ActionType(name)
    except ValueError:
        raise ExecutionRefused(f"unknown action type {name!r}") from None

    payload: dict[str, Any] = {"action": action_type.value}
    for key in _ACTION_RELEVANT_FIELDS.get(action_type, ()):
        if key not in decision:
            continue
        value = decision[key]
        # Presence and type, never truthiness. `value == 0` would strip a
        # legitimate x=0 coordinate, which is the same class of bug the
        # executor's required-field check was fixed for in Stage 2.1.
        if value is None:
            continue
        if isinstance(value, str) and not value:
            continue  # empty-string sentinel from the fixed-shape schema
        if isinstance(value, bool):
            continue  # no action field is boolean; never coerce one to 0/1
        payload[key] = value
    return payload


def parse_decision(
    raw: Any, *, model: str = "", role: str = ""
) -> ParsedDecision:
    """Validate untrusted model JSON into a ParsedDecision.

    Raises ExecutionRefused on anything malformed, so a bad response is handled
    on the same path as an unsafe one.
    """
    if not isinstance(raw, dict):
        raise ExecutionRefused("model response was not a JSON object")

    if "observation_id" in raw:
        # The model must not control the concurrency guard. Presence is a
        # protocol violation, not something to silently ignore.
        raise ExecutionRefused(
            "model response supplied observation_id, which it does not control"
        )

    payload = minimal_action_payload(raw)

    return ParsedDecision(
        action_payload=payload,
        confidence=coerce_confidence(raw.get("confidence")),
        short_reason=str(raw.get("short_reason") or "")[:MAX_SHORT_REASON],
        expected_progress=str(raw.get("expected_progress") or "")[:120],
        needs_vision=strict_bool(raw.get("needs_vision"), "needs_vision"),
        needs_profile=strict_bool(raw.get("needs_profile"), "needs_profile"),
        root_cause_hint=sanitize_root_cause(raw.get("root_cause_hint")),
        prevention_hint=sanitize_prevention(raw.get("prevention_hint")),
        model=model,
        role=role,
    )


# --------------------------------------------------------------------------
# Message building
# --------------------------------------------------------------------------


def build_recovery_messages(
    system_prompt: str,
    observation_payload: dict[str, Any],
    *,
    task: str,
    attempt_summary: list[str] | None = None,
    known_facts: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Stable system prompt first, dynamic data last."""
    import json

    user: dict[str, Any] = {"task": task, "observation": observation_payload}
    if attempt_summary:
        # A tiny summary of what was already tried, never a chat transcript
        # and never previous model reasoning.
        user["already_tried"] = list(attempt_summary)[-3:]
    if known_facts:
        user["known_facts"] = dict(known_facts)

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]


def build_vision_messages(
    observation_payload: dict[str, Any],
    image_b64: str,
    *,
    task: str,
    media_type: str = "image/jpeg",
    annotation_map: dict[str, list[int]] | None = None,
    clip: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    import json

    body: dict[str, Any] = {"task": task, "observation": observation_payload}
    if annotation_map:
        body["annotation_map"] = annotation_map
    if clip:
        body["image_region"] = clip
    text = json.dumps(body, ensure_ascii=False)
    return [
        {"role": "system", "content": VISION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{media_type};base64,{image_b64}"},
                },
            ],
        },
    ]
