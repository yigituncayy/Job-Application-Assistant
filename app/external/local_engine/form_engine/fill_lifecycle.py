"""Preparation and bounded completion work around the ordered field cursor.

These functions never choose a pending answer. They return control to the
cursor whenever they change the page, preserving the existing operation order.
Counters belong to one fill pass, not to the engine's application lifetime.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .... import applicant, obs
from ..models import DetectedField
from .parsed_skills import drop_unrecorded_tags

if TYPE_CHECKING:
    from .engine import FormEngine


@dataclass
class CompletionState:
    section_expand_passes: int = 0
    progressive_scroll_passes: int = 0
    fallback_rescue_passes: int = 0
    dial_rechecked: bool = False


def prepare_fill_pass(
    engine: FormEngine, initial_fields: list[DetectedField] | None,
) -> tuple[int, list[DetectedField] | None]:
    """Return the document count and the still-valid initial observation."""
    filled = 0
    # A file-preview dialog left open makes the whole form inert.
    try:
        if engine._finish_upload_dialog():
            initial_fields = None
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "prepare_fill_pass.upload_dialog")
    drop_unrecorded_tags(engine, json.dumps(
        [getattr(engine, "profile_data", None) or {}, applicant.profile(), applicant.knowledge()], ensure_ascii=False, default=str))
    # A SELECT PANEL LEFT OPEN OWNS THE PAGE. Angular Material's overlay
    # backdrop swallowed every click and the next list read the open panel's
    # rows (Sanofi: Degree offered "Field of Study"). Close it first.
    if engine._close_stray_select_panel():
        initial_fields = None
    # V63 STRICT SEQUENTIAL MODE.  Do not bulk-fill contacts/profile/free-text
    # before the ordered cursor starts: those prepasses were the reason a
    # lower field could visibly change while a question above it was still
    # unresolved.  Only clear impossible cross-field corruption up front.
    try:
        cleared = engine._clear_obvious_semantic_corruption()
        if cleared:
            print(f"      [SEMANTIC-GUARD] cleared={cleared} cross-wired value(s)")
            initial_fields = None
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "fill_visible_form")
    try:
        employment_cleared = engine._clear_stale_current_employment_values()
        if employment_cleared:
            print(f"      [EMPLOYMENT-GUARD] cleared stale current-employment value(s)={employment_cleared}")
            # Existing operation receipts came from the stale values we just
            # invalidated. Recompute ordered operations from the live DOM.
            engine._completed_operations.clear()
            engine._deferred_operations.clear()
            initial_fields = None
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "fill_visible_form")

    # DOCUMENTS FIRST. A form's first job is its CV and cover letter: the
    # ATS parses the CV into the fields below, and an upload deferred to
    # the end is the one failure that wastes a completed application.
    try:
        documents = int(engine.documents_first_pass(initial_fields) or 0)
        documents += int(engine.select_profile_attachments() or 0)
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "fill_visible_form.documents_first")
        documents = 0
    if documents:
        filled += documents
        # The CV may have prefilled half the page; read it again.
        initial_fields = None
    # Whether or not a document went up: a text-only window with a lone OK
    # covers Next and every box behind it.
    try:
        engine._close_parse_notice()
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "fill_visible_form.parse_notice")

    # Bulk AI answers are intentionally disabled in strict sequential mode.
    # The model used opaque ids and could cross-wire a salary into a honeypot
    # or a surname into Email.  Every unresolved semantic question is now
    # resolved field-by-field at the cursor position and verified before the
    # engine moves lower.
    if not engine._batch_done:
        engine._batch_done = True
        engine._batch_answers = {}
        print("      [ORDERED] strict field-by-field mode; AI batch disabled")
        print("      [FORM-AGENT] global observation + sequential execution; batch answers disabled")

    return filled, initial_fields


def reveal_or_rescue(
    engine: FormEngine, fields: list[DetectedField], state: CompletionState,
) -> bool:
    """Return True only when the ordered cursor must observe the page again."""
    # Repeatable profile collections are part of the same form, not
    # a page transition.  Mount the next configured language row
    # only after every currently visible row is valid, then rescan
    # from DOM order 0.  This covers RecruitCRM-style "+" editors
    # without a site-specific adapter or an AI call.
    try:
        if engine._expand_repeatable_language_row(fields):
            return True
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "fill_visible_form")

    # Some ATSs only mount lower application questions after the
    # user scrolls the same page (lazy/virtualized forms). Preserve
    # strict order: reveal at most one lower viewport, rescan, and
    # only then run fallback rescues/return.
    # Scrolling reveals nothing when the remaining fields sit inside
    # a collapsed accordion, so open those first. Bounded by its own
    # pass counter: each expansion mounts new controls, and the loop
    # must go back through the ordered cursor rather than expanding
    # everything up front.
    if state.section_expand_passes < 4:
        expanded = engine._expand_collapsed_sections()
        if int(expanded.get("clicked") or 0):
            state.section_expand_passes += 1
            engine.page.wait_for_timeout(320)
            engine._invalidate_dom_generation("collapsed section expanded")
            return True

    # A route chooser/job description with no controls is not a
    # lazy form. Let the adapter find Apply/Continue first.
    if fields and state.progressive_scroll_passes < 8:
        try:
            reveal = engine._progressive_reveal_more_fields()
        except Exception:
            reveal = {"moved": False}
        if bool(reveal.get("moved")):
            state.progressive_scroll_passes += 1
            print(
                f"      [ORDERED-SCROLL] reveal pass={state.progressive_scroll_passes} "
                f"container={reveal.get('container','page')} "
                f"pos={reveal.get('position','')}"
            )
            engine.page.wait_for_timeout(120)
            return True

    # Only after the strict ordered queue is exhausted may the old
    # DOM rescue bridges look for controls the extractor genuinely
    # could not represent.  This preserves V59/V61 compatibility
    # without letting bulk prepasses jump over visible questions.
    if state.fallback_rescue_passes < 2:
        state.fallback_rescue_passes += 1
        rescued = 0
        try:
            rescued += int(engine._rescue_core_contact_fields() or 0)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form")
        try:
            rescued += int(engine._rescue_profile_identity_fields() or 0)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form")
        try:
            rescued += int(engine._rescue_resume_upload_widgets() or 0)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form")
        try:
            rescued += int(engine._rescue_application_free_text_fields() or 0)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form")
        if rescued:
            print(f"      [ORDERED-FALLBACK] rescued={rescued}; DOM yeniden taranıyor")
            engine.page.wait_for_timeout(80)
            return True
    return False

