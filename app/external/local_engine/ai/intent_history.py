"""Recognize employment and education cards and previous employment."""
from __future__ import annotations

import re
from typing import Any
from .option_matching import (
    _fact,
    _strip_required_decoration,
)
from .semantic_base import (
    _text,
    normalize_text,
)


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


_PRIOR_EMPLOYMENT_QUESTION_MARKERS: tuple[str, ...] = (
    "are you a former", "are you an ex", "have you", "did you", "were you",
    "waren sie", "haben sie",
)


_FORMER_EMPLOYEE_MARKERS: tuple[str, ...] = (
    "ever been an employee", "previous employee", "former employee",
    "employee intern student ambassador", "previously employed by",
    "previously employed with", "previously employed at",
    "have you ever worked for this company", "have you worked for us before",
    "have you previously worked", "have you ever worked at",
    "have you ever worked for", "have you worked at",
    "did you work for", "worked for us previously", "worked here before",
    # Paylocity: "Have you worked with us before?" matched none of the above,
    # the model answered Yes, and a former-employee block (dates, position)
    # opened and was filled with invented history.
    "have you worked with us", "have you ever worked with us",
    "have you worked for us", "have you ever worked for us",
    "have you worked here", "have you ever worked here",
    "have you been employed with us", "have you been employed by us",
    "are you a former", "are you a rehire", "rehire", "boomerang",
    "have you been employed by", "past employment with",
    "waren sie bereits", "schon einmal bei uns", "frueher bei uns",
    "früher bei uns", "daha once calistiniz", "daha önce çalıştınız",
    # Accenture/Avanade Workday: "At your current employer, are you currently
    # working on a project with Accenture or have you worked on a project with
    # Accenture in the past 24 months?" -- read as CURRENT_COMPANY, unanswered.
    "working on a project with", "worked on a project with",
    # People First Bank: "Have you worked for Heritage Bank ... previously?"
    "have you worked for",
)


def asks_former_employee(text: str) -> bool:
    """A former-employee question names THIS employer, not a kind of work.

    "Have you previously worked in a similar industry or role?" (Jobvite,
    iSoftStone) matched "have you previously worked" and was answered No:
    an experience question read as a rehire question.
    """
    from .semantic_base import _contains_any

    # "Have you worked with Envista or an affiliate company under any
    # capacity?": the company plus its affiliates is the employer (2026-11-11).
    group = re.search(r"\b(?:worked|work|been employed)\b.{0,60}\bor (?:(?:any|one) of )?(?:an?|any|its|their|our|the) (?:\w+ )?(?:affiliat\w*|subsidiar\w*|group compan\w*)", text)
    # "Are you a current or former City of Philadelphia employee?"
    group = group or re.search(r"\b(?:current(?:ly)?|present) (?:or|and|/) (?:former|past|previous)\b.{0,60}\bemployee\b", text)
    # "Have you ever worked with Bosch groups earlier?" went Yes as a tool twice.
    # A user/work/focus group is no employer.
    group = group or re.search(
        r"\b(?:ever|previously|already|before) (?:worked|work|been) (?:with|for|at|in) (?:the )?(?!(?:an?|any|other|large|small|user|working|focus|security|different|active|resource)\b)"
        r"[\w&.-]+(?: [\w&.-]+)? (?:groups?|companies|corporation)\b(?! (?:polic\w*|polis\w*|chats?|management))", text)
    if not group and not _contains_any(text, _FORMER_EMPLOYEE_MARKERS):
        return False
    names_employer = group or re.search(
        r"\b(us|our|here|this (?:company|organi[sz]ation|employer|firm)|the company|rehire|boomerang)\b", text
    )
    names_kind = re.search(
        r"\b(similar|same|comparable|related|such|industry|sector|field|environment|role|position|capacity|type of)\b"
        # "Have you worked for a managed service provider?" names a kind.
        r"|\b(?:worked|work|employed) (?:for|at|in|with) (?:a|an|any|other)\b", text
    )
    return bool(names_employer or not names_kind)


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


EMPLOYMENT_SECTION_HEADINGS: tuple[str, ...] = (
    "employment history", "work history", "work experience",
    "professional experience", "career history", "previous employment",
    "employer 1", "employer 2", "employer 3", "employer 4",
    "berufserfahrung", "werkervaring", "expérience professionnelle",
    "experiencia laboral", "esperienza lavorativa", "iş deneyimi",
    "is deneyimi", "doświadczenie zawodowe",
)


_EMPLOYER_RX = re.compile(
    r"\b(company|employer|organisation|organization|firma|unternehmen"
    r"|entreprise|azienda|empresa|[sş]irket|kurum)\b",
    re.I,
)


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
    # WHO YOU WORKED FOR IS THE CARD'S OWN QUESTION, AND IT IS NOT OPTIONAL.
    #
    # The heading was enough on its own, and a heading word is not a card: a
    # Dutch job advert lists "WERKERVARING 1-2 jaar" among its attributes, the
    # advert is the context every field on that page inherits, and the
    # applicant's own "Phone Number" was therefore classified as an employer's
    # phone. No profile fact answers that, so the policy returned
    # manual_required and the whole application stopped on the phone box.
    #
    # An employment card always asks who the employer was; the heading now
    # only replaces the second structural test, it no longer replaces both.
    if not _EMPLOYER_RX.search(nearby):
        return False
    if any(marker in nearby for marker in EMPLOYMENT_SECTION_HEADINGS):
        return True
    # Enovos/Bull: a contact block's "Phone Number" beside "our company" and
    # "position" read as a card and stopped as sensitive (2026-11-03). Without a
    # heading the two-kinds test needs the card's own words: dates AND a title box.
    if not re.search(r"\b(?:start date|end date|from date|currently work here|current position|job title|position title|responsibilities|duties|reason for leaving|employment type)\b", nearby):
        return False
    # A WHOLE PAGE IS NOT A CARD. meteocontrol's Personio form is one
    # container, so every box's context is the page: "our company", "this
    # position", "from"... passed the structural test and the applicant's
    # Phone Number became an employer's phone, left blank three runs in a row
    # (2026-10-30..11-01). A card's own text is short.
    if len(nearby) > 1200:
        return False
    return sum(1 for pattern in _EMPLOYMENT_ROW_KINDS if pattern.search(nearby)) >= 2


def applicant_contact_block(context: str) -> bool:
    """Does this text hold the applicant's own first AND last name boxes?"""
    nearby = normalize_text(context)
    return bool(re.search(r"\b(?:first|given) name\b", nearby) and re.search(r"\b(?:last|family|sur) ?name\b", nearby))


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
        # Beside their own First / Last Name it is their: Enovos (SuccessFactors)
        # puts the whole page in one container and stopped here (2026-12-19).
        if own not in {"employer phone", "supervisor phone"} and applicant_contact_block(context):
            return ""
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


_SCHOOL_RX = re.compile(
    r"\b(school|university|college|institution|universit[eäà]t|hochschule"
    r"|universiteit|universidad|universidade|universit[àé]|okul|üniversite"
    r"|uniwersytet)\b",
    re.I,
)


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


_PAID_RECORD_RX = re.compile(
    r"\b(?:current|last|latest|(?:most )?recent|previous|present|actual|existing|variable)\b"
    r"[\w\s/()-]{0,25}\b(?:salary|remuneration|compensation|package|pay|wage|bonus|benefits?|allowances?|perks?)"
    # Sysco: "any current additional benefits you have on top of your base
    # salary" took the 44000 expectation (2026-11-21).
    r"|\b(?:benefits?|allowances?|perks?)\b[\w\s,()-]{0,40}\bon top of (?:your|the)\b"
)
_ASKED_PAY_RX = re.compile(r"\b(?:desired|expect\w*|wish\w*|request\w*|target)\b")


def asks_current_pay(text: str) -> bool:
    """What the applicant IS paid (a record), not what the applicant asks for (a policy).

    Nadara's "Last remuneration package" and "Latest variable remuneration
    package (Bonus)" took the expectation figure, 34000 -- a past salary the applicant
    never earned, stated as fact.
    """
    probe = str(text or "").casefold()
    # "What are your current salary requirements?" went out as 0 (Qoria, 2026-12-28).
    if re.search(r"\b(?:salary|pay|compensation|remuneration|wage|rate) (?:requirements?|needs?|range requirements?|preferences?|targets?)\b", probe):
        return False
    return bool(_PAID_RECORD_RX.search(probe)) and not _ASKED_PAY_RX.search(probe)
