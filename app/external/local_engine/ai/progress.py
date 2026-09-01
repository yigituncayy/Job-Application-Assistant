"""Deterministic progress verification. Spec section 13.

The single most important rule in the whole subsystem lives here: a browser
operation that did not raise is NOT recovery. ``ExecutionResult.executed`` means
the click happened; it says nothing about whether the application moved.

Progress therefore requires positive evidence from comparing two observations.
Several weak signals are deliberately rejected because each of them fires on
pages that have not progressed at all:

* body text churn (timestamps, counters, rotating copy)
* random selector/class mutation
* a screenshot hash change
* "the click did not throw"
* a value typed into a field that validation still rejects

The autocomplete acceptance token is a supporting signal only; it can move for
reasons other than real acceptance, so it never carries a verdict alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .types import ProgressFingerprint, RecoveryObservation


class ProgressStrength(str, Enum):
    NONE = "NONE"
    WEAK = "WEAK"
    STRONG = "STRONG"


@dataclass(slots=True)
class ProgressEvidence:
    progressed: bool = False
    strength: ProgressStrength = ProgressStrength.NONE
    signals: list[str] = field(default_factory=list)
    rejected_signals: list[str] = field(default_factory=list)
    before_fingerprint: ProgressFingerprint = field(
        default_factory=ProgressFingerprint
    )
    after_fingerprint: ProgressFingerprint = field(
        default_factory=ProgressFingerprint
    )

    def describe(self) -> str:
        if not self.progressed:
            return f"no progress ({', '.join(self.rejected_signals) or 'no change'})"
        return f"{self.strength.value}: {', '.join(self.signals)}"


#: Signals sufficient on their own.
_STRONG = "strong"
#: Signals that need corroboration before they count as progress.
_WEAK = "weak"


class ProgressVerifier:
    """Compares two observations and decides whether anything really moved."""

    def __init__(self, *, require_two_weak: bool = True) -> None:
        self.require_two_weak = require_two_weak

    def verify(
        self,
        before: RecoveryObservation,
        after: RecoveryObservation,
        *,
        adapter_can_resume: bool | None = None,
    ) -> ProgressEvidence:
        evidence = ProgressEvidence(
            before_fingerprint=before.fingerprint,
            after_fingerprint=after.fingerprint,
        )
        strong: list[str] = []
        weak: list[str] = []

        # -- strong signals ----------------------------------------------
        if after.fingerprint.url_path != before.fingerprint.url_path:
            strong.append("normalized url path changed")

        if after.stage and after.stage != before.stage:
            strong.append(f"stage changed to {after.stage}")

        before_required = before.fingerprint.unanswered_required
        after_required = after.fingerprint.unanswered_required
        if after_required < before_required:
            strong.append(
                f"unresolved required fields {before_required} -> {after_required}"
            )

        before_errors = set(before.validation_messages)
        after_errors = set(after.validation_messages)
        if before_errors and not after_errors:
            strong.append("all validation errors cleared")
        elif before_errors - after_errors and not (after_errors - before_errors):
            strong.append("validation errors reduced")

        accepted = self._newly_accepted(before, after)
        if accepted:
            strong.append(f"field accepted: {', '.join(accepted)}")

        if adapter_can_resume is True:
            strong.append("adapter reports it can resume")

        # -- weak signals ------------------------------------------------
        if after.fingerprint.error_signature != before.fingerprint.error_signature:
            if not strong:
                weak.append("validation shape changed")

        if after.fingerprint.body_hash != before.fingerprint.body_hash:
            weak.append("field/action structure changed")

        if after.fingerprint.state_signature != before.fingerprint.state_signature:
            # Includes the acceptance token. Supporting evidence only.
            weak.append("field state signature changed")

        before_actions = {a.text for a in before.actions}
        after_actions = {a.text for a in after.actions}
        if after_actions - before_actions:
            weak.append("new actions available")

        # -- rejected signals --------------------------------------------
        if after_errors - before_errors:
            evidence.rejected_signals.append("new validation errors appeared")
        if (
            after.fingerprint.as_tuple() == before.fingerprint.as_tuple()
        ):
            evidence.rejected_signals.append("fingerprint identical")
        if self._still_rejected(after):
            evidence.rejected_signals.append(
                "value present but still rejected by validation"
            )

        # -- verdict ------------------------------------------------------
        if strong:
            evidence.progressed = True
            evidence.strength = ProgressStrength.STRONG
            evidence.signals = strong + weak
            return evidence

        if weak and (len(weak) >= 2 or not self.require_two_weak):
            # Never on the strength of a lone structural twitch.
            if not self._still_rejected(after):
                evidence.progressed = True
                evidence.strength = ProgressStrength.WEAK
                evidence.signals = weak
                return evidence

        evidence.progressed = False
        evidence.strength = ProgressStrength.NONE
        evidence.signals = weak
        if not evidence.rejected_signals:
            evidence.rejected_signals.append("no qualifying signal")
        return evidence

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _newly_accepted(
        before: RecoveryObservation, after: RecoveryObservation
    ) -> list[str]:
        """Fields that went from rejected/unaccepted to accepted and valid.

        Matched on normalized label rather than ephemeral id, because ids are
        reassigned on every observation.
        """
        previous = {
            item.normalized_label: item
            for item in before.fields
            if item.normalized_label
        }
        moved: list[str] = []
        for item in after.fields:
            old = previous.get(item.normalized_label)
            if old is None:
                continue
            was_bad = (not old.accepted) or (not old.valid) or bool(
                old.validation_error
            )
            now_good = item.accepted and item.valid and not item.validation_error
            if was_bad and now_good:
                moved.append(item.normalized_label[:40])
        return moved

    @staticmethod
    def _still_rejected(after: RecoveryObservation) -> bool:
        """A non-empty field that validation still refuses is not progress."""
        return any(
            item.value_summary and (not item.valid or item.validation_error)
            for item in after.fields
        )
