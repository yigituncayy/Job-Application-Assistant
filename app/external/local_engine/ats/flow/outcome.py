"""What a phase can say when it is done.

Three answers, and no fourth:

* ``carry_on()``  -- this phase did not own the page; try the next one.
* ``restart()``   -- the page CHANGED. Everything observed before this moment
  is stale, so the step ends here and the next one begins with a fresh
  observation. This is the honest answer after any click, and the reason the
  loop re-reads instead of continuing with locators from before the click.
* ``finish()``    -- the application reached a terminal result.

A phase may also raise :class:`ManualCheckpoint`, which is neither a decision
nor an error: it hands the tab to the applicant.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Any


class Decision(Enum):
    CARRY_ON = auto()
    RESTART = auto()
    FINISH = auto()


@dataclass(frozen=True)
class PhaseResult:
    decision: Decision
    result: Any = None
    #: Printed by the sequencer, so a step's path is readable in the log.
    note: str = ""

    @property
    def stops_step(self) -> bool:
        return self.decision is not Decision.CARRY_ON


def carry_on() -> PhaseResult:
    return PhaseResult(Decision.CARRY_ON)


def restart(note: str = "") -> PhaseResult:
    return PhaseResult(Decision.RESTART, note=note)


def finish(result: Any, note: str = "") -> PhaseResult:
    return PhaseResult(Decision.FINISH, result=result, note=note)
