"""External semantic vocabulary, normalization and action compatibility."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any, Iterable

#: "Are you applying for a role located in <country>?": the job's own location
#: answers it, never the applicant's.
JOB_IN_NAMED_COUNTRY_RX = re.compile(
    r"(?i)\W*(?:are you applying (?:for|to)|is) (?:a|an|the|this)?\s*(?:role|job|position|vacancy|opportunity)\s*"
    r"(?:you are applying (?:for|to)\s*)?(?:that is |which is )?(?:located |based )?(?:in|within) (?:the )?"
    r"(?!(?:a |an )?(?:different|another|other)\b)(?P<place>[^?,;(]{2,40}?)\s*\??\s*\*?\s*$")


_TRANSLITERATE = str.maketrans({
    "ø": "o", "ł": "l", "æ": "ae", "œ": "oe", "ð": "d", "đ": "d",
    "þ": "th", "ħ": "h", "ŧ": "t", "ı": "i",
})


def normalize_text(value: Any) -> str:
    """Small dependency-free normalizer used by the semantic layer."""
    return _normalize(str(value or ""))


# MEMOIZED: the intent vocabulary re-normalizes the same fixed needles on
# every check. Measured live (Diehl): 9.3M calls for one 20-field form, the
# ~2.8 s pause between answers.
@lru_cache(maxsize=32768)
def _normalize(value: str) -> str:
    raw = unicodedata.normalize("NFKD", value)
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    # NFKD leaves ł/ø/æ/đ whole and the class below deleted them, splitting
    # the word: Polish "współpracy" became "wspo pracy". utils.normalize_text
    # already transliterates; this copy did not.
    raw = raw.casefold().translate(_TRANSLITERATE)
    # This module keeps its own normalizer, so the Greek/Cyrillic fix in
    # utils.normalize_text did not reach the semantic layer - the most
    # important classification path in the engine. Without these ranges a
    # Greek "Ναι" or a Bulgarian "Да" normalised to the empty string, so a
    # yes/no question from those markets could never be answered.
    raw = re.sub(r"[^a-z0-9+Ͱ-Ͽἀ-῿Ѐ-ӿ]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


#: A BARE YES/NO ANSWERS A BARE YES/NO, IN ANY LANGUAGE.
#:
#: The policy layer speaks English, so on a French Workday page its "No" met
#: ["Oui", "Non"] and matched nothing: the work-authorisation question fell
#: through to a model, which answered Oui. These sets are consulted only when
#: the OPTION is itself a bare boolean word, so the rule that "No" may not
#: match "...no need to for work permit" is untouched.
_YES_WORDS: frozenset[str] = frozenset({
    "yes", "y", "true", "1", "evet", "ja", "jah", "oui", "si", "sim", "ano",
    "tak", "da", "igen", "kylla", "ναι", "да",
})
_NO_WORDS: frozenset[str] = frozenset({
    "no", "n", "false", "0", "hayir", "nee", "nein", "non", "nao", "nie",
    "ne", "ei", "nej", "nei", "nem", "nu", "οχι", "не",
})


def find_option(value: str, options: Iterable[str]) -> str | None:
    """Conservative option matcher: exact normalized match before containment."""
    wanted = normalize_text(value)
    if not wanted:
        return None
    pairs = [(normalize_text(opt), str(opt)) for opt in options if str(opt).strip()]
    for norm, original in pairs:
        if norm == wanted:
            return original
    if wanted in _YES_WORDS or wanted in _NO_WORDS:
        target = _YES_WORDS if wanted in _YES_WORDS else _NO_WORDS
        bare = [original for norm, original in pairs if norm in target]
        # One unambiguous bare row only. Two would be the list disagreeing
        # with itself, and declining sends the question on.
        if len(bare) == 1:
            return bare[0]

    # Containment is useful for forms such as "Turkey (+90)" but avoid tiny
    # aliases (e.g. No/Ne) accidentally matching unrelated long labels.
    if len(wanted) >= 4:
        matches = [
            original for norm, original in pairs
            if len(norm) >= 4 and (wanted in norm or norm in wanted)
            # "White" is not "Non-Caucasian in race or Non-white in colour"
            # (AtkinsRéalis sent exactly that for a White record, 2026-12-18).
            and not (re.search(rf"\b(?:non|not|no|other than) {re.escape(wanted)}", norm)
                     and not re.match(r"(?:non|not|no)\b", wanted))
        ]
        if len(matches) == 1:
            return matches[0]
    return None


STRUCTURED_KINDS = {"select", "combobox", "radio", "checkbox", "checkbox_group"}


_BOOL_INTENTS = {
    "WORK_AUTHORIZATION",
    "VISA_SPONSORSHIP",
    "CITIZENSHIP_REQUIREMENT",
    "FUTURE_OPPORTUNITIES_CONSENT",
    "MARKETING_CONSENT",
    "FORMER_EMPLOYEE",
    "CURRENT_TARGET_EMPLOYEE",
    "WILLING_TO_RELOCATE",
    "RESIDED_OUTSIDE",
    "JOB_IN_OTHER_COUNTRY",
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


@lru_cache(maxsize=8192)
def _word_start_rx(needle: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + re.escape(needle))


def _contains_any(text: str, needles: Iterable[str]) -> bool:
    """A needle matches where a WORD starts; its end stays open for stems.

    Plain substring search read the Polish "umowy o pracę" (-> "prace") as
    "race" and sent a salary question to SENSITIVE_MANUAL; "trace",
    "grace", "embrace" carry the same trap. Stems ("authoriz", "sponsor")
    still match their inflections.
    """
    for x in needles:
        needle = normalize_text(x)
        if needle and _word_start_rx(needle).search(text):
            return True
    return False


def _norm_kind(kind: Any) -> str:
    """Kind strings arrive as 'file', 'File', 'input/file' depending on caller."""
    return str(kind or "").strip().casefold()


#: A yes/no token in the languages these forms speak. Several modules kept
#: their own copy; a bare boolean is a shape question, not a vocabulary one.
BOOLEAN_ATOMS = frozenset({
    "yes", "no", "true", "false", "evet", "hayir", "ja", "nein", "nee", "nej",
    "oui", "non", "si", "sim", "nao", "tak", "da", "ne", "kylla", "ei",
})


def is_bare_boolean(value: Any) -> bool:
    """The answer says only yes or no - nothing an explanation box can use.

    "Yes, I am authorized" is not bare: it is a sentence. "Yes." and "No" are,
    and so are their localized spellings.
    """
    norm = normalize_text(value)
    return bool(norm) and norm in BOOLEAN_ATOMS
