from __future__ import annotations

from app import applicant

import hashlib
import json
import re
import sys
import time
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from ... import obs

YES_WORDS = {
    "yes", "y", "true", "1", "evet", "ja", "oui", "si", "sim", "ano",
    "tak", "da", "igen", "kylla", "kull", "jestem", "affirmative",
}
NO_WORDS = {
    "no", "n", "false", "0", "hayir", "nee", "nein", "non", "nao",
    "nie", "ne", "ei", "nej", "nei", "nem", "nu", "negative",
}

LEVEL_CANONICAL: dict[str, set[str]] = {
    "none": {
        "none", "no proficiency", "not applicable", "n a", "geen", "keine",
        "aucun", "nessuno", "ninguno", "brak", "zadna", "ziadne",
    },
    "basic": {
        "basic", "beginner", "elementary", "limited working", "a1", "a2",
        "basis", "grundkenntnisse", "anfanger", "anfänger",
        "elementare kenntnisse", "debutant", "debutante", "principiante",
        "basico", "básico", "base", "grundlaggande", "grunnleggende",
        "podstawowy", "zakladni", "incepator",
    },
    "conversational": {
        "conversational", "intermediate", "working proficiency", "b1", "b2",
        "konversationssicher", "gesprachssicher", "gesprächssicher",
        "gute kenntnisse", "mittelstufe", "courant intermediaire",
        "intermediaire", "intermédiaire", "intermedio", "intermediario",
        "conversazione", "conversacional", "gemiddeld", "medelniva",
        "medelnivå", "keskitaso", "sredniozaawansowany", "stredne pokrocily",
    },
    "professional": {
        "professional", "advanced", "full professional", "business fluent", "c1",
        "professionell", "fortgeschritten", "sehr gute kenntnisse",
        "verhandlungssicher", "fliessend", "fließend", "professionnel",
        "courant", "professionale", "avanzato", "fluente", "profesional",
        "avanzado", "alto lo hablo con fluidez", "vloeiend", "professioneel",
        "flytande", "professionell niva", "flytende", "flydende", "sujuva",
        "biegly", "biegły", "zaawansowany", "pokrocily", "pokročilý",
        "avansat",
    },
    "native": {
        "native", "native or bilingual", "bilingual", "mother tongue", "c2",
        "moedertaal", "muttersprache", "langue maternelle", "madrelingua",
        "nativo bilingue", "nativo / bilingue", "nativo o bilingue",
        "modersmal", "modersmål", "morsmal", "morsmål", "aidinkieli",
        "ojczysty", "rodily mluvci", "rodny jazyk",
    },
}


SALUTATION_CANONICAL: dict[str, set[str]] = {
    "male": {
        "mr", "mr.", "mister", "herr", "monsieur", "m.", "signor", "signore",
        "senor", "señor", "dhr", "de heer", "pan", "pán",
        # Abbreviated and Turkish forms. An Italian form offers "Sig." /
        # "Sig.ra" and a Turkish one "Bay" / "Bayan"; without these the
        # salutation policy found no matching option and left the field empty.
        "sig", "sig.", "sr", "sr.", "bay", "hr", "hr.", "meneer",
    },
    "female": {
        "mrs", "mrs.", "ms", "ms.", "frau", "madame", "mme", "signora",
        "senora", "señora", "mevrouw", "mevr", "pani", "paní",
        "sig.ra", "sigra", "sra", "sra.", "bayan", "fru", "frk",
    },
    "none": {
        "prefer not to say", "no answer", "no indication", "ohne angabe",
        "keine angabe", "non precise", "non précisé", "preferisco non dirlo",
        "prefiero no decirlo", "geen antwoord",
    },
}

GENDER_CANONICAL: dict[str, set[str]] = {
    "male": {
        "male", "man", "m", "mannlich", "männlich", "herr", "homme",
        "uomo", "hombre", "masculino", "mannelijk", "karl", "mann",
        "mand", "mies", "mezczyzna", "mężczyzna", "muz", "muž",
        "barbat", "bărbat", "ferfi", "férfi",
    },
    "female": {
        "female", "woman", "f", "weiblich", "frau", "femme", "donna",
        "mujer", "femenino", "vrouw", "kvinna", "kvinne", "kvinde",
        "nainen", "kobieta", "zena", "žena", "femeie",
    },
    "none": {
        "prefer not to say", "not specified", "no information", "diverse",
        "divers", "keine angabe", "ohne angabe", "non precise",
        "non précisé", "prefiero no decirlo", "geen antwoord",
    },
}

#: A PLACES LIST SPEAKS THE FORM'S LANGUAGE. SmartRecruiters in Portuguese
#: answered "Istanbu" with exactly one row, "Istambul, Turquia"; no alias
#: named it, so the required city stayed empty. Exonyms of the applicant's
#: own cities, in the languages these forms are written in.
CITY_OPTION_CANONICAL: dict[str, set[str]] = {
    "istanbul": {
        "istanbul", "istambul", "estambul", "stambul", "stambuł", "istanboel",
        "isztambul", "istanbulas", "stambula", "istambula", "konstantinopel",
        "κωνσταντινουπολη", "стамбул", "истанбул",
    },
    "izmir": {"izmir", "esmirna", "smirne", "smyrna", "smyrne"},
    "ankara": {"ankara", "ancara"},
}


def canonical_city_option(value: str) -> str | None:
    """The city a place row starts with: "Istambul, Turquia" -> istanbul."""
    head = normalize_text(str(value or "").split(",")[0])
    if not head:
        return None
    for canonical, names in CITY_OPTION_CANONICAL.items():
        if head == canonical or head in {normalize_text(name) for name in names}:
            return canonical
    return None


def canonical_salutation(value: str) -> str | None:
    normalized = normalize_text(value)
    for canonical, aliases in SALUTATION_CANONICAL.items():
        if normalized == canonical or normalized in {normalize_text(x) for x in aliases}:
            return canonical
    return None


def canonical_gender(value: str) -> str | None:
    normalized = normalize_text(value)
    for canonical, aliases in GENDER_CANONICAL.items():
        normalized_aliases = {normalize_text(x) for x in aliases}
        if normalized == canonical or normalized in normalized_aliases:
            return canonical
    # A BILINGUAL ROW IS STILL ONE ANSWER. Jobylon (3 Sverige) lists
    # "Man/Man", "Kvinna/Woman": no row read as a gender, the profile's answer
    # was refused and the run stopped on "Kön / Gender". Every part must agree.
    parts = [part for part in re.split(r"\s*[/|]\s*", str(value or "")) if part.strip()]
    if len(parts) > 1:
        found = {canonical_gender(part) for part in parts}
        found.discard(None)
        if len(found) == 1:
            return found.pop()
    return None


#: What a picker paints onto a country row: a flag, a dial code, brackets.
_COUNTRY_ROW_DECORATION_RX = re.compile(r"[+()\[\]{}\d/|-]+")


def is_home_demonym(row: str) -> bool:
    """"Turkish" and its spellings: the applicant's row in a nationality list.

    Never a country name, so only a nationality/citizenship question may use it.
    """
    word = applicant.fold(re.sub(r"\s+", "", str(row or "")))
    return bool(word) and any(
        word == applicant.fold(name) for item in applicant.citizenships()
        for name in (*item.demonyms, *(item.language_names if item.demonym == item.language else ()))
    )


def canonical_country_option(value: str) -> str | None:
    """The applicant's own country a row spells out ("turkiye"), or None."""
    normalized = normalize_text(value)
    own = applicant.own_country_key(value) or applicant.own_country_key(normalized)
    if own:
        return own
    # The country named twice, or with its ISO code: "Türkiye (Turkey)", "Turkey (TR)", "TR - Turkey".
    twice = re.fullmatch(r"\s*([^()/|]+?)\s*(?:\(|/|\||\s[-–]\s)\s*([^()/|]+?)\s*\)?\s*", str(value or ""))
    if twice:
        keys = [applicant.own_country_key(part) or applicant.own_country_key(normalize_text(part)) for part in twice.groups()]
        home = applicant.home()
        codes = {str(getattr(home, "iso2", "") or "").upper(), str(getattr(home, "iso3", "") or "").upper()} - {""}
        if any(keys) and all(key or part.strip() in codes for key, part in zip(keys, twice.groups())):
            return next(key for key in keys if key)

    # A PICKER DECORATES ITS ROWS, AND THE ROW IS STILL THE COUNTRY.
    #
    # Insight's phone widget commits "🇹🇷 (+90) Türkiye". The engine had asked
    # for Turkey, the committed row canonicalised to nothing, verification
    # reported "exact structured state did not commit", and a control that was
    # already correct took the run to a manual checkpoint -- then the retry
    # typed the country name into the phone box beside it.
    #
    # Only decoration is removed and the remainder must equal a country name
    # exactly: a sentence that merely mentions a country ("I am not a citizen
    # of Turkey") still canonicalises to nothing.
    stripped = re.sub(
        r"\s+", " ", _COUNTRY_ROW_DECORATION_RX.sub(" ", normalized)
    ).strip()
    if not stripped or stripped == normalized:
        return None
    return applicant.own_country_key(stripped)



def normalize_text(value: str) -> str:
    return _normalize_cached(str(value or ""))


#: Transliteration table, built once instead of on every call.
_TRANSLITERATE = str.maketrans({
    "ø": "o", "Ø": "O", "ł": "l", "Ł": "L",
    "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
    "ð": "d", "Ð": "D", "þ": "th", "Þ": "TH", "ß": "ss",
    # Turkish dotless i is not decomposed by NFKD. Without this mapping
    # "Hayır" became "hay r" and even an exact No option could not match.
    "ı": "i", "İ": "I",
})


# MEMOIZED: a pure function of its text, called 191k times while filling one
# 20-field form -- every label repair, receipt and upload-slot check
# re-normalizes the same fixed marker lists on every pass (profiled live).
@lru_cache(maxsize=65536)
def _normalize_cached(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    # NFKD does not decompose several common European letters (ø, ł, æ...).
    # Transliterate them before the ASCII-oriented tokenizer.
    value = value.translate(_TRANSLITERATE)
    value = value.casefold()
    # Greek and Cyrillic survive the fold. Before this, the ASCII-only class
    # erased them completely: a Greek "Ονομα" or a Bulgarian "Име" normalised
    # to the empty string, so no rule could ever see a label from those
    # markets. Latin text is unaffected - these ranges are purely additive.
    value = re.sub(
        r"[^a-z0-9+.#/&:_ Ͱ-Ͽἀ-῿Ѐ-ӿ-]+", " ", value
    )
    return re.sub(r"\s+", " ", value).strip()


def canonical_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", normalize_text(value)).strip("_")


def stable_hash(*values: str, length: int = 20) -> str:
    raw = "\x1f".join(str(value or "") for value in values)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:length]


def options_signature(options: Iterable[str]) -> str:
    normalized = sorted({normalize_text(item) for item in options if str(item).strip()})
    return stable_hash(json.dumps(normalized, ensure_ascii=False, separators=(",", ":")))


def bool_value(value: str) -> bool | None:
    normalized = normalize_text(value)
    if normalized in YES_WORDS:
        return True
    if normalized in NO_WORDS:
        return False
    return None


def is_hyphen_compound_head(value: str) -> bool:
    """Does the text open with a hyphenated word ("Non-binary", "No-show")?

    Such a word is not a yes/no: normalization turns "Non-binary" into
    "non binary", French "non" is a No, and a gender-identity list answered
    a bare No with "Non-binary".
    """
    return bool(re.match(r"\s*[^\W\d_]+-[^\W\d_]", str(value or "")))


def leading_bool_value(value: str) -> bool | None:
    """The boolean an option OPENS with, or None.

    "No, I do not have a disability" answers a bare No. "EU citizen - no need
    to for work permit" does not: it merely contains the word, and matching it
    put a false claim of EU citizenship on a live application.
    """
    normalized = normalize_text(value)
    if not normalized or is_hyphen_compound_head(value):
        return None
    head = normalized.split(" ", 1)[0].strip(",.;:-")
    if head in YES_WORDS:
        return True
    if head in NO_WORDS:
        return False
    return None


#: Words that state a tick box's state rather than answer a yes/no question.
_CHECK_WORDS = frozenset({
    "checked", "check", "ticked", "tick", "on", "agree", "i agree", "accept",
    "i accept", "akzeptiert", "akzeptieren", "einverstanden", "zustimmen",
    "concordo", "aceito", "acepto", "j accepte", "accetto", "kabul", "onayliyorum",
})
_UNCHECK_WORDS = frozenset({"unchecked", "uncheck", "unticked", "off", "decline", "i decline"})


def checkbox_intent(answer: str) -> bool | None:
    """The state an answer wants a tick box in, or None when it does not say.

    A model answers a consent box in the form's own words: "Sim, li e concordo
    com o aviso de privacidade" opens with Sim. Read as an exact word it was
    "not yes", the box was left unticked, and the same reading then verified
    the empty box as the requested answer -- a required consent reported done.
    """
    exact = bool_value(answer)
    if exact is not None:
        return exact
    normalized = normalize_text(answer)
    if normalized in _CHECK_WORDS:
        return True
    if normalized in _UNCHECK_WORDS:
        return False
    leading = leading_bool_value(answer)
    if leading is not None:
        return leading
    return None


def canonical_level(value: str) -> str | None:
    normalized = normalize_text(value)
    for canonical, aliases in LEVEL_CANONICAL.items():
        if normalized == canonical or normalized in aliases:
            return canonical
    return None



def semantic_search_terms(value: str) -> list[str]:
    """Return short, high-value typeahead/search variants for a semantic answer.

    This is intentionally UI-agnostic: native selects, React comboboxes,
    virtualized lists and searchable dropdowns can all consume the same terms.
    The list is bounded so a hard field never turns into a long typing loop.
    """
    raw = str(value or "").strip()
    result: list[str] = []

    def add(*values: str) -> None:
        for item in values:
            text = str(item or "").strip()
            if text and text not in result:
                result.append(text)

    add(raw)

    country = canonical_country_option(raw)
    if country:
        # English first because most international ATS option datasets use it,
        # followed by local/common European spellings.
        add(*applicant.country(country).spellings[:10])

    boolean = bool_value(raw)
    if boolean is True:
        add("Yes", "Ja", "Oui", "Sí", "Si", "Sì", "Sim", "Tak", "Ano", "Evet")
    elif boolean is False:
        add("No", "Nein", "Non", "Nee", "Nej", "Nie", "Hayır", "Hayir")

    gender = canonical_gender(raw)
    if gender == "male":
        add("Male", "Männlich", "Mann", "Hombre", "Homme", "Uomo", "Man")
    elif gender == "female":
        add("Female", "Weiblich", "Frau", "Mujer", "Femme", "Donna", "Vrouw")

    salutation = canonical_salutation(raw)
    if salutation == "male":
        add("Mr", "Herr", "Monsieur", "Signor", "Señor", "Dhr", "Pan")
    elif salutation == "female":
        add("Ms", "Mrs", "Frau", "Madame", "Signora", "Señora", "Mevrouw", "Pani")

    raw_level = normalize_text(raw)
    level = canonical_level(raw)
    if raw_level == "b1":
        add("B1", "Intermediate", "Conversational", "Limited working proficiency")
    elif raw_level == "b2":
        add("B2", "Upper intermediate", "Professional working proficiency", "Intermediate")
    elif level == "professional":
        add("Professional", "Advanced", "Fluent", "C1", "Fließend", "Fliessend", "Courant", "Avanzado")
    elif level == "conversational":
        add("B1", "Conversational", "Intermediate", "Gute Kenntnisse", "Intermedio")
    elif level == "basic":
        add("Basic", "Beginner", "A2", "A1", "Grundkenntnisse")
    elif level == "native":
        add("Native", "Bilingual", "C2", "Mother tongue", "Muttersprache")

    # Numeric controls and dial-code widgets often reject '+' in their input
    # but typeahead successfully filters when only the digits are typed.
    compact = re.sub(r"\s+", "", raw)
    if re.fullmatch(r"\+?\d+(?:[.,]\d+)?", compact):
        add(compact.lstrip("+"), "+" + compact.lstrip("+"))

    return result[:12]


def semantically_equivalent(left: str, right: str) -> bool:
    """Compare two rendered answers by meaning rather than display spelling."""
    a = str(left or "").strip()
    b = str(right or "").strip()
    if not a or not b:
        return False
    if normalize_text(a) == normalize_text(b):
        return True

    a_bool, b_bool = bool_value(a), bool_value(b)
    if a_bool is not None and b_bool is not None:
        return a_bool == b_bool

    for canonicalizer in (
        canonical_level,
        canonical_salutation,
        canonical_gender,
        canonical_country_option,
        canonical_city_option,
    ):
        ca, cb = canonicalizer(a), canonicalizer(b)
        if ca is not None and cb is not None:
            return ca == cb

    # Pure numeric equivalence: +90 == 90, 3167 == 3167.0. Do not apply this
    # to arbitrary text containing numbers (dates, addresses, phone strings).
    ca = re.sub(r"\s+", "", a).replace(",", ".")
    cb = re.sub(r"\s+", "", b).replace(",", ".")
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", ca) and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cb):
        try:
            return float(ca) == float(cb)
        except ValueError as _obs_exc:
            obs.swallowed(_obs_exc, "semantically_equivalent")

    return False


def looks_like_country_option_list(options: Iterable[str]) -> bool:
    """Heuristic for repairing a dropdown mislabeled as City/Region by DOM wrappers."""
    country_words = {
        "austria", "belgium", "bulgaria", "croatia", "cyprus", "czech republic",
        "denmark", "estonia", "finland", "france", "germany", "greece", "hungary",
        "ireland", "italy", "latvia", "lithuania", "luxembourg", "malta",
        "netherlands", "norway", "poland", "portugal", "romania", "slovakia",
        "slovenia", "spain", "sweden", "switzerland", "turkey", "turkiye",
        "united kingdom", "united states", "canada", "australia", "india",
    }
    normalized = [normalize_text(x) for x in options if str(x or "").strip()]
    hits = sum(1 for item in normalized if item in country_words)
    return hits >= 5 or (len(normalized) >= 20 and hits >= 3)

def canonicalize_answer(value: str, options: list[str] | None = None) -> str:
    value = str(value or "").strip()
    if not value:
        return "text:"

    if "||" in value:
        parts = [part.strip() for part in value.split("||") if part.strip()]
        canonical = [canonicalize_answer(part, options) for part in parts]
        return "multi:" + json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))

    boolean = bool_value(value)
    if boolean is not None:
        return "bool:true" if boolean else "bool:false"

    level = canonical_level(value)
    if level is not None:
        return f"level:{level}"

    normalized_number = value.replace(" ", "").replace(",", ".")
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", normalized_number):
        number = float(normalized_number)
        formatted = str(int(number)) if number.is_integer() else str(number)
        return f"number:{formatted}"

    return "text:" + value


def _similarity(left: str, right: str) -> float:
    a = normalize_text(left)
    b = normalize_text(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.92
    return SequenceMatcher(None, a, b).ratio()


# The PLUS is required. Without it a bare numeric option ("1", "2", "3"
# from a years-of-experience dropdown) was read as a dial code, the whole
# list was classified as a phone-country picker, and find_option() took the
# dial branch -- which returns None for anything that is not a dial match
# and so skipped the bool/level/fuzzy resolution those questions need.
_DIAL_TOKEN_RX = re.compile(r"[(]?\s*\+\s*(\d{1,4})\s*[)]?\s*$")
#: The same code at the FRONT of the row: Rippling writes "+90 TR -
#: Turkiye", so every dial-aware path (the picker plan, the list
#: classifier, find_option) read no code at all and the dial box could
#: not be answered.
_DIAL_LEAD_RX = re.compile(r"^\s*[(]?\s*\+\s*(\d{1,4})\s*[)]?(?=$|[\s,\-])")


def dial_code_of(option: str) -> str:
    """Return the trailing international dial code of a picker option.

    Country pickers render entries as "Tunisia +216" / "Turkiye +90" /
    "Germany (+49)". The dial code is the only unambiguous key in such a list:
    names collide across languages and spellings, and a bare substring search
    matches the WRONG row ("90" is inside "Tokelau +690").
    """
    text = re.sub(r"\s+", " ", str(option or "")).strip()
    match = _DIAL_TOKEN_RX.search(text) or _DIAL_LEAD_RX.match(text)
    return match.group(1) if match else ""


def strip_dial_code(option: str) -> str:
    """The option text without its trailing dial code."""
    text = re.sub(r"\s+", " ", str(option or "")).strip()
    text = _DIAL_TOKEN_RX.sub("", text)
    text = _DIAL_LEAD_RX.sub("", text)
    return text.strip(" -\u2013(),")


def qualification_rows(options) -> bool:
    """Diploma levels written with a plus: "Bachelor (BAC +3)", "Bac+5 Master".

    Enovos' required "Highest diploma" was taken for a dial-code list and left
    blank (2026-12-22).
    """
    return sum(1 for item in options or [] if re.search(
        r"(?i)\b(?:bac(?:calaur\w*)?\s*\+|bachelor|master|licence|doctor\w*|ph\.?d|diplom\w*|degree)", str(item or ""))) >= 2


def looks_like_dial_option_list(options) -> bool:
    """True only for a phone-country picker, never for a numeric bucket list.

    A real picker either names its countries ("Turkiye +90") or is long enough
    that nothing else looks like it (~200 rows). A short list of bare "+1000"
    style values is a salary/amount control and must keep normal matching.
    """
    values = [str(x) for x in options if str(x or "").strip()]
    if len(values) < 5 or qualification_rows(values):
        return False
    coded = sum(1 for item in values if dial_code_of(item))
    if coded < max(5, int(len(values) * 0.6)):
        return False
    named = sum(1 for item in values if any(ch.isalpha() for ch in item))
    return len(values) >= 20 or named >= len(values) * 0.5


# Words that carry no identity of their own inside a proper-noun option.
# "Anadolu University" and "Arcadia University" are 83% similar as raw strings
# purely because of the shared " University" tail, which is exactly how a
# fuzzy match once selected a school the applicant never attended.
_GENERIC_OPTION_WORDS = {
    "university", "universite", "universitesi", "universitat", "universite",
    "universidad", "universita", "universiteit", "uniwersytet", "univerzita",
    "college", "school", "schule", "hochschule", "institute", "institut",
    "instituto", "academy", "akademi", "polytechnic", "faculty", "fakultesi",
    "campus", "centre", "center", "department", "dept",
    "company", "corporation", "corp", "inc", "llc", "ltd", "limited", "gmbh",
    "sa", "sas", "bv", "nv", "as", "a s", "plc", "group", "holding", "holdings",
    "technologies", "technology", "solutions", "systems", "services",
    "of", "the", "and", "de", "del", "della", "di", "du", "des", "da", "do",
    "van", "von", "der", "den", "el", "la", "le", "les", "ve",
    "state", "national", "international", "global",
}


def distinctive_tokens(value: str) -> set[str]:
    """Identity-bearing words of an option label.

    Generic words ("University", "GmbH", "of") are removed because they are
    shared by unrelated entries and would otherwise dominate a similarity
    score. Short tokens are dropped for the same reason.
    """
    tokens = {
        token for token in re.split(r"[^a-z0-9]+", normalize_text(value))
        if len(token) >= 3 and token not in _GENERIC_OPTION_WORDS
    }
    return tokens


_IMMEDIATE_ANSWERS = {
    "immediately", "immediate", "asap", "as soon as possible", "available immediately",
    "immediately available", "right away", "now",
}
#: Rows that mean "from now on" in the languages the forms are written in.
_IMMEDIATE_ROWS = {
    "immediately", "immediate", "asap", "as soon as possible", "available immediately",
    "od zaraz", "natychmiast", "od razu", "sofort", "ab sofort", "per sofort", "immediatement",
    "des que possible", "inmediatamente", "de inmediato", "inmediato", "immediatamente", "subito",
    "imediatamente", "imediato", "per direct", "direct", "onmiddellijk", "omgaende", "omgående",
    "straks", "heti", "azonnal", "azonnali", "ihned", "okamzite", "okamžitě", "imediat",
    "hemen", "derhal", "valittomasti", "välittömästi", "kohe", "nekavejoties", "iš karto", "is karto",
    "odmah", "takoj", "веднага",
}


_CURRENCY_NAMES: dict[str, tuple[str, ...]] = {
    "EUR": ("Euro", "Euros"), "USD": ("US Dollar", "U.S. Dollar", "United States Dollar", "US Dollars"),
    "GBP": ("Pound Sterling", "British Pound", "UK Pound", "British Pound Sterling"),
    "CHF": ("Swiss Franc",), "PLN": ("Zloty", "Polish Zloty", "Polish Złoty"),
    "CZK": ("Czech Koruna",), "HUF": ("Forint", "Hungarian Forint"), "RON": ("Romanian Leu", "New Romanian Leu", "Leu"),
    "BGN": ("Bulgarian Lev", "Lev"), "SEK": ("Swedish Krona",), "DKK": ("Danish Krone",), "NOK": ("Norwegian Krone",),
    "CAD": ("Canadian Dollar",), "AUD": ("Australian Dollar",), "NZD": ("New Zealand Dollar",),
    "TRY": ("Turkish Lira", "New Turkish Lira"), "INR": ("Indian Rupee",), "JPY": ("Yen", "Japanese Yen"),
    "SGD": ("Singapore Dollar",), "AED": ("UAE Dirham", "United Arab Emirates Dirham"), "ILS": ("New Israeli Sheqel", "Israeli Shekel", "New Israeli Shekel"),
    "RSD": ("Serbian Dinar",), "ISK": ("Iceland Krona", "Icelandic Krona"), "UAH": ("Hryvnia", "Ukrainian Hryvnia"),
}


def _numeric_bucket(value: float, options: list[str]) -> str | None:
    """The row whose range holds a bare number: 40 -> "35–48 hours".

    ResolveOps' "How many hours a week can you work?" offered Under 20 /
    20–34 / 35–48 / 49 or more; the policy's 40 matched none and the job
    looped (2026-12-21). Only lists where two or more rows are ranges count.
    """
    num = r"(\d+(?:[.,]\d+)?)"
    hits: list[str] = []
    parsed = 0
    for option in options:
        text = str(option or "").replace(",", "").casefold()
        m = re.search(num + r"\s*\+?\s*(?:[-–—]|to|bis|ile)\s*" + num, text)
        if m:
            parsed += 1
            lo, hi = float(m.group(1)), float(m.group(2))
            if lo <= value <= hi:
                hits.append(option)
            continue
        m = re.search(r"(?:under|less than|below|fewer than|<)\s*" + num, text)
        if m:
            parsed += 1
            if value < float(m.group(1)):
                hits.append(option)
            continue
        m = re.search(r"(?:up to|max(?:imum)?|at most|<=)\s*" + num, text)
        if m:
            parsed += 1
            if value <= float(m.group(1)):
                hits.append(option)
            continue
        m = re.search(num + r"\s*(?:[a-z]+\s+)?(?:\+|or more|or above|and (?:above|over|more)|plus)", text) or re.search(
            r"(?:at least|min(?:imum)?|>=)\s*" + num, text)
        if m:
            parsed += 1
            if value >= float(m.group(1)):
                hits.append(option)
            continue
        m = re.search(r"(?:more than|over|above|greater than|>)\s*" + num, text)
        if m:
            parsed += 1
            if value > float(m.group(1)):
                hits.append(option)
    return hits[0] if parsed >= 2 and len(hits) == 1 else None


def find_option(answer: str, options: list[str], *, threshold: float = 0.72) -> str | None:
    if not options:
        return answer
    _bare = str(answer or "").strip()
    # "I confirm / I do not confirm" IS YES / NO: two rows, one the other's
    # denial. "Yes" matched neither and the job stopped (Digital Turbine).
    if _bare.casefold() in {"yes", "no"}:
        rows = [o for o in options if str(o or "").strip() and not re.match(r"(?i)\s*(?:select|choose|please)\b", str(o))]
        if len(rows) == 2 and not any(re.match(r"(?i)\s*(?:yes|no)\b", str(o)) for o in rows):
            deny = r"\b(?:do not|don t|dont|cannot|can not|can t|am not|not)\b"
            texts = [normalize_text(str(o)) for o in rows]
            flat = [" ".join(re.sub(r"\b(?:do not|don t|dont|not)\b", " ", re.sub(r"\b(?:cannot|can not|can t)\b", "can", t)).split())
                    for t in texts]
            denied = [bool(re.search(deny, t)) for t in texts]
            if flat[0] and flat[0] == flat[1] and denied[0] != denied[1]:
                return rows[denied.index(_bare.casefold() == "no")]
    if re.fullmatch(r"\d{1,4}(?:[.,]\d+)?", _bare) and not looks_like_dial_option_list(options) and not any(
            str(o or "").strip() == _bare for o in options):
        bucket = _numeric_bucket(float(_bare.replace(",", ".")), list(options))
        if bucket:
            return bucket

    # V100 DIAL-CODE PICKERS.
    #
    # A phone country picker is matched by its DIAL CODE, never by fuzzy text.
    # Observed failure: the engine wanted +90 and the form ended up on
    # "Tunisia +216", producing "+216 5301234566" and a "Gecersiz numara"
    # rejection. A bare "90" also used to match "Tokelau +690" by substring.
    raw_answer = str(answer or "").strip()
    if looks_like_dial_option_list(options):
        wanted_dial = ""
        digits_only = re.fullmatch(r"[+(]?(\d{1,4})[)]?", raw_answer)
        if digits_only:
            wanted_dial = digits_only.group(1)
        else:
            wanted_dial = dial_code_of(raw_answer)
        if wanted_dial:
            for option in options:
                if dial_code_of(option) == wanted_dial:
                    return option
            return None
        # A country NAME against a dial list: compare the name part only, so
        # "Turkey" still resolves "Turkiye +90".
        wanted_name = canonical_country_option(raw_answer) or normalize_text(raw_answer)
        if wanted_name:
            for option in options:
                bare = strip_dial_code(option)
                if (canonical_country_option(bare) or normalize_text(bare)) == wanted_name:
                    return option


    raw = str(answer or "")
    # A CURRENCY CODE AGAINST A LIST OF CURRENCY NAMES. Lenovo (Workday)
    # offers "Romanian Leu" etc.; "RON" matched nothing and the job stopped
    # (2026-11-14). A row carrying the code itself still wins below.
    code = raw.strip().upper()
    if re.fullmatch(r"[A-Z]{3}", code) and code in _CURRENCY_NAMES and not any(
        re.search(rf"\b{code}\b", str(o)) for o in options
    ):
        for name in _CURRENCY_NAMES[code]:
            hit = next((o for o in options if normalize_text(str(o)) == normalize_text(name)), None)
            if hit:
                return hit
    # A NUMBER IS MATCHED WHOLE. Talent-C's (recruitcrm) postal-code search
    # listed "Singapore 340000" first and "Başıbüyük Mahallesi, 34000 Kadikoy,
    # Turkey" fourth; the prefix took Singapore. A digit answer must stand as
    # its own number in the row, and the applicant's country breaks a tie.
    if re.fullmatch(r"\d{4,10}", raw.strip()):
        whole = [o for o in options if re.search(rf"(?<!\d){re.escape(raw.strip())}(?!\d)", str(o))]
        if whole:
            home = [o for o in whole if applicant.home().named_in(o)]
            return (home or whole)[0]
    # THE ROW THAT SAYS THE ANSWER IS THE ANSWER. "A2" read as a CEFR level
    # matched the first row on that rung, and a driving-licence list
    # (A, A1, A2, AM, B...) got class A1 for the applicant's A2.
    exact = normalize_text(raw)
    if exact:
        for option in options:
            if normalize_text(option) == exact:
                return option
    # "IMMEDIATELY" IN THE LIST'S OWN LANGUAGE. Cartrack (traffit) offers
    # "od zaraz / do 2 tygodni / 1 miesiac"; the English answer matched no
    # row and a required multi-select stopped the application.
    if exact in _IMMEDIATE_ANSWERS:
        for option in options:
            if normalize_text(option) in _IMMEDIATE_ROWS:
                return option
    canonical = canonicalize_answer(raw, options)

    if canonical.startswith("bool:"):
        wanted = canonical.endswith("true")
        for option in options:
            option_bool = bool_value(option)
            if option_bool is wanted:
                return option
        # A sentence may still answer a bare Yes/No, but only by OPENING with
        # it ("No, I do not have a disability").
        for option in options:
            if leading_bool_value(option) is wanted:
                return option
        # V107. Nothing else may. "No" scored above the fuzzy threshold
        # against "EU citizen - no need to for work permit" -- the word "no"
        # sitting inside "no need" -- and a live Austrian application went out
        # claiming EU citizenship the applicant does not have. A bare boolean
        # against a list of STATUSES is not a near-miss to be resolved by
        # similarity; it is a question the caller has to answer differently.
        return None

    if canonical.startswith("level:"):
        wanted_level = canonical.split(":", 1)[1]
        for option in options:
            if canonical_level(option) == wanted_level:
                return option

    if canonical.startswith("number:"):
        wanted_number = canonical.split(":", 1)[1]
        for option in options:
            option_number = canonicalize_answer(option)
            if option_number == f"number:{wanted_number}":
                return option

    wanted_salutation = canonical_salutation(raw)
    if wanted_salutation:
        for option in options:
            if canonical_salutation(option) == wanted_salutation:
                return option

    wanted_gender = canonical_gender(raw)
    if wanted_gender:
        for option in options:
            if canonical_gender(option) == wanted_gender:
                return option

    wanted_country = canonical_country_option(raw)
    if wanted_country:
        for option in options:
            if canonical_country_option(option) == wanted_country:
                return option
        # A LIST OF ISO CODES (Randstad: AD, AE, AF ...) is matched by code.
        own = applicant.country(wanted_country)
        for option in options:
            if normalize_text(option) in {own.iso2.lower(), own.iso3.lower(), own.numeric}:
                return option
        if sum(1 for o in options if re.fullmatch(r"[A-Z]{2,3}", str(o).strip())) >= max(5, len(options) // 2):
            return None

    # A CITY IS THE ROW THAT NAMES IT, NOT ONE THAT CONTAINS ITS NAME.
    # "Istanbul" scored above threshold against "5030 Istanbul Pl Washington,
    # DC 20521-5030"; Paylocity's address box committed it and filled a DC
    # county, zip and state for an applicant in Türkiye.
    wanted_city = canonical_city_option(raw)
    if wanted_city:
        for option in options:
            if canonical_city_option(str(option).split(",")[0]) == wanted_city:
                return option
        for option in options:
            if canonical_city_option(option) == wanted_city:
                return option
        # "Istanbul (Europe)" still starts with the city; a street row carries
        # a house number or leads with another word.
        city_head = normalize_text(raw.split(",")[0])
        options = [
            option for option in options
            if normalize_text(option).startswith(city_head) and not re.search(r"\d", str(option))
        ]
        if not options:
            return None

    normalized = normalize_text(raw)
    exact = {normalize_text(option): option for option in options}
    if normalized in exact:
        return exact[normalized]

    # V101 PROPER-NOUN GUARD.
    #
    # A fuzzy winner must still SHARE AN IDENTITY WORD with what was asked for.
    # Measured failure: "Anadolu University" scored 0.833 against "Arcadia
    # University" (shared " University" tail) and was selected with confidence,
    # putting a school the applicant never attended on a real application.
    #
    # When the answer carries distinctive words, an option that shares none of
    # them is not a near-miss, it is a different entity. Refusing is correct:
    # the caller escalates instead of committing a wrong proper noun.
    wanted_tokens = distinctive_tokens(raw)

    def acceptable(option: str) -> bool:
        if not wanted_tokens:
            return True
        option_tokens = distinctive_tokens(option)
        if not option_tokens:
            return True
        if wanted_tokens & option_tokens:
            return True
        # Allow a prefix/substring relationship ("Istanbul" vs "Istanbulkart"),
        # which is a real near-miss rather than an unrelated entry.
        normalized_option = normalize_text(option)
        # From the START of a word only: "voluntary" sits inside
        # "involuntary", and a fuzzy score then chose "Involuntary
        # termination" as the applicant's reason for leaving a job.
        return any(
            re.search(r"(?<![^\W\d_])" + re.escape(token), normalized_option)
            # A two-letter row inside a word is no near-miss: "ki" sits in
            # "turkiye" and Randstad's Country became Kiribati (KE: Kenya).
            or (len(normalized_option) >= 4 and normalized_option in token)
            for token in wanted_tokens
        )

    scored = sorted(
        (
            (_similarity(raw, option), option)
            for option in options
            if acceptable(option)
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    if scored and scored[0][0] >= threshold:
        return scored[0][1]
    return None


def split_multi_answer(answer: str) -> list[str]:
    """The parts of a multi-select answer (``A||B``), in order, no repeats."""
    parts: list[str] = []
    for part in str(answer or "").split("||"):
        part = part.strip()
        if part and normalize_text(part) not in {normalize_text(x) for x in parts}:
            parts.append(part)
    return parts


def find_options(answer: str, options: list[str]) -> str | None:
    """Resolve every ``||`` part of a multi-select answer to a listed option.

    A part the list does not hold cannot become a chip, so it is dropped; the
    answer survives when at least one part is real. With no options (a search
    box such as Workday Skills) the parts are returned as they are.
    """
    parts = split_multi_answer(answer)
    if not options:
        return "||".join(parts) or None
    resolved: list[str] = []
    for part in parts:
        choice = find_option(part, options)
        if choice and choice not in resolved:
            resolved.append(choice)
    return "||".join(resolved) or None


def materialize_canonical_answer(canonical: str, options: list[str]) -> str | None:
    canonical = str(canonical or "")
    if canonical.startswith("multi:"):
        try:
            parts = json.loads(canonical.split(":", 1)[1])
        except (ValueError, json.JSONDecodeError):
            return None
        resolved: list[str] = []
        for part in parts:
            value = materialize_canonical_answer(str(part), options)
            if value and value not in resolved:
                resolved.append(value)
        return "||".join(resolved) if resolved else None

    if canonical.startswith("bool:"):
        return find_option("Yes" if canonical.endswith("true") else "No", options)
    if canonical.startswith("level:"):
        return find_option(canonical.split(":", 1)[1], options)
    if canonical.startswith("number:"):
        value = canonical.split(":", 1)[1]
        return find_option(value, options) if options else value
    if canonical.startswith("text:"):
        value = canonical.split(":", 1)[1]
        return find_option(value, options) if options else value
    return find_option(canonical, options) if options else canonical


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_path(project_root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (project_root / path).resolve()


def remove_query_key(url: str, key_name: str) -> str:
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.casefold() != key_name.casefold()
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), parts.fragment)
    )


#: A prompt is not only for the keyboard. A run started without a console
#: (a scheduler, a GUI, an operator watching from elsewhere) answers by
#: writing one line here; each line answers one prompt.
CONSOLE_CONTROL_FILE = Path("data/external_runtime/console_input.txt")


class _ControlAnswer(Exception):
    def __init__(self, line: str) -> None:
        super().__init__(line)
        self.line = line


def _take_control_line() -> str | None:
    try:
        text = CONSOLE_CONTROL_FILE.read_text(encoding="utf-8")
    except OSError:
        return None
    if not text:
        return None
    first, _, rest = text.partition(chr(10))
    try:
        CONSOLE_CONTROL_FILE.write_text(rest, encoding="utf-8")
    except OSError:
        return None
    return first.strip()


def timed_console_input(
    prompt: str,
    timeout_seconds: int,
    cancel_check: Callable[[], None] | None = None,
) -> str | None:
    last_look = [0.0]

    def check() -> None:
        if cancel_check is not None:
            cancel_check()
        now = time.monotonic()
        if now - last_look[0] >= 0.5:
            last_look[0] = now
            line = _take_control_line()
            if line is not None:
                raise _ControlAnswer(line)

    try:
        return _timed_console_input(prompt, timeout_seconds, check)
    except _ControlAnswer as answer:
        print(f"{answer.line}  [kontrol dosyası]")
        return answer.line


def _timed_console_input(
    prompt: str,
    timeout_seconds: int,
    cancel_check: Callable[[], None] | None = None,
) -> str | None:
    print(prompt, end="", flush=True)
    deadline = time.monotonic() + max(1, timeout_seconds)

    if cancel_check is not None:
        cancel_check()

    if sys.platform.startswith("win"):
        try:
            import msvcrt
        except ImportError:
            msvcrt = None
        if msvcrt is not None:
            chars: list[str] = []
            while time.monotonic() < deadline:
                if cancel_check is not None:
                    cancel_check()
                if not msvcrt.kbhit():
                    time.sleep(0.05)
                    continue
                char = msvcrt.getwch()
                if char in ("\x00", "\xe0"):
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                    continue
                if char == "\x03":
                    print()
                    raise KeyboardInterrupt
                if char in ("\r", "\n"):
                    print()
                    return "".join(chars)
                if char == "\b":
                    if chars:
                        chars.pop()
                        print("\b \b", end="", flush=True)
                    continue
                if char.isprintable():
                    chars.append(char)
                    print(char, end="", flush=True)
            print()
            return None

    try:
        import select

        # Poll in short slices so a current-job cancellation is not trapped
        # behind a long blocking console wait.
        remaining = float(max(1, timeout_seconds))
        ready = []
        while remaining > 0 and not ready:
            if cancel_check is not None:
                cancel_check()
            slice_seconds = min(0.25, remaining)
            ready, _, _ = select.select([sys.stdin], [], [], slice_seconds)
            remaining -= slice_seconds
        if not ready:
            print()
            return None
        return sys.stdin.readline().rstrip("\r\n")
    except Exception:
        if cancel_check is not None:
            cancel_check()
        return input().strip()


#: Turkish place names as their own forms spell them. The profile stores the
#: ASCII spelling, but a Turkish site lists the native one, and a search for
#: "Istanbul" then matches nothing in a widget showing "İstanbul".
_TURKISH_PLACES = {
    "istanbul": "İstanbul", "izmir": "İzmir", "izmit": "İzmit",
    "isparta": "Isparta", "icel": "İçel", "igdir": "Iğdır",
    "sanliurfa": "Şanlıurfa", "urfa": "Şanlıurfa", "diyarbakir": "Diyarbakır",
    "mugla": "Muğla", "nigde": "Niğde", "canakkale": "Çanakkale",
    "kutahya": "Kütahya", "usak": "Uşak", "balikesir": "Balıkesir",
    "kirklareli": "Kırklareli", "corum": "Çorum", "cankiri": "Çankırı",
    "gumushane": "Gümüşhane", "sirnak": "Şırnak", "aydin": "Aydın",
    "elazig": "Elazığ", "bingol": "Bingöl", "duzce": "Düzce",
    "kirsehir": "Kırşehir", "nevsehir": "Nevşehir", "tekirdag": "Tekirdağ",
    "agri": "Ağrı", "mus": "Muş", "bartin": "Bartın", "karabuk": "Karabük",
    "kirikkale": "Kırıkkale", "eskisehir": "Eskişehir", "kahramanmaras": "Kahramanmaraş",
    "malatya": "Malatya", "sirnak_": "Şırnak", "bilecik": "Bilecik",
    "turkiye": "Türkiye", "turkey": "Türkiye",
}


def turkish_spelling_variants(text: str) -> list[str]:
    """Native Turkish spellings of ``text``, for widgets that list them.

    The profile holds "Istanbul"; a Turkish site offers "İstanbul, TUR". Typing
    the ASCII form finds nothing there, so the native spelling has to be tried
    as well. Only additions are returned - the caller keeps the original first.
    """
    source = str(text or "").strip()
    if not source:
        return []

    out: list[str] = []

    def add(value: str) -> None:
        candidate = str(value or "").strip()
        if candidate and candidate != source and candidate not in out:
            out.append(candidate)

    # Whole-word replacement, so "Istanbul, Turkey" becomes "İstanbul, Türkiye".
    replaced = source
    for part in re.split(r"([^\w])", source):
        native = _TURKISH_PLACES.get(normalize_text(part))
        if native:
            replaced = re.sub(
                rf"\b{re.escape(part)}\b", native, replaced, count=1
            )
    add(replaced)

    # A leading ASCII "I" is a dotted capital in Turkish; this covers the place
    # names the table above does not list.
    if re.search(r"\bI(?=[a-zçğıöşü])", source):
        add(re.sub(r"\bI(?=[a-zçğıöşü])", "İ", source))

    return out


def is_name_prefix(label: str, context: str = "") -> bool:
    """"Prefix" that belongs to the applicant's NAME, not to a phone number."""
    own = normalize_text(label).replace("*", " ").strip()
    if re.search(r"\b(?:phone|dial|dialling|country|code|mobile|tel|telefon\w*|vorwahl|calling)\b", own):
        return False
    if re.match(r"(?:preferred|legal|name) prefix\b", own) or re.match(r"prefix\b.*\bname\b", own):
        return True
    if own != "prefix":
        return False
    around = normalize_text(context)
    return "middle name" in around or (
        bool(re.search(r"\b(?:first|last|legal|given|family) name\b", around))
        and not re.search(r"\b(?:phone|mobile|telephone)\b", around)
    )


def german_profile_name_kind(label: str) -> str:
    """Whole identity labels; combined names must win before either half."""
    own = re.sub(r"\s+", " ", re.sub(r"[-/]+", " ", normalize_text(label))).strip()
    own = re.sub(r"^(?:ihr|ihre|dein|deine)\s+", "", own)
    if re.fullmatch(r"(?:vor(?:name)? (?:und )?(?:nachname|familienname)|nachname und vorname|vollstandiger name)", own):
        return "full_name"
    return {"vorname": "first_name", "nachname": "last_name", "familienname": "last_name"}.get(own, "")
