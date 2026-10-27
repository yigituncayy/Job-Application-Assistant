"""Waiting for a form that is on its way, without waiting for one that is not.

A React application is painted before it is filled in.  Read at the wrong
instant a real step has no controls at all, and the two ways to be wrong about
that are both expensive:

* treat an empty shell as a finished page -> the fill writes nothing, the
  coverage gate calls it clean, and Next is pressed on a step whose required
  Country and E-mail never appeared;
* wait on every page just in case -> seconds of dead time on every healthy
  form.

So the waits here are bounded, they end the moment controls appear, and each
one is entered only on the evidence that something IS still coming: a starter
was just clicked, or the classifier called this a form and the extractor
disagrees.
"""

from __future__ import annotations

import re
import time
from typing import Any

from ..... import obs
from .outcome import PhaseResult, carry_on

NAME = "hydration"


def wait_for_form_shell(run: Any) -> Any:
    """Re-observe until the page reads as a form, or the window closes.

    A starter click that really did open the application can still be read as
    an empty page. SmartRecruiters is the slow end of that -- its OneClick form
    arrives seconds after the shell -- so it gets a longer window than a site
    that has already proved fast.

    No fixed sleep: returns the moment controls appear.
    """
    adapter = run.adapter
    deadline = time.monotonic() + (
        6.0 if adapter._host_is_smartrecruiters() else 0.9
    )
    while time.monotonic() < deadline:
        adapter.check_cancelled()
        adapter.page.wait_for_timeout(90)
        fresh = run.reobserve()
        if fresh.fields:
            return fresh
    return run.state


def applies(run: Any) -> bool:
    """Only once the page is agreed to be an application."""
    return run.form_is_open


def execute(run: Any) -> PhaseResult:
    """Build this step's field queue, activating lazy widgets if it is empty."""
    adapter = run.adapter
    # A STEP IS READ ONCE IT STOPS GROWING. UltiPro (Germain) swaps its
    # "Save and continue" view in place: read at once, the next view held
    # only the start-date boxes, the fill wrote nothing, the gate saw no
    # blank, and Submit was reached over five empty required questions.
    if int(getattr(run, "step", 1) or 1) > 1:
        _settle_after_upload(adapter, budget_s=3.0, interval_ms=250)
    # Some ATS pages render the personal-information controls only after
    # a lazy "Upload Resume" widget is activated (or after hydration a
    # moment after navigation).  Handle that before declaring the page
    # actionless.
    adapter.check_cancelled()
    _extract_t0 = time.perf_counter()
    try:
        fields = adapter.form.extract_fields()
    except Exception:
        fields = []
    _extract_ms = int((time.perf_counter() - _extract_t0) * 1000)
    if _extract_ms >= 500:
        print(f"[PERF] initial field extraction: {_extract_ms}ms fields={len(fields)}")

    # Custom lazy uploaders can coexist with visible text fields. If the
    # extractor already found a real resume/CV file control, DO NOT run
    # a second button crawler before ordered filling; the file field will
    # be handled in sequence. This removes a long silent pause on
    # AvePoint/WIZ-style same-page forms with Attach/Dropbox helpers.
    native_resume_ready = any(
        f.kind == "file" and re.search(r"(?:resume|curriculum vitae|\bcv\b|lebenslauf|özgeçmiş|ozgecmis)",
                                       f"{f.label} {f.context_text[:260]}", re.I)
        for f in fields
    )
    if native_resume_ready and not run.resume_probe_done:
        run.resume_probe_done = True
        print("[PERF] proactive resume-widget probe skipped: native resume field already extracted")

    # ONCE PER APPLICATION, NOT ONCE PER ADAPTER. The flag lives on the run,
    # and every recovery round builds a new one: the crawl ran again on later
    # steps with the CV long uploaded. A CV receipt (carried across rounds)
    # or any step after the first ends it.
    receipts = dict(getattr(adapter.form, "_file_upload_receipts", {}) or {})
    if not run.resume_probe_done and (
        int(getattr(run, "step", 1) or 1) > 1
        or any(re.search(r"(?i)resume|\bcv\b|curriculum|lebenslauf", str(k)) for k in receipts)
    ):
        run.resume_probe_done = True

    # Custom lazy uploaders can coexist with visible text fields. V69
    # keeps the fallback probe bounded and only runs it when no native
    # resume field was discovered.
    if not run.resume_probe_done:
        run.resume_probe_done = True
        try:
            resume_before = dict(
                getattr(adapter.form, "_file_upload_receipts", {})
            )
            _resume_probe_t0 = time.perf_counter()
            resume_probe_result = adapter.form.try_resume_upload_via_button()
            _resume_probe_ms = int((time.perf_counter() - _resume_probe_t0) * 1000)
            if _resume_probe_ms >= 500:
                print(f"[PERF] proactive resume-widget probe: {_resume_probe_ms}ms")
            if resume_probe_result:
                resume_after = dict(
                    getattr(adapter.form, "_file_upload_receipts", {})
                )
                if resume_after != resume_before:
                    print("      -> resume upload widget handled (proactive)")
                    adapter.mark_progress()
                    # AN UPLOAD CAN BE A PAGE CHANGE. Adecco's Salesforce board
                    # posts the CV and loads the details form; read at once,
                    # the fill saw the half-gone upload page (0 fields) and the
                    # gate then found six empty required boxes. Wait until the
                    # page has loaded and its controls stop changing.
                    _settle_after_upload(adapter)
                try:
                    _reextract_t0 = time.perf_counter()
                    fields = adapter.form.extract_fields()
                    _reextract_ms = int((time.perf_counter() - _reextract_t0) * 1000)
                    if _reextract_ms >= 500:
                        print(f"[PERF] post-upload field extraction: {_reextract_ms}ms fields={len(fields)}")
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "run")
        except Exception as exc:
            print(f"      ! resume upload widget skipped: {type(exc).__name__}: {exc}")

    if not fields:
        fields = adapter._wait_for_real_form_fields(
            initial_fields=fields,
            after_starter=bool(run.starter_clicked),
        )

    # One final extractor call after adaptive hydration.  Do not fall
    # directly into AI/manual just because the first React paint was
    # an empty shell.
    found = fields or adapter.form.extract_fields()
    # A SKELETON IS NOT A FINISHED FORM.
    #
    # Workday paints My Information as grey placeholders and fills them
    # in a moment later. Extracted at that instant the step has no
    # controls at all, so the fill wrote nothing, the coverage gate
    # called it clean, and Next was pressed on a page whose required
    # Country and Email had never appeared. Zero controls on a step the
    # classifier just called an application form means "not yet", not
    # "nothing to do".
    if not found:
        for _ in range(4):
            adapter.page.wait_for_timeout(900)
            found = adapter.form.extract_fields()
            if found:
                print(
                    f"      [HYDRATION] form geç render oldu; "
                    f"{len(found)} kontrol bulundu"
                )
                obs.event(
                    "form.late_hydration",
                    controls=len(found), step=int(run.step),
                )
                break
    run.fields_before = found
    run.substantive_before = [
        f for f in found
        if f.kind != "hidden" and not re.search(r"cookie|newsletter|marketing", f.label or "", re.I)
    ]
    run.qualified_form = bool(run.substantive_before) and run.form_is_open
    if run.qualified_form:
        run.form_started = adapter._application_form_started = True

    return carry_on()


def _settle_after_upload(adapter, budget_s: float = 8.0, interval_ms: int = 400) -> None:
    """Wait for load + a stable control count after an upload that may navigate."""
    page = adapter.page
    try:
        page.wait_for_load_state("domcontentloaded", timeout=int(budget_s * 1000))
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_settle_after_upload.load")
    deadline = time.monotonic() + budget_s
    last, stable = -1, 0
    while time.monotonic() < deadline and stable < 2:
        try:
            count = int(page.evaluate(
                "() => document.querySelectorAll('input:not([type=hidden]),select,textarea').length"
            ) or 0)
        except Exception:  # noqa: BLE001 - mid-navigation
            count = -1
        stable = stable + 1 if count == last and count >= 0 else 0
        last = count
        page.wait_for_timeout(interval_ms)
