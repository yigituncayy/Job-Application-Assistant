"""The application flow: one module per situation a page can be in.

An application is not a pipeline.  Some sites open on the form; some need an
Apply click; some answer that click with a chooser modal; some put a
registration wall above the questions; some reveal the form in place without
navigating.  Expressing that as a fixed sequence is what produced a
1072-line ``run()`` in which every new page shape became another condition
nested inside somebody else's branch.

Here the page decides.  Each phase declares ``applies(run)`` and owns exactly
one situation; :mod:`sequencer` walks them and stops at the first one that
changes the page or finishes the application.

    state.py        what is on screen, read once per step
    context.py      what the run carries between phases and across steps
    outcome.py      the three things a phase may say
    sequencer.py    the phase list -- read this first

    surface_guard   is this still the application, and is it safe to read
    confirmation    a finished application often looks like nothing at all
    entry           advert -> form: the CTA, the chooser, the dead end
    supervisor      what kind of page is this, when structure does not say
    account_gate    registration wall, or a form with a password box on it
    hydration       waiting for a form that is on its way
    fill            answering the page, and the things that are not questions
    coverage        is every question actually answered
    hard_gate       what does the RENDERED page still refuse
    action          which control moves this page forward
    transition      next step, or the end of the application
    submit          pressing it, and finding out what happened

Phases never import each other.  They share the run context and nothing else,
so a change to one cannot reach another except through data that is named.
"""

from __future__ import annotations

from .context import ApplicationRun
from .outcome import Decision, PhaseResult, carry_on, is_terminal, restart
from .sequencer import PHASES, Phase, run_step
from .state import PageState, observe

__all__ = [
    "PHASES",
    "ApplicationRun",
    "Decision",
    "PageState",
    "Phase",
    "PhaseResult",
    "carry_on",
    "is_terminal",
    "observe",
    "restart",
    "run_step",
]
