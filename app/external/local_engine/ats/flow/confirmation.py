"""A finished application often looks like nothing at all.

A successful submit frequently lands on a tiny page with no form and no button.
Read structurally that is indistinguishable from a dead end, and the engine used
to treat it as one: it would call the page classifier, hunt for another Apply,
and report action_not_found on a page that said "Thank you for applying".

So once a submit has been attempted, an actionless page is checked against the
success detector BEFORE anything else is spent on it.
"""

from __future__ import annotations

from typing import Any

from ...models import SubmissionResult
from .outcome import PhaseResult, carry_on

NAME = "confirmation"


def applies(run: Any) -> bool:
    """Only after a submit, and only when the page has stopped looking like a form."""
    return run.submitted_once and not run.state.form_is_ready


def execute(run: Any) -> PhaseResult | SubmissionResult:
    adapter = run.adapter
    # CONFIRMATION HOT PATH:
    # A successful submit often lands on a tiny actionless page.  Do not
    # call Page Supervisor or search for another Apply/Next button first:
    # verify the confirmation deterministically and return immediately.
    # This prevents real success pages (e.g. Applitrak submit.cgi) from
    # being misclassified as action_not_found/manual_required.
    if run.submitted_once and not run.state.form_is_ready:
        early_success = adapter.success_evidence(submitted=run.submitted_once)
        if early_success.confirmed:
            print(
                "[SUBMIT-VERIFY] EARLY SUCCESS — "
                f"score={early_success.score} reasons={early_success.reasons}"
            )
            return SubmissionResult(
                "SUBMITTED",
                "Başarı ekranı aksiyon aramadan önce doğrulandı.",
                confirmation=early_success.confirmation,
                metadata={
                    "success_score": early_success.score,
                    "success_reasons": early_success.reasons,
                    "verification_stage": "pre_supervisor",
                },
            )

    return carry_on()
