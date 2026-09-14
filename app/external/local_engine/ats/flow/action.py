"""Which control moves this page forward, and who is allowed to choose it.

Order is the whole design, and it is an order of DECREASING certainty:

1. the form's own Next/Submit, found structurally -- almost always this;
2. the shared action vocabulary, for a button whose label we know;
3. the success detector, because an actionless page after a submit is a
   confirmation, not a dead end;
4. AI, over the CURRENT observed actions only, with the final Submit gated by
   the clean pre-flight and security/account targets refused inside the
   executor whatever the model says;
5. the page classifier's named target, bound back to a real clickable;
6. nothing -- and then the tab goes to the applicant.

A network request is spent only when the step above it found nothing, so a
healthy form never reaches step 4 at all.
"""

from __future__ import annotations

import time
from typing import Any

from ...action_words import is_non_application
from ...exceptions import ManualCheckpoint
from ...models import SubmissionResult
from .outcome import PhaseResult, carry_on, restart

NAME = "action"


def applies(run: Any) -> bool:
    """Every step needs a way forward, form or not."""
    return True


def execute(run: Any) -> PhaseResult | SubmissionResult:
    adapter = run.adapter

    adapter.check_cancelled()
    action_t0 = time.perf_counter()
    action = adapter._fast_post_form_action()
    fast_action_ms = int((time.perf_counter() - action_t0) * 1000)
    if action is not None:
        print(f"[PERF] post-form action FAST: {fast_action_ms}ms target={adapter._action_label(action)}")
    else:
        action = adapter.find_action()
        action_ms = int((time.perf_counter() - action_t0) * 1000)
        if action_ms >= 250:
            print(f"[PERF] action find fallback: {action_ms}ms")
    if action is not None and is_non_application(adapter._action_label(action)):
        action = None
    if action is None:
        if adapter.success_evidence(submitted=run.submitted_once).confirmed:
            return SubmissionResult("SUBMITTED", "Başarı ekranı doğrulandı.")

        # AI gets real click authority here, but only over CURRENT
        # observed ephemeral DOM actions. Final Submit is gated by the
        # clean pre-flight above; security/account targets stay blocked
        # inside ActionExecutor regardless of model output.
        ai_submit_before = adapter._snapshot() if run.ai_may_submit else None
        ai_click = adapter.ai_click_state(
            "transition", allow_final_submit=run.ai_may_submit
        )
        if ai_click.get("executed"):
            print(
                f"      [AI-CLICK] target={ai_click.get('target') or ai_click.get('action_id')} "
                f"final={bool(ai_click.get('final_submit'))} "
                f"progress={bool(ai_click.get('progressed'))}"
            )
            adapter.mark_progress()
            if ai_click.get("final_submit") and ai_submit_before is not None:
                run.submitted_once = adapter._submission_attempted = True
                evidence = adapter.wait_for_submission_outcome(
                    ai_submit_before,
                    timeout_seconds=float(
                        adapter.config.get("runtime", "post_submit_confirmation_seconds", 24)
                    ),
                )
                if evidence.confirmed:
                    return SubmissionResult(
                        "SUBMITTED",
                        "AI kontrollü Submit sonrası başarı doğrulandı.",
                        confirmation=evidence.confirmation,
                        metadata={
                            "success_score": evidence.score,
                            "success_reasons": evidence.reasons,
                            "ai_click": True,
                        },
                    )
            # Non-final Next/Continue click: rescan the new step rather
            # than running stale deterministic locators from pre-click.
            return restart('AI aksiyonu tıklandı')

        # Only pay for another Page-Supervisor call when deterministic
        # action discovery actually failed.  This preserves AI recovery
        # while removing a network/observation pass from every healthy
        # form step.
        post_supervisor = adapter.supervisor_state()
        post_page_type = str(post_supervisor.get("page_type") or "").casefold()
        post_next_action = str(post_supervisor.get("next_action") or "").casefold()
        # The page supervisor can discover a CAPTCHA only after Submit
        # or after a lazy challenge iframe mounts.  This result owns the
        # current tab: never downgrade it to action_not_found, because
        # that path re-observes/retries while the human is solving it.
        if post_page_type == "security_manual" or post_next_action == "manual_security":
            # Stale challenge copy is still only a hint. A genuine
            # post-submit challenge is raised here; a solved token must
            # not trap the application in a manual-confirmation loop.
            adapter.check_security()
            print(
                "[SECURITY-PROOF] post-submit AI security hint ignored; "
                "deterministic challenge state is clear"
            )
        if post_page_type == "submitted":
            # SmartRecruiters' last button has no label, so its press was not
            # recorded as a submit; /success was then "hint ignored" twice and
            # handed to a human. A started application can be sent that way.
            evidence = adapter.success_evidence(
                submitted=run.submitted_once
                or bool(getattr(adapter, "_application_form_started", False))
            )
            if evidence.confirmed:
                return SubmissionResult(
                    "SUBMITTED",
                    "Başarı ekranı doğrulandı.",
                    confirmation=evidence.confirmation,
                    metadata={"success_score": evidence.score, "success_reasons": evidence.reasons},
                )
            print("[SUBMIT-VERIFY] post-supervisor submitted hint ignored; success evidence yok.")
        target_text = str(post_supervisor.get("target_text") or "").strip()
        if post_next_action in {"click_continue", "click_apply"} and target_text:
            action = adapter.find_supervisor_target_fast(target_text)
        if action is None:
            raise ManualCheckpoint(
                "Güvenilir Apply/Continue/Next/Submit butonu bulunamadı.",
                code="action_not_found",
            )

    run.action = action

    return carry_on()
