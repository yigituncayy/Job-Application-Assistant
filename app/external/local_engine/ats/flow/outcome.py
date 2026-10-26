"""What a phase can say when it is done.

Three answers, and no fourth:

* ``carry_on()``   -- this phase did not own the page; try the next one.
* ``restart()``    -- the page CHANGED. Everything observed before this moment
  is stale, so the step ends here and the next one begins with a fresh
  observation. This is the honest answer after any click, and the reason the
  loop re-reads instead of continuing with locators taken before the click.
* a ``SubmissionResult`` -- the application reached a terminal result. Returned
  as itself rather than wrapped, so a phase moved out of the old loop keeps its
  ``return SubmissionResult(...)`` statements exactly as they were written and
  verified.

A phase may also raise :class:`ManualCheckpoint`, which is neither a decision
nor an error: it hands the tab to the applicant.
"""

from __future__ import annotations


#: Press ledger per job. On the adapter it died with every recovery round:
#: Slalom's "Continue" was pressed six times (3 + a new adapter + 3) into the
#: same unchanged validation errors.
_PRESSES: dict[str, tuple[tuple, int]] = {}


def repeated_click(adapter, label: str, limit: int = 2) -> bool:
    """Has this button already been pressed `limit` times on this very page?

    A press that changes nothing is not progress. itjobs.pt's login "ENTRAR"
    was pressed nine times on one URL (each one a login attempt against the
    applicant's account), Pauwels' in-page "Apply now" six times. The page is
    the URL without its fragment, its questions AND their values, plus the
    label: a press after a real change is a new press; any other press resets.
    """
    url = str(getattr(getattr(adapter, "page", None), "url", "") or "").split("#", 1)[0]
    # The questions on screen are part of the page: Workday keeps one URL for
    # every step and presses "Save and Continue" on each.
    cached = getattr(getattr(adapter, "form", None), "_extract_cache", None)
    fields = list(cached[1]) if cached else []
    labels = tuple(sorted(f"{f.label or ''}={f.value or ''}" for f in fields))
    key = (url, labels, " ".join(str(label or "").split()).casefold())
    job = str(getattr(getattr(adapter, "job", None), "job_id", "") or id(adapter))
    last, count = _PRESSES.get(job, (None, 0))
    count = count + 1 if last == key else 1
    if len(_PRESSES) > 200:
        _PRESSES.clear()
    _PRESSES[job] = (key, count)
    adapter._last_click_key = key
    adapter._last_click_count = count
    return count > limit


from dataclasses import dataclass
from enum import Enum, auto
from typing import Any


class Decision(Enum):
    CARRY_ON = auto()
    RESTART = auto()


@dataclass(frozen=True)
class PhaseResult:
    decision: Decision
    #: Printed by the sequencer, so a step's path is readable in the log.
    note: str = ""

    @property
    def stops_step(self) -> bool:
        return self.decision is Decision.RESTART


def carry_on() -> PhaseResult:
    return PhaseResult(Decision.CARRY_ON)


def restart(note: str = "") -> PhaseResult:
    return PhaseResult(Decision.RESTART, note=note)


def is_terminal(outcome: Any) -> bool:
    """Did the phase return the application's result rather than a decision?"""
    return outcome is not None and not isinstance(outcome, PhaseResult)
