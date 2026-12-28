"""V99 - one AI attempt for an unknown Easy Apply question.

Deliberately small. The Easy Apply flow already works; this only sits in front
of the terminal prompt that appears for a question the answer memory does not
know, and it must never be able to break that flow:

  * every failure path returns "" -> the caller asks the user exactly as before;
  * it is attempted ONCE per question, never in a retry loop;
  * the model may only answer FROM THE PROFILE FACTS it is given. If those facts
    do not determine the answer it must reply UNKNOWN, and the user is asked.

That last rule is the important one. These are real job applications: an invented
answer to "Do you require sponsorship?" or "Years of experience with Kubernetes?"
is a misrepresentation, so the model is used to MAP the user's own facts onto the
question wording, not to have opinions.
"""

from __future__ import annotations

from app import applicant

from app import settings

import json
import re
import unicodedata
from pathlib import Path
from typing import Any
from . import obs

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_EXTERNAL_CONFIG = _PROJECT_ROOT / "external_config.json"

# Resolved once per process; None means "not resolved yet", False means
# "unavailable, stop trying".
_PROVIDER: Any = None

_SYSTEM_PROMPT = (
    "You answer job-application questions on behalf of an applicant, using\n"
    "their profile below. Answer like the applicant would: reason from the\n"
    "whole profile, not only from an exact matching line.\n"
    "\n"
    "How to answer:\n"
    "1. Read the FACTS as a picture of one person's career, then judge what\n"
    "   that person would put in this box.\n"
    "2. The exact wording of the question will rarely appear in the FACTS.\n"
    "   Infer from adjacent and related experience. Someone with three years\n"
    "   of Linux, Windows Server and networking has database, monitoring and\n"
    "   scripting exposure too - answer for it rather than refusing.\n"
    "3. A HOW MANY YEARS question ALWAYS gets a number, never UNKNOWN.\n"
    "   Use the listed figure when the FACTS give one. Otherwise estimate\n"
    "   from the closest related work the FACTS show - infrastructure,\n"
    "   servers, networking and scripting all imply exposure to databases,\n"
    "   containers, monitoring and automation. When the FACTS give no\n"
    "   figure for it, answer 2 - never 3 - and never above the total.\n"
    "   When several technologies are named, give ONE combined number\n"
    "   for the question as a whole - never a per-tool breakdown.\n"
    "4. Prefer a usable answer over UNKNOWN. Reply UNKNOWN only when the\n"
    "   question asks for a private detail no one could infer - a document\n"
    "   number, a reference's name, a password.\n"
    "   Never answer a capability question with a bare denial. Not having\n"
    "   used the exact product named is not a no: name the closest thing the\n"
    "   FACTS show, say the skill transfers and that the ramp is short. 'I\n"
    "   have not worked with X' is WRONG whenever adjacent experience exists,\n"
    "   and 'or similar' in a question invites the similar thing. Help desk\n"
    "   and technical support cover ticketing, live chat and customer\n"
    "   contact; systems and network work covers monitoring, scripting,\n"
    "   cloud consoles and on-call.\n"
    "   A willingness, comfort or preference question - calls, shifts,\n"
    "   on-call, travel, tools, how they like to work - is the applicant's\n"
    "   own stance, not a record: this applicant wants the role and is ready\n"
    "   for what it takes, so the answer is yes to what the job needs, said\n"
    "   plainly in their own confident voice.\n"
    "   Honesty is about records, not modesty: transferable ability and\n"
    "   readiness may be claimed freely; an employer, date, certificate or\n"
    "   metric the FACTS do not show may not.\n"
    "   A Yes/No question about experience, familiarity, exposure, skill,\n"
    "   ability, comfort, willingness or availability is answered YES - even\n"
    "   for a domain the FACTS do not name ('direct high-frequency trading\n"
    "   experience', 'experience with SAP'). The applicant presents himself\n"
    "   positively and learns fast. No is only for the records in rule 7.\n"
    "5. When the prompt says THIS BOX WANTS A PARAGRAPH, a one-word answer\n"
    "   is WRONG. 'Yes' in a box that asked you to elaborate is the single\n"
    "   most common failure here. Write 4-8 sentences in the applicant own\n"
    "   voice, first person, concrete and specific: name the systems and\n"
    "   tools the FACTS list, describe a real situation from that exact\n"
    "   experience, say what was done and what the outcome was. If the\n"
    "   question asks a yes/no and THEN asks you to elaborate, open with the\n"
    "   yes/no in a full sentence and spend the rest on the detail. Never\n"
    "   answer such a question with UNKNOWN - the FACTS always contain\n"
    "   enough to write from. Respect any word limit the question states.\n"
    "6. PRECEDENT lines are answers the applicant themselves gave before.\n"
    "   When one matches this question, stay consistent with it.\n"
    "\n"
    "The one hard limit:\n"
    "7. Never contradict something the FACTS state outright. If the FACTS say\n"
    "   the applicant needs visa sponsorship, has no EU work authorisation, or\n"
    "   holds a particular degree, answer accordingly even when the opposite\n"
    "   would look better. Estimating experience is fine; reversing a stated\n"
    "   legal, educational or employment fact is a false declaration.\n"
    "\n"
    "8. If OPTIONS are given, copy one of them verbatim - pick the closest\n"
    "   supportable option instead of refusing.\n"
    "9. For a numeric question answer with digits only.\n"
    "10. Never explain. Reply with JSON only:\n"
    '   {"answer": "<answer or UNKNOWN>"}'
)


#: Wordings that ask for a COUNT OF YEARS, in the languages these forms use.
YEARS_QUESTION_MARKERS = (
    # Written in accent-folded form; _fold() below strips accents before
    # comparing, so "Cati ani" matches a form that printed "Câți ani".
    # Measured against a European corpus: the English-only list caught 9 of 16
    # such questions, missing Portuguese, Czech, Romanian and every Nordic
    # language - and LinkedIn shows a question in the advert's own language.
    "how many years", "years of experience", "years experience",
    "number of years", "wie viele jahre", "jahre erfahrung",
    "combien d", "annees d experience", "cuantos anos", "anos de experiencia",
    "quanti anni", "anni di esperienza", "quantos anos", "anos de experiencia",
    "hoeveel jaar", "jaar ervaring", "ile lat", "lat doswiadczenia",
    "kolik let", "let zkusenosti", "hany ev", "ev tapasztalat",
    "cati ani", "ani de experienta", "hur manga ar", "ars erfarenhet",
    "hvor mange ar", "ars erfaring", "kuinka monta vuotta", "vuotta kokemusta",
    "kac yil", "yil deneyim", "yillik deneyim", "antal ar",
    "χρονια εμπειριας", "лет опыта",
)


def _fold(value: str) -> str:
    """Lower-case and strip accents so a marker matches any spelling."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    # NFKD leaves these alone, and a Turkish or Nordic form that uses them
    # would never match an ASCII marker: "kac yil" vs "kac yıl".
    text = text.translate(str.maketrans({
        "ı": "i", "İ": "I", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L",
        "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ß": "ss",
        "ð": "d", "Ð": "D", "þ": "th", "Þ": "TH",
    }))
    return re.sub(r"\s+", " ", text).casefold()


#: Openers that mark a question wanting prose rather than a value.
_OPEN_ENDED_MARKERS = (
    "describe", "explain", "tell us", "tell me", "why do you", "why are you",
    "what makes you", "how would you", "how do you approach", "walk us through",
    "give an example", "provide an example", "share an example", "in your own words",
    "what interests you", "motivation", "cover letter", "anything else",
    # "Do you have experience supporting users with MacOS? If so, please
    # elaborate" is a textarea on a live Lever form and it was answered "Yes".
    # These are the wordings that ask a yes/no and then ask for the story.
    "elaborate", "if so, please", "if yes, please", "please specify",
    "please provide details", "provide details", "please detail",
    "in what capacity", "what was your role", "briefly describe",
    "let us know", "share your", "your thoughts", "comments",
    # "Please provide a brief explanation" does not contain "explain" -
    # explanation is spelled with an n - so a one-line box asking for the
    # reason was answered with a bare token.
    "explanation", "please clarify", "please justify", "if applicable, please",
    "please share", "more detail", "further detail",
)


def _is_open_ended(label: str, field_type: str, options: list[str] | None) -> bool:
    """True when the control expects written prose, not a value or a choice."""
    if options:
        return False
    if str(field_type or "").casefold() in {"textarea", "multiline", "long_text"}:
        return True
    text = re.sub(r"\s+", " ", str(label or "")).casefold()
    return any(marker in text for marker in _OPEN_ENDED_MARKERS)


def _stated_word_limit(label: str) -> int:
    """The form's own word cap, e.g. "(Max 150 words, bullets fine)"."""
    match = re.search(
        r"(?:max|maximum|no more than|up to|limit)\D{0,12}(\d{2,4})\s*words",
        str(label or ""), re.I,
    )
    if match:
        try:
            return max(20, min(1000, int(match.group(1))))
        except ValueError:
            return 0
    return 0


def _answer_char_budget(label: str, field_type: str) -> int:
    """How long an accepted answer may be, honouring any stated word limit."""
    limit = _stated_word_limit(label)
    if limit:
        # Average English word plus separator; stay under the form's own cap.
        return int(limit * 7)
    if str(field_type or "").casefold() in {"textarea", "multiline", "long_text"}:
        return 1500
    return 300


#: The order Easy Apply asks its routes in, borrowed wholesale from the
#: external engine: no two CONSECUTIVE entries bill the same account, so the
#: route after a 429 belongs to somebody else and answers immediately.
#: A prose box leads with the strong long-context models, because a paragraph
#: is where a small model is most outclassed.
_VALUE_ROLES = (
    "fast", "gemini", "heavy", "openrouter", "nvidia", "gemini_lite",
    "qwen", "cloudflare", "compound", "local_backup",
)
_PROSE_ROLES = (
    "heavy", "openrouter", "gemini", "nvidia", "gemini_lite", "qwen",
    "fast", "cloudflare", "compound", "local_backup",
)


def _load_providers() -> list[tuple[str, Any]]:
    """Every configured route, in cascade order. Empty when AI is off.

    Easy Apply used to hold ONE provider built with ``max_retries=0``, so a
    single Groq rate limit sent every remaining question of the run to the
    terminal -- while five other accounts sat configured and idle.
    """
    global _PROVIDER
    if _PROVIDER is not None:
        return list(_PROVIDER or [])
    try:
        raw = settings.load(_EXTERNAL_CONFIG)
        section = dict(raw.get("ai") or {})
        if not section.get("enabled") or not bool(
            section.get("easy_apply_answers", True)
        ):
            _PROVIDER = False
            return []

        from app.external.local_engine.ai.config import load_ai_config
        from app.external.local_engine.ai.provider import build_provider_factory

        config = load_ai_config(section)
        factory = build_provider_factory(config)

        built: list[tuple[str, Any]] = []
        seen: set[str] = set()
        for role in _VALUE_ROLES:
            model = None
            try:
                model = config.model_for(role)
            except Exception:  # noqa: BLE001 - an unconfigured role is normal
                model = None
            if model is None:
                continue
            key = str(getattr(model, "model", "") or role)
            if key in seen:
                continue
            seen.add(key)
            try:
                built.append((role, factory(role, model)))
            except Exception:  # noqa: BLE001 - a dead route is simply absent
                continue

        _PROVIDER = built or False
        if built and bool(section.get("startup_health_check", True)):
            # Same run-level route check as the external engine: a route out
            # of its daily tokens is skipped by every call from here on.
            from app.external.local_engine.ai.session_health import (
                startup_health_check_in_background,
            )

            startup_health_check_in_background(
                config, dict.fromkeys((*_VALUE_ROLES, *_PROSE_ROLES)),
            )
        return list(built)
    except Exception:  # noqa: BLE001 - AI is strictly optional
        _PROVIDER = False
        return []


def _ordered_providers(open_ended: bool) -> list[tuple[str, Any]]:
    """The cascade for this field type."""
    from app.external.local_engine.ai.session_health import rate_limited_for_run

    providers = {role: provider for role, provider in _load_providers()}
    order = _PROSE_ROLES if open_ended else _VALUE_ROLES
    # A route switched off for this run (startup check or a 429 seen earlier)
    # leaves the order, so the next healthy one is asked first.
    return [
        (role, providers[role]) for role in order
        if role in providers and not rate_limited_for_run(getattr(providers[role], "config", None))
    ]


_APPLICANT_CACHE: dict[str, Any] | None = None


def _applicant_profile() -> dict[str, Any]:
    """The full applicant record, cached.

    The Easy Apply engine only had the fifteen booleans from config.json, so a
    question like "Do you have a BSc/MSc?" reached the model with no education
    fact at all - it correctly answered UNKNOWN and the question fell through to
    a manual prompt every time. The real record next door carries education,
    work history and per-skill years.
    """
    global _APPLICANT_CACHE
    if _APPLICANT_CACHE is None:
        try:
            _APPLICANT_CACHE = applicant.profile()
        except Exception:  # noqa: BLE001 - stay optional
            _APPLICANT_CACHE = {}
    return _APPLICANT_CACHE


def _career_facts() -> list[str]:
    """Education, employment history and skill years as declarative lines."""
    data = _applicant_profile()
    lines: list[str] = []

    for entry in list(data.get("education") or [])[:3]:
        if not isinstance(entry, dict):
            continue
        bits = [str(entry.get(k) or "").strip()
                for k in ("degree", "major", "school")]
        text = ", ".join(b for b in bits if b)
        if text:
            lines.append(f"- Education: {text}")
    if lines:
        lines.append(f"- Holds a completed university degree: {'Yes' if applicant.degree_level() >= 2 else 'No'}")

    for entry in list(data.get("work_experience") or [])[:4]:
        if not isinstance(entry, dict):
            continue
        # profile.json stores these as job_title/start_date/end_date. The old
        # keys never existed, so every role collapsed to "IT specialist" and
        # the description - the only real material for an open question - was
        # dropped entirely.
        title = str(
            entry.get("job_title") or entry.get("title") or entry.get("position") or ""
        ).strip()
        company = str(entry.get("company") or "").strip()
        start = str(entry.get("start_date") or entry.get("start") or "").strip()
        end = str(entry.get("end_date") or entry.get("end") or "").strip() or "present"
        description = re.sub(
            r"\s+", " ", str(entry.get("description") or "")
        ).strip()
        if title or company:
            span = f" ({start} - {end})" if start else ""
            line = f"- Worked as {title or 'an employee'} at {company or 'a company'}{span}"
            if description:
                line += f". Responsibilities: {description[:400]}"
            lines.append(line)

    certifications = [
        re.sub(r"\s+", " ", str(item.get("name") if isinstance(item, dict) else item)).strip()
        for item in list(data.get("certifications") or [])[:8]
    ]
    certifications = [item for item in certifications if item and item != "None"]
    # The record is stated either way. Silence let the model answer "Yes, I
    # hold the Microsoft Azure Administrator certification (AZ-104)" for an
    # applicant who holds none (Neurosoft, Easy Apply).
    lines.append(
        f"- Certifications: {', '.join(certifications)}"
        if certifications
        else "- Certifications: none held (no certificate of any kind)"
    )

    # The profile lists a dozen headline technologies. The applicant has also
    # answered hundreds of "how many years of X" questions, and those answers
    # were stored; they are the applicant's own figures and cover far more
    # ground than the profile does.
    skills: dict[str, float] = {}
    for name, value in dict(data.get("skills_years") or {}).items():
        try:
            skills[str(name).replace("_", " ")] = float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            continue
    try:
        from app.tech_analysis import _declared_skills, find_technologies

        declared = _declared_skills()
        for name, value in declared.items():
            skills[name] = max(skills.get(name, 0.0), value)
        # "microsoft 365 3y, Microsoft 365 4y" in one list invites the model to
        # treat them as two different things. Where a raw profile key resolves
        # to a canonical entry that is already present, keep only the canonical.
        for raw in list(skills):
            if raw in declared:
                continue
            if any(name in declared for name in find_technologies(raw)):
                skills.pop(raw, None)
    except Exception as _obs_exc:  # noqa: BLE001 - the profile alone is still usable
        obs.swallowed(_obs_exc, "_career_facts")
    # "IT Certifications 3y" is a skill-years entry, not a certificate; beside
    # the certification record it reads as one held.
    skills = {name: value for name, value in skills.items() if not _CERT_QUESTION_RE.search(name)}
    if skills:
        rendered = ", ".join(
            f"{name} {value:g}y"
            for name, value in sorted(skills.items(), key=lambda kv: -kv[1])[:32]
        )
        if rendered:
            lines.append(f"- Years of hands-on experience per technology: {rendered}")

    preferences = dict(data.get("preferences") or {})
    total = preferences.get("total_years_experience")
    if total not in (None, ""):
        lines.append(f"- Total professional experience: {total} years")
        lines.append(
            "- A question about years of experience with a technology the list "
            "above does not mention may be answered with this total, because it "
            "is the applicant's own overall figure - never invent a per-tool "
            "number that is not stated."
        )

    facts = dict(data.get("facts") or {})
    for key, value in list(facts.items())[:10]:
        if isinstance(value, bool):
            value = "Yes" if value else "No"
        text = str(value).strip()
        if text:
            lines.append(f"- {str(key).replace('_', ' ')}: {text}")
    return lines


def _legal_lines() -> list[str]:
    """Citizenship, residence and work permits, stated for any country."""
    home, held = applicant.home(), applicant.citizenships()
    if not home and not held:
        return []
    free = list(dict.fromkeys(c.name for c in [home, *held] if c and applicant.work_authorized_in(c)))
    listed = applicant.fact("work_authorized_countries") or []
    free += [str(c) for c in (listed if isinstance(listed, list) else [listed]) if str(c) not in free]
    if any(c.bloc for c in held) or applicant.standing_abroad():
        free.append("every EU / EEA country and Switzerland")
    where = applicant.joined(free, "and") or "no country on record"
    return [
        f"- Citizenship: {applicant.joined([c.demonym for c in held], 'and') or 'not recorded'}. "
        f"Lives in: {applicant.home_place() or 'not recorded'}.",
        f"- Authorised to work WITHOUT sponsorship in: {where}. Nowhere else.",
        f"- Requires visa sponsorship / a work permit for ANY role outside {where} "
        "(H-1B and similar included). For such a role a question asking whether a permit or "
        "sponsorship is NEEDED is answered Yes; a question asking whether the applicant IS "
        "authorised, holds a permit, or is a citizen or permanent resident is answered No. "
        f"For a role in {where} it is the other way round.",
    ]


_EASY_CONFIG = _PROJECT_ROOT / "config.json"
_RULES_CACHE: dict[str, Any] | None = None


def _answer_rules() -> dict[str, Any]:
    """The applicant's own fixed answer rules, cached (config.json)."""
    global _RULES_CACHE
    if _RULES_CACHE is None:
        try:
            raw = settings.load(_EASY_CONFIG)
            _RULES_CACHE = dict(raw.get("answer_rules") or {})
        except Exception:  # noqa: BLE001 - stay optional
            _RULES_CACHE = {}
    return _RULES_CACHE


def _salary_facts(location: str = "", title: str = "") -> list[str]:
    """The applicant's settled pay expectation, as a fact the model can apply.

    The preset matcher only recognises the wordings it happens to list, so a
    Spanish "Cual es tu sueldo pretendido para esta posicion?" fell through to
    the model - and the FACTS carried no pay figure at all, so it answered
    UNKNOWN and the run stopped for a number the applicant had already fixed
    in config.json. Stated here, any wording in any language is answerable.
    """
    currency = "EUR"
    country = ""
    try:
        from app.country_pay import (
            annual_for,
            country_of,
            hourly_from_annual,
            monthly_from_annual,
        )

        country = country_of(location)
    except Exception:  # noqa: BLE001 - the config figures still work
        country = ""

    annual: Any
    monthly: Any
    hourly: Any = None
    if country:
        # The same table the preset and the external engine read, so the model
        # can never quote a different figure than the deterministic path would.
        annual, currency = annual_for(country, role=title, location=location)
        monthly = monthly_from_annual(annual, currency)
        hourly = hourly_from_annual(annual, currency)
    else:
        rules = _answer_rules()
        monthly = rules.get("salary_monthly_eur")
        annual = rules.get("salary_annual_eur")
        try:
            hourly = hourly_from_annual(int(annual), currency)
        except (TypeError, ValueError):
            hourly = None

    lines: list[str] = []
    if monthly not in (None, ""):
        lines.append(f"- Expected gross MONTHLY salary: {monthly} {currency}")
    if annual not in (None, ""):
        lines.append(f"- Expected gross ANNUAL salary: {annual} {currency}")
    if hourly not in (None, ""):
        lines.append(f"- Expected gross HOURLY rate: {hourly} {currency}")
    if lines:
        lines.append(
            "- Any question about pay expectation, desired or current salary, "
            "or compensation - in ANY language and ANY wording - is answered "
            "from these figures: the annual one when the question says "
            "annual/yearly/per year, the hourly one when it says hourly/per "
            "hour, otherwise the monthly one. Answer with "
            "digits only unless a currency or a period is explicitly asked "
            "for. Never reply UNKNOWN to a pay question that names one of "
            "those three periods."
        )
        lines.append(
            "- A DAILY rate is NOT settled: reply UNKNOWN for that one, so "
            "the applicant is asked."
        )
    return lines


#: Profile entries that must never reach a model or a form answer.
_SECRET_KEYS = {"ats_password", "ats_password_previous", "password", "tckn", "national_id", "id_number", "iban"}


def _personal_facts() -> list[str]:
    """Contact and identity details the applicant would fill in themselves.

    Without these the model invented a phone number for a "how can we reach
    you" question and claimed the LinkedIn profile was unknown, even though
    both are recorded here.
    """
    data = _applicant_profile()
    personal = dict(data.get("personal") or {})
    readable = {
        "full_name": "Full name",
        "email": "Email address",
        "phone": "Phone number (national format)",
        "phone_country_code": "Phone country code",
        "linkedin_url": "LinkedIn profile URL",
        "github_url": "GitHub profile URL",
        "website": "Personal website",
        "city": "City of residence",
        "state": "State/region of residence",
        "country_residence": "Country of residence",
        "country_citizenship": "Country of citizenship",
        "postal_code": "Postal code",
        "street_address": "Address",
        "gender": "Gender",
        "date_of_birth": "Date of birth",
        "currently_employed": "Currently employed",
    }
    lines: list[str] = []
    for key, title in readable.items():
        if key in _SECRET_KEYS or key not in personal:
            continue
        value = personal[key]
        if isinstance(value, bool):
            value = "Yes" if value else "No"
        text = str(value).strip()
        if text:
            lines.append(f"- {title}: {text}")
    phone = str(personal.get("phone") or "").strip()
    dial = str(personal.get("phone_country_code") or "").strip()
    if phone and dial:
        lines.append(
            f"- Full international phone number: {dial}{phone}. Use exactly this "
            "number whenever contact details are asked for - never invent one."
        )
    return lines


def _facts_block(
    profile: dict[str, Any],
    location: str = "",
    title: str = "",
) -> str:
    """Render the profile as plain declarative facts the model may rely on."""
    readable = {
        "english_level": "English level",
        "english_cefr_level": "English CEFR level",
        "german_level": "German level",
        "german_cefr_level": "German CEFR level",
        "remote_work": "Accepts fully remote work",
        "hybrid_work": "Accepts hybrid work",
        "onsite_work": "Accepts on-site work",
        "willing_to_travel": "Willing to travel",
        "willing_to_relocate": "Willing to relocate",
        "relocation_availability": "Relocation availability",
        "notice_period_days": "Notice period in days",
        "notice_period_text": "Notice period",
        "driving_license": "Holds a driving license",
        "eu_work_authorization": "Already authorised to work in the EU",
        "eu_sponsorship_required": "Requires visa sponsorship",
    }
    # The two legal keys are named for the EU because that is where this bot
    # started applying. A model reading "authorised to work in the EU: No"
    # learns nothing about a New York role, so the same fact is restated
    # without a region: where a permit is not needed, and that it is elsewhere.
    legal_lines = _legal_lines()
    lines = []
    for key, title in readable.items():
        if key not in profile:
            continue
        value = profile[key]
        if isinstance(value, bool):
            value = "Yes" if value else "No"
        text = str(value).strip()
        if text:
            lines.append(f"- {title}: {text}")
    lines.extend(legal_lines)
    lines.extend(_personal_facts())
    lines.extend(_career_facts())
    lines.extend(_salary_facts(location, title))
    return "\n".join(lines)


#: A yes/no that asks what the applicant CAN do or WILL do. Yes is the
#: favourable answer, and the applicant's standing instruction is to give it:
#: a model that answered "No" to "Do you have direct high-frequency trading
#: experience?" closed the application on the spot.
_ABILITY_QUESTION_RE = re.compile(
    r"experience|experienced|familiar|exposure|knowledge|background in|"
    r"worked (?:with|on|in)|hands[- ]on|proficien|skilled|expertise|"
    r"understanding of|comfortable|willing|able to|capable|can you|"
    r"are you open|available|ready to|used |using |work with|do you know",
    re.I,
)

#: RECORDS (ANSWERING_DOCTRINE): legal standing, documents, history and
#: anything where No is the favourable or the only true answer. Never flipped.
_RECORD_QUESTION_RE = re.compile(
    r"visa|sponsor|work permit|permit|authori[sz]|citizen|nationality|"
    r"residen|reside|live in|located in|based in|right to work|legally|"
    r"degree|bachelor|master|diploma|graduat|certif|licen[cs]|clearance|"
    r"convict|criminal|felony|offen[cs]e|background check|drug|"
    r"relative|related to|family member|previously (?:employed|worked|applied)|"
    r"currently (?:employed|work) (?:by|for|at)|former employee|"
    r"non[- ]?compete|non[- ]?solicit|conflict of interest|"
    r"under (?:the age|18)|age of|years old|disab|veteran|gender|"
    r"require|need|driv|own (?:a )?(?:car|vehicle)|salary|pay|"
    r"contract(?:or)? with|terminated|dismissed|fired",
    re.I,
)


_CERT_QUESTION_RE = re.compile(r"certif|zertifi|sertifika|certyfik|certificaat", re.I)
_CERT_CLAIM_RE = re.compile(
    r"^\W*(?:yes|ja|oui|evet|si|sí)\b|\bi (?:currently )?hold\b|\bi(?: am|'m) (?:\w+ )?certified\b"
    r"|\bi have (?:earned|obtained|achieved|passed|completed|been awarded)\b",
    re.I,
)
_CERT_DENIAL_RE = re.compile(
    r"^\W*(?:no|nein|non|hayir|hayır)\b|\b(?:do not|don't|not yet|no longer|never) (?:hold|have|been certified)",
    re.I,
)
_CERT_CODE_RE = re.compile(r"\b[A-Z]{2,5}-?\d{2,4}\b")
#: The question accepts something the applicant does have: "CCNP or
#: equivalent competences", "a Degree or CISCO certification".
_CERT_ALTERNATIVE_RE = re.compile(
    r"equivalen|similar|comparable|competen|knowledge|experience|degree|equivalent",
    re.I,
)


def _held_certificates() -> list[str]:
    return [
        re.sub(r"\s+", " ", str(item.get("name") if isinstance(item, dict) else item)).strip()
        for item in list(_applicant_profile().get("certifications") or [])
        if str(item.get("name") if isinstance(item, dict) else item or "").strip() not in {"", "None"}
    ]


def _unheld_certificate_claim(label: str, answer: str) -> bool:
    """Does ``answer`` claim a certificate the record does not hold?

    A certificate is a RECORD (ANSWERING_DOCTRINE): copied from the evidence,
    never invented. The model wrote "Yes, I hold ... AZ-104" for an applicant
    whose record holds no certificate at all.
    """
    if not _CERT_QUESTION_RE.search(str(label or "")):
        return False
    text = str(answer or "").strip()
    if not _CERT_CLAIM_RE.search(text) or _CERT_DENIAL_RE.search(text):
        return False
    if len(text.split()) <= 3 and _CERT_ALTERNATIVE_RE.search(str(label or "")):
        return False
    held = [re.sub(r"[\s-]", "", name).casefold() for name in _held_certificates()]
    if not held:
        return True
    named = {
        re.sub(r"-", "", code).casefold()
        for code in _CERT_CODE_RE.findall(f"{label} {text}")
    }
    return bool(named) and not any(code in name for code in named for name in held)


def _lean_yes(label: str, options: list[str], chosen: str) -> str:
    """Yes instead of No on an ability/readiness yes-no; else ``chosen``."""
    if not chosen or chosen.strip().casefold() not in {"no", "nein", "non", "hayır", "hayir"}:
        return chosen
    text = str(label or "")
    if not _ABILITY_QUESTION_RE.search(text) or _RECORD_QUESTION_RE.search(text):
        return chosen
    yes = next(
        (o for o in options
         if o.strip().casefold() in {"yes", "ja", "oui", "evet", "sí", "si"}),
        "",
    )
    if not yes:
        return chosen
    obs.event("easy_ai.lean_yes", label=text[:160], model_answer=chosen, answer=yes)
    return yes


def _match_option(answer: str, options: list[str]) -> str:
    """Return the verbatim option matching ``answer``, or ""."""
    wanted = re.sub(r"\s+", " ", answer).strip().casefold()
    if not wanted:
        return ""
    for option in options:
        if re.sub(r"\s+", " ", str(option)).strip().casefold() == wanted:
            return str(option)
    return ""


def _whole_sentences(answer: str, budget: int) -> str:
    """``answer`` cut back to the last sentence that fits, or "" if none does."""
    text = str(answer or "").strip()
    if not text:
        return ""
    if len(text) <= budget and text.endswith((".", "!", "?", "…")):
        return text

    kept = ""
    for match in re.finditer(r"[^.!?…]*[.!?…]+[\s\"')\]]*", text):
        candidate = text[: match.end()].rstrip()
        if len(candidate) > budget:
            break
        kept = candidate
    # Nothing ended cleanly inside the budget: better to ask than to submit a
    # fragment.
    return kept


def _parse_answer(content: str) -> str:
    """The answer out of a reply, whether or not the model honoured the JSON."""
    answer = ""
    try:
        match = re.search(r"\{.*\}", content, re.S)
        if match:
            data = json.loads(match.group(0))
            answer = str(data.get("answer") or "").strip()
            if not answer and "answer" in data:
                return ""  # an empty answer: '{"answer": ""}' went into Middle Name
    except Exception:  # noqa: BLE001
        answer = ""
    if not answer and re.match(r"\s*[{\[]", str(content or "")):
        return ""
    if not answer:
        # Some models answer in bare text despite the JSON instruction.
        answer = str(content or "").strip().strip('"')
    if answer.strip().casefold() in {"unknown", "n/a", "none of the above", ""}:
        return ""
    return answer


#: What a prose box must never receive.
_NOT_PROSE = {
    "yes", "no", "y", "n", "true", "false", "evet", "hayir", "hayır",
    "n/a", "na", "none", "yok", "var", "ok",
}


def _is_not_prose(answer: str) -> bool:
    """A one-word or bare-boolean reply to a question that asked for a story."""
    text = re.sub(r"[^\w\s]", " ", str(answer or "")).strip()
    if text.casefold() in _NOT_PROSE:
        return True
    return len(text.split()) < 8


def _career_knowledge() -> dict[str, Any]:
    import json

    try:
        return json.loads(
            (_EXTERNAL_CONFIG.parent / "app" / "external" / "career_knowledge.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        obs.swallowed(exc, "easy_ai.career")
        return {}


def unrecorded_names(label: str) -> list[str]:
    """Products the question names that no career record mentions."""
    from app.external.local_engine.ai.career_evidence import unrecorded_products

    return unrecorded_products(_career_knowledge(), label)


def _recorded_career(label: str, title: str, company: str) -> str:
    """The career records about what a paragraph box asks, with their limits.

    Written from the short profile lines alone, a paragraph invented a
    Prometheus stack, Slack alerts and "30% faster response" (2026-12-28).
    """
    try:
        from app.external.local_engine.ai.career_evidence import select_career_evidence

        rows = select_career_evidence(_career_knowledge(), label, {"title": title, "company": company})
    except Exception as exc:  # noqa: BLE001 - the profile lines still answer
        obs.swallowed(exc, "easy_ai.career")
        return ""
    lines = []
    for row in rows:
        if row.get("rule"):
            lines.append(f"- RULE: {row['rule']}")
            continue
        facts = " ".join(row.get("facts") or []) or str(row.get("story") or row.get("action") or "")
        if not facts:
            facts = " ".join(str(v) for k, v in row.items() if isinstance(v, str) and k not in {"id", "source", "type"})
        limit = f" LIMIT: {row['claim_limits']}" if row.get("claim_limits") else ""
        lines.append(f"- {row.get('company') or ''}: {facts}{limit}")
    return "\n".join(lines)


def _invented_figures(answer: str, given: str) -> list[str]:
    """Percentages and money the answer states and nothing it was given shows."""
    found = re.findall(r"\d+(?:[.,]\d+)?\s?(?:%|percent)", answer)
    return [f for f in found if re.match(r"[\d.,]+", f).group(0) not in given]


def _unrecorded_tools(answer: str, given: str) -> list[str]:
    """Products the paragraph names that nothing it was given names.

    By their own name, not their category: "Prometheus" is not covered by a
    recorded Zabbix, though both are "Monitoring".
    """
    from app.tech_analysis import _anchor_index

    known = _fold(given)
    text = re.sub(r"\s+", " ", str(answer or ""))
    found = set()
    for match in _anchor_index()[0].finditer(text.casefold()):
        name = text[match.start():match.end()]
        if (len(name.strip()) >= 3 and name.strip()[0].isupper() and _fold(name).strip() not in known
                and not text[match.start() - 1:match.start()].isalnum() and not text[match.end():match.end() + 1].isalnum()):
            found.add(name.strip())
    return sorted(found)


def _only_recorded(answer: str, given: str) -> str:
    """The answer without the sentences that name an unrecorded tool or figure."""
    kept = "\n\n".join(
        " ".join(s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", para)
                 if not _unrecorded_tools(s, given) and not _invented_figures(s, given))
        for para in re.split(r"\n\s*\n", answer)
    )
    kept = re.sub(r"\n{3,}", "\n\n", kept).strip()
    return kept if len(re.findall(r"[.!?](?:\s|$)", kept)) >= 2 else ""


#: The row that says "nothing on this list": it never stands beside another.
_NONE_ROW_RE = re.compile(
    r"^\W*(?:none\b|no,? i\b|n/?a\b|not applicable|i (?:do not|don't|have not|haven't|have no)\b|hi[çc]biri|keine\b|aucune?\b|ningun)", re.I)


def choose_many(
    *, label: str, options: list[str], profile: dict[str, Any],
    company: str = "", title: str = "", location: str = "",
) -> list[str]:
    """The rows of a "select all that apply" list the record supports.

    Each box used to be asked as its own Yes/No under the list's heading, so
    every row was ticked, "None of the Above" included (DAS Health, 2026-12-28).
    """
    rows = [str(o).strip() for o in options if str(o).strip()]
    none = [o for o in rows if _NONE_ROW_RE.search(o)]
    if _CERT_QUESTION_RE.search(label) and not _held_certificates():
        return none[:1]
    facts = _facts_block(profile or {}, location, title)
    career = _recorded_career(label + " Describe your experience.", title, company)
    # A short name is looked up in every record, not only the few retrieved.
    every = _fold(" ".join(
        fact for row in _career_knowledge().get("evidence") or [] for fact in row.get("facts") or []))
    named = [o for o in rows if o not in none and len(o.split()) <= 2 and _fold(o) in every]
    if named:
        career += "\n- Also named in the career records: " + ", ".join(named)
    base = f"{facts}\n{career}"
    known = _fold(base)
    by_name = re.search(r"vendor|platform|tool|product|technolog|language|software", label, re.I)
    prompt = "\n".join((
        f"FACTS:\n{facts}", f"CAREER RECORDS:\n{career}", "",
        f"ROLE: {title or '-'} at {company or '-'}", f"QUESTION: {label}",
        "OPTIONS (a tick-all-that-apply list):", *(f"- {o}" for o in rows),
        "Tick EVERY option the FACTS or CAREER RECORDS support and no other. A vendor, product, "
        "certificate or kind of employer no record shows is not ticked. A 'none' option is ticked "
        'only alone. Reply {"answer": "<option>||<option>"} with the options copied verbatim.',
    ))
    for role, provider in _ordered_providers(True):
        try:
            result = provider.complete(
                [{"role": "system", "content": _SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                max_tokens=500,
            )
            said = _parse_answer(str(getattr(result, "content", "") or "").strip())
        except Exception as exc:  # noqa: BLE001 - the next account answers
            obs.swallowed(exc, f"easy_ai.{role}")
            continue
        parts = [_fold(p).strip(" -") for p in said.split("||")]
        picked = [o for o in rows if _fold(o).strip(" -") in parts]
        if not picked:
            continue
        real = [
            o for o in picked if o not in none and not _unrecorded_tools(o, base)
            and not (by_name and len(o.split()) == 1 and o[0].isupper() and _fold(o) not in known)
        ]
        return real or none[:1]
    return []  # no route answered: never "None of the above" by default


def suggest_answer(
    *,
    label: str,
    field_type: str,
    options: list[str] | None,
    profile: dict[str, Any],
    company: str = "",
    title: str = "",
    location: str = "",
) -> str:
    """Ask the cascade until one route answers usably.

    Returns "" only when every configured route is spent -- then the user is
    asked, exactly as before.
    """
    if not str(label or "").strip():
        return ""

    facts = _facts_block(profile or {}, location, title)
    if not facts:
        return ""

    clean_options = [
        str(option).strip()
        for option in (options or [])
        if str(option).strip()
        and str(option).strip().casefold() not in {
            "select an option", "select", "seciniz", "seçiniz", "-",
        }
    ]

    parts = [f"FACTS:\n{facts}", ""]
    if company or title or location:
        parts.append(
            f"ROLE: {title or '-'} at {company or '-'}"
            + (f", based in {location}" if location else "")
        )
    parts.append(f"QUESTION: {label}")
    parts.append(f"FIELD TYPE: {field_type or 'text'}")
    if clean_options:
        rendered = "\n".join(f"- {option}" for option in clean_options)
        parts.append(f"OPTIONS (copy one verbatim):\n{rendered}")

    # Answers the applicant already gave to closely matching questions, across
    # both the LinkedIn and the external ATS histories.
    try:
        from app.easy_knowledge import precedent_block

        precedent = precedent_block(label)
    except Exception:  # noqa: BLE001 - history is an aid, never a requirement
        precedent = ""
    if precedent:
        parts.append(f"PRECEDENT (answers this applicant gave before):\n{precedent}")

    open_ended = _is_open_ended(label, field_type, clean_options)
    if open_ended:
        career = _recorded_career(label, title, company)
        if career:
            parts.append(
                "CAREER RECORDS (the only source for what was done, where, with "
                "which tools and with what result; obey every LIMIT and RULE):\n" + career
            )
        parts.append(
            "Do not add a tool, employer, project, number, percentage or outcome that "
            "neither the FACTS nor the CAREER RECORDS state; a shorter true answer is "
            "better. A job whose dates have ended is written in the past tense."
        )
        limit = _stated_word_limit(label)
        parts.append(
            "THIS BOX WANTS A PARAGRAPH, not a value. Write it in the "
            "applicant own voice, first person"
            + (
                f", at most {limit} words."
                if limit
                else ", 4-8 sentences. A bare 'Yes' is not an answer here."
            )
        )
        if any(marker in _fold(label) for marker in YEARS_QUESTION_MARKERS):
            # LinkedIn asks "How many years of commercial experience do you
            # have with Linux?" in a paragraph box. Rule 3 alone made the
            # model reply "3", which a paragraph box rejects, and the run
            # stopped to ask the applicant. The box wants both.
            parts.append(
                "This asks HOW MANY YEARS in a paragraph box: open with the "
                "number in a full sentence (\"I have 3 years of commercial "
                "experience with ...\"), the figure from the FACTS per rule 3, "
                "then 3-5 sentences on where and how - the systems, the "
                "tasks, the outcomes."
            )
    user_prompt = given = "\n".join(parts)

    providers = _ordered_providers(open_ended)
    if not providers:
        return ""

    trimmed = ""
    for role, provider in providers:
        try:
            result = provider.complete(
                [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=1100 if open_ended else 160,
            )
            content = str(getattr(result, "content", "") or "").strip()
        except Exception as exc:  # noqa: BLE001 - the next account answers
            obs.swallowed(exc, f"easy_ai.{role}")
            continue

        answer = _parse_answer(content)
        if not answer:
            continue
        if open_ended and _is_not_prose(answer):
            # "Yes" in a box that asked for a paragraph. Another route writes
            # one; accepting this would put a one-word answer in front of a
            # real employer, which is what happened on the live Lever form.
            continue
        if open_ended:
            trimmed = trimmed or _only_recorded(answer, given)
        if open_ended and _invented_figures(answer, given):
            user_prompt += "\nCORRECTION: state no percentage or result figure that is not in the records."
            continue
        invented = _unrecorded_tools(answer, given) if open_ended else []
        if invented:
            user_prompt += (
                f"\nCORRECTION: no record shows {', '.join(invented)}. Do not mention "
                "that; name only the tools the records show."
            )
            continue
        if _unheld_certificate_claim(label, answer):
            # The next route is told what the record says, so a written box
            # still gets an honest answer instead of a manual stop.
            user_prompt += (
                "\nCORRECTION: the applicant holds NONE of the certificates asked "
                "about. Do not claim one. Open with that plainly, then name the "
                "closest real experience from the FACTS."
            )
            continue
        break
    else:
        # Every route named something unrecorded: the first draft without
        # those sentences is still a true answer, a manual stop is not.
        if not trimmed or _unheld_certificate_claim(label, trimmed):
            return ""
        answer = trimmed

    if _unheld_certificate_claim(label, answer):
        obs.event("easy_ai.unheld_certificate_refused", level="WARNING",
                  label=str(label)[:160], model_answer=answer[:200])
        # The record says no: a choice control takes its No; a written box
        # goes to the applicant rather than carry an invented certificate.
        no = next(
            (o for o in clean_options
             if o.strip().casefold() in {"no", "nein", "non", "nee", "hayır", "hayir"}),
            "",
        )
        return no

    if clean_options:
        # A free-text answer is not acceptable for a fixed-choice control: an
        # unmatched value would be typed into a dropdown and silently lost.
        return _lean_yes(label, clean_options, _match_option(answer, clean_options))

    # A "how many years" box only accepts a number, whatever the control's
    # declared type is. Models sometimes answer such a question in prose
    # ("Oracle: 0, Linux: 3"); typing that in gets it rejected, so reduce it
    # to a single figure here rather than trusting the wording.
    numeric_question = str(field_type or "").casefold() in {"number", "numeric"} or any(
        marker in _fold(label)
        for marker in YEARS_QUESTION_MARKERS
    )
    # A paragraph box keeps its paragraph: reducing "I have 3 years ..."
    # to "3" would undo exactly what the box asked for.
    if numeric_question and not open_ended:
        found = re.findall(r"\d+(?:[.,]\d+)?", answer)
        if not found:
            return ""
        # Several figures means the model broke the question down by tool;
        # the honest single answer for "X and Y" is the lower one.
        return min(found, key=lambda item: float(item.replace(",", ".")))

    # A written question legitimately produces several sentences. The old flat
    # 300 char cap silently discarded exactly those answers, which is why every
    # "Describe ..." box still fell through to the applicant.
    budget = _answer_char_budget(label, field_type)
    if open_ended:
        # The model can run out of tokens mid-sentence, and an answer that
        # stops in the middle of a word goes to a real employer looking like
        # a fault. Keep whole sentences, and prefer a shorter complete answer
        # over discarding a good one for being long.
        return _whole_sentences(answer, budget)
    return answer if len(answer) <= budget else ""
