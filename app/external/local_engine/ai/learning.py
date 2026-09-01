"""Verified learning: root cause, prevention decision, rule creation.

Everything here runs AFTER a recovery has been verified by ProgressVerifier.
Nothing is learned from a model's assertion alone - the evidence is what the
page actually did.

Two rules shape the whole module:

* **Classification is deterministic first.** The trigger type, the local
  exception, the action that actually worked and the progress evidence decide
  the root cause. The model's ``root_cause_hint`` is a tie-breaker, already
  sanitized to the known enum, and never a novel category.
* **Learn the mapping, never the value.** A verified relocation question yields
  "this phrase means WILLING_TO_RELOCATE", never "the answer is Yes". The
  answer stays a per-applicant fact resolved at fill time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .knowledge import KnowledgeStore
from .memory import AIRepairMemory
from .progress import ProgressEvidence, ProgressStrength
from .types import (
    NON_LEARNABLE_ROOT_CAUSES,
    IncidentRecord,
    PatchCandidate,
    PatchStatus,
    PreventionKind,
    RootCause,
    RuleStatus,
)
from .... import obs


#: Triggers that map straight onto a root cause without further evidence.
_TRIGGER_ROOT_CAUSE: dict[str, RootCause] = {
    "security_checkpoint": RootCause.SECURITY_MANUAL,
    "network_error": RootCause.NETWORK_TRANSIENT,
    "db_bad_answer": RootCause.DB_BAD_ANSWER,
    "unknown_question": RootCause.QUESTION_INTENT_UNKNOWN,
    "submission_unconfirmed": RootCause.SUBMISSION_STATE_UNKNOWN,
}

#: The action that actually produced progress is strong evidence of why the
#: deterministic engine failed.
_ACTION_ROOT_CAUSE: dict[str, RootCause] = {
    "select_option": RootCause.OPTION_SYNONYM_UNKNOWN,
    "press_key": RootCause.AUTOCOMPLETE_PROTOCOL,
    "visual_click": RootCause.CUSTOM_COMPONENT,
    "wait": RootCause.TIMING_RACE,
    "scroll": RootCause.CUSTOM_COMPONENT,
}


@dataclass(slots=True)
class LearningOutcome:
    """What was learned, if anything. Never raises into the application."""

    root_cause: RootCause | None = None
    prevention: PreventionKind = PreventionKind.NO_CHANGE
    repair_id: str = ""
    knowledge_id: str = ""
    override_id: str = ""
    patch_candidate_id: str = ""
    incident_id: str = ""
    notes: list[str] = field(default_factory=list)
    persisted: bool = False

    def describe(self) -> str:
        cause = self.root_cause.value if self.root_cause else "UNCLASSIFIED"
        return f"root_cause={cause} prevention={self.prevention.value}"


def classify_root_cause(
    *,
    trigger: str,
    evidence: ProgressEvidence | None,
    solving_action: str = "",
    exception_name: str = "",
    model_hint: str = "",
    had_validation_error: bool = False,
    non_latin_locale: bool = False,
) -> RootCause:
    """Deterministic classification. The model hint is the last input consulted."""
    direct = _TRIGGER_ROOT_CAUSE.get(trigger)
    if direct is not None:
        return direct

    lowered = (exception_name or "").casefold()
    if "timeout" in lowered:
        return RootCause.TIMING_RACE
    if "detach" in lowered or "staleelement" in lowered:
        return RootCause.SELECTOR_DRIFT

    signals = " ".join(evidence.signals) if evidence else ""
    if "stage changed" in signals:
        return RootCause.ATS_STAGE_UNKNOWN
    if "field accepted" in signals and solving_action == "select_option":
        return RootCause.OPTION_SYNONYM_UNKNOWN
    if "field accepted" in signals and solving_action == "press_key":
        return RootCause.AUTOCOMPLETE_PROTOCOL
    if had_validation_error and "validation" in signals:
        return RootCause.VALIDATION_PATTERN_UNKNOWN

    by_action = _ACTION_ROOT_CAUSE.get(solving_action)
    if by_action is not None:
        return by_action

    if non_latin_locale:
        return RootCause.LANGUAGE_UNKNOWN

    # Sanitized hint only; an unknown value arrives as "" and is ignored.
    if model_hint:
        try:
            return RootCause(model_hint)
        except ValueError as _obs_exc:
            obs.swallowed(_obs_exc, "classify_root_cause")
    return RootCause.UNKNOWN_STRUCTURAL


#: Preferred prevention per root cause. Ordered by the spec's priority:
#: data/knowledge fix, then reusable repair, then override, then ATS rule.
_PREVENTION_BY_CAUSE: dict[RootCause, PreventionKind] = {
    RootCause.LANGUAGE_UNKNOWN: PreventionKind.KNOWLEDGE_RULE,
    RootCause.QUESTION_INTENT_UNKNOWN: PreventionKind.KNOWLEDGE_RULE,
    RootCause.OPTION_SYNONYM_UNKNOWN: PreventionKind.KNOWLEDGE_RULE,
    RootCause.VALIDATION_PATTERN_UNKNOWN: PreventionKind.KNOWLEDGE_RULE,
    RootCause.PROFILE_MAPPING: PreventionKind.KNOWLEDGE_RULE,
    RootCause.DB_BAD_ANSWER: PreventionKind.ANSWER_OVERRIDE,
    RootCause.AUTOCOMPLETE_PROTOCOL: PreventionKind.REPAIR_MEMORY,
    RootCause.CUSTOM_COMPONENT: PreventionKind.REPAIR_MEMORY,
    RootCause.TIMING_RACE: PreventionKind.REPAIR_MEMORY,
    RootCause.OVERLAY_MODAL: PreventionKind.REPAIR_MEMORY,
    RootCause.FORM_ASSOCIATION: PreventionKind.REPAIR_MEMORY,
    RootCause.ATS_STAGE_UNKNOWN: PreventionKind.ATS_RULE,
    RootCause.SELECTOR_DRIFT: PreventionKind.CODE_PATCH_CANDIDATE,
    RootCause.SUBMISSION_STATE_UNKNOWN: PreventionKind.CODE_PATCH_CANDIDATE,
    RootCause.UNKNOWN_STRUCTURAL: PreventionKind.CODE_PATCH_CANDIDATE,
    RootCause.NETWORK_TRANSIENT: PreventionKind.NO_CHANGE,
    RootCause.SECURITY_MANUAL: PreventionKind.NO_CHANGE,
}


def decide_prevention(
    root_cause: RootCause,
    *,
    evidence: ProgressEvidence | None,
    has_intent_candidate: bool = False,
    has_option_candidate: bool = False,
    has_override_candidate: bool = False,
    has_repair_plan: bool = False,
) -> PreventionKind:
    """Choose one prevention, degrading to what is actually available.

    Weak progress evidence never produces a persistent rule: a lone structural
    twitch is not proof that a fix generalizes.
    """
    if root_cause in NON_LEARNABLE_ROOT_CAUSES:
        return PreventionKind.NO_CHANGE
    if evidence is None or not evidence.progressed:
        return PreventionKind.NO_CHANGE
    if evidence.strength is not ProgressStrength.STRONG:
        return PreventionKind.NO_CHANGE

    preferred = _PREVENTION_BY_CAUSE.get(root_cause, PreventionKind.NO_CHANGE)

    if preferred is PreventionKind.KNOWLEDGE_RULE and not (
        has_intent_candidate or has_option_candidate
    ):
        preferred = (
            PreventionKind.REPAIR_MEMORY
            if has_repair_plan
            else PreventionKind.NO_CHANGE
        )
    if preferred is PreventionKind.ANSWER_OVERRIDE and not has_override_candidate:
        preferred = (
            PreventionKind.REPAIR_MEMORY
            if has_repair_plan
            else PreventionKind.NO_CHANGE
        )
    if preferred in (PreventionKind.REPAIR_MEMORY, PreventionKind.ATS_RULE) and not (
        has_repair_plan
    ):
        preferred = PreventionKind.NO_CHANGE
    return preferred


class LearningEngine:
    """Turns one verified incident into reusable local knowledge.

    Every public method swallows persistence errors: a learning failure must
    never break an application that already succeeded (spec section 21).
    """

    def __init__(
        self,
        memory: AIRepairMemory,
        knowledge: KnowledgeStore,
        *,
        enabled: bool = True,
        repair_memory: bool = True,
        knowledge_rules: bool = True,
        answer_overrides: bool = True,
        logger=print,
    ) -> None:
        self.memory = memory
        self.knowledge = knowledge
        self.enabled = enabled
        self.repair_memory = repair_memory
        self.knowledge_rules = knowledge_rules
        self.answer_overrides = answer_overrides
        self.log = logger

    # -- incident persistence ---------------------------------------------

    def open_incident(self, record: IncidentRecord) -> str:
        try:
            return self.memory.create_incident(record)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[LEARN] incident open failed: {type(exc).__name__}")
            return ""

    def close_incident(self, record: IncidentRecord) -> bool:
        try:
            self.memory.finalize_incident(record)
            return True
        except Exception as exc:  # noqa: BLE001
            self.log(f"[LEARN] incident close failed: {type(exc).__name__}")
            return False

    # -- main entry --------------------------------------------------------

    def learn(
        self,
        *,
        record: IncidentRecord,
        evidence: ProgressEvidence | None,
        trigger: str,
        solving_action: str = "",
        exception_name: str = "",
        model_hint: str = "",
        repair_plan: list[dict[str, Any]] | None = None,
        intent_candidate: dict[str, Any] | None = None,
        option_candidate: dict[str, Any] | None = None,
        override_candidate: dict[str, Any] | None = None,
        had_validation_error: bool = False,
    ) -> LearningOutcome:
        outcome = LearningOutcome(incident_id=record.incident_id)
        if not self.enabled:
            outcome.notes.append("learning disabled")
            return outcome

        try:
            root_cause = classify_root_cause(
                trigger=trigger,
                evidence=evidence,
                solving_action=solving_action,
                exception_name=exception_name,
                model_hint=model_hint,
                had_validation_error=had_validation_error,
            )
            outcome.root_cause = root_cause

            prevention = decide_prevention(
                root_cause,
                evidence=evidence,
                has_intent_candidate=bool(intent_candidate),
                has_option_candidate=bool(option_candidate),
                has_override_candidate=bool(override_candidate),
                has_repair_plan=bool(repair_plan),
            )
            outcome.prevention = prevention

            if prevention is PreventionKind.KNOWLEDGE_RULE:
                self._learn_knowledge(
                    outcome, record, intent_candidate, option_candidate
                )
            elif prevention is PreventionKind.REPAIR_MEMORY:
                self._learn_repair(outcome, record, repair_plan)
            elif prevention is PreventionKind.ATS_RULE:
                self._learn_repair(outcome, record, repair_plan, ats_scoped=True)
            elif prevention is PreventionKind.ANSWER_OVERRIDE:
                self._learn_override(outcome, record, override_candidate)
            elif prevention is PreventionKind.CODE_PATCH_CANDIDATE:
                # Stage 5 territory: RECORD only. No planner, no diff, no edit.
                self._record_patch_candidate(outcome, record, root_cause)

            record.root_cause = root_cause
            record.prevention_kind = prevention
            record.linked_repair_id = outcome.repair_id
            record.linked_knowledge_id = outcome.knowledge_id
            record.linked_patch_id = outcome.patch_candidate_id
            outcome.persisted = True
        except Exception as exc:  # noqa: BLE001
            # Learning is best-effort. The page fix already happened.
            outcome.notes.append(f"learning failed: {type(exc).__name__}")
            self.log(f"[LEARN] failed: {type(exc).__name__}: {exc}")
        return outcome

    # -- individual preventions -------------------------------------------

    def _learn_knowledge(
        self,
        outcome: LearningOutcome,
        record: IncidentRecord,
        intent: dict[str, Any] | None,
        option: dict[str, Any] | None,
    ) -> None:
        if not self.knowledge_rules:
            outcome.notes.append("knowledge learning disabled")
            return

        if intent:
            rule_id = self.knowledge.propose_intent_rule(
                label=str(intent.get("label") or ""),
                canonical_intent=str(intent.get("canonical_intent") or ""),
                locale=str(intent.get("locale") or ""),
                # Scope narrowly first (spec section 22). Widening happens
                # only after repeated success elsewhere.
                host_scope=record.host,
                ats_scope=record.ats,
                entity_slot=str(intent.get("entity_slot") or ""),
                entity_value=str(intent.get("entity_value") or ""),
                confidence=float(intent.get("confidence") or 0.0),
                source_incident_id=record.incident_id,
            )
            if rule_id:
                # Verified because the FORM accepted the resulting answer, not
                # because a model said so.
                self.knowledge.verify(rule_id)
                outcome.knowledge_id = rule_id
                self.log(
                    f"[LEARN] knowledge intent rule -> "
                    f"{intent.get('canonical_intent')} scope={record.host}"
                )
                return
            outcome.notes.append("intent phrase too generic to learn safely")

        if option:
            rule_id = self.knowledge.propose_option_rule(
                option_map=dict(option.get("option_map") or {}),
                options=list(option.get("options") or []),
                locale=str(option.get("locale") or ""),
                host_scope=record.host,
                ats_scope=record.ats,
                confidence=float(option.get("confidence") or 0.0),
                source_incident_id=record.incident_id,
            )
            if rule_id:
                self.knowledge.verify(rule_id)
                outcome.knowledge_id = rule_id
                self.log(f"[LEARN] knowledge option alias scope={record.host}")
                return
            outcome.notes.append("option alias not present in observed options")

    def _learn_repair(
        self,
        outcome: LearningOutcome,
        record: IncidentRecord,
        plan: list[dict[str, Any]] | None,
        *,
        ats_scoped: bool = False,
    ) -> None:
        if not self.repair_memory or not plan:
            outcome.notes.append("no repair plan to store")
            return
        repair_id = self.memory.upsert_repair(
            structural_fingerprint=record.structural_fingerprint,
            action_plan=plan,
            host_scope="" if ats_scoped else record.host,
            ats_scope=record.ats,
            stage_scope=record.stage,
            status=RuleStatus.VERIFIED,
            source_incident_id=record.incident_id,
        )
        outcome.repair_id = repair_id
        self.memory.record_repair_run(
            repair_id,
            progressed=True,
            incident_id=record.incident_id,
            detail="verified at creation",
        )
        self.log(
            f"[LEARN] repair rule stored scope="
            f"{record.ats if ats_scoped else record.host}"
        )

    def _learn_override(
        self,
        outcome: LearningOutcome,
        record: IncidentRecord,
        candidate: dict[str, Any] | None,
    ) -> None:
        if not self.answer_overrides or not candidate:
            outcome.notes.append("no override candidate")
            return
        override_id = str(candidate.get("override_id") or "")
        if override_id:
            # Created pending earlier in the flow; runtime evidence promotes it.
            self.memory.set_override_status(override_id, RuleStatus.VERIFIED)
        else:
            override_id = self.memory.propose_override(
                canonical_question_key=str(
                    candidate.get("canonical_question_key") or ""
                ),
                proposed_answer=str(candidate.get("answer") or ""),
                previous_answer=str(candidate.get("previous_answer") or ""),
                host_scope=record.host,
                ats_scope=record.ats,
                field_kind=str(candidate.get("field_kind") or ""),
                options_signature=str(candidate.get("options_signature") or ""),
                confidence=float(candidate.get("confidence") or 0.0),
                source_incident_id=record.incident_id,
            )
            self.memory.set_override_status(override_id, RuleStatus.VERIFIED)
        outcome.override_id = override_id
        self.log(f"[LEARN] answer override verified for {record.host}")

    def _record_patch_candidate(
        self,
        outcome: LearningOutcome,
        record: IncidentRecord,
        root_cause: RootCause,
    ) -> None:
        """Record only. Stage 5 owns planning, staging and promotion."""
        invariant_map = {
            RootCause.AUTOCOMPLETE_PROTOCOL: "A valid autocomplete selection must commit an accepted value and allow deterministic automation to continue.",
            RootCause.SELECTOR_DRIFT: "The deterministic adapter must locate the intended current control without relying on stale or ambiguous selectors.",
            RootCause.ATS_STAGE_UNKNOWN: "The ATS adapter must classify the current application stage deterministically.",
            RootCause.FORM_ASSOCIATION: "Each observed field must stay associated with its real form/control scope.",
            RootCause.CUSTOM_COMPONENT: "Supported custom controls must expose a deterministic interaction path.",
            RootCause.VALIDATION_PATTERN_UNKNOWN: "Accepted field values must clear or correctly classify validation state.",
        }
        evidence = [
            f"trigger={record.trigger_reason}",
            f"error={record.original_error[:300]}",
            f"progress={record.progress_outcome[:300]}",
            f"actions={record.actions_attempted[:8]}",
        ]
        candidate = PatchCandidate(
            root_cause=root_cause,
            incident_ids=[record.incident_id],
            structural_fingerprints=[record.structural_fingerprint],
            status=PatchStatus.CANDIDATE,
            gate_summary="pending_analysis",
            host_scope=record.host,
            ats_scope=record.ats,
            stage_scope=record.stage,
            code_version=record.code_version,
            expected_invariant=invariant_map.get(root_cause, "Deterministic External automation should handle the verified structural state without AI."),
            actual_behavior=f"{record.original_error[:500]} | recovered={record.recovered} progress={record.progress_outcome[:500]}",
            evidence_json=__import__("json").dumps(evidence, ensure_ascii=False),
        )
        outcome.patch_candidate_id = self.memory.save_patch_candidate(candidate)
        outcome.notes.append("structural incident recorded for Stage 5")
        self.log(
            f"[LEARN] structural candidate recorded ({root_cause.value}); "
            "no source change made"
        )

    # -- rule quality ------------------------------------------------------

    def penalize_repair(self, repair_id: str, incident_id: str = "") -> None:
        """A replayed repair that did not work. Auto-quarantines after N."""
        try:
            self.memory.record_repair_run(
                repair_id,
                progressed=False,
                incident_id=incident_id,
                detail="replay produced no verified progress",
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[LEARN] repair penalty failed: {type(exc).__name__}")

    def penalize_knowledge(self, knowledge_id: str) -> None:
        try:
            self.knowledge.reject(knowledge_id)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[LEARN] knowledge penalty failed: {type(exc).__name__}")

    def rollback_override(self, override_id: str) -> None:
        try:
            self.memory.set_override_status(override_id, RuleStatus.ROLLED_BACK)
            self.log("[LEARN] override rolled back after failed verification")
        except Exception as exc:  # noqa: BLE001
            self.log(f"[LEARN] override rollback failed: {type(exc).__name__}")
