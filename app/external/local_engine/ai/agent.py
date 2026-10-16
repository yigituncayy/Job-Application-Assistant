"""Bounded recovery agent. Spec sections 7, 12, 14, 21.

Orchestrates one incident: observe, route, call, validate, bind, execute,
re-observe, verify. Every loop is bounded by the BudgetManager, so an incident
terminates in a controlled outcome rather than spinning.

Three contracts this module is responsible for holding:

* **The agent binds observation_id, never the model.** The decision schema
  omits it; the agent injects the current id immediately before execution. If
  the page was re-observed in between, the executor refuses the stale action.
* **Executed is not recovered.** Only ProgressVerifier decides recovery, from
  two observations.
* **Non-browser actions are intercepted before the executor.** In Stage 3 an
  answer override becomes a typed proposal; nothing is written to any database.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from .budget import (
    ROLE_COMPOUND, ROLE_FAST, ROLE_GEMINI, ROLE_GEMINI_LITE, ROLE_HEAVY, ROLE_PROFILE,
    ROLE_VISION, BudgetManager,
)
from .executor import ActionExecutor, ExecutionRefused, ExecutionResult, parse_action
from .observer import PageObserver, sanitize_known_facts
from .replay import ReplayStep, describe_action
from .progress import ProgressEvidence, ProgressVerifier
from .prompts import (
    DECISION_JSON_SCHEMA,
    FAST_SYSTEM_PROMPT,
    HEAVY_SYSTEM_PROMPT,
    PROFILE_JSON_SCHEMA,
    PROFILE_SYSTEM_PROMPT,
    ParsedDecision,
    ProfileDecision,
    build_recovery_messages,
    build_vision_messages,
    parse_decision,
    parse_profile_decision,
)
from .provider import (
    OpenAICompatibleProvider,
    ProviderAuthError,
    ProviderError,
    ProviderRateLimited,
    ProviderResult,
    ProviderUnavailable,
)
from .router import Route, RouterState, TaskRouter, TaskType
from .types import ActionType, AIAction, ModelUsage, RecoveryObservation
from .vision import ScreenshotBundle, VisionCapture, VisionUnavailable, should_use_vision


class RecoveryOutcome(str, Enum):
    RECOVERED = "RECOVERED"
    NO_PROGRESS = "NO_PROGRESS"
    MANUAL_REQUIRED = "MANUAL_REQUIRED"
    ESCALATE = "ESCALATE"
    GAVE_UP = "GAVE_UP"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    DISABLED = "DISABLED"


@dataclass(slots=True)
class ProposedAnswerOverride:
    """A semantic proposal. Stage 3 persists nothing; Stage 4 will verify."""

    canonical_question_key: str
    answer: str
    confidence: float = 0.0
    short_reason: str = ""
    incident_id: str = ""
    matched_fact_key: str = ""
    source: str = "browser"


@dataclass(slots=True)
class AttemptRecord:
    role: str = ""
    model: str = ""
    task: str = ""
    action: str = ""
    outcome: str = ""
    confidence: float = 0.0
    latency_ms: int = 0
    #: Semantic replay descriptor captured at execution time, while the
    #: originating observation and registry were still available. None when
    #: the action is not safely learnable.
    replay: ReplayStep | None = None

    def summarize(self) -> str:
        return f"{self.action or 'none'} -> {self.outcome}"


@dataclass(slots=True)
class RecoveryResult:
    """Compact evidence for Stage 4 learning. No chain-of-thought, no history."""

    incident_id: str = ""
    outcome: RecoveryOutcome = RecoveryOutcome.NO_PROGRESS
    task_type: str = ""
    attempts: list[AttemptRecord] = field(default_factory=list)
    models_used: list[str] = field(default_factory=list)
    evidence: ProgressEvidence | None = None
    root_cause_hint: str = ""
    prevention_hint: str = ""
    proposal: ProposedAnswerOverride | None = None
    usage: list[ModelUsage] = field(default_factory=list)
    totals: dict[str, int] = field(default_factory=dict)
    before_summary: dict[str, Any] = field(default_factory=dict)
    after_summary: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def recovered(self) -> bool:
        return self.outcome is RecoveryOutcome.RECOVERED


@dataclass(slots=True)
class IncidentContext:
    """What the deterministic engine knows when it hands over."""

    incident_id: str = ""
    job_id: str = ""
    ats: str = ""
    stage: str = ""
    failure_message: str = ""
    result_code: str = ""
    suspect_stored_answer: bool = False
    unknown_language: bool = False
    needs_profile: bool = False
    known_facts: dict[str, Any] = field(default_factory=dict)
    #: Optional Stage 4 hook: restrict which fact keys are eligible for this
    #: question. None means "all supplied facts, after sanitisation".
    allowed_fact_keys: list[str] | None = None
    recent_events: list[str] = field(default_factory=list)

    def safe_facts(self) -> dict[str, Any]:
        """Sanitized facts. This map is what a model sees AND what a cited
        fact key is validated against, so a removed fact cannot be cited."""
        return sanitize_known_facts(
            self.known_facts, allowed_keys=self.allowed_fact_keys
        )


ProviderFactory = Callable[[str, Any], OpenAICompatibleProvider]
RepairCallback = Callable[[RecoveryObservation], ExecutionResult | None]


class RecoveryAgent:
    """One incident, bounded, offline-testable with fakes."""

    def __init__(
        self,
        observer: PageObserver,
        executor: ActionExecutor,
        router: TaskRouter,
        budget: BudgetManager,
        provider_factory: ProviderFactory,
        *,
        verifier: ProgressVerifier | None = None,
        vision: VisionCapture | None = None,
        repair_callback: RepairCallback | None = None,
        adapter_can_resume: Callable[[], bool] | None = None,
    ) -> None:
        self.observer = observer
        self.executor = executor
        # A hard provider failure (bad_request, auth, missing capability) is a
        # property of the model, not of the incident. RouterState is rebuilt
        # for every incident, so without this the same dead role was retried on
        # every single step - one wasted round trip each time, which is what
        # made the run feel stuck after "heavy unavailable".
        self._hard_failures: dict[str, int] = {}
        self._session_disabled: set[str] = set()
        self.router = router
        self.budget = budget
        self.provider_factory = provider_factory
        self.verifier = verifier or ProgressVerifier()
        self.vision = vision
        self.repair_callback = repair_callback
        self.adapter_can_resume = adapter_can_resume

    # -- entry point ------------------------------------------------------

    def recover(self, context: IncidentContext) -> RecoveryResult:
        incident_id = context.incident_id or f"inc_{uuid.uuid4().hex[:12]}"
        if context.job_id:
            self.budget.start_job(context.job_id)
        self.budget.start_incident(incident_id, job_id=context.job_id)
        result = RecoveryResult(incident_id=incident_id)

        before = self._observe(context)
        result.before_summary = self._summarize(before)

        # A pre-learned deterministic repair costs zero tokens and must be
        # tried before any provider is contacted.
        if self.repair_callback is not None:
            replay = self.repair_callback(before)
            if replay is not None:
                after = self._observe(context)
                evidence = self.verifier.verify(
                    before, after, adapter_can_resume=self._can_resume()
                )
                result.evidence = evidence
                result.after_summary = self._summarize(after)
                result.notes.append("resolved by pre-learned repair, no model call")
                result.outcome = (
                    RecoveryOutcome.RECOVERED
                    if evidence.progressed
                    else RecoveryOutcome.NO_PROGRESS
                )
                result.totals = self.budget.totals(incident_id)
                if evidence.progressed:
                    return result
                before = after

        state = RouterState()
        state.unavailable_roles |= self._session_disabled
        task = self.router.classify(
            has_validation_error=bool(before.validation_messages),
            needs_profile=context.needs_profile,
            unknown_language=context.unknown_language,
        )
        result.task_type = task.value

        state.have_known_facts = bool(context.safe_facts())
        screenshot: ScreenshotBundle | None = None

        # Structural ceiling independent of the semantic budget. Providers that
        # fail BEFORE a semantic call is recorded consume no semantic budget,
        # so without this a fallback storm could loop.
        max_iterations = len(self.router.config.routing) + 3
        iterations = 0

        while True:
            iterations += 1
            if iterations > max_iterations:
                result.notes.append("fallback iteration ceiling reached")
                result.outcome = RecoveryOutcome.NO_PROGRESS
                break

            route = self.router.resolve(task, state, incident_id=incident_id)
            if not route.available:
                result.outcome = (
                    RecoveryOutcome.BUDGET_EXHAUSTED
                    if "budget" in route.denied_reason
                    else RecoveryOutcome.PROVIDER_UNAVAILABLE
                )
                result.notes.append(route.denied_reason)
                break

            if route.semantic_only:
                outcome = self._profile_turn(
                    route, before, context, result, incident_id, state
                )
                if outcome is not None:
                    result.outcome = outcome
                    break
                next_task = self.router.next_after_failure(
                    state, incident_id=incident_id
                )
                if next_task is None:
                    result.outcome = RecoveryOutcome.MANUAL_REQUIRED
                    break
                task = next_task
                continue

            if route.with_image:
                screenshot = self._capture(before, result)
                if screenshot is None:
                    # Vision could not produce an image. Degrade to text rather
                    # than sending nothing or crashing.
                    state.visual_ambiguity = False
                    task = TaskType.HEAVY_RECOVERY
                    continue

            decision, provider_error = self._call(
                route, before, context, result, screenshot, incident_id, state
            )

            if provider_error is not None:
                result.notes.append(
                    f"{route.role} unavailable: {provider_error.category}"
                )
                next_task = self.router.next_after_failure(
                    state, incident_id=incident_id
                )
                if next_task is None:
                    result.outcome = RecoveryOutcome.PROVIDER_UNAVAILABLE
                    break
                task = next_task
                continue

            if decision is None:
                state.parse_failed = True
                next_task = self.router.next_after_failure(
                    state, incident_id=incident_id
                )
                if next_task is None:
                    result.outcome = RecoveryOutcome.NO_PROGRESS
                    break
                task = next_task
                continue

            state.fast_attempted = True
            state.last_confidence = decision.confidence
            state.visual_ambiguity = decision.needs_vision
            state.profile_needed = state.profile_needed or decision.needs_profile

            if decision.needs_profile and not state.profile_attempted:
                # The blocker is a missing applicant fact. Executing a browser
                # action now would fill a field with something the model cannot
                # actually know.
                if not state.have_known_facts:
                    result.notes.append(
                        "model needs an applicant fact but none were supplied"
                    )
                    result.outcome = RecoveryOutcome.MANUAL_REQUIRED
                    break
                next_task = self.router.next_after_failure(
                    state, incident_id=incident_id
                )
                if next_task is None:
                    result.outcome = RecoveryOutcome.MANUAL_REQUIRED
                    break
                task = next_task
                continue

            outcome = self._apply(decision, before, context, result, incident_id)
            # THE FAST MODEL'S "MANUAL" IS A SECOND OPINION'S QUESTION. On
            # Red Bull it read a page with three "Es fehlen Informationen --
            # click Bearbeiten" warnings and answered manual_required; that
            # ended the incident with the stronger model never asked. A
            # control outcome from the first route goes one step up.
            if (
                outcome is RecoveryOutcome.MANUAL_REQUIRED
                and not state.manual_escalated
            ):
                state.manual_escalated = True
                state.parse_failed = True
                next_task = self.router.next_after_failure(state, incident_id=incident_id)
                if next_task is not None and next_task is not task:
                    result.notes.append(f"{route.role} said manual_required; escalating to {next_task.value}")
                    task = next_task
                    continue
            if outcome is not None:
                result.outcome = outcome
                break

            after = self._observe(context)
            evidence = self.verifier.verify(
                before, after, adapter_can_resume=self._can_resume()
            )
            result.evidence = evidence
            result.after_summary = self._summarize(after)
            if result.attempts:
                result.attempts[-1].outcome = (
                    "progressed" if evidence.progressed else "no_progress"
                )

            if evidence.progressed:
                state.progressed = True
                result.outcome = RecoveryOutcome.RECOVERED
                break

            before = after
            next_task = self.router.next_after_failure(
                state, incident_id=incident_id
            )
            if next_task is None:
                result.outcome = RecoveryOutcome.NO_PROGRESS
                break
            task = next_task

        result.totals = self.budget.totals(incident_id)
        result.usage = list(self.budget.incident(incident_id).usage)
        if not result.after_summary:
            result.after_summary = result.before_summary
        return result

    # -- steps ------------------------------------------------------------

    def _record_failure(
        self,
        exc: ProviderError,
        route: Route,
        state: RouterState,
        incident_id: str,
    ) -> None:
        """Account for a provider failure and decide whether to route away.

        Everything here is INCIDENT-LOCAL. RouterState is rebuilt per incident
        and no provider or config object is mutated, so a timeout in one job
        cannot disable a role for the next one.
        """
        attempts = int(getattr(exc, "attempts", 0) or 0)
        if attempts:
            self.budget.record_http_attempt(incident_id, attempts)
        retries = int(getattr(exc, "retries", 0) or 0)
        if retries:
            self.budget.record_provider_retry(incident_id, retries)
        # Hard failures (auth, missing model, unsupported capability) make the
        # role useless for this incident. Transient ones also route away for
        # this attempt, but the distinction is recorded for Stage 4 logs.
        state.unavailable_roles.add(route.role)
        hard = bool(getattr(exc, "hard", False))
        state.last_failure_hard = hard
        if hard:
            count = self._hard_failures.get(route.role, 0) + 1
            self._hard_failures[route.role] = count
            # Twice is not bad luck. Stop paying for this role for the rest of
            # the run; the chain below it still gets its turn.
            if count >= 2 and route.role not in self._session_disabled:
                self._session_disabled.add(route.role)
                print(
                    f"      [AI-ROUTER] {route.role} devre disi birakildi "
                    f"({getattr(exc, 'category', 'hard')}); bu calismada bir daha denenmeyecek"
                )

    def _observe(self, context: IncidentContext) -> RecoveryObservation:
        return self.observer.observe(
            ats=context.ats,
            stage=context.stage,
            result_code=context.result_code,
            failure_message=context.failure_message,
            recent_events=context.recent_events,
            # Facts are NOT attached to the observation. They are injected
            # only into a PROFILE-route prompt via build_recovery_messages, so
            # a DOM-recovery call never carries applicant data it cannot use.
            profile_facts=None,
            # A suspected bad stored answer needs the full field view; the
            # preflight fix also keeps invalid fields visible in normal mode.
            unresolved_only=not context.suspect_stored_answer,
        )

    def _capture(
        self, observation: RecoveryObservation, result: RecoveryResult
    ) -> ScreenshotBundle | None:
        if self.vision is None:
            result.notes.append("no vision capture configured")
            return None
        try:
            return self.vision.capture(observation, self.observer.registry)
        except VisionUnavailable as exc:
            result.notes.append(f"vision unavailable: {exc}")
            return None

    def _profile_turn(
        self,
        route: Route,
        observation: RecoveryObservation,
        context: IncidentContext,
        result: RecoveryResult,
        incident_id: str,
        state: RouterState,
    ) -> RecoveryOutcome | None:
        """Run the PROFILE route. Its output NEVER reaches ActionExecutor."""
        state.profile_attempted = True
        provider = self.provider_factory(route.model_key, route.model)

        # One sanitized map, used for the prompt AND for validation.
        safe_facts = context.safe_facts()
        messages = build_recovery_messages(
            PROFILE_SYSTEM_PROMPT,
            {"question": observation.to_payload()},
            task=route.task.value,
            known_facts=safe_facts,
        )
        schema = (
            PROFILE_JSON_SCHEMA
            if route.model is not None
            and route.model.response_mode == "strict_json_schema"
            else None
        )

        try:
            response = provider.complete(
                messages, difficult=False, json_schema=schema, has_image=False
            )
        except ProviderError as exc:
            self._record_failure(exc, route, state, incident_id)
            result.notes.append(f"profile unavailable: {exc.category}")
            return RecoveryOutcome.MANUAL_REQUIRED

        self.budget.record_http_attempt(incident_id, response.attempts)
        if response.retries:
            self.budget.record_provider_retry(incident_id, response.retries)

        usage = ModelUsage(
            model=response.model,
            route=route.role,  # role, not model id: PROFILE and HEAVY may share
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cached_tokens=response.usage.cached_tokens,
            latency_ms=response.latency_ms,
            retries=response.retries,
            outcome="ok",
        )
        self.budget.record_call(route.role, incident_id, usage)
        if response.model and response.model not in result.models_used:
            result.models_used.append(response.model)

        attempt = AttemptRecord(
            role=route.role, model=response.model, task=route.task.value,
            action="profile_semantic",
        )
        result.attempts.append(attempt)

        try:
            profile: ProfileDecision = parse_profile_decision(
                response.json(), known_facts=safe_facts, model=response.model,
            )
        except (ExecutionRefused, ProviderError) as exc:
            attempt.outcome = "invalid_profile_response"
            result.notes.append(f"invalid profile decision: {exc}")
            return RecoveryOutcome.MANUAL_REQUIRED

        self.budget.record_valid_response(incident_id)

        if not profile.matched:
            attempt.outcome = "manual_required"
            result.notes.append("no supplied fact answers the question")
            return RecoveryOutcome.MANUAL_REQUIRED

        attempt.outcome = "proposal"
        attempt.confidence = profile.confidence
        result.proposal = ProposedAnswerOverride(
            canonical_question_key=profile.canonical_question_key,
            # Value resolved by Python from the sanitized fact map, never
            # written by the model.
            answer=profile.resolved_answer,
            confidence=profile.confidence,
            short_reason=profile.short_reason,
            incident_id=incident_id,
            matched_fact_key=profile.matched_fact_key,
            source="profile",
        )
        result.notes.append(
            "semantic resolution proposed; not persisted in Stage 3"
        )
        return RecoveryOutcome.ESCALATE

    def _call(
        self,
        route: Route,
        observation: RecoveryObservation,
        context: IncidentContext,
        result: RecoveryResult,
        screenshot: ScreenshotBundle | None,
        incident_id: str,
        state: RouterState,
    ) -> tuple[ParsedDecision | None, ProviderError | None]:
        provider = self.provider_factory(route.model_key, route.model)

        if route.with_image and screenshot is not None:
            if not screenshot.matches(observation.observation_id):
                result.notes.append("stale screenshot discarded")
                return None, None
            messages = build_vision_messages(
                observation.to_payload(),
                screenshot.image_b64,
                task=route.task.value,
                media_type=screenshot.media_type,
                annotation_map=screenshot.annotation_map(),
                clip=screenshot.clip,
            )
        else:
            system = {
                ROLE_PROFILE: PROFILE_SYSTEM_PROMPT,
                ROLE_HEAVY: HEAVY_SYSTEM_PROMPT,
                ROLE_GEMINI: HEAVY_SYSTEM_PROMPT,
                ROLE_GEMINI_LITE: HEAVY_SYSTEM_PROMPT,
                ROLE_COMPOUND: HEAVY_SYSTEM_PROMPT,
            }.get(route.role, FAST_SYSTEM_PROMPT)
            messages = build_recovery_messages(
                system,
                observation.to_payload(),
                task=route.task.value,
                attempt_summary=[a.summarize() for a in result.attempts],
                known_facts=(
                    context.known_facts
                    if route.role == ROLE_PROFILE
                    else None
                ),
            )

        schema = (
            DECISION_JSON_SCHEMA
            if route.model is not None
            and route.model.response_mode == "strict_json_schema"
            else None
        )

        started = time.monotonic()
        try:
            response: ProviderResult = provider.complete(
                messages,
                difficult=route.difficult,
                json_schema=schema,
                has_image=route.with_image and screenshot is not None,
            )
        except ProviderError as exc:
            # Every provider failure is a routing signal, never a crash.
            self._record_failure(exc, route, state, incident_id)
            return None, exc

        self.budget.record_http_attempt(incident_id, response.attempts)
        usage = ModelUsage(
            model=response.model,
            route=route.role,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cached_tokens=response.usage.cached_tokens,
            latency_ms=response.latency_ms,
            retries=response.retries,
            outcome="ok",
        )
        self.budget.record_call(route.role, incident_id, usage)
        if response.retries:
            self.budget.record_provider_retry(incident_id, response.retries)
        if response.model and response.model not in result.models_used:
            result.models_used.append(response.model)

        attempt = AttemptRecord(
            role=route.role,
            model=response.model,
            task=route.task.value,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        result.attempts.append(attempt)

        try:
            decision = parse_decision(
                response.json(), model=response.model, role=route.role
            )
        except (ExecutionRefused, ProviderError) as exc:
            attempt.outcome = "invalid_response"
            result.notes.append(f"invalid decision: {exc}")
            return None, None

        self.budget.record_valid_response(incident_id)
        attempt.action = str(decision.action_payload.get("action") or "")
        attempt.confidence = decision.confidence
        result.root_cause_hint = decision.root_cause_hint or result.root_cause_hint
        result.prevention_hint = decision.prevention_hint or result.prevention_hint
        return decision, None

    def _apply(
        self,
        decision: ParsedDecision,
        observation: RecoveryObservation,
        context: IncidentContext,
        result: RecoveryResult,
        incident_id: str,
    ) -> RecoveryOutcome | None:
        """Bind the observation id, intercept semantics, execute the rest."""
        try:
            action = parse_action(decision.action_payload)
        except ExecutionRefused as exc:
            self.budget.record_refusal(incident_id)
            if result.attempts:
                result.attempts[-1].outcome = "refused_schema"
            result.notes.append(f"schema refusal: {exc}")
            return None

        # Control outcomes are not browser work.
        if action.action is ActionType.MANUAL_REQUIRED:
            return RecoveryOutcome.MANUAL_REQUIRED
        if action.action is ActionType.ESCALATE:
            return RecoveryOutcome.ESCALATE
        if action.action is ActionType.GIVE_UP:
            return RecoveryOutcome.GAVE_UP

        # Non-browser semantic action, intercepted before the executor.
        if action.action is ActionType.PROPOSE_ANSWER_OVERRIDE:
            result.proposal = ProposedAnswerOverride(
                canonical_question_key=action.canonical_question_key,
                answer=action.value,
                confidence=decision.confidence,
                short_reason=decision.short_reason,
                incident_id=incident_id,
            )
            if result.attempts:
                result.attempts[-1].outcome = "proposal"
            result.notes.append(
                "answer override proposed; not persisted in Stage 3"
            )
            return RecoveryOutcome.ESCALATE

        # THE binding point. The model never supplies this.
        action.observation_id = observation.observation_id

        execution = self.executor.execute(action, confidence=decision.confidence)
        if execution.refused:
            # A refused proposal is a model error and is counted separately
            # from a page failure.
            self.budget.record_refusal(incident_id)
            if result.attempts:
                result.attempts[-1].outcome = "refused_unsafe"
            result.notes.append(f"executor refused: {execution.error}")
            return None
        if not execution.executed:
            self.budget.record_execution_failure(incident_id)
            if result.attempts:
                result.attempts[-1].outcome = "execution_failed"
            result.notes.append(f"execution failed: {execution.error}")
            return None

        if result.attempts:
            result.attempts[-1].outcome = "executed"
            # Capture NOW: after re-observation the ephemeral ids in `action`
            # no longer refer to anything.
            result.attempts[-1].replay = describe_action(
                action, observation, self.executor.registry
            )
        return None

    # -- helpers ----------------------------------------------------------

    def _can_resume(self) -> bool | None:
        if self.adapter_can_resume is None:
            return None
        try:
            return bool(self.adapter_can_resume())
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _summarize(observation: RecoveryObservation) -> dict[str, Any]:
        """Compact summary for Stage 4, never the full payload."""
        return {
            "observation_id": observation.observation_id,
            "url_path": observation.url_path,
            "stage": observation.stage,
            "fields": len(observation.fields),
            "actions": len(observation.actions),
            "unanswered_required": observation.fingerprint.unanswered_required,
            "errors": len(observation.validation_messages),
            "fingerprint": observation.fingerprint.body_hash,
        }
