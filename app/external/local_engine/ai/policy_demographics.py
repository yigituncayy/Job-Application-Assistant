"""Deterministic demographics answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from .option_matching import (
    _explicit_sensitive_answer,
    _fact,
    _leading_boolean_option,
    _match_any,
    _stated_spellings,
    ethnic_origin_option,
    neutral_demographic_option,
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
    if intent == "SENSITIVE_MANUAL":
        # The applicant's own recorded answer comes first. Still never inferred
        # -- but where he has stated it himself, writing "Decline" over it is
        # not privacy, it is a wrong answer he has to fix by hand.
        explicit = _explicit_sensitive_answer(question, facts, applicant, options)
        if explicit:
            stated, key = explicit
            if options:
                choice = _match_any(options, _stated_spellings(stated))
                if not choice:
                    # Some forms reduce the whole section to Yes / No / decline.
                    # The recorded answer opens with the word that answers it.
                    lead = normalize_text(stated).split(" ")[0] if stated else ""
                    if lead in {"yes", "no", "evet", "hayir"}:
                        choice = _leading_boolean_option(
                            options, wanted=lead in {"yes", "evet"}
                        )
                if not choice:
                    choice = ethnic_origin_option(stated, options)
                if choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": [key],
                        "short_reason": "sensitive attribute stated by the applicant",
                    }
            else:
                return {
                    "status": "planned", "intent": intent,
                    "action": "fill_text", "value": stated,
                    "confidence": 0.98, "grounding_keys": [key],
                    "short_reason": "sensitive attribute stated by the applicant",
                }
        # If the form itself offers an explicit non-disclosure choice, use that
        # instead of forcing the user to reveal or manually classify a sensitive
        # attribute. Never infer the underlying fact.
        neutral = neutral_demographic_option(options) if options else None
        if neutral:
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": neutral, "confidence": 0.995, "grounding_keys": [],
                "short_reason": "sensitive fact withheld using explicit non-disclosure option",
            }
        return {
            "status": "manual_required" if required else "planned",
            "intent": intent,
            "action": "manual_required" if required else "skip_optional",
            "value": "", "confidence": 1.0, "grounding_keys": [],
            "short_reason": "sensitive personal fact is never inferred",
        }

    if intent == "VOLUNTARY_DEMOGRAPHICS":
        # V108: the same rule as SENSITIVE_MANUAL above -- race, veteran status
        # and the rest are answered when the applicant recorded them, and left
        # alone when he did not.
        explicit = _explicit_sensitive_answer(question, facts, applicant, options)
        if explicit:
            stated, key = explicit
            if options:
                choice = _match_any(options, _stated_spellings(stated))
                if not choice:
                    # Some forms reduce the whole section to Yes / No / decline.
                    # The recorded answer opens with the word that answers it.
                    lead = normalize_text(stated).split(" ")[0] if stated else ""
                    if lead in {"yes", "no", "evet", "hayir"}:
                        choice = _leading_boolean_option(
                            options, wanted=lead in {"yes", "evet"}
                        )
                if not choice:
                    choice = ethnic_origin_option(stated, options)
                if choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": [key],
                        "short_reason": "demographic attribute stated by the applicant",
                    }
            else:
                return {
                    "status": "planned", "intent": intent,
                    "action": "fill_text", "value": stated,
                    "confidence": 0.98, "grounding_keys": [key],
                    "short_reason": "demographic attribute stated by the applicant",
                }
        # V71: the applicant explicitly supplied gender.  Use that fact only for
        # an actual Gender/Sex question; other demographic categories remain
        # non-inferred and preserve the old privacy-safe behavior.
        q = normalize_text(question)
        explicit_gender = str(_fact(facts, applicant, "gender", "sex") or "").strip()
        if explicit_gender and ("gender" in q or q in {"sex", "gender sex"}):
            aliases = (explicit_gender, "Male", "Man", "M", "Erkek") if normalize_text(explicit_gender) in {"male","man","m","erkek"} else (explicit_gender,)
            if options:
                choice = _match_any(options, aliases)
                if choice:
                    return {
                        "status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.999,"grounding_keys":["gender"],
                        "short_reason":"explicit applicant gender fact",
                    }
            elif explicit_gender:
                return {
                    "status":"planned","intent":intent,"action":"fill_text","value":explicit_gender,
                    "confidence":0.995,"grounding_keys":["gender"],
                    "short_reason":"explicit applicant gender fact",
                }
        if not required:
            return {
                "status": "planned", "intent": intent, "action": "skip_optional",
                "value": "", "confidence": 0.995, "grounding_keys": [],
                "short_reason": "optional demographic self-identification left unanswered",
            }
        neutral = neutral_demographic_option(options) if options else None
        if neutral:
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": neutral, "confidence": 0.995, "grounding_keys": [],
                "short_reason": "required demographic uses explicit non-disclosure option",
            }
        return {
            "status": "manual_required", "intent": intent, "action": "manual_required",
            "value": "", "confidence": 1.0, "grounding_keys": [],
            "short_reason": "required demographic has no neutral option; do not infer identity",
        }

    if intent == "APPLICATION_PRIVACY_CONSENT":
        consent = _fact(facts, applicant, "application_privacy_consent")
        if consent is None:
            consent = True
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":["application_privacy_consent"],
                        "short_reason":"application privacy/data-processing consent policy"}
        return {"status":"planned","intent":intent,"action":"check" if bool(consent) else "uncheck",
                "value":"Yes" if bool(consent) else "No","confidence":0.98,
                "grounding_keys":["application_privacy_consent"],
                "short_reason":"application privacy/data-processing consent policy"}

    if intent == "NO_CONCERNS":
        if options:
            choice = _match_any(options, ("No", "Hayır", "Nein", "Non", "Nee"))
            if not choice:
                choice = _leading_boolean_option(options, wanted=False)
            if not choice:
                return None
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": choice, "confidence": 0.97, "grounding_keys": [],
                "short_reason": "an applicant has no objection to the role's own terms",
            }
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": "No", "confidence": 0.95, "grounding_keys": [],
            "short_reason": "an applicant has no objection to the role's own terms",
        }
    return UNHANDLED
