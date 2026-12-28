"""Deterministic location answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from app import applicant as person
import re

from .option_matching import (
    no_option,
    yes_option,
    _country_aliases,
    _country_text_value,
    _fact,
    _is_job_location_preference,
    _match_any,
    _options_are_boolean,
    other_option,
)
from .semantic_base import (
    _contains_any,
    _norm_kind,
    normalize_text,
)
from .legal_claim import read_legal_claim
from .policy_support import UNHANDLED


def plural_location_value(question: str, options: list[str], kind: str) -> str | None:
    """Every offered site, when the location question takes several.

    Plural in the languages these forms use, not just English. The CONTROL
    already answers the plural question: a checkbox group or a multi-select is
    multi by construction, so the wording does not have to say so (the Swedish
    "Platser" picker offered two Goteborg sites and only one was ticked).
    Applying to more sites is strictly better than applying to fewer.
    """
    options = [str(x) for x in list(options or []) if str(x).strip()]
    if len(options) < 2:
        return None
    # ...and a single-choice control answers it the other way: Spotify's
    # (Lever) "any of the following office locations" is one <select>; both
    # sites were written to it, nothing committed, and the form stopped.
    if _norm_kind(kind) in {"select", "radio"}:
        return None
    plural = _norm_kind(kind) in {"checkbox_group", "multiselect"} or _contains_any(
        normalize_text(question), (
            "locations", "all that apply", "select all", "which locations",
            "ubicaciones", "localizacoes", "standorte", "sedi", "lokasyonlar",
            "lieux", "locaties", "todas las que", "seleccione todas",
        ),
    )
    if not plural:
        return None
    # "Remote only" beside the cities is their opposite (Lightning AI refused both ticked, 2026-12-28):
    # it is the answer when the offices are asked for people already near them.
    alone = [o for o in options if re.fullmatch(r"(?i)\s*(?:fully |100% )?remote only\W*|(?:none|neither)(?: of (?:the above|these))?\W*", o)]
    remote = next((o for o in alone if "remote" in o.casefold()), "")
    if remote and re.search(r"(?i)without (?:any )?relocat|only able to work remote|currently (?:live|reside|based)", str(question or "")):
        return remote
    return "||".join(o for o in options if o not in alone) or None


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "APPLYING_COUNTRY":
        # THE COUNTRY HE APPLIES TO IS THE JOB'S, not their own. Acronis' "What
        # country are you applying to?" got "Türkiye" for a Spain role
        # (2026-11-12).
        from app.country_pay import country_of
        country = str((job or {}).get("pay_country") or "") or country_of(str((job or {}).get("location") or ""))
        if not country:
            return None
        name = country.title()
        if options:
            from .option_matching import find_option as _find
            choice = _find(name, options)
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                    "confidence": 0.97, "grounding_keys": ["job.location"], "short_reason": "the role's country"}
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": name,
                "confidence": 0.97, "grounding_keys": ["job.location"], "short_reason": "the role's country"}
    if intent == "RESIDENCE_COUNTRY_DETAIL" and residence:
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": _country_text_value(residence), "confidence": 0.995,
            "grounding_keys": ["country_residence"],
            "short_reason": "conditional residence-country detail",
        }
    if intent == "CITIZENSHIP_COUNTRY_DETAIL" and citizenship:
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": _country_text_value(citizenship), "confidence": 0.995,
            "grounding_keys": ["country_citizenship"],
            "short_reason": "conditional citizenship-country detail",
        }

    # V102 PREFERRED WORK LOCATION.
    #
    # Observed failure (pradofamily): a "Locations *" CHECKBOX GROUP with
    # "Veurne, BE" / "Gent, BE". The model invented intent
    # JOB_LOCATION_PREFERENCE and answered with ONE value, so the group never
    # committed ("exact structured state did not commit: selected=[]") and the
    # whole application stopped for manual help.
    #
    # Applying to more sites is strictly better than applying to fewer, so a
    # PLURAL question takes every option. A singular question can hold only one
    # answer: prefer an option in the applicant's own city/country, otherwise
    # the first offered.
    # THE SHAPE-BASED FALLBACK ONLY SPEAKS WHEN NOBODY ELSE OWNS THE FIELD.
    # "Possedez-vous une autorisation de travail en France ?" names a country
    # and has options, so this branch answered the work-permit question with
    # "Oui" -- the applicant declaring themselves allowed to work in France.
    if intent == "JOB_LOCATION_PREFERENCE" or (
        options
        and intent in {"UNKNOWN", ""}
        and _is_job_location_preference(question)
        and read_legal_claim(question) is None
    ):
        if not options:
            # A list not yet read: the job's own country, which the writer then
            # finds in it ("Turin, Piedmont, Italy" -> "Italy").
            loc = job.get("location", "") if isinstance(job, dict) else getattr(job, "location", "")
            country = str(loc or "").split(",")[-1].split("(")[0].strip()
            if country and re.search(r"\b(?:based|country)\b", normalize_text(question)):
                return {
                    "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                    "action": "select_option", "value": country,
                    "confidence": 0.9, "grounding_keys": ["job.location", "willing_to_relocate"],
                    "short_reason": "where he plans to be based: the job's country (relocating)",
                }
            return None
        # "All Locations: Yes / No" (Oracle work preferences) asks whether any
        # site will do; listing both rows ticked "No".
        if len(options) == 2 and yes_option(options) and no_option(options):
            return {
                "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                "action": "select_option", "value": yes_option(options),
                "confidence": 0.95, "grounding_keys": ["willing_to_relocate"],
                "short_reason": "open to every location of the role",
            }
        # THE JOB'S OWN CITY FIRST. Randstad (traffit) offers Hungary's 20
        # counties plus ".Budapest" and "Willing to relocate in Hungary" for
        # a Budapest role; the old rule took one county (Szabolcs) and could
        # have ticked all twenty. The site of this job, and a willingness to
        # move, is what the applicant prefers.
        # A PLURAL QUESTION TAKES EVERY SITE (user, 2026-10-15): Revolut's
        # "Preferred work locations" multi-select got only "Madrid".
        every_site = plural_location_value(question, options, kind)
        if every_site:
            return {
                "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                "action": "select_option", "value": every_site,
                "confidence": 0.99, "grounding_keys": ["preferences.locations"],
                "short_reason": "plural location question; accept every offered site",
            }
        job_location = job.get("location", "") if isinstance(job, dict) else getattr(job, "location", "")
        # Cut "(Hybrid)" BEFORE normalizing: that drops the bracket, and
        # "rennes hybrid" matched no row of the job's own cities (2026-12-26).
        job_location = re.sub(r"\s*\([^)]*\)\s*$", "", str(job_location or ""))
        job_city = normalize_text(job_location.split(",")[0]).strip()
        if job_city and len(options) > 6:
            at_job = [o for o in options if job_city and job_city in normalize_text(o)]
            if at_job:
                movers = [
                    o for o in options
                    if re.search(r"relocat|k(?:o|ö)lt(?:o|ö)z|umzug|willing to move|open to work abroad", normalize_text(o))
                ]
                # Moving within the country before working abroad.
                movers.sort(key=lambda o: 0 if re.search(r"relocat|k(?:o|ö)lt(?:o|ö)z", normalize_text(o)) else 1)
                plural = plural_location_value(question, options, kind)
                picked = at_job[:1] + ([m for m in movers if m not in at_job][:1] if plural else [])
                return {
                    "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                    "action": "select_option", "value": "||".join(picked),
                    "confidence": 0.98, "grounding_keys": ["job.location"],
                    "short_reason": "the job's own site (and relocation) from a long site list",
                }
        every_site = plural_location_value(question, options, kind)
        if every_site:
            return {
                "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                "action": "select_option", "value": every_site,
                "confidence": 0.99, "grounding_keys": ["preferences.locations"],
                "short_reason": "plural location question; accept every offered site",
            }
        # A placeholder row is not a place (Google Careers: "Location option
        # unspecified." first, above Eemshaven and Groningen).
        real = [o for o in options if not re.search(
            r"unspecified|not specified|^\W*(select|choose|please|none|--)", normalize_text(o))] or list(options)
        # The job's own site, on a short list too.
        if job_city:
            at_job = [o for o in real if job_city in normalize_text(o)]
            if at_job:
                return {
                    "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                    "action": "select_option", "value": at_job[0],
                    "confidence": 0.98, "grounding_keys": ["job.location"],
                    "short_reason": "single-choice location; the job's own site",
                }
        # ...then the job's own COUNTRY: "Turin, Piedmont, Italy" answers
        # "In which country do you plan to be based?" with "🇮🇹 Italy".
        job_country = normalize_text(str(job_location or "").split(",")[-1]).split("(")[0].strip()
        if job_country:
            in_country = [o for o in real if re.search(rf"\b{re.escape(job_country)}\b", normalize_text(o))]
            if in_country:
                return {
                    "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                    "action": "select_option", "value": in_country[0],
                    "confidence": 0.97, "grounding_keys": ["job.location", "willing_to_relocate"],
                    "short_reason": "single-choice location; the job's own country (relocating)",
                }
        options = real
        city = normalize_text(str(_fact(facts, applicant, "city") or ""))
        home = normalize_text(residence or "")
        best = ""
        for candidate in options:
            normalized = normalize_text(candidate)
            if city and city in normalized:
                best = candidate
                break
            if home and home in normalized and not best:
                best = candidate
        choice = best or options[0]
        return {
            "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
            "action": "select_option", "value": choice,
            "confidence": 0.97, "grounding_keys": ["personal.city"],
            "short_reason": "single-choice location; nearest to the applicant",
        }

    if intent == "SALUTATION":
        from ..utils import canonical_salutation

        wanted = str(_fact(facts, applicant, "honorific", "title", "salutation") or "").strip()
        if not wanted:
            return None
        target = canonical_salutation(wanted)
        if options:
            for option in options:
                if target and canonical_salutation(option) == target:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": option,
                        "confidence": 0.99, "grounding_keys": ["personal.honorific"],
                        "short_reason": "documented form of address",
                    }
            return None
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": wanted, "confidence": 0.97,
            "grounding_keys": ["personal.honorific"],
            "short_reason": "documented form of address",
        }

    if intent in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY"}:
        value = residence if intent == "RESIDENCE_COUNTRY" else citizenship
        if not value:
            return None
        # A YES/NO CONTROL IS NOT A COUNTRY QUESTION, WHATEVER ITS LABEL SAYS.
        #
        # Workday's Application Questions opens with "Do you currently have the
        # right/entitlement to work in the COUNTRY where the job is located?"
        # -- three options, Select One / Yes / No. The word country carried the
        # classification, the engine tried to select "Türkiye" among them, and
        # a required question that has a one-word answer stopped the run.
        #
        # Same doctrine as the phone widget whose "Phone Number" offers
        # Mobile / Telephone / VoIP: the shape rules the label out. Declining
        # here sends the question to the classifier and the model, which is
        # where a yes/no question belongs.
        if options and _options_are_boolean(options):
            return None
        if options:
            # A "Country" control whose options are DIAL CODES is the left half
            # of a phone widget, not a residence question. Writing a country
            # name there fails, and the "Other" fallback below then puts the
            # literal word "Other" on the form. Observed on Greenhouse: the
            # 120-option Country picker took "Türkiye", failed, and the run
            # stopped. Answer it with the applicant's dial code instead.
            try:
                from ..utils import dial_code_of, looks_like_dial_option_list

                if looks_like_dial_option_list(options):
                    wanted = str(
                        _fact(facts, applicant, "phone_country_code") or ""
                    ).strip()
                    digits = "".join(ch for ch in wanted if ch.isdigit())
                    if digits:
                        for option in options:
                            code = str(dial_code_of(option) or "")
                            if "".join(c for c in code if c.isdigit()) == digits:
                                return {
                                    "status": "planned", "intent": intent,
                                    "action": "select_option", "value": option,
                                    "confidence": 0.99,
                                    "grounding_keys": ["personal.phone_country_code"],
                                    "short_reason": (
                                        "dial-code picker; answer with the "
                                        "applicant's phone country code"
                                    ),
                                }
                    return None
            except Exception:  # noqa: BLE001 - fall through to country matching
                pass
            direct = _match_any(options, _country_aliases(value, demonyms=intent != "RESIDENCE_COUNTRY"))
            if direct:
                return {
                    "status": "planned", "intent": intent, "action": "select_option",
                    "value": direct, "confidence": 0.995,
                    "grounding_keys": ["country_residence" if intent == "RESIDENCE_COUNTRY" else "country_citizenship"],
                    "short_reason": "profile country is a visible option",
                }
            # A LIST OF DEMONYMS ("Afghan, Albanian, Algerian ...", Ericsson)
            # names nationalities, not countries; its first 100 rows stop
            # before T and "Turkey" matched nothing twice. Its row is Turkish.
            if intent != "RESIDENCE_COUNTRY":
                from ..utils import is_home_demonym

                named = next((str(o) for o in options if is_home_demonym(str(o))), "")
                if named and person.home().named_in(value):
                    return {
                        "status": "planned", "intent": intent, "action": "select_option",
                        "value": named, "confidence": 0.99, "grounding_keys": ["country_citizenship"],
                        "short_reason": "nationality row for the applicant's country",
                    }
            if intent != "RESIDENCE_COUNTRY" and len(options) >= 20:
                heads = [str(o).strip().split(" ")[0] for o in options if str(o).strip()]
                demonyms = sum(1 for h in heads if re.search(r"(?:an|ese|ish|ian|ic|i|ch)$", h, re.I))
                if demonyms >= 0.6 * len(heads) and person.country(str(value)).demonym:
                    return {
                        "status": "planned", "intent": intent, "action": "select_option",
                        "value": person.country(str(value)).demonym, "confidence": 0.97,
                        "grounding_keys": ["country_citizenship"],
                        "short_reason": "nationality list of demonyms",
                    }
            fallback = other_option(options)
            if fallback:
                return {
                    "status": "planned", "intent": intent, "action": "select_option",
                    "value": fallback, "confidence": 0.995,
                    "grounding_keys": ["country_residence" if intent == "RESIDENCE_COUNTRY" else "country_citizenship"],
                    "expected_followup": "country_detail",
                    "short_reason": "profile country absent; choose visible Other and fill follow-up",
                }
            return None
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            # "In which CITY and country do you currently live?" got "Turkey"
            # alone (medmix, 2026-12-12).
            "value": (f"{_fact(facts, applicant, 'city')}, " if intent == "RESIDENCE_COUNTRY" and _fact(facts, applicant, "city") and re.search(
                r"(?i)\b(?:city|town|stadt|ville|ciudad|città|plaats)\b", str(question or "")) else "")
                + _country_text_value(value), "confidence": 0.96,
            "grounding_keys": ["country_residence" if intent == "RESIDENCE_COUNTRY" else "country_citizenship"],
            "short_reason": "profile country text",
        }

    if intent == "PREFERRED_LOCATION" and not options and not required:
        # "Location request 2" / "3": the advert's own location already went
        # into the first box; the same words again are noise, not a wish.
        import re as _re

        ordinal = _re.search(r"(?:^|\s)(\d+)\.?\s*$|^\s*(\d+)\.", str(question or ""))
        if ordinal and int(ordinal.group(1) or ordinal.group(2)) >= 2:
            return {"status": "planned", "intent": intent, "action": "skip_optional", "value": "",
                    "confidence": 0.9, "grounding_keys": ["job.location"],
                    "short_reason": "later optional location wish; the first carries the role's location"}

    if intent in {"LOCATION", "CURRENT_LOCATION", "PREFERRED_LOCATION"}:
        city = str(_fact(facts, applicant, "city") or "").strip()
        # "Porto, Portugal (Hybrid)": the bracket is LinkedIn's work mode, not a place.
        role_location = re.sub(r"\s*\((?:hybrid|remote|on-?site)\)\s*$", "", str(job.get("location") or ""), flags=re.I).strip()
        preferred = role_location if intent == "PREFERRED_LOCATION" and role_location else city
        value = preferred or city
        if not value:
            return None
        if options:
            # Where the applicant lives is never the role's place: KBR's "current location"
            # list got "South Australia" from the advert.
            candidates = [value, city] + ([role_location] if intent != "CURRENT_LOCATION" else [])
            # A country list answers with the role's country ("Lisbon, Portugal" -> "Portugal").
            if intent == "PREFERRED_LOCATION" and role_location and "," in role_location:
                candidates.insert(1, role_location.split(",")[-1].strip())
            if city:
                candidates.extend(f"{city}, {name}" for name in dict.fromkeys((person.home().english, person.home().name)) if name)
            direct = _match_any(options, tuple(x for x in candidates if x))
            if direct:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": direct,
                        "confidence": 0.97, "grounding_keys": ["city" if intent != "PREFERRED_LOCATION" else "job.location"],
                        "short_reason": "profile/job location"}
            # A SEARCH BOX'S ONE OR TWO ROWS ARE ITS HINT, NOT THE LIST.
            # Ashby's "Location" read one row before anything was typed; with
            # no match the policy stood down and a quota-less model left the
            # required field to a human. Typing the city searches the list.
            # WHERE HE LIVES, ON A LIST OF THE EMPLOYER'S REGIONS. KBR asked
            # "What is your current location?" with the Australian states only.
            # An overseas/other row is the truth; a list of nothing but home
            # regions is a residence requirement and the job ends at once.
            if intent != "PREFERRED_LOCATION":
                import re as _re
                abroad = next((o for o in options if _re.search(
                    r"(?i)overseas|outside (?:of )?(?:australia|the us|the uk|canada|the country)|international|abroad|"
                    r"other (?:country|location)|not (?:in|listed)|elsewhere|^\s*other\s*$", str(o))), None)
                if abroad:
                    return {"status": "planned", "intent": intent, "action": "select_option", "value": abroad,
                            "confidence": 0.95, "grounding_keys": ["city"], "short_reason": "lives abroad"}
                regions = [o for o in options if _re.fullmatch(
                    r"(?i)\s*(?:new south wales|nsw|victoria|vic|queensland|qld|western australia|wa|south australia|sa|"
                    r"tasmania|tas|northern territory|nt|australian capital territory|act|alabama|alaska|arizona|"
                    r"california|texas|new york|florida|ontario|quebec|british columbia|alberta|england|scotland|wales|"
                    r"northern ireland)\s*", str(o))]
                if len(regions) >= 3 and len(regions) >= len([o for o in options if str(o).strip()]) - 1:
                    from ..exceptions import LocationBlocked
                    raise LocationBlocked(
                        f"Konum listesi yalnız işverenin bölgelerini sunuyor: {str(question)[:60]}",
                        phrase="residence list", kind="explicit",
                    )
            if len(options) <= 2:
                return {"status": "planned", "intent": intent, "action": "fill_text", "value": value,
                        "confidence": 0.93, "grounding_keys": ["city" if intent != "PREFERRED_LOCATION" else "job.location"],
                        "short_reason": "location search box"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": value,
                "confidence": 0.94, "grounding_keys": ["city" if intent != "PREFERRED_LOCATION" else "job.location"],
                "short_reason": "location autocomplete"}

    if intent == "PHONE_COUNTRY_CODE":
        code = str(_fact(facts, applicant, "phone_country_code") or person.dial_code()).strip()
        if options:
            match = _match_any(options, (code, person.dial_row(), f"{person.phone_country().name} {person.dial_code()}", *person.phone_country().spellings[:3], person.dial()))
            if match:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": match,
                        "confidence": 0.995, "grounding_keys": ["phone_country_code"], "short_reason": "phone dial code"}
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": code,
                "confidence": 0.92, "grounding_keys": ["phone_country_code"], "short_reason": "phone dial code"}
    return UNHANDLED
