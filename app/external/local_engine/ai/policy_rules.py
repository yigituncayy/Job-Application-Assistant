"""Ordered policy dispatch. A matched policy may decline; later policies must not override it."""
from __future__ import annotations

import re
from typing import Any
from .option_matching import (
    _fact,
)
from .... import obs
from .intent_classification import asks_for_detail
from .policy_support import UNHANDLED
from ..utils import normalize_text
from .semantic_base import _norm_kind, is_bare_boolean
from .policy_identity import resolve as policy_identity
from .policy_demographics import resolve as policy_demographics
from .policy_availability import resolve as policy_availability
from .policy_background import resolve as policy_background
from .policy_compensation import resolve as policy_compensation
from .policy_preferences import resolve as policy_preferences
from .policy_employment import resolve as policy_employment
from .policy_additional import resolve as policy_additional
from .policy_location import resolve as policy_location
from .policy_authorization import resolve as policy_authorization
from .policy_logistics import resolve as policy_logistics

POLICY_HANDLERS = (
    policy_identity,
    policy_demographics,
    policy_availability,
    policy_background,
    policy_compensation,
    policy_preferences,
    policy_employment,
    policy_additional,
    policy_location,
    policy_authorization,
    policy_logistics,
)


def policy_action(
    intent: str,
    *,
    options: list[str] | None,
    facts: dict[str, Any] | None,
    applicant: dict[str, Any] | None,
    job: dict[str, Any] | None,
    required: bool = False,
    question: str = "",
    kind: str = "",
) -> dict[str, Any] | None:
    """High-confidence no-token action plan for stable application policies."""
    options = [str(x) for x in list(options or []) if str(x).strip()]
    facts = dict(facts or {})
    applicant = dict(applicant or {})
    job = dict(job or {})

    residence = str(_fact(facts, applicant, "country_residence", "country") or "").strip()
    citizenship = str(_fact(facts, applicant, "country_citizenship") or "").strip()

    for handler in POLICY_HANDLERS:
        result = handler(
            intent, options=options, facts=facts, applicant=applicant, job=job,
            required=required, question=question, kind=kind,
            residence=residence, citizenship=citizenship,
        )
        if result is not UNHANDLED:
            if _bare_boolean_into_explanation(result, options, question, kind):
                return None
            return _in_form_language(_status_tick_box(result, options, question, kind), options, question, kind)
    return None


def _status_tick_box(plan: Any, options: list[str], question: str, kind: str) -> Any:
    """A recorded denial on a lone tick box is the box left empty.

    Oracle draws "I am Hispanic or Latino." and "Disabled Veteran" as single
    boxes. "Not Hispanic or Latino" was typed at them, never committed, and
    five boxes cost ten seconds each on every pass until the job was dropped
    as a loop (Atlanta, UT Chattanooga, 2026-12-25).
    """
    if _norm_kind(kind) != "checkbox" or len(options or []) > 1 or not isinstance(plan, dict):
        return plan
    said = normalize_text(str(plan.get("value") or ""))
    denies = r"\b(?:not|no|non|never|none|don t)\b"
    if plan.get("intent") not in {"VOLUNTARY_DEMOGRAPHICS", "SENSITIVE_MANUAL"} or not said or is_bare_boolean(said) or not re.search(denies, said):
        return plan
    # "I am not a protected veteran" printed on the box itself is ticked.
    ticked = bool(re.search(denies, normalize_text(question)))
    return {**plan, "value": "Yes" if ticked else "No"}


def _in_form_language(plan: Any, options: list[str], question: str, kind: str) -> Any:
    """A German text box reads the engine's fixed phrases in German.

    "Frühestmöglicher Eintrittstermin" was answered "Immediately" and a
    German "Sonstige Informationen" box got an English paragraph. Only typed
    text is touched: an option list is matched in its own words already.
    """
    if not isinstance(plan, dict) or options or plan.get("action") != "fill_text":
        return plan
    if _norm_kind(kind) not in {"text", "textarea", ""}:
        return plan
    from .lexicon import germanize_canned, looks_german

    if not looks_german(question):
        return plan
    value = str(plan.get("value") or "")
    german = germanize_canned(value)
    return plan if german == value else {**plan, "value": german}


def _bare_boolean_into_explanation(
    plan: Any, options: list[str], question: str, kind: str,
) -> bool:
    """A free-text box that asked for an explanation cannot take "Yes".

    Every policy here answers the legal/record half of a question and writes
    it as a single token, which is exactly right for a radio pair. A text box
    that says "please provide a brief explanation" gets the same token and the
    applicant appears to have answered nothing - or, when the question is
    compound ("are you based in the Netherlands and authorized to work there?
    (If you require visa sponsorship ...)"), the opposite of the truth.
    Declining here is what the years policy already does for the same reason:
    the field model writes the position AND the explanation behind it.

    Only a bare yes/no is refused. A policy answer that is already a sentence,
    a date, a number or a chosen option is untouched.
    """
    if not isinstance(plan, dict) or options:
        return False
    if str(plan.get("action") or "").strip().casefold() != "fill_text":
        return False
    if _norm_kind(kind) not in {"", "text", "textarea"}:
        return False
    if not is_bare_boolean(plan.get("value")):
        return False
    if not asks_for_detail(question):
        return False
    obs.event(
        "answer.policy_declined_for_prose",
        intent=str(plan.get("intent") or ""),
        value=str(plan.get("value") or "")[:40],
        question=str(question or "")[:160],
        reason="explanation_box_needs_prose",
    )
    return True
