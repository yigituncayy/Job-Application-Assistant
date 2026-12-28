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

import re


#: Press ledger per job. On the adapter it died with every recovery round:
#: Slalom's "Continue" was pressed six times (3 + a new adapter + 3) into the
#: same unchanged validation errors.
_PRESSES: dict[str, tuple[tuple, int]] = {}
#: What the page complained about before the first press of the current button.
_COMPLAINTS: dict[str, str] = {}


def _complaint(page: Any) -> str:
    """The error text the page shows now, "" when none (or unreadable)."""
    if page is None:
        return ""
    from ...probe import eval_deep

    said = eval_deep(page, r"""() => {
      const E = window.__EAA, S = E.surface();
      // Red text that asks for something is an error too: TalentAlly's "Please
      // select at least one group." (text-red-600) was reported as a CAPTCHA.
      const red = el => !el.matches('[class*="text-red" i],[class*="text-danger" i]') || el.matches('[role="alert"],[class*="error" i]')
        || /\b(?:please (?:select|choose|enter|provide|fill|complete|upload)|is required|required field|invalid|must (?:be|contain))\b/i.test(el.innerText || '');
      return E.deepQueryAll('[role="alert"],[class*="error" i],[class*="invalid-feedback" i],[class*="text-red" i],[class*="text-danger" i]')
        .filter(el => E.live(el, 0, 0, S) && red(el))
        // A box that HOLDS the questions is not a message about them: Dayforce
        // wraps the form in "form-error-icon" and announces the page title in
        // an alert; a finished page's Next was refused twice (2026-12-25).
        .filter(el => !el.querySelector('input:not([type=hidden]),select,textarea,[role="combobox"]') && !/route-announcer/.test(el.id))
        .map(el => String(el.innerText || '').replace(/\s+/g, ' ').trim()).filter(t => t.length > 3)
        // A status line is no complaint: Oracle's "The form Address form
        // loaded" | "Saved" refused the Submit of a finished form (Stantec).
        .filter(t => !/^(?:the form .{0,60} loaded|.{0,40}\b(?:saved|loaded|uploaded|success(?:ful(?:ly)?)?))\.?$/i.test(t))
        .join('|').slice(0, 800);
    }""", default="")
    return str(said or "")


_PHONE_REFUSED = re.compile(
    r"(?i)\b(?:invalid|not (?:a )?valid|valid)\b[^|]{0,30}\b(?:phone|mobile|telephone)|"
    r"\b(?:phone|mobile|telephone)\b[^|]{0,40}\b(?:invalid|not valid|format)|"
    r"\bnot match the pattern \(?[9x#]{3}\b")
_PHONE_TRIES: dict[str, int] = {}


def phone_format_retried(adapter: Any, label: str) -> bool:
    """The page refuses the number's notation: write the next one and press again."""
    if not _PHONE_REFUSED.search(_complaint(getattr(adapter, "page", None))):
        return False
    job = str(getattr(getattr(adapter, "job", None), "job_id", "") or id(adapter))
    attempt = _PHONE_TRIES.get(job, 0)
    if attempt >= 3:
        return False
    _PHONE_TRIES[job] = attempt + 1
    if not adapter.form.rewrite_refused_phone(attempt):
        return False
    # This press is the new notation's first; the old error still on screen is
    # not its answer, so the same error after it refuses the next one at once.
    _PRESSES.pop(job, None)
    adapter.form.extract_fields()
    repeated_click(adapter, label)
    _COMPLAINTS[job] = ""
    return True


def sent_with_last_press(adapter) -> str:
    """The label of this run's own sending press over a filled form, or "".

    Pitch N Hire's "Save & Apply" closes the window and the advert then says
    "Applied": this run's application was filed as an old one (2026-12-26).
    """
    job = str(getattr(getattr(adapter, "job", None), "job_id", "") or id(adapter))
    key = (_PRESSES.get(job) or (None, 0))[0]
    if not key:
        return ""
    _url, labels, label = key
    filled = sum(1 for item in labels if str(item).rpartition("=")[2].strip())
    return label if filled >= 3 and re.search(r"\b(?:apply|submit|send)\b", label) else ""


def repeated_click(adapter, label: str, limit: int = 2) -> bool:
    """Has this button already been pressed `limit` times on this very page?

    A press that changes nothing is not progress. itjobs.pt's login "ENTRAR"
    was pressed nine times on one URL (each one a login attempt against the
    applicant's account), Pauwels' in-page "Apply now" six times. The page is
    the URL without its fragment, its questions AND their values, plus the
    label: a press after a real change is a new press; any other press resets.

    THE SITE ANSWERED THE FIRST PRESS WITH AN ERROR and nothing was changed
    since: the same press gets the same answer (Cpl's Submit took 31 s each
    time, three times, 2026-12-12). It is refused at once.
    """
    from .page_loop import _TRACKING_RX

    url = _TRACKING_RX.sub("", str(getattr(getattr(adapter, "page", None), "url", "") or "").split("#", 1)[0])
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
    said = _complaint(getattr(adapter, "page", None))
    if count == 1:
        _COMPLAINTS[job] = said
    elif said and _PHONE_REFUSED.search(said) and _PHONE_TRIES.get(job, 0) < 3:
        # Not a loop yet: the caller writes the number's next notation.
        limit = 1
    elif said and said != _COMPLAINTS.get(job, ""):
        print(f"      [LOOP] '{str(label)[:40]}' zaten basıldı, site hata gösterdi ve hiçbir şey değişmedi: {said[:300]}")
        limit = 1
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
