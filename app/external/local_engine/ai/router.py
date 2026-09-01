"""Deterministic task -> model routing. Spec sections 8, 15.

Routing is plain code with no model involvement: which model handles a task is
never something a model decides.

Fallback chains are **task-compatible**, not a generic "try everything" list.
Three constraints drive that:

* A vision task may only fall back to another vision-capable model. If none
  exists it degrades to a TEXT-only heavy call using the observation, and the
  screenshot is dropped rather than sent to a model that cannot read it.
* The PROFILE model is text-only and exists to map a question onto an already
  known fact. It is never routed into DOM clicking.
* Escalation is bounded: FAST then at most one of VISION or HEAVY. There is no
  unbounded retry cascade. Compound is the final text reasoning fallback.
"""

from __future__ import annotations

import os

from dataclasses import dataclass, field
from enum import Enum

from .budget import (
    ROLE_CLOUDFLARE,
    ROLE_COMPOUND,
    ROLE_DEEPSEEK,
    ROLE_FAST,
    ROLE_GEMINI,
    ROLE_GEMINI_LITE,
    ROLE_HEAVY,
    ROLE_LOCAL,
    ROLE_PROFILE,
    ROLE_VISION,
    BudgetManager,
)
from .config import AIConfig, ModelConfig


class TaskType(str, Enum):
    DOM_RECOVERY = "DOM_RECOVERY"
    VALIDATION_RECOVERY = "VALIDATION_RECOVERY"
    LANGUAGE_INTENT = "LANGUAGE_INTENT"
    PROFILE_SEMANTIC = "PROFILE_SEMANTIC"
    VISION_RECOVERY = "VISION_RECOVERY"
    HEAVY_RECOVERY = "HEAVY_RECOVERY"


#: Primary role per task, then task-compatible fallbacks in order.
_ROUTE_TABLE: dict[TaskType, tuple[str, ...]] = {
    TaskType.DOM_RECOVERY: (
        ROLE_FAST, ROLE_HEAVY, ROLE_DEEPSEEK, ROLE_GEMINI,
        ROLE_GEMINI_LITE, ROLE_COMPOUND, ROLE_CLOUDFLARE, ROLE_LOCAL,
    ),
    TaskType.VALIDATION_RECOVERY: (
        ROLE_FAST, ROLE_HEAVY, ROLE_DEEPSEEK, ROLE_GEMINI,
        ROLE_GEMINI_LITE, ROLE_COMPOUND, ROLE_CLOUDFLARE, ROLE_LOCAL,
    ),
    # PROFILE is deliberately absent. It is a semantic-only role that cannot
    # emit a browser action, so using it as a generic text fallback for intent
    # classification would produce a decision the executor can never run.
    TaskType.LANGUAGE_INTENT: (
        ROLE_FAST, ROLE_HEAVY, ROLE_DEEPSEEK, ROLE_GEMINI,
        ROLE_GEMINI_LITE, ROLE_COMPOUND, ROLE_CLOUDFLARE, ROLE_LOCAL,
    ),
    # PROFILE has no browser fallback by design: if the semantic model is
    # unavailable the correct answer is manual, never a guessed fill.
    TaskType.PROFILE_SEMANTIC: (ROLE_PROFILE,),
    TaskType.VISION_RECOVERY: (ROLE_VISION, ROLE_GEMINI, ROLE_GEMINI_LITE),
    TaskType.HEAVY_RECOVERY: (
        ROLE_HEAVY, ROLE_DEEPSEEK, ROLE_GEMINI, ROLE_GEMINI_LITE, ROLE_COMPOUND,
        ROLE_CLOUDFLARE, ROLE_LOCAL,
    ),
}

#: Tasks that send an image. Only these may resolve to a vision-capable model.
IMAGE_TASKS = frozenset({TaskType.VISION_RECOVERY})

#: Semantic-only tasks. Their responses never reach ActionExecutor.
SEMANTIC_TASKS = frozenset({TaskType.PROFILE_SEMANTIC})


@dataclass(slots=True)
class Route:
    """A resolved routing decision."""

    task: TaskType
    role: str = ""
    model_key: str = ""
    model: ModelConfig | None = None
    with_image: bool = False
    difficult: bool = False
    denied_reason: str = ""
    degraded_from: str = ""
    #: True for PROFILE-style routes whose response must never be executed.
    semantic_only: bool = False

    @property
    def available(self) -> bool:
        return self.model is not None and not self.denied_reason

    def describe(self) -> str:
        if not self.available:
            return f"{self.task.value}: denied ({self.denied_reason})"
        suffix = f" degraded from {self.degraded_from}" if self.degraded_from else ""
        image = " +image" if self.with_image else ""
        return f"{self.task.value} -> {self.role}/{self.model_key}{image}{suffix}"


@dataclass(slots=True)
class RouterState:
    """Signals the router uses to choose escalation, all deterministic."""

    fast_attempted: bool = False
    last_confidence: float = 1.0
    progressed: bool = False
    visual_ambiguity: bool = False
    parse_failed: bool = False
    #: FAST reported the blocker is a missing applicant fact, not a DOM issue.
    profile_needed: bool = False
    have_known_facts: bool = False
    profile_attempted: bool = False
    #: Whether the most recent provider failure was hard (auth/missing model)
    #: rather than transient. Incident-local; never persisted.
    last_failure_hard: bool = False
    unavailable_roles: set[str] = field(default_factory=set)


class TaskRouter:
    def __init__(self, config: AIConfig, budget: BudgetManager) -> None:
        self.config = config
        self.budget = budget

    # -- model lookup -----------------------------------------------------

    def _model_for_role(self, role: str) -> tuple[str, ModelConfig | None]:
        key = self.config.routing.get(role, "")
        return key, self.config.models.get(key)

    def _usable(
        self, role: str, state: RouterState, *, image: bool, incident_id: str
    ) -> bool:
        if role in state.unavailable_roles:
            return False
        _, model = self._model_for_role(role)
        if model is None or not model.model:
            return False
        # A provider whose API key is not in the environment can only produce
        # an auth failure. Skipping it here costs nothing; calling it costs a
        # round trip per incident until the circuit breaker notices.
        key_env = str(getattr(model, "api_key_env", "") or "")
        if key_env and not os.environ.get(key_env):
            return False
        if image and not model.supports_vision:
            return False
        # Explicit incident id: no safety decision reads implicit current state.
        if self.budget.can_call(role, incident_id) is not None:
            return False
        return True

    # -- resolution -------------------------------------------------------

    def resolve(
        self,
        task: TaskType,
        state: RouterState | None = None,
        *,
        incident_id: str = "",
        difficult: bool = False,
    ) -> Route:
        state = state or RouterState()
        wants_image = task in IMAGE_TASKS
        chain = _ROUTE_TABLE.get(task, (ROLE_FAST,))

        for index, role in enumerate(chain):
            if not self._usable(
                role, state, image=wants_image, incident_id=incident_id
            ):
                continue
            key, model = self._model_for_role(role)
            return Route(
                task=task,
                role=role,
                model_key=key,
                model=model,
                with_image=wants_image,
                difficult=difficult or role in {
                    ROLE_HEAVY, ROLE_GEMINI, ROLE_GEMINI_LITE, ROLE_COMPOUND,
                    ROLE_DEEPSEEK, ROLE_CLOUDFLARE,
                },
                degraded_from=chain[0] if index > 0 else "",
                semantic_only=task in SEMANTIC_TASKS,
            )

        if wants_image:
            # No vision-capable model is usable. Degrade to a TEXT heavy call
            # using the observation. The screenshot is dropped, never sent to a
            # model that cannot read images.
            for role in (
                ROLE_HEAVY, ROLE_DEEPSEEK, ROLE_GEMINI, ROLE_GEMINI_LITE, ROLE_COMPOUND,
                ROLE_CLOUDFLARE, ROLE_LOCAL,
            ):
                if self._usable(
                    role, state, image=False, incident_id=incident_id
                ):
                    key, model = self._model_for_role(role)
                    return Route(
                        task=TaskType.HEAVY_RECOVERY,
                        role=role,
                        model_key=key,
                        model=model,
                        with_image=False,
                        difficult=True,
                        degraded_from=ROLE_VISION,
                    )

        denial = self.budget.can_call(chain[0], incident_id)
        return Route(
            task=task,
            with_image=False,
            denied_reason=(
                denial.reason if denial else "no compatible model configured"
            ),
        )

    # -- escalation -------------------------------------------------------

    def next_after_failure(
        self, state: RouterState, *, incident_id: str = ""
    ) -> TaskType | None:
        """What to try after a FAST attempt did not resolve the incident.

        Returns None when nothing further is justified, which the agent turns
        into a controlled manual/give-up rather than another loop.
        """
        if state.progressed:
            return None

        # A missing applicant fact is a semantic problem. Escalating it to a
        # stronger BROWSER model would just produce a confident guess, so the
        # only correct next step is the semantic route - and only when narrow
        # facts were actually supplied.
        if state.profile_needed and not state.profile_attempted:
            if not state.have_known_facts:
                return None
            if self.budget.can_call(ROLE_PROFILE, incident_id) is None:
                return TaskType.PROFILE_SEMANTIC
            return None

        # A malformed response is a local parse problem, not a page problem.
        # One bounded retry belongs to the provider layer; beyond that the
        # answer is a different, stronger model.
        text_fallback_available = any(
            self._usable(
                role, state, image=False, incident_id=incident_id
            )
            for role in (
                ROLE_HEAVY, ROLE_DEEPSEEK, ROLE_GEMINI, ROLE_GEMINI_LITE,
                ROLE_COMPOUND,
                ROLE_CLOUDFLARE, ROLE_LOCAL,
            )
        )
        # Keep semantic escalation bounded: after one stronger model actually
        # returned a response, do not ask later providers the same question
        # again merely because confidence/progress was low. Provider failures
        # record no semantic call, so Gemini and then Compound remain available
        # for genuine quota/auth/transport fallback.
        incident = self.budget.incident(incident_id)
        # A HTTP 200 with malformed JSON is not a semantic answer.  Blocking
        # every stronger fallback merely because the provider emitted bytes is
        # exactly what made Gemini ``invalid_response`` end in manual mode.
        stronger_response_seen = incident.valid_semantic_responses > 0

        if state.parse_failed:
            return (
                TaskType.HEAVY_RECOVERY
                if text_fallback_available and not stronger_response_seen
                else None
            )

        if state.last_confidence < 0.5:
            return (
                TaskType.HEAVY_RECOVERY
                if text_fallback_available and not stronger_response_seen
                else None
            )

        if state.visual_ambiguity:
            if any(
                self._usable(role, state, image=True, incident_id=incident_id)
                for role in (ROLE_VISION, ROLE_GEMINI, ROLE_GEMINI_LITE)
            ):
                return TaskType.VISION_RECOVERY

        if text_fallback_available and not stronger_response_seen:
            return TaskType.HEAVY_RECOVERY
        return None

    @staticmethod
    def classify(
        *,
        has_validation_error: bool = False,
        needs_profile: bool = False,
        unknown_language: bool = False,
    ) -> TaskType:
        """Initial task type from deterministic incident signals."""
        if needs_profile:
            return TaskType.PROFILE_SEMANTIC
        if unknown_language:
            return TaskType.LANGUAGE_INTENT
        if has_validation_error:
            return TaskType.VALIDATION_RECOVERY
        return TaskType.DOM_RECOVERY
