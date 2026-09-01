"""The rules that decide when to stop asking models.

Both behaviours here were defects observed in one production run: a model that
omitted `confidence` had its usable answer discarded and triggered a duplicate
call, and the resulting extra traffic produced the rate limits that then broke
unrelated calls.
"""

import pytest

from app.external.local_engine.ai.escalation import (
    CallBudget,
    accept,
    read_confidence,
)


def test_absent_confidence_is_none_not_zero():
    """The distinction the whole fix rests on."""
    assert read_confidence({"page_type": "landing"}) is None
    assert read_confidence({"confidence": 0.0}) == 0.0
    assert read_confidence({"confidence": None}) is None
    assert read_confidence({"confidence": ""}) is None


@pytest.mark.parametrize("raw, expected", [
    (0.99, 0.99), ("0.62", 0.62), (1, 1.0), (5, 1.0), (-3, 0.0),
])
def test_confidence_is_parsed_and_clamped(raw, expected):
    assert read_confidence({"confidence": raw}) == expected


def test_garbage_confidence_is_none():
    assert read_confidence({"confidence": "very sure"}) is None
    assert read_confidence(None) is None
    assert read_confidence("not a dict") is None


def test_unstated_confidence_accepts_a_complete_answer():
    """The captured failure: 'Apply Now' decided, no confidence, discarded."""
    assert accept(None, 0.78) is True


def test_unstated_confidence_still_rejects_an_incomplete_answer():
    assert accept(None, 0.78, answer_is_complete=False) is False


def test_explicit_low_confidence_is_still_rejected():
    """Silence is not doubt, but stated doubt must still count."""
    assert accept(0.10, 0.62) is False
    assert accept(0.0, 0.62) is False


def test_explicit_high_confidence_is_accepted():
    assert accept(0.99, 0.62) is True
    assert accept(0.62, 0.62) is True


def test_budget_bounds_the_cascade():
    budget = CallBudget()
    assert not budget.exhausted
    budget.spend()
    assert not budget.exhausted, "the primary call alone must not exhaust it"
    budget.spend()
    assert budget.exhausted, "a primary and one escalation is the documented policy"


def test_budget_minimum_is_one_call():
    assert CallBudget(0).max_calls == 1
    assert CallBudget(-5).max_calls == 1
