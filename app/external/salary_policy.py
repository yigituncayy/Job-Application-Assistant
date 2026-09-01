from __future__ import annotations

import re
from typing import Any


TURKEY_MARKERS = ("turkiye", "türkiye", "turkey", "istanbul", "izmir", "ankara")
ANNUAL_MARKERS = ("annual", "annually", "yearly", "per year", "per annum", "/year", "/yr", "yıllık", "yillik")
MONTHLY_MARKERS = ("monthly", "per month", "/month", "/mo", "aylık", "aylik")
EUR_MARKERS = ("eur", "euro", "€")
TRY_MARKERS = ("try", "tl", "₺", "turkish lira", "türk lirası", "turk lirasi")
NON_EUR_CURRENCY_MARKERS = ("gbp", "£", "usd", "$", "chf", "sek", "nok", "dkk", "pln", "czk", "huf", "ron")

def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip()

def is_turkiye_location(location: str) -> bool:
    text = _norm(location)
    return any(marker in text for marker in TURKEY_MARKERS)

def salary_answer(question: str, location: str, policy: dict[str, Any] | None = None) -> str | None:
    """Return a numeric salary answer only when currency/period is safe.

    Türkiye defaults to monthly TRY 100k. Outside Türkiye defaults to annual
    EUR 45k. Explicit unsupported currencies are deliberately returned as None
    so the normal question engine asks the user instead of sending a bad number.
    """
    cfg = dict(policy or {})
    q = _norm(question)
    turkey = is_turkiye_location(location)

    tr = dict(cfg.get("turkiye") or {})
    eu = dict(cfg.get("europe_default") or {})
    tr_monthly = int(tr.get("monthly", 100000))
    tr_annual = int(tr.get("annual", tr_monthly * 12))
    eu_annual = int(eu.get("annual", 45000))
    eu_monthly = int(eu.get("monthly", round(eu_annual / 12)))

    if turkey:
        # Do not put a TRY amount into an explicitly foreign-currency field.
        if any(marker in q for marker in EUR_MARKERS + NON_EUR_CURRENCY_MARKERS):
            return None
        if any(marker in q for marker in ANNUAL_MARKERS):
            return str(tr_annual)
        return str(tr_monthly)

    # Outside Türkiye, EUR is our default. Do not silently treat GBP/USD/SEK etc.
    # as EUR; let the existing 120-second manual answer path handle those.
    if any(marker in q for marker in NON_EUR_CURRENCY_MARKERS):
        return None
    if any(marker in q for marker in MONTHLY_MARKERS):
        return str(eu_monthly)
    return str(eu_annual)


SALARY_QUESTION_MARKERS = (
    "salary", "compensation", "expected pay", "pay expectation",
    "annual pay", "monthly pay", "desired pay", "remuneration",
    "maaş", "maas", "ücret", "ucret",
)

def has_salary_question(text: str) -> bool:
    value = _norm(text)
    return any(marker in value for marker in SALARY_QUESTION_MARKERS)

def shortlist_profile_values(
    *,
    location: str,
    form_text: str = "",
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return job-specific Shortlist profile values for prefill.

    Shortlist has global profile fields for salary/work-auth/sponsorship even
    though those answers are actually job/country dependent. Before each
    Shortlist prefill we temporarily set them for THAT job, then restore the
    Europe defaults afterwards.

    Salary:
      Türkiye: 100000 TRY/month; if form explicitly says annual -> 1200000.
      Outside Türkiye: 45000 EUR/year; if form explicitly says monthly -> 3750.
      Explicit unsupported currency -> no salary override (manual review).
    """
    cfg = dict(policy or {})
    turkey = is_turkiye_location(location)
    salary = salary_answer(form_text, location, cfg)

    values: dict[str, Any] = {
        "authorizedWork": bool(turkey),
        "requireSponsorship": not bool(turkey),
    }
    if salary is not None:
        values["expectedSalary"] = str(salary)
    return values
