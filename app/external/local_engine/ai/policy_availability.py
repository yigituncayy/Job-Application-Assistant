"""Deterministic availability answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from .option_matching import (
    _availability_date,
    _fact,
)
from .semantic_base import (
    _norm_kind,
    normalize_text,
)
from .policy_support import UNHANDLED


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "SIGNATURE_DATE":
        # The day the applicant signs is today. Never a profile date, and never
        # a model's guess at one.
        from datetime import date as _today_date

        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": _today_date.today().isoformat(), "confidence": 0.99,
            "grounding_keys": [], "short_reason": "a signature is dated today",
        }

    if intent == "START_AVAILABILITY":
        # A DATE CONTROL CANNOT BE ANSWERED WITH A WORD.
        #
        # Ashby asks "When can you start a new role" through a date picker.
        # The profile's own answer is "Immediately", which is the right thing
        # to type into a text box and is discarded by a picker -- so a
        # required field failed twice and stopped the run. The same fact
        # expressed as a date is the applicant's notice period counted from
        # today: zero days for someone immediately available.
        if _norm_kind(kind) == "date":
            start = _availability_date(facts, applicant)
            if start:
                return {"status":"planned","intent":intent,"action":"fill_text",
                        "value":start,"confidence":0.96,
                        "grounding_keys":["start_availability","notice_period_days"],
                        "short_reason":"profile availability expressed as a date"}
        value = _fact(facts, applicant, "start_availability", "notice_period_text")
        # A LIST OF STARTS IS ANSWERED FROM THE LIST. Amadeus Fire offers
        # "sofort / In einem Monat / ..."; the profile's "Immediately" was sent
        # as text into that dropdown and failed three times on a required field.
        days = _fact(facts, applicant, "notice_period_days")
        immediate = normalize_text(str(value or "")) in {
            "immediately", "immediate", "now", "as soon as possible", "asap", "ab sofort", "sofort",
        } or str(days).strip() in {"0", "0.0"}
        if options and immediate:
            wanted = {
                "immediately", "immediate", "asap", "as soon as possible", "right away", "now",
                "sofort", "ab sofort", "umgehend", "per sofort", "zum nachstmoglichen zeitpunkt",
                "immediatement", "des que possible", "inmediatamente", "lo antes posible",
                "subito", "immediatamente", "direct", "per direct", "onmiddellijk",
                "hemen", "derhal", "en kisa surede",
            }
            choice = next((opt for opt in options if normalize_text(opt) in wanted), None)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.97,"grounding_keys":["start_availability"],
                        "short_reason":"profile start availability, from the offered list"}
        if value not in (None, ""):
            return {"status":"planned","intent":intent,"action":"fill_text","value":str(value),
                    "confidence":0.97,"grounding_keys":["start_availability"],
                    "short_reason":"profile start availability"}

    if intent == "START_DELAY_DAYS":
        days = _fact(facts, applicant, "notice_period_days")
        if days in (None, ""):
            availability = normalize_text(_fact(facts, applicant, "start_availability") or "")
            days = 0 if availability in {"immediately", "immediate", "now", "as soon as possible", "asap"} else None
        if days is not None:
            return {"status":"planned","intent":intent,"action":"fill_number","value":str(max(0, int(float(days)))),
                    "confidence":0.995,"grounding_keys":["notice_period_days", "start_availability"],
                    "short_reason":"profile notice period converted to start delay days"}

    if intent == "WEEKLY_AVAILABILITY_HOURS":
        return {"status":"planned","intent":intent,"action":"fill_number","value":"40",
                "confidence":0.98,"grounding_keys":["permanent_employment"],
                "short_reason":"full-time weekly availability policy"}
    return UNHANDLED
