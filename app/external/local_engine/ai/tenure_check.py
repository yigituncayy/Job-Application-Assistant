"""Does a written answer stretch the time spent at an employer?

Simple Life (2026-10-07): "I managed Slack, Google Workspace and Jira at NORTHWIND
IT for three years" - the NORTHWIND record runs April 2025 to May 2026. Time at an
employer is a record: it is copied from the work history, never rounded up.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from .semantic_base import normalize_text

_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_YEARS_RX = re.compile(
    r"\b(?:for|over|nearly|almost|about|around)?\s*(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"\+?\s*(?:full\s+)?years?\b"
)


def _record_date(text: str) -> date | None:
    raw = normalize_text(str(text or ""))
    year = re.search(r"(19|20)\d{2}", raw)
    if not year:
        return None
    month = 1
    for name, number in _MONTHS.items():
        if name in raw:
            month = number
            break
    else:
        numeric = re.match(r"\s*(\d{1,2})[./-]", raw)
        if numeric and 1 <= int(numeric.group(1)) <= 12:
            month = int(numeric.group(1))
    return date(int(year.group(0)), month, 1)


def _employer_years(record: dict[str, Any]) -> float | None:
    start = _record_date(record.get("start_date"))
    if start is None:
        return None
    end = date.today() if record.get("is_current") else _record_date(record.get("end_date"))
    if end is None:
        return None
    return max(0.0, (end.year - start.year) + (end.month - start.month) / 12.0)


def _employer_key(name: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", normalize_text(name)) if len(w) >= 3]
    return words[0] if words else ""


def overstates_tenure(answer: str, applicant: dict[str, Any] | None) -> bool:
    """True when a sentence naming an employer claims more years than its record."""
    applicant = dict(applicant or {})
    history = list(applicant.get("work_experience") or [])
    if not history:
        for value in applicant.values():
            if isinstance(value, dict) and isinstance(value.get("work_experience"), list):
                history = list(value["work_experience"])
                break
    if not history or not answer:
        return False
    for sentence in re.split(r"(?<=[.!?])\s+", str(answer)):
        text = normalize_text(sentence)
        claimed = [
            int(m.group(1)) if m.group(1).isdigit() else _WORD_NUMBERS[m.group(1)]
            for m in _YEARS_RX.finditer(text)
        ]
        if not claimed:
            continue
        for record in history:
            if not isinstance(record, dict):
                continue
            key = _employer_key(str(record.get("company") or ""))
            if not key or not re.search(rf"\b{re.escape(key)}\b", text):
                continue
            # Only the time claimed AT this employer: "at NORTHWIND ... for three
            # years" / "three years at NORTHWIND". A total across several jobs
            # ("3 years with Windows Server across NORTHWIND and Contoso") is
            # the skills record, not this one.
            others = [
                r for r in history
                if isinstance(r, dict) and r is not record
                and _employer_key(str(r.get("company") or ""))
                and re.search(rf"\b{re.escape(_employer_key(str(r.get('company') or '')))}\b", text)
            ]
            if others:
                continue
            near = re.search(
                rf"\b{re.escape(key)}\b.{{0,70}}\bfor\s+(?:about\s+|over\s+|nearly\s+)?(\d{{1,2}}|{'|'.join(_WORD_NUMBERS)})\+?\s*years?\b"
                rf"|\b(\d{{1,2}}|{'|'.join(_WORD_NUMBERS)})\+?\s*years?\s+(?:at|with|in)\s+(?:\w+\s+){{0,2}}{re.escape(key)}\b",
                text,
            )
            if not near:
                continue
            raw = near.group(1) or near.group(2)
            years = int(raw) if raw.isdigit() else _WORD_NUMBERS[raw]
            actual = _employer_years(record)
            if actual is not None and years > actual + 0.75:
                return True
    return False
