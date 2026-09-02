from __future__ import annotations

"""Regression tests for the salary-currency defect.

The bug, observed in a real run: a Poland role asked "What is your expected
monthly salary (in EUR)?" and the engine answered 7500 -- the PLN policy
figure -- into a field denominated in EUR. 7500 PLN is about 1750 EUR, so the
application stated a figure over four times the intended ask.

Both engines had it. Easy Apply answered the country figure unconditionally;
the external path had a USD-only special case that swapped in a different
policy number instead of converting.

These tests pin the three behaviours that matter and are deliberately written
against the *contract*, not the numbers: a rate change should not break them.
"""

import pytest

from app.country_pay import (
    EUR_RATES,
    annual_for,
    convert,
    country_of,
    currency_in_question,
    monthly_from_annual,
)


# ---------------------------------------------------------------------------
# currency detection
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "label, expected",
    [
        ("What is your expected monthly salary (in EUR)?", "EUR"),
        ("Expected monthly salary in EUR", "EUR"),
        ("Expected gross monthly salary (€)", "EUR"),
        ("Expected annual salary in PLN", "PLN"),
        ("Desired salary (USD)", "USD"),
        ("Monthly gross in CHF", "CHF"),
        ("Aylık maaş beklentiniz (TL)?", "TRY"),
        # Recognised but unconvertible -- the point is that it is NOT missed.
        ("Expected monthly salary (in JPY)", "JPY"),
        ("Expected salary in CAD", "CAD"),
    ],
)
def test_named_currency_is_detected(label: str, expected: str) -> None:
    assert currency_in_question(label) == expected


@pytest.mark.parametrize(
    "label",
    [
        "What is your salary expectation?",
        "Expected monthly salary",
        "What is your net expected pay?",
        # Must not mistake an ordinary three-letter word for a currency code.
        "Salary for the New York office",
        "How much do you want to earn per year?",
    ],
)
def test_unnamed_currency_stays_empty(label: str) -> None:
    """A bare field keeps the country's own denomination.

    This is what makes a numeric-only ATS input executable, so a false
    positive here is as harmful as the original bug.
    """
    assert currency_in_question(label) == ""


# ---------------------------------------------------------------------------
# conversion
# ---------------------------------------------------------------------------
def test_poland_monthly_in_eur_is_not_the_pln_figure() -> None:
    """The exact case from the failing run."""
    annual, currency = annual_for(country_of("Warsaw, Poland"))
    assert currency == "PLN"
    monthly_pln = monthly_from_annual(annual, currency)

    monthly_eur = convert(monthly_pln, "PLN", "EUR")
    assert monthly_eur is not None
    # The defect answered the PLN number into a EUR field. Whatever the rate,
    # the converted figure must be far below it.
    assert monthly_eur < monthly_pln / 2
    # ...and still a plausible European monthly ask, not a rounding artefact.
    assert 800 < monthly_eur < 6000


def test_conversion_is_reversible_within_rounding() -> None:
    there = convert(10_000, "EUR", "PLN")
    assert there is not None
    back = convert(there, "PLN", "EUR")
    assert back is not None
    assert abs(back - 10_000) <= 2


def test_same_currency_is_identity() -> None:
    assert convert(7_500, "PLN", "PLN") == 7_500


# CAD used to be here. It has a rate now, because Canada is a country this
# applicant applies to and its figure has to be convertible like any other.
@pytest.mark.parametrize("code", ["JPY", "SGD", "AUD", "ZAR", "BRL"])
def test_unconvertible_currency_returns_none(code: str) -> None:
    """None is the contract that makes the caller decline instead of guessing.

    A Tokyo role asking "(in JPY)" previously received 2900 -- the default EUR
    monthly figure, worth about 18 EUR once read as yen.
    """
    assert code not in EUR_RATES
    assert convert(3_000, "EUR", code) is None


def test_unknown_currency_code_returns_none() -> None:
    assert convert(3_000, "EUR", "XYZ") is None
    assert convert(3_000, "", "EUR") is None


# ---------------------------------------------------------------------------
# both engines, same answer
# ---------------------------------------------------------------------------
POLAND_EUR = "What is your expected monthly salary (in EUR)?"


def test_easy_apply_converts(tmp_path) -> None:
    import json
    from pathlib import Path

    from app.answer_engine import AnswerEngine, JobContext
    from app.database import Database

    db = Database(tmp_path / "t.db")
    try:
        config = json.loads(Path("config.json").read_text(encoding="utf-8"))
        engine = AnswerEngine(db, config)
        job = JobContext("1", "Systems Engineer", "X", "Warsaw, Poland")
        answer = engine._country_salary(job, annual=False, label=POLAND_EUR)
        assert answer is not None
        assert int(answer) < 4000, "PLN figure leaked into a EUR field"
    finally:
        db.close()


def test_external_converts() -> None:
    from app.external.local_engine.ai.form_agent_v2 import policy_action

    plan = policy_action(
        "SALARY_EXPECTATION",
        options=[],
        facts={},
        applicant={},
        job={"location": "Warsaw, Poland", "title": "Systems Engineer"},
        question=POLAND_EUR,
    )
    assert plan is not None
    assert plan["currency"] == "EUR"
    assert int(plan["value"]) < 4000


def test_external_declines_unconvertible() -> None:
    """Declining is the correct outcome, not a gap to be filled with a guess."""
    from app.external.local_engine.ai.form_agent_v2 import policy_action

    plan = policy_action(
        "SALARY_EXPECTATION",
        options=[],
        facts={},
        applicant={},
        job={"location": "Tokyo, Japan", "title": "Systems Engineer"},
        question="Expected monthly salary (in JPY)",
    )
    assert plan is None


def test_both_engines_agree() -> None:
    """The two paths read the same table; they must not drift apart."""
    import json
    from pathlib import Path

    from app.answer_engine import AnswerEngine, JobContext
    from app.database import Database
    from app.external.local_engine.ai.form_agent_v2 import policy_action

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "t.db")
        try:
            engine = AnswerEngine(
                db, json.loads(Path("config.json").read_text(encoding="utf-8"))
            )
            easy = engine._country_salary(
                JobContext("1", "SE", "X", "Warsaw, Poland"),
                annual=False,
                label=POLAND_EUR,
            )
        finally:
            db.close()

    external = policy_action(
        "SALARY_EXPECTATION",
        options=[],
        facts={},
        applicant={},
        job={"location": "Warsaw, Poland", "title": "SE"},
        question=POLAND_EUR,
    )
    assert external is not None
    assert int(easy) == int(external["value"])
