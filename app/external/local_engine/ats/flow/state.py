"""What is on screen right now, read once per step.

WHY THIS EXISTS.

The run loop used to compute its picture of the page inline, in pieces, in the
middle of the control flow: a structural probe here, a mixed-surface probe two
screens later, a raw locator count inside a hydration wait, a starter scan at
the top and a different starter scan four hundred lines down.  Each of those
was a separate pass over a live DOM that could change between them, and no two
readers agreed on what "the page" was.

One observation per step, one object, one place to ask "what am I looking at".
Phases read it; they do not re-derive it.  When a phase changes the page it
says so, the step restarts, and a fresh observation is taken -- which is the
only honest way to work a DOM that re-renders under you.

Nothing here clicks, waits or repairs.  Observation only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from ...probe import (
    control_census,
    mixed_application_surface,
    scan_application_starters,
)


@dataclass
class PageState:
    """One step's reading of the live application surface."""

    #: 1-based step number within this application.
    step: int
    #: The URL at observation time.
    url: str

    # ---- structural census, deep DOM (see probe/census.py) ----------------
    fields: int = 0
    markers: int = 0
    strong_markers: int = 0
    files: int = 0
    passwords: int = 0
    transitions: int = 0
    shadow_fields: int = 0
    account_words: bool = False
    mixed_surface: bool = False

    # ---- facts the run loop carries across steps -------------------------
    #: An entry action was clicked for this step.
    starter_clicked: bool = False
    #: A qualified application form has been processed at least once.
    form_started: bool = False
    #: A final Submit has already been attempted.
    submitted_once: bool = False

    #: Set by the phase that owns the page once AI has classified it.
    supervisor: dict[str, Any] = field(default_factory=dict)

    #: The adapter, for the lazy scans below. Never used to mutate the page.
    _adapter: Any = None

    # ------------------------------------------------------------------
    # Verdicts
    # ------------------------------------------------------------------

    @property
    def account_gate(self) -> bool:
        """Password controls AND account wording, and no application beside them.

        A password box on a page that also shows resume, address or salary is a
        combined registration+application surface (SuccessFactors does this),
        and handing the whole page to AccountFlow there loses the application.
        """
        return self.passwords > 0 and self.account_words and not self.mixed_surface

    @property
    def form_is_ready(self) -> bool:
        """Is there enough structural proof to fill this page without asking AI?

        Deliberately strict about WHAT counts as proof and deliberately cheap:
        this decides whether a network page-classification request is needed at
        all, and on a healthy form it must not be.
        """
        if self.account_gate:
            return False
        if self.fields < 2:
            return False
        if self.strong_markers >= 1 or self.files >= 1:
            return True
        # A later step can hold only custom questions, with no name/e-mail/CV
        # semantics of its own. Two application-shaped controls, or three
        # controls beside a real Next/Submit, is local proof enough -- but only
        # after step 1, where the same shape is what a landing page looks like.
        if self.step > 1 and self.markers >= 2:
            return True
        return self.step > 1 and self.fields >= 3 and self.transitions >= 1

    @property
    def why(self) -> str:
        """One line for the log: what the page looked like and what it decided."""
        return (
            f"fields={self.fields} strong={self.strong_markers} "
            f"markers={self.markers} files={self.files} "
            f"transitions={self.transitions} shadow={self.shadow_fields} "
            f"account_gate={self.account_gate} form_ready={self.form_is_ready}"
        )

    # ------------------------------------------------------------------
    # Lazy scans
    # ------------------------------------------------------------------
    #
    # These cost a DOM pass and write a temporary attribute, so they are paid
    # for only by the phases that actually need them -- the entry phase asks,
    # a healthy form step never does.

    @cached_property
    def entry_scan(self) -> list[dict[str, Any]]:
        """Every apply-shaped control on the page, ranked, with its verdict."""
        if self._adapter is None:
            return []
        return scan_application_starters(self._adapter.page)

    @property
    def refused_entries(self) -> list[dict[str, Any]]:
        """Apply-shaped controls that must not be pressed, and why."""
        return [row for row in self.entry_scan if row["refused"]]


def observe(
    adapter: Any,
    *,
    step: int,
    starter_clicked: bool = False,
    form_started: bool = False,
    submitted_once: bool = False,
) -> PageState:
    """Read the live page once.  Never raises: a blind step is not a dead run."""
    census = control_census(adapter.page)
    return PageState(
        step=int(step),
        url=str(getattr(adapter.page, "url", "") or ""),
        fields=int(census["field_count"]),
        markers=int(census["application_markers"]),
        strong_markers=int(census["strong_application_markers"]),
        files=int(census["file_count"]),
        passwords=int(census["password_count"]),
        transitions=int(census["transition_actions"]),
        shadow_fields=int(census["shadow_fields"]),
        account_words=bool(census["account_gate"]),
        mixed_surface=mixed_application_surface(adapter.page),
        starter_clicked=bool(starter_clicked),
        form_started=bool(form_started),
        submitted_once=bool(submitted_once),
        _adapter=adapter,
    )
