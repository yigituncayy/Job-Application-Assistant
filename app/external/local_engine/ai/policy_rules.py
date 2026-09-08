"""Ordered policy dispatch. A matched policy may decline; later policies must not override it."""
from __future__ import annotations

from typing import Any
from .option_matching import (
    _fact,
)
from .policy_support import UNHANDLED
from .policy_identity import resolve as policy_identity
from .policy_demographics import resolve as policy_demographics
from .policy_availability import resolve as policy_availability
from .policy_background import resolve as policy_background
from .policy_compensation import resolve as policy_compensation
from .policy_preferences import resolve as policy_preferences
from .policy_employment import resolve as policy_employment
from .policy_additional import resolve as policy_additional
from .policy_location import resolve as policy_location
from .policy_authorization import resolve as policy_authorization
from .policy_logistics import resolve as policy_logistics

POLICY_HANDLERS = (
    policy_identity,
    policy_demographics,
    policy_availability,
    policy_background,
    policy_compensation,
    policy_preferences,
    policy_employment,
    policy_additional,
    policy_location,
    policy_authorization,
    policy_logistics,
)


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

    for handler in POLICY_HANDLERS:
        result = handler(
            intent, options=options, facts=facts, applicant=applicant, job=job,
            required=required, question=question, kind=kind,
            residence=residence, citizenship=citizenship,
        )
        if result is not UNHANDLED:
            return result
    return None
