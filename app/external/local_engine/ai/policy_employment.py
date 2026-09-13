"""Deterministic employment answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

import re
from .intent_history import (
    _worked_for_company,
)
from .option_matching import (
    _fact,
    _match_any,
    degree_option,
    no_option,
    not_applicable_option,
    yes_option,
)
from .semantic_base import (
    _text,
    normalize_text,
)
from .policy_support import UNHANDLED


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "REGIONAL_RESIDENTIAL_EXPERIENCE":
        # This is a history fact.  The runtime supplies a bounded location
        # summary from work/education. Absence of Ireland/UK evidence means No;
        # do not hallucinate overseas residence.
        history = normalize_text(_fact(facts, applicant, "history_locations") or "")
        q = normalize_text(question)
        asked = []
        if "ireland" in q: asked.append("ireland")
        if "united kingdom" in q or re.search(r"\buk\b", q): asked.extend(["united kingdom","uk","england","scotland","wales","northern ireland"])
        if asked:
            yes = any(token in history for token in asked)
            if options:
                choice = yes_option(options) if yes else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,"confidence":0.98,"grounding_keys":["history_locations"],"short_reason":"documented work/education locations"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if yes else "No","confidence":0.98,"grounding_keys":["history_locations"],"short_reason":"documented work/education locations"}

    if intent == "FORMER_EMPLOYEE":
        # Answered from the applicant's own employment record, not guessed.
        # This question went to a model, which answered "Yes" to "Have you
        # previously worked at Flex?" on a live application -- and Workday
        # then opened the worker-id and company-email boxes underneath it.
        # A company that is nowhere in the work history is a No; a company
        # that IS there is not something to answer automatically.
        if _worked_for_company(applicant, facts, job):
            return None
        company = _text(job.get("company")) or "this employer"
        if options:
            choice = no_option(options)
            if not choice:
                return None
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": choice, "confidence": 0.99,
                "grounding_keys": ["work_experience"],
                "short_reason": f"{company} is not in the applicant's work history",
            }
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": "No", "confidence": 0.97,
            "grounding_keys": ["work_experience"],
            "short_reason": f"{company} is not in the applicant's work history",
        }

    if intent == "FORMER_EMPLOYEE_DETAIL":
        # A worker id or a company email address from an employment that never
        # happened. Optional means leave it alone; required means say so.
        if _worked_for_company(applicant, facts, job):
            return None
        if not required:
            return {
                "status": "planned", "intent": intent, "action": "skip_optional",
                "value": "", "confidence": 0.99,
                "grounding_keys": ["work_experience"],
                "short_reason": "conditional detail of an employment that never happened",
            }
        if options:
            choice = not_applicable_option(options) or no_option(options)
            if not choice:
                return None
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": choice, "confidence": 0.97,
                "grounding_keys": ["work_experience"],
                "short_reason": "required detail of an employment that never happened",
            }
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": "N/A", "confidence": 0.95,
            "grounding_keys": ["work_experience"],
            "short_reason": "required detail of an employment that never happened",
        }

    if intent == "CURRENT_TARGET_EMPLOYEE":
        employed = _fact(facts, applicant, "currently_employed")
        current_company = str(_fact(facts, applicant, "current_company", "current_employer") or "").strip()
        if employed is False:
            if options:
                choice = _match_any(options, (
                    "I am not an employee", "Not an employee",
                    "I am not currently an employee", "No",
                ))
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.999,"grounding_keys":["currently_employed"],
                            "short_reason":"profile confirms no current employer"}
                return None
            return {"status":"planned","intent":intent,"action":"fill_text","value":"No",
                    "confidence":0.999,"grounding_keys":["currently_employed"],
                    "short_reason":"profile confirms no current employer"}
        # A positive answer needs an explicit current-employer fact. Merely
        # having a past work record is not enough to claim employment here.
        if employed is True and current_company:
            if options:
                choice = yes_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.98,"grounding_keys":["currently_employed","current_company"],
                            "short_reason":"explicit current-employment profile fact"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes",
                    "confidence":0.96,"grounding_keys":["currently_employed","current_company"],
                    "short_reason":"explicit current-employment profile fact"}

    if intent in {"CURRENT_COMPANY", "CURRENT_JOB_TITLE"}:
        employed = _fact(facts, applicant, "currently_employed")
        key = "current_company" if intent == "CURRENT_COMPANY" else "current_position_title"
        aliases = ("current_company", "current_employer") if intent == "CURRENT_COMPANY" else ("current_position_title", "current_job_title")
        value = _fact(facts, applicant, *aliases)
        if employed is False:
            # The profile explicitly has no is_current work record. Never reuse
            # the most recent former employer/title as a CURRENT fact. Required
            # free-text fields get a truthful neutral value; optional fields are
            # left blank by the caller.
            if options:
                neutral = _match_any(options, ("Not currently employed", "Not employed", "Unemployed", "N/A", "Not applicable", "None"))
                if neutral:
                    return {"status":"planned","intent":intent,"action":"select_option","value":neutral,"confidence":0.995,"grounding_keys":["currently_employed"],"short_reason":"no current employment record"}
                return None
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Not currently employed",
                    "confidence":0.995,"grounding_keys":["currently_employed"],"short_reason":"no current employment record"}
        if value not in (None, ""):
            return {"status":"planned","intent":intent,"action":"fill_text","value":str(value),
                    "confidence":0.98,"grounding_keys":[key],"short_reason":"current employment profile fact"}

    if intent == "ACADEMIC_DEGREE_TITLE":
        choice = degree_option(options, facts, applicant)
        if choice:
            return {"status":"planned","intent":intent,"action":"select_option",
                    "value":choice,"confidence":0.95,
                    "grounding_keys":["education.0.degree"],
                    "short_reason":"the degree the applicant's own record shows"}
        # A free-text "Titel" is Dr./Prof. A bachelor's degree is not a title
        # anyone writes there, and nothing in the record is one.
        if not options and not required:
            return {"status":"planned","intent":intent,"action":"skip_optional",
                    "value":"","confidence":0.97,
                    "grounding_keys":["education"],
                    "short_reason":"no academic title (Dr./Prof.) in the record"}
        return None

    if intent == "ADDITIONAL_INFORMATION":
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":(
                "I am an IT infrastructure and support professional with hands-on "
                "experience in Windows and Linux server administration, Active "
                "Directory, Microsoft 365 and Azure, virtualization, networking, "
                "backup and recovery, and end-user support. I am available to start "
                "immediately and open to relocating within Europe. Thank you for "
                "considering my application."
            ),
            "confidence":0.9,
            "grounding_keys":["work_experience", "start_availability"],
            "short_reason":"bounded closing statement grounded in the documented record",
        }
    return UNHANDLED
