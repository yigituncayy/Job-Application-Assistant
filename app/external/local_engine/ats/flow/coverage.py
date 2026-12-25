"""Is every question on this page actually answered?

Two ledgers and one AI request, in that order.

``application_coverage_issues`` is the live coverage ledger: what the page
still shows as unanswered after the ordered pass.  A page-level AI analysis is
spent ONLY when that ledger is non-empty -- on a healthy form the audit is
skipped entirely, which is what removed the old
pre_transition -> validation_repair -> final_preflight request storm.

Legal state is re-checked after the audit because a consent can be committed by
a modal button rather than by the checkbox the extractor sees, and because some
frameworks reveal their mandatory acknowledgement only once the rest of the
form is complete.

Nothing here presses anything. It decides whether the page is answerable, and
hands a still-unanswered page to the applicant by name.
"""

from __future__ import annotations

import re

from typing import Any

from ...exceptions import ManualCheckpoint
from .outcome import PhaseResult, carry_on

NAME = "coverage"


def applies(run: Any) -> bool:
    return run.form_is_open


def execute(run: Any) -> PhaseResult:
    adapter = run.adapter
    # V92 SINGLE LIVE FORM MAP. Deterministic/profile-backed fields are
    # already handled. Spend one page-level AI analysis only when the
    # live coverage ledger still contains a real unanswered question.
    # This keeps AI authority for unknown widgets while eliminating the
    # old pre_transition -> validation_repair -> final_preflight storm.
    # The ordered pass's last write can still be mid-remount here (a whole
    # screening-question list remounts on SmartRecruiters when ANY one of
    # its selects is answered): reading the DOM the instant the pass ends
    # caught the just-answered last field or two still showing blank,
    # declared them unanswered, and spent a recovery round that could never
    # find anything different to fix. Give the page one settle tick first.
    adapter.page.wait_for_timeout(200)
    adapter.form._close_stray_select_panel()
    false_claims = adapter.form.correct_self_identification()
    if false_claims:
        raise ManualCheckpoint(
            "Kayda aykırı beyan düzeltilemedi: " + ", ".join(false_claims[:3]),
            code="false_self_identification", recoverable=False,
        )
    coverage_issues = adapter.form.application_coverage_issues()
    if coverage_issues:
        print(
            "      [FORM-COVERAGE] AI analysis required for: "
            + ", ".join(coverage_issues[:8])
        )
        run.preflight = adapter.ai_preflight_state("coverage_repair")
    else:
        run.preflight = {
            "ready": True,
            "skipped": True,
            "coverage_clean": True,
            "repairs": 0,
            "confidence": 1.0,
        }
        print("      [FORM-COVERAGE] clean; duplicate page-level AI audit skipped")
    if run.preflight.get("manual_security"):
        raise ManualCheckpoint(
            str(run.preflight.get("reason") or "AI preflight security checkpoint"),
            code="security_checkpoint", recoverable=False,
        )
    if int(run.preflight.get("repairs") or 0):
        print(
            f"      [AI-AUTOPILOT] coverage repaired={run.preflight.get('repairs')} "
            f"ready={run.preflight.get('ready')}"
        )
        adapter.mark_progress()
        adapter.page.wait_for_timeout(80)

    # Legal state may be committed by a modal button rather than the
    # visible checkbox itself. Close/verify it before the final map.
    privacy_repaired = adapter.form.accept_privacy_dialog()
    repaired_legal = adapter.form.accept_required_consents()
    if privacy_repaired or repaired_legal:
        print(
            "      ✓ legal state repaired after coverage analysis: "
            f"dialog={privacy_repaired} consent={repaired_legal}"
        )
        adapter.mark_progress()
        adapter.page.wait_for_timeout(80)

    adapter.form._close_stray_select_panel()
    required = adapter.form.required_unanswered()
    coverage_issues = adapter.form.application_coverage_issues()
    if required or coverage_issues:
        labels = [field.label for field in required]
        labels.extend(coverage_issues)
        labels = list(dict.fromkeys(x for x in labels if x))
        # A RECORDED ANSWER IS THE PERSON'S. Bihr (Teamtailor) asked "Permitir
        # acceso a la cámara y el micrófono" for a video question; no retry
        # can answer it, and the job looped until its budget ran out.
        video_rx = re.compile(
            r"(?i)\b(c[aá]mara|camera|kamera|micr[oó]fono|microphone|mikrofon|microfone|webcam|"
            r"record (?:a |your )?video|video (?:answer|response|question|interview)|grabar (?:un )?v[ií]deo|"
            r"video aufnehmen|vid[ée]o enregistr)",
        )
        if any(video_rx.search(str(x)) for x in labels):
            raise ManualCheckpoint(
                "Video/kamera cevabı istiyor; otomatik cevaplanamaz: "
                + ", ".join(x for x in labels if video_rx.search(str(x)))[:200],
                code="video_answer_required", recoverable=False,
            )
        # THE SITE ALREADY KNOWS THIS E-MAIL. Avature (UniCredit) clears both
        # password boxes and says "There are people with this information in
        # the system": signing in is the way on, not a fourth fill.
        from .submit import _sign_in_if_account_exists
        from .outcome import restart

        if _sign_in_if_account_exists(adapter):
            return restart("hesap zaten vardı; giriş yapıldı, form yeniden okunacak")
        raise ManualCheckpoint(
            "Next/Submit bloke edildi; cevaplanmamış başvuru alanları: "
            + ", ".join(labels[:10]),
            code="application_questions_remaining",
        )

    # The single coverage audit is also the final audit for this exact
    # DOM state. Never ask a second provider to re-analyse identical
    # inputs immediately before the transition.
    run.final_audit = dict(run.preflight)
    run.final_audit["reused_coverage_map"] = True
    # FINAL CONSENT GATE. Some ATS frameworks create or reveal their
    # mandatory privacy acknowledgement only at the bottom of the form,
    # after other fields/audits have completed. Sweep once more directly
    # before finding Submit so a custom hidden-input/span checkbox cannot
    # strand an otherwise complete application.
    final_privacy = adapter.form.accept_privacy_dialog()
    final_consents = adapter.form.accept_required_consents()
    if final_privacy:
        print(f"      ✓ final privacy dialog accepted: {final_privacy}")
        adapter.mark_progress()
    if final_consents:
        print(f"      ✓ final required consent accepted: {final_consents}")
        adapter.mark_progress()
        # Do NOT immediately trust a second full extractor snapshot
        # after a checkbox click. React/Vue wrappers can be stale for a
        # render tick. The extractor-independent HARD DOM gate below is
        # the authoritative final state check.
        adapter.page.wait_for_timeout(80)

    return carry_on()
