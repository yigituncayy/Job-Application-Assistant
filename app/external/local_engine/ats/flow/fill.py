"""Answering the page: the ordered pass, then the things that are not fields.

``fill_visible_form`` is the sole ordered writer and it is deliberately the
only one.  An earlier build ran six independent rescue scans after it, which
was slow and, worse, could rediscover a neighbouring control and overwrite an
answer that had already been verified -- Phone written into Address Line 2 was
the live example.

What follows the ordered pass is everything an applicant also has to do on a
form and that is not a question: accept a data-processing dialog, write a cover
letter into a free-text box, decline marketing, tick the consents the site
requires, and save a work-history row so the page's own Next becomes usable.
Saving a row re-renders the page, so that one ends the step.
"""

from __future__ import annotations

import time
from typing import Any

from .outcome import PhaseResult, carry_on, restart

NAME = "fill"


def applies(run: Any) -> bool:
    """Only a page that is agreed to be a form gets written to."""
    return run.form_is_open


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    # A portal that already holds the applicant's account is signed into
    # before its registration-shaped form is filled (account_registry).
    flow = getattr(adapter, "account_flow", None)
    if flow is not None and flow.sign_in_if_known():
        adapter.mark_progress()
        return restart("kayıtlı hesapla giriş yapıldı; form yeniden okunacak")
    _fill_t0 = time.perf_counter()
    filled = adapter.form.fill_visible_form(initial_fields=run.fields_before)
    fill_ms = int((time.perf_counter()-_fill_t0)*1000)
    if fill_ms >= 250 or run.starter_clicked:
        print(f"[PERF] ordered field fill: {fill_ms}ms filled={filled}")
    # A truthful answer can close the form ("You have to meet these
    # requirements to be able to apply"); stop here instead of fighting the
    # disabled controls it leaves behind.
    adapter.check_location_blocked()

    # V92: fill_visible_form() is the sole ordered writer.  The former
    # broad deterministic preflight repeated six independent rescue
    # scans after that pass.  Besides being slow, it could rediscover a
    # neighbouring/footer control and overwrite an already verified
    # operation (for example Phone -> Address Line 2 or a stepper).
    # Validation below is intentionally read-only; a bounded recovery
    # pass is started only when the live coverage gate proves a gap.

    privacy_dialog = adapter.form.accept_privacy_dialog()
    if privacy_dialog:
        print(f"      ✓ privacy/data-processing dialog accepted: {privacy_dialog}")
        adapter.mark_progress()
    cover_text = adapter.form.fill_cover_letter_textareas()
    adapter.clear_marketing()
    future_opt_ins = adapter.form.accept_future_opportunity_opt_ins()
    if future_opt_ins:
        print(f"      ✓ future-role/talent-pool consent accepted: {future_opt_ins}")
    consent_count = adapter.form.accept_required_consents()
    if consent_count:
        print(f"      ✓ required consent accepted: {consent_count}")
    if filled or privacy_dialog or cover_text or future_opt_ins or consent_count:
        adapter.mark_progress()

    # Legacy ATS history editors require a local Save/Add action before
    # the page-level Next arrow becomes usable. Handle that transition
    # and rescan on the next deterministic step.
    if (
        not getattr(adapter, "history_written_by_the_site", False)
        and adapter.form.handle_structured_history()
    ):
        print("      -> structured work/education history advanced")
        adapter.mark_progress()
        return restart("iş/eğitim geçmişi satırı kaydedildi")

    return carry_on()
