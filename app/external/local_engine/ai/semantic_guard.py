"""Reject answers incompatible with a classified question."""
from __future__ import annotations

import re
from typing import Any
from .policy_rules import (
    policy_action,
)
from .semantic_base import (
    _BOOL_INTENTS,
    _COUNTRY_INTENTS,
    find_option,
    normalize_text,
)


def is_boolean_intent(intent: str) -> bool:
    """True when the intent can only be satisfied by a yes/no answer."""
    return str(intent or "") in _BOOL_INTENTS


_SEARCHABLE_LIST_INTENTS = {
    "SALARY_CURRENCY", "RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY",
    "PHONE_COUNTRY_CODE", "LANGUAGE_NAME",
}


def semantic_compatible(intent: str, answer: str, options: list[str] | None = None) -> bool:
    """Reject cross-domain answers before they ever reach a browser control."""
    value = str(answer or "").strip()
    if not value:
        return False
    norm = normalize_text(value)
    options = [str(x) for x in list(options or []) if str(x).strip()]

    if options:
        # A checkbox group answers with EVERY chosen option joined by "||";
        # that is the executor's own contract (_fill_checkbox_group splits
        # on it). Validating the joined string as one option always failed,
        # so the correct plan "Waterford, IRL||Dublin, IRL" was thrown away
        # and the field fell through to a model, which ticked one box. Each
        # part is checked separately.
        parts = [part.strip() for part in value.split("||") if part.strip()]
        # A LONG LIST SHOWS ITS FIRST ROWS ONLY. A currency code or a country
        # missing from 14 painted rows (Hibob's dollars, no EUR) is searched
        # for by the writer; only a closed domain answer may skip the check.
        searchable = (
            len(options) >= 10 and intent in _SEARCHABLE_LIST_INTENTS and len(parts) == 1
        )
        if not parts or (not searchable and any(find_option(part, options) is None for part in parts)):
            # A structured option action must cite currently visible options.
            # The caller may still type raw text for a true autocomplete when
            # no options were observable, but not when a concrete set exists.
            return False

    # V67 profile-domain firewall.  Even if a provider is accidentally invoked
    # for a protected identity field, legal/policy values cannot cross into it.
    if intent == "PROFILE_EMAIL":
        return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value))
    # A LANGUAGE ROW NAMES A LANGUAGE HE SPEAKS. Dell's 400-row list: a model
    # chose "Creoles and pidgins, English based" (2026-11-05). The row must
    # open with English, Turkish or German in some language's spelling.
    if intent == "LANGUAGE_NAME" and norm and not re.match(
            r"(english|engels|englisch|anglais|ingles|inglese|angielski|engelsk|englanti|anglicky|angol|"
            r"turkish|turks|turkisch|turc|turco|turecki|turkce|tyrkisk|turkki|turecky|torok|"
            r"german|duits|deutsch|allemand|tedesco|aleman|alemao|niemiecki|tysk|saksa|nemecky|nemet)\b", norm):
        return False
    if intent == "PROFILE_PHONE":
        return len(re.sub(r"\D+", "", value)) >= 9 and not bool(re.search(r"[A-Za-z]", value))
    if intent == "PROFILE_LINKEDIN_URL":
        return bool(re.match(r"^https?://", value, re.I)) and "linkedin" in norm
    if intent in {"PROFILE_FIRST_NAME", "PROFILE_LAST_NAME", "PROFILE_FULL_NAME"}:
        if norm in {"yes", "no", "true", "false", "evet", "hayir", "hayır", "turkey", "turkiye"}:
            return False
        return "@" not in value and "\n" not in value and len(value) <= 120
    if intent in {"PROFILE_STREET_ADDRESS", "PROFILE_CITY", "PROFILE_STATE", "PROFILE_POSTAL_CODE"}:
        if norm in {"yes", "no", "true", "false", "evet", "hayir", "hayır"}:
            return False

    if intent in _BOOL_INTENTS:
        # Country/city-looking values are categorically incompatible with a
        # legal yes/no question.  This catches "WORK_AUTHORIZATION -> Türkiye".
        country_like = {
            "turkiye", "turkey", "germany", "deutschland", "ireland", "netherlands",
            "belgium", "austria", "france", "spain", "italy", "poland", "portugal",
            "united states", "usa", "uk", "united kingdom",
        }
        if norm in country_like:
            return False

    # A place question whose own rows are Yes / No ("All Locations", Oracle)
    # is answered Yes or No; elsewhere a bare yes is never a place.
    yes_no_rows = {normalize_text(o) for o in options} >= {"yes", "no"} if options else False
    if intent in _COUNTRY_INTENTS and norm in {"yes", "no", "true", "false", "evet", "hayir", "hayır"} and not yes_no_rows:
        return False

    if intent in _COUNTRY_INTENTS:
        # Providers sometimes return UI instructions instead of an answer
        # ("Open the drop-down list...").  Such text can never be a country.
        instruction_tokens = (
            "open the drop down", "open the dropdown", "drop down list",
            "dropdown list", "click the", "choose from", "select the",
            "list for what", "please open",
        )
        # Per option: ten joined sites are one long answer, not an instruction.
        # Orbital's "Ubicaciones" plan (10 sites, 150 chars) was refused here
        # and the field model ticked one box.
        # A part that IS one of the live rows is never an instruction: Zoi's
        # sites carry their street address ("Figueres (Spain) (Carrer Sant
        # Joan Baptista, 2, ...)", 90+ chars) and the every-site plan died here.
        own_rows = {normalize_text(o) for o in options}
        for part in (value.split("||") if "||" in value else [value]):
            part = part.strip()
            if normalize_text(part) in own_rows:
                continue
            if len(part) > 80 or any(token in normalize_text(part) for token in instruction_tokens):
                return False

    if intent in {
        "WORK_HISTORY_EMPLOYER", "WORK_HISTORY_LOCATION", "WORK_HISTORY_SUPERVISOR", "WORK_HISTORY_TYPE",
        "EDUCATION_HISTORY_SCHOOL", "EDUCATION_HISTORY_DEGREE", "EDUCATION_HISTORY_MAJOR",
        "EDUCATION_HISTORY_DESCRIPTION", "EDUCATION_HISTORY_LOCATION",
    }:
        if re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", value) or norm in {"yes", "no", "true", "false"}:
            return False
    if intent in {
        "WORK_HISTORY_START_DATE", "WORK_HISTORY_END_DATE",
        "EDUCATION_HISTORY_START_DATE", "EDUCATION_HISTORY_END_DATE",
    }:
        return bool(
            re.search(r"\b(?:19|20)\d{2}\b", value)
            and not re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", value)
        )

    return True


def legal_truth_from_profile(
    question: str,
    *,
    profile: Any,
    job: Any,
    profile_data: dict[str, Any] | None = None,
    context: str = "",
) -> tuple[Any, bool | None]:
    """The claim a question makes and whether Yes would be honest.

    The last gate cannot ask the classifier what a sentence is -- that is the
    layer that mislabels it. It asks the sentence directly, through the same
    reader the policy uses.
    """
    from .legal_claim import legal_truth, read_legal_claim

    claim = read_legal_claim(question, context)
    if claim is None:
        return None, None
    raw = dict(profile_data or {})
    personal = {**dict(raw.get("personal") or {}), **dict(getattr(profile, "personal", {}) or {})}
    preferences = {**dict(raw.get("preferences") or {}), **dict(getattr(profile, "preferences", {}) or {})}
    facts = {**personal, **preferences, **dict(raw.get("facts") or {})}
    if normalize_text(str(personal.get("country_residence") or "")) in {"turkiye", "turkey"}:
        facts.setdefault("turkiye_work_authorized", True)
        facts.setdefault("eu_work_authorized", False)
        facts.setdefault("requires_visa_sponsorship", True)
    applicant = {"personal": personal, "preferences": preferences, "facts": dict(raw.get("facts") or {})}
    job_dict = {
        "title": str(getattr(job, "title", "") or ""),
        "company": str(getattr(job, "company", "") or ""),
        "location": str(getattr(job, "location", "") or ""),
        "description": str(getattr(job, "description", "") or "")[:3000],
        # Salary reads the posted band, which usually sits at the bottom.
        "advert": str(getattr(job, "description", "") or ""),
    }
    return claim, legal_truth(claim, facts=facts, applicant=applicant, job=job_dict)


def plan_from_profile_object(
    intent: str,
    *,
    options: list[str] | None,
    profile: Any,
    job: Any,
    required: bool = False,
    question: str = "",
    profile_data: dict[str, Any] | None = None,
    kind: str = "",
) -> dict[str, Any] | None:
    """FormEngine-side no-token planner using the complete canonical profile.

    V71 deliberately merges education/work/skills/facts as well as the legacy
    ``Profile`` object's personal/preferences views.  Basic CV-grounded questions
    therefore stay deterministic even when every AI provider is unavailable.
    """
    raw = dict(profile_data or {})
    personal = {**dict(raw.get("personal") or {}), **dict(getattr(profile, "personal", {}) or {})}
    preferences = {**dict(raw.get("preferences") or {}), **dict(getattr(profile, "preferences", {}) or {})}
    applicant = {
        "personal": personal,
        "preferences": preferences,
        "education": list(raw.get("education") or []),
        "work_experience": list(raw.get("work_experience") or []),
        "skills_years": dict(raw.get("skills_years") or {}),
        "facts": dict(raw.get("facts") or {}),
    }
    facts = {**personal, **preferences, **dict(raw.get("facts") or {})}
    facts["education"] = applicant["education"]
    facts["work_experience"] = applicant["work_experience"]
    facts["skills_years"] = applicant["skills_years"]
    # Project-level policy defaults. Explicit profile values always win.
    if normalize_text(str(personal.get("country_residence") or "")) in {"turkiye", "turkey"}:
        facts.setdefault("turkiye_work_authorized", True)
        facts.setdefault("eu_work_authorized", False)
        facts.setdefault("requires_visa_sponsorship", True)
    facts.setdefault("future_opportunities_consent", True)
    facts.setdefault("marketing_opt_in", False)
    job_dict = {
        "title": str(getattr(job, "title", "") or ""),
        "company": str(getattr(job, "company", "") or ""),
        "location": str(getattr(job, "location", "") or ""),
        "description": str(getattr(job, "description", "") or "")[:3000],
        # Salary reads the posted band, which usually sits at the bottom.
        "advert": str(getattr(job, "description", "") or ""),
        "pay_country": str(getattr(job, "pay_country", "") or ""),
        "search_location": str(getattr(job, "search_location", "") or ""),
        "pay_periods_offered": str(getattr(job, "pay_periods_offered", "") or ""),
    }
    return policy_action(
        intent, options=options, facts=facts, applicant=applicant, job=job_dict,
        required=required, question=question, kind=kind,
    )
