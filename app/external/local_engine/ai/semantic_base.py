"""External semantic vocabulary, normalization and action compatibility."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable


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
