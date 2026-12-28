"""Match offered options against applicant facts and policy scales."""
from __future__ import annotations

from app import applicant as person

import re
from typing import Any, Iterable
from app.country_pay import COUNTRY_ALIASES as _EUROPE_COUNTRY_ALIASES
from app.country_pay import region_code_country as _region_code_country
from app.country_pay import hourly_from_annual as _hourly_from_annual
from app.country_pay import monthly_from_annual as _monthly_from_annual
from .semantic_base import (
    _NO_WORDS,
    _contains_any,
    _text,
    find_option,
    normalize_text,
)
from ..country_names import is_home_country
from ..utils import is_hyphen_compound_head


_NEGATION_RX = re.compile(
    r"(^|\b)(not|no|non|never|without|none|n/?a)(\b|$)|^un[a-z]"
)


def _is_negative_phrase(normalized: str) -> bool:
    """True when a normalized label denies rather than affirms."""
    # A bare "Nee" / "Nein" / "Hayir" is the negative row of a yes/no list.
    # Without this the polarity guard below refused every non-English No, and
    # the work-authorisation question on a Dutch form reached a model instead.
    if normalized in _NO_WORDS:
        return True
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
            # Word-start containment: "voluntary" is not in "involuntary".
            if len(n) >= 4 and len(opt_n) >= 4 and (
                re.search(r"(?<![^\W\d_])" + re.escape(n), opt_n)
                or re.search(r"(?<![^\W\d_])" + re.escape(opt_n), n)
            ):
                if not compatible(n, opt_n):
                    continue
                return original
    return None


_LANGUAGE_LEVEL_RUNGS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("native", (
        "Native", "Native speaker", "Mother tongue", "Bilingual",
        "Native or bilingual", "Native or bilingual proficiency", "C2",
        "Muttersprache", "Muttersprachler", "Muttersprachlich", "Anadil",
        "Nativo", "Bilingüe", "Lengua materna", "Langue maternelle",
        "Bilingue", "Madrelingua", "Moedertaal",
        # Nordic (Talentsoft sv-SE: Flytande / Medel / Nybörjare / Tvåspråkig)
        "Modersmål", "Tvåspråkig", "Morsmål", "Modersmål", "Tosproget", "Tospråklig", "Äidinkieli",
    )),
    # German CV scale, placed conservatively: "Sehr gute Kenntnisse" only
    # from C1, "Gute Kenntnisse" from B2 -- a B1 speaker is written down as
    # Grundkenntnisse rather than up as "gut".
    ("professional", (
        "Able to conduct business", "Professional fluency", "Full professional proficiency",
        "Professional working proficiency", "Fluent", "Fluent / C1",
        "Business fluent", "Verhandlungssicher", "Fließend",
        "Sehr gute Kenntnisse", "C1", "Professional", "Proficient",
        "Profesional", "Professionnel", "Professionale", "Profissional",
        "Fluido", "Fluente", "Courant", "Vloeiend", "Akıcı",
        "Advanced", "Advance", "Avanzado", "Avancé", "Avanzato",
        "Avançado", "Gevorderd",
        # "Verhandlungssicher" in English and Hungarian (Randstad traffit):
        # the business rung, above "Conversational level".
        "Negotiation level", "Negotiation", "Tárgyalási szint", "Tárgyalóképes",
        # Descriptive scales (IQVIA): "Ability to conduct business in the language."
        "Ability to conduct business in the language", "conduct business",
        "Flytande", "Flydende", "Flytende", "Sujuva",
    )),
    ("advanced", (
        "Advanced", "Advance", "Upper intermediate", "B2", "Very good",
        "Gute Kenntnisse", "Fortgeschritten", "Gut", "Ileri", "İleri",
        "Avanzado", "Avancé", "Avanzato", "Avançado", "Gevorderd",
    )),
    ("intermediate", (
        "Intermediate", "B1", "Conversational", "Good", "Mittelstufe",
        "Mittlere Kenntnisse", "Erweiterte Grundkenntnisse", "Mittel", "Orta",
        "Intermedio", "Intermédiaire", "Intermediário", "Conversacional",
        "Gemiddeld", "Medel", "Mellan", "Middel", "Tyydyttävä", "Medium", "Medio", "Moyen",
    )),
    ("basic", (
        "Basic", "Basic Knowledge", "Basic knowledge", "Elementary",
        "Beginner", "A1", "A2", "Grundkenntnisse", "Basiskenntnisse",
        "Anfänger", "Erste Kenntnisse", "Baslangic", "Başlangıç",
        "Básico", "Principiante", "Débutant", "Notions", "Base", "Basis",
        "Temel", "Nybörjare", "Grundläggande", "Begynder", "Nybegynner", "Alkeet",
    )),
    ("none", ("None", "No knowledge", "Keine Kenntnisse", "Keine", "Yok")),
)

#: Every long word the scale above is written in, for reading a misspelt row.
_RUNG_SPELLINGS: tuple[str, ...] = tuple(sorted({
    token
    for _, words in _LANGUAGE_LEVEL_RUNGS
    for word in words
    for token in re.findall(r"[a-z]+", normalize_text(word))
    if len(token) >= 7
}))


def _as_scale_spells_it(option: str) -> str:
    """The row with each misspelt scale word written the way the scale writes it.

    Orbital's form offers None / Conversational / "Proffesional" / Native or
    Bilingual. "Proffesional" matched no rung word, so the walk below went down
    one rung and a C1 applicant told an employer their English is conversational.
    A typo or a spelling of another language ("Profesional") is not a different
    level: a long word one or two letters away from a scale word, with the same
    first three letters, is that word.
    """
    import difflib

    text = normalize_text(option)

    def spelled(match: re.Match[str]) -> str:
        token = match.group(0)
        if token in _RUNG_SPELLINGS:
            return token
        near = difflib.get_close_matches(token, _RUNG_SPELLINGS, n=1, cutoff=0.85)
        return near[0] if near and near[0][:3] == token[:3] else token

    fixed = re.sub(r"[a-z]{7,}", spelled, text)
    return fixed if fixed != text else option


_LANGUAGE_LEVEL_ALIASES: dict[str, str] = {
    "native": "native", "bilingual": "native", "mother tongue": "native",
    "c2": "native", "anadil": "native",
    "professional": "professional", "fluent": "professional",
    "proficient": "professional",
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


#: Language names as a question writes them -> the profile's key prefix.
#: German names its languages differently ("Englischkenntnisse" does not
#: contain "english"), so "deutsch" used to look up a `deutsch_level` fact
#: that no profile has, and an English question in German found nothing.
_LANGUAGE_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("english", "english"), ("englisch", "english"), ("anglais", "english"),
    ("ingles", "english"), ("inglese", "english"), ("engels", "english"),
    ("german", "german"), ("deutsch", "german"), ("allemand", "german"),
    ("aleman", "german"), ("tedesco", "german"), ("duits", "german"),
    ("french", "french"), ("franzosisch", "french"), ("francais", "french"),
    ("dutch", "dutch"), ("niederlandisch", "dutch"), ("nederlands", "dutch"),
    ("spanish", "spanish"), ("spanisch", "spanish"), ("espanol", "spanish"),
    ("italian", "italian"), ("italienisch", "italian"), ("italiano", "italian"),
    ("portuguese", "portuguese"), ("portugiesisch", "portuguese"), ("portugues", "portuguese"),
    ("polish", "polish"), ("polnisch", "polish"), ("polski", "polish"),
    ("turkish", "turkish"), ("turkisch", "turkish"), ("turkce", "turkish"),
    ("russian", "russian"), ("russisch", "russian"),
)
_LANGUAGE_KEY_NAMES: tuple[str, ...] = (
    "ukrainian", "czech", "slovak", "slovenian", "croatian", "serbian",
    "bulgarian", "romanian", "hungarian", "greek", "swedish", "norwegian",
    "danish", "finnish", "estonian", "latvian", "lithuanian", "arabic",
    "albanian", "macedonian", "maltese", "irish", "icelandic", "catalan",
    "flemish", "luxembourgish", "letzebuergesch", "luxemburgisch", "hebrew", "hindi", "urdu", "persian", "farsi",
    "japanese", "korean", "chinese", "mandarin", "cantonese", "vietnamese", "thai", "indonesian", "malay",
    "georgian", "armenian", "azerbaijani", "belarusian", "bosnian", "basque", "galician", "welsh",
)


_RUNG_WORDS: frozenset[str] = frozenset(
    normalize_text(word) for _, words in _LANGUAGE_LEVEL_RUNGS for word in words
)


# One pattern, not one per word and row: this ran 325,000 searches on a single
# Greenhouse form and pushed every other regex out of Python's cache.
_RUNG_RX = re.compile(
    r"\b[abc][12]\b|(?<![a-z])(?:"
    + "|".join(re.escape(word) for word in sorted(_RUNG_WORDS, key=len, reverse=True) if len(word) >= 4)
    + r")(?![a-z])"
)


def options_form_level_scale(options) -> bool:
    """Are these rows a proficiency scale (CEFR grades / level words)?

    The rows say what the question is when its words do not: between.tech's
    "¿Cuál es tu nivel de inglés?" over C1 o superior / B2 / B1 was UNKNOWN,
    and the model ticked two rungs of one scale.
    """
    rows = [normalize_text(str(o)) for o in (options or []) if str(o or "").strip()]
    if len(rows) < 2:
        return False
    def rung(row: str) -> bool:
        return row in _RUNG_WORDS or bool(_RUNG_RX.search(row))
    return sum(1 for row in rows if rung(row)) >= max(2, int(len(rows) * 0.6 + 0.999))


def language_key(question: str) -> str | None:
    """The profile key of the language a question names, or None."""
    q = normalize_text(question)
    for name, key in _LANGUAGE_KEY_ALIASES:
        if name in q:
            return key
    return next((name for name in _LANGUAGE_KEY_NAMES if name in q), None)


def language_keys(question: str) -> list[str]:
    """Every language a question names, in the order it names them.

    "Verfügst du über verhandlungssichere Deutsch- und Englischkenntnisse?"
    names two, and the claim is about both: `language_key` found English
    first (C1) and answered Ja for an applicant whose German is A2.
    """
    q = normalize_text(question)
    found: list[tuple[int, str]] = []
    for name, key in (*_LANGUAGE_KEY_ALIASES, *((n, n) for n in _LANGUAGE_KEY_NAMES)):
        at = q.find(name)
        if at >= 0 and all(key != seen for _, seen in found):
            found.append((at, key))
    return [key for _, key in sorted(found)]


#: CEFR order, and the level words a question uses to name its minimum.
_CEFR_RANK: dict[str, int] = {"a1": 1, "a2": 2, "b1": 3, "b2": 4, "c1": 5, "c2": 6}
_RUNG_RANK: dict[str, int] = {
    "none": 0, "basic": 2, "intermediate": 3, "advanced": 4, "professional": 5, "native": 6,
}
_NAMED_MINIMUM: tuple[tuple[str, int], ...] = (
    (r"muttersprach|native|mother tongue|bilingual", 6),
    (r"verhandlungssicher|flie(?:ss|ß)end|fluent|business|professional|proficient"
     r"|sehr gute?[rn]? |excellent|courant|fluido|fluente|vloeiend", 5),
    (r"\bgute?[rn]? (?:\w+ )?(?:deutsch|englisch|\w*kenntnis)|\bgood\b|fortgeschritten|advanced"
     r"|upper intermediate", 4),
    (r"intermediate|mittelstufe|conversational", 3),
    (r"grundkenntnis|basic|elementary|beginner", 2),
)


def required_language_rank(question: str) -> int | None:
    """The minimum a language question asks for, on the CEFR scale (1-6)."""
    q = normalize_text(question)
    grade = re.search(r"\b([abc][12])\b", q)
    if grade:
        return _CEFR_RANK[grade.group(1)]
    for pattern, rank in _NAMED_MINIMUM:
        if re.search(pattern, q):
            return rank
    return None


def held_language_rank(level: str, cefr: str) -> int | None:
    """The applicant's documented level on the same 1-6 scale, or None."""
    grade = _CEFR_RANK.get(normalize_text(cefr))
    if grade:
        return grade
    rung = _LANGUAGE_LEVEL_ALIASES.get(normalize_text(level))
    return _RUNG_RANK.get(rung) if rung else None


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
    # LOW / MEDIUM / HIGH ARE THIRDS OF THE SCALE (basic, independent,
    # proficient user), with or without "Native" above them. Only "Medium" was
    # known as a word, so C1 English and A2 German both got it (Invesco).
    thirds = {"low": 0, "medium": 1, "moderate": 1, "high": 2}
    worded = {thirds[normalize_text(o)]: o for o in options if normalize_text(o) in thirds}
    if len(worded) == 3 and rung != "none" and not (rung == "native" and any(
            re.search(r"\b(?:native|mother tongue|bilingual)\b", normalize_text(o)) for o in options)):
        return worded[{"basic": 0, "intermediate": 1, "advanced": 1}.get(rung, 2)]
    # A BARE NUMBER SCALE IS PLACED BY HEIGHT, NEVER UP. "How fluent are you in
    # English? 1-5", "English Level 0-10", "0-3" all got "1" for a C1 speaker
    # (Shine, SDG, Clinisys, 2026-11).
    height = {"a1": 0.17, "a2": 0.33, "b1": 0.5, "b2": 0.67, "c1": 0.83, "c2": 1.0}.get(normalize_text(cefr))
    if height is None and rung == "native":
        height = 1.0
    digits = [str(o).strip() for o in options]
    if height is not None and len(digits) >= 3 and all(re.fullmatch(r"\d{1,2}", d) for d in digits):
        low, high = min(map(int, digits)), max(map(int, digits))
        wanted = int(low + height * (high - low))
        return next((o for o in options if int(str(o).strip()) == wanted), None)
    # "NOT FLUENT" IS NOT A FLUENT ROW. P&G offered "Able to conduct business but
    # without total fluency" and C1 took "Not fluent, will require assistance".
    if (height or 0) >= 0.67:
        options = [o for o in options if not re.search(
            r"\b(?:not fluent|no ability|no knowledge|require\w* assistance|cannot)\b", normalize_text(o))]
    # The documented grade itself, when the form offers it: an A2 record
    # answered "A1" because the basic rung lists A1 before A2.
    # The grade is read ANYWHERE in the row: softgarden writes
    # "Grundkentnisse (A1/A2)" -- typo included -- so a start-of-row match
    # missed it and the scale walk fell all the way to "Keine Kenntnisse".
    grade = normalize_text(cefr)
    # A MOTHER TONGUE IS NATIVE, not its CEFR gloss: Wert Group offered
    # "Native" and "C2 · Proficient"; Turkish (Native, C2) got C2 (2026-10-28).
    if _LANGUAGE_LEVEL_ALIASES.get(normalize_text(level)) == "native":
        native = next((o for o in options if re.search(
            r"\b(native|mother tongue|muttersprach\w*|madrelingua|nativo|lengua materna|langue maternelle|moedertaal|anadil)\b",
            normalize_text(o))), None)
        if native:
            return native
    if re.fullmatch(r"[abc][12]", grade):
        for option in options:
            if re.search(rf"(?<![a-z0-9]){grade}(?![0-9])", normalize_text(option)):
                return option
    # This rung first, then downwards. Understating is honest; overstating is
    # not, so nothing above `start` is ever considered -- and "none" is a
    # claim too: a documented level never answers "no knowledge".
    readable: dict[str, str] = {}
    native_rx = re.compile(
        r"\b(native|bilingual|mother tongue|muttersprach\w*|madrelingua|nativo|bilingue|"
        r"lengua materna|langue maternelle|moedertaal|anadil|modersmal|tvasprakig|morsmal)\b"
    )
    for option in options:
        # A ROW THAT ALSO SAYS "NATIVE" CLAIMS NATIVE. "Fluent / Native
        # Speaker" and "Fluent/bilingual" were taken for a C1 speaker (J&J,
        # Huawei) because their first word is on their rung.
        if rung != "native" and native_rx.search(normalize_text(option)):
            continue
        readable.setdefault(_as_scale_spells_it(option), option)
    # ON ONE RUNG, THE SMALLER CLAIM. Solvay offers "3.0--Professional
    # proficiency" and "4.0--Fluent proficiency"; both read as C1 and the
    # fluent one won. Business/professional working use is what C1 documents.
    if rung == "professional":
        working = [k for k in readable if re.search(
            r"\b(professional|proficient|business|working|verhandlungssicher|negotiation)\b", normalize_text(k))]
        if working:
            readable = {k: v for k, v in readable.items() if k in working or not re.search(
                r"\b(fluent|fliessend|flie\w*end|flytande|flydende|flytende|courant|fluido|fluente|vloeiend)\b",
                normalize_text(k))}
    for name, words in _LANGUAGE_LEVEL_RUNGS[start:]:
        if name == "none" and rung != "none":
            break
        choice = _match_any(list(readable), words)
        if choice:
            return readable[choice]
    return None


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
    from .legal_claim import answer_asserts_standing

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
        )) or answer_asserts_standing(option)
        # Millennium: "I currently hold valid employment permission ..." scored
        # as "sponsorship needed now" on the word "currently" (2026-10-28).
        if authorized:
            immediate = False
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
        if is_hyphen_compound_head(option):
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
        "I agree", "Agree", "I consent", "Consent", "I give consent", "Accept", "Allow", "Opt in",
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


_DECLINES_TO_ANSWER_RX = re.compile(
    r"^(?:i )?(?:(?:choose|prefer|elect|opt|would prefer|would rather|rather) not(?: to)?"
    r"|decline to|(?:do not|don t|don't) (?:wish|want|care) to)"
    r" (?:respond|answer|say|state|disclose|self[- ]?identify|identify|specify|provide|share|reply)\b"
)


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
    # The sentence's shape, not only the phrases below: "I choose not to
    # respond" was read as a second "not", so "I am not a veteran" was no
    # longer the only denying row and the job stopped (2026-12-25).
    shaped = [o for o in options or [] if _DECLINES_TO_ANSWER_RX.match(normalize_text(str(o)))]
    if len(shaped) == 1:
        return shaped[0]
    return _match_any(options, (
        "Prefer not to say", "Prefer not to answer", "I prefer not to answer",
        "Decline to self-identify", "Decline to answer", "Choose not to disclose",
        "Do not wish to disclose", "Rather not say", "Not disclosed",
        "I don't wish to answer", "I do not wish to answer",
        "I don't want to answer", "I do not want to answer",
        "I do not wish to self-identify", "I don't wish to self-identify",
        "I choose not to self-identify", "Choose not to self-identify",
        "I do not wish to provide this information",
        "I decline to self-identify", "Decline to state",
        "Prefer not to disclose", "I prefer not to disclose",
        "I don't wish to disclose", "I do not wish to disclose",
        "Wolę nie odpowiadać", "Ich möchte keine Angabe machen",
        "Keine Angabe", "Liever niet zeggen", "Je préfère ne pas répondre",
    ))


def not_applicable_option(options: list[str]) -> str | None:
    """The list's own "not applicable / outside" row, or None.

    The row must CONTAIN one of the phrases: a fuzzy match turned "Outside
    Australia" into "Australia" on Allegro's 100-country list and the
    applicant's region went out as Australia (2026-11-06).
    """
    row = _not_applicable_fuzzy(options)
    if row is None:
        return None
    shown = normalize_text(str(row))
    if any(normalize_text(p) and normalize_text(p) in shown for p in _NOT_APPLICABLE_PHRASES)             or re.match(r"\s*no (?:state|province|region|county)\b", str(row), re.I):
        return row
    return None


_NOT_APPLICABLE_PHRASES = (
    "Not applicable", "N/A", "Doesn't apply", "Does not apply",
    "Not relevant", "None", "No aplica", "Nicht zutreffend",
    "Niet van toepassing", "Non applicable", "Nie dotyczy",
    "No state specified", "No state", "No province specified", "No province",
    "No region specified", "Not specified", "Outside US", "Outside the US",
    "Other - Overseas", "Overseas", "Outside Australia", "International",
)


def _not_applicable_fuzzy(options: list[str]) -> str | None:
    return _match_any(options, (
        "Not applicable", "N/A", "Doesn't apply", "Does not apply",
        "Not relevant", "None", "No aplica", "Nicht zutreffend",
        "Niet van toepassing", "Non applicable", "Nie dotyczy",
        # SuccessFactors (Vista): Province / State for Türkiye lists only
        # "No state specified"; Istanbul was not there and a required field
        # stopped the application mid-form.
        "No state specified", "No state", "No province specified", "No province",
        "No region specified", "Not specified", "Outside US", "Outside the US",
        # Peoplebank (Australia): "Other - Overseas" after the eight states.
        "Other - Overseas", "Overseas", "Outside Australia", "International",
    )) or next(
        (o for o in options if re.match(r"\s*no (?:state|province|region|county)\b", str(o), re.I)),
        None,
    )


def _country_text_value(value: str) -> str:
    """The spelling to TYPE into a free-text country box.

    A text box has no option list to match against, so the only thing that
    matters is that the reader and any ASCII-only validator accept what is
    written. "Türkiye" is the country's own name and stays the value used for
    matching options; "Turkey" is what an English-language form asks for, and
    it is what goes into a plain input.
    """
    raw = str(value or "").strip()
    named = person.country(raw)
    return named.english if named and is_home_country(raw) else raw


def _country_aliases(value: str, *, demonyms: bool = False) -> list[str]:
    raw = str(value or "").strip()
    norm = normalize_text(raw)
    aliases = [raw] if raw else []
    named = person.country(raw)
    if named and not is_home_country(raw):
        # A citizenship other than the country lived in has its own spellings.
        aliases.extend(named.spellings)
        if demonyms:
            aliases.extend(x for x in (named.demonym, *named.demonyms) if x)
    if is_home_country(raw):
        # One list, shared with the phone/country probes: a Dutch form offers
        # "Turkije" and a Swedish one "Turkiet", and neither used to match.
        aliases.extend(person.home().spellings)
        if demonyms:
            # A nationality list is written as adjectives: German "Türkisch",
            # "türkische Staatsangehörigkeit", English "Turkish".
            aliases.extend(x.title() for x in (person.home().demonym, *person.home().demonyms) if x)
    return [x for x in aliases if x]



# The count an answer OPENS with: "I have over 2 years ...", "2+ years of ...".
# A later "(about 1 yr at NORTHWIND)" is a part of the whole and is not touched.
_HEADLINE_YEARS_RX = re.compile(
    r"^(\W*(?:i\s+(?:have|bring)\s+)?(?:over|around|about|approximately|nearly|"
    r"almost|roughly|more\s+than|close\s+to|~|≈)?\s*)(\d+(?:[.,]\d+)?)"
    r"(?=\s*\+?\s*(?:years?|yrs?)\b)",
    re.I,
)


def floor_reported_years(answer: str) -> str:
    """Apply the V101 experience floor to a written answer's opening count.

    The policy floors its own number, but a question that also asks for detail
    goes to the model, and Long View's got "I have over 2 years of relevant
    experience ..." from a profile whose operator asked for three.
    """
    text = str(answer or "")
    bare = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*\+?\s*", text)
    match = bare or _HEADLINE_YEARS_RX.match(text)
    if not match:
        return text
    group = 1 if bare else 2
    try:
        figure = float(match.group(group).replace(",", "."))
    except ValueError:
        return text
    if figure >= person.minimum_reported_years():
        return text
    floor = f"{person.minimum_reported_years():g}"
    return text[:match.start(group)] + floor + text[match.end(group):]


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
    # A permit question naming the sites is not a site picker: Qonto's "Do
    # you need a visa sponsorship to work in one of our locations?" was owed
    # every row and blocked Submit (2026-11-14).
    if _contains_any(q, ("visa", "sponsor", "sponsorship", "work permit", "permit", "authoriz", "authoris", "right to work")):
        return False
    return _contains_any(q, (
        "locations", "preferred location", "expected location", "location preference", "preferred office",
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
        # Bending Spoons: "In which country do you plan to be based?" / "Where
        # do you plan to work most of the time?" list only the job's countries
        # (Italy, UK, Spain, Poland); a model answered "Turkey" and the
        # write failed on four jobs (2026-11-04..06).
        "plan to be based", "planning to be based",
        # "What location would you prefer to be based at?" went to a model,
        # which took a city the job is not in (2026-12-26).
        "prefer to be based", "like to be based", "location would you prefer", "location do you prefer",
        "where will you be based", "where would you be based", "country will you work from",
    ))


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


_looks_like_salutation_options = looks_like_salutation_options


def _home_markers() -> tuple[str, ...]:
    """The applicant's country, its cities and their own city, normalised."""
    home = person.home()
    if not home:
        return ()
    names = {*home.names, home.name, home.english, person.city(), *_EUROPE_COUNTRY_ALIASES.get(home.key, ())}
    return tuple(sorted({normalize_text(n) for n in names} - {""}, key=len, reverse=True))


def _job_needs_no_permit(job: dict[str, Any] | None, question: str = "") -> bool:
    """The applicant may work where this role is: home, own citizenship or a
    recorded right (an EU citizen anywhere in the EU)."""
    if _job_is_home(job) or _role_scope_covers_home(job, question):
        return True
    return person.work_authorized_in(person.job_country(dict(job or {}))) is True


def _job_is_home(job: dict[str, Any] | None) -> bool:
    job = dict(job or {})
    location = _text(job.get("location"))
    home_markers = _home_markers()
    foreign_markers = tuple(name for name in (
        "germany", "deutschland", "netherlands", "nederland", "ireland", "dublin",
        "belgium", "austria", "france", "spain", "italy", "poland", "portugal",
        "united states", "usa", "united kingdom", "uk", "sweden", "norway",
        "denmark", "finland", "switzerland", "czech", "croatia", "zagreb",
    ) if name not in home_markers)
    if location:
        if home_markers and _contains_any(location, home_markers):
            return True
        # An explicit foreign location beats incidental mentions of Türkiye in
        # the description/company boilerplate.
        if _contains_any(location, foreign_markers):
            return False
    if not location:
        # ONLY THE ROLE'S OWN PLACE. With no location, a bare "Istanbul" in
        # the text read as a Türkiye role -- and the page text can be the form
        # holding the applicant's own address (Maersk/Workday: "Do you have the
        # Right to work in the country where the job is located?" -> Yes for
        # Denmark). The text must place the ROLE there.
        description = _text(str(job.get("description") or "")[:1200])
        places = "|".join(re.escape(x) for x in home_markers)
        return bool(places) and bool(re.search(
            r"\b(?:based|located|position|office|role|job|work(?:ing)?|location)\s+(?:is\s+)?(?:in|at)\s+"
            r"(?:" + places + r")\b",
            description,
        ))
    return False


#: "...the country in which you will be based", "your planned work location".
_OWN_BASE_RX = re.compile(
    r"\b(?:in|at|from) your (?:current|present) (?:location|country)\b|\bcountry (?:in|from) which you (?:will|plan|intend|would)\b|\bplanned work location\b"
    r"|\bwhere you (?:will be based|will be working|plan to work|intend to work|currently (?:live|reside))\b"
    r"|\bcountry (?:where |in which )?you (?:currently )?(?:live|reside)\b")


def _role_scope_covers_home(job: dict[str, Any] | None, question: str = "") -> bool:
    """True when the role is open to someone where they already live.

    Sponsorship questions are legal declarations, so this stays narrow.

    "EMEA" is Europe, Middle East & Africa. A posting scoped to EMEA (or a form that literally asks
    "Which country in EMEA are you currently located in?") is hiring people
    where they already are, so an applicant resident in the region needs no
    sponsorship and answering "Yes" only triggers an automatic rejection.

    A bare "Europe"/"EU" scope is deliberately NOT accepted here: the EU work
    authorisation the applicant does not have is exactly what would be
    sponsored, so that case must keep the profile's own answer.
    """
    if _job_is_home(job):
        return True
    job = dict(job or {})
    # HIRED ANYWHERE MEANS HIRED AT HOME. Supabase ("Remote, Global") asked "legally
    # authorized in the country in which you will be based?" and got No (2026-12-28).
    # A bare "Remote" is home only when the question itself says "where you will work".
    place = _text(job.get("location"))
    anywhere = re.search(r"\b(?:global|worldwide|anywhere|international)\b", place) or (
        re.fullmatch(r"\W*(?:fully |100 )?remote(?: job| only)?\W*", place) and _OWN_BASE_RX.search(_text(question)))
    if anywhere:
        from app.country_pay import resolve_country

        if not resolve_country(str(job.get("location") or "")):
            return True
    probes = [
        _text(job.get("location")),
        _text(question),
    ]
    emea_markers = ("emea", "europe middle east and africa", "europe middle east africa")
    if not person.lives_in_emea() or not any(_contains_any(probe, emea_markers) for probe in probes if probe):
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
    # The advert's body and title are not its scope: "we serve EMEA" on a
    # Cluj-Napoca role (Vertiv) said no sponsorship is needed, LSEG (Paris) said
    # the applicant may work there (2026-11-03). Any named foreign country decides.
    try:
        from app.country_pay import resolve_country

        named = resolve_country(str(job.get("location") or ""))
        if named and named != person.home().key:
            return False
    except Exception:  # noqa: BLE001
        pass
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


_SENSITIVE_FACT_TOPICS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    # Canada's employment-equity groups. "Visible minority" / "racialized"
    # is a Yes/No of its own and says "race" in its definition, so it comes
    # before the race row; "racialized" also contains "racial".
    (("visible minorit", "racialized", "racialised", "member of a racial",
      "minorite visible", "personne racisee"),
     ("visible_minority",)),
    # "Are you Hispanic/Latino?" is answered by the ethnicity record ("Not
    # Hispanic or Latino"), not by the race name.
    (("hispanic", "latino", "latina"), ("ethnicity", "race")),
    (("race", "racial", "ethnicity", "ethnic", "population group"),
     ("race", "ethnicity")),
    (("indigenous", "aboriginal", "first nation", "metis", "inuit",
      "autochtone", "premieres nations"),
     ("indigenous",)),
    (("veteran",), ("veteran_status",)),
    # User, 2026-11-17: "I'm single." edara's required "Marital Status"
    # stopped the job as an unrecorded sensitive fact.
    (("marital", "civil status", "familienstand", "etat civil", "medeni hal", "medeni durum",
      "estado civil", "stato civile", "burgerlijke staat", "stan cywilny", "rodinny stav"),
     ("marital_status",)),
    # German forms ask "Schwerbehinderung/Gleichstellung" (Hamburg Wasser):
    # the recorded "No" answers it, not a human.
    # Perth Airport: "Are there any medical conditions, health issues or
    # disabilities that may affect your ability to ... perform the inherent
    # requirements of this role?" -- the recorded "No" answers it.
    (("disability", "disabled", "handicap", "schwerbehinderung", "behinderung",
      "medical condition", "medical conditions", "health issue", "health issues", "health condition",
      "gleichstellung", "schwerbehindert", "beperking", "discapacidad", "disabilita",
      "engellilik", "engelli"), ("disability_status",)),
    (("criminal", "conviction", "convicted", "felony", "misdemeanor",
      "misdemeanour", "adli sicil"), ("criminal_record",)),
    (("politically exposed", "government official"),
     ("politically_exposed", "government_official")),
    (("related to or in a relationship with anyone who works",
      "family member close friend", "relative who works"),
     ("related_to_employee",)),
    (("pronoun", "pronom"), ("pronouns",)),
    # These come BEFORE gender on purpose: "transgender" and "gender
    # identity" both contain the word "gender", so the gender row used to
    # claim them and offer "Male" -- which no Yes/No transgender question can
    # take, and the field fell through to a decline.
    # A 2SLGBTQIA+ MEMBERSHIP question lists orientations and "Transgender"
    # as examples; read by those rows first it fell to a decline (BCI).
    (("lgbt", "2slgbt", "two spirit", "two-spirit"), ("lgbtq",)),
    (("sexual orientation", "orientation sexuelle", "orientacion sexual",
      "sexuelle orientierung", "seksuele gerichtheid", "cinsel yonelim"),
     ("sexual_orientation",)),
    # "Is your gender identity the same as the sex you were assigned at
    # birth?" is Yes/No; the gender-identity row would offer "Male".
    (("cisgender", "same as the sex", "same as your sex", "match the sex",
      "matches the sex", "match your sex", "matches your sex",
      "same as the gender you were assigned", "same as the gender assigned"),
     ("cisgender",)),
    (("transgender", "trans gender"), ("transgender",)),
    (("identify as a woman", "identify as woman", "are you a woman",
      "identify as female", "self identify as a woman", "vous identifiez comme femme",
      "vous identifiez comme une femme"),
     ("identifies_as_woman",)),
    (("gender identity", "identify your gender", "gender you identify",
      "identite de genre"),
     ("gender_identity", "gender")),
    (("gender", "sex", "genre"), ("gender", "sex")),
)


DEMOGRAPHIC_SYNONYMS: tuple[tuple[str, ...], ...] = (
    ("Heterosexual", "Straight", "Heterosexual/Straight", "Straight/Heterosexual",
     "Heterosexual (straight)", "Straight (heterosexual)",
     "Heterosexual or straight"),
    ("Male", "Man", "M", "Homme", "Masculin", "Hombre", "Masculino"),
    ("Female", "Woman", "F", "Femme", "Féminin", "Mujer", "Femenino"),
    # Canada's lists say "04 - Caucasian (e.g., British, German ...)" (BCI).
    ("White", "Caucasian", "White/Caucasian", "Caucasian/White", "White or Caucasian", "European"),
    # Marital status (record: Single).
    ("Single", "Never married", "Unmarried", "Not married", "Bekar", "Bekâr", "Ledig", "Célibataire",
     "Celibataire", "Soltero", "Soltera", "Solteiro", "Celibe", "Nubile", "Ongehuwd", "Alleenstaand",
     "Kawaler", "Panna", "Svobodný", "Single (never married)"),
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
    # THE QUESTION SAYS WHAT IT ASKS; THE OPTIONS ONLY WHEN IT SAYS NOTHING.
    # A UKG form puts the whole disability statement in a heading and labels
    # the control "Please choose one of the options below:" -- the label
    # carries no topic and the rows carry all of it. But a Canadian gender
    # identity list offers "Transgender" as one row: read together, the
    # transgender record ("No") answered the question and picked "Non-binary".
    question_text = normalize_text(str(question or ""))
    asked = [
        (needles, keys) for needles, keys in _SENSITIVE_FACT_TOPICS
        if question_text and _contains_any(question_text, needles)
    ]
    if not asked:
        q = normalize_text(" ".join([str(question or ""), *[str(x) for x in (options or [])]]))
        asked = [
            (needles, keys) for needles, keys in _SENSITIVE_FACT_TOPICS
            if q and _contains_any(q, needles)
        ]
    for _needles, keys in asked:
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
    "licenciatura": 2, "lisans": 2, "eng": 2, "llb": 2, "bs": 2,
    "grado": 2,
    # Canada/US level lists: "Undergraduate/Bachelor's Degree" (Oak Valley).
    "undergraduate": 2,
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


#: "Bachelor's Degree (±16 years)" (EY): years of schooling decorate a level.
_SCHOOL_YEARS_RX = re.compile(r"\(\s*(?:[±~+-]|over|under|about|approx\.?|\d)[^()]*\byears?\b[^()]*\)", re.I)


def _degree_tokens(text: str) -> list[str]:
    text = _SCHOOL_YEARS_RX.sub(" ", str(text or ""))
    """The abbreviation tokens inside one option, e.g. "BSc, MSc" -> bsc, msc."""
    normalized = normalize_text(text).replace(".", " ")
    return [token for token in re.split(r"[^a-z0-9]+", normalized) if token]


_DEGREE_SUBJECT_WORDS = frozenset({
    "of", "in", "and", "science", "sciences", "arts", "art", "engineering", "technology",
    "applied", "business", "administration", "fine", "education", "laws", "law",
    "commerce", "computer", "information", "nursing", "music", "architecture", "public",
})

#: Words that make a degree row a DIFFERENT field's degree when the record
#: does not hold them.
_DEGREE_DISCIPLINE_WORDS = frozenset({
    "civil", "mechanical", "electrical", "electronic", "electronics", "chemical", "chemistry",
    "industrial", "aerospace", "biomedical", "environmental", "petroleum", "mining", "marine",
    "business", "administration", "commerce", "accounting", "finance", "economics", "arts",
    "fine", "law", "laws", "nursing", "medicine", "pharmacy", "music", "architecture",
    "education", "psychology", "biology", "physics", "mathematics", "agriculture",
    "systems", "manufacturing", "materials", "nuclear", "structural", "geological",
})


def _option_degree_level(option: str) -> int | None:
    """The highest level an option CLAIMS, or None if it names no degree.

    An option is only usable when every token is a degree we recognise:
    "GBA (TU)" means nothing to this table, and guessing at it would put an
    unearned credential on a real application.
    """
    # THE EXAMPLE NAMES THE LEVEL. Sanofi lists "1st level degree (e.g.
    # Bachelor)" and "2nd level degree (e.g. Master)"; neither was readable,
    # and a B.Sc. holder had no degree row at all.
    example = re.search(r"\((?:e\.?\s*g\.?|z\.?\s*b\.?|ex\.?|i\.?\s*e\.?)[,:]?\s*([^)]+)\)", str(option or ""), re.I)
    if example:
        named = _option_degree_level(example.group(1))
        if named is not None:
            return named
    tokens = _degree_tokens(option)
    if not tokens:
        return None
    # "B.Sc." splits into b + sc; the abbreviation is the letters together.
    joined = _DEGREE_TOKEN_LEVELS.get("".join(tokens))
    if joined is not None and len(tokens) > 1 and all(len(t) <= 3 for t in tokens):
        return joined
    # Oracle's degree list names levels in words: "University Degree" is the
    # completed first degree, "Master's Degree" the master's.
    phrase = " ".join(tokens)
    if phrase in {"university degree", "undergraduate degree", "first degree"}:
        return 2
    # Below any degree: named so a US level list ("High School Diploma",
    # "GED") still reads as the degree list it is.
    if phrase in {"high school diploma", "high school", "ged", "secondary school"}:
        return 0
    levels = []
    strange: list[str] = []
    for token in tokens:
        level = _DEGREE_TOKEN_LEVELS.get(token)
        if level is None and len(token) > 5 and token.endswith("s"):
            level = _DEGREE_TOKEN_LEVELS.get(token[:-1])  # "Bachelors", "Masters"
        if level is None:
            # Ignore pure qualifiers that decorate a real token: "(FH)",
            # "(TU)", "hons". Anything else makes the option unreadable.
            if token in {"fh", "tu", "hons", "honours", "univ", "at", "de", "degree", "s", "ex", "eg", "or", "and", "e", "g",
                         # "Bachelor's Degree or Equivalent Education"
                         "equivalent", "education", "level", "4", "year", "completed", "obtained"}:
                continue
            # "Bachelor of Science": the field decorates the level. Unread,
            # Google's whole list was unreadable but "Associate Degree", and
            # a B.Sc. holder was entered as an associate (2026-10-18).
            if token in _DEGREE_SUBJECT_WORDS:
                continue
            strange.append(token)
            continue
        levels.append(level)
    if strange:
        # A national name beside a level said in full: "Bachelor Degree/ HEP1/
        # IUFM" (H-FARM). Only a spelled-out level survives an unknown word,
        # and never one the words take back.
        said = {w for w in ("bachelor", "bachelors", "master", "masters", "doctorate", "phd") if w in tokens}
        if len(levels) != 1 or not said or any(re.fullmatch(
            r"post|pre|non|no|not|some|without|student|studying|partial|incomplete|pursuing|progress|current|currently|"
            r"candidate|equivalent|higher|above|below|less|than|years?|credits?|certificate|diploma", t) for t in strange):
            return None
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
        # "B.Sc. in Computer Engineering": the abbreviation leads the title.
        lead = re.match(r"\s*([A-Za-z.\s]{2,12}?)(?:\s+(?:in|of)\b|,|$)", str(row.get("degree") or ""))
        if lead:
            level = max(level, _option_degree_level(lead.group(1)) or 0)
        for word, word_level in _DEGREE_LEVEL_WORDS:
            if word in blob:
                level = max(level, word_level)
        held = max(held, level)
    return held


def _another_countrys_row(option: str) -> bool:
    """"Bachelor Degree (Poland)": a degree of a country that is not his."""
    for part in re.findall(r"\(([^()]+)\)", str(option or "")):
        name = normalize_text(part).strip()
        if name in _EUROPE_COUNTRY_ALIASES and not is_home_country(part):
            return True
    return False


def degree_option(
    options: Iterable[str], facts: dict[str, Any], applicant: dict[str, Any]
) -> str:
    """The offered option that matches the applicant's real degree.

    Never above it. Claiming an MSc for a B.Sc. holder is a false credential,
    which is the one thing this engine may not do -- so an option list with
    nothing at or below the held level declines instead of picking the
    smallest lie.
    """
    values = [str(item).strip() for item in (options or [])
              if str(item).strip() and not _another_countrys_row(str(item))]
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

    # Among rows of the same level, the one naming the record's own field:
    # "B.Sc." is a Bachelor of SCIENCE, not of Arts (Google lists Arts first).
    record = " ".join(
        f"{row.get('degree') or ''} {row.get('major') or ''} {row.get('field') or ''} {row.get('description') or ''}"
        for row in list(facts.get("education") or applicant.get("education") or []) if isinstance(row, dict)
    )
    blob = set(re.findall(r"[a-z]+", normalize_text(record)))
    abbrev = {"sc": "science", "eng": "engineering", "ba": "arts", "ma": "arts", "bs": "science", "ms": "science"}
    blob |= {abbrev[t] for t in list(blob) if t in abbrev}
    lead = re.match(r"\s*([A-Za-z.\s]{2,12}?)(?:\s+(?:in|of)\b|,|$)", record)
    if lead:
        letters = "".join(_degree_tokens(lead.group(1)))
        for key, word in (("sc", "science"), ("eng", "engineering")):
            if key in letters:
                blob.add(word)

    def fit(value: str) -> int:
        words = set(re.findall(r"[a-z]+", normalize_text(value))) & _DEGREE_SUBJECT_WORDS
        # A bare "B.S." names science as surely as "Bachelor of Science" does.
        words |= {"bs": {"science"}, "bsc": {"science"}, "basc": {"science"}, "beng": {"engineering"},
                  }.get("".join(_degree_tokens(value)), set())
        # A ROW NAMING ANOTHER DISCIPLINE IS ANOTHER DEGREE. Hill (Oracle):
        # "Bachelor of Civil Engineering" shared "engineering" with a Computer
        # Engineering record and won over the generic bachelor row (2026-12-21).
        said = set(re.findall(r"[a-z]+", normalize_text(value)))
        named = said & _DEGREE_DISCIPLINE_WORDS
        if said & {"computer", "computing", "information"}:
            named = named - {"systems"}  # "Computer Systems", not the field of its own
        return len((words - {"of", "in", "and"}) & blob) - 2 * len(named - blob)

    best, best_level, best_fit = "", 0, -1
    for value in values:
        level = _option_degree_level(value)
        if level is None or level > held:
            continue
        score = fit(value)
        if level > best_level or (level == best_level and score > best_fit):
            best, best_level, best_fit = value, level, score
    # NEVER BELOW THE RECORD EITHER. McKesson's "Bachelors (ex. Bachelors of
    # Arts or Science)" was unreadable, "High School" was the only row read,
    # and a B.Sc. holder was sent as a high-school graduate (2026-11-05).
    if best_level < held:
        # A LIST OF SCHOOL TYPES, NOT DEGREE LEVELS. Bombardier's "Degree Type"
        # offers Apprenticeship / College / High School / ... / University; a
        # B.Sc. was left blank (2026-11-20). A university degree is "University".
        if held >= 2:
            uni = next((v for v in values if re.fullmatch(r"(?i)\s*(?:university|universit[äa]t|universit[ée]|universidad|[üu]niversite)\s*", v)), "")
            if uni:
                return uni
        return ""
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


def _role_country_hint(job: dict[str, Any] | None, question: str = "") -> str:
    """Return a conservative role-country token for policy decisions.

    Explicit job.location wins.  The question is then used for multi-country
    legal prompts.  Description is deliberately last because global-company
    boilerplate often mentions offices unrelated to the advertised role.
    """
    job = dict(job or {})
    # The advert's own location, read by the ONE shared reader (both engines):
    # province/state code before city alias, so "London, ON" is Canada.
    from app.country_pay import country_of as _pay_country_of

    located = _pay_country_of(str(job.get("location") or ""))
    if located:
        return located
    # A BARE CITY IS NAMED AGAIN IN THE ADVERT WITH ITS COUNTRY. Jabil's queue
    # row said only "Osijek"; the Workday page body mentions the US head
    # office, so the salary was priced in USD (55000) for a Croatian role.
    # The advert's own line that repeats the city ("Osijek, Croatia") decides.
    city = re.split(r"[,(]", str(job.get("location") or ""))[0].strip()
    if len(city) >= 3:
        city_rx = re.compile(rf"(?<!\w){re.escape(city)}(?!\w)", re.I)
        for line in str(job.get("description") or "")[:8000].splitlines():
            if len(line) <= 160 and city_rx.search(line):
                near = _pay_country_of(line)
                if near:
                    return near
    # The applicant's own search ("Canada") before free text: an advert body
    # or a form page mentions HQs and the applicant's own address.
    searched = _pay_country_of(str(job.get("search_location") or ""))
    if searched:
        return searched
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

    for index, probe in enumerate(probes):
        # THE ADVERT'S OWN STATE CODE OUTRANKS ANY TEXT. "Madison, WI" names no
        # country word, so the description was read next -- and a page that
        # already shows the applicant's own address ("Istanbul ... TUR")
        # priced a Wisconsin job at 1,200,000 TRY.
        if index == 1:
            code_country = _region_code_country(str(job.get("location") or ""))
            if code_country:
                return code_country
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
    # "Moncton, NB" and "Boise, ID" name no city this alias list carries,
    # but the province/state code does. Read from the RAW text by the
    # shared reader, so ordinary words ("on", "in") stay words.
    for raw in (str(job.get("location") or ""), str(question or "")):
        code_country = _region_code_country(raw)
        if code_country:
            return code_country
    return ""


def _salary_period_amount(annual: int, currency: str, question: str) -> tuple[int, str]:
    """Read the period out of the question and divide the annual figure by it.

    The two divisions are the shared table's own, so an hourly answer here and
    an hourly answer from the Easy Apply path cannot round differently for the
    same country.
    """
    q = normalize_text(question)
    # A PERIOD PICKER'S ROWS ARE NOT THE QUESTION. helixjobs lists "pro Jahr /
    # pro Monat / pro Tag / pro Stunde" beside the amount; read as the asked
    # period, "pro Stunde" turned 44000 into 21. Text naming more than one
    # period says nothing about which one is meant: the annual default stands.
    named_periods = sum(
        any(token in q for token in group)
        for group in (
            ("hourly", "per hour", "stundenlohn", "pro stunde", "par heure", "por hora", "saatlik"),
            ("daily", "per day", "pro tag", "par jour", "al giorno", "por dia", "gunluk"),
            ("monthly", "per month", "monatlich", "pro monat", "par mois", "al mese", "por mes", "aylik"),
            ("annual", "yearly", "per year", "jahrlich", "jährlich", "pro jahr", "par an", "per anno", "yillik"),
        )
    )
    if named_periods > 1:
        # "hourly or monthly" with no year among them: the year is not on
        # offer, the month is (Xebia, 2026-11-11: 146250 PLN went out).
        annual_named = any(t in q for t in ("annual", "yearly", "per year", "jahrlich", "pro jahr", "par an", "per anno", "yillik"))
        if not annual_named and any(t in q for t in ("monthly", "per month", "monatlich", "pro monat", "par mois", "al mese", "por mes", "aylik")):
            return _monthly_from_annual(annual, currency), "monthly"
        return int(annual), "annual"
    # "Desired salary p.a." (Thinkproject) normalizes to "p a" and fell to the
    # monthly market habit: 9100 for a yearly figure.
    if re.search(r"(?i)\bp\.\s?a\.?(?![a-z])|\bper\s+annum\b|\bbrutto\s?/\s?jahr\b", str(question or "")):
        return int(annual), "annual"
    # "Desired target salary PLN/year" (Paessler) got the monthly 9800: the
    # slash form normalizes to "pln year" and named no period.
    if re.search(r"(?i)/\s?(?:yr|year|jahr|annum|rok|an|ano|vuosi|v)\b", str(question or "")):
        return int(annual), "annual"
    # WLG: "expected rate EUR/hour on a pure B2B contract" got the annual 55000.
    if re.search(r"(?i)/\s?(?:h|hr|hrs|hour|stunde|std|godz\w*|uur|heure|ora)\b", str(question or "")):
        return _hourly_from_annual(annual, currency), "hourly"
    if re.search(r"(?i)/\s?(?:mo|month|monat|mies|mois|mes|kk|kuukausi)\b", str(question or "")):
        return _monthly_from_annual(annual, currency), "monthly"
    # In the form's own language: Fielmann de-DE's "Gehaltswunsch
    # (brutto/monatlich)" received the annual 44000 while the en-US twin of
    # the same question got the monthly 3650.
    if any(token in q for token in (
        "hourly", "per hour", "an hour", "hour rate", "hourly rate",
        "stundenlohn", "pro stunde", "stundlich", "stündlich", "par heure",
        "all ora", "por hora", "saatlik", "per uur", "godzin",
    )):
        return _hourly_from_annual(annual, currency), "hourly"
    if any(token in q for token in (
        "annual", "yearly", "per year", "per annum", "gross year", "year gross",
        "jahrlich", "jährlich", "jahresgehalt", "jahresbrutto", "pro jahr",
        "annuel", "par an", "annuale", "anual", "por ano", "por año", "yillik",
        "yıllık", "jaarlijks", "per jaar", "roczn", "vuodessa", "vuosipalk", "per vuosi",
    )):
        return int(annual), "annual"
    if any(token in q for token in (
        "monthly", "per month", "month gross", "month net", "a month",
        "monatlich", "pro monat", "monatsgehalt", "monatsbrutto", "mensuel",
        "par mois", "mensile", "al mese", "mensual", "al mes", "por mes",
        "aylik", "aylık", "maandelijks", "per maand", "miesiecz", "miesięcz",
        "kuukaudessa", "kuukausi", "kuukausipalk", "per kk", "e kk",
    )):
        return _monthly_from_annual(annual, currency), "monthly"
    # NO PERIOD NAMED: THE MARKET'S OWN HABIT. Bosch Poland's "oczekiwania
    # finansowe brutto (PLN)" got the annual 117000, which a Polish recruiter
    # reads as a monthly demand ten times the market; Swedish forms the same
    # with 430000 SEK. These markets quote pay per month.
    if str(currency or "").upper() in _MONTHLY_NORM_CURRENCIES:
        return _monthly_from_annual(annual, currency), "monthly"
    # FINLAND QUOTES PAY PER MONTH but in euro, so the currency cannot say
    # it: the Finnish question itself does. Dittmar & Indrenius' "Mikä on
    # palkkatoiveesi tehtävään?" received the annual 47500 (2026-12-21).
    if re.search(r"(?i)\bpalkka|palkkatoive|palkkapyyn", str(question or "")):
        return _monthly_from_annual(annual, currency), "monthly"
    return int(annual), "annual"


_MONTHLY_NORM_CURRENCIES = frozenset({
    "PLN", "CZK", "HUF", "RON", "BGN", "RSD", "UAH", "TRY", "BAM", "MKD", "ALL",
    "MDL", "GEL", "AZN", "BYN", "AMD", "RUB", "SEK", "DKK",
    "AED",  # UAE adverts quote pay per month
})


def _salary_option_ceiling(options: list[str]) -> int:
    """The largest amount any salary row names, 0 when none names one."""
    rows = _salary_option_rows(options)
    return max((high for _low, high, _text in rows), default=0)


def _salary_range_option(options: list[str], amount: int) -> str | None:
    """Select the lowest sensible salary band containing/nearest the target."""
    rows = _salary_option_rows(options)
    if not rows:
        return None
    containing = [row for row in rows if row[0] <= amount <= row[1]]
    # THE ROW THAT ENDS AT THE FIGURE ASKS FOR LESS. 60,000 went out as
    # "$50,001 - $60,000" with "$60,001 - $70,000" below it (JBS, 2026-12-27).
    if containing and all(row[1] == amount and row[0] < amount for row in containing):
        above = [row for row in rows if amount < row[0] <= amount * 1.01]
        containing = above or containing
    elif len(containing) > 1:
        containing = [row for row in containing if row[1] > amount] or containing
    if containing:
        return sorted(containing, key=lambda row: (row[0], row[1]))[0][2]
    return min(rows, key=lambda row: (abs(row[0] - amount), row[0]))[2]


def _salary_option_rows(options: list[str]) -> list[tuple[int, int, str]]:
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
    return rows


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
