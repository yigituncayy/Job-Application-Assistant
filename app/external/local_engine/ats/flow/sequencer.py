"""One step of an application, decided by the page rather than by an order.

WHAT THIS REPLACES.

``run()`` was a 1072-line loop whose shape was the flow: an entry click nested
inside a step-1 test, a classification nested inside a "not obvious" test, a
fill nested below both, and a submit at the bottom of it all.  Every page had to
be expressed as a path through that nesting, so a page that did not fit -- a
form that is already open, a chooser modal, a registration wall above the
application -- was handled by adding another condition inside somebody else's
branch.  That is why an edit anywhere in it could reach anything else.

WHAT IT IS NOW.

A list of phases.  Each one answers ``applies(run)`` from the observed page and
owns exactly one situation.  The step walks the list and stops at the first
phase that says the page changed or that the application is finished.  Adding a
new kind of page means adding a module and a line here -- not a branch inside
the fill, or the entry, or the submit.

The order in the list is real and it is an order of AUTHORITY, not of time:

* what is on screen is established before anything is pressed;
* a page that is already finished is recognised before anything is spent on it;
* the deterministic verdict is asserted before AI is asked;
* nothing is filled before the page is agreed to be a form;
* nothing is pressed before the rendered page is agreed to be complete.

Two things happen outside the list, in ``run_step`` itself, because they are
not situations: the surface guard, which decides whether this is even the
application any more, and the observation, which is what the phases then read.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..... import obs
from ... import trace
from ...exceptions import ManualCheckpoint
from ...probe.lazy_regions import load_deferred_regions
from . import (
    account_gate,
    action,
    confirmation,
    coverage,
    entry,
    fill,
    hard_gate,
    hydration,
    page_loop,
    submit,
    supervisor,
    surface_guard,
    tax_survey,
    transition,
)
from .outcome import PhaseResult, carry_on, is_terminal


@dataclass(frozen=True)
class Phase:
    """One situation a page can be in, and what to do about it."""

    name: str
    applies: Callable[[Any], bool]
    execute: Callable[[Any], Any]


#: Read this list to know what the engine can do to a page, in what order, and
#: on what evidence. It is the whole control flow.
PHASES: tuple[Phase, ...] = (
    # An application that is already finished must be recognised before a
    # single request is spent looking for a button on it.
    Phase("confirmation", confirmation.applies, confirmation.execute),
    # The click opened a chooser, not the form.
    Phase("entry.choice_dialog", entry.applies_choice_dialog, entry.resolve_choice_dialog),
    # A voluntary tax survey lies over the application.
    Phase("tax_survey", tax_survey.applies, tax_survey.execute),
    # Assert the structural verdict, or pay for a classification.
    Phase("supervisor", supervisor.applies, supervisor.execute),
    # A landing CTA outranks questions that were already in the DOM below it.
    Phase("entry.reveal", entry.applies_reveal, entry.reveal_same_page_form),
    # Registration wall, or a form with a password box on it.
    Phase("account_gate", account_gate.applies, account_gate.execute),
    # Still not an application: move to one, or hand over the tab.
    Phase("entry.gate", entry.applies_gate, entry.require_entry),
    # Build this step's field queue, waking lazy widgets if it is empty.
    Phase("hydration", hydration.applies, hydration.execute),
    # Answer it.
    Phase("fill", fill.applies, fill.execute),
    # Is every question actually answered?
    Phase("coverage", coverage.applies, coverage.execute),
    # What does the RENDERED page still refuse?
    Phase("hard_gate", hard_gate.applies, hard_gate.execute),
    # Which control moves this page forward.
    Phase("action", action.applies, action.execute),
    # Is pressing it a next step, or the end of the application.
    Phase("transition", transition.applies, transition.execute),
    # Press it, and find out what happened.
    Phase("submit", submit.applies, submit.execute),
)


def run_step(run: Any) -> Any:
    """Work one step. Returns a SubmissionResult, or a PhaseResult to continue."""
    timeline: list[tuple[str, float]] = []
    began = time.perf_counter()
    try:
        return _run_step(run, timeline)
    finally:
        if trace.enabled():
            _report_step(run, timeline, time.perf_counter() - began)
        else:
            run.review_wait_s = 0.0


def _report_step(run: Any, timeline: list[tuple[str, float]], total: float) -> None:
    """One line per step: where its seconds went, phase by phase.

    The fill loop says which FIELD was slow ([FIELD-TIME]); this says which
    PART of the step was: an entry click that sat 23 s, an account gate, the
    fill, the transition wait.
    """
    review = float(getattr(run, "review_wait_s", 0.0) or 0.0)
    run.review_wait_s = 0.0
    if review:
        timeline = [(name, sec - review if name == "submit" else sec) for name, sec in timeline]
        timeline.append(("review(operatör)", review))
        total -= review
    parts = " | ".join(f"{name} {sec:.1f}" for name, sec in timeline if sec >= 0.1)
    print(f"      [STEP-TIME] adım {int(run.step)}: {total:.1f}s" + (f" | {parts}" if parts else ""))
    try:
        host = str(run.adapter.page.url or "").split("/")[2]
    except Exception:  # noqa: BLE001
        host = ""
    obs.event(
        "step.timing", step=int(run.step), ms=int(total * 1000), host=host,
        phases={name: int(sec * 1000) for name, sec in timeline},
    )


def _run_step(run: Any, timeline: list[tuple[str, float]]) -> Any:
    def timed(name: str, fn: Callable[[], Any]) -> Any:
        t0 = time.perf_counter()
        try:
            return fn()
        finally:
            timeline.append((name, time.perf_counter() - t0))

    # A step boundary is the one place every application passes through, so a
    # pause pressed anywhere -- including inside a network call no phase can
    # interrupt -- is honored here at the latest, before anything is pressed.
    run.adapter.check_cancelled()
    # A NAVIGATION THAT FAILED IS NOT A PAGE. Chrome's own error document
    # has no form and no button; every phase looked for one and the job spun
    # (Sogeti sign-in link -> chrome-error). Step back to where we were.
    if str(getattr(run.adapter.page, "url", "") or "").startswith("chrome-error://"):
        # AN ADDRESS THAT DOES NOT EXIST IS THE SITE'S OUTAGE. iCIMS lost the
        # names of its tenants: Apply led to the same dead page four times in
        # 100 s (2026-12-27). The second time the job is left to rest.
        try:
            dead = bool(re.search(r"ERR_NAME_NOT_RESOLVED|DNS_PROBE_|DNS address could not be found",
                                  str(run.adapter.page.evaluate("() => document.documentElement.innerText || ''") or "")))
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "sequencer.chrome_error_text")
            dead = False
        if dead:
            # Kept on the tab: every recovery builds a new adapter.
            tab, job = run.adapter.page, str(getattr(getattr(run.adapter, "account_flow", None), "job_url", "") or "")
            seen_job, times = getattr(tab, "_eaa_dead_address", ("", 0))
            times = times + 1 if seen_job == job else 1
            tab._eaa_dead_address = (job, times)
            if times >= 2:
                raise ManualCheckpoint(
                    "Başvuru sitesinin adresi şu an yok (DNS); site ayağa kalkınca denenecek.",
                    code="site_unreachable", recoverable=False,
                )
        print("      [PAGE-ERROR] tarayıcı hata sayfası; geri dönülüyor")
        try:
            run.adapter.page.go_back(timeout=15_000)
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "sequencer.chrome_error_back")
        # Back onto a POST result is Chrome's "Confirm Form Resubmission"
        # (ERR_CACHE_MISS), another error page; and the safe URL may itself
        # be the error page. The posting's own link always loads (KUKA
        # SuccessFactors after a failed password reset, 2026-12-21).
        for target in (run.safe_url, str(getattr(getattr(run.adapter, "account_flow", None), "job_url", "") or "")):
            if not str(getattr(run.adapter.page, "url", "") or "").startswith("chrome-error://"):
                break
            if not target or target.startswith("chrome-error://"):
                continue
            try:
                run.adapter.page.goto(target, wait_until="domcontentloaded", timeout=30_000)
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "sequencer.chrome_error_goto")
    guard = timed("guard", lambda: surface_guard.execute(run))
    if guard.stops_step:
        return guard

    # THE PAGE, NOT THE BUTTON, SAYS WHETHER THIS IS PROGRESS: a state that
    # opens a step for the fourth time is a loop, whatever was pressed on it.
    timed("loop", lambda: page_loop.check(run.adapter))

    # The entry click happens BEFORE the observation on purpose: on the common
    # landing page it is the fastest useful thing that can be done, and the
    # page worth observing is the one it opens.
    timed("entry", lambda: entry.open_from_landing(run))

    # A frame that loads only when scrolled to is part of THIS page. Read
    # before it arrives, Teamtailor's page was an employee-login box and a
    # Submit button (probe/lazy_regions.py).
    lazy = timed("lazy", lambda: load_deferred_regions(run.adapter.page))
    if lazy:
        print(f"      [HYDRATION] {lazy} geç yüklenen bölge kaydırılıp yüklendi")
        obs.event("form.lazy_region_loaded", regions=lazy, step=int(run.step))

    started = time.perf_counter()
    timed("observe", run.reobserve)
    # React paints the application shell before its fields hydrate, so a click
    # that DID open the form can still be observed as an empty page. Give the
    # DOM a bounded local window before paying for a network classification.
    if run.starter_clicked and not run.state.form_is_ready:
        timed("hydrate", lambda: hydration.wait_for_form_shell(run))
    if run.starter_clicked:
        print(
            f"[PERF] post-starter structural probe: "
            f"{int((time.perf_counter() - started) * 1000)}ms "
            f"{run.state.why} passwords={run.state.passwords}"
        )

    for phase in PHASES:
        if not phase.applies(run):
            continue
        outcome = timed(phase.name, lambda phase=phase: phase.execute(run))
        if is_terminal(outcome):
            return outcome
        if outcome.stops_step:
            if outcome.note:
                print(f"      [{phase.name}] {outcome.note}")
            return outcome
    return carry_on()
