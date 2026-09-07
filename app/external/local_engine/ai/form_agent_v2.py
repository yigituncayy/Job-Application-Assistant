from __future__ import annotations

"""Shared semantic planner helpers for External Form Agent v2.

This module is deliberately provider-agnostic.  It gives both the deterministic
FormEngine and the LLM runtime the same intent vocabulary, option matching and
answer-compatibility rules so a model can never reinterpret a work-authorization
question as a country field (the WIZ failure that motivated v66).
"""

import re
import unicodedata
from typing import Any, Iterable

from .... import obs


def normalize_text(value: Any) -> str:
    """Small dependency-free normalizer used by the semantic layer."""
    raw = unicodedata.normalize("NFKD", str(value or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = raw.casefold().replace("ı", "i")
    # This module keeps its own normalizer, so the Greek/Cyrillic fix in
    # utils.normalize_text did not reach the semantic layer - the most
    # important classification path in the engine. Without these ranges a
    # Greek "Ναι" or a Bulgarian "Да" normalised to the empty string, so a
    # yes/no question from those markets could never be answered.
    raw = re.sub(r"[^a-z0-9+Ͱ-Ͽἀ-῿Ѐ-ӿ]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def find_option(value: str, options: Iterable[str]) -> str | None:
    """Conservative option matcher: exact normalized match before containment."""
    wanted = normalize_text(value)
    if not wanted:
        return None
    pairs = [(normalize_text(opt), str(opt)) for opt in options if str(opt).strip()]
    for norm, original in pairs:
        if norm == wanted:
            return original
    # Containment is useful for forms such as "Turkey (+90)" but avoid tiny
    # aliases (e.g. No/Ne) accidentally matching unrelated long labels.
    if len(wanted) >= 4:
        matches = [
            original for norm, original in pairs
            if len(norm) >= 4 and (wanted in norm or norm in wanted)
        ]
        if len(matches) == 1:
            return matches[0]
    return None


STRUCTURED_KINDS = {"select", "combobox", "radio", "checkbox", "checkbox_group"}


_BOOL_INTENTS = {
    "WORK_AUTHORIZATION",
    "VISA_SPONSORSHIP",
    "FUTURE_OPPORTUNITIES_CONSENT",
    "MARKETING_CONSENT",
    "FORMER_EMPLOYEE",
    "CURRENT_TARGET_EMPLOYEE",
    "WILLING_TO_RELOCATE",
    "WILLING_TO_TRAVEL",
    "WEEKEND_WORK",
    "APPLICATION_PRIVACY_CONSENT",
    "DRIVER_LICENSE",
    "PASSPORT",
    "WORK_MODE",
    "COMMUTABLE_DISTANCE",
    "REGIONAL_RESIDENTIAL_EXPERIENCE",
    "EMPLOYEE_REFERRAL",
    "NON_COMPETE",
    "IT_EDUCATION_TRAINING",
    "LANGUAGE_FLUENCY",
    "WORK_HISTORY_CURRENT",
    "EDUCATION_HISTORY_CURRENT",
}

_COUNTRY_INTENTS = {
    "SALUTATION",
    "RESIDENCE_COUNTRY",
    "RESIDENCE_COUNTRY_DETAIL",
    "JOB_LOCATION_PREFERENCE",
    "CITIZENSHIP_COUNTRY",
    "CITIZENSHIP_COUNTRY_DETAIL",
    "NATIONALITY",
}


_PROFILE_INTENTS = {
    "PROFILE_FIRST_NAME",
    "PROFILE_LAST_NAME",
    "PROFILE_FULL_NAME",
    "PROFILE_EMAIL",
    "PROFILE_PHONE",
    "PROFILE_LINKEDIN_URL",
    "PROFILE_STREET_ADDRESS",
    "PROFILE_CITY",
    "PROFILE_STATE",
    "PROFILE_POSTAL_CODE",
}


#: Wordings that bind a field to a PAST relationship with the hiring company
#: rather than to the applicant. Workday asks "Have you previously worked at
#: Flex?" and then, conditionally, for the worker id and the company email
#: address used back then. The email box says "email address", so the profile
#: firewall claimed it and typed the applicant's personal address into a field
#: that only a returning employee can fill -- on a live application, directly
#: under a "Yes" that was also wrong.
_PRIOR_EMPLOYMENT_MARKERS: tuple[str, ...] = (
    "when you were a worker", "when you were an employee",
    "when you worked here", "when you worked for us", "while employed",
    "during your employment", "during your previous employment",
    "your previous employment with", "your prior employment",
    "prior worker", "previous worker", "former worker",
    "prior employee", "previous employee id", "former employee",
    "prior worker id", "worker id", "employee id", "employee number",
    "personnel number", "badge number", "as a former",
    "if you previously worked", "if you have previously worked",
    "if you are a former", "if yes, please provide",
)

#: "Are you a former employee?" is the QUESTION, not one of its follow-up
#: boxes, and both lists would otherwise claim it.
_PRIOR_EMPLOYMENT_QUESTION_MARKERS: tuple[str, ...] = (
    "are you a former", "are you an ex", "have you", "did you", "were you",
    "waren sie", "haben sie",
)


#: "Have you worked here before?" Workday asks it on nearly every application
#: and the classifier only knew four wordings, so the commonest one --
#: "Have you previously worked at <company>?" -- went to a model, which
#: answered YES on a live application to a company the applicant has never
#: worked for.
_FORMER_EMPLOYEE_MARKERS: tuple[str, ...] = (
    "ever been an employee", "previous employee", "former employee",
    "employee intern student ambassador", "previously employed by",
    "previously employed with", "previously employed at",
    "have you ever worked for this company", "have you worked for us before",
    "have you previously worked", "have you ever worked at",
    "have you ever worked for", "have you worked at",
    "did you work for", "worked for us previously", "worked here before",
    "are you a former", "are you a rehire", "rehire", "boomerang",
    "have you been employed by", "past employment with",
    "waren sie bereits", "schon einmal bei uns", "frueher bei uns",
    "früher bei uns", "daha once calistiniz", "daha önce çalıştınız",
)


#: Legal-form noise that says nothing about which company this is.
_COMPANY_SUFFIXES: tuple[str, ...] = (
    "inc", "incorporated", "llc", "ltd", "limited", "plc", "corp",
    "corporation", "co", "company", "gmbh", "ag", "kg", "mbh", "bv", "nv",
    "sa", "sas", "sarl", "spa", "srl", "sl", "ab", "as", "oy", "oyj",
    "aps", "sp z o o", "sro", "as", "a s", "a ş", "as ", "ltd sti",
    "sti", "holding", "group", "international", "global", "technologies",
    "technology", "solutions", "services", "systems",
)


def _company_tokens(value: str) -> set[str]:
    """The words that actually identify a company."""
    probe = normalize_text(value)
    if not probe:
        return set()
    return {
        token for token in probe.split()
        if token and token not in _COMPANY_SUFFIXES and len(token) > 1
    }


def _worked_for_company(
    applicant: dict[str, Any] | None,
    facts: dict[str, Any] | None,
    job: dict[str, Any] | None,
) -> bool:
    """Is the hiring company one of the employers on the applicant's record?

    Deliberately conservative in both directions: an empty history or an
    unnamed company answers "unknown" (True), so the caller declines to
    answer rather than claiming never to have worked somewhere.
    """
    wanted = _company_tokens(_text(dict(job or {}).get("company")))
    if not wanted:
        return True
    rows = list(dict(applicant or {}).get("work_experience") or [])
    rows += list(dict(facts or {}).get("work_experience") or [])
    known: list[set[str]] = []
    for row in rows:
        if isinstance(row, dict):
            known.append(_company_tokens(_text(row.get("company") or row.get("employer"))))
        else:
            known.append(_company_tokens(_text(row)))
    current = _text(_fact(facts, applicant, "current_company", "current_employer"))
    if current:
        known.append(_company_tokens(current))
    if not any(known):
        return True
    return any(tokens and (tokens <= wanted or wanted <= tokens) for tokens in known)


#: Rows that assert a right this applicant does not have. A Turkish citizen
#: resident in Istanbul is not an EU/EEA/Swiss national, holds no settled
#: status anywhere outside Türkiye, and needs a permit for every role this bot
#: applies to abroad. An option saying otherwise is a false statement to an
#: employer, whatever matched it.
_FREE_MOVEMENT_CLAIMS: tuple[str, ...] = (
    # Named permits the applicant does not hold. The Austrian list offered
    # "RWR card / RWR + / EU Blue card / Student work permit / Job seeker
    # Visa" beside the EU-citizen row: every one of them is a claim to hold a
    # document he has never been issued.
    "blue card", "blaue karte", "rwr", "red white red", "rot weiss rot",
    "student work permit", "student permit", "student visa",
    "job seeker visa", "jobseeker visa", "work permit available",
    "permit available", "valid work permit", "hold a work permit",
    "holds a work permit", "have a work permit", "existing work permit",
    "residence permit available", "aufenthaltstitel vorhanden",
    "eu citizen", "eu national", "eu eea", "eea citizen", "eea national",
    "european citizen", "european union citizen", "swiss citizen",
    "citizen of the eu", "citizen of an eu", "eu passport",
    "no need for a work permit", "no need to for work permit",
    "no work permit needed", "no work permit required",
    "do not need a work permit", "don t need a work permit",
    "work permit not required", "no visa required", "no visa needed",
    "permanent resident", "settled status", "indefinite leave",
    "citizen of this country", "national of this country",
    "keine arbeitserlaubnis", "eu burger", "eu burgerin",
)


def _claims_free_movement(option: str) -> bool:
    """True when an option asserts a right to work that does not exist here."""
    probe = normalize_text(option)
    if not probe:
        return False
    if "non eu" in probe or "non eea" in probe or "third country" in probe:
        return False
    return any(normalize_text(claim) in probe for claim in _FREE_MOVEMENT_CLAIMS)


def refers_to_prior_employment(text: str) -> bool:
    """True when a field belongs to the "did you work here before" chain.

    Kept public because the FormEngine profile firewall has to consult it too:
    that firewall runs BEFORE any planner, so a guard only in the intent
    classifier would arrive after the box was already filled.
    """
    probe = normalize_text(text)
    if not probe:
        return False
    if any(
        normalize_text(marker) in probe
        for marker in _PRIOR_EMPLOYMENT_QUESTION_MARKERS
    ):
        return False
    return any(normalize_text(marker) in probe for marker in _PRIOR_EMPLOYMENT_MARKERS)


def _own_profile_intent(label: str, kind: str = "") -> str:
    """Classify authoritative identity/contact fields from their OWN label/type only.

    Surrounding section text is intentionally ignored.  This is the safety
    boundary that prevents a nearby question such as ``Visa Sponsorship`` from
    turning First Name / Email / Phone into a legal yes/no field.
    """
    own = _strip_required_decoration(normalize_text(label))
    k = str(kind or "").casefold()
    # An identity field the applicant can answer, or a detail only a returning
    # employee has? The second is not a profile fact at all.
    if refers_to_prior_employment(own):
        return ""
    if k == "email" or re.search(r"(^|\b)(e ?mail|email address|emailadresse)(\b|$)", own):
        return "PROFILE_EMAIL"
    if k == "tel" or re.search(r"(^|\b)(phone|phone number|telephone|mobile|gsm)(\b|$)", own):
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
    if re.search(r"(^|\b)(postal code|postcode|post code|zip code|zip)(\b|$)", own):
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


#: Verbs that turn a permit question from "do you hold one" into "do you need
#: one". The two have OPPOSITE truthful answers for this applicant, and the
#: engine used to answer both from the work-authorization rule: a live Spanish
#: application was told "No" to "Do you require support for a work permit for
#: the country you're applying for?", which reads as needing no sponsorship at
#: all. That row is still in external_local_memory.db as VERIFIED.
_PERMIT_NEED_VERBS: tuple[str, ...] = (
    "require", "requires", "will you require", "do you require",
    "need", "needs", "do you need", "will you need",
    "benotigen", "benötigen", "brauchen", "nodig", "besoin",
    "gerekiyor", "ihtiyac", "ihtiyaç",
)

#: The thing being needed. "support" is deliberately absent: an IT Support
#: role would match it in any sentence.
_PERMIT_NOUNS: tuple[str, ...] = (
    "work permit", "work visa", "residence permit", "visa",
    "sponsorship", "work authorization", "work authorisation",
    "arbeitserlaubnis", "werkvergunning", "calisma izni", "çalışma izni",
)


def _asks_whether_a_permit_is_needed(text: str) -> bool:
    """True for "do you NEED a permit", false for "do you HOLD one"."""
    probe = normalize_text(text)
    if not probe:
        return False
    return (
        any(normalize_text(verb) in probe for verb in _PERMIT_NEED_VERBS)
        and any(normalize_text(noun) in probe for noun in _PERMIT_NOUNS)
    )


def _own_high_confidence_intent(label: str, kind: str = "", options: list[str] | None = None) -> str:
    """Return intent from the current field's own wording before nearby context.

    Real ATS wrappers frequently include the previous/next question text in a
    field's ``context_text``.  Context is useful only for genuinely ambiguous
    controls; it must never override an explicit current-field label.
    """
    own = _strip_required_decoration(normalize_text(label))
    profile = _own_profile_intent(label, kind)
    if profile:
        return profile

    def has(*needles: str) -> bool:
        return any(normalize_text(x) in own for x in needles)

    # "DO YOU HAVE ANY CONCERNS WITH X?" ASKS ABOUT THE OBJECTION, NOT ABOUT X.
    # The words inside the question -- an on-site schedule, a federal
    # background investigation -- otherwise carry the classification and get
    # answered as if the question had asked about them. Both were answered
    # "Yes" on the Devis form: the applicant objecting to the job's own terms.
    if has(
        "any concerns", "have concerns", "any objection", "any objections",
        "any issues with", "any problem with", "any problems with",
        "any hesitation", "any reservations",
    ):
        return "NO_CONCERNS"

    if has("country of citizenship below", "specify your country of citizenship", "citizenship country below", "other citizenship country"):
        return "CITIZENSHIP_COUNTRY_DETAIL"
    if has("if you selected other", "if selected other", "if other", "specify your country", "country of residence below", "please specify your country", "other country"):
        return "RESIDENCE_COUNTRY_DETAIL"
    if _asks_whether_a_permit_is_needed(own):
        return "VISA_SPONSORSHIP"
    if has("citizenship employment eligibility", "employment eligibility",
           "citizenship work eligibility", "work eligibility status"):
        return "WORK_AUTHORIZATION"
    if has("legally authorized to work", "legally authorised to work", "authorized to work", "authorised to work", "eligible to work", "right to work", "work permit", "work authorization", "work authorisation", "wettelijk bevoegd", "arbeitserlaubnis", "arbeitsberechtigung", "legally entitled to work", "entitled to work", "entitlement to work", "legal right to work", "lawfully authorized to work", "legally able to work", "permanent resident", "citizen or permanent resident") and not has("sponsor", "visa sponsorship", "sponsorship"):
        return "WORK_AUTHORIZATION"
    if has("visa sponsorship", "require sponsorship", "need sponsorship", "sponsorship", "work visa", "employer sponsorship", "visa support", "sponsor you"):
        return "VISA_SPONSORSHIP"
    if has("retain your data", "keep your data", "future opportunities", "future roles", "future vacancies", "talent pool", "candidate pool", "12 months", "bewaren voor toekomstige", "toekomstige vacatures"):
        return "FUTURE_OPPORTUNITIES_CONSENT"
    if has(
        "marketing", "newsletter", "promotional", "promotions",
        "commercial email", "offers and news", "product updates",
        "marketing communications", "nieuwsbrief", "promotionele",
        "nieuws en updates", "summits en kennisevenementen",
        "werbung", "werbliche informationen",
    ):
        return "MARKETING_CONSENT"
    if has("privacy policy", "privacy notice", "data processing", "processing my personal data", "candidate privacy", "application privacy", "agree to the privacy", "consent to processing", "privacy beleid", "privacyverklaring", "datenschutzerklarung", "datenschutzerklärung", "verarbeitung meiner personenbezogenen daten", "kvkk", "kisisel verilerin", "kişisel verilerin") and not has("marketing", "newsletter", "future opportunities", "talent pool"):
        return "APPLICATION_PRIVACY_CONSENT"
    if has(
        "disability", "disabled", "medical condition", "health condition", "health information",
        "criminal record", "criminal history", "conviction", "convicted",
        "felony", "misdemeanor", "misdemeanour", "adli sicil", "saglik", "sağlık",
        "ethnicity", "race", "religion", "sexual orientation", "veteran status",
        "government official", "politically exposed", "referred from a government official",
        "related to or in a relationship with anyone who works", "family member close friend",
    ):
        return "SENSITIVE_MANUAL"
    if has("gender", "race", "ethnicity", "veteran", "disability status", "voluntary self identification", "self-identification", "demographic", "sex", "pronoun", "self identify", "hispanic or latino"):
        return "VOLUNTARY_DEMOGRAPHICS"
    if has(
        "vocational training in information technology", "vocational training in it",
        "training in information technology", "it education", "education in it",
        "information technology education", "computer science education",
        "computer engineering education", "it qualification", "information technology qualification",
        "degree in information technology", "degree in computer science", "degree in computer engineering",
        "relevant it education", "technical education in it",
    ):
        return "IT_EDUCATION_TRAINING"
    # Education editors frequently use one-word labels. These are explicit
    # profile facts and must not be sent to an LLM merely because the ATS
    # mounted them as a custom combobox.
    if own in {
        "school", "school university", "university", "college",
        "educational institution", "institution name", "school name",
    } or has("university or school", "school or university"):
        return "EDUCATION_SCHOOL"
    if has("degree name", "name of degree", "degree programme", "degree program"):
        return "EDUCATION_DEGREE_NAME"
    if own in {
        "degree", "degree type", "qualification", "academic degree",
        "education degree", "level of degree",
    } or has("degree level", "level of degree"):
        return "HIGHEST_EDUCATION"
    if own in {
        "discipline", "major", "field of study", "study field",
        "education field", "subject", "specialization", "specialisation",
    }:
        return "EDUCATION_DISCIPLINE"
    if has("highest education obtained", "highest level of education", "highest education", "education level", "highest degree", "highest qualification", "highest completed education", "highest education completed", "completed education", "hochster abschluss", "höchster abschluss", "en yuksek egitim", "en yüksek eğitim"):
        return "HIGHEST_EDUCATION"
    language_named = re.search(
        r"\b(english|german|deutsch|french|francais|dutch|nederlands|spanish|espanol|italian|italiano|portuguese|portugues|polish|polski|russian|ukrainian|czech|cesky|slovak|slovenian|croatian|serbian|bosnian|bulgarian|romanian|hungarian|magyar|greek|swedish|svenska|norwegian|danish|dansk|finnish|suomi|estonian|latvian|lithuanian|turkish|turkce|arabic|albanian|macedonian|maltese|irish|icelandic|catalan|basque|flemish)\b",
        own,
    )
    language_ability = has(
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
    )
    if language_named and language_ability:
        return "LANGUAGE_FLUENCY"
    if has("how soon can you start") and has("in days", "days"):
        return "START_DELAY_DAYS"
    if has("hours per week", "weekly hours", "hours are you available", "availability per week"):
        return "WEEKLY_AVAILABILITY_HOURS"
    if has("specific role and background", "role and background", "professional background", "briefly describe your background"):
        return "ROLE_BACKGROUND_SUMMARY"
    if "google sheets" in own and has("daily work", "specifically use", "what do you use"):
        return "GOOGLE_SHEETS_USAGE"
    if "google slides" in own and has("daily work", "specifically use", "what do you use"):
        return "GOOGLE_SLIDES_USAGE"
    if "google docs" in own and has("daily work", "specifically use", "what do you use"):
        return "GOOGLE_DOCS_USAGE"
    if has("when can you start", "start date", "date available", "available date", "available to start", "availability", "earliest start", "start availability", "wanneer kun je beginnen", "eintrittstermin"):
        return "START_AVAILABILITY"
    # A "TITLE" IS FOUR DIFFERENT QUESTIONS AND THE OPTIONS SAY WHICH.
    #
    # Mr/Mrs is a form of address, DI/Mag./BSc/PhD is an academic degree,
    # "Senior Engineer" is a job, and a free-text box beside First Name is the
    # honorific again. The SALUTATION rule below matches on wording -- "Titel",
    # "Titolo", "Titre" -- so a German tenant offering academic titles under
    # exactly that word would be answered "Herr", find no such option and be
    # left empty. A recognisable degree list wins over any of those words.
    if looks_like_degree_options(options) and not looks_like_salutation_options(options):
        return "ACADEMIC_DEGREE_TITLE"

    # V110 SALUTATION. Measured: "Title", "Salutation", "Anrede", "Titolo",
    # "Titre", "Aanhef" and "Unvan" ALL returned UNKNOWN, so a required
    # "Titolo*" dropdown got action=skip_optional and was left empty. The
    # profile already carries `honorific` and utils already knows how to map
    # Mr/Sig./Herr onto whatever the widget offers - nothing routed to it.
    #
    # "Title" alone is ambiguous (job title), so it only counts when the
    # options look like forms of address.
    if has(
            "salutation", "how should we address you", "form of address",
            "anrede", "titel", "titolo", "titre de civilite", "civilite",
            "tratamiento", "aanhef", "hitap", "unvan",
        ):
        return "SALUTATION"
    if own in {"title", "titel", "titolo", "titre"} and _looks_like_salutation_options(options):
        return "SALUTATION"
    if has("valid passport", "passport valid", "hold a passport", "have a passport", "passport number", "pasaport", "reisepass", "passeport", "passaporto", "pasaporte"):
        return "PASSPORT"
    if has("driver license", "driver's license", "drivers license", "drivers licence", "driver licence", "driving licence", "driving license", "driving permit", "fuhrerschein", "führerschein", "rijbewijs", "ehliyet"):
        return "DRIVER_LICENSE"
    if has("remote work", "work remotely", "hybrid work", "on-site", "on site", "onsite", "present on site", "be present on site", "work from office", "days per week in our office", "office days", "five days a week"):
        return "WORK_MODE"
    if has(
        "years of experience", "years experience", "how many years",
        "experience with", "experience using", "relevant work experience",
        "relevant experience", "jahr erfahrung", "jahre erfahrung",
        "anni totali di esperienza", "anni di esperienza",
        "esperienza professionale totale", "esperienza lavorativa totale",
    ) or re.search(r"\b(?:at least|minimum(?: of)?)?\s*\d+(?:[.,]\d+)?\+?\s*years?\b.*\bexperience\b", own):
        return "EXPERIENCE_YEARS"
    if own in {"language", "language name", "spoken language", "language spoken", "sprache", "taal"}:
        return "LANGUAGE_NAME"
    if has("english level", "english proficiency", "german level", "german proficiency", "language proficiency", "proficiency level", "language level", "language skills", "sprachkenntnisse"):
        return "LANGUAGE_PROFICIENCY"
    if has(
        "employee refer you", "employee referred you", "referred by an employee",
        "referred you by an employee", "were you referred by", "employee referral",
        "did an employee refer", "did a company employee refer",
    ):
        return "EMPLOYEE_REFERRAL"
    if has(
        "how did you hear", "where did you hear", "source of application",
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
    ):
        return "REFERRAL_SOURCE"
    if has(
        "area of interest", "career area", "career field", "field of interest",
        "functional area", "job family", "business area",
        "area it professionale", "area professionale it",
        "settore professionale", "area professionale",
    ):
        return "AREA_OF_INTEREST"
    if has("non compete", "non-compete", "noncompete", "restrictive covenant", "employment agreement with another employer"):
        return "NON_COMPETE"
    if has(
        "are you currently an employee", "currently an employee of",
        "are you an employee of", "current employee of",
        "are you currently a r&d employee", "are you currently a r d employee",
    ):
        return "CURRENT_TARGET_EMPLOYEE"
    if refers_to_prior_employment(own):
        return "FORMER_EMPLOYEE_DETAIL"
    if has(*_FORMER_EMPLOYEE_MARKERS):
        return "FORMER_EMPLOYEE"
    if has("country where you currently reside", "country do you currently reside", "country of residence", "residence country", "currently based in which country", "current country", "woonland", "land van verblijf"):
        return "RESIDENCE_COUNTRY"
    if has("country of citizenship", "citizenship country", "country citizenship", "citizen of which country", "staatsburgerschaft", "staatsbürgerschaft"):
        return "CITIZENSHIP_COUNTRY"
    if own in {"nationality", "nationaliteit", "nationalite", "nationalität"}:
        return "NATIONALITY"
    if has("phone country", "country code", "dial code", "calling code", "phone code"):
        return "PHONE_COUNTRY_CODE"
    if has("commutable distance", "commuting distance", "within commute", "commute to", "able to commute", "can you commute"):
        return "COMMUTABLE_DISTANCE"
    if has("residential experience", "residence experience", "lived in ireland", "lived in the uk", "lived in united kingdom", "have you lived in ireland", "have you lived in the uk"):
        return "REGIONAL_RESIDENTIAL_EXPERIENCE"
    if has("current job title", "current title", "present job title", "present title", "current position title"):
        return "CURRENT_JOB_TITLE"
    if has("current company", "current employer", "present employer", "employer name"):
        return "CURRENT_COMPANY"
    if has("notice period", "notice days", "kundigungsfrist", "kündigungsfrist"):
        return "NOTICE_PERIOD"
    if has("how would you like to be notified", "preferred notification", "notification method", "contact preference", "preferred method of contact", "preferred contact method", "preferred method of communication"):
        return "NOTIFICATION_METHOD"
    if has("notification language", "language for notifications", "preferred communication language"):
        return "NOTIFICATION_LANGUAGE"
    if has(
        "visibility as candidate", "candidate visibility",
        "make my data accessible to all relevant", "make my data accessible to siemens",
        "consider me for open positions", "consider me only for the job",
    ):
        return "CANDIDATE_VISIBILITY"
    if has("currency salary expectation", "salary expectation currency", "salary currency", "currency of salary"):
        return "SALARY_CURRENCY"
    if has("frequency salary expectation", "salary expectation frequency", "salary frequency", "pay frequency"):
        return "SALARY_FREQUENCY"
    if has(
        "salary", "compensation", "financial expectations", "expected pay",
        "desired pay", "pay expectation", "expected annual", "expected monthly",
        "expected hourly rate", "hourly rate", "pay rate",
        "gehaltsvorstellung", "gehaltswunsch", "wunschgehalt",
    ):
        return "SALARY_EXPECTATION"
    if has("relocat", "relocation", "umzug"):
        return "WILLING_TO_RELOCATE"
    if has("during weekends", "work weekends", "weekend work", "on weekends",
           "public holidays", "bank holidays", "shift work", "shifts",
           "hafta sonu", "wochenendarbeit"):
        return "WEEKEND_WORK"
    if has("willing to travel", "ready to travel", "able to travel", "open to travel",
        "travel requirement", "business travel", "travel willingness",
        "much are you ready to travel", "reisebereitschaft", "seyahat engeli",
        "seyahat edebilir"):
        return "WILLING_TO_TRAVEL"
    if own in {"country", "land", "pays", "pais", "país", "ulke", "ülke"}:
        return "RESIDENCE_COUNTRY"
    # A site picker WITH options is a different question from "where do you
    # live": it asks which offices the applicant accepts. classify_intent could
    # never return JOB_LOCATION_PREFERENCE, so the planner branch that ticks
    # every offered site was unreachable from the deterministic engine and only
    # an LLM could trigger it.
    if options and _is_job_location_preference(own):
        return "JOB_LOCATION_PREFERENCE"
    if has("preferred location", "preferred office", "preferred work location"):
        return "PREFERRED_LOCATION"
    if has("current location", "current city", "where are you based"):
        return "CURRENT_LOCATION"
    if own in {"location", "office location"}:
        return "LOCATION"
    return "UNKNOWN"


#: Headings that name an employment section outright.  The bare word
#: "Experience" is deliberately NOT here: it is too broad to own a field on its
#: own, exactly as the bare word "Education" is in the education card below.
EMPLOYMENT_SECTION_HEADINGS: tuple[str, ...] = (
    "employment history", "work history", "work experience",
    "professional experience", "career history", "previous employment",
    "employer 1", "employer 2", "employer 3", "employer 4",
    "berufserfahrung", "werkervaring", "expérience professionnelle",
    "experiencia laboral", "esperienza lavorativa", "iş deneyimi",
    "is deneyimi", "doświadczenie zawodowe",
)

#: A card that asks who you worked FOR.
_EMPLOYER_RX = re.compile(
    r"\b(company|employer|organisation|organization|firma|unternehmen"
    r"|entreprise|azienda|empresa|[sş]irket|kurum)\b",
    re.I,
)

#: ...and the KINDS of question that only ever sit beside it in one row.
#:
#: Counted by kind, not by word. "Current Job Title" mentions both "title" and
#: "job title"; that is one question, not two, and a form that asks only for a
#: current employer and a current title must keep its own meaning.
_EMPLOYMENT_ROW_KINDS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(job title|position title|title|position|role)\b", re.I),
    re.compile(r"\b(office location|work location|job location|employer city)\b", re.I),
    re.compile(r"\b(description|responsibilities|duties)\b", re.I),
    re.compile(r"\b(start date|end date|from|to|until)\b", re.I),
    re.compile(r"\b(currently work here|current position|is current position)\b", re.I),
    re.compile(r"\b(reason for leaving|supervisor|employment type|type of work)\b", re.I),
)


def employment_card_context(context: str) -> bool:
    """Is this text the inside of a repeatable employment card?

    Two ways to be sure, and a heading is only one of them.

    SmartRecruiters heads its card with the single word "Experience", which is
    too broad to trust on its own -- and with only the heading list, EVERY
    label on that card came back UNKNOWN: Title, Company, Description, From,
    To, "I currently work here". The card was unanswerable, and the one box
    that did get filled was filled by the model.

    So the second test is structural and needs no heading at all: a container
    that asks who you worked FOR, plus two or more KINDS of question that only
    ever sit beside that one. A stray "Current company / Current job title"
    pair on a general form clears the first bar and not the second -- that is
    one kind of question, not two -- and keeps its own employment-status
    meaning.
    """
    nearby = normalize_text(context)
    if any(marker in nearby for marker in EMPLOYMENT_SECTION_HEADINGS):
        return True
    if not _EMPLOYER_RX.search(nearby):
        return False
    return sum(1 for pattern in _EMPLOYMENT_ROW_KINDS if pattern.search(nearby)) >= 2


def _work_history_intent(label: str, context: str = "") -> str:
    """Classify atomic fields owned by a repeatable employment-history row.

    Short labels such as ``Employer`` and ``From (MM/YYYY)`` are common in
    legacy ATS forms.  They must be resolved from their own row/section before
    broad neighbouring text is considered; otherwise a nearby ``Salary`` label
    can turn every text box in the row into SALARY_EXPECTATION.
    """
    own = _strip_required_decoration(normalize_text(label))
    # All generic row labels require section ownership so a standalone current
    # employer question elsewhere keeps its separate employment-status meaning.
    if not employment_card_context(context):
        return ""
    if own in {"employer", "employer name", "company employer", "company name", "company"}:
        return "WORK_HISTORY_EMPLOYER"
    if own in {"job title", "position title", "role", "position", "title"}:
        return "WORK_HISTORY_JOB_TITLE"
    if own in {
        "job description", "role description", "position description",
        "responsibilities", "description of duties", "duties", "description",
    }:
        return "WORK_HISTORY_DESCRIPTION"
    if own in {"address city", "address/city", "employer address", "employer city",
               "work location", "office location", "job location"}:
        return "WORK_HISTORY_LOCATION"
    if _is_row_start_date(own):
        return "WORK_HISTORY_START_DATE"
    if _is_row_end_date(own):
        return "WORK_HISTORY_END_DATE"
    if own in {"supervisor", "supervisor name", "manager", "manager name"}:
        return "WORK_HISTORY_SUPERVISOR"
    if own in {"phone", "phone number", "telephone", "employer phone", "supervisor phone"}:
        return "WORK_HISTORY_PHONE"
    if own in {"salary", "previous salary", "ending salary", "starting salary"}:
        return "WORK_HISTORY_SALARY"
    if own in {"type of work", "employment type", "type of employment", "work type"}:
        return "WORK_HISTORY_TYPE"
    if own in {"reason for leaving", "leaving reason", "reason for departure"}:
        return "WORK_HISTORY_REASON_LEAVING"
    if own in {
        "is current position", "current position", "is this your current position",
        "currently working here", "current employment",
        # Workday's checkbox, verbatim.
        "i currently work here", "i currently work in this role",
        "this is my current position", "present position",
    }:
        return "WORK_HISTORY_CURRENT"
    return ""


#: A repeatable row's date labels. Workday writes "From (YYYY)" and
#: "To (Actual or Expected)"; Taleo writes "From MM/YYYY"; others write
#: "Start Date". The old matcher knew one of those three shapes, so a Workday
#: education card was left with empty required dates.
_ROW_DATE_NOISE = re.compile(
    # A date picker's PLACEHOLDER is not part of its question. SmartRecruiters
    # renders "From" over an input that says "Pick a date", the extractor joins
    # the two, and "from pick a date" matched none of the row-date shapes -- so
    # the required From and To of an employment card were never bound to the CV
    # row's start and end dates.
    r"\((?:[^)]*)\)|\b(?:mm|yy|yyyy|dd|month|year|actual or expected|expected|"
    r"aa|jjjj|tt)\b|"
    r"\b(?:pick|select|choose|enter)\s+a?\s*date\b|\btarih\s+se[cç]\w*\b|"
    r"\bdatum\s+w[äa]hlen\b|\bchoisir\s+une\s+date\b|\bseleccionar\s+fecha\b|"
    r"[/.\-]",
    re.I,
)


def _row_date_role(own: str) -> str:
    """"start" / "end" / "" for a repeatable row's date label."""
    probe = re.sub(r"\s+", " ", _ROW_DATE_NOISE.sub(" ", str(own or ""))).strip()
    if probe in {"from", "start", "start date", "date from", "started"}:
        return "start"
    if probe in {
        "to", "end", "end date", "date to", "graduation date", "until",
        "completion date", "ended",
    }:
        return "end"
    return ""


def _is_row_start_date(own: str) -> bool:
    return _row_date_role(own) == "start"


def _is_row_end_date(own: str) -> bool:
    return _row_date_role(own) == "end"


#: A card that asks WHERE you studied.
_SCHOOL_RX = re.compile(
    r"\b(school|university|college|institution|universit[eäà]t|hochschule"
    r"|universiteit|universidad|universidade|universit[àé]|okul|üniversite"
    r"|uniwersytet)\b",
    re.I,
)

#: ...and the KINDS of question that only ever sit beside it in one row.
_EDUCATION_ROW_KINDS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(degree|qualification|diploma|abschluss|titulo|título)\b", re.I),
    re.compile(r"\b(major|field of study|discipline|subject|specciali[sz]ation"
               r"|specialisation|specialization|studienfach)\b", re.I),
    re.compile(r"\b(school location|education location|city country)\b", re.I),
    re.compile(r"\b(start date|end date|graduation date|from|to|until)\b", re.I),
    re.compile(r"\b(currently study|current study|still studying)\b", re.I),
    re.compile(r"\b(description|details|grade|gpa|overall result)\b", re.I),
)


def _education_card_shape(nearby: str) -> bool:
    """An education card recognised by its questions rather than its heading.

    The bare word "Education" was deliberately never trusted as a section name
    -- and with only the heading list, a SmartRecruiters education card
    (Institution / Major / Degree / School location / From / To) owned none of
    its own fields. Same rule as the employment card: a container that asks
    WHERE you studied, plus two or more kinds of question that only appear
    beside that one.
    """
    if not _SCHOOL_RX.search(nearby):
        return False
    return sum(1 for pattern in _EDUCATION_ROW_KINDS if pattern.search(nearby)) >= 2


def _education_history_intent(label: str, context: str = "") -> str:
    """Classify one field inside a repeatable education card.

    Oracle, Siemens and several legacy ATSes mount many education rows with
    identical short labels.  Section ownership plus DOM order is the only safe
    way to bind those controls to the corresponding profile row.
    """
    own = _strip_required_decoration(normalize_text(label))
    nearby = normalize_text(context)
    markers = (
        "education history", "education details", "formal education",
        "academic history", "school history", "education 1", "education 2",
        "education 3", "education 4", "add education",
        # Workday's own card. Its heading is the bare word "Education", which
        # is too broad to own a field on its own -- but the labels it renders
        # beside the dates are not, and without them "From (YYYY)" belonged to
        # no section and the degree dates were left empty.
        "school or university", "overall result", "field of study",
    )
    if not any(marker in nearby for marker in markers) and not _education_card_shape(nearby):
        return ""
    if own in {
        "school", "school name", "university", "college", "institution",
        "educational institution", "university or school",
    }:
        return "EDUCATION_HISTORY_SCHOOL"
    if own in {"degree", "degree name", "degree type", "qualification", "academic degree"}:
        return "EDUCATION_HISTORY_DEGREE"
    if own in {
        "major", "field of study", "major field of study", "discipline", "subject", "specialization",
        "specialisation",
    }:
        return "EDUCATION_HISTORY_MAJOR"
    if own in {"description", "education description", "details"}:
        return "EDUCATION_HISTORY_DESCRIPTION"
    if own in {"location", "school location", "education location", "city country"}:
        return "EDUCATION_HISTORY_LOCATION"
    if _is_row_start_date(own):
        return "EDUCATION_HISTORY_START_DATE"
    if _is_row_end_date(own):
        return "EDUCATION_HISTORY_END_DATE"
    if own in {
        "is current study", "current study", "currently studying",
        "is this your current study", "still studying",
        # SmartRecruiters writes the checkbox caption verbatim, the way
        # Workday writes "I currently work here" on the employment card.
        "i currently attend", "i currently attend this school",
        "i currently study here", "i am currently studying here",
    }:
        return "EDUCATION_HISTORY_CURRENT"
    return ""


def action_compatible(kind: str, action: str, options: list[str] | None = None) -> bool:
    """Structural firewall between a semantic plan and a browser control."""
    kind = str(kind or "").casefold()
    action = str(action or "").casefold()
    has_options = bool([x for x in list(options or []) if str(x).strip()])
    if action in {"skip_optional", "manual_required"}:
        return True
    if kind == "select":
        # Native selects cannot be repaired by typing arbitrary text. If their
        # option list is temporarily unobservable, re-observe/escalate instead
        # of repeating a value that the control can never accept.
        return action == "select_option"
    if kind == "radio":
        return action == "select_option"
    if kind == "combobox":
        return action in {"select_option", "fill_text"}
    if kind == "checkbox":
        return action in {"check", "uncheck", "select_option", "fill_text"}
    if kind == "checkbox_group":
        return action in {"select_option", "check", "uncheck", "fill_text"}
    if kind == "number":
        return action in {"fill_number", "fill_text"}
    if kind == "date":
        return action in {"fill_date", "fill_text"}
    if kind in {"text", "email", "tel", "url", "textarea"}:
        return action in {"fill_text", "fill_number", "fill_date"}
    return False


def _text(*parts: Any) -> str:
    return normalize_text(" ".join(str(x or "") for x in parts))


def _contains_any(text: str, needles: Iterable[str]) -> bool:
    return any(normalize_text(x) in text for x in needles)


def _norm_kind(kind: Any) -> str:
    """Kind strings arrive as 'file', 'File', 'input/file' depending on caller."""
    return str(kind or "").strip().casefold()


def classify_intent(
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

    # Greenhouse calls the phone-prefix picker simply Country. Its own
    # options (e.g. Turkey +90) disambiguate it without neighbouring labels.
    if own in {"country", "country code", "phone country"} and options:
        from ..utils import looks_like_dial_option_list
        if looks_like_dial_option_list(options):
            return "PHONE_COUNTRY_CODE"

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
    if label_is_chooser_furniture and options:
        text = _text(label, context, " ".join(str(x) for x in options))

    history_intent = _work_history_intent(label, context)
    if history_intent:
        return history_intent
    education_history_intent = _education_history_intent(label, context)
    if education_history_intent:
        return education_history_intent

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
    )):
        return "ADDITIONAL_INFORMATION"

    # V67 OWN-LABEL DOMINANCE.  ATS wrappers often contaminate ``context`` with
    # neighboring questions (Teamtailor put Visa Sponsorship above First Name,
    # causing First Name/Last Name/Email/Phone all to become ``Yes``).  Resolve
    # any explicit current-field wording before context is allowed to contribute.
    own_intent = _own_high_confidence_intent(label, kind, options)
    if own_intent != "UNKNOWN":
        return own_intent

    # Long explicit labels that did not match a known policy are safer as
    # UNKNOWN than borrowing an unrelated neighbor's intent.  Context fallback
    # is reserved for genuinely short/generic controls such as ``Eligibility``.
    #
    # "Please choose one of the options below:" is 37 characters of furniture,
    # not an explicit label: it says nothing that could be borrowed FROM, and
    # the guard was keeping the UKG disability dropdown at UNKNOWN.
    if len(own) >= 24 and not label_is_chooser_furniture:
        # The guard above exists so a long label cannot borrow a neighbouring
        # field's meaning from context. The lexicon reads the LABEL only, never
        # context, so consulting it here breaks nothing - and without it every
        # non-English question longer than 24 characters ("Quelles sont vos
        # pretentions salariales ?") was unreachable.
        try:
            from .lexicon import lookup as _lexicon_lookup

            found = _lexicon_lookup(label)
        except Exception:  # noqa: BLE001 - classification must never raise
            found = ""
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
    if _contains_any(text, (
        "if you selected other", "if selected other", "if other", "specify your country",
        "country of residence below", "please specify your country", "other country",
    )):
        return "RESIDENCE_COUNTRY_DETAIL"

    if _asks_whether_a_permit_is_needed(text):
        return "VISA_SPONSORSHIP"

    if _contains_any(text, ("citizenship employment eligibility", "employment eligibility")):
        return "WORK_AUTHORIZATION"
    if _contains_any(text, (
        "legally authorized to work", "legally authorised to work",
        "authorized to work", "authorised to work", "eligible to work",
        "right to work", "work permit", "work authorization", "work authorisation",
        "wettelijk bevoegd", "arbeitserlaubnis", "arbeitsberechtigung",
        # North American wordings. An American or Canadian form rarely says
        # "authorized to work" -- it asks whether you are entitled to work, or
        # whether you are a citizen or permanent resident. Both are the same
        # question, and both are answered No from the same policy fact.
        "legally entitled to work", "entitled to work", "entitlement to work", "legal right to work",
        "lawfully authorized to work", "legally able to work",
        "permanent resident", "citizen or permanent resident",
    )) and not _contains_any(text, ("sponsor", "visa sponsorship", "sponsorship")):
        return "WORK_AUTHORIZATION"

    if _contains_any(text, (
        "visa sponsorship", "require sponsorship", "need sponsorship", "sponsorship",
        "work visa", "employer sponsorship", "visa support", "sponsor you",
        # US forms name the petition instead of the word sponsorship.
        # normalize_text strips the hyphen, so "H-1B" arrives as "h 1b".
        "h 1b", "h1b", "employment visa status", "immigration status sponsorship",
    )):
        return "VISA_SPONSORSHIP"

    if _contains_any(text, (
        "retain your data", "keep your data", "future opportunities", "future roles",
        "future vacancies", "talent pool", "candidate pool", "12 months",
        "bewaren voor toekomstige", "toekomstige vacatures",
    )):
        return "FUTURE_OPPORTUNITIES_CONSENT"

    if _contains_any(text, (
        "marketing", "newsletter", "promotional", "promotions", "commercial email",
        "offers and news", "product updates", "marketing communications",
    )):
        return "MARKETING_CONSENT"

    if _contains_any(text, (
        "privacy policy", "privacy notice", "data processing", "processing my personal data",
        "candidate privacy", "application privacy", "agree to the privacy", "consent to processing",
        "privacy beleid", "privacyverklaring", "datenschutzerklarung", "datenschutzerklärung",
        "verarbeitung meiner personenbezogenen daten", "kvkk", "kisisel verilerin", "kişisel verilerin",
    )) and not _contains_any(text, ("marketing", "newsletter", "future opportunities", "talent pool")):
        return "APPLICATION_PRIVACY_CONSENT"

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
    # signature on a form he was filling in today.
    if own in {
        "date", "date signed", "today s date", "todays date", "current date",
        "signature date", "date of signature", "tarih", "datum",
    } and _contains_any(text, (
        "self identification", "self-identification", "voluntary self",
        "signature", "sign below", "by signing", "certify", "certification",
        "electronic signature", "equal employment", "affirmative action",
        "section 503", "name and date", "name date",
    )):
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
    )):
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
    } or _contains_any(own, ("university or school", "school or university")):
        return "EDUCATION_SCHOOL"
    if _contains_any(own, ("degree name", "name of degree", "degree programme", "degree program")):
        return "EDUCATION_DEGREE_NAME"
    if own in {
        "degree", "degree type", "qualification", "academic degree",
        "education degree", "level of degree",
    } or _contains_any(own, ("degree level", "level of degree")):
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
    if _contains_any(text, ("hours per week", "weekly hours", "hours are you available", "availability per week")):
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
        "earliest start", "start availability", "wanneer kun je beginnen", "eintrittstermin",
    )):
        return "START_AVAILABILITY"

    if _contains_any(text, (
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
        "driver license", "driver's license", "drivers license", "drivers licence", "driver licence", "driving licence", "driving license", "driving permit",
        "fuhrerschein", "führerschein", "rijbewijs", "ehliyet",
    )):
        return "DRIVER_LICENSE"

    if _contains_any(text, (
        "remote work", "work remotely", "hybrid work", "on-site", "on site", "onsite",
        "present on site", "be present on site", "work from office", "days per week in our office", "office days", "five days a week",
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

    if _contains_any(text, (
        "how did you hear", "where did you hear", "source of application",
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

    if _contains_any(text, _FORMER_EMPLOYEE_MARKERS):
        return "FORMER_EMPLOYEE"

    if _contains_any(text, (
        "country where you currently reside", "country do you currently reside",
        "country of residence", "residence country", "currently based in which country",
        "current country", "woonland", "land van verblijf",
    )):
        return "RESIDENCE_COUNTRY"

    if _contains_any(text, (
        "country of citizenship", "citizenship country", "country citizenship",
        "citizen of which country", "staatsburgerschaft", "staatsbürgerschaft",
    )):
        return "CITIZENSHIP_COUNTRY"

    if _contains_any(own, ("nationality", "nationaliteit", "nationalite", "nationalität")):
        return "NATIONALITY"

    if _contains_any(text, ("phone country", "country code", "dial code", "calling code", "phone code")):
        return "PHONE_COUNTRY_CODE"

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
    )):
        return "NOTICE_PERIOD"

    if _contains_any(text, ("how would you like to be notified", "preferred notification", "notification method", "contact preference", "preferred method of contact", "preferred contact method", "preferred method of communication")):
        return "NOTIFICATION_METHOD"

    if _contains_any(text, ("currency salary expectation", "salary expectation currency", "salary currency", "currency of salary")):
        return "SALARY_CURRENCY"

    if _contains_any(text, ("frequency salary expectation", "salary expectation frequency", "salary frequency", "pay frequency")):
        return "SALARY_FREQUENCY"

    if _contains_any(text, (
        "salary", "compensation", "financial expectations", "expected pay",
        "desired pay", "pay expectation", "expected annual", "expected monthly",
        "expected hourly rate", "hourly rate", "pay rate",
        "gehaltsvorstellung", "gehaltswunsch", "wunschgehalt",
    )):
        return "SALARY_EXPECTATION"

    if _contains_any(text, ("relocat", "relocation", "umzug")):
        return "WILLING_TO_RELOCATE"

    if _contains_any(text, (
        "during weekends", "work weekends", "weekend work", "on weekends",
        "public holidays", "bank holidays", "shift work",
        "hafta sonu", "wochenendarbeit",
    )):
        return "WEEKEND_WORK"

    if _contains_any(text, ("willing to travel", "ready to travel", "able to travel", "open to travel",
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
    if _contains_any(own, ("preferred location", "preferred office", "preferred work location")):
        return "PREFERRED_LOCATION"
    if _contains_any(own, ("current location", "current city", "where are you based")):
        return "CURRENT_LOCATION"
    if own in {"location", "office location"}:
        return "LOCATION"

    # Nothing above recognised this label. Measured on a 179-question
    # European corpus, that is where 140 of 141 misses landed: Czech,
    # Danish, Norwegian and Finnish forms scored zero because every rule
    # above is written in English. The lexicon is consulted last so it can
    # only add coverage - it can never outrank a rule that already fired.
    try:
        from .lexicon import lookup as _lexicon_lookup

        found = _lexicon_lookup(label, context)
    except Exception:  # noqa: BLE001 - classification must never raise
        found = ""
    return found or "UNKNOWN"


def dependency_hint(label: str, context: str = "") -> dict[str, str]:
    text = _text(label, context)
    if _contains_any(text, ("if you selected other", "if selected other", "if other")):
        return {"condition": "OTHER_SELECTED", "effect": "FOLLOWUP_REQUIRED"}
    if re.search(r"\bif\s+yes\b", text):
        return {"condition": "PARENT_YES", "effect": "FOLLOWUP_REQUIRED"}
    if re.search(r"\bif\s+no\b", text):
        return {"condition": "PARENT_NO", "effect": "FOLLOWUP_REQUIRED"}
    return {}


_NEGATION_RX = re.compile(
    r"(^|\b)(not|no|non|never|without|none|n/?a)(\b|$)|^un[a-z]"
)


def _is_negative_phrase(normalized: str) -> bool:
    """True when a normalized label denies rather than affirms."""
    return bool(_NEGATION_RX.search(normalized))


def _match_any(options: list[str], candidates: Iterable[str]) -> str | None:
    """Resolve the first candidate that an option actually means.

    V102 POLARITY GUARD.
    "Not employed" used to match the option "Employed" by containment, so an
    applicant with currently_employed=False was about to declare "Employed" on
    a live application. When a candidate carries a negation, only options that
    also negate may answer it. Affirmative candidates keep the old behaviour
    exactly, so the blast radius is limited to this inversion class.
    """
    def compatible(candidate_norm: str, option_norm: str) -> bool:
        if not _is_negative_phrase(candidate_norm):
            return True
        return _is_negative_phrase(option_norm)

    for candidate in candidates:
        candidate_norm = normalize_text(candidate)
        allowed = [
            opt for opt in options
            if compatible(candidate_norm, normalize_text(opt))
        ]
        match = find_option(str(candidate), allowed) if allowed else None
        if match:
            return match
    normalized = [(normalize_text(opt), opt) for opt in options]
    for candidate in candidates:
        n = normalize_text(candidate)
        for opt_n, original in normalized:
            if n and n == opt_n:
                return original
            # Never let tiny tokens such as "No" match the "No" prefix of
            # "Not disclosed". Containment is only safe for substantive labels.
            if len(n) >= 4 and len(opt_n) >= 4 and (n in opt_n or opt_n in n):
                if not compatible(n, opt_n):
                    continue
                return original
    return None


#: A proficiency scale, from the top down. Each rung lists the words an ATS
#: actually prints for it, so a documented level can be placed on any scale.
_LANGUAGE_LEVEL_RUNGS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("native", (
        "Native", "Native speaker", "Mother tongue", "Bilingual",
        "Native or bilingual", "Native or bilingual proficiency", "C2",
        "Muttersprache", "Anadil",
    )),
    ("professional", (
        "Professional fluency", "Full professional proficiency",
        "Professional working proficiency", "Fluent", "Fluent / C1",
        "Business fluent", "Verhandlungssicher", "C1", "Professional",
        "Advanced", "Advance",
    )),
    ("advanced", (
        "Advanced", "Advance", "Upper intermediate", "B2", "Very good",
        "Gut", "Ileri", "İleri",
    )),
    ("intermediate", (
        "Intermediate", "B1", "Conversational", "Good", "Mittel", "Orta",
    )),
    ("basic", (
        "Basic", "Basic Knowledge", "Basic knowledge", "Elementary",
        "Beginner", "A1", "A2", "Grundkenntnisse", "Baslangic", "Başlangıç",
    )),
    ("none", ("None", "No knowledge", "Keine", "Yok")),
)

#: Where a documented level sits on that scale.
_LANGUAGE_LEVEL_ALIASES: dict[str, str] = {
    "native": "native", "bilingual": "native", "mother tongue": "native",
    "c2": "native", "anadil": "native",
    "professional": "professional", "fluent": "professional",
    "full professional proficiency": "professional",
    "professional working proficiency": "professional",
    "business fluent": "professional", "verhandlungssicher": "professional",
    "c1": "professional",
    "advanced": "advanced", "advance": "advanced", "b2": "advanced",
    "upper intermediate": "advanced",
    "intermediate": "intermediate", "b1": "intermediate",
    "conversational": "intermediate", "orta": "intermediate",
    "basic": "basic", "elementary": "basic", "beginner": "basic",
    "a1": "basic", "a2": "basic", "grundkenntnisse": "basic",
    "none": "none", "no": "none", "yok": "none",
}


#: Rungs at or above which the applicant may call themselves fluent.
_FLUENT_RUNGS: frozenset[str] = frozenset({"native", "professional"})


def level_is_fluent(level: str, cefr: str) -> bool:
    """Does the record support a claim of fluency in this language?

    One reading of the rungs, shared by the policy below and by the engine's
    language-row resolver. Workday asks it as a bare tick -- "I am fluent in
    this language." -- with no language and no scale in the label, so without
    this the question reached the model and came back ticked for a language
    the record grades A1.
    """
    rung = (
        _LANGUAGE_LEVEL_ALIASES.get(normalize_text(cefr))
        or _LANGUAGE_LEVEL_ALIASES.get(normalize_text(level))
    )
    return rung in _FLUENT_RUNGS


def language_level_option(
    options: list[str], level: str, cefr: str
) -> str | None:
    """Place a documented language level on the scale this form offers.

    Never reaches for a rung above the documented one: claiming "Native" for
    a C1 speaker is a false statement, so an unplaceable level declines and
    the question goes to the model or the applicant.
    """
    rung = (
        _LANGUAGE_LEVEL_ALIASES.get(normalize_text(cefr))
        or _LANGUAGE_LEVEL_ALIASES.get(normalize_text(level))
    )
    if not rung:
        return None
    order = [name for name, _ in _LANGUAGE_LEVEL_RUNGS]
    if rung not in order:
        return None
    start = order.index(rung)
    # This rung first, then downwards. Understating is honest; overstating is
    # not, so nothing above `start` is ever considered.
    for name, words in _LANGUAGE_LEVEL_RUNGS[start:]:
        choice = _match_any(options, words)
        if choice:
            return choice
    return None


#: How long each notice wording is, in days. Only used to pick the option
#: CLOSEST to the applicant's real notice period without going under it.
_NOTICE_UNIT_DAYS: dict[str, int] = {
    "day": 1, "days": 1, "gun": 1, "gün": 1, "tag": 1, "tage": 1,
    "week": 7, "weeks": 7, "woche": 7, "wochen": 7, "hafta": 7,
    "month": 30, "months": 30, "monat": 30, "monate": 30, "ay": 30,
    "year": 365, "years": 365, "jahr": 365, "yil": 365, "yıl": 365,
}


def _notice_option_days(option: str) -> int | None:
    """The notice an option describes, in days, or None if it says none."""
    probe = normalize_text(option)
    if not probe:
        return None
    if any(word in probe for word in (
        "immediate", "sofort", "asap", "as soon as possible", "hemen",
        "at once", "right away", "per direct", "derhal",
    )):
        return 0
    match = re.search(r"(\d+)\s*([a-zçğıöşü]+)", probe)
    if not match:
        return 0 if probe in {"0", "none", "yok"} else None
    unit = _NOTICE_UNIT_DAYS.get(match.group(2))
    return int(match.group(1)) * unit if unit else None


def _shortest_notice_option(options: list[str], notice_days: int) -> str | None:
    """The shortest option the applicant can honestly meet.

    Understating a notice period promises a start date that cannot be kept,
    so nothing below the documented notice is offered; among the rest the
    soonest wins.
    """
    scored: list[tuple[int, str]] = []
    for option in options:
        days = _notice_option_days(option)
        if days is None or days < notice_days:
            continue
        scored.append((days, option))
    if not scored:
        return None
    return min(scored, key=lambda item: item[0])[1]


def _rank_sponsorship_option(options: list[str], *, required_now: bool) -> str | None:
    """Resolve sentence-style sponsorship choices by meaning, not prefix.

    Forms frequently omit literal Yes/No and offer three legal states instead:
    authorized permanently, permit now but sponsorship later, or sponsorship
    required immediately.  A generic ``Yes`` matcher cannot distinguish them.
    """
    ranked: list[tuple[int, str]] = []
    for option in options:
        norm = normalize_text(option)
        if not norm:
            continue
        score = 0
        has_sponsor = "sponsor" in norm
        immediate = any(token in norm for token in (
            "right now", "currently", "immediately", "at present",
            "require visa", "need visa", "require sponsorship now",
        ))
        future = any(token in norm for token in (
            "in the future", "future sponsorship", "later",
            "will require", "will need",
        ))
        authorized = any(token in norm for token in (
            "citizen", "permanent permit", "permanent resident",
            "authorized to work", "authorised to work",
            "allows me to work", "no sponsorship", "without sponsorship",
        ))
        if required_now:
            score += 10 if has_sponsor else 0
            score += 12 if immediate else 0
            score += 3 if any(token in norm for token in ("require", "need")) else 0
            score -= 15 if future else 0
            score -= 25 if authorized else 0
        else:
            score += 16 if authorized else 0
            score += 5 if not has_sponsor else 0
            score -= 18 if immediate else 0
            score -= 12 if future else 0
        ranked.append((score, str(option)))
    ranked.sort(key=lambda item: (-item[0], normalize_text(item[1])))
    if not ranked or ranked[0][0] < 8:
        return None
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return None
    return ranked[0][1]


def _leading_boolean_option(options: list[str], *, wanted: bool) -> str | None:
    """Match long sentence-style Yes/No options without substring guessing.

    Legacy ATS radio rows often expose values such as ``No, I am not currently
    eligible to work ...`` rather than a literal ``No`` option.  The generic
    matcher intentionally rejects two-character containment to avoid mapping
    ``No`` to ``Not disclosed``.  Here the first token is an explicit boolean
    boundary, so it is safe to match while still excluding placeholders such as
    ``No Selection``.
    """
    yes_tokens = {"yes", "evet", "ja", "oui", "si", "sim", "tak", "ano", "da"}
    no_tokens = {"no", "hayir", "nein", "non", "nie", "ne", "nu", "nao", "nej", "nee", "ei", "nem"}
    placeholder_prefixes = {
        "no selection", "no selection made", "no option selected",
        "not selected", "not set", "no preference",
    }
    expected = yes_tokens if wanted else no_tokens
    matches: list[str] = []
    for option in options:
        normalized = normalize_text(option)
        if not normalized or any(normalized.startswith(x) for x in placeholder_prefixes):
            continue
        first = normalized.split(" ", 1)[0]
        if first in expected:
            matches.append(str(option))
    return matches[0] if len(matches) == 1 else None


def other_option(options: list[str]) -> str | None:
    return _match_any(options, (
        "Other", "Other / Not listed", "Not listed", "Not in list",
        "Andere", "Anders", "Autre", "Otro", "Altro", "Outros", "Diğer", "Diger",
    ))


def yes_option(options: list[str]) -> str | None:
    direct = _match_any(options, (
        "Yes", "Evet", "Ja", "Oui", "Si", "Sí", "Tak", "Ano", "Da",
        "Sim", "Sì", "Oui, je confirme", "Ja, ich stimme zu",
        # Measured gap: Hungarian, Norwegian, Finnish, Estonian, Lithuanian,
        # Greek and Bulgarian forms had no yes/no at all here.
        "Áno", "Igen", "Kyllä", "Kylla", "Jah", "Taip", "Jā", "Ja tack",
        "Ναι", "Да", "Так",
        "I agree", "Agree", "I consent", "Accept", "Allow", "Opt in",
        "Yes, I agree", "Akkoord", "Ik ga akkoord", "Zustimmen",
        "Souhlasím", "Súhlasím", "Zgadzam się", "Sunt de acord",
    ))
    return direct or _leading_boolean_option(options, wanted=True)


def no_option(options: list[str]) -> str | None:
    direct = _match_any(options, (
        "No", "Hayır", "Hayir", "Nein", "Non", "Nie", "Ne", "Nu",
        "Não", "Nao", "Nej", "Nee", "Ei", "Nem", "Nei", "Nē", "Ne",
        "Όχι", "Οχι", "Не",
        "I do not agree", "Do not agree", "Decline", "Do not consent",
        "No thanks", "No, thank you", "Opt out", "Niet akkoord", "Ablehnen",
        "Nie zgadzam się", "Nesouhlasím", "Nu sunt de acord",
    ))
    return direct or _leading_boolean_option(options, wanted=False)


def neutral_demographic_option(options: list[str]) -> str | None:
    """The explicit non-disclosure choice, in the words the ATS actually uses.

    American forms carry EEO, veteran-status and Section 503 disability
    sections on nearly every application, and their non-disclosure option is
    almost never worded "Prefer not to say": Greenhouse writes "I don't wish
    to answer", the federal disability form writes "I do not want to answer",
    and Workday writes "I do not wish to self-identify". None of those matched,
    so a REQUIRED demographic had no answer and stopped the run on a question
    that exists precisely so it can be declined.
    """
    return _match_any(options, (
        "Prefer not to say", "Prefer not to answer", "I prefer not to answer",
        "Decline to self-identify", "Decline to answer", "Choose not to disclose",
        "Do not wish to disclose", "Rather not say", "Not disclosed",
        "I don't wish to answer", "I do not wish to answer",
        "I don't want to answer", "I do not want to answer",
        "I do not wish to self-identify", "I don't wish to self-identify",
        "I choose not to self-identify", "Choose not to self-identify",
        "I decline to self-identify", "Decline to state",
        "Prefer not to disclose", "I prefer not to disclose",
        "I don't wish to disclose", "I do not wish to disclose",
        "Wolę nie odpowiadać", "Ich möchte keine Angabe machen",
        "Keine Angabe", "Liever niet zeggen", "Je préfère ne pas répondre",
    ))


def not_applicable_option(options: list[str]) -> str | None:
    return _match_any(options, (
        "Not applicable", "N/A", "Doesn't apply", "Does not apply",
        "Not relevant", "None", "No aplica", "Nicht zutreffend",
        "Niet van toepassing", "Non applicable", "Nie dotyczy",
    ))


def _country_text_value(value: str) -> str:
    """The spelling to TYPE into a free-text country box.

    A text box has no option list to match against, so the only thing that
    matters is that the reader and any ASCII-only validator accept what is
    written. "Türkiye" is the country's own name and stays the value used for
    matching options; "Turkey" is what an English-language form asks for, and
    it is what goes into a plain input.
    """
    raw = str(value or "").strip()
    if normalize_text(raw) in {"turkiye", "turkey", "turquia", "turkei"}:
        return "Turkey"
    return raw


def _country_aliases(value: str) -> list[str]:
    raw = str(value or "").strip()
    norm = normalize_text(raw)
    aliases = [raw] if raw else []
    if norm in {"turkiye", "turkey", "turquia", "turkei"}:
        aliases.extend(["Turkey", "Türkiye", "Turkiye", "Turquia", "Turkei"])
    return [x for x in aliases if x]


#: Lowest number of years reported for any experience question.
MIN_REPORTED_EXPERIENCE_YEARS = 3.0


def _is_job_location_preference(question: str) -> bool:
    """Which OFFICE/SITE the applicant wants, not where they live now.

    Deliberately narrow so it can never steal a residence/current-location
    question: "current", "reside" and "citizen" wording disqualifies it.
    """
    q = normalize_text(question)
    if not q:
        return False
    if _contains_any(q, ("current", "currently", "reside", "residence", "citizen", "nationality")):
        return False
    return _contains_any(q, (
        "locations", "preferred location", "location preference", "preferred office",
        "which location", "which office", "work location", "job location",
        "office location", "select your location", "desired location",
        "tercih ettiginiz lokasyon", "calismak istediginiz lokasyon",
        # A Spanish form headed its two-checkbox site picker "Ubicaciones" and
        # matched none of the English wordings, so only one site was ticked.
        "ubicacion", "ubicaciones", "localizacao", "localizacoes",
        "standort", "standorte", "sede", "sedi", "lokasyon", "lokasyonlar",
        "lieu de travail", "lieux", "plaats", "locatie", "locaties",
        # A Swedish agency headed its two-site picker "Platser* Obligatoriskt".
        # None of the wordings above matched, so the group was never planned at
        # all and one site was left unticked. The applicant is applying across
        # Europe: every market's word for "sites" has to be here.
        "platser", "arbetsort", "arbetsplats", "arbeidssted", "arbejdssted",
        "toimipaikka", "toimipisteet", "sijainti", "sijainnit",
        "lokalizacja", "lokalizacje", "miejsce pracy", "pracoviste",
        "pracoviska", "helyszin", "munkavegzes helye", "locatie de munca",
        "locatii", "τοποθεσια", "τοποθεσιες", "място", "местоположение",
    ))


#: Words a form appends to say "this field is mandatory". They are decoration,
#: not part of the question.
_REQUIRED_DECORATION = (
    "required", "vaaditaan", "kraves", "obligatorio", "obbligatorio",
    "obrigatorio", "pflichtfeld", "pflicht", "verplicht", "zorunlu",
    "requis", "obligatoire", "wymagane", "povinne", "kotus",
)


def _strip_required_decoration(own: str) -> str:
    """Drop a trailing mandatory-marker so exact label tests still match.

    Measured on the stored questions: "Pais (Required)", "Telefonnummer *",
    "Puhelin* Vaaditaan", "Locations* Required" and "Movil (Required)" all fell
    through to UNKNOWN purely because of the suffix - the exact-match sets do
    hold "pais", "telefon", "locations". The question is unchanged by how the
    form shouts that it is mandatory.
    """
    text = str(own or "").strip()
    changed = True
    while changed and text:
        changed = False
        for word in _REQUIRED_DECORATION:
            for suffix in (" " + word, "(" + word + ")", " (" + word + ")"):
                if text.endswith(suffix):
                    text = text[: -len(suffix)].strip(" *:-")
                    changed = True
        stripped = text.strip(" *:-")
        if stripped != text:
            text = stripped
            changed = True
    return text


def looks_like_salutation_options(options) -> bool:
    """True when a choice list offers forms of address rather than job titles.

    "Title" is the ambiguous one: on one form it means Mr/Mrs, on the next a
    degree (DI / Mag. / PhD), on a third the applicant's job. The options
    settle it, and they are consulted before any wording.
    """
    from ..utils import canonical_salutation

    values = [str(x) for x in list(options or []) if str(x).strip()]
    if len(values) < 2:
        return False
    hits = sum(1 for item in values if canonical_salutation(item))
    return hits >= max(1, min(2, len(values) - 1))


#: The old private name, kept because several call sites use it.
_looks_like_salutation_options = looks_like_salutation_options


def _job_is_turkiye(job: dict[str, Any] | None) -> bool:
    job = dict(job or {})
    location = _text(job.get("location"))
    tr_markers = ("turkiye", "turkey", "istanbul", "ankara", "izmir", "bursa", "kocaeli", "gebze")
    non_tr_markers = (
        "germany", "deutschland", "netherlands", "nederland", "ireland", "dublin",
        "belgium", "austria", "france", "spain", "italy", "poland", "portugal",
        "united states", "usa", "united kingdom", "uk", "sweden", "norway",
        "denmark", "finland", "switzerland", "czech", "croatia", "zagreb",
    )
    if location:
        if _contains_any(location, tr_markers):
            return True
        # An explicit foreign location beats incidental mentions of Türkiye in
        # the description/company boilerplate.
        if _contains_any(location, non_tr_markers):
            return False
    if not location:
        description = _text(str(job.get("description") or "")[:1200])
        return _contains_any(description, tr_markers)
    return False


def _role_scope_covers_turkiye(job: dict[str, Any] | None, question: str = "") -> bool:
    """True when the role is open to someone already living in Turkiye.

    Sponsorship questions are legal declarations, so this stays narrow.

    "EMEA" is Europe, Middle East & Africa -- Turkiye is inside it by
    definition. A posting scoped to EMEA (or a form that literally asks
    "Which country in EMEA are you currently located in?") is hiring people
    where they already are, so an applicant resident in Turkiye needs no
    sponsorship and answering "Yes" only triggers an automatic rejection.

    A bare "Europe"/"EU" scope is deliberately NOT accepted here: the EU work
    authorisation the applicant does not have is exactly what would be
    sponsored, so that case must keep the profile's own answer.
    """
    if _job_is_turkiye(job):
        return True
    job = dict(job or {})
    probes = [
        _text(job.get("location")),
        _text(question),
        _text(str(job.get("description") or "")[:1200]),
    ]
    emea_markers = ("emea", "europe middle east and africa", "europe middle east africa")
    if not any(_contains_any(probe, emea_markers) for probe in probes if probe):
        return False
    # An explicitly single foreign country still overrides a regional blurb.
    location = _text(job.get("location"))
    single_country = (
        "germany", "deutschland", "netherlands", "nederland", "ireland", "dublin",
        "belgium", "austria", "france", "spain", "italy", "poland", "portugal",
        "united states", "usa", "united kingdom", "sweden", "norway",
        "denmark", "finland", "switzerland", "czech", "croatia",
    )
    if location and _contains_any(location, single_country):
        return False
    return True


def _fact(facts: dict[str, Any], applicant: dict[str, Any], *keys: str) -> Any:
    personal = dict(applicant.get("personal") or {}) if isinstance(applicant, dict) else {}
    preferences = dict(applicant.get("preferences") or {}) if isinstance(applicant, dict) else {}
    for key in keys:
        if key in facts and facts.get(key) not in (None, ""):
            return facts.get(key)
        if key in personal and personal.get(key) not in (None, ""):
            return personal.get(key)
        if key in preferences and preferences.get(key) not in (None, ""):
            return preferences.get(key)
    return None


#: Sensitive attributes the applicant is allowed to state for himself, and the
#: words a form uses to ask for each one.
#:
#: V108. Nothing here is inferred -- the rule that a sensitive fact is never
#: guessed still holds. What changed is what happens when the applicant HAS
#: recorded the answer: declining on his behalf then stops being privacy and
#: becomes a wrong answer he has to correct by hand on every American form
#: (observed on Ashby: Race -> "Decline to self-identify" for an applicant
#: whose profile says White).
_SENSITIVE_FACT_TOPICS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("race", "ethnicity", "ethnic origin", "hispanic", "latino"),
     ("race", "ethnicity")),
    (("veteran",), ("veteran_status",)),
    (("disability", "disabled"), ("disability_status",)),
    (("criminal", "conviction", "convicted", "felony", "misdemeanor",
      "misdemeanour", "adli sicil"), ("criminal_record",)),
    (("politically exposed", "government official"),
     ("politically_exposed", "government_official")),
    (("related to or in a relationship with anyone who works",
      "family member close friend", "relative who works"),
     ("related_to_employee",)),
    (("pronoun",), ("pronouns",)),
    # These three come BEFORE gender on purpose: "transgender" and "gender
    # identity" both contain the word "gender", so the gender row used to
    # claim them and offer "Male" -- which no Yes/No transgender question can
    # take, and the field fell through to a decline.
    (("sexual orientation", "orientation sexuelle", "orientacion sexual",
      "sexuelle orientierung", "seksuele gerichtheid", "cinsel yonelim"),
     ("sexual_orientation",)),
    (("transgender", "trans gender"), ("transgender",)),
    (("lgbt", "lgbtq", "lgbtq+", "lgbtqia"), ("lgbtq",)),
    (("gender identity", "identify your gender", "gender you identify"),
     ("gender_identity", "gender")),
    (("gender", "sex"), ("gender", "sex")),
)


#: Recorded facts a form may spell its own way. Each group is one fact.
DEMOGRAPHIC_SYNONYMS: tuple[tuple[str, ...], ...] = (
    ("Heterosexual", "Straight", "Heterosexual/Straight", "Straight/Heterosexual",
     "Heterosexual (straight)", "Straight (heterosexual)",
     "Heterosexual or straight"),
    ("Male", "Man", "M"),
    ("Female", "Woman", "F"),
)


def ethnic_origin_option(stated: str, options: list[str] | None) -> str | None:
    """A Hispanic/Latino question answered from the recorded race or ethnicity.

    A live form offered exactly "Hispanic/Latino", "Not Hispanic/Latino" and
    "I decline to say". The record says White, which is neither spelling, so
    the match failed and the decline was taken -- for a fact the applicant had
    written down. The EEO race list ("White (Not Hispanic or Latino)", "Asian
    (Not Hispanic or Latino)", ...) is NOT this question: there the race name
    picks the row, so more than two Hispanic rows means this is not an
    ethnic-origin pair.
    """
    rows = [(normalize_text(option), option) for option in options or []]
    hispanic_rows = [
        (text, original) for text, original in rows
        if "hispanic" in text or "latino" in text or "latina" in text
    ]
    if not 1 <= len(hispanic_rows) <= 2:
        return None
    said = normalize_text(stated)
    if not said:
        return None
    claims_hispanic = (
        ("hispanic" in said or "latino" in said or "latina" in said)
        and "not hispanic" not in said
        and "non hispanic" not in said
    )
    for text, original in hispanic_rows:
        negated = "not " in text or text.startswith("non ")
        if claims_hispanic != negated:
            return original
    return None


def _stated_spellings(value: str) -> tuple[str, ...]:
    """The recorded answer, plus the same sentence the other way round.

    The federal disability section is one question with a dozen wordings:
    "No, I do not have a disability and have not had one in the past" on
    Greenhouse, "No, I don't have a disability, or a history/record of having
    a disability" on Ashby, "No, I do not have a disability" on Workday. One
    recorded string cannot be spelled to match all of them, and a contraction
    is the difference that breaks the match most often.
    """
    raw = str(value or "").strip()
    if not raw:
        return ()
    out = [raw]
    swaps = (
        ("do not", "don't"), ("does not", "doesn't"), ("did not", "didn't"),
        ("have not", "haven't"), ("has not", "hasn't"),
        ("is not", "isn't"), ("was not", "wasn't"), ("cannot", "can't"),
    )
    for long_form, short_form in swaps:
        for src, dst in ((long_form, short_form), (short_form, long_form)):
            for text in list(out):
                swapped = re.sub(re.escape(src), dst, text, flags=re.I)
                if swapped != text and swapped not in out:
                    out.append(swapped)
    # One fact, several house spellings. A form that lists only "Straight"
    # cannot be answered by the word "Heterosexual" and would take the decline.
    for group in DEMOGRAPHIC_SYNONYMS:
        if normalize_text(raw) in {normalize_text(x) for x in group}:
            out.extend(x for x in group if x not in out)
            break
    return tuple(out)


def _explicit_sensitive_answer(
    question: str,
    facts: dict[str, Any],
    applicant: dict[str, Any],
    options: list[str] | None = None,
) -> tuple[str, str] | None:
    """The applicant's own recorded answer to a sensitive question, or None.

    Only a non-empty STRING counts: these questions are answered in the form's
    own vocabulary ("White", "I am not a protected veteran"), and a bare
    True/False would have to be interpreted -- which is the guessing this rule
    exists to prevent.
    """
    # THE OPTIONS SAY WHAT THE QUESTION IS. A UKG form puts the whole
    # disability statement in a heading and labels the control "Please choose
    # one of the options below:" -- the label carries no topic and the rows
    # carry all of it.
    q = normalize_text(" ".join([str(question or ""), *[str(x) for x in (options or [])]]))
    if not q:
        return None
    for needles, keys in _SENSITIVE_FACT_TOPICS:
        if not _contains_any(q, needles):
            continue
        raw = _fact(facts, applicant, *keys)
        if isinstance(raw, str) and raw.strip():
            return raw.strip(), keys[0]
    return None


_IMMEDIATE_WORDS = {
    "immediately", "immediate", "now", "asap", "as soon as possible",
    "available immediately", "immediately available", "right away", "at once",
    "hemen", "derhal", "sofort", "ab sofort", "subito", "inmediatamente",
    "immediatement", "direct", "per direct", "imediatamente",
}


#: Academic degree and title abbreviations, mapped to the level they claim.
#: Infoniqa asks "Title" with DI (FH) / Dipl.-Ing. / Eng. / Mag. (FH) / Mast.
#: / PhD and "Master´s degree" with BA / BSc / MSc / MBA -- neither label says
#: what it wants, and the second one is not even about a master's. THE OPTIONS
#: SAY WHAT THE QUESTION IS.
_DEGREE_TOKEN_LEVELS: dict[str, int] = {
    # Doctorate
    "phd": 4, "dr": 4, "drh": 4, "drrernat": 4, "dring": 4, "doctorate": 4,
    "doctoral": 4, "doktor": 4, "doktora": 4, "dphil": 4, "edd": 4, "scd": 4,
    "habil": 4,
    # Master and its national equivalents
    "msc": 3, "ma": 3, "mba": 3, "mas": 3, "mag": 3, "mmag": 3, "mast": 3,
    "master": 3, "meng": 3, "mtech": 3, "med": 3, "mphil": 3, "mres": 3,
    "llm": 3, "dipling": 3, "di": 3, "dipl": 3, "magister": 3, "maitrise": 3,
    "dea": 3, "dess": 3, "laurea": 3, "yukseklisans": 3, "mim": 3, "msn": 3,
    # Bachelor and its national equivalents
    "bsc": 2, "ba": 2, "beng": 2, "bba": 2, "btech": 2, "bed": 2, "bcom": 2,
    "bachelor": 2, "bakkalaureus": 2, "lic": 2, "licence": 2, "licenciado": 2,
    "licenciatura": 2, "lisans": 2, "eng": 2, "ing": 2, "llb": 2, "bs": 2,
    "grado": 2,
    # Below a bachelor
    "associate": 1, "aas": 1, "hnd": 1, "foundation": 1, "onlisans": 1,
    "fachschule": 1,
}

_DEGREE_LEVEL_WORDS: tuple[tuple[str, int], ...] = (
    ("phd", 4), ("doctor", 4), ("doktor", 4),
    ("master", 3), ("magister", 3), ("mba", 3),
    ("bachelor", 2), ("lisans", 2), ("licence", 2),
    ("associate", 1),
)


def _degree_tokens(text: str) -> list[str]:
    """The abbreviation tokens inside one option, e.g. "BSc, MSc" -> bsc, msc."""
    normalized = normalize_text(text).replace(".", " ")
    return [token for token in re.split(r"[^a-z0-9]+", normalized) if token]


def _option_degree_level(option: str) -> int | None:
    """The highest level an option CLAIMS, or None if it names no degree.

    An option is only usable when every token is a degree we recognise:
    "GBA (TU)" means nothing to this table, and guessing at it would put an
    unearned credential on a real application.
    """
    tokens = _degree_tokens(option)
    if not tokens:
        return None
    levels = []
    for token in tokens:
        level = _DEGREE_TOKEN_LEVELS.get(token)
        if level is None:
            # Ignore pure qualifiers that decorate a real token: "(FH)",
            # "(TU)", "hons". Anything else makes the option unreadable.
            if token in {"fh", "tu", "hons", "honours", "univ", "at", "de"}:
                continue
            return None
        levels.append(level)
    return max(levels) if levels else None


def looks_like_degree_options(options: Iterable[str]) -> bool:
    """Is this chooser asking for an academic degree/title?"""
    values = [str(item).strip() for item in (options or []) if str(item).strip()]
    if len(values) < 2:
        return False
    named = sum(1 for value in values if _option_degree_level(value) is not None)
    return named >= 2 and named * 5 >= len(values) * 3


def _held_degree_level(facts: dict[str, Any], applicant: dict[str, Any]) -> int:
    """The highest degree the applicant's own record shows. 0 when none."""
    rows = list(facts.get("education") or applicant.get("education") or [])
    held = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        blob = normalize_text(
            f"{row.get('degree') or ''} {row.get('description') or ''}"
        )
        level = _option_degree_level(str(row.get("degree") or "")) or 0
        for word, word_level in _DEGREE_LEVEL_WORDS:
            if word in blob:
                level = max(level, word_level)
        held = max(held, level)
    return held


def degree_option(
    options: Iterable[str], facts: dict[str, Any], applicant: dict[str, Any]
) -> str:
    """The offered option that matches the applicant's real degree.

    Never above it. Claiming an MSc for a B.Sc. holder is a false credential,
    which is the one thing this engine may not do -- so an option list with
    nothing at or below the held level declines instead of picking the
    smallest lie.
    """
    values = [str(item).strip() for item in (options or []) if str(item).strip()]
    if not values:
        return ""
    held = _held_degree_level(facts, applicant)
    if held <= 0:
        return ""

    # The applicant's own abbreviation, when the form happens to offer it.
    own: set[str] = set()
    for row in list(facts.get("education") or applicant.get("education") or []):
        if isinstance(row, dict) and str(row.get("degree") or "").strip():
            own.add("".join(_degree_tokens(str(row.get("degree")))))
    for value in values:
        if "".join(_degree_tokens(value)) in own:
            return value

    best, best_level = "", 0
    for value in values:
        level = _option_degree_level(value)
        if level is None or level > held:
            continue
        if level > best_level:
            best, best_level = value, level
    return best


def _availability_date(facts: dict[str, Any], applicant: dict[str, Any]) -> str:
    """The applicant's start availability as an ISO date, or "".

    A picker cannot take "Immediately"; it takes a day. That day is today plus
    the documented notice period -- zero for someone immediately available --
    and an explicit date already in the profile is used verbatim. Anything the
    profile expresses some other way returns "" and falls through to the model
    or the applicant rather than being guessed into a commitment.
    """
    from datetime import date, timedelta

    explicit = str(_fact(facts, applicant, "start_date", "available_from") or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", explicit):
        return explicit

    stated = normalize_text(_fact(facts, applicant, "start_availability", "notice_period_text") or "")
    days = _fact(facts, applicant, "notice_period_days")
    if stated in _IMMEDIATE_WORDS:
        days = 0 if days in (None, "") else days
    if days in (None, ""):
        return ""
    try:
        offset = max(0, int(float(days)))
    except (TypeError, ValueError):
        return ""
    return (date.today() + timedelta(days=offset)).isoformat()


# V74 country-local, deliberately low annual-gross targets, and the location
# aliases that resolve a role to one of them. Both tables moved to
# app/country_pay.py so the Easy Apply path reads the same figures instead of
# its own single EUR pair; that module is stdlib-only, so this one stays free of
# engine dependencies. The names below are unchanged - only their home moved.
from app.country_pay import COUNTRY_ALIASES as _EUROPE_COUNTRY_ALIASES
from app.country_pay import COUNTRY_ANNUAL_SALARY as _LOW_SALARY_ANNUAL
from app.country_pay import convert as _convert_currency
from app.country_pay import currency_in_question as _currency_in_question
from app.country_pay import hourly_from_annual as _hourly_from_annual
from app.country_pay import monthly_from_annual as _monthly_from_annual

def _role_country_hint(job: dict[str, Any] | None, question: str = "") -> str:
    """Return a conservative role-country token for policy decisions.

    Explicit job.location wins.  The question is then used for multi-country
    legal prompts.  Description is deliberately last because global-company
    boilerplate often mentions offices unrelated to the advertised role.
    """
    job = dict(job or {})
    probes = [
        _text(job.get("location")),
        _text(question),
        _text(str(job.get("description") or "")[:1200]),
    ]
    # The shared table now carries the United States and Canada with their own
    # city/state aliases, so this no longer keeps a private American list that
    # named a country the salary table could not price.
    markers = list(_EUROPE_COUNTRY_ALIASES.items())
    def has_alias(probe: str, alias: str) -> bool:
        token = normalize_text(alias)
        return bool(token and re.search(rf"(?:^|\s){re.escape(token)}(?:$|\s)", probe))

    for probe in probes:
        if not probe:
            continue
        matches = [
            (len(normalize_text(alias)), canonical)
            for canonical, aliases in markers
            for alias in aliases
            if has_alias(probe, alias)
        ]
        if matches:
            strongest = max(score for score, _ in matches)
            hits = {canonical for score, canonical in matches if score == strongest}
            if len(hits) == 1:
                return next(iter(hits))
    return ""


def _salary_period_amount(annual: int, currency: str, question: str) -> tuple[int, str]:
    """Read the period out of the question and divide the annual figure by it.

    The two divisions are the shared table's own, so an hourly answer here and
    an hourly answer from the Easy Apply path cannot round differently for the
    same country.
    """
    q = normalize_text(question)
    if any(token in q for token in (
        "hourly", "per hour", "an hour", "hour rate", "hourly rate",
    )):
        return _hourly_from_annual(annual, currency), "hourly"
    if any(token in q for token in ("annual", "yearly", "per year", "per annum", "gross year", "year gross")):
        return int(annual), "annual"
    if any(token in q for token in ("monthly", "per month", "month gross", "month net", "a month")):
        return _monthly_from_annual(annual, currency), "monthly"
    return int(annual), "annual"


def _salary_range_option(options: list[str], amount: int) -> str | None:
    """Select the lowest sensible salary band containing/nearest the target."""
    rows: list[tuple[int, int, str]] = []
    for option in options:
        tokens = re.findall(r"\d[\d\s.,]*(?:k)?", str(option), flags=re.I)
        values: list[int] = []
        for token in tokens:
            raw = re.sub(r"\s+", "", token).casefold()
            multiplier = 1000 if raw.endswith("k") else 1
            raw = raw[:-1] if raw.endswith("k") else raw
            if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
                raw = raw.replace(",", "").replace(".", "")
            else:
                raw = raw.replace(",", ".")
            try:
                values.append(int(float(raw) * multiplier))
            except ValueError:
                continue
        if not values:
            continue
        low, high = min(values), max(values)
        rows.append((low, high, str(option)))
    if not rows:
        return None
    containing = [row for row in rows if row[0] <= amount <= row[1]]
    if containing:
        return sorted(containing, key=lambda row: (row[0], row[1]))[0][2]
    return min(rows, key=lambda row: (abs(row[0] - amount), row[0]))[2]


def _options_are_boolean(options) -> bool:
    """Does this control offer nothing but yes, no and a placeholder?"""
    meaningful = []
    for option in options or []:
        text = normalize_text(str(option))
        if not text:
            continue
        if text in {
            "select one", "select", "please select", "choose one", "choose",
            "bitte auswahlen", "seciniz", "seciniz...", "selecteer",
            "-- select --", "select an option",
        }:
            continue
        meaningful.append(text)
    if not meaningful or len(meaningful) > 3:
        return False
    boolean_words = {
        "yes", "no", "ja", "nein", "nee", "oui", "non", "si", "sim", "nao",
        "evet", "hayir", "true", "false", "tak", "da", "ne",
    }
    return all(word in boolean_words for word in meaningful)


def policy_action(
    intent: str,
    *,
    options: list[str] | None,
    facts: dict[str, Any] | None,
    applicant: dict[str, Any] | None,
    job: dict[str, Any] | None,
    required: bool = False,
    question: str = "",
    kind: str = "",
) -> dict[str, Any] | None:
    """High-confidence no-token action plan for stable application policies."""
    options = [str(x) for x in list(options or []) if str(x).strip()]
    facts = dict(facts or {})
    applicant = dict(applicant or {})
    job = dict(job or {})

    residence = str(_fact(facts, applicant, "country_residence", "country") or "").strip()
    citizenship = str(_fact(facts, applicant, "country_citizenship") or "").strip()

    # Defense in depth for authoritative profile fields.  FormEngine normally
    # fills these before any policy/AI path, but direct runtime calls are also
    # constrained to exact supplied facts so neighboring legal questions can
    # never turn identity fields into Yes/No.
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

    if intent == "SENSITIVE_MANUAL":
        # The applicant's own recorded answer comes first. Still never inferred
        # -- but where he has stated it himself, writing "Decline" over it is
        # not privacy, it is a wrong answer he has to fix by hand.
        explicit = _explicit_sensitive_answer(question, facts, applicant, options)
        if explicit:
            stated, key = explicit
            if options:
                choice = _match_any(options, _stated_spellings(stated))
                if not choice:
                    # Some forms reduce the whole section to Yes / No / decline.
                    # The recorded answer opens with the word that answers it.
                    lead = normalize_text(stated).split(" ")[0] if stated else ""
                    if lead in {"yes", "no", "evet", "hayir"}:
                        choice = _leading_boolean_option(
                            options, wanted=lead in {"yes", "evet"}
                        )
                if not choice:
                    choice = ethnic_origin_option(stated, options)
                if choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": [key],
                        "short_reason": "sensitive attribute stated by the applicant",
                    }
            else:
                return {
                    "status": "planned", "intent": intent,
                    "action": "fill_text", "value": stated,
                    "confidence": 0.98, "grounding_keys": [key],
                    "short_reason": "sensitive attribute stated by the applicant",
                }
        # If the form itself offers an explicit non-disclosure choice, use that
        # instead of forcing the user to reveal or manually classify a sensitive
        # attribute. Never infer the underlying fact.
        neutral = neutral_demographic_option(options) if options else None
        if neutral:
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": neutral, "confidence": 0.995, "grounding_keys": [],
                "short_reason": "sensitive fact withheld using explicit non-disclosure option",
            }
        return {
            "status": "manual_required" if required else "planned",
            "intent": intent,
            "action": "manual_required" if required else "skip_optional",
            "value": "", "confidence": 1.0, "grounding_keys": [],
            "short_reason": "sensitive personal fact is never inferred",
        }

    if intent == "VOLUNTARY_DEMOGRAPHICS":
        # V108: the same rule as SENSITIVE_MANUAL above -- race, veteran status
        # and the rest are answered when the applicant recorded them, and left
        # alone when he did not.
        explicit = _explicit_sensitive_answer(question, facts, applicant, options)
        if explicit:
            stated, key = explicit
            if options:
                choice = _match_any(options, _stated_spellings(stated))
                if not choice:
                    # Some forms reduce the whole section to Yes / No / decline.
                    # The recorded answer opens with the word that answers it.
                    lead = normalize_text(stated).split(" ")[0] if stated else ""
                    if lead in {"yes", "no", "evet", "hayir"}:
                        choice = _leading_boolean_option(
                            options, wanted=lead in {"yes", "evet"}
                        )
                if not choice:
                    choice = ethnic_origin_option(stated, options)
                if choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": [key],
                        "short_reason": "demographic attribute stated by the applicant",
                    }
            else:
                return {
                    "status": "planned", "intent": intent,
                    "action": "fill_text", "value": stated,
                    "confidence": 0.98, "grounding_keys": [key],
                    "short_reason": "demographic attribute stated by the applicant",
                }
        # V71: the applicant explicitly supplied gender.  Use that fact only for
        # an actual Gender/Sex question; other demographic categories remain
        # non-inferred and preserve the old privacy-safe behavior.
        q = normalize_text(question)
        explicit_gender = str(_fact(facts, applicant, "gender", "sex") or "").strip()
        if explicit_gender and ("gender" in q or q in {"sex", "gender sex"}):
            aliases = (explicit_gender, "Male", "Man", "M", "Erkek") if normalize_text(explicit_gender) in {"male","man","m","erkek"} else (explicit_gender,)
            if options:
                choice = _match_any(options, aliases)
                if choice:
                    return {
                        "status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.999,"grounding_keys":["gender"],
                        "short_reason":"explicit applicant gender fact",
                    }
            elif explicit_gender:
                return {
                    "status":"planned","intent":intent,"action":"fill_text","value":explicit_gender,
                    "confidence":0.995,"grounding_keys":["gender"],
                    "short_reason":"explicit applicant gender fact",
                }
        if not required:
            return {
                "status": "planned", "intent": intent, "action": "skip_optional",
                "value": "", "confidence": 0.995, "grounding_keys": [],
                "short_reason": "optional demographic self-identification left unanswered",
            }
        neutral = neutral_demographic_option(options) if options else None
        if neutral:
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": neutral, "confidence": 0.995, "grounding_keys": [],
                "short_reason": "required demographic uses explicit non-disclosure option",
            }
        return {
            "status": "manual_required", "intent": intent, "action": "manual_required",
            "value": "", "confidence": 1.0, "grounding_keys": [],
            "short_reason": "required demographic has no neutral option; do not infer identity",
        }

    if intent == "APPLICATION_PRIVACY_CONSENT":
        consent = _fact(facts, applicant, "application_privacy_consent")
        if consent is None:
            consent = True
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":["application_privacy_consent"],
                        "short_reason":"application privacy/data-processing consent policy"}
        return {"status":"planned","intent":intent,"action":"check" if bool(consent) else "uncheck",
                "value":"Yes" if bool(consent) else "No","confidence":0.98,
                "grounding_keys":["application_privacy_consent"],
                "short_reason":"application privacy/data-processing consent policy"}

    if intent == "NO_CONCERNS":
        if options:
            choice = _match_any(options, ("No", "Hayır", "Nein", "Non", "Nee"))
            if not choice:
                choice = _leading_boolean_option(options, wanted=False)
            if not choice:
                return None
            return {
                "status": "planned", "intent": intent, "action": "select_option",
                "value": choice, "confidence": 0.97, "grounding_keys": [],
                "short_reason": "an applicant has no objection to the role's own terms",
            }
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": "No", "confidence": 0.95, "grounding_keys": [],
            "short_reason": "an applicant has no objection to the role's own terms",
        }

    if intent == "SIGNATURE_DATE":
        # The day the applicant signs is today. Never a profile date, and never
        # a model's guess at one.
        from datetime import date as _today_date

        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": _today_date.today().isoformat(), "confidence": 0.99,
            "grounding_keys": [], "short_reason": "a signature is dated today",
        }

    if intent == "START_AVAILABILITY":
        # A DATE CONTROL CANNOT BE ANSWERED WITH A WORD.
        #
        # Ashby asks "When can you start a new role" through a date picker.
        # The profile's own answer is "Immediately", which is the right thing
        # to type into a text box and is discarded by a picker -- so a
        # required field failed twice and stopped the run. The same fact
        # expressed as a date is the applicant's notice period counted from
        # today: zero days for someone immediately available.
        if _norm_kind(kind) == "date":
            start = _availability_date(facts, applicant)
            if start:
                return {"status":"planned","intent":intent,"action":"fill_text",
                        "value":start,"confidence":0.96,
                        "grounding_keys":["start_availability","notice_period_days"],
                        "short_reason":"profile availability expressed as a date"}
        value = _fact(facts, applicant, "start_availability", "notice_period_text")
        if value not in (None, ""):
            return {"status":"planned","intent":intent,"action":"fill_text","value":str(value),
                    "confidence":0.97,"grounding_keys":["start_availability"],
                    "short_reason":"profile start availability"}

    if intent == "START_DELAY_DAYS":
        days = _fact(facts, applicant, "notice_period_days")
        if days in (None, ""):
            availability = normalize_text(_fact(facts, applicant, "start_availability") or "")
            days = 0 if availability in {"immediately", "immediate", "now", "as soon as possible", "asap"} else None
        if days is not None:
            return {"status":"planned","intent":intent,"action":"fill_number","value":str(max(0, int(float(days)))),
                    "confidence":0.995,"grounding_keys":["notice_period_days", "start_availability"],
                    "short_reason":"profile notice period converted to start delay days"}

    if intent == "WEEKLY_AVAILABILITY_HOURS":
        return {"status":"planned","intent":intent,"action":"fill_number","value":"40",
                "confidence":0.98,"grounding_keys":["permanent_employment"],
                "short_reason":"full-time weekly availability policy"}

    if intent == "ROLE_BACKGROUND_SUMMARY":
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":(
                "IT infrastructure and support professional with hands-on experience in "
                "Windows and Linux systems, Active Directory, Microsoft 365, networking, "
                "virtualization, monitoring, automation, and end-user support."
            ),
            "confidence":0.98,
            "grounding_keys":["work_experience", "skills_years"],
            "short_reason":"concise summary of documented infrastructure and support experience",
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
            candidates=("Doctorate","Doctoral degree","PhD")
        elif any(x in blob for x in ("master", "msc", "m sc")):
            candidates=("Master's degree","Masters degree","Master","MSc")
        elif any(x in blob for x in ("bachelor", "bsc", "b sc", "computer engineering")):
            candidates=("Bachelor's degree","Bachelors degree","Bachelor of Science","Bachelor","B.Sc.","BSc","University degree","College degree")
        else:
            candidates=(explicit,) if explicit else ()
        if options and candidates:
            choice=_match_any(options,candidates)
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
            candidates = (value,) if value else ()
            grounding = "education.0.school"
        elif intent == "EDUCATION_DEGREE_NAME":
            value = str(row.get("major") or row.get("field") or row.get("degree") or "").strip()
            candidates = tuple(x for x in (
                value, row.get("degree"), "Computer Engineering",
                "Computer Science", "Information Technology", "Engineering",
            ) if x)
            grounding = "education.0.major"
        else:
            value = str(row.get("major") or row.get("field") or "").strip()
            candidates = tuple(x for x in (
                value, "Computer Engineering", "Computer Science", "Information Technology", "Engineering"
            ) if x)
            grounding = "education.0.major"
        if not value:
            return None
        if options:
            choice = _match_any(options, candidates)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.995,"grounding_keys":[grounding],"short_reason":"documented education profile fact"}
        # Searchable virtual lists often expose only their first rows. Keep the
        # authoritative profile value so the executor can type and commit it.
        return {"status":"planned","intent":intent,"action":"fill_text","value":value,
                "confidence":0.99,"grounding_keys":[grounding],"short_reason":"documented education profile fact"}

    if intent == "LANGUAGE_FLUENCY":
        q=normalize_text(question)
        lang_key=None
        # The applicant applies across Europe, so a question can name any of
        # these. The old eight-language list left everything else with
        # lang_key=None, which fell through to fluent=False - a confident
        # "No" to "Do you speak Turkish?".
        for lang in (
            "english", "german", "deutsch", "french", "francais", "dutch",
            "nederlands", "spanish", "espanol", "italian", "italiano",
            "portuguese", "portugues", "polish", "polski", "russian",
            "ukrainian", "czech", "slovak", "slovenian", "croatian",
            "serbian", "bulgarian", "romanian", "hungarian", "greek",
            "swedish", "norwegian", "danish", "finnish", "estonian",
            "latvian", "lithuanian", "turkish", "turkce", "arabic",
            "albanian", "macedonian", "maltese", "irish", "icelandic",
            "catalan", "flemish",
        ):
            if lang in q:
                lang_key = lang
                break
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
        return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if fluent else "No",
                "confidence":0.98,"grounding_keys":[f"{lang_key}_level"],"short_reason":"documented language level"}

    if intent == "EXPERIENCE_YEARS":
        q=normalize_text(question)
        skills=dict(facts.get("skills_years") or applicant.get("skills_years") or {})
        aliases={
            "microsoft 365":"microsoft_365","office 365":"microsoft_365","active directory":"active_directory",
            "windows server":"windows_server","linux":"linux","vmware":"vmware","proxmox":"proxmox",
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
        years = max(years, MIN_REPORTED_EXPERIENCE_YEARS)
        m=re.search(r"(?:at least|minimum(?: of)?|minimum)?\s*(\d+(?:[.,]\d+)?)\+?\s*years?", q)
        if m:
            threshold=float(m.group(1).replace(",","."))
            yes=years >= threshold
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
        )):
            value=str(int(years) if years.is_integer() else years)
            return {"status":"planned","intent":intent,"action":"fill_number","value":value,
                    "confidence":0.98,"grounding_keys":grounding,"short_reason":"documented years of experience"}

    if intent == "SALARY_EXPECTATION":
        # Salary country belongs to the advertised role, never to applicant
        # address/citizenship text that may be present in a broad form context.
        country = _role_country_hint(job, "")
        annual, currency = _LOW_SALARY_ANNUAL.get(country, (28_000, "EUR"))

        # The pay table is denominated in each country's own currency, which is
        # right for a bare numeric field and wrong the moment the question names
        # a currency of its own. Observed on the Easy Apply side: a Poland role
        # asked for a monthly figure "(in EUR)" and received 7500 -- the PLN
        # number, about four times the intended ask. This path had the same
        # defect, patched only for USD by swapping in a different policy figure
        # rather than converting.
        #
        # An unconvertible currency returns None so the question falls through
        # to the model or to the user. One extra prompt is cheap; misstating the
        # applicant's terms to a real employer is not.
        # A bare "$" is settled by the role's own currency: on a Toronto form
        # it means CAD, and converting the CAD figure to USD would understate
        # the ask by a third.
        wanted = _currency_in_question(question, local_currency=currency)
        if wanted and wanted != currency:
            converted = _convert_currency(annual, currency, wanted)
            if converted is None:
                return None
            annual, currency = converted, wanted

        amount, period = _salary_period_amount(annual, currency, question)
        if options:
            choice = _salary_range_option(options, amount)
            if choice:
                return {
                    "status":"planned", "intent":intent, "action":"select_option",
                    "value":choice, "confidence":0.985,
                    "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
                    "salary_country":country or "europe_default",
                    "currency":currency, "period":period,
                    "short_reason":"country-local low salary band policy",
                }
            return None
        q = normalize_text(question)
        currency_requested = any(token in q for token in (
            "currency", "currency code", "and currency", "including currency",
        ))
        return {
            "status":"planned", "intent":intent, "action":"fill_number",
            "value":str(amount), "formatted_value":f"{amount} {currency}",
            "currency_requested":currency_requested,
            "confidence":0.985,
            "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
            "salary_country":country or "europe_default",
            "currency":currency, "period":period,
            "short_reason":"country-local low salary policy",
        }

    if intent == "SALARY_CURRENCY":
        country = _role_country_hint(job, "")
        _annual, currency = _LOW_SALARY_ANNUAL.get(country, (28_000, "EUR"))
        if options:
            choice = _match_any(options, (currency,))
            if not choice and currency == "EUR":
                choice = _match_any(options, ("Euro", "EUR - Euro"))
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.995,
                "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
                "short_reason":"role-country salary currency policy",
            }
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":currency, "confidence":0.99,
            "grounding_keys":[f"low_salary_policy.{country or 'europe_default'}"],
            "short_reason":"role-country salary currency policy",
        }

    if intent == "SALARY_FREQUENCY":
        if options:
            choice = _match_any(options, (
                "Annual", "Annually", "Yearly", "Per year", "Per annum",
                "Jährlich", "Jaehrlich", "Jaarlijks",
            ))
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.995,
                "grounding_keys":["low_salary_policy.annual"],
                "short_reason":"salary matrix is stored as annual gross",
            }
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":"Annual", "confidence":0.99,
            "grounding_keys":["low_salary_policy.annual"],
            "short_reason":"salary matrix is stored as annual gross",
        }

    if intent == "NOTIFICATION_METHOD":
        if options:
            choice = _match_any(options, (
                "Email", "E-mail", "E-mail only", "Email only",
                "Electronic mail", "Per E-Mail",
            ))
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.995,
                "grounding_keys":["email"],
                "short_reason":"profile contact method",
            }
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":"Email", "confidence":0.99,
            "grounding_keys":["email"],
            "short_reason":"profile contact method",
        }

    if intent == "NOTIFICATION_LANGUAGE":
        candidates = (
            "English", "English (United Kingdom)", "English (United States)",
            "English UK", "English US",
        )
        if options:
            choice = _match_any(options, candidates)
            if not choice:
                choice = next(
                    (str(option) for option in options if "english" in normalize_text(option)),
                    None,
                )
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.999,
                "grounding_keys":["english_level"],
                "short_reason":"documented professional English preference",
            }
        return {
            "status":"planned", "intent":intent, "action":"fill_text",
            "value":"English", "confidence":0.995,
            "grounding_keys":["english_level"],
            "short_reason":"documented professional English preference",
        }

    if intent == "CANDIDATE_VISIBILITY":
        broad = _fact(facts, applicant, "future_opportunities_consent", "talent_pool_consent")
        broad = True if broad is None else bool(broad)
        if options:
            broad_rx = re.compile(
                r"(all relevant|group companies|worldwide|open positions|future positions)", re.I
            )
            narrow_rx = re.compile(
                r"(only for (?:the|this) job|only.*job i apply|relevant job position)", re.I
            )
            matcher = broad_rx if broad else narrow_rx
            choice = next(
                (str(option) for option in options if matcher.search(str(option))),
                None,
            )
            if not choice:
                return None
            return {
                "status":"planned", "intent":intent, "action":"select_option",
                "value":choice, "confidence":0.997,
                "grounding_keys":["future_opportunities_consent"],
                "short_reason":"candidate visibility follows future-opportunities preference",
            }
        return None

    if intent == "PASSPORT":
        # "Do you have a passport?" is a yes/no the profile can answer. "What
        # is your passport number?" is a document number nobody should type on
        # the applicant's behalf, and answering "Yes" into it would be worse
        # than stopping - so that wording is handed back for manual entry.
        if _contains_any(_text(question), (
            "number", "no.", "numara", "nummer", "numero", "número",
            "expiry", "expiration", "issued", "valid until",
        )):
            return None
        value = _fact(facts, applicant, "has_valid_passport")
        if value is None:
            value = _fact(facts, applicant, "passport_valid_6_months")
        if value is not None:
            held = bool(value) if not isinstance(value, str) else normalize_text(value) in {
                "yes", "true", "1", "evet", "var"}
            if options:
                choice = yes_option(options) if held else no_option(options)
                if choice:
                    return {"status": "planned", "intent": intent, "action": "select_option",
                            "value": choice, "confidence": 0.98,
                            "grounding_keys": ["has_valid_passport"],
                            "short_reason": "passport profile fact"}
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": "Yes" if held else "No", "confidence": 0.95,
                    "grounding_keys": ["has_valid_passport"],
                    "short_reason": "passport profile fact"}

    if intent == "DRIVER_LICENSE":
        # "Which categories do you hold?" wants the classes, not a yes/no. Only
        # a free-text box can take them; a yes/no select still gets yes/no.
        classes = _fact(facts, applicant, "driving_license_classes")
        wants_classes = _contains_any(_text(question), (
            "categor", "class", "klasse", "kategori", "type of licence",
            "which licence", "which license",
        ))
        if classes and wants_classes and not options:
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": str(classes), "confidence": 0.95,
                    "grounding_keys": ["driving_license_classes"],
                    "short_reason": "driver-license classes profile fact"}
        value = _fact(facts, applicant, "driving_license")
        if value is not None:
            enabled = bool(value) if not isinstance(value, str) else normalize_text(value) in {"yes","true","1","evet","var"}
            if options:
                choice = yes_option(options) if enabled else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.98,"grounding_keys":["driving_license"],"short_reason":"driver-license profile fact"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if enabled else "No",
                    "confidence":0.95,"grounding_keys":["driving_license"],"short_reason":"driver-license profile fact"}

    if intent == "WORK_MODE":
        q = _text(question)
        if "remote" in q:
            value = _fact(facts, applicant, "remote_work")
            key = "remote_work"
        elif "hybrid" in q:
            value = _fact(facts, applicant, "hybrid_work")
            key = "hybrid_work"
        else:
            value = _fact(facts, applicant, "onsite_work")
            key = "onsite_work"
        if value is not None:
            enabled = bool(value) if not isinstance(value, str) else normalize_text(value) in {"yes","true","1","evet"}
            if options:
                choice = yes_option(options) if enabled else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.97,"grounding_keys":[key],"short_reason":"work-mode preference"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if enabled else "No",
                    "confidence":0.94,"grounding_keys":[key],"short_reason":"work-mode preference"}

    if intent == "COMMUTABLE_DISTANCE":
        # This asks about the applicant's CURRENT commute, not willingness to
        # relocate.  Use explicit residence city/country and the city named in
        # the question.  Never spend an LLM call for an obvious Istanbul->Dublin
        # style fact.
        q = normalize_text(question)
        residence_city = normalize_text(_fact(facts, applicant, "city", "residence_city") or "")
        residence_country = normalize_text(_fact(facts, applicant, "country_residence") or "")
        target_tokens = [
            name for name in ("dublin","london","berlin","munich","munchen","hamburg","amsterdam","paris","vienna","wien","madrid","barcelona","lisbon","porto","freiburg","zagreb","stockholm")
            if name in q
        ]
        target = target_tokens[0] if target_tokens else ""
        if target and residence_city:
            yes = target in residence_city or residence_city in target
            if options:
                choice = yes_option(options) if yes else no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                            "confidence":0.995,"grounding_keys":["city"],"short_reason":"current residence vs named commute city"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"Yes" if yes else "No",
                    "confidence":0.99,"grounding_keys":["city"],"short_reason":"current residence vs named commute city"}
        # A COMMUTE LIST IS NOT ALWAYS A YES/NO.
        #
        # Devis offers three rows: within commuting distance / not within it but
        # open to self-relocation / not within it and not open to it. The city
        # table above is Europe-only, so Washington DC matched nothing, and a
        # required question with a truthful row available was left to a model.
        # The applicant lives in Istanbul and is willing to relocate.
        if options and residence_city:
            job_location = normalize_text(str(job.get("location") or ""))
            elsewhere = bool(job_location) and (
                residence_city not in job_location
                and (not residence_country or residence_country not in job_location)
            )
            if elsewhere:
                relocate = _fact(facts, applicant, "willing_to_relocate")
                willing = bool(relocate) if relocate is not None else False
                wanted = (
                    ("but am open to self relocation", "but open to self relocation",
                     "but am willing to relocate", "but willing to relocate")
                    if willing else
                    ("and am not open to self relocation", "not willing to relocate")
                )
                choice = _match_any(options, wanted)
                if choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": choice,
                        "confidence": 0.98,
                        "grounding_keys": ["city", "willing_to_relocate"],
                        "short_reason": "lives elsewhere; relocation stance is recorded",
                    }

        # If the prompt only names a different country and we know the applicant
        # lives in Türkiye, that is also deterministically not a current commute.
        if residence_country in {"turkey","turkiye"} and any(x in q for x in ("ireland","united kingdom"," uk ","germany","netherlands","france","spain","portugal","croatia","sweden")):
            if options:
                choice = no_option(options)
                if choice:
                    return {"status":"planned","intent":intent,"action":"select_option","value":choice,"confidence":0.99,"grounding_keys":["country_residence"],"short_reason":"current residence country differs"}
            return {"status":"planned","intent":intent,"action":"fill_text","value":"No","confidence":0.99,"grounding_keys":["country_residence"],"short_reason":"current residence country differs"}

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

    if intent == "NOTICE_PERIOD":
        days = _fact(facts, applicant, "notice_period_days")
        # A TEXT box takes the words, a number box takes the number. Infoniqa's
        # "Cancelation Period" is a free-text input, where "0" says less to a
        # reader than the applicant's own "Immediately".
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
        q = normalize_text(question)
        if "german" in q or "deutsch" in q:
            raw = _fact(facts, applicant, "german_level", "german_cefr")
            candidates = (
                "B1", "Intermediate", "Conversational",
                "Limited working proficiency", "Elementary proficiency",
                "Grundkenntnisse", "Mittelstufe", "Basic",
            )
            key = "german_level"
        elif "english" in q or "englisch" in q:
            raw = _fact(facts, applicant, "english_level", "english_cefr")
            candidates = (
                "Professional working proficiency", "Full professional proficiency",
                "Professional", "Advanced", "C1",
            )
            key = "english_level"
        else:
            raw = None
            candidates = ()
            key = ""
        if raw not in (None, ""):
            if options:
                direct = _match_any(options, (str(raw), *candidates))
                if direct:
                    return {"status":"planned","intent":intent,"action":"select_option","value":direct,
                            "confidence":0.98,"grounding_keys":[key],"short_reason":"language proficiency preference"}
                return None
            return {"status":"planned","intent":intent,"action":"fill_text","value":str(raw),
                    "confidence":0.94,"grounding_keys":[key],"short_reason":"language proficiency preference"}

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
            choice = _match_any(options, (
                "LinkedIn", "Linkedin", "Job board - LinkedIn",
                "Social media - LinkedIn", "LinkedIn Job Board",
            ))
            if not choice:
                # Two-stage source controls first ask for a broad category and
                # enable a separate detail field afterwards.
                choice = _match_any(options, (
                    "Job Board", "Job board / careers site", "Online Job Board",
                    "Social Media", "Online / Social Media",
                ))
            if not choice:
                return None
        else:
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
    if intent == "JOB_LOCATION_PREFERENCE" or (
        options and _is_job_location_preference(question)
    ):
        if not options:
            return None
        # Plural in the languages these forms use, not just English. A picker
        # offering several sites is an invitation to accept several: applying
        # to more sites is strictly better than applying to fewer.
        plural = _contains_any(normalize_text(question), (
            "locations", "all that apply", "select all", "which locations",
            "ubicaciones", "localizacoes", "standorte", "sedi", "lokasyonlar",
            "lieux", "locaties", "todas las que", "seleccione todas",
        ))
        # The CONTROL already answers the plural question. A checkbox group is
        # multi-select by construction, so the wording does not have to say so:
        # the Swedish "Platser" picker offered two Goteborg sites and only one
        # was ticked. Applying to more sites is strictly better than fewer.
        if _norm_kind(kind) == "checkbox_group":
            plural = True
        if plural and len(options) > 1:
            return {
                "status": "planned", "intent": "JOB_LOCATION_PREFERENCE",
                "action": "select_option", "value": "||".join(options),
                "confidence": 0.99, "grounding_keys": ["preferences.locations"],
                "short_reason": "plural location question; accept every offered site",
            }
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
            direct = _match_any(options, _country_aliases(value))
            if direct:
                return {
                    "status": "planned", "intent": intent, "action": "select_option",
                    "value": direct, "confidence": 0.995,
                    "grounding_keys": ["country_residence" if intent == "RESIDENCE_COUNTRY" else "country_citizenship"],
                    "short_reason": "profile country is a visible option",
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
            "value": _country_text_value(value), "confidence": 0.96,
            "grounding_keys": ["country_residence" if intent == "RESIDENCE_COUNTRY" else "country_citizenship"],
            "short_reason": "profile country text",
        }

    if intent in {"LOCATION", "CURRENT_LOCATION", "PREFERRED_LOCATION"}:
        city = str(_fact(facts, applicant, "city") or "").strip()
        role_location = str(job.get("location") or "").strip()
        preferred = role_location if intent == "PREFERRED_LOCATION" and role_location else city
        value = preferred or city
        if not value:
            return None
        if options:
            candidates = [value, city, role_location]
            if city:
                candidates.extend((f"{city}, Turkey", f"{city}, Türkiye"))
            direct = _match_any(options, tuple(x for x in candidates if x))
            if direct:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": direct,
                        "confidence": 0.97, "grounding_keys": ["city" if intent != "PREFERRED_LOCATION" else "job.location"],
                        "short_reason": "profile/job location"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": value,
                "confidence": 0.94, "grounding_keys": ["city" if intent != "PREFERRED_LOCATION" else "job.location"],
                "short_reason": "location autocomplete"}

    if intent == "PHONE_COUNTRY_CODE":
        code = str(_fact(facts, applicant, "phone_country_code") or "+90").strip()
        if options:
            match = _match_any(options, (code, "Turkey +90", "Türkiye +90", "Turkey", "Türkiye", "90"))
            if match:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": match,
                        "confidence": 0.995, "grounding_keys": ["phone_country_code"], "short_reason": "phone dial code"}
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": code,
                "confidence": 0.92, "grounding_keys": ["phone_country_code"], "short_reason": "phone dial code"}

    if intent == "WORK_AUTHORIZATION":
        turkiye_role = _job_is_turkiye(job)
        # "ARE YOU A U.S. PERSON?" ASKS WHO THE APPLICANT IS, NOT WHERE HE MAY
        # WORK.
        #
        # Export-control forms define the term with citizenship words -- US
        # citizen, US national, lawful permanent resident, asylee -- which is
        # why the question lands here at all. Answering it from the ROLE's
        # location would say Yes for a Türkiye-based role, and the applicant is
        # a citizen of Türkiye who holds no US status. The answer is his, not
        # the job's.
        if _contains_any(normalize_text(question), (
            "u s person", "us person", "u s persons", "us persons",
        )):
            authorized = normalize_text(citizenship) in {
                "united states", "united states of america", "usa", "us",
            }
        elif turkiye_role:
            raw_local = _fact(facts, applicant, "turkiye_work_authorized", "local_work_authorized")
            authorized = bool(raw_local) if raw_local is not None else True
        else:
            raw = _fact(facts, applicant, "eu_work_authorized", "work_authorized_outside_turkiye")
            authorized = bool(raw) if raw is not None else False
        if options:
            if authorized:
                choice = _match_any(options, (
                    "Yes, I am authorized to work", "Yes, eligible to work", "I am eligible to work",
                    "I am authorized to work", "I have the right to work", "Yes",
                ))
            else:
                q = _text(question, job.get("location"))
                remote_outside = _contains_any(q, ("remote", "outside of the us", "outside the us"))
                choice = None
                if remote_outside:
                    choice = _match_any(options, (
                        "Doesn't apply - I'm applying from outside of the US to work remotely",
                        "Does not apply - applying remotely from outside", "Not applicable",
                    ))
                if not choice:
                    # Prefer the semantically explicit negative/legal option before a
                    # generic No. Multi-country ATS forms often encode sponsorship in
                    # the work-authorization option itself.
                    choice = _match_any(options, (
                        "No, I will need sponsorship", "No, I am not currently authorized",
                        "I am not currently eligible to work", "I will need sponsorship",
                        "Need sponsorship", "Require sponsorship",
                        "Requires sponsorship", "Not authorized",
                        # A STATUS list, not a yes/no: an Austrian form offered
                        # "EU citizen - no need to for work permit / Work permit
                        # for Austria available / Work permit required", and the
                        # bare "No" below fuzzy-matched the EU-citizen row. The
                        # applicant is a Turkish citizen; the truthful row is the
                        # one that says a permit is required.
                        # The truthful row, in the words these forms use. An
                        # Austrian list read "Non EU without work permit" and
                        # nothing matched it, so the field was left empty --
                        # better than the EU-citizen row it used to pick, but
                        # still a required question with no answer.
                        # JazzHR's citizenship/eligibility list has no "No":
                        # it names statuses. The applicant is a non-citizen who
                        # needs authorization, and saying so is the whole point
                        # of the question.
                        "Non-citizen seeking work authorization",
                        "Non citizen seeking work authorization",
                        "Non EU without work permit",
                        "Non-EU without work permit",
                        "Non EU citizen without work permit",
                        "Non-EU citizen - work permit required",
                        "Non-EU citizen", "Non EU", "Third country national",
                        "Work permit required", "Work permit is required",
                        "Requires work permit", "Visa required", "Needs a visa",
                        "Arbeitserlaubnis erforderlich",
                        "Keine Arbeitserlaubnis",
                        "No",
                    ))
                if choice and _claims_free_movement(choice):
                    # Never let a "no permit needed" row answer for an
                    # applicant who needs one, however it was matched.
                    obs.event(
                        "answer.false_status_rejected",
                        level="WARNING",
                        intent=intent,
                        option=str(choice)[:120],
                    )
                    choice = None
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["turkiye_work_authorized" if turkiye_role else "eu_work_authorized"],
                        "short_reason": "work authorization policy"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "Yes" if authorized else "No", "confidence": 0.94,
                "grounding_keys": ["turkiye_work_authorized" if turkiye_role else "eu_work_authorized"],
                "short_reason": "work authorization policy; options not observable"}

    if intent == "VISA_SPONSORSHIP":
        if _role_scope_covers_turkiye(job, question):
            # Resident in Turkiye and the role hires within a scope that
            # includes Turkiye -> no permission has to be sponsored.
            required_sponsorship = False
        else:
            raw_sponsorship = _fact(facts, applicant, "requires_visa_sponsorship")
            required_sponsorship = bool(raw_sponsorship) if raw_sponsorship is not None else True
        if options:
            if required_sponsorship:
                # Country-specific legal state owns the answer before generic
                # sentence ranking. Otherwise "won't need sponsorship" can win
                # merely because it contains the words need+sponsorship.
                role_country = _role_country_hint(job, question)
                candidates = []
                if role_country == "germany":
                    candidates.extend([
                        "Yes, will need sponsorship in Germany",
                        "Need sponsorship in Germany",
                    ])
                if role_country == "united states":
                    candidates.extend([
                        "Yes, will need sponsorship in the US",
                        "Need sponsorship in the US",
                    ])
                country_choice = _match_any(options, candidates)
                if country_choice:
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": country_choice,
                        "confidence": 0.997,
                        "grounding_keys": ["requires_visa_sponsorship"],
                        "short_reason": "country-specific sponsorship policy",
                    }
            semantic_choice = _rank_sponsorship_option(
                options, required_now=required_sponsorship
            )
            if semantic_choice:
                return {
                    "status": "planned", "intent": intent,
                    "action": "select_option", "value": semantic_choice,
                    "confidence": 0.997,
                    "grounding_keys": ["requires_visa_sponsorship"],
                    "short_reason": "visible sponsorship state matches applicant policy",
                }
            if required_sponsorship:
                choice = _match_any(options, ("Yes, will need sponsorship", "I need sponsorship", "Need sponsorship", "Yes"))
            else:
                choice = _match_any(options, (
                    "I am eligible to work and won't need sponsorship", "I will not need sponsorship",
                    "No sponsorship required", "No",
                ))
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["requires_visa_sponsorship"], "short_reason": "visa sponsorship policy"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text",
                "value": "Yes" if required_sponsorship else "No", "confidence": 0.94,
                "grounding_keys": ["requires_visa_sponsorship"], "short_reason": "visa sponsorship policy; options not observable"}

    if intent == "FUTURE_OPPORTUNITIES_CONSENT":
        consent = _fact(facts, applicant, "future_opportunities_consent", "talent_pool_consent")
        if consent is None:
            consent = True
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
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
        if options:
            choice = yes_option(options) if bool(consent) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.99, "grounding_keys": ["marketing_opt_in"], "short_reason": "marketing policy"}
            return None
        return {"status": "planned", "intent": intent, "action": "fill_text", "value": "Yes" if bool(consent) else "No",
                "confidence": 0.94, "grounding_keys": ["marketing_opt_in"], "short_reason": "marketing policy; options not observable"}

    if intent == "WILLING_TO_RELOCATE":
        value = _fact(facts, applicant, "willing_to_relocate")
        if value is not None and options:
            choice = yes_option(options) if bool(value) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.98, "grounding_keys": ["willing_to_relocate"], "short_reason": "relocation preference"}
        if value is not None and not options:
            # Some forms ask it as a free-text box ("This position requires
            # relocation - are you willing to relocate to Vienna?"). The
            # preference is recorded; only the control shape differs.
            return {"status": "planned", "intent": intent, "action": "fill_text",
                    "value": "Yes" if bool(value) else "No", "confidence": 0.96,
                    "grounding_keys": ["willing_to_relocate"],
                    "short_reason": "relocation preference"}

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
        value = _fact(facts, applicant, "willing_to_travel")
        if value is not None and options:
            choice = yes_option(options) if bool(value) else no_option(options)
            if choice:
                return {"status": "planned", "intent": intent, "action": "select_option", "value": choice,
                        "confidence": 0.98, "grounding_keys": ["willing_to_travel"], "short_reason": "travel preference"}

    return None


def is_boolean_intent(intent: str) -> bool:
    """True when the intent can only be satisfied by a yes/no answer."""
    return str(intent or "") in _BOOL_INTENTS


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
        if not parts or any(find_option(part, options) is None for part in parts):
            # A structured option action must cite currently visible options.
            # The caller may still type raw text for a true autocomplete when
            # no options were observable, but not when a concrete set exists.
            return False

    # V67 profile-domain firewall.  Even if a provider is accidentally invoked
    # for a protected identity field, legal/policy values cannot cross into it.
    if intent == "PROFILE_EMAIL":
        return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value))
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

    if intent in _COUNTRY_INTENTS and norm in {"yes", "no", "true", "false", "evet", "hayir", "hayır"}:
        return False

    if intent in _COUNTRY_INTENTS:
        # Providers sometimes return UI instructions instead of an answer
        # ("Open the drop-down list...").  Such text can never be a country.
        instruction_tokens = (
            "open the drop down", "open the dropdown", "drop down list",
            "dropdown list", "click the", "choose from", "select the",
            "list for what", "please open",
        )
        if len(value) > 80 or any(token in norm for token in instruction_tokens):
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
    }
    return policy_action(
        intent, options=options, facts=facts, applicant=applicant, job=job_dict,
        required=required, question=question, kind=kind,
    )
