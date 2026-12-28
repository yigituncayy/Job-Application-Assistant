"""Deterministic logistics answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from app import applicant as person

import re

from .option_matching import (
    _fact,
    no_option,
    yes_option,
)
from .semantic_base import (
    JOB_IN_NAMED_COUNTRY_RX,
    normalize_text,
)
from .policy_support import UNHANDLED


#: Offsets from UTC as (standard, summer).
_ZONES = {
    "cet": (1, 2), "cest": (1, 2), "central european": (1, 2), "berlin": (1, 2), "paris": (1, 2),
    "eet": (2, 3), "eastern european": (2, 3), "gmt": (0, 1), "utc": (0, 0), "bst": (0, 1),
    "uk": (0, 1), "london": (0, 1), "wet": (0, 1), "est": (-5, -4), "eastern time": (-5, -4),
    "cst": (-6, -5), "central time": (-6, -5), "pst": (-8, -7), "pacific": (-8, -7),
    "ist": (5.5, 5.5), "india": (5.5, 5.5), "gst": (4, 4), "dubai": (4, 4), "sgt": (8, 8),
    "aest": (10, 11), "msk": (3, 3),
}
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def _timezone_answer(question: str, options) -> dict | None:
    """Is the applicant within N hours of the named zone / willing to overlap?

    YGO: "Are you based in a time zone within three hours of Central European
    Time?" went out No; Istanbul is two hours ahead of CET (2026-11-12).
    """
    q = normalize_text(question)
    here = person.utc_offsets()
    # "Located within the UTC to UTC+8 time zones": a range (Jibble got No from Istanbul, 2026-12-28).
    span = re.search(r"(?i)\b(?:utc|gmt)\s*([+\u2212-]\s*\d{1,2})?\s*(?:to|and|through|until|[-\u2013])\s*(?:utc|gmt)\s*([+\u2212-]\s*\d{1,2})?", str(question or ""))
    if span and here:
        low, high = sorted(float((g or "0").replace("\u2212", "-").replace(" ", "")) for g in span.groups())
        yes = any(low <= h <= high for h in here)
        value = (yes_option(options) if yes else no_option(options)) if options else ("Yes" if yes else "No")
        return {"status": "planned", "intent": "TIMEZONE_OVERLAP", "action": "select_option" if options else "fill_text",
                "value": value, "confidence": 0.98, "grounding_keys": ["city"],
                "short_reason": "home time zone against the named range"} if value else None
    offsets = next((v for k, v in _ZONES.items() if re.search(rf"\b{re.escape(k)}\b", q)), None)
    m = re.search(r"\b(?:within|up to|max(?:imum)?|less than|no more than|\+/?-?)\s*(\d+|one|two|three|four|five|six)\s*(?:h|hrs?|hours?)\b", q)
    if offsets is not None and m and here:
        hours = float(_NUM_WORDS.get(m.group(1), m.group(1)))
        yes = min(abs(h - o) for h, o in zip(here, offsets)) <= hours
    elif re.search(r"\b(?:able|willing|comfortable|open|can you|could you)\b.{0,60}\b(?:work|overlap|available)\b", q):
        yes = True   # working the team's hours is a willingness, and the applicant is
    elif offsets is not None and here and re.search(r"\b(?:based|located|living|reside|currently in)\b", q):
        yes = any(abs(h - o) < 0.5 for h, o in zip(here, offsets))
    else:
        return None
    value = (yes_option(options) if yes else no_option(options)) if options else ("Yes" if yes else "No")
    if not value:
        return None
    return {"status": "planned", "intent": "TIMEZONE_OVERLAP",
            "action": "select_option" if options else "fill_text", "value": value,
            "confidence": 0.98, "grounding_keys": ["city"],
            "short_reason": "offset between the home time zone and the named one"}


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "TIMEZONE_OVERLAP":
        return _timezone_answer(question, options)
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
        # A REQUIRED lone opt-in box is the price of applying (Serco); the
        # user ticks it (2026-10-20). A Yes/No list keeps "No": it is answered.
        if required and str(kind or "").casefold() == "checkbox" and len(list(options or [])) <= 1:
            return {"status": "planned", "intent": intent, "action": "check", "value": "Yes",
                    "confidence": 0.99, "grounding_keys": ["marketing_opt_in"],
                    "short_reason": "required consent box; the application cannot go without it"}
        # A required "I acknowledge and agree to receiving ... communications"
        # is the same box drawn as a list: a statement to accept, not an offer.
        if required and re.match(r"(?i)\W*i (?:hereby )?(?:acknowledge|understand)\b", str(question or "")):
            consent = True
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["marketing_opt_in"], "short_reason": "marketing policy"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": "Yes" if bool(consent) else "No",
                "confidence": 0.94, "grounding_keys": ["marketing_opt_in"], "short_reason": "marketing policy; options not observable"}

    if intent == "JOB_IN_OTHER_COUNTRY":
        # "Are you applying for a role that is located in a different country
        # than your current residence?" -- the job's own location answers it.
        # Global Payments (Dublin) got "No" from the model for an applicant in
        # Istanbul (2026-11-25).
        from app.country_pay import country_of as _country_of

        where = str((job or {}).get("location") or "")
        named = _country_of(where) if where else ""
        if not named:
            return None
        abroad = named != person.home().key
        asked = JOB_IN_NAMED_COUNTRY_RX.match(str(question or ""))
        if asked:
            # The question names a country: is THIS job there?
            place = re.sub(r"(?i)\bu\.\s?s\.?(?:\s?a\.?)?", "United States", asked.group("place"))
            place = re.sub(r"(?i)\b(?:uk|u\.k\.?)(?!\w)", "United Kingdom", place)
            wanted = _country_of(place.strip(" ?.*"))
            # A state or city ("in California?") is not decided by its country.
            if not wanted or not re.search(rf"\b(?:{re.escape(wanted)}|usa?|america)\b", normalize_text(place)):
                return None
            abroad = wanted == named
        if options:
            choice = yes_option(options) if abroad else no_option(options)
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                    "confidence": 0.98, "grounding_keys": ["country_residence"],
                    "short_reason": "country of residence against the job's country"}
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": "Yes" if abroad else "No",
                "confidence": 0.96, "grounding_keys": ["country_residence"],
                "short_reason": "country of residence against the job's country"}

    if intent == "RESIDED_OUTSIDE":
        # "outside Canada" names the country; the applicant lives in Türkiye, so every
        # other country is one the applicant has lived outside of, for all the years asked.
        from app.country_pay import country_of as _country_of

        after = re.split(r"(?i)\boutside( of)?\b", str(question or ""), maxsplit=1)[-1]
        named = _country_of(after[:60])
        if not named or named == person.home().key or person.fact("lived_abroad"):
            return None
        if options:
            choice = yes_option(options)
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                    "confidence": 0.97, "grounding_keys": ["country_residence"],
                    "short_reason": "has lived in the home country throughout"}
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": f"Yes - I have lived in {person.home().name} throughout this period.",
                "confidence": 0.95, "grounding_keys": ["country_residence"],
                "short_reason": "has lived in the home country throughout"}

    if intent == "WILLING_TO_RELOCATE":
        value = _fact(facts, applicant, "willing_to_relocate")
        if value is not None and options:
            # A "Yes" THAT SAYS WHERE HE LIVES IS A FALSE ADDRESS. FortisBC
            # offered "Yes I live in the area" / "Yes I am willing to relocate";
            # the first Yes was picked for an applicant in Istanbul. Rows that
            # claim local residence are never their; the relocation row is.
            local_rx = re.compile(
                r"(?i)\b(live|living|reside|residing|based|located|local)\b.{0,25}\b(area|here|nearby|locally|city|region|commut)"
                r"|\balready\b.{0,20}\b(live|in the area|local)|\bi am local\b"
            )
            relocate_rx = re.compile(r"(?i)relocat|move|moving|willing")
            honest = [o for o in options if not local_rx.search(str(o))]
            choice = None
            if bool(value):
                choice = next((o for o in honest if relocate_rx.search(str(o)) and not re.match(r"(?i)\s*no\b", str(o))), None)
                choice = choice or yes_option(honest)
            else:
                choice = no_option(honest)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.98, "grounding_keys": ["willing_to_relocate"], "short_reason": "relocation preference"}
        if value is not None and not options:
            # "Which states are you willing to relocate to?" got a paragraph
            # about the career (CAE, 2026-12-26).
            where = re.match(r"(?:which|what) (?:\w+ ){0,2}?(states?|cit(?:y|ies)|locations?|countr(?:y|ies)|regions?|areas?)\b", normalize_text(question))
            if where and bool(value):
                place = {"s": "state", "c": "location", "l": "location", "r": "region", "a": "location"}[where.group(1)[0]]
                return {"status": "planned", "intent": intent, "action": "fill_text",
                        "value": f"Any {place}. I am open to relocating wherever the role is based.",
                        "confidence": 0.96, "grounding_keys": ["willing_to_relocate"],
                        "short_reason": "open to relocating to every site"}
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

    if intent == "CONTRACT_TYPE_PREFERENCE" and options:
        # A permanent employment contract; on a multi-select list B2B too,
        # since a Polish employer often offers both and either is acceptable.
        employment = [o for o in options if re.search(
            r"(?i)umowa o prac|employment contract|permanent|full[- ]?time|festanstellung|unbefristet|"
            r"arbeitsvertrag|\bcdi\b|indefinido|indeterminato|vast contract|pracovni smlouv|munkaszerz|"
            r"contract de munca|belirsiz", str(o))]
        if employment:
            return {"status": "planned", "intent": intent, "action": "select_option",
                    "value": employment[0], "confidence": 0.93, "grounding_keys": [],
                    "short_reason": "contract type preference: permanent employment"}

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
        # HOW MUCH, NOT WHETHER. Oracle's "Domestic Travel Frequency" offers
        # 25% / 50% / 75% / 100%; the model chose 100% for one and 25% for
        # the other. A willing applicant states a middle share: the second
        # step of the scale, never all their time on the road.
        shares = []
        for option in options or []:
            m = re.fullmatch(r"\s*(?:up to\s*)?(\d{1,3})\s*%?\s*(?:of (?:the )?time)?\s*", str(option), re.I)
            if m and 0 < int(m.group(1)) <= 100:
                shares.append((int(m.group(1)), option))
        if len(shares) >= 2 and _fact(facts, applicant, "willing_to_travel") is not False:
            shares.sort()
            pick = shares[1][1] if len(shares) >= 3 else shares[0][1]
            return {"status": "planned", "intent": intent, "action": "select_option", "value": pick,
                    "confidence": 0.95, "grounding_keys": ["willing_to_travel"],
                    "short_reason": "willing to travel; a moderate share of time"}
        # A DISTANCE IS A NUMBER. Constellation: "Distance willing to travel
        # (miles):" took "Yes" and answered "must be a valid number" until the
        # job stopped (2026-11-10). A willing applicant (who also relocates)
        # states a generous radius.
        if not options and re.search(r"(?i)\b(?:distance|how far|radius|miles?|km|kilomet\w*)\b", str(question or "")):
            if _fact(facts, applicant, "willing_to_travel") is not False:
                unit_km = bool(re.search(r"(?i)\b(?:km|kilomet\w*)\b", str(question or "")))
                return {"status": "planned", "intent": intent, "action": "fill_number",
                        "value": "150" if unit_km else "100", "confidence": 0.9,
                        "grounding_keys": ["willing_to_travel"],
                        "short_reason": "willing to travel; a distance is a number"}
        # "What percent are you willing to travel?" with no list got a paragraph
        # and no number (ProMach, 2026-12-25): the same middle share, said.
        if not options and re.search(r"(?i)\b(?:what|which|how (?:much|many))\b.{0,30}(?:\bpercent\w*|%)", str(question or "")):
            if _fact(facts, applicant, "willing_to_travel") is not False:
                return {"status": "planned", "intent": intent, "action": "fill_number", "value": "50",
                        "confidence": 0.95, "grounding_keys": ["willing_to_travel"],
                        "short_reason": "willing to travel; a percent is a number"}
        value = _fact(facts, applicant, "willing_to_travel")
        if value is None and options and yes_option(options) and no_option(options):
            value = True
        if value is not None and options:
            choice = yes_option(options) if bool(value) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.98, "grounding_keys": ["willing_to_travel"], "short_reason": "travel preference"}
    return UNHANDLED
