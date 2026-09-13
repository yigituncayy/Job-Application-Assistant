"""Recognize authoritative identity and contact fields."""
from __future__ import annotations

from ..utils import german_profile_name_kind

import re
from .intent_history import (
    refers_to_prior_employment,
)
from .option_matching import (
    _strip_required_decoration,
)
from .semantic_base import (
    normalize_text,
)


def _own_profile_intent(label: str, kind: str = "") -> str:
    """Classify authoritative identity/contact fields from their OWN label/type only.

    Surrounding section text is intentionally ignored.  This is the safety
    boundary that prevents a nearby question such as ``Visa Sponsorship`` from
    turning First Name / Email / Phone into a legal yes/no field.
    """
    german_name = german_profile_name_kind(label)
    if german_name:
        return "PROFILE_" + german_name.upper()
    own = _strip_required_decoration(normalize_text(label))
    k = str(kind or "").casefold()
    # An identity field the applicant can answer, or a detail only a returning
    # employee has? The second is not a profile fact at all.
    if refers_to_prior_employment(own):
        return ""
    if k == "email" or re.search(r"(^|\b)(e ?mail|email address|emailadresse)(\b|$)", own):
        return "PROFILE_EMAIL"
    if k == "tel" or re.search(
        r"(^|\b)(phone|phone number|telephone|mobile|gsm|cellulare|"
        r"numero di cellulare|numero di telefono)(\b|$)", own,
    ):
        return "PROFILE_PHONE"
    if "linkedin" in own and any(x in own for x in ("url", "profile", "link", "linkedin")):
        return "PROFILE_LINKEDIN_URL"
    if k == "url" and "linkedin" in own:
        return "PROFILE_LINKEDIN_URL"
    if re.search(r"(^|\b)(first name|given name|firstname|givenname|forename)(\b|$)", own):
        return "PROFILE_FIRST_NAME"
    if re.search(r"(^|\b)(last name|surname|family name|lastname|familyname)(\b|$)", own):
        return "PROFILE_LAST_NAME"
    if re.search(r"(^|\b)(full name|applicant name|candidate name)(\b|$)", own) or own in {"name", "your name"}:
        return "PROFILE_FULL_NAME"
    # "Cap residenza" is the Italian postal code, and it is written exactly
    # that way -- no "postal", no "zip". Without it the box went to the whole
    # AI cascade for a fact the profile already holds.
    if re.search(
        r"(^|\b)(postal code|postcode|post code|zip code|zip|codice postale|"
        r"cap(?: (?:di )?(?:residenza|domicilio))?)(\b|$)", own,
    ):
        return "PROFILE_POSTAL_CODE"
    if re.search(r"(^|\b)(city|town)(\b|$)", own):
        return "PROFILE_CITY"
    if re.search(r"(^|\b)(state|province|region)(\b|$)", own):
        return "PROFILE_STATE"
    if own == "address" or re.search(
        r"(^|\b)(street address|address line 1|street and number|"
        r"indirizzo di domicilio|indirizzo di residenza|indirizzo completo)(\b|$)",
        own,
    ):
        return "PROFILE_STREET_ADDRESS"
    return ""
