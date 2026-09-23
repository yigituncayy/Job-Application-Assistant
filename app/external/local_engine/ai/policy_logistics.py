"""Deterministic logistics answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from .option_matching import (
    _fact,
    no_option,
    yes_option,
)
from .semantic_base import (
    normalize_text,
)
from .policy_support import UNHANDLED


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "FUTURE_OPPORTUNITIES_CONSENT":
        consent = _fact(facts, applicant, "future_opportunities_consent", "talent_pool_consent")
        if consent is None:
            consent = True
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
            if not choice:
                # Graded rows ("1: Consent ... nationally and internationally",
                # "2: ... nationally", "3: Decline"): the widest consent row
                # when consenting, the refusal otherwise.
                refuse = ("decline", "do not", "don't", "no consent", "not consent", "ablehn",
                          "nicht einverstanden", "keine einwilligung", "refuse", "reddet")
                agree = ("consent", "agree", "einverstanden", "einwillig", "zustimm", "accept", "onay")
                rows = [str(x) for x in options]
                if bool(consent):
                    choice = next((row for row in rows
                                   if any(w in normalize_text(row) for w in agree)
                                   and not any(w in normalize_text(row) for w in refuse)), "")
                else:
                    choice = next((row for row in rows if any(w in normalize_text(row) for w in refuse)), "")
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["future_opportunities_consent"], "short_reason": "talent-pool retention policy"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": "Yes" if bool(consent) else "No",
                "confidence": 0.94, "grounding_keys": ["future_opportunities_consent"], "short_reason": "talent-pool policy; options not observable"}

    if intent == "MARKETING_CONSENT":
        consent = _fact(facts, applicant, "marketing_opt_in", "marketing_consent")
        if consent is None:
            consent = False
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["marketing_opt_in"], "short_reason": "marketing policy"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": "Yes" if bool(consent) else "No",
                "confidence": 0.94, "grounding_keys": ["marketing_opt_in"], "short_reason": "marketing policy; options not observable"}

    if intent == "WILLING_TO_RELOCATE":
        value = _fact(facts, applicant, "willing_to_relocate")
        if value is not None and options:
            choice = yes_option(options) if bool(value) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.98, "grounding_keys": ["willing_to_relocate"], "short_reason": "relocation preference"}
        if value is not None and not options:
            # Some forms ask it as a free-text box ("This position requires
            # relocation - are you willing to relocate to Vienna?"). The
            # preference is recorded; only the control shape differs.
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": "Yes" if bool(value) else "No", "confidence": 0.96,
                    "grounding_keys": ["willing_to_relocate"],
                    "short_reason": "relocation preference"}

    # One answer for every weekday box ("Sunday Availability" ... ), from the
    # shift facts: left to the model, seven boxes got seven different phrasings.
    if intent == "SHIFT_AVAILABILITY":
        shifts = _fact(facts, applicant, "shift_work")
        nights = _fact(facts, applicant, "night_shift")
        weekend = _fact(facts, applicant, "weekend_work")
        asked = normalize_text(str(question or ""))
        if "saturday" in asked or "sunday" in asked or "weekend" in asked:
            if weekend is False:
                return None
        if shifts is False:
            return None
        widest = ("anytime", "any time", "all day", "open", "flexible", "any shift", "full day")
        if options:
            choice = next((o for o in options if any(w in normalize_text(str(o)) for w in widest)), "")
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                    "confidence": 0.95, "grounding_keys": ["shift_work"],
                    "short_reason": "open shift availability profile fact"}
        value = "Available all day (any shift)" if nights is not False else "Available all day"
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": value,
                "confidence": 0.95, "grounding_keys": ["shift_work", "night_shift"],
                "short_reason": "open shift availability profile fact"}

    if intent == "WEEKEND_WORK":
        value = _fact(facts, applicant, "weekend_work")
        if value is not None:
            ok = bool(value) if not isinstance(value, str) else normalize_text(value) in {
                "yes", "true", "1", "evet"}
            if options:
                choice = yes_option(options) if ok else no_option(options)
                if choice:
                    return {"status": "planned", "intent": intent, "action": "select_option",
                            "value": choice, "confidence": 0.96,
                            "grounding_keys": ["weekend_work"],
                            "short_reason": "weekend availability profile fact"}
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": "Yes" if ok else "No", "confidence": 0.93,
                    "grounding_keys": ["weekend_work"],
                    "short_reason": "weekend availability profile fact"}

    if intent == "WILLING_TO_TRAVEL":
        value = _fact(facts, applicant, "willing_to_travel")
        if value is not None and options:
            choice = yes_option(options) if bool(value) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.98, "grounding_keys": ["willing_to_travel"], "short_reason": "travel preference"}
    return UNHANDLED
