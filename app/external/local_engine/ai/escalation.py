from __future__ import annotations

"""When to stop asking models.

Two defects, both visible in a single production run, both costing quota and
producing the rate limits that then break unrelated calls:

1. **A missing confidence was read as zero confidence.** Every gate in
   ``runtime.py`` was written ``float(data.get("confidence") or 0.0)``. A model
   that returns a complete, correct answer without volunteering a
   ``confidence`` field therefore scored 0.0 and failed a ``>= 0.62`` gate. The
   captured log shows exactly that::

       [AI-SUPERVISOR] state=landing action=click_apply target='Apply Now' conf=0.00
       [AI-SUPERVISOR] state=landing action=click_apply target='Apply Now' conf=0.99

   Two models, one second apart, same page, same verdict. The first answer was
   usable and was thrown away because a field was absent. Silence about
   confidence is not a claim of no confidence.

2. **The cascade was unbounded in practice.** Each call site hard-codes the
   same eight roles and only leaves the loop on success, so one weak answer
   walks the entire provider list. ``router.py`` documents the intended policy
   -- "FAST then at most one of VISION or HEAVY. There is no unbounded retry
   cascade" -- but these loops never consult the router.

The two compound: an absent field forces an escalation, the escalation burns a
provider, the provider rate-limits, and the next genuine call fails.
"""

from typing import Any

#: How many provider calls one decision may cost, matching the escalation
#: policy router.py already documents: a primary and at most one escalation.
DEFAULT_MAX_CALLS = 2


def read_confidence(payload: Any, key: str = "confidence") -> float | None:
    """The model's stated confidence, or ``None`` when it stated none.

    ``None`` and ``0.0`` are different answers and must not collapse: the first
    means "did not say", the second means "said it is unsure". Only the second
    is evidence for escalating.
    """
    if not isinstance(payload, dict):
        return None
    if key not in payload:
        return None
    raw = payload.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value:  # NaN
        return None
    return max(0.0, min(1.0, value))


def accept(
    confidence: float | None,
    threshold: float,
    *,
    answer_is_complete: bool = True,
) -> bool:
    """Whether this answer is good enough to stop asking further models.

    An unstated confidence is accepted when the answer is otherwise complete,
    because the alternative -- discarding a usable answer over a missing
    optional field -- is what produced the duplicate calls. An explicit low
    confidence is still rejected: that is the model telling us something.
    """
    if not answer_is_complete:
        return False
    if confidence is None:
        return True
    return confidence >= threshold


class CallBudget:
    """Bounds how many providers one decision may consult.

    The loops this replaces iterate a fixed eight-role list and leave only on
    success, so a run of weak answers costs eight calls. Exhausting the budget
    is not an error: the best answer seen so far is used, which is strictly
    better than the previous behaviour of continuing until something scored
    above the gate.
    """

    def __init__(self, max_calls: int = DEFAULT_MAX_CALLS) -> None:
        self.max_calls = max(1, int(max_calls))
        self.used = 0

    def spend(self) -> None:
        self.used += 1

    @property
    def exhausted(self) -> bool:
        return self.used >= self.max_calls

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"CallBudget({self.used}/{self.max_calls})"
