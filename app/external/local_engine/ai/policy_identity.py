"""Deterministic identity answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

import re

from .option_matching import (
    _fact,
    _match_any,
)
from .semantic_base import (
    _PROFILE_INTENTS,
    _contains_any,
    _text,
)
from .policy_support import UNHANDLED


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    profile_keys = {
        "PROFILE_FIRST_NAME": ("first_name",),
        "PROFILE_LAST_NAME": ("last_name",),
        "PROFILE_EMAIL": ("email",),
        "PROFILE_PHONE": ("phone",),
        "PROFILE_LINKEDIN_URL": ("linkedin_url",),
        "PROFILE_STREET_ADDRESS": ("street_address", "address"),
        "PROFILE_CITY": ("city",),
        "PROFILE_STATE": ("state", "province"),
        "PROFILE_POSTAL_CODE": ("postal_code", "zip_code"),
    }
    if intent == "PROFILE_FULL_NAME":
        full = str(_fact(facts, applicant, "full_name") or "").strip()
        if not full:
            first = str(_fact(facts, applicant, "first_name") or "").strip()
            last = str(_fact(facts, applicant, "last_name") or "").strip()
            full = " ".join(x for x in (first, last) if x)
        value = full
    elif intent in profile_keys:
        value = str(_fact(facts, applicant, *profile_keys[intent]) or "").strip()
        # A box headed "Current Location (City, Country)" is asking for both.
        # Answering it with the city alone leaves a required field looking
        # half-filled, and it is a single free-text control - there is nothing
        # else on the form that would carry the country.
        # The whole-address box asks for the postal code too.
        if intent == "PROFILE_STREET_ADDRESS" and value and re.search(
            # Zscaler (Greenhouse) refuses a "Home Address" without its
            # postal code (2026-10-28).
            r"(?i)postal|postcode|zip|plz|postleitzahl|full address|complete address"
            r"|home address|residential address|mailing address|permanent address", str(question or "")
        ):
            postal = str(_fact(facts, applicant, "postal_code", "zip_code") or "").strip()
            if postal and postal not in value:
                value = f"{value}, {postal}"
        if intent == "PROFILE_CITY" and value:
            wants_country = _contains_any(_text(question), (
                "city, country", "city and country", "city/country",
                "city, state", "location (city", "sehir, ulke",
                "stadt, land", "ville, pays", "ciudad, pais", "citta, paese",
            ))
            country = str(
                _fact(facts, applicant, "country_residence", "country") or ""
            ).strip()
            if wants_country and country and country.casefold() not in value.casefold():
                value = f"{value}, {country}"
    else:
        value = ""
    if intent in _PROFILE_INTENTS:
        if not value:
            return None
        if options:
            direct = _match_any(options, (value,))
            if direct:
                return {"status":"planned","intent":intent,"action":"select_option","value":direct,
                        "confidence":0.999,"grounding_keys":[profile_keys.get(intent,("full_name",))[0]],
                        "short_reason":"authoritative applicant profile fact"}
            return None
        return {"status":"planned","intent":intent,"action":"fill_text","value":value,
                "confidence":0.999,"grounding_keys":[profile_keys.get(intent,("full_name",))[0]],
                "short_reason":"authoritative applicant profile fact"}
    return UNHANDLED
