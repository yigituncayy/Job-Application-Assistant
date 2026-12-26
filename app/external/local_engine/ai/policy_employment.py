"""Deterministic employment answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from app import applicant as person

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
    if intent == "OTHER_PARTY_CONTACT":
        # "LIST THREE REFERENCES (name, email, phone)" in one writing box: no name
        # is on record and none is invented, but the stop left the rest of the
        # form empty (JazzHR, 2026-12-25). The usual true sentence answers it.
        if required and kind == "textarea" and re.search(r"\breferences\b|\bwe may contact\b", normalize_text(question)):
            return {
                "status": "planned", "intent": intent, "action": "fill_text",
                "value": "References available on request.", "confidence": 0.97, "grounding_keys": [],
                "short_reason": "no referee on record; none invented",
            }
        # An employer's / referee's phone, email or site is not in the record;
        # the applicant's own details are never a stand-in. Optional -> blank,
        # required -> a human.
        return {
            "status": "planned", "intent": intent,
            "action": "manual_required" if required else "skip_optional",
            "value": "", "confidence": 0.99, "grounding_keys": [],
            "short_reason": "another party's contact detail; not the applicant's",
        }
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
        if options and not no_option(options) and _names_only(options):
            # THE OPTIONS ARE THE COMPANIES. Greenhouse/OpenTable asks "Have
            # you worked for one of our sister brand companies?" as a tick
            # list of Agoda / Booking Holdings / KAYAK ... with no "No". It
            # went to a model and an 8B route ticked Booking Holdings -- an
            # employment that never happened. A company is a record: tick one
            # only from the history (left to a human), otherwise tick none.
            return _former_employer_list(
                intent, options, facts=facts, applicant=applicant,
                required=required,
            )
        if _worked_for_company(applicant, facts, job):
            return None
        company = _text(job.get("company")) or "this employer"
        if options:
            choice = no_option(options)
            # "I have not worked for Qualtrics or Press Ganey Forsta in the
            # past" is the No of a capacity list (2026-11-22).
            if not choice:
                choice = next((o for o in options if re.search(
                    r"^\W*(?:i\s+)?(?:have\s+|has\s+)?(?:not|never)\b.{0,20}\b(?:worked|been employed|employed)\b"
                    r"|^\W*none of the above\b|^\W*not applicable\b", normalize_text(o))), None)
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

    if intent == "FORMER_EMPLOYEE_DETAIL" and re.search(r"\bcountr", normalize_text(question)) \
            and re.search(r"\b(?:dates?|lived|resid\w*)\b", normalize_text(question)) and not options:
        # "Have you lived outside Canada ... If yes, details of countr(y)ies and
        # dates" got N/A under a Yes (Thales, 2026-12-18).
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": str(person.fact("residence_history") or f"{person.home().name} ({person.city()}) - up to the present"), "confidence": 0.97,
                "grounding_keys": ["citizenship"], "short_reason": "country of residence from the record"}

    if intent == "FORMER_EMPLOYEE_DETAIL":
        # A worker id or a company email address from an employment that never
        # happened. Optional means leave it alone; required means say so.
        if _worked_for_company(applicant, facts, job):
            return None
        if re.search(r"\b(?:relatives?|family members?)\b", normalize_text(question)) and \
                str(_fact(facts, applicant, "related_to_employee")).strip().casefold() not in {"no", "false"}:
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

    # THE ROLES HE IS APPLYING FOR. Randstad's "Preferred position" is a
    # 347-title catalogue; the model ticked Cloud Engineer / DevOps /
    # Application Support for an IT System Administrator advert. Rank the
    # titles by the words they share with this advert's title and the
    # applicant's own roles; up to three, the advert's own first.
    # A text box for it takes this advert's title: a model named the former
    # job instead ("I am applying for the System & Network Assistant
    # Specialist role", H-FARM, 2026-12-12).
    if intent == "PREFERRED_POSITION" and not options and str(kind or "") == "text":
        advert = str((job.get("title", "") if isinstance(job, dict) else getattr(job, "title", "")) or "").strip()
        if advert:
            return {"status": "planned", "intent": intent, "action": "fill_text", "value": advert,
                    "confidence": 0.95, "grounding_keys": ["job.title"], "short_reason": "the role applied for"}
    if intent == "PREFERRED_POSITION" and options:
        import re as _re

        def words(text: str) -> set[str]:
            return {w for w in _re.findall(r"[a-z]{3,}", normalize_text(text))
                    if w not in {"and", "the", "for", "with", "senior", "junior", "medior", "specialist", "assistant"}}

        job_title = job.get("title", "") if isinstance(job, dict) else getattr(job, "title", "")
        own_titles = " ".join(str(w.get("job_title") or w.get("title") or "")
                              for w in list((applicant or {}).get("work_experience") or []) if isinstance(w, dict))
        target, mine = words(job_title), words(own_titles)
        ranked = []
        for option in options:
            ow = words(option)
            score = 3 * len(ow & target) + len(ow & mine)
            if score:
                ranked.append((score, option))
        ranked.sort(key=lambda item: -item[0])
        picked = [option for _score, option in ranked[:3]]
        if picked:
            many = str(kind or "").casefold() in {"checkbox_group", "multiselect"} or bool(
                _re.search(r"several|multiple|t(?:o|ö)bbet|all that apply", normalize_text(question)))
            value = "||".join(picked) if many else picked[0]
            return {"status": "planned", "intent": intent, "action": "select_option", "value": value,
                    "confidence": 0.9, "grounding_keys": ["job.title", "work_experience"],
                    "short_reason": "positions closest to this advert and own roles"}
        return None

    if intent in {"CURRENT_COMPANY", "CURRENT_JOB_TITLE"}:
        employed = _fact(facts, applicant, "currently_employed")
        key = "current_company" if intent == "CURRENT_COMPANY" else "current_position_title"
        aliases = ("current_company", "current_employer") if intent == "CURRENT_COMPANY" else ("current_position_title", "current_job_title")
        value = _fact(facts, applicant, *aliases)
        # "LAST or Current Employer" has an answer for somebody between jobs: the
        # last one (atsOnDemand got "Not currently employed", 2026-12-25).
        if employed is False and not options and re.search(
                r"\b(?:last|latest|previous|prior|former|most recent)\b", normalize_text(question)):
            past = next((w for w in list((applicant or {}).get("work_experience") or []) if isinstance(w, dict)), None)
            held = str((past or {}).get("company" if intent == "CURRENT_COMPANY" else "job_title") or "").strip()
            if held:
                return {"status":"planned","intent":intent,"action":"fill_text","value":held,"confidence":0.98,
                        "grounding_keys":["work_experience"],"short_reason":"last job on record"}
        if employed is False:
            # The profile explicitly has no is_current work record. Never reuse
            # the most recent former employer/title as a CURRENT fact. Required
            # free-text fields get a truthful neutral value; optional fields are
            # left blank by the caller.
            if options:
                neutral = _match_any(options, ("Not currently employed", "Not employed", "Unemployed", "N/A", "Not applicable", "None"))
                if neutral:
                    return {"status":"planned","intent":intent,"action":"select_option","value":neutral,"confidence":0.995,"grounding_keys":["currently_employed"],"short_reason":"no current employment record"}
                # A role catalogue with no "not employed" row (Randstad's 347
                # titles): an optional box stays empty -- the model picked
                # "Cloud Engineer" for an applicant who holds no current role.
                if not required:
                    return {"status":"planned","intent":intent,"action":"skip_optional","value":"","confidence":0.97,"grounding_keys":["currently_employed"],"short_reason":"no current employment; optional"}
                return None
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Not currently employed",
                    "confidence":0.995,"grounding_keys":["currently_employed"],"short_reason":"no current employment record"}
        if value not in (None, ""):
            return {"status":"planned","intent":intent,"action":"fill_text","value":str(value),
                    "confidence":0.98,"grounding_keys":[key],"short_reason":"current employment profile fact"}

    # The applicant's own sentence (profile facts.reason_for_leaving): every
    # employment card says the same thing, and the model's version told a
    # Canadian employer the applicant had "completed their Bachelor's degree".
    if intent == "WORK_HISTORY_REASON_LEAVING":
        reason = str(_fact(facts, applicant, "reason_for_leaving") or "").strip()
        if not reason:
            return None
        if options:
            # SuccessFactors (Lincoln Electric) offers a category list --
            # Voluntary / Involuntary: leaving for growth or abroad is the
            # applicant's own choice; nothing in the record says otherwise.
            choice = _match_any(options, (reason, "Relocation", "Relocating", "Moving", "Career change", "Career growth",
                                          "Voluntary", "Resigned", "Resignation", "Personal reasons", "Other"))
            if not choice:
                return None
            return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                    "confidence":0.95,"grounding_keys":["reason_for_leaving"],"short_reason":"applicant's stated reason"}
        # "A career in Europe" was sent to an employer in Texas (2026-12-22).
        place = str(job.get("location") or "") if isinstance(job, dict) else ""
        if re.search(r"(?i),\s*[A-Z]{2}\b(?!\w)|\b(?:united states|usa|canada|australia|emirates|dubai|new zealand|singapore)\b", place):
            reason = re.sub(r"\s+(?:in|within|across) Europe\b", " abroad" if "abroad" not in reason else "", reason)
        return {"status":"planned","intent":intent,"action":"fill_text","value":reason,
                "confidence":0.97,"grounding_keys":["reason_for_leaving"],"short_reason":"applicant's stated reason"}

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

    # ADDITIONAL_INFORMATION has no fixed text any more. The canned closer was
    # three sentences for every employer, said "open to relocating within
    # Europe" instead of naming the city, and never mentioned the visa; the
    # model writes that box with prose_box_brief (form_contract).
    return UNHANDLED


def _former_employer_list(intent, options, *, facts, applicant, required):
    """A tick list of the employer's group companies, answered from the record."""
    # An empty history answers "unknown" for every name: do not claim none.
    if _worked_for_company(applicant, facts, {"company": "zz no such employer qq"}):
        return None
    worked = [
        option for option in options
        if _worked_for_company(applicant, facts, {"company": option})
    ]
    if worked:
        return None
    none_row = not_applicable_option(options)
    if none_row:
        return {
            "status": "planned", "intent": intent, "action": "select_option",
            "value": none_row, "confidence": 0.99,
            "grounding_keys": ["work_experience"],
            "short_reason": "none of the listed companies is in the work history",
        }
    if required:
        return None
    return {
        "status": "planned", "intent": intent, "action": "skip_optional",
        "value": "", "confidence": 0.99,
        "grounding_keys": ["work_experience"],
        "short_reason": "none of the listed companies is in the work history",
    }


def _names_only(options) -> bool:
    """Short name-like rows (Agoda, Booking Holdings), not answer sentences."""
    return all(1 <= len(normalize_text(option).split()) <= 4 for option in options)
