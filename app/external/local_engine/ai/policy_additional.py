"""Deterministic additional answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

import re

from .option_matching import (
    _fact,
    _match_any,
    _shortest_notice_option,
    held_language_rank,
    language_key,
    language_keys,
    language_level_option,
    required_language_rank,
    level_is_fluent,
    no_option,
    yes_option,
)
from .semantic_base import (
    _norm_kind,
    normalize_text,
)
from .policy_support import UNHANDLED


def _every_language_meets(intent, named, options, facts, applicant, question):
    """One claim about several languages holds only if it holds for each.

    A scale cannot place two languages at once, and an undocumented one is
    not a documented "no": both decline to the model.
    """
    if not options or not yes_option(options) or not no_option(options):
        return None
    wanted = required_language_rank(question)
    meets = True
    for lang in named:
        level = str(_fact(facts, applicant, f"{lang}_level") or "")
        cefr = str(_fact(facts, applicant, f"{lang}_cefr") or "")
        held = held_language_rank(level, cefr)
        if held is None:
            return None
        meets = meets and (held >= wanted if wanted else level_is_fluent(level, cefr))
    choice = yes_option(options) if meets else no_option(options)
    return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
            "confidence": 0.98, "grounding_keys": [f"{lang}_level" for lang in named],
            "short_reason": "every named language against the stated minimum"}


def _row_named(options, names):
    """The row that says one of these names, word for word.

    _match_any's similarity read "LinkedIn Job Board" as Sanofi's "Intern".
    """
    rows = [(o, normalize_text(str(o))) for o in options or []]
    for name in names:
        want = normalize_text(name)
        for row, norm in rows:
            if norm == want:
                return row
    for name in names:
        want = normalize_text(name)
        for row, norm in rows:
            if want and re.search(rf"(^|\b){re.escape(want)}(\b|$)", norm):
                return row
    return None


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "DOCUMENT_TYPE" and options:
        # The file's own name says what it is: the CV is the CV row, a cover
        # letter the cover row, anything else the list's "other".
        name = normalize_text(re.sub(r"[_\-.]+", " ", str(question or "")))
        slots = (
            (r"\b(?:cl|cover|anschreiben|motivation\w*|lettre)\b",
             ("anschreiben", "cover letter", "cover", "motivationsschreiben", "lettre de motivation", "motivation")),
            (r"\b(?:cv|resume|lebenslauf|curriculum|ozgecmis)\b",
             ("lebenslauf", "cv", "resume", "curriculum vitae", "curriculum", "özgeçmiş")),
            (r"\b(?:photo|foto|bewerbungsfoto|picture)\b",
             ("foto", "bewerbungsfoto", "photo", "picture")),
        )
        for rx, words in slots:
            if re.search(rx, name):
                for word in words:
                    choice = next((o for o in options if word in normalize_text(o)), "")
                    if choice:
                        return {"status": "planned", "intent": intent, "action": "select_option",
                                "value": choice, "confidence": 0.99, "grounding_keys": ["file.name"],
                                "short_reason": "document type named by the uploaded file"}
                break
        other = next((o for o in options if normalize_text(o) in {"sonstiges", "sonstige", "other", "others", "autre", "altro", "otro", "diğer", "diger"}), "")
        if other:
            return {"status": "planned", "intent": intent, "action": "select_option", "value": other,
                    "confidence": 0.9, "grounding_keys": ["file.name"],
                    "short_reason": "document of no listed type"}
        return None

    if intent == "LEGAL_AGE":
        born = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(_fact(facts, applicant, "date_of_birth") or ""))
        if not born:
            return None
        from datetime import date
        today = date.today()
        year, month, day = (int(part) for part in born.groups())
        age = today.year - year - ((today.month, today.day) < (month, day))
        stated = re.search(r"\b(16|18|21)\b", normalize_text(question))
        threshold = int(stated.group(1)) if stated else 18
        adult = age >= threshold
        if options:
            choice = yes_option(options) if adult else no_option(options)
            if not choice:
                return None
            return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                    "confidence":0.99,"grounding_keys":["date_of_birth"],
                    "short_reason":f"age from the documented birth date vs {threshold}"}
        return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if adult else "No",
                "confidence":0.98,"grounding_keys":["date_of_birth"],
                "short_reason":f"age from the documented birth date vs {threshold}"}

    if intent == "AGE_RANGE":
        # The birth date is recorded; declining a bracket the profile answers
        # is a wrong answer, not privacy.
        born = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(_fact(facts, applicant, "date_of_birth") or ""))
        if not born:
            return None
        from datetime import date
        today = date.today()
        year, month, day = (int(part) for part in born.groups())
        age = today.year - year - ((today.month, today.day) < (month, day))
        for option in options:
            text = normalize_text(option)
            nums = [int(n) for n in re.findall(r"\d+", text)]
            if not nums:
                continue
            if len(nums) >= 2:
                low, high = nums[0], nums[1]
            elif re.search(r"\b(?:or (?:younger|less|under)|under|below|less than|unter|alti)\b", text):
                low, high = 0, nums[0] - (1 if re.search(r"\b(?:under|below|less than|unter)\b", text) else 0)
            elif re.search(r"\+|\b(?:or (?:older|more|over|above)|over|above|and up|plus|uber|ustu)\b", option.lower() + " " + text):
                low, high = nums[0] + (1 if re.search(r"\b(?:over|above)\b", text) and "or" not in text else 0), 200
            else:
                continue
            if low <= age <= high:
                return {"status": "planned", "intent": intent, "action": "select_option",
                        "value": option, "confidence": 0.99, "grounding_keys": ["date_of_birth"],
                        "short_reason": f"age {age} from the documented birth date"}
        return None

    if intent == "NOTICE_PERIOD":
        days = _fact(facts, applicant, "notice_period_days")
        # A TICK BOX TAKES NO DAYS. Jit Team's required "My notice period can
        # be shortened" was given "0" until the job was dropped (2026-12-19).
        if _norm_kind(kind) == "checkbox" and not options:
            return {"status": "planned", "intent": intent, "action": "check",
                    "value": "Yes", "confidence": 0.95,
                    "grounding_keys": ["notice_period_days"],
                    "short_reason": "available immediately"} if re.search(
                        r"(?i)shorten|negotiab|flexib|immediate|skróc|verkürz", str(question or "")) else None
        # A TEXT box takes the words, a number box takes the number. Infoniqa's
        # "Cancelation Period" is a free-text input, where "0" says less to a
        # reader than the applicant's own "Immediately".
        # A box that names its unit wants the number in it: FIMBank's "How
        # long is your notice period in months?" got "Immediately".
        # Telekom HU: "hány napon belül tudsz munkába állni?" = within how many days.
        unit = re.search(
            r"\b(?:in|number of|how many) (days|weeks|months)\b|\((days|weeks|months)\)|\bh[aá]ny (nap)",
            str(question or "").casefold(),
        )
        if not options and unit and days not in (None, ""):
            try:
                per = {"days": 1, "weeks": 7, "months": 30, "nap": 1}[unit.group(1) or unit.group(2) or unit.group(3)]
                return {"status": "planned", "intent": intent, "action": "fill_text",
                        "value": str(int(round(int(float(str(days))) / per))), "confidence": 0.97,
                        "grounding_keys": ["notice_period_days"],
                        "short_reason": "notice period in the unit the question names"}
            except (TypeError, ValueError):
                pass
        if not options and _norm_kind(kind) in {"text", "textarea", ""}:
            stated = str(
                _fact(facts, applicant, "notice_period_text", "start_availability") or ""
            ).strip()
            if stated:
                return {"status":"planned","intent":intent,"action":"fill_text",
                        "value":stated,"confidence":0.97,
                        "grounding_keys":["start_availability","notice_period_days"],
                        "short_reason":"notice period stated in the applicant's own words"}
        if days in (None, ""):
            pass
        elif options:
            # A CHOICE, not a number. An Austrian form offered "3 months /
            # 2 months / 6 weeks / 4 weeks / Immediately available" and this
            # answered "0", which no option could accept -- so the field went
            # to the model, whose click was then lost in a rerender and the
            # run stopped on it.
            try:
                notice_days = int(float(str(days).strip() or 0))
            except (TypeError, ValueError):
                notice_days = 0
            choice = None
            if notice_days <= 7:
                choice = _match_any(options, (
                    "Immediately available", "Immediately", "Available immediately",
                    "As soon as possible", "ASAP", "At once", "Right away",
                    "Sofort", "Ab sofort", "Per direct", "Immédiatement",
                    "Inmediatamente", "Hemen", "Derhal", "0",
                ))
            if not choice:
                choice = _shortest_notice_option(options, notice_days)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.985,"grounding_keys":["notice_period_days"],
                        "short_reason":"notice-period profile fact on an option list"}
            return None
        else:
            return {"status":"planned","intent":intent,"action":"fill_number","value":str(days),
                    "confidence":0.98,"grounding_keys":["notice_period_days"],"short_reason":"notice-period profile fact"}

    if intent == "LANGUAGE_PROFICIENCY":
        named = language_keys(question)
        if len(named) > 1:
            return _every_language_meets(intent, named, options, facts, applicant, question)
        # PLACED ON THE SCALE, NEVER ROUNDED UP. The old candidate list put
        # "B1" first for German, so an A1 record answered B1 on every CEFR
        # dropdown (measured with the live profile: Deutschkenntnisse -> B1).
        lang_key = language_key(question)
        # "THE LOCAL LANGUAGE OF THE COUNTRY WHERE THIS POSITION IS BASED"
        # names no language; the role's country does (medmix, Valencia ->
        # Spanish). "Türkiye" had been typed into the box.
        if not lang_key and re.search(r"local language|language of the country|landessprache|lokale sprache",
                                      normalize_text(question)):
            place = normalize_text(str(job.get("location") or "") if isinstance(job, dict) else "")
            for words, code in ((r"spain|espana", "spanish"), (r"germany|deutschland|austria", "german"),
                                (r"netherlands|nederland|belgium", "dutch"), (r"france", "french"),
                                (r"italy|italia", "italian"), (r"portugal", "portuguese"), (r"poland|polska", "polish")):
                if re.search(rf"\b({words})\b", place):
                    lang_key = code
                    break
        key = f"{lang_key}_level" if lang_key else ""
        level = str(_fact(facts, applicant, key) or "") if lang_key else ""
        cefr = str(_fact(facts, applicant, f"{lang_key}_cefr") or "") if lang_key else ""
        if lang_key and not level and not cefr:
            # A language the record does not name is not spoken: the model sent
            # "Luxembourgish: Fluent (C1/C2)" (Enovos, 2026-12-22).
            level = "None"
        if level or cefr:
            if options:
                direct = language_level_option(options, level, cefr)
                if direct:
                    return {"status":"planned","intent":intent,"action":"select_option","value":direct,
                            "confidence":0.98,"grounding_keys":[key],"short_reason":"documented language level on the form's scale"}
                # "Ich bestätige, dass ich mindestens Deutschkenntnisse auf
                # Level B2 beherrsche." with Ja/Nein: the record's grade
                # against the one the sentence names, never a guess.
                # "verhandlungssichere Deutschkenntnisse" names its minimum in
                # words (C1), and "gute" names B2: an A2 record meets neither.
                wanted = required_language_rank(question)
                held = held_language_rank(level, cefr)
                if wanted and held:
                    meets = held >= wanted
                else:
                    meets = level_is_fluent(level, cefr)
                choice = yes_option(options) if meets else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.98,"grounding_keys":[key],"short_reason":"documented language grade against the stated minimum"}
                return None
            return {"status":"planned","intent":intent,"action":"fill_text","value":(cefr.upper() or level),
                    "confidence":0.94,"grounding_keys":[key],"short_reason":"documented language level"}

    if intent == "EMPLOYEE_REFERRAL":
        explicit = _fact(facts, applicant, "referred_by_employee", "employee_referral")
        referrer = str(_fact(facts, applicant, "referrer_name", "employee_referrer_name") or "").strip()
        referred = bool(explicit) if explicit is not None else bool(referrer)
        # A job-board/source referral is NOT an employee referral. When the
        # profile contains no employee referrer at all, the truthful default is
        # No rather than burning an LLM call on a simple binary fact.
        if options:
            choice = yes_option(options) if referred else no_option(options)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":["referrer_name" if referrer else "referred_by_employee"],
                        "short_reason":"employee-referral fact"}
            return None
        return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if referred else "No",
                "confidence":0.98,"grounding_keys":["referrer_name" if referrer else "referred_by_employee"],
                "short_reason":"employee-referral fact"}

    if intent == "EMPLOYEE_REFERRAL_DETAIL":
        # WHO referred the applicant. Diehl's "Falls ja, nennen Sie bitte Namen
        # und Unternehmen des Mitarbeiters" got the applicant's own name and
        # employer: a referral that never happened, signed with their own name.
        referrer = str(_fact(facts, applicant, "referrer_name", "employee_referrer_name") or "").strip()
        if referrer and not options:
            return {"status":"planned","intent":intent,"action":"fill_text","value":referrer,
                    "confidence":0.98,"grounding_keys":["referrer_name"],
                    "short_reason":"named employee referrer"}
        if not referrer and not required:
            return {"status":"planned","intent":intent,"action":"skip_optional","value":"",
                    "confidence":0.99,"grounding_keys":["referred_by_employee"],
                    "short_reason":"no employee referral in the record"}
        return None

    if intent == "SKILL_ROW_LEVEL":
        # A skill the CV parser lifted from their own CV: a working skill, never
        # a certificate (the applicant holds none).
        choice = next((o for o in options if re.search(r"skill\W*intermediate", normalize_text(o))), None)
        if not choice:
            return None
        return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                "confidence": 0.95, "grounding_keys": ["skills"],
                "short_reason": "parsed CV skill; working level, not a certificate"}

    if intent == "EVENT_ATTENDANCE_DETAIL":
        # The applicant attended no recruiting event: the applicant applies online from Istanbul.
        if options:
            choice = next((o for o in options if re.match(
                r"\W*(?:no\b|none|n/?a\b|not applicable|did not|i did not|have not)", normalize_text(o))), None)
            if not choice:
                return None
            return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                    "confidence": 0.97, "grounding_keys": ["application_channel"],
                    "short_reason": "no recruiting event attended"}
        if not required:
            return {"status": "planned", "intent": intent, "action": "skip_optional", "value": "",
                    "confidence": 0.98, "grounding_keys": ["application_channel"],
                    "short_reason": "no recruiting event attended"}
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "N/A - I did not attend a job fair; I applied online.",
                "confidence": 0.97, "grounding_keys": ["application_channel"],
                "short_reason": "no recruiting event attended"}

    if intent == "NON_COMPETE":
        explicit = _fact(facts, applicant, "non_compete", "subject_to_non_compete")
        if explicit is None:
            # A prior employer can leave a surviving non-compete even when the
            # applicant is not currently employed, so do not infer this legal
            # fact from employment status alone.
            return None
        enabled = bool(explicit) if not isinstance(explicit, str) else normalize_text(explicit) in {"yes","true","1","evet"}
        if options:
            choice = yes_option(options) if enabled else no_option(options)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":["non_compete"],"short_reason":"explicit non-compete profile fact"}
            return None
        return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if enabled else "No",
                "confidence":0.98,"grounding_keys":["non_compete"],"short_reason":"explicit non-compete profile fact"}

    if intent == "REFERRAL_SOURCE":
        if options:
            # THE JOB WAS FOUND AS A POSTING. Greenhouse offered "LinkedIn - I
            # was messaged by a Valtech recruiter" before "LinkedIn - Job
            # posting"; the first LinkedIn row won and the application claimed
            # a recruiter contact that never happened. A LinkedIn row that
            # describes a different event is not this answer.
            linkedin = [o for o in options if "linkedin" in normalize_text(o)]
            other_event = re.compile(
                r"messag|recruiter|connection|content|scroll|referr|contact|invit|network|colleague|employee",
            )
            posting = re.compile(r"job|post|listing|advert|anzeige|stelle|vacat|offre|annonc|oferta|board|portal")
            choice = next((o for o in linkedin if normalize_text(o) == "linkedin"), None)
            if not choice:
                choice = next((o for o in linkedin if posting.search(normalize_text(o))
                               and not other_event.search(normalize_text(o))), None)
            if not choice:
                choice = next((o for o in linkedin if not other_event.search(normalize_text(o))), None)
            if not choice:
                choice = _row_named(options, (
                    "Job board - LinkedIn", "Social media - LinkedIn", "LinkedIn Job Board",
                ))
            if not choice:
                # Two-stage source controls first ask for a broad category and
                # enable a separate detail field afterwards.
                # LinkedIn is a social network: its row lives under the social
                # category far more often than under "Job Board". Henkel's
                # Job Board list had no LinkedIn and the model ticked
                # "Stepstone DE" -- a source the applicant never used.
                generic = (
                    "Social Network", "Social Media", "Online / Social Media",
                    # AKESO: "Social networks" / "Job advertisement" (2026-12-11).
                    "Social networks", "Social media networks", "Job advertisement", "Online job advertisement",
                    # Sanofi lists none by name, only "Social Network > Other
                    # Social Media Tool".
                    "Other Social Media Tool", "Other social media",
                    "Job Board", "Job board / careers site", "Online Job Board",
                    "Job board advert", "Job posting", "Online job posting",
                    "Online advert", "Internet job board", "Jobbörse", "Online-Stellenbörse",
                )
                # A NAMED BOARD IS NOT "A JOB BOARD". Nutanix had no LinkedIn row;
                # "Girls in Tech Job Board" matched "Job Board" and was sent
                # (2026-11-06). Rows equal to a generic phrase first, then the
                # list's own web/other rows; a fuzzy match only after those.
                wanted = {normalize_text(p) for p in generic}
                choice = next((o for o in options if normalize_text(o) in wanted), None)
                if not choice:
                    web = re.compile(r"^(?:web search|internet(?: search)?|online(?: search)?|search engine|google|"
                                     r"company (?:web ?site|career(?:s)? (?:site|page))|career(?:s)? (?:site|page|website)|website)\b")
                    choice = next((o for o in options if web.search(normalize_text(o))), None)
                if not choice:
                    choice = next((o for o in options if re.match(r"^other\b", normalize_text(o))), None)
                if not choice:
                    choice = _row_named(options, generic)
            if not choice:
                return None
        else:
            # A TYPED BOX TAKES THE ANSWER, NOT A ROW TO CLICK. Rippling asks
            # "How did you learn about Foundant?" as a textarea; the plan below
            # named an option, which no textarea can accept, so the question
            # went to the model -- and the model wrote four sentences including
            # employee testimonials the applicant never read.
            typed = str(kind or "").casefold()
            if typed in {"text", "textarea", "contenteditable", "email", ""}:
                sentence = (
                    "I found this role on LinkedIn."
                    if typed in {"textarea", "contenteditable"}
                    else "LinkedIn"
                )
                return {"status": "planned", "intent": intent, "action": "fill_text",
                        "value": sentence, "confidence": 0.99,
                        "grounding_keys": ["source_linkedin"],
                        "short_reason": "job originated from LinkedIn"}
            # Custom ATS comboboxes frequently expose zero options until they
            # are opened. The application originated on LinkedIn, so this is a
            # deterministic search target rather than an AI question.
            choice = "LinkedIn"
        return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                "confidence":0.995,"grounding_keys":["source_linkedin"],"short_reason":"job originated from LinkedIn"}

    if intent == "AREA_OF_INTEREST":
        skills = dict(_fact(facts, applicant, "skills_years") or {})
        education = list(_fact(facts, applicant, "education") or [])
        education_text = normalize_text(" ".join(
            str(item.get(key) or "")
            for item in education if isinstance(item, dict)
            for key in ("degree", "major", "field", "description")
        ))
        it_grounded = bool(
            _fact(facts, applicant, "it_education", "it_qualification")
            or skills
            or any(token in education_text for token in (
                "computer engineering", "computer science",
                "information technology", "software engineering",
            ))
        )
        if not it_grounded:
            return None
        candidates = (
            "Information Technology", "IT", "Technology",
            "Information Systems", "IT / Technology", "ICT",
            "Informatica", "Information Technology e Sistemi",
            "Tecnologia dell'informazione", "Sistemi Informativi",
        )
        if options:
            choice = _match_any(options, candidates)
            if not choice:
                # Professional-area taxonomies rarely use the exact generic
                # label.  Rank only clearly IT-related live options and bias
                # toward the advertised role (e.g. Network/Infrastructure).
                role = normalize_text(
                    f"{job.get('title','')} {job.get('description','')}"
                )
                role_groups = (
                    (("network", "networking", "rete", "reti", "noc"),
                     ("network", "networking", "rete", "reti", "telecom", "noc")),
                    (("system", "infrastructure", "cloud", "azure", "server"),
                     ("system", "sistemi", "infrastructure", "infrastrutture", "cloud", "server")),
                    (("support", "help desk", "service desk", "desktop"),
                     ("support", "supporto", "help desk", "service desk", "desktop")),
                    (("security", "cyber", "firewall"),
                     ("security", "sicurezza", "cyber", "firewall")),
                )
                scored: list[tuple[int, str]] = []
                for option in options:
                    norm = normalize_text(option)
                    score = 0
                    if any(token in norm for token in (
                        "information technology", "informatica", "ict",
                        "tecnologia", "sistemi informativi", "it profession",
                    )):
                        score += 4
                    for role_markers, option_markers in role_groups:
                        if any(marker in role for marker in role_markers) and any(
                            marker in norm for marker in option_markers
                        ):
                            score += 6
                    if score:
                        scored.append((score, str(option)))
                scored.sort(key=lambda item: (-item[0], normalize_text(item[1])))
                if scored and scored[0][0] >= 4 and (
                    len(scored) == 1 or scored[0][0] > scored[1][0]
                ):
                    choice = scored[0][1]
                else:
                    return None
        else:
            # Opaque searchable combobox: the executor opens it and resolves
            # this semantic target against the live popup.
            choice = "Information Technology"
        return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                "confidence":0.99,"grounding_keys":["it_education","skills_years","education"],
                "short_reason":"candidate's documented IT education and experience"}
    return UNHANDLED
