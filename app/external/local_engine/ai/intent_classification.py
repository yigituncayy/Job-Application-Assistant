"""Combine the question, control shape and section context into one intent."""
from __future__ import annotations

import re
from functools import lru_cache

_AGE_RANGE_RX = re.compile(r"\b(?:age (?:range|group|bracket|band|category)|how old|your age|altersgruppe|yas araligi|tranche d age|rango de edad)\b")
_LEGAL_AGE_RX = re.compile(
    r"\b(?:16|18|21)\s*(?:years?|yrs|jahre|ans|anos|anni)\b.{0,20}\b(?:old|older|of age|alt|alter|plus)\b"
    r"|\b(?:over|older than|at least|mindestens|uber|ueber)\s+(?:the\s+age\s+of\s+)?(?:16|18|21)\b"
    r"|\bage of (?:16|18|21)\b|\bvolljahrig|\blegal (?:working )?age\b|\bage of majority\b"
    r"|\b(?:16|18|21) yasindan buyuk"
    # Equinix: "Do you meet the minimum age requirement for unrestricted
    # employment in the country...?" was WORK_AUTHORIZATION and three
    # applications said No (2026-11-24). A minimum age is an age.
    r"|\bminimum (?:working |legal )?age(?: requirements?)?\b|\bage requirements?\b"
)
# "If you do not meet the minimum age ..., do you have the relevant work
# authorization?" asks about authorization; the applicant is of age, the answer is No.
# "If under 18 years of age, do you have a work permit?" is the same follow-up
# (CareDx was told Yes, 2026-12-26).
_UNDER_AGE_FOLLOWUP_RX = re.compile(r"\bif you (?:do not|don t|dont|are not|aren t) (?:meet|of)\b"
                                    r"|^if (?:you are |you re )?(?:under|below|younger than) (?:the age of )?1[4-9]\b")
from .intent_history import (
    _FORMER_EMPLOYEE_MARKERS,
    asks_current_pay,
    asks_former_employee,
    _education_history_intent,
    _work_history_intent,
)
from .intent_legal import (
    _asks_whether_a_permit_is_needed,
    _legal_claim_intent,
    _OTHER_OBJECT_RX,
    _START_WHEN_RX,
    asks_citizenship_requirement,
    _asks_work_authorization,
    _own_high_confidence_intent,
    asks_self_identification,
    asks_work_without_sponsorship,
)
from .option_matching import (
    _is_job_location_preference,
    _looks_like_salutation_options,
    language_key,
    looks_like_degree_options,
    looks_like_salutation_options,
    options_form_level_scale,
)
from .intent_stance import is_stance_question
from .semantic_base import (
    JOB_IN_NAMED_COUNTRY_RX,
    _contains_any,
    _norm_kind,
    _text,
    normalize_text,
)


def _about_someone_elses_job(text: str) -> bool:
    """\"Do you share a remote workspace with a PERSON EMPLOYED BY a competitor\" is a
    conflict disclosure, not work mode (BNP answered \"Yes\", 2026-12-21)."""
    return bool(re.search(r"\b(?:person|someone|anyone|relative|family member)\b[^?]{0,60}\b(?:employed|works? (?:for|at)|working (?:for|at))\b", str(text or "").lower()))


def classify_intent(
    label: str,
    context: str = "",
    *,
    kind: str = "",
    options: list[str] | None = None,
) -> str:
    """Memoized front of ``_classify_intent``: a pure function of its words.

    The ordered fill loop asks it for every field on every iteration
    (``_needs_processing`` / ``_operation_key``); measured live on Diehl it
    was the whole ~2.8 s pause between two answers of a 20-field form.
    """
    try:
        key = (label, context, kind, None if options is None else tuple(options))
        intent = _classify_intent_cached(key)
    except TypeError:  # unhashable input: classify without the cache
        intent = _classify_intent(label, context, kind=kind, options=options)
    # "Current Employer?" BESIDE A DATE IS THE NEIGHBOUR'S NAME. Ryanair's "To
    # Date", "From Date" and "Type of Business" were overwritten with "Not
    # currently employed" (2026-12-12).
    if intent in {"CURRENT_COMPANY", "CURRENT_JOB_TITLE"} and context and re.search(
            r"(?i)\bdate\b|\btype of business\b|\bindustry\b|^\W*(?:from|to|start|end)\b", str(label or "")) \
            and not re.search(r"(?i)\b(?:company|employer|job|title|position|role)\b", str(label or "")):
        return _classify_intent(label, "", kind=kind, options=options)
    # WHAT THE QUESTION SETS ASIDE IS NOT ITS SUBJECT. Kairos: "Other than time off for reasons
    # related to your religion, a disability, or a medical condition, are there any days ... you
    # are unavailable to work?" got a disability answer (2026-12-28).
    if intent == "SENSITIVE_MANUAL":
        aside = re.match(
            r"(?i)\W*(?:other than|apart from|aside from|except for|excluding|outside of)\b.{0,160}"
            r"\b(?:religio\w*|disabilit\w*|medical\w*)\b[^,?]*,\s*(?=(?:are|is|do|does|will|would|can|what|when)\b)", str(label or ""))
        if aside:
            return classify_intent(str(label)[aside.end():], "", kind=kind, options=options)
    # "BY TYPING MY NAME BELOW, I ACKNOWLEDGE ..." IS SIGNED WITH THE NAME, whatever law the
    # paragraph above explains. CDW's export-control notice got "No" (2026-12-28).
    if str(kind or "").casefold() in {"", "text", "textarea"} and not options and re.search(
            r"(?i)\bby (?:typing|entering|writing|signing) (?:my|your) (?:full |legal |first and last )*name\b", str(label or "")):
        return "PROFILE_FULL_NAME"
    # TEXT MESSAGES ARE NOT KEEPING ONE'S DETAILS ON FILE. Leidos: "consent to being contacted
    # by text/SMS about this or other opportunities" went Yes beside the e-mail one (2026-12-28).
    if intent == "FUTURE_OPPORTUNITIES_CONSENT" and re.search(
            r"(?i)\b(?:by|via|through|receive) (?:text\b|sms\b|whatsapp\b)", str(label or "")) \
            and not re.search(r"(?i)\be-?mail\b", str(label or "")):
        return "MARKETING_CONSENT"
    # 'If "Other", please specify.' BELONGS TO THE QUESTION ABOVE IT. Under "sources you have
    # used to research KnowBe4" it took "Turkey" (2026-12-28).
    if intent == "RESIDENCE_COUNTRY_DETAIL" and not re.search(
            r"(?i)\b(?:country|nation\w*|citizen\w*|location|city|live|resid\w+)\b", str(label or "")):
        above = " | ".join(str(context or "").split(" | ")[:-1])
        if above and re.search(r"(?i)\b(?:how did you (?:hear|learn|find)|used to research|how well do you know us)\b", above) \
                and not re.search(r"(?i)\b(?:country|nation\w*|citizen\w*|location|live|resid\w+)\b", above):
            return "REFERRAL_SOURCE"
    # "Your key skills" BESIDE "Place of residence (Country)" IS SKILLS. Jit
    # Team's skill list was searched for the country and "Turkey" left the
    # chip "R" (2026-12-19).
    if intent in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY", "CURRENT_LOCATION", "LOCATION_CITY"} \
            and re.search(r"(?i)\b(?:skills?|specialit?[sz]ations?|technolog(?:y|ies)|tools|competenc\w+|umiejętności|kenntnisse)\b", str(label or "")) \
            and not re.search(r"(?i)\b(?:country|nation\w*|citizen\w*|location|city|live|based|resid\w+)\b", str(label or "")):
        return _classify_intent(label, "", kind=kind, options=options)
    # "DATA CONSENT" UNDER THE EEO BLOCK IS A CONSENT. Ashby's system field
    # ("Do you agree to allow Runpod to contact you about job opportunities for
    # up to 2 years?", I agree / No) took the race/veteran words beside it and
    # stopped the job as a sensitive fact (2026-12-22).
    if intent in {"SENSITIVE_MANUAL", "VOLUNTARY_DEMOGRAPHICS", "UNKNOWN"} and re.fullmatch(
            r"(?i)[\s*]*(?:data|privacy|gdpr|data (?:privacy|processing|retention|protection)) consent[\s*:]*", str(label or "")):
        return "APPLICATION_PRIVACY_CONSENT"
    # "IF YOU HAVE RELATIVES HERE / IF YOU WORK HERE, LIST ..." is the detail of
    # something that is not so: N/A when required, else left empty. The relatives
    # box got the applicant's own name, the employee box a past job as current.
    if not options and re.match(
        r"(?i)[\s*]*if you (?:(?:currently )?have (?:any |a )?(?:close |immediate )?(?:relatives?|family members?)\b"
        r"|are (?:currently|presently|already) (?:working (?:for|at|with)|employed (?:by|at|with)|an? employee of)\b)"
        r".{0,160}\b(?:list|provide|state|specify|name|mention|indicate|enter|give)\b", str(label or "")
    ) and not re.search(r"(?i)government|politic|public official|elsewhere|another|\b(?:your|a) (?:current )?(?:company|employer)\b", str(label or "")):
        return "FORMER_EMPLOYEE_DETAIL"
    # A RELATIVE AT THE COMPANY IS ASKED IN THE FIRST SENTENCE. The definition
    # under it ("Personal Relationship refers to any ... sexual relationship")
    # made it a sensitive fact and stopped the job (Metrolinx, 2026-12-25).
    asked, mark, _ = str(label or "").partition("?")
    if mark and intent in {"SENSITIVE_MANUAL", "VOLUNTARY_DEMOGRAPHICS"} and re.search(
        r"(?i)\b(?:family members?|relatives?|personal relationship|related to)\b.{0,80}\b(?:employees?|employed|staff|works? (?:for|at))\b",
        asked,
    ) and not re.search(r"(?i)government|politic|public official", asked):
        return "UNKNOWN"
    # A RATE'S TYPE IS ITS PERIOD. "Rate type (hourly / daily / monthly)" went
    # to the model, which sent a monthly 16800 as "Daily" (Jit, 2026-12-19).
    if intent == "UNKNOWN" and re.match(r"(?i)[\s*]*(?:rate|salary|pay|compensation|remuneration) (?:type|period|basis|frequency)\b", str(label or "")):
        return "SALARY_FREQUENCY"
    # "I AGREE TO SHARE MY GENDER DATA" IS A CONSENT, NOT A GENDER. Ubisoft's
    # required tick box was given "Male" and the application stopped
    # (2026-12-12). The verb that opens the sentence decides, not its topic.
    if intent == "VOLUNTARY_DEMOGRAPHICS" and not options and str(kind or "").casefold() in {"", "checkbox"} \
            and re.match(r"(?i)[\s*]*(?:yes,?\s+)?i (?:hereby )?(?:agree|consent|accept|authori[sz]e|allow|give (?:my )?consent)\b.{0,160}\b(?:data|information|responses|answers)\b",
                         str(label or "")):
        return "APPLICATION_PRIVACY_CONSENT"
    # "Which internal employee recommended you? Enter the first and last name"
    # is long, so it took the lexicon branch and came back UNKNOWN; the name
    # rules then typed their own surname as the referrer (Schwarz, 2026-12-20).
    if intent == "UNKNOWN" and str(kind or "").casefold() not in {"radio", "checkbox", "checkbox_group"} \
            and re.search(r"(?i)\b(?:who|which|name of the|name of)\b.{0,40}\b(?:recommended|referred) you\b", str(label or "")):
        return "EMPLOYEE_REFERRAL_DETAIL"
    if intent == "UNKNOWN" and re.search(r"(?i)\bhow many hours (?:a|per|each) week\b|\bhours (?:a|per) week (?:can|are|would|could) you\b", str(label or "")):
        return "WEEKLY_AVAILABILITY_HOURS"
    # A PARSED SKILL ROW'S "TYPE" (Cornerstone: "Skill - Advanced /
    # Intermediate / Beginner / Certification / License"). medmix parsed the
    # CV into 130 rows; one model call each would never finish (2026-11-22).
    if options and normalize_text(str(label or "")).strip(" *") in {"type", "level", "skill type", "proficiency"}:
        rows = [normalize_text(str(o)) for o in options]
        if any(r.startswith("skill") and "intermediate" in r for r in rows) and any("certif" in r for r in rows):
            return "SKILL_ROW_LEVEL"
    own_words = normalize_text(str(label or ""))
    # THE PRODUCT ASKED ABOUT IS NOT WHERE THE JOB WAS SEEN. "Which
    # observability platform(s) have you used extensively?" was sent
    # "LinkedIn" (Rent The Runway, 2026-12-23).
    if intent == "REFERRAL_SOURCE" and re.search(
            r"\b(?:have you (?:used|worked|managed|administered|operated)|experienced? (?:with|in)|do you use|proficient)\b", own_words) \
            and not re.search(r"\b(?:hear|heard|find|found|learn|job board|vacancy|position|posting|advert\w*|apply|applied)\b", own_words):
        return "UNKNOWN"
    # A PAST JOB'S DATE IS NOT WHEN HE CAN START. "Previous Yale employment
    # start date" was sent as today (2026-12-25).
    if intent in {"START_AVAILABILITY", "NOTICE_PERIOD"} and re.search(
            r"\b(?:previous|prior|former|past|last)\b.{0,60}\b(?:employment|job|position|assignment|service)\b", own_words) \
            and not re.search(r"\b(?:you|available|availability|earliest)\b", own_words):
        return "UNKNOWN"
    # "What date are you available?" took the last job's start date from the
    # row beside it (Dolce&Gabbana, 2026-12-22).
    if intent == "UNKNOWN" and re.match(r"(?:what|which) dates? (?:are|would|will) you (?:be )?available\b", own_words):
        return "START_AVAILABILITY"
    # "WHERE ARE YOU LOCATED AND ARE YOU AVAILABLE TO WORK FROM OUR OFFICE 5
    # DAYS A WEEK?" asks two things; a free-text box got only "Istanbul"
    # (Dyflexis, 2026-11-20). The model answers both in a sentence.
    if intent == "CURRENT_LOCATION" and not options and str(kind or "").casefold() in {"", "text", "textarea"} \
            and re.search(r"(?i)\band (?:are|can|would|will|do|could|is) you\b|\bwilling to relocate\b|\bopen to relocat",
                          str(label or "")):
        return "UNKNOWN"
    # A LEGAL MEANING IS NEVER BORROWED BY A BOX THAT NAMES SOMETHING ELSE.
    # SpaceX (Greenhouse): "Full Legal Name", "Google Scholar" and "Your
    # Location" took VISA_SPONSORSHIP from a neighbouring question in their
    # context and the policy wrote "Yes" into all three. A legal intent must
    # be readable from the control's own label.
    bare_choice = normalize_text(str(label or "")).strip(" *") in {
        "", "yes", "no", "ja", "nein", "evet", "hayir", "oui", "non", "si", "sim", "nao", "tak", "nie", "true", "false",
    }
    # STARK: "Current Address", "Place of Birth" (and G+D's "Academic Title")
    # took WILLING_TO_RELOCATE from "Are you open to relocating?" beside them
    # and got "Yes" (2026-10-29).
    borrowed_relocation = intent == "WILLING_TO_RELOCATE" and not re.search(
        r"(?i)relocat|move|moving|umzug|umzieh|verhuiz|demenag|trasfer|tasin|travel|commut|on.?site|office",
        normalize_text(str(label or "")),
    )
    # "Why Banqsoft?" and "How many years ... fiber deployment?" took WORK_MODE
    # from a hybrid question nearby and got "Yes" (2026-11-03).
    borrowed_mode = intent == "WORK_MODE" and not re.search(
        r"(?i)hybrid|remote|on.?site|office|home|in person|presence|presencial|buro|kantoor|work mode|working model|location",
        normalize_text(str(label or "")),
    )
    # FxPro: "Telegram" took START_AVAILABILITY from "When are you available to
    # start?" below it and was typed "Immediately" (2026-11-05). A box that
    # names something of its own keeps its own meaning; only a placeholder
    # label ("Your answer", "Please specify") borrows from its context.
    own_label = normalize_text(str(label or "")).strip(" *:")
    placeholder = own_label in {
        "", "answer", "your answer", "response", "your response", "please specify", "specify", "details",
        "comment", "comments", "select", "select an option", "please select", "choose", "choose an option",
        "text", "value", "other", "if other please specify", "if yes please specify", "please explain", "explain",
    }
    borrowed_fact = bool(context) and not placeholder and not bare_choice and (
        (intent in {"START_AVAILABILITY", "NOTICE_PERIOD"} and not re.search(
            r"(?i)start|availab|join|notice|begin|commenc|eintritt|beginn|verfugbar|date|when|period|kundig|opzeg|preavis|"
            r"aloit|ingres|incorpor|inicio|disponib|termin|month|week", own_label))
        or (intent == "SALARY_EXPECTATION" and not re.search(
            r"(?i)salar|pay|compens|wage|gehalt|remunera|expect|loon|salaire|stipend|rate|ctc|package|income|"
            r"eur|usd|gbp|chf|pln|amount|gross|net|brutto|annual|monthly|wynagrodz|palk|lon\b|maas|ucret", own_label))
    )
    if (intent in _LEGAL_FAMILY or borrowed_relocation or borrowed_mode or borrowed_fact) and context and not bare_choice and not re.search(
        r"(?i)visa|sponsor|permit|authori[sz]|eligib|citizen|right to work|work in|legally|nationalit|"
        r"residen|green card|immigration|arbeitserlaubnis|aufenthalt|vize|izin|calisma",
        normalize_text(str(label or "")),
    ):
        try:
            intent = _classify_intent_cached((label, "", kind, None if options is None else tuple(options)))
        except TypeError:
            intent = _classify_intent(label, "", kind=kind, options=options)
    # THE ASKED SENTENCE DECIDES A LEGAL QUESTION. "Are you authorized to work
    # in the job's location? We will sponsor your VISA if it's needed" read
    # as VISA_SPONSORSHIP (the note), so a prefilled "Yes" stood as a claim
    # of a Spanish work permit. The sentence ending in "?" is the question.
    if intent in _LEGAL_FAMILY and "?" in str(label or "").rstrip("? ").rstrip():
        head = str(label).split("?", 1)[0] + "?"
        try:
            head_intent = _classify_intent_cached((head, context, kind, None if options is None else tuple(options)))
        except TypeError:
            head_intent = _classify_intent(head, context, kind=kind, options=options)
        if head_intent in _LEGAL_FAMILY and head_intent != intent:
            intent = head_intent
    # "Desired Salary Type" [Hourly, Yearly] asks the period, not a figure;
    # it cost two model timeouts (Paylocity, 2026-12-25).
    if intent == "SALARY_EXPECTATION" and options and re.fullmatch(
        r"(?:desired |expected |preferred )?(?:salary|pay|compensation|wage|rate) (?:type|period|basis)(?: required)?",
        normalize_text(str(label or "")).strip(" *:()"),
    ) and any(normalize_text(str(o)) in {"yearly", "annual", "annually", "year", "per year"} for o in options):
        intent = "SALARY_FREQUENCY"
    # "any IT Certifications and/or professional education in Computer Science":
    # the degree alone makes it true (MGM was told No, 2026-12-26). "A CCNA AND a
    # degree" is not: the certificate is missing.
    asked = normalize_text(str(label or ""))
    if intent == "UNKNOWN" and options and re.search(
            r"\bcertifications?(?: and)?(?: ?/ ?| )or (?:\w+ ){0,2}(?:education|degree|training) in (?:computer|information technology|it\b|a related)"
            r"|\b(?:education|degree)(?: \w+){0,6}(?: and)?(?: ?/ ?| )or (?:\w+ ){0,2}certifications?\b(?=.*\b(?:computer|information technology|it)\b)"
            r"|\bdegree in (?:computer|information technology|it)\b.{0,60}\bor (?:\w+ ){0,3}certifications?\b", asked):
        intent = "IT_EDUCATION_TRAINING"
    elif intent == "IT_EDUCATION_TRAINING" and re.search(r"\bcertifi\w+ (?:and|as well as|plus) (?!/)|\band (?:an? |active |valid ){0,2}(?:\w+ ){0,2}certification\b", asked):
        intent = "UNKNOWN"
    # "Based on ... your relevant experience, what annual base salary range are you
    # targeting?" asks for the pay (IDT was offered "2900", 2026-12-26).
    if intent == "EXPERIENCE_YEARS" and not options and re.search(
            r"\bwhat\b(?: (?!experience|knowledge|skills?)\w+){0,4} (?:salary|compensation|pay)(?: range| rate| expectations?)?\b(?! grade)", normalize_text(str(label or ""))) \
            and not re.search(r"\bhow many\b|\byears?\b", normalize_text(str(label or ""))):
        intent = "SALARY_EXPECTATION"
    # THE FIRST SENTENCE ASKS, THE LAST ONE INVITES. Saab: "Please provide us
    # with your desired gross annual salary. ... You may also include any
    # additional comments" was ADDITIONAL_INFORMATION and 2900 was typed.
    if intent in {"ADDITIONAL_INFORMATION", "UNKNOWN"}:
        first = re.split(r"(?<=[.!?])\s+", str(label or "").strip())[0]
        if first and first != str(label or "").strip() and re.search(
            r"\b(salary|compensation|gehalt|gehaltsvorstellung|salaire|salario|stipendio|wynagrodzeni\w*|loon)\b",
            normalize_text(first),
        ):
            intent = "SALARY_EXPECTATION"
    # ...AND AN AGE QUESTION AFTER A LEGAL PREAMBLE IS AN AGE QUESTION.
    # Accenture: "...confirm that they are legally entitled to work. Are you
    # at least 18 years of age?" was WORK_AUTHORIZATION and three
    # applications said No (under 18).
    if intent in _LEGAL_FAMILY:
        asked = [s for s in re.split(r"(?<=[.!?])\s+", str(label or "")) if s.strip().endswith("?")]
        if asked and _LEGAL_AGE_RX.search(normalize_text(asked[-1])) and not _UNDER_AGE_FOLLOWUP_RX.search(normalize_text(asked[-1])):
            intent = "LEGAL_AGE"
    # A LANGUAGE NAMED OVER A LEVEL SCALE IS A LEVEL QUESTION, in whatever
    # language the form asks it ("¿Cuál es tu nivel de inglés?").
    if intent == "UNKNOWN" and options and language_key(label) and options_form_level_scale(options):
        return "LANGUAGE_PROFICIENCY"
    # ANOTHER PARTY'S CONTACT DETAIL IS NOT THE APPLICANT'S. "Company Phone
    # Number" / "Company Website" in a Paylocity work-history row were
    # PROFILE_PHONE / PROFILE_WEBSITE, and the applicant's own number and
    # GitHub went into the employer's boxes.
    own_label = normalize_text(label)
    # Only a box the applicant TYPES into holds a contact detail; a choice
    # list naming "Company website" is a referral-source question.
    typed_box = str(kind or "").casefold() in {"", "text", "email", "tel", "url", "textarea"}
    if typed_box and not options and _OTHER_PARTY_RX.search(own_label) and (
        intent in _OWN_CONTACT_INTENTS
        or (intent == "UNKNOWN" and re.search(
            r"\b(website|web site|url|homepage|phone|telephone|fax|e ?mail|address)\b", own_label
        ))
    ):
        return "OTHER_PARTY_CONTACT"
    # "Please provide three (3) professional references." without a word about
    # phones is the same request (CareDx looped on it, 2026-12-26).
    # "...their name and phone number" at its end does not make it his own phone.
    if str(kind or "").casefold() == "textarea" and not options and (intent == "UNKNOWN" or intent.startswith("PROFILE_")) and re.match(
            r"(?:please )?(?:provide|list|give|enter|include|add)\b.{0,30}\b(?:references\b(?! (?:to|number|code|id)\b)"
            r"|(?:persons|people|individuals)\b.{0,30}\bwe may contact\b)", own_label):
        return "OTHER_PARTY_CONTACT"
    return intent


_LEGAL_FAMILY = {
    "WORK_AUTHORIZATION", "VISA_SPONSORSHIP", "CITIZENSHIP_REQUIREMENT", "EU_WORK_AUTHORIZATION",
    "WORK_PERMIT", "RIGHT_TO_WORK",
}

_OWN_CONTACT_INTENTS = {
    "PROFILE_PHONE", "PROFILE_EMAIL", "PROFILE_WEBSITE", "PROFILE_LINKEDIN", "PROFILE_LINKEDIN_URL",
    "PROFILE_ADDRESS", "PROFILE_STREET_ADDRESS", "PROFILE_POSTAL_CODE",
    "PROFILE_FULL_NAME", "PROFILE_FIRST_NAME", "PROFILE_LAST_NAME",
}
_OTHER_PARTY_RX = re.compile(
    r"\b(company|employer|organi[sz]ation|firm|school|university|institution|college|"
    r"reference|referee|supervisor|manager|emergency|recruiter|arbeitgeber|firma|"
    r"unternehmen|werkgever|bedrijf|empresa|entreprise|sirket|isveren)"
)


_READ_ACK_RX = re.compile(
    r"^(?:yes,?\s+)?(?:i\s+(?:have\s+)?(?:read\s+and\s+(?:understood|understand|accept(?:ed)?|agree)"
    r"|read\s*(?:&|and)\s*understood|acknowledge(?:\s+(?:this|the\s+above))?|understand(?:\s+(?:this|the\s+above))?)"
    # OpenAI: "I confirm I have read the above."
    r"|i\s+confirm\s+(?:that\s+)?i\s+have\s+read(?:\s+and\s+(?:understood|understand|accept(?:ed)?|agree))?"
    r"(?:\s+(?:the|this)\s+above)?"
    r"|read\s+and\s+understood|gelesen\s+und\s+verstanden|ich\s+habe\s+(?:es\s+)?gelesen\s+und\s+verstanden"
    r"|gelezen\s+en\s+begrepen|lu\s+et\s+compris|j\s*ai\s+lu\s+et\s+compris|leido\s+y\s+entendido"
    r"|letto\s+e\s+compreso|lido\s+e\s+compreendido|okudum(?:\s+ve)?\s+anladim|okudum\s+anladim)"
    # What was read, named after it (Saab: "Yes, I have read and understood
    # the information above").
    r"(?:\s+(?:the|this)\s+(?:above\s+)?(?:information|notice|statement|text|privacy\s+notice)"
    r"(?:\s+(?:above|below))?)?"
    r"\s*[.!]?$"
)


def _is_read_acknowledgement(own: str) -> bool:
    """The label is only "I read and understood" (any language), nothing else."""
    return bool(_READ_ACK_RX.match(normalize_text(own).replace("*", "").strip()))


@lru_cache(maxsize=8192)
def _consent_intent(text: str) -> str:
    """Which consent a sentence asks for, or ""."""
    if _contains_any(text, (
        "retain your data", "keep your data", "future opportunities", "future roles",
        "future vacancies", "talent pool", "candidate pool", "for 12 months", "up to 12 months",
        "bewaren voor toekomstige", "toekomstige vacatures",
        # Sharing the application inside the employer's group for its other
        # openings (Fielmann: "provision of your personal data ... in the entire
        # Fielmann Group"; German tenants "Unternehmensgruppe").
        "provision of your personal data", "data being provided", "entire group",
        "within the group", "group companies", "unternehmensgruppe",
        "bereitstellung ihrer personenbezogenen daten", "bereitstellung ihrer daten",
        "bereitstellung deiner personenbezogenen daten", "bereitstellung deiner daten",
        "andere passende stellen", "andere passende stellenausschreibungen",
        # Oracle: "I agree to receive updates about new job opportunities."
        "new job opportunities", "job alerts",
        # Thales: "I want to be considered for other Job Opportunities."
        "other job opportunities", "alternative opportunities",
        # Polish GDPR wording (Cloudica/elevato): "... for the purposes of
        # future recruitment processes"; the model skipped it as optional.
        "future recruitment", "future recruiting", "przyszlych rekrutacji",
        # Sony / EirGrid (2026-10-16): "considered for other roles",
        # "considered for similar future positions".
        "considered for other roles", "considered for other positions",
        "similar future positions", "future positions", "similar positions",
        "przyszłych rekrutacji", "przyszlych procesow rekrutacyjnych",
        # Leidos (Workday): "consent to being contacted by email about this or
        # other opportunities" -- required, left to the model, job dropped.
        "this or other opportunities", "about other opportunities",
        # ASML (Workday): "join the ASML Global Talent Community ... retaining
        # your profile details for 12 months" -- required Yes/No, sieved out.
        "talent community", "talent pool", "talent network", "candidate pool",
    )):
        return "FUTURE_OPPORTUNITIES_CONSENT"

    # Cisco (Phenom): bare opt-ins "Send SMS" / "Send Emails" / "Send WhatsApp"
    # under a communication-preferences block; a model ticked all three.
    if re.match(r"^\W*(?:send|receive|allow|get)\s+(?:me\s+)?(?:sms|texts?|text messages?|e-?mails?|whatsapp|push notifications?)\W*$", text):
        return "MARKETING_CONSENT"
    # Cpl: "I would like to receive other relevant Cpl communications in
    # future." (required Yes/No) -- a model said Yes.
    # ("... agree to receiving text and email communications": Workday)
    if re.search(r"\b(?:like|wish|want|agree|consent)\s+to\s+receiv(?:e|ing)\b.{0,60}\b(?:communications?|messages?|updates|news|information|emails?)\b", text) and not re.search(r"\b(?:application|status|interview)\b", text):
        return "MARKETING_CONSENT"
    if _contains_any(text, (
        "marketing", "newsletter", "mailing list", "promotional", "promotions", "commercial email",
        "offers and news", "product updates", "marketing communications",
        # Oracle: "I agree to receive Recruiting Campaigns" -- AI ticked it.
        "recruiting campaign", "recruitment campaign",
        # Thales: "I consent to receive update messages by email."
        "update messages", "updates by email", "messages by email",
        # Capgemini (SuccessFactors): "sharing communications about
        # recruitment events and webinars" -- ticked by the model.
        "webinar", "webinars", "recruitment events", "hiring events", "career events",
        # Taleo (Scripps), ticked by default: "Send an email notification
        # whenever a new position matching this profile is posted."
        "email notification whenever", "new position matching", "positions matching my profile",
        "notify me of new", "notify me when new", "job posting notification",
        # Microsoft sign-up: both ticked by the model as "communications".
        "receive electronic communications", "electronic communications from",
        "email notifications when new jobs", "new jobs open that match", "jobs open that match my profile",
        "direct outreach from recruiters", "updates about events",
        # Siemens: "Interested in Siemens communications / news" was ticked Yes.
        "communications / news", "communications and news", "news and communications", "interested in news",
        # UniCredit: "... happy to participate in a survey" -- optional, ticked.
        "participate in a survey", "take part in a survey", "participate in surveys", "candidate survey",
        "feedback survey", "research study", "user research",
        # Stripe: "Do you opt-in to receive WhatsApp messages from Stripe
        # Recruiting?" went Yes from a saved answer (2026-11-13). A messaging
        # opt-in is optional unless the form makes the box required.
        "whatsapp messages", "messages via whatsapp", "via whatsapp", "by whatsapp", "on whatsapp",
        "text me updates", "text me about", "sms or whatsapp", "whatsapp or sms", "sms messages", "text messages", "via sms", "by sms",
        # 2026-11-15/16 runs, all sent Yes by a model: Capgemini "contacted via
        # WhatsApp", Qoria/Trane "text message updates" / "communication via
        # text", Oracle "Use SMS for communication", In The Pocket "stay
        # informed about our events", P&G "share my personal information with
        # its advertising partners".
        "contacted via whatsapp", "contacted by whatsapp", "text message", "communication via text",
        "communications via text", "via text message", "sms for communication", "use sms",
        "advertising partners", "advertising purposes", "informed about our events", "stay informed about",
    )):
        return "MARKETING_CONSENT"

    if _contains_any(text, (
        "privacy policy", "privacy notice", "data processing", "processing my personal data",
        "candidate privacy", "application privacy", "agree to the privacy", "consent to processing",
        "terms and conditions", "terms conditions", "terms of use", "nutzungsbedingungen",
        "conditions generales", "conditions d utilisation",
        "privacy beleid", "privacyverklaring", "datenschutzerklarung", "datenschutzerklärung",
        "verarbeitung meiner personenbezogenen daten", "kvkk", "kisisel verilerin", "kişisel verilerin",
        # 2026-10-16 night run: intive, Stema, Akademiska Hus, Honeywell
        # stopped on these required boxes once the models were out of quota.
        "processing your personal data", "processing of your personal data",
        "processing of personal data", "personal data provided",
        "privacy information", "termini e condizioni", "accetto i termini",
        "trattamento dei dati", "tratamiento de datos", "samtycker", "information hanteras",
        "behandling av personuppgifter", "behandling af personoplysninger",
        # 2026-10-29 night: Brembo "information notice on personal data
        # protection", Ilkari "Allow us to process your personal information".
        "personal data protection", "data protection notice", "information notice",
        "process your personal information", "processing of your personal information",
        "process my personal information", "processing your personal information",
        # VICTUS Networks (Workable): "... may use and process your personal
        # data for purposes related to your registration of interest ...".
        "process your personal data", "process my personal data",
    )) and not _contains_any(text, ("marketing", "newsletter", "future opportunities", "talent pool")):
        return "APPLICATION_PRIVACY_CONSENT"
    # The applicant's own attestation: "I hereby declare that the foregoing
    # information is true and complete..." (Husky) went to a quota-less model
    # and the required box stopped the application.
    if (_contains_any(text, (
        "true and complete", "true and correct", "true complete and correct",
        "true accurate and complete", "accurate and complete", "complete and accurate",
        "hereby declare", "hereby certify", "hereby confirm that the information",
        "certify that the information", "information provided is true",
        "information i have provided is", "false statement", "falsification",
        "wahrheitsgemass", "wahrheitsgemaess", "naar waarheid",
    )) or re.search(
        # "Do you confirm that the information provided regarding your
        # eligibility ... is accurate and can be verified" (ndd, 2026-11-11)
        # read as WORK_AUTHORIZATION and went out No.
        r"\b(?:confirm|certify|declare|attest)\w*\b.{0,15}\binformation\b.{0,120}\bis (?:accurate|true|correct|complete)\b", text
    )) and not re.search(r"\b(?:ai|artificial intelligence|chatgpt|gpt|generative)\b", text):
        # A statement about AI use is the applicant's own (answer_selection).
        return "APPLICATION_PRIVACY_CONSENT"
    return ""


# THE CACHE BELONGS HERE. ad99465 inserted `_consent_intent` between this
# decorator and its function, so the memo moved to the helper and the ordered
# loop re-classified every field on every rescan again (Lever, 12 fields:
# 610 classifications, ~40% of the wall clock between answers).
@lru_cache(maxsize=8192)
def _classify_intent_cached(key: tuple) -> str:
    label, context, kind, options = key
    return _classify_intent(
        label, context, kind=kind, options=None if options is None else list(options),
    )


def _shape_allows(intent: str, kind: str) -> str:
    """A tick box is never an identity input, whichever table named it.

    `_own_profile_intent` already refuses PROFILE_* for choice controls; the
    lexicon did not. Michael Page's "Ich habe keine deutsche Postleitzahl."
    checkbox came back PROFILE_POSTAL_CODE, the planner typed 34000 into it,
    and the semantic guard then rejected two correct "true" answers as not
    looking like a postal code -- 40 s of provider calls for one tick.
    """
    if str(intent or "").startswith("PROFILE_") and _norm_kind(kind) in {
        "checkbox", "radio", "checkbox_group",
    }:
        return ""
    return intent or ""


def _classify_intent(
    label: str,
    context: str = "",
    *,
    kind: str = "",
    options: list[str] | None = None,
) -> str:
    """Return a stable semantic intent for common application questions.

    Ordering matters: specific legal/conditional meanings are classified before
    generic ``country`` and ``company`` matches.
    """
    own = _text(label)
    text = _text(label, context)
    # THE PARENTHESIS IS A NOTE. Ørsted: "Nationality (Not applicable for US
    # based roles, please choose “Prefer not to say” below)" fell to the long-
    # label guard; a model followed the note and chose "Prefer not to say"
    # for an applicant from Türkiye (2026-11-28).
    if re.match(r"^\W*(?:your\s+)?nationalit(?:y|ies)\s*(?:[(:\-–]|$)", str(label or "").strip(), re.I):
        return "NATIONALITY"
    # A BARE "Yes" TICK IS ANSWERED BY ITS OWN SENTENCE, the first segment of
    # its context. UniCredit's survey opt-in ("... participate in a survey |
    # Joining the Talent Community ...") was read as the talent-pool consent
    # beside it and ticked (2026-11-11).
    if own.strip(" *:.") in {"yes", "ja", "oui", "si", "sim", "tak", "evet"} and " | " in str(context or ""):
        text = _text(label, str(context).split(" | ", 1)[0])

    # AN ATTESTATION THAT MENTIONS ELIGIBILITY IS STILL AN ATTESTATION: "Do you
    # confirm that the information provided regarding your eligibility and
    # legal right to work in Italy is accurate" went out No (ndd, 2026-11-11).
    if re.search(r"\b(?:confirm|certify|declare|attest)\w*\b.{0,15}\binformation\b.{0,120}\bis (?:accurate|true|correct|complete)\b", own):
        return "APPLICATION_PRIVACY_CONSENT"
    # AN AGE BRACKET IS THE BIRTH DATE, WHATEVER CLAUSE LEADS IN. ASML's "If you
    # require a work permit, can you specify if you are under 30 years or above
    # 30 years old?" (Dutch HSM threshold) was read as sponsorship and left to
    # the person (2026-11-28); its rows "Under 30" / "Above 30" are ages.
    if re.search(r"\b(?:under|below|above|over|younger than|older than)\s+\d{2}\s*(?:years?|yrs?)?\b.{0,60}\b(?:years? old|of age|old)\b", own) \
            and sum(bool(re.search(r"\d", str(o))) for o in options or []) >= 2:
        return "AGE_RANGE"
    # THE COUNTRY HE APPLIES TO is the role's (Acronis, 2026-11-12).
    # "Which country are you currently LOCATED in?" is where HE is (Emirates
    # went out "United Arab Emirates", 2026-11-19): "located" names the role's
    # country only when the role is the subject.
    if re.search(r"\b(?:which|what) country (?:are you|do you)\b.{0,20}\b(?:apply|applying)\b", own) \
            or re.search(r"\b(?:which|what) country is the (?:role|position|job)\b.{0,20}\b(?:apply|applying|located|based)\b", own) \
            or (re.search(r"\bcountry (?:you are|you re) applying (?:to|for|in)\b", own)
                # "annual compensation expectation ... in the currency of the
                # country you are applying to" is the pay question (TD SYNNEX,
                # 2026-12-20: "Canada" went into a number box).
                # "Are you legally authorized to work in the country you are
                # applying to?" is about them, not a request to name a country.
                and not re.search(r"\b(?:are|do|will|would|have|can|could) you\b.{0,120}\bcountry (?:you are|you re) applying\b"
                                  r"|\b(?:authori[sz]\w*|permit|visa|sponsor\w*|eligib\w*|right to work|citizen\w*|notice|relocat\w*)\b", own)
                and not re.search(r"\b(?:salar\w*|compensation|remuneration|pay|wage\w*|currency|rate)\b", own)) \
            or re.search(r"\bcountr(?:y|ies)\b.{0,30}\b(?:anticipate|expect|plan|intend)\w* (?:to )?(?:work\w*|be working)\b.{0,40}\b(?:role|position|job)\b", own):
        return "APPLYING_COUNTRY"
    # A TIME-ZONE QUESTION IS ARITHMETIC, not residence (YGO, 2026-11-12).
    if re.search(r"\btime ?zones?\b|\bzeitzone\b|\bfuseau horaire\b", own):
        return "TIMEZONE_OVERLAP"
    # A BARE "I affirm" TICK affirms the statement printed above it (Swiss Re:
    # "I confirm that the information ... is accurate"); the model answered
    # it "LinkedIn" (2026-11-12).
    if _norm_kind(kind) == "checkbox" and re.fullmatch(
        r"\W*i (?:affirm|confirm|certify|acknowledge|declare|attest|agree|accept)\W*", own
    ):
        return "APPLICATION_PRIVACY_CONSENT"

    # THE SALARY'S COMPANIONS ARE NOT THE SALARY. Xebia's "Please specify if the
    # given salary is in net or gross value", "... provided hourly or monthly"
    # and "Currency of the salary expectations" each got "146250 PLN"; Nordea's
    # "Specify the currency" got TRY beside a PLN figure (2026-11-11).
    # ...but "What are your salary expectations? (please specify gross or net)"
    # asks the amount; "Gross" alone went out (Veepee, 2026-11-12).
    asks_amount = bool(re.search(
        r"\b(?:what (?:are|is|would be) your|how much|desired|expected|expect\w*)\b[^?]{0,60}"
        r"\b(?:salary|pay|compensation|remuneration|rate|expectation\w*)", own))
    if not asks_amount and re.search(r"\b(?:net or gross|gross or net|brutto (?:oder|or|czy) netto|netto (?:oder|or|czy) brutto)\b", own):
        return "SALARY_GROSS_NET"
    if not asks_amount and re.search(r"\b(?:hourly|daily|monthly|yearly|annual(?:ly)?|per hour|per month|per year)\s+or\s+(?:hourly|daily|monthly|yearly|annual(?:ly)?|per hour|per month|per year)\b", own) \
            and re.search(r"\b(?:salary|pay|rate|compensation|remuneration|expectation\w*|wage)\b", own):
        return "SALARY_FREQUENCY"
    # "What is your local currency?" heads the salary box below it: TRY over 110000 read
    # as 110,000 lira a year (Harrison.ai, 2026-12-28).
    if re.match(r"^\W*(?:please\s+)?(?:specify|select|choose|enter|indicate)?\s*(?:the\s+|your\s+)?currency\b", own) \
            or re.search(r"\b(?:which|what|in which|in what) currency\b|\bwhat is your (?:local|preferred) currency\b", own):
        return "SALARY_CURRENCY"

    # "In which country do you plan to be based?" asks it before its list is
    # read (Bending Spoons); unclassified, the model answered "Türkiye" and no
    # row (Italy / UK / Spain / Poland) matched.
    if re.search(r"\b(?:plan(?:ning)? to be based|where (?:will|would) you be based|"
                 r"country will you work from)\b", own):
        return "JOB_LOCATION_PREFERENCE"

    # REMOTE EXPERIENCE IS HIS HYBRID RECORD (user, 2026-11-20): NORTHWIND and
    # Contoso were hybrid. "How much experience do you have working
    # remotely?" went out "This would be my first remote role" (ResolveOps).
    if re.search(r"\bremote(?:ly)?\b(?! (?:access|management|support|desktop|tools?|monitoring|sites?|servers?|hands|administration))"
                 r"|\bhybrid (?:work\w*|role|model|setting|arrangement|schedule|position|job)\b|\bworking hybrid\b"
                 r"|\bfrom home\b|\bhome ?office\b|\bdistributed team\b|\btelework\w*", own) and not re.search(
            r"\b(?:infrastructure|cloud|bare metal|identity|data ?cent\w*)\b", own) and re.search(
            r"\b(?:experience|experienced|worked|working remotely before|have you (?:ever )?work\w*|"
            r"are you currently working|do you currently work|how long|years?)\b", own) and not re.search(
            r"\b(?:tools?|software|management (?:tools|controllers?)|ipmi|idrac|ilo|kvm|desktop support|remote access|"
            r"willing|open to|comfortable|able to|prefer|interested)\b", own):
        return "REMOTE_WORK_EXPERIENCE"
    # "How much paid work experience do you have?" (talentglade, eight forms)
    # named no years and a model picked "1-2 years" for three on record.
    if re.search(r"\bhow much (?:\w+ ){0,2}(?:work|working|professional|job) experience\b", own):
        return "EXPERIENCE_YEARS"
    # A YEARS QUESTION IS A YEARS QUESTION, whatever it is about: Nscale's "How
    # many years experience do you have in onsite fiber deployment?" read
    # "onsite" as WORK_MODE and "Yes" was sent (2026-11-03).
    if re.match(r"how many years\b.{0,30}\bexperience\b", own) and str(kind or "").casefold() in {"", "text", "textarea", "number"}:
        return "EXPERIENCE_YEARS"

    # TIME LIVED OUTSIDE A COUNTRY IS A RECORD, AND HIS IS ALL OF IT. Canadian
    # Nuclear Labs asked "Have you resided outside Canada for six months or
    # more in the last five years?" and the model answered No for an
    # applicant who has always lived in Türkiye.
    if re.search(r"\b(resided|reside|lived|living|live|residence|stayed)\b.{0,30}\boutside( of)?\b", own) and not re.search(
            # "If you live outside of the area, would you be willing to relocate?" asks about moving.
            r"\brelocat\w*|\bcommut\w*|\bwilling to\b|\bif you\b[^,?]{0,20}\b(?:reside|live|are living)\b", own):
        return "RESIDED_OUTSIDE"
    # LIVING THERE OR MOVING THERE is asked of the mover too: "are you actively
    # living in Vermont or planning to move here?" got a model's No (2026-12-27).
    if re.search(r"\b(?:liv(?:e|ing)|resid(?:e|ing|ent)|located|based)\b.{0,60}\bor\b.{0,40}"
                 r"\b(?:plan(?:ning)?|willing|able|open|prepared|ready|intend(?:ing)?|happy)\b.{0,12}\b(?:mov(?:e|ing)|relocat\w*)\b", own):
        return "WILLING_TO_RELOCATE"
    # IS THE JOB ABROAD? "...a role that is located in a different country
    # than your current residence?" is answered by the job's location.
    if re.search(r"\b(?:role|job|position|vacancy|opportunity)\b.{0,40}\b(?:in|from)\s+(?:a\s+)?(?:different|another)\s+country\s+"
                 r"(?:than|from|to)\s+(?:your|where you)", own):
        return "JOB_IN_OTHER_COUNTRY"
    # "Are you applying for a role located in the United States?" -- a model
    # said No for a job in Atlanta (BD, 2026-12-26).
    if JOB_IN_NAMED_COUNTRY_RX.match(str(label or "")):
        return "JOB_IN_OTHER_COUNTRY"
    # A RESIDENCE BOX NAMES A PLACE. meteocontrol's "Current Residence" took
    # the sponsorship question beside it and "Yes" was sent (2026-10-31).
    if own.strip(" :*") in {
        "current residence", "place of residence", "residence", "current place of residence",
        "wohnort", "aktueller wohnort", "woonplaats", "lieu de residence",
    } and _norm_kind(kind) in {"", "text", "textarea"}:
        return "CURRENT_LOCATION"
    # "Work Authorization Country" names a COUNTRY (where the applicant may work: Türkiye),
    # not a Yes/No; Wipro stopped on it as WORK_AUTHORIZATION (2026-10-31).
    if re.fullmatch(r"\W*(?:work authori[sz]ation country|country of work authori[sz]ation"
                    r"|country (?:where )?you are authori[sz]ed to work(?: in)?)\W*", own):
        return "CITIZENSHIP_COUNTRY"

    # A SIGNED DATE BOX FIRST. Astreya's NDA ends "please include these items:
    # Signature: Candidate Name: Date:"; the box labelled "Date:" took the
    # agreement's consent meaning and was answered "No".
    # The extractor names a signed-on date part from its id (Workday CC-305).
    if re.fullmatch(r"signature date \(?(?:month|day|year)\)?", own.strip(" :*")):
        return "SIGNATURE_DATE"
    # "Candidate eSignature Date": the model signed four days ahead and the
    # calendar refused it (City of Richmond, 2026-12-22).
    if re.fullmatch(r"(?:\w+ ){0,2}(?:e |electronic )?(?:e?signature|sign off|signed) date(?: is a required field)?", own.strip(" :*")):
        return "SIGNATURE_DATE"
    if own.strip(" :*") in {
        "date", "date signed", "signature date", "date of signature", "tarih", "datum", "fecha",
    } and str(kind or "").casefold() in {"", "text", "textarea", "date"} and _contains_any(text, (
        "signature", "sign below", "by signing", "certify", "candidate name",
        # HRMDirect's VEVRAA form: "Signed:" then "Date :"; the date was a
        # made-up 2026-05-20 (Sentar, 2026-11-25).
        "signed", "self identify", "self-identify", "self identification", "invitation to self",
    )):
        if _contains_any(text, ("candidate name", "full name", "print name")) and str(kind or "").casefold() != "date":
            return "SIGNATURE_BLOCK"
        return "SIGNATURE_DATE"

    # Greenhouse calls the phone-prefix picker simply Country. Its own
    # options (e.g. Turkey +90) disambiguate it without neighbouring labels.
    if own in {"country", "country code", "phone country"} and options:
        from ..utils import looks_like_dial_option_list
        if looks_like_dial_option_list(options):
            return "PHONE_COUNTRY_CODE"

    # A LIST OF CURRENCY CODES IS THE SALARY'S CURRENCY. SuccessFactors
    # (KUKA) labels it just "Currency" beside "Expected Gross Salary": read
    # as unknown, a model picked TRY for a role in Dortmund. The rows decide.
    if options and _currency_code_list(options):
        return "SALARY_CURRENCY"
    from .skill_checklist import RESEARCHED_EMPLOYER
    if RESEARCHED_EMPLOYER.search(own):
        return "REFERRAL_SOURCE"
    # The second half of "How did you hear?": CACI's "Which job board?" was left
    # to a model, which answered "Indeed" for a LinkedIn job.
    if re.match(r"^\W*(?:(?:if so |please )?(?:which|what|name(?: of)?(?: the)?|specify(?: the)?)) (?:online |other )?"
                r"(?:job ?(?:board|site|portal|website)|social (?:media|network))\b", own):
        return "REFERRAL_SOURCE"
    # Oracle's work preferences name it in two words: "Travel Domestically",
    # "International Travel Frequency" (Yes/No and 25%..100%).
    if options and re.search(r"(^|\s)travel(ling|ing)?(\s|$)", own) and len(own.split()) <= 5:
        return "WILLING_TO_TRAVEL"
    # ROWS THAT ARE GENDERS MAKE A TOPICLESS QUESTION A GENDER QUESTION.
    # Capgemini's "How do you identify?" (Female / Male / Identity Not Listed /
    # I Prefer Not to Say) read UNKNOWN; the model left it empty although the
    # profile records the answer.
    if options and not re.search(r"\b(sex assigned|same as|birth)\b", own):
        rows = {_text(str(x)) for x in options}
        if rows & {"male", "man", "erkek", "mann", "homme"} and rows & {"female", "woman", "kadin", "frau", "femme"}:
            return "VOLUNTARY_DEMOGRAPHICS"
    if own.strip(" :*.-") in {
        "pay type", "salary type", "pay period", "salary period", "pay basis",
        "salary basis", "gehaltsart", "lohnart", "zeitraum",
    }:
        return "SALARY_FREQUENCY"
    # A BARE "Frequency" WHOSE ROWS ARE PAY PERIODS IS THE SALARY'S PERIOD
    # (Manatal: Salary / Currency / Frequency under "What is your expected
    # salary?"). A model picked "Monthly" beside an annual figure.
    # Koch (Avature) calls it "Preferences" (Hourly / Monthly / Yearly) under
    # the salary box; the model picked Monthly beside an annual figure.
    if (own.strip(" :*.-") in {"frequency", "period", "per", "preferences", "preference", "type", "basis", "unit"}
            or len(own.split()) <= 2 and options and all(_PAY_PERIOD_RX.search(str(o or "")) for o in options if str(o or "").strip())) \
            and options and sum(
        1 for option in options if _PAY_PERIOD_RX.search(str(option or ""))
    ) >= 2:
        return "SALARY_FREQUENCY"

    # A LABEL THAT SAYS NOTHING LETS ITS ROWS SPEAK.
    #
    # A UKG form puts the whole disability statement in a heading and labels
    # the control "Please choose one of the options below:". Nothing in the
    # label or its context names the subject; the options name all of it.
    # Deliberately limited to labels that are pure chooser furniture, so an
    # ordinary question is never classified from its answer list.
    label_is_chooser_furniture = own.strip(" :*.-") in {
        "please choose one of the options below", "please choose one of the options",
        "please choose an option", "please select an option", "please select one",
        "please select", "select an option", "select one", "choose one",
        "choose an option", "seciniz", "lutfen seciniz", "bir secenek seciniz",
    }
    # A one- or two-word heading over rows that are whole sentences is the
    # same furniture: Applitrak labels the radios "Eignung:" and the rows say
    # "Nein, ich habe keine Arbeitserlaubnis." The label names a section; the
    # rows state the question.
    heading_over_sentences = (
        "?" not in str(label or "")
        and len(own.strip(" :*.-").split()) <= 2
        and len(options or []) >= 2
        and all(len(_text(x).split()) >= 3 for x in options or [])
    )
    if (label_is_chooser_furniture or heading_over_sentences) and options:
        text = _text(label, context, " ".join(str(x) for x in options))

    history_intent = _work_history_intent(label, context)
    if history_intent:
        return history_intent
    # "Reason for Leaving" only ever asks about a past employer, whatever
    # card (Oracle's "Education | Experience") it sits in.
    if own.strip(" *:") in {"reason for leaving", "leaving reason", "reason for departure"}:
        return "WORK_HISTORY_REASON_LEAVING"
    education_history_intent = _education_history_intent(label, context)
    if education_history_intent:
        return education_history_intent

    # A WEEKDAY'S AVAILABILITY IS A SHIFT QUESTION. Calgary Co-op asks
    # "Sunday Availability" ... "Saturday Availability" (hours in a 24h
    # period); read as a start date, all seven got "Immediately".
    if re.search(
        r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekday|weekend)s?\b.*\bavailab",
        own,
    ):
        return "SHIFT_AVAILABILITY"

    # V111 A FILE INPUT IS NEVER A POLICY QUESTION.
    #
    # ``context`` is up to 1400 characters of the surrounding SECTION, so an
    # upload control standing next to a work-authorization or availability
    # question inherits that question's meaning. Measured over the 339 saved
    # captures: 65 of the 291 context-derived intents landed on file inputs -
    # "Cover letter" became WORK_AUTHORIZATION and VISA_SPONSORSHIP, the
    # Finnish "Saatekirje* Vaaditaan" became START_AVAILABILITY.
    #
    # No file label classifies to anything on its own today (the deterministic
    # upload path owns them), so this loses nothing and removes a whole class
    # of mis-binding.
    if _norm_kind(kind) == "file":
        return "UNKNOWN"

    # THE TYPE OF A DOCUMENT ALREADY UPLOADED. helixjobs puts a chooser under
    # every file ("Bitte Dokument-Typ auswählen...": Anschreiben / Lebenslauf /
    # Arbeitszeugnis / Sonstiges) whose only label is the file's own name.
    if _norm_kind(kind) in {"select", "combobox"} and (
        re.search(r"\.(?:pdf|docx?|odt|rtf|txt|jpe?g|png)\s*$", str(label or ""), re.I)
        or _contains_any(own, (
            "dokument typ", "dokumenttyp", "document type", "type of document",
            "art des dokuments", "type de document", "tipo de documento",
            "tipo di documento", "belge turu", "belge türü",
        ))
    ):
        return "DOCUMENT_TYPE"

    # A collection caption is not an atomic question. Missing labels must be
    # repaired from the control, never answered using the row's start date.
    if own in {"work history", "work experience", "employment history", "education history"}:
        return "UNKNOWN"

    # V111 OWN LABEL BEATS CONTEXT.
    #
    # The V67 guard below only protects labels of 24 characters or more, which
    # left every short field name exposed. Over the same 339 captures the
    # context overrode a definite own-label meaning 34 times, and every one of
    # them was wrong: "First Name"/"Last Name" became PHONE_COUNTRY_CODE or
    # START_AVAILABILITY, "Postal Code" became a dial code, "Full Name" became
    # SENSITIVE_MANUAL.
    #
    # A field that says what it is, is what it says. Context keeps its job -
    # resolving controls that carry no meaning of their own ("USD", "Monthly",
    # "Eligibility:") - because those still classify as UNKNOWN alone and fall
    # through to the text-based rules below. The work/education history passes
    # run above this point, so a "City" inside an employment block still
    # becomes WORK_HISTORY_LOCATION.
    if own and context:
        own_only = classify_intent(label, "", kind=kind, options=options)
        if own_only != "UNKNOWN":
            return own_only

    # A TRAILING INSTRUCTION IS NOT THE QUESTION.
    #
    # "Are you currently based in the Netherlands and authorized to work
    # there? (If you require visa sponsorship now or in the future, please
    # provide a brief explanation.)" is a WORK_AUTHORIZATION question. Read
    # whole, its bracket won and it classified as VISA_SPONSORSHIP, whose
    # truthful answer is Yes - so the box said Yes to being based in the
    # Netherlands and authorized there. The bracket never asks anything: it
    # says what to write when the answer is no.
    #
    # The head decides only when it decides something; an UNKNOWN head falls
    # through to the full text exactly as before.
    head = _question_head(label)
    # A SHORT NOUN IN BRACKETS NARROWS THE QUESTION; IT IS NOT AN INSTRUCTION.
    # "What is your current location? (Country)" and "(City)" are two boxes:
    # read by the head alone both were CURRENT_LOCATION, and the country
    # list was answered "Istanbul" (Traffit).
    tail = str(label or "").strip()[len(head or ""):].strip() if head else ""
    qualifier = re.fullmatch(r"\(\s*([^()]{1,30}?)\s*\)\s*\*?", tail)
    if qualifier and len(qualifier.group(1).split()) <= 2:
        head = ""
    if head and head != str(label or "").strip():
        head_intent = classify_intent(head, "", kind=kind, options=options)
        if head_intent != "UNKNOWN":
            return head_intent

    # Search inputs for a skills collection inherit the selected skill chips
    # as context. English/German plus "Technical Proficiency" on the live
    # Rippling/Avature widget are skills, not a language-fluency question.
    if own in {"skills", "type to add skills", "add skills", "search skills"}:
        return "UNKNOWN"

    # V111 AN EMPLOYER RECORD DATE IS NOT THE APPLICANT'S AVAILABILITY.
    #
    # An Italian ATS leaked its internal import block onto the public form:
    # source / system id / status / bin / hire date / first hired / last hired
    # / start date / IBAN, all optional. Every one of them sat in the same
    # section as "start date", so context handed them START_AVAILABILITY and
    # the engine wrote today's date into all eleven - including IBAN.
    #
    # "Hire date" and "first/last hired" describe a hire that has not happened;
    # an applicant never fills them. The work-history pass runs above, so a
    # genuine employment-record date inside a work block still classifies as
    # WORK_HISTORY_START_DATE/END_DATE.
    if _contains_any(own, (
        "hire date", "date of hire", "date hired", "first hired", "last hired",
        "rehire date", "termination date", "data di assunzione",
    )):
        return "UNKNOWN"

    # THE OPTIONS SAY WHAT THE QUESTION IS.
    #
    # Infoniqa labels one chooser "Title" and offers DI (FH) / Dipl.-Ing. /
    # Eng. / Mag. (FH) / PhD -- academic titles, not Mr/Mrs -- and labels the
    # next one "Master´s degree" while offering BA / BSc / MSc / MBA, which is
    # a degree list and not a master's question. Neither label reaches an
    # intent, and both stayed blank on a form the applicant can answer from
    # their own record.
    # Same guard as the earlier rule: an Austrian salutation list mixes
    # Herr/Frau with Mag./Dr./DI, and the person's form of address is the
    # question there, not their degree.
    if looks_like_degree_options(options) and not looks_like_salutation_options(options):
        return "ACADEMIC_DEGREE_TITLE"

    # A LOCATION ASKED OVER A COUNTRY LIST IS THE RESIDENCE COUNTRY.
    #
    # Lever's survey asks "What is your location?" over 238 countries. The
    # label alone matched nothing, so its "DEMOGRAPHIC SURVEY" heading made it
    # a self-identification, skipped when optional. Where the applicant lives
    # is a profile fact, not a protected attribute.
    if options and _contains_any(own, (
        "location", "where are you located", "where are you based",
        "where do you live", "where do you currently live", "where do you reside",
    )) and not _contains_any(own, (
        "prefer", "desired", "willing", "relocat", "interest", "would you like",
        "work location", "job location", "office",
    )):
        from ..utils import looks_like_country_option_list
        if looks_like_country_option_list(options):
            return "RESIDENCE_COUNTRY"

    # AN OPEN INVITATION IS NOT THE NEIGHBOUR'S QUESTION.
    #
    # Ashby's last box reads "Aditional Information / Please share anything
    # else you want us to know" and sits directly under "When can you start a
    # new role". At 21 characters its own label is below the long-label guard
    # below, so context claimed it as START_AVAILABILITY and the word
    # "Immediately" went to a real employer as the applicant's closing remark.
    #
    # A box that invites anything at all has no policy answer by definition,
    # so UNKNOWN is the honest classification: the model writes something
    # appropriate, or an optional field is skipped.
    # A box named only "Note" ("Note / Megjegyzés") is the same invitation.
    # Under Randstad's language rows the context made it LANGUAGE_FLUENCY and
    # the model wrote a paragraph about their German into it.
    if _norm_kind(kind) not in {"checkbox", "radio", "checkbox_group"} and all(
        re.fullmatch(
            r"(?:notes?|comments?|remarks?|megjegyzes(?:ek)?|bemerkung(?:en)?|anmerkung(?:en)?|notiz(?:en)?"
            r"|opmerking(?:en)?|remarques?|commentaires?|notas?|comentarios?|uwagi|poznamka|not(?:lar)?|aciklama)",
            word,
        )
        for word in re.findall(r"[a-z]+", own)
    ) and re.search(r"[a-z]", own):
        return "ADDITIONAL_INFORMATION"
    if _contains_any(own, (
        "additional information", "aditional information", "anything else",
        "additional comments", "additional details", "additional notes",
        "other comments", "further information", "further details",
        "is there anything", "anything you would like", "anything we should",
        "weitere informationen", "sonstige informationen", "sonstiges",
        "informations complementaires", "autres informations",
        "informacion adicional", "otra informacion",
        "altre informazioni", "ulteriori informazioni",
        "overige informatie", "aanvullende informatie",
        "ek bilgi", "eklemek istedik", "baska bir sey",
    )) and _norm_kind(kind) not in {"checkbox", "radio", "checkbox_group"}:
        # A tick box labelled "Sonstiges" is the OTHER option of a list, not
        # an invitation to write: Diehl's source list got a profile paragraph.
        return "ADDITIONAL_INFORMATION"

    # V67 OWN-LABEL DOMINANCE.  ATS wrappers often contaminate ``context`` with
    # neighboring questions (Teamtailor put Visa Sponsorship above First Name,
    # causing First Name/Last Name/Email/Phone all to become ``Yes``).  Resolve
    # any explicit current-field wording before context is allowed to contribute.
    # "If you do not meet the minimum age ..., do you have the relevant work
    # authorization?" asks whether the applicant HOLDS authorization (Equinix said Yes).
    if _UNDER_AGE_FOLLOWUP_RX.search(own) and re.search(r"authori[sz]\w*|permit|eligib\w*|right to work", own):
        return "WORK_AUTHORIZATION"
    own_intent = _own_high_confidence_intent(label, kind, options)
    if own_intent != "UNKNOWN":
        return own_intent

    # German is read as a language, not left to the last-resort word table:
    # its compounds hide the head noun, and a willingness sentence
    # ("Sind Sie bereit umzuziehen?") must reach its own intent before the
    # generic stance rule below takes it (see lexicon.GERMAN_RULES).
    from .lexicon import german_lookup as _german_lookup

    german_intent = _german_lookup(label, kind)
    if german_intent:
        return german_intent

    # A WILLINGNESS QUESTION IS NOT AN UNKNOWN ONE.
    #
    # "Would you be okay with jumping on a call with a customer or do you
    # prefer text-only chat support?" is 96 characters, so the long-label guard
    # below returned UNKNOWN, no policy owned it, and the model - told never to
    # invent a personal fact - stopped the run for manual input on the last
    # required field of a finished form.
    #
    # Nothing about that question is a fact to be looked up: the applicant owns
    # the answer and has already given it once, in profile.preferences. It is
    # classified here, after own-label dominance so a real policy question can
    # never be softened into a preference, and before the long-label guard so
    # the very phrasings that make it long ("would you be comfortable...") can
    # still be recognised.
    if is_stance_question(label, context, options):
        return "WORK_STANCE"

    # AN AGE THRESHOLD IS A YES/NO ABOUT THE BIRTH DATE, NOT THE DATE.
    # "Are you 18 years or older?" was UNKNOWN and cost a model call on every
    # SuccessFactors application.
    if _LEGAL_AGE_RX.search(own) and not _UNDER_AGE_FOLLOWUP_RX.search(own):
        return "LEGAL_AGE"

    # "What is your age range?" over bracket rows ("21-29", "60 or older")
    # is the birth date placed on a scale, not a sensitive decline.
    # Taleo labels it only "2. Age: ." (Cognizant, 2026-11-20).
    if (_AGE_RANGE_RX.search(own) or re.fullmatch(r"\W*(?:\d+\W*)?(?:age|alter|yas|edad|eta|leeftijd)\W*", own)) \
            and sum(bool(re.search(r"\d", str(o))) for o in options or []) >= 3:
        return "AGE_RANGE"

    # HOLDING ANOTHER COUNTRY'S ID NUMBER IS A RECORD TOO, AND IT IS NO.
    # Morningstar: "Do you currently have a Numero de Identidad de Extranjero
    # (N.I.E)? Please simply answer yes/no." went to the model with every
    # route limited and the job stopped. The question asks whether the applicant HOLDS
    # one, not for the number.
    if re.search(r"\b(?:do|does) you (?:currently |already )?(?:have|hold|possess|own)\b", own) and re.search(
        r"\b(?:n ?i ?e|nie number|nif|numero de identidad|identidad de extranjero|pesel|bsn|burgerservicenummer"
        r"|national insurance number|ni number|social security number|ssn|social insurance number|sin number"
        r"|tax file number|tfn|ird number|personnummer|cpr number|codice fiscale|steuer ?id|steueridentifikationsnummer"
        r"|sozialversicherungsnummer|numero de securite sociale|nie card|tie card|residence card)\b", own,
    ) and not re.search(r"\b(?:what|enter|provide|please state|number is)\b", own):
        return "FOREIGN_ID_HELD"

    # A NATIONAL ID NUMBER IS A RECORD NOBODY MAY INVENT. TEB's "TCKN" was
    # UNKNOWN, went to a model, and came back "TC kimlik numaram: 12345678901".
    # Read from the control's own label only.
    if _contains_any(own, (
        "tckn", "tc kimlik", "t c kimlik", "kimlik no", "kimlik numarasi", "kimlik numarası",
        "national id", "national identification", "national identity", "national insurance number",
        "social security number", "ssn", "personal identification number", "personal id number",
        "identity card number", "id card number", "identity number", "pesel", "codice fiscale",
        "steuer id", "steuer-id", "steueridentifikationsnummer", "sozialversicherungsnummer",
        "numero de securite sociale", "documento nacional de identidad", "burgerservicenummer",
    )):
        return "SENSITIVE_MANUAL"

    # A GRADE IS A RECORD. Workday's "Overall Result (GPA)" went to a model
    # that invented "3.5/4.0".
    if re.search(r"\b(gpa|g p a|c g p a|cgpa|grade point|overall result|final grade|grade obtained|grade achieved|grade awarded|degree classification|abschlussnote|mezuniyet notu|nota final|note finale|voto di laurea)\b", own):
        return "EDUCATION_GRADE"
    # The question form of the same boxes: Revolut's "Select your faculty"
    # and "Select the university you've graduated from" went to a model,
    # which chose Finance for a computer engineer.
    if len(own.split()) <= 24 and re.search(r"\b(select|which|what|name|enter|choose)\b", own):
        # FIMBank: "what is your major competency ..." is not a subject.
        if re.search(r"\b(faculty|field of study|area of study|study area|academic field|discipline)\b"
                     r"|\byour major\b(?!\s+(?!field|subject|area|or\b|in\b|at\b|during\b)\w)", own):
            return "EDUCATION_DISCIPLINE"
        # Ciena: "What school are you graduating from and or attending?"
        if re.search(r"\b(university|college)\b|\bschool\b.{0,30}\b(?:graduat\w+ from|attend\w*)\b", own) and not re.search(
            r"\b(year|date|when|degree|gpa|grade|faculty|major|country|city|rank)\b", own
        ) and not re.search(
            # Revolut: "Have you participated in any Academic Olympiads ...
            # (e.g., during high school or university)?" got "Anadolu
            # University", and the failed write left "Winner of STEM-related
            # olympiads" selected -- a record the applicant does not have.
            r"^\W*(?:\d+\W+)?(?:have|has|did|do|are|were|was)\s+you\b|\b(olympiad|competition|participat|award|prize)", own
        ):
            return "EDUCATION_SCHOOL"
    # Long explicit labels that did not match a known policy are safer as
    # UNKNOWN than borrowing an unrelated neighbor's intent.  Context fallback
    # is reserved for genuinely short/generic controls such as ``Eligibility``.
    #
    # "Please choose one of the options below:" is 37 characters of furniture,
    # not an explicit label: it says nothing that could be borrowed FROM, and
    # the guard was keeping the UKG disability dropdown at UNKNOWN.
    # "Where are you currently located?" is a place to type, not a yes/no on
    # one; at 32 characters it never reached the location rules below and the
    # Ashby search box went to a human (OpenAI).
    if re.match(r"^\W*where (?:are you|do you)\b[^?]{0,30}\b(?:located|based|live|living|reside|residing)\b", own):
        return "CURRENT_LOCATION"
    # "Which country are you currently located in?" is their country (Emirates
    # sent "United Arab Emirates", 2026-11-19).
    if re.match(r"^\W*(?:which|what|in which) country (?:are you|do you)\b[^?]{0,25}\b(?:located|based|live|living|reside|residing)\b", own):
        return "RESIDENCE_COUNTRY"
    # "IF YOU ATTENDED OUR JOB FAIR, PLEASE PROVIDE ITS NAME AND DATE" is a
    # record the applicant does not have: the applicant applied online from Istanbul. ActioNet
    # stopped on it for a human (2026-11-21).
    if re.search(r"\b(?:job|career|hiring|recruit\w*) (?:fair|event|day)s?\b|\bopen house\b|\bjob expo\b", own) \
            and re.search(r"\bif (?:you|yes)\b|\bplease (?:provide|list|specify|name|enter)\b|\bwhich\b|\bname of\b", own):
        return "EVENT_ATTENDANCE_DETAIL"
    # AN OFFICE-ATTENDANCE RULE ASKED AS "DOES THAT WORK FOR YOU?" IS WORK
    # MODE. EOS: "We have a min. 60% office attendance rate per month. Does
    # that work for you?" stopped at the long-label guard below, a model said
    # No and it was sent (2026-11-14).
    if re.search(r"\b(office attendance|attendance rate|office presence|(?:in|at|from) (?:the |our )?office|days? (?:a|per) week (?:in|at) (?:the|our) office|(?:\d|five|four|three) days?\b.{0,25}\boffice|on ?site|in person|hybrid)\b", own) and re.search(
        r"\b(work for you|works for you|suit you|ok (?:for|with) you|okay (?:for|with) you|are you (?:ok|okay|fine|comfortable|willing|able|open)|can you|would you be|do you accept|do you agree|is (?:that|this) (?:ok|okay|possible|acceptable))\b", own
    ):
        return "WORK_MODE"
    # "Please indicate your nationality:" (33 chars) is the identity field,
    # not a long question: it fell past the guard below to the model, whose
    # 'Turkish' the firewall refused, and Canonical stopped (2026-11-22).
    if re.match(r"^\W*(?:please\s+)?(?:indicate|state|select|specify|enter|provide|choose|tell us|confirm)\s+(?:your\s+)?(?:current\s+|primary\s+)?nationalit(?:y|ies)\W*$", own):
        return "NATIONALITY"
    # Turkish school/department questions are records: "Hangi üniversiteden
    # mezunsun?" went to a model with the first 20 rows of a searchable list
    # and "Yurt Dışı" (abroad) was sent for Anadolu (Anadolu Hayat, 2026-11-22).
    if re.match(r"^\W*(?:hangi\s+)?(?:[uü]niversite(?:den|niz|n)?|okul(?:dan|unuz|un)?)\s*(?:ad[iı]\s*)?(?:mezun\w*)?\W*$", own):
        return "EDUCATION_SCHOOL"
    if re.match(r"^\W*(?:hangi\s+)?b[oö]l[uü]m(?:den|[uü]n[uü]z|[uü]n)?\s*(?:ad[iı]\s*)?(?:mezun\w*)?\W*$", own):
        return "EDUCATION_DISCIPLINE"
    # A LIST OF DEGREE LEVELS ANSWERS A LEVEL, whatever the label says. Jumbo
    # Maritime's "Tell us about your educational background" offered "HBO /
    # BA / BSc" and "WO / MA / MSc"; unclassified, a model picked the master's
    # row for a B.Sc. holder (2026-10-14).
    if options and re.search(r"(?i)\beducation\w*\b|\bdegree\b|\bqualification", own) and sum(
            1 for o in options if re.search(r"(?i)\b(?:b\.?sc|bachelor|m\.?sc|master|hbo|wo|mbo|ph\.?d|doctor)\b", str(o))) >= 2:
        return "HIGHEST_EDUCATION"
    if len(own) >= 24 and not label_is_chooser_furniture:
        if _is_read_acknowledgement(own):
            return "APPLICATION_PRIVACY_CONSENT"
        # A consent notice is long by nature, and its own words say which
        # consent it is. Read from the label only, like the lexicon below --
        # which otherwise found "email" in Fielmann's notice ("by post or
        # email") and filed a consent dropdown as PROFILE_EMAIL.
        # A tick box's sentence is its consent whatever its length: Oracle's
        # "I agree to receive Recruiting Campaigns" (39 chars) fell to the AI,
        # which ticked it against marketing_opt_in=false.
        # A Yes/No question is a consent too: Sony's radio "Do you wish to be
        # considered for other roles?" reached a model with no quota left.
        if len(own) > 120 or _norm_kind(kind) in {"checkbox", "radio", "select", "combobox"}:
            consent = _consent_intent(own)
            if consent:
                return consent
        # The guard above exists so a long label cannot borrow a neighbouring
        # field's meaning from context. The lexicon reads the LABEL only, never
        # context, so consulting it here breaks nothing - and without it every
        # non-English question longer than 24 characters ("Quelles sont vos
        # pretentions salariales ?") was unreachable.
        try:
            from .lexicon import lookup as _lexicon_lookup

            found = _shape_allows(_lexicon_lookup(label), kind)
        except Exception:  # noqa: BLE001 - classification must never raise
            found = ""
        if found.startswith("PROFILE_") and (
            len(own) > 120 or len(own.split()) > 10 or ("?" in str(label or "") and len(own.split()) > 5)
        ):
            # A paragraph that mentions an address is not an address box.
            # Nor is a question a name box: "ADI has a policy addressing the
            # employment of relatives. Do you currently have relatives ...?"
            # read "adi" (Turkish "name") and became first name (Analog
            # Devices, 2026-11-12).
            found = ""
        # "Please list any languages that you are fluent in": the box wants the
        # record's list; a model added an A2 language as fluent (2026-12-26).
        if not found and not options and re.search(
                r"\b(?:list|name|state|tell us|indicate)\b[^?]{0,40}\blanguages\b|\b(?:which|what) languages\b[^?]{0,20}\b(?:speak|fluen\w*|know)\b"
                # The box under "Do you speak other languages? Yes": a model
                # wrote "I speak English at level 2" (2026-12-26).
                r"|\bspeak (?:any )?other languages\b", own) \
                and not re.search(r"\b(?:programming|coding|script\w*|query|markup|software|development|code)\b", own):
            return "LANGUAGE_FLUENCY"
        return found or "UNKNOWN"

    # Country follow-up fields must preserve the parent answer domain. A generic
    # "If Other, specify your country" is usually residence, but citizenship
    # wording is classified first so the deterministic layer never writes the
    # residence country into a citizenship follow-up.
    if _contains_any(text, (
        "country of citizenship below", "specify your country of citizenship",
        "citizenship country below", "other citizenship country",
    )):
        return "CITIZENSHIP_COUNTRY_DETAIL"
    # A bare "if other" is a country follow-up only when the box itself asks
    # for a country. SuccessFactors (Lincoln Electric): "* Education Type"
    # sits above "If other, enter School/Institution Name:" and "Country";
    # read through context it became RESIDENCE_COUNTRY_DETAIL and "Turkey"
    # was searched in the degree list.
    if _contains_any(text, (
        "specify your country", "country of residence below", "please specify your country", "other country",
    )) or (
        _contains_any(text, ("if you selected other", "if selected other", "if other"))
        and _contains_any(own, ("if you selected other", "if selected other", "if other"))
        and not _OTHER_OBJECT_RX.search(own)
    ):
        return "RESIDENCE_COUNTRY_DETAIL"

    # "I READ AND UNDERSTOOD" IS THE QUESTION, NOT THE NOTICE ABOVE IT.
    #
    # Telespazio (Breezy) prints its screening rules -- "All applicants must be
    # legally authorized to work in the Netherlands", degree check, good
    # conduct -- and asks only "I read and understood * Yes / No". Read with
    # that context the legal reader made it a right-to-work claim and ticked
    # No: the applicant declared the applicant had NOT read the rules. The label is an
    # acknowledgement; its answer is the affirmative, which claims no status.
    if _is_read_acknowledgement(own):
        return "APPLICATION_PRIVACY_CONSENT"

    # Same order as the own-label pass: a sentence that names a citizenship
    # requirement is answered from the applicant's passport, never from the
    # sponsorship fact whose Yes would claim that passport.
    if asks_citizenship_requirement(text):
        return "CITIZENSHIP_REQUIREMENT"
    # The same structural reader as the own-label pass (legal_claim).
    legal = _legal_claim_intent(str(label or ""), str(context or ""))
    if legal:
        return legal
    if asks_work_without_sponsorship(own):
        return "WORK_AUTHORIZATION"
    if _asks_whether_a_permit_is_needed(text):
        return "VISA_SPONSORSHIP"

    if _contains_any(text, ("citizenship employment eligibility", "employment eligibility")):
        return "WORK_AUTHORIZATION"
    if _asks_work_authorization(text) and not _contains_any(
        text, ("sponsor", "visa sponsorship", "sponsorship"),
    ):
        return "WORK_AUTHORIZATION"

    if _contains_any(text, (
        "visa sponsorship", "require sponsorship", "need sponsorship", "sponsorship",
        "work visa", "employer sponsorship", "visa support", "sponsor you",
        # US forms name the petition instead of the word sponsorship.
        # normalize_text strips the hyphen, so "H-1B" arrives as "h 1b".
        "h 1b", "h1b", "employment visa status", "immigration status sponsorship",
    )):
        return "VISA_SPONSORSHIP"

    consent = _consent_intent(text)
    if consent:
        return consent

    # A CHECKBOX THAT SAYS ONLY "I AGREE" IS THE APPLICATION'S DECLARATION.
    #
    # Workday's last step puts the declaration -- "the information I am
    # submitting is true and correct ... will process my personal information"
    # -- in prose ABOVE the control, so the box itself carries nothing but
    # "I Agree*" and classified UNKNOWN. A finished application then stopped on
    # the one tick that sends it, with every question already answered.
    #
    # Narrow on purpose: a CHECKBOX whose whole label is an agreement phrase.
    # It cannot be confused with a question, and the answer still comes from
    # the applicant's own recorded consent, never from a model.
    if kind == "checkbox" and normalize_text(text) in {
        "i agree", "i accept", "i consent", "agree", "accept",
        "ich stimme zu", "ich akzeptiere", "einverstanden",
        "j accepte", "je suis d accord", "acepto", "accetto", "aceito",
        "ik ga akkoord", "kabul ediyorum", "onayliyorum", "kabul",
    }:
        return "APPLICATION_PRIVACY_CONSENT"

    # "DO YOU HAVE ANY CONCERNS WITH X?" IS A QUESTION ABOUT THE OBJECTION,
    # NOT ABOUT X.
    #
    # Devis asks two of them on one page: a full-time on-site schedule in
    # Washington DC, and a federal five-year background investigation. The
    # words inside each one carried the classification -- WORK_MODE and
    # PASSPORT -- and both were answered "Yes", telling the employer the
    # applicant objects to the job's own terms. An applicant who is applying
    # has no concerns; the truthful answer is No.
    if _contains_any(text, (
        "any concerns", "have concerns", "any objection", "any objections",
        "any issues with", "any problem with", "any problems with",
        "any hesitation", "any reservations",
    )):
        return "NO_CONCERNS"

    # A DATE BESIDE A SIGNATURE IS TODAY.
    #
    # The disability self-identification form closes with "Name" and "Date".
    # The name box was answered from the profile; the date box carried nothing
    # but the word "Date" and inherited the section's meaning -- it reached a
    # model, which signed the form with the applicant's date of birth: a 2000
    # signature on a form the applicant was filling in today.
    if own in {
        "date", "date signed", "today s date", "todays date", "current date",
        "signature date", "date of signature", "tarih", "datum",
    } and _contains_any(text, (
        "self identification", "self-identification", "voluntary self",
        "signature", "sign below", "by signing", "certify", "certification",
        "electronic signature", "equal employment", "affirmative action",
        "section 503", "name and date", "name date",
        # Lever's CC-305 block: "Disability status", then "Name" and "Date"
        # (SteerBridge, 2026-12-22): read as the disability itself, it stopped.
        "disability status", "disability", "veteran status",
    )):
        return "SIGNATURE_DATE"
    # THE DAY THE APPLICATION ARRIVES IS TODAY. cezanneHR (RBK) asks a required
    # "Date Received *" picker; nothing answered it and three jobs stopped.
    # The label may carry its own format: "Today's Date mm.dd.yyyy:" got a
    # model's "06.07.2025" (Alliant, 2026-12-26).
    if re.fullmatch(r"(?:today s|todays|current) date(?: (?:in )?(?:format )?(?:mm|dd|yyyy)(?: (?:mm|dd|yy(?:yy)?)){1,2}(?: format)?)?", own) or \
            own in {"date received", "application date", "date of application", "today s date", "todays date",
               "current date", "date applied", "submission date", "date of submission"}:
        return "SIGNATURE_DATE"

    if _contains_any(text, (
        "disability", "disabled", "medical condition", "health condition", "health information",
        "criminal record", "criminal history", "conviction", "convicted",
        "felony", "misdemeanor", "misdemeanour", "adli sicil", "saglik", "sağlık",
        "ethnicity", "race", "religion", "sexual orientation", "veteran status",
        "government official", "politically exposed", "referred from a government official",
        "related to or in a relationship with anyone who works", "family member close friend",
    )):
        return "SENSITIVE_MANUAL"

    if _contains_any(text, (
        "gender", "sex", "race", "ethnicity", "veteran", "disability status",
        "voluntary self identification", "self-identification", "demographic",
        # An EEO row list never says "race"; it says "Hispanic or Latino" and
        # offers to decline. Those words ARE the question.
        "self identify", "hispanic or latino",
        # "What are your pronouns?" is a voluntary self-identification with a
        # free-text box. Left to the model it becomes an invented sentence;
        # left to the applicant's own recorded answer it is one word.
        "pronoun",
    )) or asks_self_identification(label):
        return "VOLUNTARY_DEMOGRAPHICS"

    if _contains_any(text, (
        "vocational training in information technology", "vocational training in it",
        "training in information technology", "it education", "education in it",
        "information technology education", "computer science education",
        "computer engineering education", "it qualification", "information technology qualification",
        "degree in information technology", "degree in computer science", "degree in computer engineering",
        "relevant it education", "technical education in it",
    )):
        return "IT_EDUCATION_TRAINING"

    if own in {
        "school", "school university", "university", "college",
        "educational institution", "institution name", "school name",
        # BambooHR "College/University" took the degree from its neighbour.
        "college university", "university college", "college or university",
        "university or college",
    } or (_contains_any(own, ("university or school", "school or university")) and not re.search(
        r"^\W*(?:\d+\W+)?(?:have|has|did|do|are|were|was)\s+you\b|\b(?:olympiad|competition|participat|award|prize)", own)):
        return "EDUCATION_SCHOOL"
    if _contains_any(own, ("degree name", "name of degree", "degree programme", "degree program")):
        return "EDUCATION_DEGREE_NAME"
    if own in {
        "degree", "degree type", "qualification", "academic degree",
        "education degree", "level of degree",
    } or _contains_any(own, ("degree level", "level of degree", "highest diploma", "diploma level", "level of diploma")):
        return "HIGHEST_EDUCATION"
    if own in {
        "discipline", "major", "field of study", "study field",
        "education field", "subject", "specialization", "specialisation",
    }:
        return "EDUCATION_DISCIPLINE"

    if _contains_any(text, ("highest education obtained", "highest level of education", "highest education", "education level", "highest degree", "highest qualification", "highest completed education", "highest education completed", "completed education", "hochster abschluss", "höchster abschluss", "en yuksek egitim", "en yüksek eğitim")):
        return "HIGHEST_EDUCATION"

    language_named = re.search(
        r"\b(english|german|deutsch|french|francais|dutch|nederlands|spanish|espanol|italian|italiano|portuguese|portugues|polish|polski|russian|ukrainian|czech|cesky|slovak|slovenian|croatian|serbian|bosnian|bulgarian|romanian|hungarian|magyar|greek|swedish|svenska|norwegian|danish|dansk|finnish|suomi|estonian|latvian|lithuanian|turkish|turkce|arabic|albanian|macedonian|maltese|irish|icelandic|catalan|basque|flemish)\b",
        text,
    )
    if language_named and _contains_any(text, (
        "fluent", "fluency", "comfortably", "comfortable speaking",
        "do you speak", "can you speak", "communicate in",
        "professional proficiency", "working proficiency",
        # A CEFR question ("... proficiency at C1 level or higher?")
        # is a language question too. Without these it fell through
        # to the collection resolver, which answered a Yes/No control
        # with "Professional working proficiency" - a value the
        # widget could never commit.
        "proficiency", "language level", "level of", "sprachniveau",
        "niveau de langue", "nivel de idioma", "livello di",
        "dil seviyesi", "taalniveau", "c1", "c2", "b2",
    )):
        return "LANGUAGE_FLUENCY"
    if _contains_any(text, ("how soon can you start",)) and _contains_any(text, ("in days", "days")):
        return "START_DELAY_DAYS"
    if _contains_any(text, ("hours per week", "weekly hours", "hours are you available", "availability per week"))             and not _contains_any(text, ("salary", "gross", "compensation", "wage", "gehalt", "remuneration")):
        # team.blue: "desired base monthly gross salary based on 40 hours per
        # week" got 40 (2026-10-28): the hours qualify the salary.
        return "WEEKLY_AVAILABILITY_HOURS"
    if _contains_any(text, ("specific role and background", "role and background", "professional background", "briefly describe your background")):
        return "ROLE_BACKGROUND_SUMMARY"
    if "google sheets" in text and _contains_any(text, ("daily work", "specifically use", "what do you use")):
        return "GOOGLE_SHEETS_USAGE"
    if "google slides" in text and _contains_any(text, ("daily work", "specifically use", "what do you use")):
        return "GOOGLE_SLIDES_USAGE"
    if "google docs" in text and _contains_any(text, ("daily work", "specifically use", "what do you use")):
        return "GOOGLE_DOCS_USAGE"

    if _contains_any(text, (
        "when can you start", "start date", "date available", "available date", "available to start", "availability",
        "available to join", "available to commence",
        "earliest entry", "possible entry date", "earliest possible date", "earliest date you could start",
        "earliest start", "start availability", "wanneer kun je beginnen", "eintrittstermin",
        # ComAp (jobs.cz) "Start day" went to the model and got a past date.
        "start day", "starting date", "starting day", "joining date", "date of joining",
        "start of employment", "nastup", "datum nastupu", "ise baslama", "baslangic tarihi", "wann konntest du", "wann konnen sie", "wann kannst du", "fruhester eintritt", "eintrittsdatum", "starttermin", "verfugbar ab", "ab wann",
    )) or _START_WHEN_RX.search(own):
        return "START_AVAILABILITY"

    # The field's OWN label: Swiss Re's "Title" and "Company" boxes sat in a
    # block whose text began "* Salutation" and both got "Mr" (2026-11-12).
    if _contains_any(own, (
        "salutation", "how should we address you", "form of address",
        "anrede", "titre de civilite", "civilite", "tratamiento", "aanhef",
        "hitap", "unvan",
    )):
        return "SALUTATION"
    if own in {"title", "titel", "titolo", "titre"} and _looks_like_salutation_options(options):
        return "SALUTATION"
    if _contains_any(text, (
        "valid passport", "passport valid", "hold a passport",
        "have a passport", "pasaport", "reisepass", "passeport",
        "passaporto", "pasaporte",
    )):
        return "PASSPORT"

    if _contains_any(text, (
        "driver license", "driver's license", "drivers license", "drivers licence", "driver's licence", "g license", "g licence", "g2 license", "class 5 licen", "class 5 driver", "driver licence", "driving licence", "driving license", "driving permit",
        "fuhrerschein", "führerschein", "rijbewijs", "ehliyet",
    )):
        return "DRIVER_LICENSE"

    if not _about_someone_elses_job(text) and _contains_any(text, (
        "remote work", "work remotely", "hybrid work", "on-site", "on site", "onsite",
        "present on site", "be present on site", "work from office", "days per week in our office", "office days", "five days a week",
        # EOS: "We have a min. 60% office attendance rate per month. Does that
        # work for you?" fell to the model, which answered No (2026-11-14).
        "office attendance", "attendance rate", "office presence", "in the office", "days in the office",
        "office-based", "office based", "präsenzpflicht", "prasenzpflicht", "anwesenheit im büro", "anwesenheit im buro",
    )):
        return "WORK_MODE"

    if _contains_any(text, (
        "years of experience", "years experience", "how many years", "experience with",
        "experience using", "relevant work experience", "relevant experience", "jahr erfahrung", "jahre erfahrung",
        "anni totali di esperienza", "anni di esperienza",
        "esperienza professionale totale", "esperienza lavorativa totale",
    )) or re.search(r"\b(?:at least|minimum(?: of)?)?\s*\d+(?:[.,]\d+)?\+?\s*years?\b.*\bexperience\b", text):
        return "EXPERIENCE_YEARS"

    if own in {"language", "language name", "spoken language", "language spoken", "sprache", "taal"}:
        return "LANGUAGE_NAME"

    if _contains_any(text, (
        "english level", "english proficiency", "german level", "german proficiency",
        "language proficiency", "proficiency level", "language level", "language skills", "sprachkenntnisse",
    )):
        return "LANGUAGE_PROFICIENCY"

    if _contains_any(text, (
        "employee refer you", "employee referred you", "referred by an employee",
        "referred you by an employee", "were you referred by", "employee referral",
        "did an employee refer", "did a company employee refer",
    )):
        return "EMPLOYEE_REFERRAL"

    # WHO RECOMMENDED YOU is a name box. rexx's "Personal recommendation"
    # meant nothing alone, so its section's "Earliest starting date" made it
    # START_AVAILABILITY and today's date went in as the referrer.
    if _contains_any(own, (
        "personal recommendation", "recommended by", "referred by", "referrer",
        "name of referrer", "referral name", "who referred you", "who recommended you",
        "employee recommended you", "recommended you", "referred you",
    )) and _norm_kind(kind) not in {"radio", "checkbox", "checkbox_group"}:
        return "EMPLOYEE_REFERRAL_DETAIL"

    if _contains_any(text, (
        "how were you referred", "how did you hear", "where did you hear", "how did you first hear", "where did you first hear", "source of application",
        "how did you find this job", "how did you find out about this job",
        "how did you find out about this vacancy",
        "how did you find out about this position",
        "how did you find out about this opportunity",
        "how did you first find out", "where did you find this vacancy",
        "learn about this job", "referral source", "vacancy source",
        # The Greenhouse wording matched none of the spellings above, so the
        # one question whose answer is always known - the applicant arrived
        # from LinkedIn - was handed to a model instead of the policy.
        "where did you learn of", "where did you learn about",
        "where did you hear about", "how did you learn of",
        "how did you learn about", "how did you come across",
        "how did you find us", "how did you find out about", "where did you find",
        # Dutch (Smals): "Waar heb je deze vacature gevonden?"
        "vacature gevonden", "vacature gezien", "over ons gehoord", "van ons gehoord",
        "hoe heb je ons gevonden", "hoe ben je bij ons terechtgekomen", "via welk kanaal",
        # SuccessFactors/KUKA: "How did you become aware of this position?"
        "become aware of this", "became aware of this", "how did you become aware",
        "comment avez-vous entendu", "comment avez-vous connu",
        "como nos conociste", "donde encontraste esta oferta",
        "hoe heb je ons gevonden", "hoe hoorde je over",
        "onde encontrou esta vaga", "bizi nereden duydunuz",
        "nereden haberdar oldunuz", "ilani nereden buldunuz",
        "skad dowiedziales sie", "jak jste se o nas dozvedeli",
        "job source", "application source", "come hai saputo",
        "come sei venuto a conoscenza", "fonte candidatura",
        "wo sind sie auf unsere stelle aufmerksam geworden",
        "wie haben sie von dieser stelle erfahren",
        "wie sind sie auf uns aufmerksam geworden",
        "wo haben sie diese stellenanzeige gefunden",
        "informatiebron", "eerste keer gezien", "hoe ben je bij ons",
        "waar heb je deze vacature", "hoe heb je deze vacature",
    )):
        return "REFERRAL_SOURCE"

    if _contains_any(text, (
        "area of interest", "career area", "career field", "field of interest",
        "functional area", "job family", "business area",
        "area it professionale", "area professionale it",
        "settore professionale", "area professionale",
    )):
        return "AREA_OF_INTEREST"

    if _contains_any(text, (
        "non compete", "non-compete", "noncompete", "restrictive covenant",
        "employment agreement with another employer",
    )):
        return "NON_COMPETE"

    if _contains_any(text, (
        "are you currently an employee", "currently an employee of",
        "are you an employee of", "current employee of",
        "are you currently a r&d employee", "are you currently a r d employee",
    )):
        return "CURRENT_TARGET_EMPLOYEE"

    if asks_former_employee(text):
        return "FORMER_EMPLOYEE"

    if _contains_any(text, (
        "country where you currently reside", "country do you currently reside",
        "country of residence", "residence country", "currently based in which country",
        "current country", "woonland", "land van verblijf",
        "country you live in", "country do you live in", "country do you currently live", "country you currently live",
        # Emirates: "Which country are you currently located in?" (2026-11-19).
        "country are you currently located", "country are you located", "country are you based",
        "country are you currently based", "country are you currently living", "country are you living",
        "country are you currently residing", "country are you residing",
    )):
        return "RESIDENCE_COUNTRY"

    if _contains_any(text, (
        "country of citizenship", "citizenship country", "country citizenship",
        "citizen of which country", "staatsburgerschaft", "staatsbürgerschaft",
    )):
        return "CITIZENSHIP_COUNTRY"

    if _contains_any(own, ("nationality", "nationalities", "nationaliteit", "nationalite", "nationalität",
                           "nationalitäten", "nationalitaten", "nationalitat", "nacionalidad",
                           "nacionalidade", "nazionalita", "nazionalità", "narodowosc", "narodowość",
                           "nationalitet", "kansalaisuus", "uyruk", "uyrugu", "uyruğu")):
        return "NATIONALITY"

    # AN IDENTITY FACT THE CLASSIFIER HAD NO NAME FOR.
    #
    # Every spelling of the applicant's birth date returned UNKNOWN, so the
    # field carried whatever intent the previous one had locked. On a live
    # Swedbank form that was VISA_SPONSORSHIP, and six routes in a row
    # answered DATE_OF_BIRTH correctly and were each rejected as "intent
    # drift". A fact this engine holds must have an intent of its own.
    if _contains_any(own, (
        "date of birth", "birth date", "birthdate", "birthday", "birth day",
        "dogum tarihi", "doğum tarihi", "geburtsdatum", "geburtstag",
        "geboortedatum", "data di nascita", "date de naissance",
        "fecha de nacimiento", "data de nascimento",
    )) or own.strip() == "dob":
        return "DATE_OF_BIRTH"

    # "County" beside "Country of Residence" was filled with "Turkey" (Ryanair).
    if normalize_text(str(label or "")).strip() in {"county", "state", "province", "region", "state province"}:
        return "PROFILE_STATE"
    # The neighbour's label is not this question: "Are you an EY alumni?"
    # (Yes / No) stood beside "Phone Number (include country code...)" and was
    # searched for +90 (2026-12-12).
    yes_no = bool(options) and len(options) <= 4 and any(
        normalize_text(str(o)) in {"yes", "no"} for o in options)
    if not yes_no and _contains_any(text, ("phone country", "country code", "dial code", "calling code", "phone code")):
        return "PHONE_COUNTRY_CODE"

    # "How much notice do you need to provide your current employer?" asks for
    # the notice, not the employer's name (Teleflex, 2026-12-25).
    if re.search(r"\bnotice\b.{0,60}\b(?:current|present) (?:employer|company)\b", text):
        return "NOTICE_PERIOD"
    if _contains_any(text, ("current company", "current employer", "present employer", "employer name")):
        return "CURRENT_COMPANY"

    # A German-speaking ATS renders "Kündigungsfrist" into English as
    # "Cancelation Period", which named no intent at all: Infoniqa's box went
    # to the cascade, came back as an optional question to skip, and stayed
    # empty on a form where the applicant's answer -- immediately available --
    # was already in the profile.
    if _contains_any(text, (
        "notice period", "notice days", "kundigungsfrist", "kündigungsfrist",
        "cancelation period", "cancellation period", "period of notice",
        "termination period", "preavviso", "periode de preavis",
        "opzegtermijn", "ihbar suresi",
        # Telekom HU: "Az ajánlat elfogadását követően hány napon belül tudsz
        # munkába állni?" (within how many days after the offer can you start).
        "hany napon belul", "hány napon belül", "within how many days",
    )):
        return "NOTICE_PERIOD"

    if _contains_any(text, ("how would you like to be notified", "preferred notification", "notification method", "contact preference", "preferred method of contact", "preferred contact method", "preferred method of communication")):
        return "NOTIFICATION_METHOD"

    if _contains_any(text, ("currency salary expectation", "salary expectation currency", "salary currency", "currency of salary")):
        return "SALARY_CURRENCY"

    if _contains_any(text, ("frequency salary expectation", "salary expectation frequency", "salary frequency", "pay frequency")):
        return "SALARY_FREQUENCY"

    if asks_current_pay(own):
        return "CURRENT_SALARY"

    # TalentGlade splits the pay question: "MINIMUM AMOUNT", "CURRENCY",
    # "PER" [Hour, Month, Year]; the number was left to a person (2026-12-20).
    if re.fullmatch(r"(?:minimum|min|expected|desired) amount", own.strip(" *:")):
        return "SALARY_EXPECTATION"
    if own.strip(" *:") == "per" and any(normalize_text(str(o)) in {"year", "month"} for o in (options or [])):
        return "SALARY_FREQUENCY"

    if _contains_any(text, (
        "salary", "compensation", "financial expectations", "expected pay",
        "desired pay", "pay expectation", "expected annual", "expected monthly",
        "expected hourly rate", "hourly rate", "pay rate",
        # "What is your desired RATE OF PAY?" (Workday, Detroit) matched
        # nothing here, so a US pay question reached the model and came
        # back as a paragraph in Turkish Lira.
        "rate of pay", "desired rate", "expected rate", "wage", "wages", "minimum pay",
        "remuneration", "how much do you expect", "how much would you like to earn",
        # Invesco: "What would you expect to earn per year" got a model's 50000.
        "expect to earn", "like to earn", "hope to earn", "wish to earn",
        "gehaltsvorstellung", "gehaltswunsch", "wunschgehalt",
    )) and _salary_owns_label(own):
        return "SALARY_EXPECTATION"

    if _contains_any(text, ("relocat", "relocation", "umzug")):
        # "WHICH COUNTRY would you relocate to?" names a place, not a yes/no
        # (bridge351: every model said "Portugal" and the yes/no firewall
        # refused it five times).
        if _contains_any(own, ("which country", "which countries", "which city", "which cities",
                               "which location", "where would you", "what country", "what city")):
            return "PREFERRED_LOCATION"
        return "WILLING_TO_RELOCATE"

    if _contains_any(text, (
        "during weekends", "work weekends", "weekend work", "on weekends",
        "public holidays", "bank holidays", "shift work",
        "hafta sonu", "wochenendarbeit",
    )):
        return "WEEKEND_WORK"

    if _contains_any(text, ("willing to travel", "ready to travel", "able to travel", "available to travel", "open to travel",
        "travel requirement", "business travel", "travel willingness",
        "much are you ready to travel", "reisebereitschaft", "seyahat engeli",
        "seyahat edebilir")):
        return "WILLING_TO_TRAVEL"

    if own in {"country", "land", "pays", "pais", "país", "ulke", "ülke"}:
        # On an application/contact form a bare Country field is almost always
        # the applicant's residence/contact country. Phone-dial country is
        # classified earlier and citizenship/nationality have explicit labels.
        return "RESIDENCE_COUNTRY"

    if options and _is_job_location_preference(own):
        return "JOB_LOCATION_PREFERENCE"
    # Fielmann (Workday) asks "Location request 1/2/3": a branch the
    # applicant would like, not an essay. Unclassified, each box got a
    # nine-sentence relocation paragraph.
    if _contains_any(own, (
        "preferred location", "expected location", "preferred office", "preferred work location",
        "location request", "location preference", "desired location",
        "desired work location", "wunschstandort", "standortwunsch",
        "bevorzugter standort", "gewunschter standort", "gewünschter standort",
        "gewunschter einsatzort", "gewünschter einsatzort", "wunscharbeitsort",
        "ortswunsch", "wunschort", "standortpraferenz", "standortpräferenz",
    )):
        return "PREFERRED_LOCATION"
    # "What is your current location? (Country)" asks the country: answered
    # with the city it was "Istanbul" in a country list (Traffit, Sterling).
    if _contains_any(own, ("current location", "where are you based")) and re.search(r"\b(?:country|land|pays|paese|pais|país|kraj|ülke|ulke)\b", own):
        return "RESIDENCE_COUNTRY"
    if _contains_any(own, ("current location", "current city", "where are you based")):
        return "CURRENT_LOCATION"
    if own in {"location", "office location"}:
        return "LOCATION"

    # THE ROWS NAME THE QUESTION WHEN THE LABEL DOES NOT.
    #
    # AFAS InSite (Neele-Vat) labels this picker "Informatiebron" under the
    # heading "Vacature eerste keer gezien bij" -- neither is in any phrase
    # list -- and its rows are Instagram of Facebook / Linkedin / Medewerker /
    # Overige / Vrienden / Zoekmachine. Unrecognised, it went to the model,
    # which said the applicant found the job on Instagram or Facebook. The
    # brands are spelled the same in every language, so the rows carry the
    # meaning the label withheld, and the referral policy then picks the
    # LinkedIn row it already knows how to pick.
    rows = [normalize_text(str(option)) for option in (options or [])]
    if 2 <= len(rows) <= 15:
        brands = {
            brand for brand in (
                "linkedin", "indeed", "facebook", "instagram", "google",
                "monster", "glassdoor", "xing", "stepstone", "twitter",
                "tiktok", "youtube",
            )
            if any(brand in row for row in rows)
        }
        if len(brands) >= 2:
            return "REFERRAL_SOURCE"

    # Nothing above recognised this label. Measured on a 179-question
    # European corpus, that is where 140 of 141 misses landed: Czech,
    # Danish, Norwegian and Finnish forms scored zero because every rule
    # above is written in English. The lexicon is consulted last so it can
    # only add coverage - it can never outrank a rule that already fired.
    try:
        from .lexicon import lookup as _lexicon_lookup

        found = _shape_allows(_lexicon_lookup(label, context), kind)
    except Exception:  # noqa: BLE001 - classification must never raise
        found = ""
    return found or "UNKNOWN"


def dependency_hint(label: str, context: str = "") -> dict[str, str]:
    # Workday SMS consent asks its own Yes/No question, then explains "If
    # Yes ...". That explanation does not depend on the preceding language.
    head, separator, _ = str(label or "").partition("?")
    if separator and re.match(
        r"\s*(?:would|do|does|are|is|have|has|can|will"
        r"|haben|hast|sind|bist|ist|konnen|konnten|wurden|waren|besitzen|verfugen|mochten|durfen)\b",
        _text(head),
    ):
        return {}
    # A German question that asks its own yes/no before "Wenn ja, ..." is the
    # parent, however its verb is conjugated ("Wurdest du ... geworben?").
    if separator:
        from .lexicon import looks_german

        if looks_german(head) and not re.match(r"\W*(?:falls|wenn|sofern|bei)\b", _text(head)):
            return {}
    text = _text(label, context)
    # German asks the same conditions: "Falls ja, nennen Sie ...", "Wenn nein,
    # ...", "Bei Sonstiges bitte angeben". Read in English only, Diehl's
    # referral-name box was answered under a No.
    if _contains_any(text, ("if you selected other", "if selected other", "if other")) or re.search(
        r"\b(?:falls|wenn|bei|sofern) (?:sonstiges|sonstige|andere|anderes)\b", text,
    ):
        return {"condition": "OTHER_SELECTED", "effect": "FOLLOWUP_REQUIRED"}
    # A NAMED ROW OF THE LIST ABOVE. Rippling: 'If "Czech" is selected what is
    # your proficiency level in Czech?' under "Which language(s) do you
    # speak? English" was answered although Czech was never chosen.
    named = re.match(
        r"""\W*if\s+["'“”‘’]?([^"'“”‘’?]{2,40}?)["'“”‘’]?\s+(?:is|was|are|were)\s+(?:selected|chosen|checked|ticked)\b""",
        str(label or ""), re.I,
    ) or re.match(
        r"""\W*if\s+you\s+(?:selected|chose|checked|ticked)\s+["'“”‘’]([^"'“”‘’]{2,40})["'“”‘’]""",
        str(label or ""), re.I,
    )
    if named and normalize_text(named.group(1)) not in {"yes", "no", "other", "this", "it", "that"}:
        return {"condition": "NAMED_SELECTED", "effect": "FOLLOWUP_REQUIRED", "option": named.group(1).strip()}
    # Nadara: "If the previous answer is 'Yes', please provide: 1) Full name
    # of employee..." got the applicant's own name under a No.
    previous = re.search(
        r"\bif\s+(?:the\s+|your\s+)?(?:previous|above|prior|preceding|last)\s+"
        r"(?:answer|response|question)\s+(?:is|was)\W+(yes|no)\b",
        text,
    )
    if previous:
        return {
            "condition": "PARENT_YES" if previous.group(1) == "yes" else "PARENT_NO",
            "effect": "FOLLOWUP_REQUIRED",
        }
    if re.search(r"\bif\s+yes\b|\b(?:falls|wenn|sofern|bei) ja\b|\bzo ja\b|\bsi oui\b", text):
        return {"condition": "PARENT_YES", "effect": "FOLLOWUP_REQUIRED"}
    if re.search(r"\bif\s+no\b|\b(?:falls|wenn|sofern|bei) nein\b|\bzo nee\b|\bsi non\b", text):
        return {"condition": "PARENT_NO", "effect": "FOLLOWUP_REQUIRED"}
    # "If so which Long View office?" opens with its condition: it exists only
    # for a Yes above it, and was answered Toronto under a No. Only a label
    # that STARTS with it -- "Any non-compete? If so, describe" is its own parent.
    # "If you are requesting an accommodation, please provide additional
    # information" follows "Are you requesting an accommodation?" and exists
    # only for its Yes. Greenhouse's box got the closing paragraph under a No.
    if re.match(
        r"\W*if\s+you\s+(?:are|were|have|had|do|did|require|need|(?:answered|responded|replied|said|indicated|selected|chose|checked)\W+yes)\b",
        _text(label),
    ):
        return {"condition": "PARENT_YES", "effect": "FOLLOWUP_REQUIRED"}
    if re.match(r"\W*(?:if\s+so|falls\s+zutreffend|wenn\s+zutreffend)\b", _text(label)):
        return {"condition": "PARENT_YES", "effect": "FOLLOWUP_REQUIRED"}
    return {}


#: Everything from a trailing bracket, or from the conditional/imperative that
#: tells the applicant what to write, to the end of the label. Anchored at a
#: word boundary so "Please explain ..." as the WHOLE label leaves no head and
#: is classified as it always was.
_TRAILING_INSTRUCTION_RX = re.compile(
    r"\s*[\(\[\{].*$"
    r"|\s*\bif\s+(?:yes|so|no|not|any|applicable|selected|checked|you|your|this|that|the\s+answer)\b.*$"
    r"|\s*\b(?:please|kindly)\s+(?:briefly\s+)?(?:explain|describe|detail|elaborate|provide|specify|share|clarify|list|state|tell)\b.*$",
    re.I | re.S,
)


def _question_head(label: str) -> str:
    """The question itself, without the instruction that trails it."""
    raw = str(label or "").strip()
    head = _TRAILING_INSTRUCTION_RX.sub("", raw).strip(" \t\r\n-–—:;,.*")
    # Too little left to be a question of its own ("Visa (see below)").
    return head if len(head) >= 12 else ""


def asks_for_detail(question: str) -> bool:
    """The question also asks the applicant to describe, not only to count.

    "How many years of experience do you have relevant to this position?
    Please also detail any transferable experience that may benefit this
    role." (Lever, Long View) wants the number AND the prose behind it.
    """
    return _contains_any(_text(question), (
        "please also detail", "please detail", "detail any", "describe",
        "explain", "elaborate", "tell us about", "transferable",
        "give examples", "provide examples", "provide details", "please list",
        # Datacom: "How many years ...? Could you share some examples of ..."
        # got a bare "3".
        "share some examples", "share examples", "some examples", "for example",
        "give an example", "provide an example",
        # "Please provide a brief explanation" does not contain "explain":
        # explanation is spelled with an n. The box that asked for it received
        # a bare "Yes" from the sponsorship policy, and the applicant read as
        # authorized in a country the applicant has never lived in.
        "explanation", "clarify", "clarification", "in your own words",
        "share more", "provide context", "more detail", "further detail",
        "if yes please", "if so please", "if applicable please",
        "what visa sponsorship", "which visa sponsorship", "what type of visa",
        "which type of visa", "what kind of sponsorship", "which work permit",
        "aciklama", "aciklayin", "kisaca acikla", "belirterek acikla",
        "erlautern", "erklaren", "erklarung", "begrunden", "begrundung",
        "toelichting", "uitleg", "expliquez", "explication", "explique",
        "explicacion", "spiegare", "spiegazione",
        # A COMPOUND QUESTION IS A SENTENCE TO ANSWER, NOT A LIST TO PASTE.
        # "Which programming language(s) are you the most proficient in? And
        # how many years of experience with each?" got "Python, Java, C++";
        # "Do you have hands on experience with OKTA or Entra? If so, how
        # many years?" got a bare "3".
        "if so", "if yes", "with each", "for each", "and how many",
        "and how long", "and which", "and what", "and why", "and how",
        "what experience", "which experience", "how have you", "how do you",
        "what tools", "which tools", "what technologies", "which technologies",
    ))


def bare_no_is_asked_for(question: str, value: str) -> bool:
    """"If yes, indicate the name. If not, answer no." wants exactly that word.

    Coeur's referral box: every No was refused as too short for a box that
    names a detail, and the job was given up (2026-12-26).
    """
    if _text(value) not in {"no", "none", "n/a", "n a", "not applicable"}:
        return False
    return bool(re.search(
        r"(?i)\bif (?:not|no|none|not applicable|n/a)\b[\s,:;-]*(?:then )?(?:please )?"
        r"(?:answer|type|write|enter|state|put|say|indicate|respond|reply)(?: with)?[\s:]*[\"'\u201c\u2018]?(?:no|none|n/?a|not applicable)\b",
        str(question or "")))


def open_question(question: str) -> bool:
    """A long what/which/how/why question typed into a free box."""
    text = _text(question)
    words = text.split()
    return len(words) >= 8 and bool(words) and words[0] in {
        "what", "which", "how", "why", "describe", "tell", "please",
        "welche", "welcher", "welches", "wie", "warum", "was",
        "quel", "quels", "quelle", "comment", "pourquoi",
        "cual", "cuales", "como", "por",
        "hangi", "nasil", "neden", "ne",
    }


_ISO_CURRENCIES = frozenset({
    "AED", "AUD", "BGN", "BRL", "CAD", "CHF", "CNY", "CZK", "DKK", "EUR", "GBP",
    "HKD", "HUF", "IDR", "ILS", "INR", "JPY", "KRW", "MXN", "MYR", "NOK", "NZD",
    "PHP", "PLN", "RON", "RSD", "RUB", "SAR", "SEK", "SGD", "THB", "TRY", "TWD",
    "UAH", "USD", "VND", "ZAR",
})


_LABEL_FILLER = {
    "", "amount", "value", "expected", "expectation", "expectations", "gross", "net",
    "annual", "annually", "yearly", "monthly", "per", "year", "month", "hour", "eur",
    "usd", "gbp", "chf", "number", "answer", "your", "minimum", "maximum", "min", "max",
    "from", "to", "in", "the", "a", "required", "optional", "please", "specify", "enter",
}


def _salary_owns_label(own: str) -> bool:
    """Salary words in the CONTEXT decide only for a label that names nothing.

    Dstny's "Motivation (not required)" textarea shared a fieldset with "What
    are your salary expectations"; read with its context it became a salary
    question and got 25000. A label that names its own topic keeps it.
    """
    words = [w for w in __import__("re").split(r"[^a-z0-9]+", str(own or "").lower()) if w]
    if not words:
        return True
    salary_rx = __import__("re").compile(
        r"salar|compens|pay|wage|remunerat|gehalt|lohn|earn|rate|loon|salaire|sueldo|stipend|ucret|maas"
    )
    if any(salary_rx.search(w) for w in words):
        return True
    return all(w in _LABEL_FILLER or w.isdigit() for w in words)


def _currency_code_list(options) -> bool:
    """Rows that are (mostly) ISO currency codes: 'EUR', 'EUR - Euro', 'Euro (EUR)'."""
    import re as _re

    rows = [str(x or "").strip() for x in options if str(x or "").strip()]
    if len(rows) < 4:
        return False
    hits = sum(
        1 for row in rows
        # "EUR 40,000 - 50,000" is a salary band, not a currency row.
        if not _re.search(r"\d", row) and len(row) <= 40
        # Manatal's rows read "TRYTurkish Lira": the code span touches the name.
        and (
            any(code in _ISO_CURRENCIES for code in _re.findall(r"(?<![A-Za-z])[A-Z]{3}(?![a-z])", row))
            # Hibob writes "COP $", "CLP $", "CVE": a bare code, a symbol at
            # most. Most of those codes are outside the set above.
            or _re.fullmatch(r"[A-Z]{3}(?:\s+[^\w\s]{1,4})?", row)
            # ...and its painted list shows only the name ("Euro", "US Dollar").
            or _CURRENCY_NAME_RX.search(row)
        )
    )
    # DOD, CIA, DIA, NSA are three capitals too: CACI's "which agency sponsored
    # the clearance?" was answered "USD" (2026-12-25). A currency list holds
    # at least two currencies anybody knows.
    known = sum(1 for row in rows if _CURRENCY_NAME_RX.search(row) or any(
        code in _ISO_CURRENCIES for code in _re.findall(r"(?<![A-Za-z])[A-Z]{3}(?![a-z])", row)))
    return hits >= 4 and hits >= 0.6 * len(rows) and known >= 2


_CURRENCY_NAME_RX = re.compile(
    r"\b(dollars?|euros?|pounds?|lira|lire|francs?|krona|kronor|krone|kroner|yen|yuan|renminbi"
    r"|rupees?|rupiah|pesos?|real|reais|rand|zloty|forint|dirhams?|riyals?|rials?|dinars?|won"
    r"|baht|ringgit|shekels?|koruna|leu|lei|lev|kuna|hryvnia|rubles?|roubles?|naira|birr|shilling)\b",
    re.I,
)


_PAY_PERIOD_RX = re.compile(
    r"\b(hourly|daily|weekly|bi-?weekly|monthly|yearly|annual(?:ly)?|per (?:hour|day|week|month|year|annum))\b",
    re.I,
)
