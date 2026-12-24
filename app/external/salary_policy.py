from __future__ import annotations

import re
from typing import Any

from app import applicant
from app.country_pay import annual_for as _annual_for
from app.country_pay import convert as _convert
from app.country_pay import country_of as _country_of
from app.country_pay import currency_in_question as _currency_in_question
from app.country_pay import hourly_from_annual as _hourly_from_annual
from app.country_pay import monthly_from_annual as _monthly_from_annual


ANNUAL_MARKERS = ("annual", "annually", "yearly", "per year", "per annum", "/year", "/yr", "yıllık", "yillik")
MONTHLY_MARKERS = ("monthly", "per month", "/month", "/mo", "aylık", "aylik")
EUR_MARKERS = ("eur", "euro", "€")
NON_EUR_CURRENCY_MARKERS = ("gbp", "£", "chf", "sek", "nok", "dkk", "pln", "czk", "huf", "ron")
HOURLY_MARKERS = ("hourly", "per hour", "an hour", "/hour", "/hr", "saatlik")

#: Countries answered from the shared pay table rather than the flat European
#: default. USD and $ left NON_EUR_CURRENCY_MARKERS with them: a dollar figure
#: is now answerable, so declining it would skip the application instead.
_TABLE_COUNTRIES = frozenset({"united states", "canada"})


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip()

def _monthly_market(currency: str) -> bool:
    """Does an unnamed period mean a month where this currency is paid?"""
    from .local_engine.ai.option_matching import _MONTHLY_NORM_CURRENCIES

    return currency in _MONTHLY_NORM_CURRENCIES


def is_home_location(location: str) -> bool:
    home = applicant.home()
    return bool(home) and (_country_of(location) == home.key or applicant.names_own_place(location))

def salary_answer(
    question: str,
    location: str,
    policy: dict[str, Any] | None = None,
    *,
    title: str = "",
) -> str | None:
    """Return a numeric salary answer only when currency/period is safe.

    A job in the applicant's own country is answered from ``salary_policy.home``
    (its currency and usual period), any other from ``europe_default`` in EUR
    or the shared pay table. Explicit unsupported currencies are deliberately returned as None
    so the normal question engine asks the user instead of sending a bad number.
    """
    cfg = dict(policy or {})
    q = _norm(question)
    own = dict(cfg.get("home") or cfg.get(applicant.home().key) or {})
    eu = dict(cfg.get("europe_default") or {})
    default_annual = _annual_for("germany")[0]
    eu_annual = int(eu.get("annual") or default_annual)
    eu_monthly = int(eu.get("monthly") or round(eu_annual / 12))

    if is_home_location(location):
        table_annual, currency = _annual_for(applicant.home().key, role=title, location=location)
        annual = int(own.get("annual") or int(own.get("monthly") or 0) * 12 or table_annual)
        monthly = int(own.get("monthly") or round(annual / 12))
        currency = str(own.get("currency") or currency).upper()
        # Do not put the home amount into an explicitly foreign-currency field.
        foreign = NON_EUR_CURRENCY_MARKERS if currency == "EUR" else EUR_MARKERS + NON_EUR_CURRENCY_MARKERS
        if any(marker in q for marker in foreign if marker != currency.casefold()):
            return None
        if any(marker in q for marker in ANNUAL_MARKERS):
            return str(annual)
        if any(marker in q for marker in MONTHLY_MARKERS):
            return str(monthly)
        return str(monthly if _monthly_market(currency) else annual)

    # North America is not Europe, and the flat European default cannot say so:
    # a New York role prefilled 38000 reads as dollars, and a USD question
    # returned None, which the autopilot's risk check turns into a skipped
    # application. Those two countries therefore come from the shared pay table
    # (app/country_pay.py) that both application engines already read. Europe
    # deliberately keeps its flat default -- that is what this module is for.
    country = _country_of(location)
    if country in _TABLE_COUNTRIES:
        annual, currency = _annual_for(country, role=title, location=location)
        wanted = _currency_in_question(question, local_currency=currency)
        if wanted and wanted != currency:
            converted = _convert(annual, currency, wanted)
            if converted is None:
                return None
            annual, currency = converted, wanted
        if any(marker in q for marker in HOURLY_MARKERS):
            return str(_hourly_from_annual(annual, currency))
        if any(marker in q for marker in MONTHLY_MARKERS):
            return str(_monthly_from_annual(annual, currency))
        return str(annual)

    # Elsewhere abroad, EUR is our default. Do not silently treat
    # GBP/SEK etc. as EUR; let the existing 120-second manual answer path
    # handle those.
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
      At home: the ``home`` figure in its usual period.
      Abroad: the EUR default per year; per month when the form says monthly.
      Explicit unsupported currency -> no salary override (manual review).
    """
    cfg = dict(policy or {})
    permitted = applicant.no_permit_needed_at(location)
    salary = salary_answer(form_text, location, cfg)

    values: dict[str, Any] = {
        "authorizedWork": permitted,
        "requireSponsorship": not permitted,
    }
    if salary is not None:
        values["expectedSalary"] = str(salary)
    return values
