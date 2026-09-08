"""PageRecovery responsibilities of RecoveryCoordinator."""
from __future__ import annotations

import json
import uuid
from typing import Any, Callable
from .agent import IncidentContext, RecoveryAgent, RecoveryOutcome, RecoveryResult
from .executor import ActionExecutor, ExecutorPolicy
from .observer import ObserverLimits, PageObserver
from .router import TaskRouter
from .replay import ReplayPlan, UnusableRepair, bind_plan, load_plan
from .source_version import external_code_version
from .types import IncidentRecord
from .vision import VisionCapture, VisionPolicy
from .runtime_types import (
    RecoveryReport,
    RecoveryRequest,
)
from .runtime_contract import (
    MANUAL_ONLY_TRIGGERS,
    looks_manual_only,
)


class PageRecoveryMixin:
    def should_trigger(self, request: RecoveryRequest) -> tuple[bool, str]:
        """Deterministic gate. Returns (allowed, reason)."""
        if not self.enabled:
            return False, "ai disabled"
        if request.trigger in MANUAL_ONLY_TRIGGERS:
            return False, f"manual-only trigger: {request.trigger}"
        if looks_manual_only(request.failure_message):
            return False, "security/verification detected in failure message"
        if request.deterministic_attempts < (
            self.config.trigger.deterministic_retries_before_ai
        ):
            return False, (
                f"deterministic retries not exhausted "
                f"({request.deterministic_attempts}/"
                f"{self.config.trigger.deterministic_retries_before_ai})"
            )
        denial = self.budget.can_call("fast")
        if denial is not None and denial.scope == "job":
            return False, denial.reason
        return True, "eligible"

    def attempt(
        self,
        page: Any,
        form: Any,
        request: RecoveryRequest,
        *,
        adapter_can_resume: Callable[[], bool] | None = None,
    ) -> RecoveryReport:
        """Try to recover. Never raises."""
        report = RecoveryReport()
        allowed, reason = self.should_trigger(request)
        if not allowed:
            report.outcome = "NOT_TRIGGERED"
            report.notes.append(reason)
            self.log(f"[AI] trigger skipped: {reason}")
            return report

        incident_id = f"inc_{uuid.uuid4().hex[:12]}"
        report.incident_id = incident_id
        self.log(
            f"[AI] trigger job={request.job_id} ats={request.ats} "
            f"stage={request.stage} reason={request.trigger}"
        )

        try:
            observer = PageObserver(
                page,
                form=form,
                limits=ObserverLimits(
                    max_input_chars=self.config.budget.max_input_chars,
                    max_fields=self.config.budget.max_observed_fields,
                    max_actions=self.config.budget.max_visible_actions,
                    max_options=self.config.budget.max_options_per_field,
                ),
            )
            observation = observer.observe(
                ats=request.ats,
                stage=request.stage,
                result_code=request.adapter_status,
                failure_message=request.failure_message,
                recent_events=request.recent_events,
                unresolved_only=not request.suspect_stored_answer,
            )
            self.stall.observe(observation.fingerprint)

            executor = ActionExecutor(
                page,
                observer.registry,
                form=form,
                policy=ExecutorPolicy(
                    allow_visual_click=True,
                    allow_final_submit_click=False,
                    allow_account_sensitive_actions=False,
                    visual_click_min_confidence=float(self.config.vision.min_confidence_for_visual_click),
                ),
                viewport=observation.viewport,
            )

            record = self._new_record(request, incident_id, observation)

            # ---- 2. verified repair replay, before any model call --------
            replay = self._try_repair(
                observer, executor, record, request, observation,
                adapter_can_resume,
            )
            if replay is not None:
                return replay

            # ---- 3. RecoveryAgent ----------------------------------------
            return self._run_agent(
                observer, executor, record, request, adapter_can_resume, report,
                form=form,
            )
        except Exception as exc:  # noqa: BLE001
            report.outcome = "ERROR"
            report.notes.append(f"{type(exc).__name__}: {exc}")
            self.log(f"[AI] recovery failed safely: {type(exc).__name__}: {exc}")
            return report

    def _try_repair(
        self,
        observer: PageObserver,
        executor: ActionExecutor,
        record: IncidentRecord,
        request: RecoveryRequest,
        observation: Any,
        adapter_can_resume: Callable[[], bool] | None,
    ) -> RecoveryReport | None:
        if self.memory is None:
            return None
        try:
            row = self.memory.find_repair(
                record.structural_fingerprint, host=record.host, ats=record.ats
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[AI] repair lookup failed: {type(exc).__name__}")
            return None

        if row is None:
            self.log("[AI] repair lookup miss")
            return None

        import json

        repair_id = str(row["repair_id"])
        try:
            raw_plan = json.loads(row["action_plan"] or "[]")
        except (ValueError, TypeError):
            raw_plan = []

        self.log(f"[AI] repair lookup hit {repair_id}; replaying (0 tokens)")
        try:
            plan = load_plan(raw_plan)
            bound = bind_plan(plan, observation)
        except UnusableRepair as exc:
            # Legacy or ambiguous: never guess. Penalize and fall through.
            self.log(f"[AI] stored repair unusable: {exc}")
            if self.learning is not None:
                self.learning.penalize_repair(repair_id, record.incident_id)
            return None

        for action in bound:
            action.observation_id = observation.observation_id
            result = executor.execute(action)
            if not result.executed:
                self.log(f"[AI] repair replay step failed: {result.error}")
                if self.learning is not None:
                    self.learning.penalize_repair(repair_id, record.incident_id)
                return None

        after = observer.observe(
            ats=request.ats, stage=request.stage,
            unresolved_only=not request.suspect_stored_answer,
        )
        evidence = self.verifier.verify(
            observation, after,
            adapter_can_resume=self._safe_resume(adapter_can_resume),
        )

        report = RecoveryReport(incident_id=record.incident_id, evidence=evidence)
        if evidence.progressed:
            report.resumed = True
            report.zero_token = True
            report.outcome = "RECOVERED_BY_REPAIR"
            self.log(f"[AI] progress=yes via stored repair, 0 model calls")
            if self.memory is not None:
                try:
                    self.memory.record_repair_run(
                        repair_id, progressed=True,
                        incident_id=record.incident_id,
                        detail="replay verified",
                    )
                    record.recovered = True
                    record.progress_outcome = evidence.describe()
                    record.linked_repair_id = repair_id
                    record.after_fingerprint = after.fingerprint
                    if self.learning is not None:
                        self.learning.close_incident(record)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"[AI] repair bookkeeping failed: {type(exc).__name__}")
            return report

        # Replay did not work: penalize and fall through to the model.
        if self.learning is not None:
            self.learning.penalize_repair(repair_id, record.incident_id)
        self.log("[AI] repair replay produced no progress; falling back to model")
        return None

    def _run_agent(
        self,
        observer: PageObserver,
        executor: ActionExecutor,
        record: IncidentRecord,
        request: RecoveryRequest,
        adapter_can_resume: Callable[[], bool] | None,
        report: RecoveryReport,
        form: Any = None,
    ) -> RecoveryReport:
        router = TaskRouter(self.config, self.budget)
        factory = self._provider_factory()
        vision = None
        if self.config.vision.enabled:
            vision = VisionCapture(
                observer.page,
                VisionPolicy(
                    enabled=True,
                    max_width=self.config.budget.max_screenshot_width,
                    jpeg_quality=self.config.budget.jpeg_quality,
                ),
            )

        agent = RecoveryAgent(
            observer=observer,
            executor=executor,
            router=router,
            budget=self.budget,
            provider_factory=factory,
            verifier=self.verifier,
            vision=vision,
            adapter_can_resume=adapter_can_resume,
        )

        context = IncidentContext(
            incident_id=record.incident_id,
            job_id=request.job_id,
            ats=request.ats,
            stage=request.stage,
            failure_message=request.failure_message,
            result_code=request.adapter_status,
            suspect_stored_answer=request.suspect_stored_answer,
            known_facts=request.known_facts,
            allowed_fact_keys=request.allowed_fact_keys,
            recent_events=request.recent_events,
        )

        result: RecoveryResult = agent.recover(context)

        # PROFILE decisions are factual bindings, not browser actions.  The
        # model only identifies which supplied safe fact answers the current
        # question; Python owns the value.  Stage 3 left these proposals
        # unapplied, which meant a perfectly resolved Citizenship=Türkiye still
        # returned MANUAL_REQUIRED.  Bind the proposal to exactly one compatible
        # unresolved field and verify the live DOM before declaring recovery.
        if result.proposal is not None and not result.recovered:
            proposal = result.proposal
            if (
                getattr(proposal, "source", "") == "profile"
                and getattr(proposal, "matched_fact_key", "")
                and form is not None
                and hasattr(form, "apply_profile_proposal")
            ):
                try:
                    before_apply = observer.observe(
                        ats=request.ats, stage=request.stage,
                        unresolved_only=False,
                    )
                    applied = bool(form.apply_profile_proposal(
                        proposal.answer,
                        matched_fact_key=proposal.matched_fact_key,
                        canonical_question_key=proposal.canonical_question_key,
                    ))
                    if applied:
                        after_apply = observer.observe(
                            ats=request.ats, stage=request.stage,
                            unresolved_only=False,
                        )
                        evidence = self.verifier.verify(
                            before_apply, after_apply,
                            adapter_can_resume=self._safe_resume(adapter_can_resume),
                        )
                        # A field that is now accepted is itself deterministic
                        # progress even if the overall adapter still has more
                        # questions to fill. The caller rebuilds the adapter and
                        # continues normal form processing from there.
                        if evidence.progressed or (
                            after_apply.fingerprint.unanswered_required
                            < before_apply.fingerprint.unanswered_required
                        ):
                            result.outcome = RecoveryOutcome.RECOVERED
                            result.evidence = evidence
                            result.notes.append(
                                f"profile fact applied: {proposal.matched_fact_key}"
                            )
                except Exception as exc:  # noqa: BLE001
                    result.notes.append(
                        f"profile proposal apply failed safely: {type(exc).__name__}"
                    )

        report.used_model = bool(result.models_used)
        report.outcome = result.outcome.value
        report.evidence = result.evidence
        report.notes.extend(result.notes)
        report.totals = dict(result.totals)
        report.resumed = result.recovered

        for attempt in result.attempts:
            self.log(
                f"[AI] route={attempt.role} model={attempt.model} "
                f"action={attempt.action or '-'} outcome={attempt.outcome}"
            )
        self.log(
            f"[AI] progress={'yes' if result.recovered else 'no'} "
            f"outcome={result.outcome.value}"
        )
        if result.totals:
            self.log(
                f"[AI-USAGE] calls={result.totals.get('semantic_calls', 0)} "
                f"http={result.totals.get('http_attempts', 0)} "
                f"in={result.totals.get('input_tokens', 0)} "
                f"out={result.totals.get('output_tokens', 0)}"
            )

        record.recovered = result.recovered
        record.progress_outcome = (
            result.evidence.describe() if result.evidence else result.outcome.value
        )
        record.models_used = list(result.models_used)
        record.actions_attempted = [a.summarize() for a in result.attempts]
        record.confidence = max(
            (a.confidence for a in result.attempts), default=0.0
        )

        if result.recovered and self.learning is not None:
            outcome = self.learning.learn(
                record=record,
                evidence=result.evidence,
                trigger=request.trigger,
                solving_action=self._solving_action(result),
                exception_name=request.exception_name,
                model_hint=result.root_cause_hint,
                repair_plan=self._plan_from(result, observer),
                had_validation_error=bool(request.failure_message),
            )
            report.learning = outcome.describe()
            self.log(f"[LEARN] {outcome.describe()}")
            self.learning.close_incident(record)
        elif self.learning is not None:
            self.learning.close_incident(record)

        return report

    @staticmethod
    def _solving_action(result: RecoveryResult) -> str:
        for attempt in reversed(result.attempts):
            if attempt.outcome in {"executed", "progressed"}:
                return attempt.action
        return ""

    @staticmethod
    def _plan_from(
        result: RecoveryResult, observer: PageObserver
    ) -> list[dict[str, Any]]:
        """Build a versioned SEMANTIC plan from captured replay descriptors.

        The descriptors were produced at execution time by the agent, so they
        carry normalized labels and option text rather than ephemeral ids that
        are already meaningless by the time learning runs.
        """
        steps = [
            attempt.replay
            for attempt in result.attempts
            if attempt.outcome in {"executed", "progressed"} and attempt.replay
        ]
        if not steps:
            return []
        return ReplayPlan(steps=steps).to_payload()

    def _new_record(
        self, request: RecoveryRequest, incident_id: str, observation: Any
    ) -> IncidentRecord:
        fingerprint = ""
        if self.memory is not None:
            fingerprint = self.memory.structural_fingerprint(
                host=observation.host or request.host,
                ats=request.ats,
                stage=request.stage,
                url_shape=observation.url_path,
                error_signature=observation.fingerprint.error_signature,
                field_signature=observation.fingerprint.body_hash,
            )
        record = IncidentRecord(
            incident_id=incident_id,
            host=observation.host or request.host,
            ats=request.ats,
            stage=request.stage,
            url_shape=observation.url_path,
            trigger_reason=request.trigger,
            original_error=request.failure_message,
            structural_fingerprint=fingerprint,
            before_fingerprint=observation.fingerprint,
            deterministic_retry_outcome=(
                f"{request.deterministic_attempts} attempts exhausted"
            ),
            code_version=external_code_version(self._project_root),
        )
        if self.learning is not None:
            self.learning.open_incident(record)
        return record

    @staticmethod
    def _safe_resume(callback: Callable[[], bool] | None) -> bool | None:
        if callback is None:
            return None
        try:
            return bool(callback())
        except Exception:  # noqa: BLE001
            return None
