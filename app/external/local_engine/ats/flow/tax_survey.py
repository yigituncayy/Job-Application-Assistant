"""ADP's voluntary tax-credit survey (WOTC), drawn in its own frame.

It lies over the application as a window; its questions were never read and
Next behind it was pressed three times (2026-12-27). It goes on to ask for a
Social Security number, and it offers "Opt Out": that is taken, and the one
question left ("Are you under age 40?") is answered from the birth date.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from ..... import applicant, obs
from .outcome import PhaseResult, carry_on, restart

_BUTTONS = "sdf-button:visible,button:visible,a:visible"


def _survey_frame(page: Any) -> Any:
    for frame in page.frames:
        try:
            if (urlsplit(str(frame.url or "")).hostname or "").casefold() == "tcs.adp.com" and frame.frame_element().is_visible():
                return frame
        except Exception as exc:  # noqa: BLE001 - a frame going away
            obs.swallowed(exc, "tax_survey.frame")
    return None


def applies(run: Any) -> bool:
    return not getattr(run.adapter, "_tax_survey_done", False) and _survey_frame(run.adapter.page) is not None


def answer_in(frame: Any, page: Any, *, submit: bool = True) -> bool:
    def button(words: str, within: Any = None) -> Any:
        return (within or frame).locator(_BUTTONS).filter(has_text=re.compile(rf"^\s*(?:{words})\s*$", re.I))

    finished = button("done")
    # The footer's Opt Out is there before the page above it has said which it is.
    for _ in range(40):
        if finished.count() or frame.get_by_text(re.compile(r"under age 40\?", re.I)).count():
            break
        page.wait_for_timeout(250)
    if finished.count():  # answered on an earlier try
        finished.last.click(timeout=5_000)
        page.wait_for_timeout(2_000)
        return True
    under_40 = applicant.age()
    if under_40 is None:
        return False
    button("opt out").last.click(timeout=8_000)
    page.wait_for_timeout(1_200)
    window = frame.locator("sdf-focus-pane:visible").last
    # The window draws its own buttons in its shadow root.
    window.get_by_role("button", name=re.compile(r"^\s*(?:yes|opt out|confirm|continue|ok)\s*$", re.I)).last.click(timeout=5_000)
    page.wait_for_timeout(3_000)
    said = frame.get_by_text(re.compile(r"under age 40\?", re.I))
    if said.count():
        wanted = "Yes" if under_40 < 40 else "No"
        frame.get_by_role("radio", name=re.compile(rf"^\s*{wanted}\s*$", re.I)).first.click(timeout=5_000)
        page.wait_for_timeout(1_000)
        if frame.get_by_text(re.compile(r"enter your date of birth", re.I)).count():
            # Name and address, already filled, stand above it: mm/dd/yyyy, last box.
            year, month, day = str(applicant.personal("date_of_birth")).split("-")[:3]
            born = frame.locator('input:visible:not([type="radio"]):not([type="checkbox"])').last
            if str(born.input_value() or "").strip():
                return False
            born.click(timeout=3_000)
            born.press_sequentially(f"{month}/{day[:2]}/{year}", delay=40)
            born.press("Tab")
            page.wait_for_timeout(500)
    if submit:
        button("submit").last.click(timeout=5_000)
        page.wait_for_timeout(4_000)
        done = button("done|close|finish")
        if done.count():
            done.last.click(timeout=5_000)
            page.wait_for_timeout(2_000)
        elif button("submit").count():
            obs.event("tax_survey.refused", said=" ".join(frame.locator("body").inner_text().split())[-600:])
            return False
    return True


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    adapter._tax_survey_done = True
    page = adapter.page
    frame = _survey_frame(page)
    try:
        if frame is None or not answer_in(frame, page):
            return carry_on()
        print("      [TAX-SURVEY] isteğe bağlı vergi anketinden çıkıldı (Opt Out)")
        obs.event("tax_survey.opted_out")
        if _survey_frame(page) is not None:  # the window stays until it is closed
            page.locator("sdf-focus-pane:visible").last.get_by_role(
                "button", name=re.compile(r"close|done", re.I)).first.click(timeout=4_000)
            page.wait_for_timeout(1_500)
        return restart("vergi anketi kapatıldı")
    except Exception as exc:  # noqa: BLE001 - the ordinary steps go on
        obs.swallowed(exc, "tax_survey.execute")
        return carry_on()
