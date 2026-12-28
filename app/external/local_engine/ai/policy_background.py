"""Deterministic background answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

from app import applicant as person

import re
from .option_matching import (
    _LANGUAGE_LEVEL_ALIASES,
    _fact,
    _match_any,
    language_key,
    language_keys,
    language_level_option,
    level_is_fluent,
    no_option,
    yes_option,
)
from .semantic_base import (
    normalize_text,
)
from .policy_support import UNHANDLED



def _related_fields(field: str) -> tuple[str, ...]:
    """What a list may call the recorded field of study when it lacks the name."""
    if re.search(r"\b(?:comput\w*|informati\w*|software|information technology|bilgisayar\w*)\b", normalize_text(field)):
        return ("Computer Engineering", "Computer Science", "Information Technology", "Engineering",
                "Bilgisayar Mühendisliği", "Bilgisayar Bilimleri")
    return ("Engineering",) if re.search(r"\b(?:engineer\w*|muhendis\w*)\b", normalize_text(field)) else ()


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "ADDRESS_EXTRA_LINE":
        return {"status": "planned", "intent": intent, "action": "skip_optional", "value": "",
                "confidence": 0.99, "grounding_keys": [], "short_reason": "extra address line; street and city are on lines 1-2"}

    if intent == "EDUCATION_GRADE":
        # A grade is copied from the record or left empty; never estimated.
        education = [row for row in list(facts.get("education") or applicant.get("education") or []) if isinstance(row, dict)]
        grade = next((str(row.get(k) or "").strip() for row in education for k in ("gpa", "grade", "final_grade") if str(row.get(k) or "").strip()), "")
        if grade:
            return {"status": "planned", "intent": intent, "action": "fill_text", "value": grade,
                    "confidence": 0.99, "grounding_keys": ["education.0.gpa"], "short_reason": "documented grade"}
        if not required:
            return {"status": "planned", "intent": intent, "action": "skip_optional", "value": "",
                    "confidence": 0.99, "grounding_keys": [], "short_reason": "no grade on record; optional"}
        return None

    if intent == "ROLE_BACKGROUND_SUMMARY":
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value": person.summary_line(),
            "confidence":0.98,
            "grounding_keys":["work_experience", "skills_years"],
            "short_reason":"concise summary of documented experience",
        }

    workspace_answers = {
        "GOOGLE_SHEETS_USAGE": (
            "I use Google Sheets to track tasks, organize operational data, apply filters and basic "
            "formulas, prepare status reports, and collaborate with teammates."
        ),
        "GOOGLE_SLIDES_USAGE": (
            "I use Google Slides to prepare technical summaries, project updates, process overviews, "
            "and clear presentations for technical and non-technical stakeholders."
        ),
        "GOOGLE_DOCS_USAGE": (
            "I use Google Docs for technical documentation, procedures, incident notes, project plans, "
            "and collaborative review."
        ),
    }
    if intent in workspace_answers:
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":workspace_answers[intent], "confidence":0.96,
            "grounding_keys":["work_experience", "skills_years"],
            "short_reason":"bounded professional-use template grounded in documented work",
        }

    if intent == "IT_EDUCATION_TRAINING":
        explicit = _fact(facts, applicant, "it_education", "it_training", "it_qualification")
        education = list(facts.get("education") or applicant.get("education") or [])
        if explicit is None:
            blob = normalize_text(" ".join(
                " ".join(str(row.get(k) or "") for k in ("degree","major","field","description","school"))
                for row in education if isinstance(row, dict)
            ))
            explicit = any(token in blob for token in (
                "computer engineering", "computer science", "information technology",
                "informatics", "software engineering", "network engineering", "it engineering",
            ))
        yes = bool(explicit)
        if options:
            choice = yes_option(options) if yes else no_option(options)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.999,"grounding_keys":["education"],"short_reason":"documented IT/computer education"}
            return None
        return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if yes else "No",
                "confidence":0.995,"grounding_keys":["education"],"short_reason":"documented IT/computer education"}

    if intent == "HIGHEST_EDUCATION":
        education = list(facts.get("education") or applicant.get("education") or [])
        explicit = str(_fact(facts, applicant, "highest_education", "highest_degree") or "").strip()
        blob = normalize_text(explicit + " " + " ".join(
            " ".join(str(row.get(k) or "") for k in ("degree","major","field"))
            for row in education if isinstance(row, dict)
        ))
        if any(x in blob for x in ("phd", "doctorate", "doctoral")):
            candidates=("Doctorate","Doctoral degree","PhD","Promotion","Doktor")
        elif any(x in blob for x in ("master", "msc", "m sc")):
            candidates=("Master's degree","Masters degree","Master","MSc","Diplom (Universität)")
        elif any(x in blob for x in ("bachelor", "bsc", "b sc")):
            candidates=("Bachelor's degree","Bachelors degree","Bachelor of Science","Bachelor","B.Sc.","BSc","University degree","College degree",
                        # German scales name the level, not the degree.
                        "Hochschulabschluss","Universitätsabschluss")
        else:
            candidates=(explicit,) if explicit else ()
        if options and candidates:
            choice=_match_any(options,candidates)
            # A row that NAMES the level among others: Dutch "HBO / BA / BSc"
            # beside "WO / MA / MSc" (Jumbo Maritime got the master's row).
            if not choice and "Bachelor" in candidates:
                choice=next((o for o in options if re.search(r"\b(?:bsc|b sc|bachelor\w*|ba)\b", normalize_text(str(o)))
                             and not re.search(r"\b(?:msc|m sc|master\w*|ma|phd)\b", normalize_text(str(o)))), None)
            # A French scale counts years after school: a bachelor is BAC +3.
            if not choice and "Bachelor" in candidates:
                choice=next((o for o in options if re.search(r"(?i)\bbac(?:calaur\w*)?\s*\+\s*3\b", str(o))), None)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":["education"],"short_reason":"highest documented education"}
            return None
        if candidates:
            return {"status":"planned","intent":intent,"action":"fill_text","value":candidates[0],
                    "confidence":0.97,"grounding_keys":["education"],"short_reason":"highest documented education"}

    if intent in {"EDUCATION_SCHOOL", "EDUCATION_DEGREE_NAME", "EDUCATION_DISCIPLINE"}:
        education = [row for row in list(facts.get("education") or applicant.get("education") or []) if isinstance(row, dict)]
        row = education[0] if education else {}
        if intent == "EDUCATION_SCHOOL":
            value = str(row.get("school") or "").strip()
            # A list in the school's own country may write "... Üniversitesi" /
            # "Universität ..." for the "... University" on record.
            stem = re.match(r"(?i)^(.+?)\s+university$", value)
            native = [f"{stem.group(1)} {word}" for word in ("Üniversitesi", "Universität", "Universiteit", "Université", "Universidad")] if stem else []
            candidates = tuple(x for x in (value, str(row.get("school_native") or ""), *native) if x)
            grounding = "education.0.school"
        elif intent == "EDUCATION_DEGREE_NAME":
            value = str(row.get("major") or row.get("field") or row.get("degree") or "").strip()
            candidates = tuple(x for x in (
                value, row.get("degree"), *_related_fields(value),
            ) if x)
            grounding = "education.0.major"
        else:
            value = str(row.get("major") or row.get("field") or "").strip()
            candidates = tuple(x for x in (
                value, *_related_fields(value),
            ) if x)
            grounding = "education.0.major"
        if not value:
            return None
        if options:
            # The record's own value may match loosely; the generic fallbacks
            # only word for word. "Engineering" read fuzzily picked "Aerospace
            # Engineering" from the first page of Revolut's 300 majors.
            choice = _match_any(options, (value,)) if value else None
            if not choice:
                fallbacks = {normalize_text(str(c)) for c in candidates[1:]}
                choice = next((o for o in options if normalize_text(str(o)) in fallbacks), None)
            if not choice and intent == "EDUCATION_DISCIPLINE" and len(options) <= 15:
                # A LIST OF FACULTIES NAMES THE FIELD, NOT THE MAJOR. Revolut
                # asks "Select your faculty" over Arts / Business / Finance /
                # STEM ...; a model chose Finance for Computer Engineering.
                if re.search(r"\b(engineer|computer|software|informat|science|technolog|math|physic|chemi|electr)", normalize_text(value)):
                    # "Electrical Engineering" is another field; "Software
                    # Engineering" is the nearest one (Epiroc, 2026-12-18).
                    foreign = re.compile(r"\b(?:electric\w*|mechanic\w*|mechatron\w*|civil|chemical|safety|aero\w*|industrial|"
                                         r"biomedic\w*|material\w*|environment\w*|petroleum|mining|social|political|life|natural)\b")
                    for word in ("stem", "computer", "software", "informatics", "information technology", "engineering", "technology", "science"):
                        choice = next((o for o in options if re.search(rf"\b{word}\b", normalize_text(str(o)))
                                       and not foreign.search(normalize_text(str(o)))), None)
                        if choice:
                            break
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":[grounding],"short_reason":"documented education profile fact"}
            # A short list without their school offers its own escape: the name
            # goes into the "If other, enter ..." box under it (SuccessFactors
            # lists only "Other (Provide Name in Next Field)" for Türkiye).
            if len(options) <= 10:
                other = next((o for o in options if re.match(
                    r"\s*(other|not listed|andere|sonstige|autre|otro|altro|diger|diğer)\b", str(o), re.I)), None)
                if other:
                    return {"status":"planned","intent":intent,"action":"select_option","value":other,
                            "confidence":0.95,"grounding_keys":[grounding],
                            "short_reason":"school not in the list; its name goes in the follow-up box"}
        # Searchable virtual lists often expose only their first rows. Keep the
        # authoritative profile value so the executor can type and commit it.
        return {"status":"planned","intent":intent,"action":"fill_text","value":value,
                "confidence":0.99,"grounding_keys":[grounding],"short_reason":"documented education profile fact"}

    if intent == "LANGUAGE_FLUENCY":
        # A BOX THAT ASKS FOR THE LIST GETS THE LIST. Lingo-nova: "Please list
        # the languages you speak and indicate your proficiency level for each
        # (e.g., English - C1, Italian - B2, French - A2)" got "Professional"
        # -- the example languages read as the question (2026-11-16).
        asks_list = re.search(
            r"\b(?:list|name|state|tell us|indicate)\b[^?]{0,40}\blanguages\b|\b(?:which|what) languages\b|\blanguages (?:do )?you speak\b"
            r"|\bany (?:other )?languages? (?:other than|besides|in addition to)\b|\bspeak (?:any )?other languages\b"
            r"|\bwelche sprachen\b|\bquelles langues\b|\bqu[eé] idiomas\b|\bhangi diller", normalize_text(question or ""))
        if asks_list and not options:
            parts = []
            beyond = re.search(r"\b(?:other than|besides|in addition to) (\w+)", normalize_text(question or ""))
            for item in person.languages():
                if beyond and normalize_text(item.name) == beyond.group(1):
                    continue
                key, shown = item.name.casefold(), item.name
                lvl = str(_fact(facts, applicant, f"{key}_level") or "").strip()
                cefr = str(_fact(facts, applicant, f"{key}_cefr") or "").strip()
                if normalize_text(lvl) in {"", "none", "no"} and not cefr:
                    continue
                if re.search(r"\bfluen", normalize_text(question or "")) \
                        and not level_is_fluent(normalize_text(lvl), normalize_text(cefr)):
                    continue
                if normalize_text(lvl) in {"native", "mother tongue", "anadil"}:
                    parts.append(f"{shown} – Native")
                else:
                    parts.append(f"{shown} – {cefr.upper() or lvl}")
            if parts:
                return {"status": "planned", "intent": intent, "action": "fill_text", "value": ", ".join(parts),
                        "confidence": 0.97, "grounding_keys": ["languages"],
                        "short_reason": "every documented language with its level"}
        # Example languages after "e.g." are not the question's languages.
        question = re.sub(r"(?i)\((?:e\.?\s?g\.?|for example|z\.?\s?b\.?|p\.?\s?ex\.?)[^)]*\)", " ", str(question or ""))
        # "Do you speak fluent German and English?" is one claim about two
        # languages; the first one named (English, C1) used to answer it.
        named = language_keys(question)
        if len(named) > 1:
            from .policy_additional import _every_language_meets
            return _every_language_meets(intent, named, options, facts, applicant, question)
        # The applicant applies across Europe, so a question can name any
        # language, in the form's own language ("Sprechen Sie Englisch?").
        lang_key = language_key(question)
        raw = _fact(facts, applicant, f"{lang_key}_level" if lang_key else "", f"{lang_key}_cefr" if lang_key else "") if lang_key else None
        level=normalize_text(raw or "")
        cefr=normalize_text(_fact(facts, applicant, f"{lang_key}_cefr") or "") if lang_key else ""
        # One reading of the rungs for both callers; the CEFR grade wins,
        # which is what keeps "Conversational" + A1 out of "fluent".
        fluent = level_is_fluent(level, cefr)
        # An undocumented language is not a documented "no". Declining
        # sends the question to the model, which answers it from the
        # profile; a confident negative here would tell an employer the
        # applicant does not speak a language nobody ever asked about.
        if not lang_key or not (level or cefr):
            return None
        if options:
            # A LEVEL scale is not a yes/no question. "Level of English:" with
            # Native / Professional fluency / Advance / Basic Knowledge has no
            # yes-option, so this returned None, spent five providers on the
            # field and left it empty on a live Austrian application.
            choice = language_level_option(options, level, cefr)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.99,"grounding_keys":[f"{lang_key}_level"],
                        "short_reason":"documented language level on a proficiency scale"}
            choice=yes_option(options) if fluent else no_option(options)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":[f"{lang_key}_level"],"short_reason":"documented language level"}
            return None
        # A TEXT BOX THAT ASKS FOR THE LEVEL GETS THE LEVEL. Nestlé's
        # "What is your English proficiency level?" received "Yes".
        q_norm = normalize_text(question)
        if re.search(r"\b(level|proficiency|niveau|nivel|livello|seviye\w*|how (well|good)|rate)\b", q_norm) \
                and not re.match(r"\s*(do|are|can|is|have|sprechen|sprichst|haben|hast|bist)\b", q_norm):
            words = {"native": "Native", "professional": "Professional working proficiency",
                     "advanced": "Advanced", "intermediate": "Intermediate", "basic": "Basic"}
            rung_word = words.get(_LANGUAGE_LEVEL_ALIASES.get(level, ""), str(raw or "").strip())
            text = f"{cefr.upper()} ({rung_word})" if cefr else rung_word
            return {"status":"planned","intent":intent,"action":"fill_text","value":text,
                    "confidence":0.98,"grounding_keys":[f"{lang_key}_level"],"short_reason":"documented language level written out"}
        return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if fluent else "No",
                "confidence":0.98,"grounding_keys":[f"{lang_key}_level"],"short_reason":"documented language level"}

    if intent == "EXPERIENCE_YEARS":
        q=normalize_text(question)
        # A COUNT THAT ALSO ASKS FOR THE STORY IS NOT A NUMBER BOX. Long View's
        # textarea ("How many years ...? Please also detail any transferable
        # experience ...") got a bare "3". The model writes it, opening with
        # the number every year question gets.
        from .intent_classification import asks_for_detail
        if not options and kind != "number" and asks_for_detail(question):
            return UNHANDLED
        # YEARS OF SCHOOLING ARE NOT YEARS OF WORK. Service Global's "How many
        # years of total schooling including college?" took the experience
        # floor and answered 3. The education record answers it.
        if re.search(r"\b(?:school(?:ing)?|education|studies|study|college|university|schule|ausbildung|studium)\b", q) \
                and not re.search(r"\b(?:work|working|professional|industry|experience as|berufserfahrung)\b", q):
            return UNHANDLED
        skills=dict(facts.get("skills_years") or applicant.get("skills_years") or {})
        aliases={
            "microsoft 365":"microsoft_365","office 365":"microsoft_365","active directory":"active_directory",
            "windows server":"windows_server","dns":"dns","dhcp":"dhcp","linux":"linux","vmware":"vmware","proxmox":"proxmox",
            "network":"networking","networking":"networking","firewall":"firewalls","azure":"azure",
            "help desk":"help_desk","helpdesk":"help_desk","support":"help_desk","powershell":"powershell",
            "python":"python","terraform":"terraform","monitoring":"monitoring","backup":"backup_recovery",
        }
        matched=[key for phrase,key in aliases.items() if phrase in q and key in skills]
        if matched:
            years=max(float(skills.get(k) or 0) for k in matched)
            grounding=[f"skills_years.{k}" for k in matched]
        else:
            years=float(_fact(facts, applicant, "total_years_experience") or 0)
            grounding=["total_years_experience"]
        # V101 EXPERIENCE FLOOR (operator instruction).
        #
        # The per-skill table records only formally documented time and reads
        # far lower than the applicant's actual working experience, which was
        # producing "1" and "2" answers and automatic screening rejections.
        # The applicant asked for experience questions to start from three
        # years, so the floor is applied to the REPORTED figure and to the
        # threshold comparison alike, keeping both consistent.
        years = max(years, person.minimum_reported_years())
        # ANOTHER TRADE IS NOT HIS THREE YEARS. CBRE's "How many years ... in a
        # reception, concierge, workplace experience ... environment?" went out
        # as "3-4 years" right after "No" to having done such work
        # (2026-12-12). The floor is for IT; a trade with no record is 0.
        if not matched and person.works_in_it() and re.search(
            r"\b(?:receptionist|reception|front of house|concierge|hospitality|housekeeping|waiter|waitress|barista|chef de|"
            r"cashier|retail sales|nurse|nursing|caregiver|teacher|teaching|accountant|bookkeeping|payroll processing|"
            r"truck driver|forklift|warehouse|welding|welder|plumbing|carpentry|real estate|paralegal|event planning)\b", q
        ) and not re.search(
            r"\b(?:it|ict|system\w*|software|network\w*|infrastructure|server\w*|technical|technology|helpdesk|desk support|cloud|devops)\b", q):
            years, grounding = 0.0, ["work_experience"]
        # A PRODUCT HE NEVER USED HAS NO YEARS. "How many years of Salesforce experience?"
        # went out as 3-5 right after "No" to having used it (OpenSesame, 2026-12-28).
        if not matched:
            from .answer_truth import only_unrecorded_products
            if only_unrecorded_products(question):
                years, grounding = 0.0, ["work_experience"]
        # AN INDUSTRY IS A RECORD: "years of experience in the Aerospace
        # Industry" went out as 2-5 on nine Airbus forms (2026-12-18). Their
        # employers are IT services, e-commerce and glass manufacturing.
        if not matched and re.search(
            r"\b(?:aerospace|aviation|aircraft|defen[cs]e|space|pharma\w*|biotech\w*|life sciences?|medical devices?|healthcare|banking|"
            r"financial services|insurance|automotive|rail(?:way)?|maritime|shipping|oil (?:and|&) gas|mining|energy|utilities|"
            r"construction|real estate|legal|public sector|government|nuclear|telecom\w*)\s+(?:industry|sector|field|domain|environment)\b"
            # ...and so is plant automation: "3" years of Rockwell/Siemens
            # PLC/HMI/SCADA programming went to JHFOSTER (2026-12-20).
            # Police/fire dispatch systems: "3-4 years" of them went out right
            # before "I have not administered" one (2026-12-26).
            r"|\b(?:computer aided dispatch|public safety|emergency (?:communications?|dispatch|services)|911 (?:dispatch|systems?|centers?|centres?)|law enforcement)\b"
            r"|\b(?:plc|plcs|scada|hmi|ladder logic|industrial control\w*|industrial automation|control panels?|electrical (?:design|engineering|installation)|"
            r"mechanical engineering|embedded (?:c|software|systems|firmware)|fpga|verilog|vhdl)\b", q):
            years, grounding = 0.0, ["work_experience"]
        # A RANGE LIST ("Weniger als 1 Jahr / 1-2 Jahre / 2-5 Jahre", "1-3
        # years / 3-5 years") is answered with the band holding the figure.
        # A number typed at a select never lands; both languages went to the
        # model for it.
        if options and sum(1 for o in options if re.search(r"\d", str(o))) >= 2:
            band = _years_band_option(options, years)
            if band:
                return {"status":"planned","intent":intent,"action":"select_option","value":band,
                        "confidence":0.97,"grounding_keys":grounding,"short_reason":f"documented experience {years:g}y in the offered band"}
            # NO BAND HOLDS THE RECORD: every row is a claim the applicant cannot make
            # ("More than 7 years..." for three). Not a number, not a guess.
            if all(re.search(r"\d", str(o)) or not str(o).strip() or re.search(r"(?i)^\s*(?:select|choose|please|--)", str(o)) for o in options):
                return None
        m=re.search(r"(?:at least|minimum(?: of)?|minimum|mindestens)?\s*(\d+(?:[.,]\d+)?)\+?\s*(?:years?|jahren?)\b", q)
        if m:
            threshold=float(m.group(1).replace(",","."))
            yes=years >= threshold
            # A NAMED TECHNOLOGY THE RECORD DOES NOT HOLD IS NOT TOTAL YEARS.
            # OverIT: "at least 3 years of experience as a Cloud Engineer
            # working with AWS?" took the 3 total years and claimed AWS
            # (2026-11-12). The threshold is a record: none recorded = No.
            if not matched and re.search(
                r"\b(?:aws|amazon web services|gcp|google cloud|kubernetes|k8s|openshift|docker|java|javascript|typescript|"
                r"golang|go lang|c#|c\+\+|\.net|dotnet|sap|salesforce|servicenow|oracle|splunk|sentinel|qradar|"
                r"react|angular|node js|nodejs|php|ruby|scala|kotlin|swift|ios|android|mainframe|cobol|"
                r"palo alto|fortinet|checkpoint|juniper|f5|citrix|intune|sccm|jamf|ansible|puppet|chef|"
                r"jenkins|gitlab|kafka|spark|hadoop|snowflake|databricks|tableau|power bi)\b", q):
                yes = False
                grounding = ["skills_years"]
            # ANY NAMED SUBJECT THE RECORD DOES NOT HOLD, not only the listed
            # ones. Ørsted: "a minimum of 3 years' experience working on SCADA
            # systems?" went Yes on total years (2026-11-28). What the question
            # names, minus generic role words, must be on record.
            if yes and not matched:
                obj = re.search(r"\b(?:experience|erfahrung)\b\s+(?:\w+\s+){0,2}?(?:with|on|in|using|of|as an?|as|mit|im)\s+(.{2,80}?)\s*(?:\?|$)", q)
                if obj:
                    generic = {
                        "it", "ict", "information", "technology", "technologies", "technical", "tech", "system", "systems",
                        "network", "networks", "networking", "infrastructure", "administration", "administrator",
                        "admin", "engineering", "engineer", "support", "service", "services", "desk", "help", "helpdesk",
                        "cloud", "server", "servers", "similar", "role", "roles", "position", "positions", "field",
                        "environment", "environments", "international", "team", "teams", "company", "companies",
                        "industry", "industries", "customer", "customers", "end", "user", "users", "the", "a", "an",
                        "and", "or", "of", "for", "to", "in", "on", "with", "related", "relevant", "professional",
                        "working", "work", "corporate", "enterprise", "large", "scale", "multinational", "global",
                        "operations", "operational", "projects", "project", "solutions", "tools", "platforms",
                        "production", "hands", "this", "such", "as", "area", "areas", "domain", "sector", "level",
                        "years", "year", "experience", "least", "minimum", "plus", "relevant", "like", "including",
                    }
                    rest = obj.group(1)
                    specific = [w for w in re.findall(r"[a-z0-9+#]{2,}", rest) if w not in generic and not w.isdigit()]
                    if specific:
                        from .answer_truth import _skill_hits

                        if not _skill_hits(f" {rest} ", {"skills_years": skills}):
                            yes = False
                            grounding = ["skills_years"]
            if options:
                choice=yes_option(options) if yes else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.995,"grounding_keys":grounding,"short_reason":f"documented experience {years:g}y vs required {threshold:g}y"}
                return None
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if yes else "No",
                    "confidence":0.99,"grounding_keys":grounding,"short_reason":f"documented experience {years:g}y vs required {threshold:g}y"}
        if any(x in q for x in (
            "how many years", "years of experience", "years experience",
            "anni totali di esperienza", "anni di esperienza",
            "esperienza professionale totale", "esperienza lavorativa totale",
            "wie viele jahre", "jahre berufserfahrung", "jahre erfahrung",
            "berufserfahrung in jahren", "erfahrung in jahren", "wie viel erfahrung",
        )):
            value=str(int(years) if years.is_integer() else years)
            return {"status":"planned","intent":intent,"action":"fill_number","value":value,
                    "confidence":0.98,"grounding_keys":grounding,"short_reason":"documented years of experience"}
    return UNHANDLED

def _years_band_option(options: list[str], years: float) -> str | None:
    """The most specific offered experience band that holds ``years``.

    "1+ year" and "3+ years" both hold three years; the tighter one is the
    applicant's answer, so the band with the highest floor wins.
    """
    best, best_floor = None, -1.0
    for option in options:
        text = normalize_text(str(option).replace("&lt;", "<").replace("&gt;", ">"))
        raw = str(option)
        nums = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", text)]
        if not nums:
            continue
        lower_word = re.search(r"\b(?:more than|over|mehr als|uber|at least|mindestens)\b", text)
        upper_word = re.search(r"\b(?:less than|under|below|fewer than|weniger als|unter)\b", text)
        # "3 to fewer than 5 years" has its floor before the "fewer than"; read as
        # "fewer than 3" the next band up won (Bronco Wine, 2026-12-26).
        opens = upper_word is not None and bool(re.search(r"\d", text[: upper_word.start()])) or (
            "<" in raw and bool(re.search(r"\d", raw[: raw.index("<")])))
        if (lower_word or opens) and (upper_word or opens) and len(nums) >= 2:
            # A TWO-SIDED BAND IS BETWEEN ITS NUMBERS. Service Global's "More
            # than 10 years but less than 12 years" was read by its "less
            # than" alone -- years < 10 -- and three years claimed ten.
            lo, hi = nums[0], nums[1]
            strict = lower_word is not None and not re.search(r"\b(?:at least|mindestens)\b", text)
            lo_ok = years > lo if strict else years >= lo
            if lo_ok and years < hi and lo > best_floor:
                best, best_floor = str(option), lo
            continue
        if upper_word or "<" in raw or "&lt;" in raw:
            holds = years < nums[0]
        elif re.search(r"\b(?:up to|bis zu|bis)\b", text) and len(nums) == 1:
            holds = years <= nums[0]
        elif re.search(r"\b(?:more than|over|mehr als|uber)\b", text) or ">" in raw or "&gt;" in raw:
            holds = years > nums[0]
        elif "+" in raw or re.search(r"\b(?:at least|mindestens|ab)\b", text):
            holds = years >= nums[0]
        elif len(nums) >= 2:
            holds = nums[0] <= years <= nums[1]
        else:
            holds = years == nums[0]
        floor = 0.0 if ("<" in raw or re.search(r"\b(?:less than|under|below|fewer than|weniger als|unter|up to|bis zu|bis)\b", text)) else nums[0]
        if holds and floor > best_floor:
            best, best_floor = str(option), floor
    return best
