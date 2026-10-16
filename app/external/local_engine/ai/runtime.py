"""External AI coordinator: lifecycle and composition.

Form audit, field actions, answers, learning and page recovery live in the
runtime_* modules. Existing imports from this module remain supported.
"""
from __future__ import annotations

import json
import hashlib
import time
import uuid
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable
from .agent import IncidentContext, RecoveryAgent, RecoveryOutcome, RecoveryResult
from .budget import BudgetManager
from .cascade import DIFFICULT_ROLES, RELAXED_GATE_ROLES, TEXT_CASCADE_ROLES, text_cascade
from .config import AIConfig
from .escalation import CallBudget, accept, read_confidence
from .executor import ActionExecutor, ExecutorPolicy, parse_action
from .knowledge import KnowledgeStore
from .learning import LearningEngine
from .memory import AIRepairMemory
from .observer import ObserverLimits, PageObserver, sanitize_known_facts
from .progress import ProgressEvidence, ProgressVerifier
from .provider import ProviderBadRequest, ProviderError, ProviderInvalidResponse, build_provider_factory
from .form_contract import COMPACT_FORM_SYSTEM_PROMPT, FIELD_SYSTEM_PROMPT, FORM_SYSTEM_PROMPT, compact_json, grounding_references, provider_identity, scalar_answer
from .prompts import coerce_confidence
from .router import TaskRouter
from .replay import ReplayPlan, UnusableRepair, bind_plan, load_plan
from .source_version import external_code_version
from .types import ActionType, AIAction, IncidentRecord, ModelUsage, ProgressFingerprint
from .vision import VisionCapture, VisionPolicy
from .form_agent_v2 import action_compatible, classify_intent, policy_action, semantic_compatible
from .form_context import compact_applicant_context, compact_job_context, field_evidence, normalize_manifest, prepare_payload
from .... import obs
from .runtime_payload import (
    _COMPACT_FORM_PROVIDER_ROLES,
    _FORM_PAYLOAD_COMPACT_TARGET_CHARS,
    _FORM_PAYLOAD_COMPACT_THRESHOLD_CHARS,
    _bounded_form_tree,
    _clean_text,
    _compact_current_field,
    _payload_chars,
    compact_form_payload_for_provider,
    compact_form_system_prompt,
    completion_budget,
)
from .runtime_types import (
    RecoveryReport,
    RecoveryRequest,
    StallTracker,
)
from .runtime_contract import (
    MANUAL_ONLY_TRIGGERS,
    _FORM_AGENT_ACTIONS,
    _FORM_AGENT_ACTION_SYNONYMS,
    _FORM_AGENT_CASCADE_BUDGET_SECONDS,
    _MANUAL_MARKERS,
    _OPTIONAL_SKIP_CONSENSUS,
    looks_manual_only,
    unwrap_json_object,
)
from .runtime_audit import FormAuditMixin
from .runtime_actions import FieldActionMixin
from .runtime_answers import FieldAnswerMixin
from .runtime_learning import AnswerLearningMixin
from .runtime_recovery import PageRecoveryMixin
from .runtime_page_agent import PageAgentMixin


class RecoveryCoordinator(FormAuditMixin, FieldActionMixin, FieldAnswerMixin, AnswerLearningMixin, PageRecoveryMixin, PageAgentMixin):
    """Owns AI recovery and its shared state for one External process."""

    def __init__(
        self,
        config: AIConfig,
        *,
        project_root: Any = None,
        memory: AIRepairMemory | None = None,
        transport: Any = None,
        logger: Callable[[str], None] = print,
        cancel_event: Any = None,
    ) -> None:
        self.config = config
        self.log = logger
        self.enabled = bool(config.enabled)
        self.budget = BudgetManager(config.budget)
        self.verifier = ProgressVerifier()
        self.stall = StallTracker(
            same_state_limit=config.trigger.same_state_limit,
            stall_seconds=config.trigger.stall_seconds,
        )
        self._transport = transport
        self._cancel_event = cancel_event
        # Semantic field answering has its own budget. Page-recovery calls are
        # structural/technical and must never starve a multi-question form.
        self._field_calls_by_job: dict[str, int] = {}
        self._field_answer_cache: dict[tuple[str, str], str] = {}
        # Cache the provenance together with the value.  A value-only cache
        # used to leave ``last_answer_meta`` pointing at the previous field,
        # which could teach the right answer under the wrong semantic intent.
        self._field_answer_meta_cache: dict[tuple[str, str], dict[str, Any]] = {}
        self._form_agent_plan_cache: dict[tuple[str, str], dict[str, Any]] = {}
        # A provider cascade that exhausted every route must not be repeated by
        # ACTIVE-AI rounds against the identical live field a few milliseconds
        # later. A real DOM/value/option change produces a new signature; an
        # unchanged field becomes eligible again after this short TTL.
        self._form_agent_failure_cache: dict[tuple[str, str], float] = {}
        # Semantics-only whole-form maps. Keys include the structural signature,
        # so a mounted conditional field/changed option set automatically forces
        # a fresh full analysis. Values never contain planned answers/actions.
        self._form_context_cache: dict[tuple[str, str], dict[str, Any]] = {}
        # Only a successfully parsed relaxed response earns this compatibility
        # cache. Keep it per job and per output contract, never as a global
        # declaration that a provider cannot support structured output.
        self._relaxed_field_routes: set[tuple[Any, ...]] = set()
        # Son cevabın öğrenme metadata'sı (niyet + tekrar kullanılabilirlik).
        self.last_answer_meta: dict[str, Any] = {}
        self.batch_answer_meta: dict[str, dict[str, Any]] = {}
        # NEGATİF KANIT: doğrulamada reddedilen cevaplar. Aynı yanlış cevabı
        # başka bir sitede tekrar üretmeyi engeller.
        self._rejected_answers: dict[str, list[dict[str, str]]] = {}
        self._supervisor_calls_by_job: dict[str, int] = {}
        self._supervisor_last_fp: dict[str, str] = {}
        self._supervisor_last_decision: dict[str, dict[str, Any]] = {}
        self._autopilot_audit_calls_by_job: dict[str, int] = {}
        self._autopilot_click_calls_by_job: dict[str, int] = {}
        self._autopilot_last_audit_fp: dict[tuple[str, str], str] = {}
        self._autopilot_last_audit: dict[tuple[str, str], dict[str, Any]] = {}
        self._autopilot_audit_by_fp: dict[tuple[str, str], dict[str, Any]] = {}
        from pathlib import Path as _Path

        self._project_root = _Path(project_root) if project_root else _Path(".")
        self.memory: AIRepairMemory | None = None
        self.knowledge: KnowledgeStore | None = None
        self.learning: LearningEngine | None = None

        if not self.enabled:
            return

        try:
            if memory is not None:
                self.memory = memory
            else:
                from pathlib import Path

                root = Path(project_root) if project_root else Path(".")
                self.memory = AIRepairMemory(root / config.repair_db)
            self.knowledge = KnowledgeStore(self.memory)
            self.learning = LearningEngine(
                self.memory,
                self.knowledge,
                enabled=config.learning.enabled,
                repair_memory=config.learning.repair_memory,
                knowledge_rules=config.learning.knowledge_rules,
                answer_overrides=config.learning.answer_overrides,
                logger=self.log,
            )
        except Exception as exc:  # noqa: BLE001
            # A broken learning DB disables learning, never the application.
            self.log(f"[AI] repair DB unavailable ({type(exc).__name__}); "
                     "recovery will run without learning")
            self.memory = None
            self.knowledge = None
            self.learning = None

    def _provider_factory(self):
        """The one place the coordinator builds providers.

        The five runtime_* mixins each need a factory, and each used to import
        ``build_provider_factory`` from ``.provider`` for itself. That is five
        seams where there was one: a test (or a probe, or a replay harness)
        that substitutes the factory on THIS module changed nothing, because
        the mixin was reading its own module-level name -- so every stubbed
        route fell through to a real, keyless provider and the plan came back
        ``provider_unavailable`` with no failure that pointed at the cause.
        Splitting a class across files must not multiply its seams.
        """
        factory = build_provider_factory(self.config, self._transport)
        if self._cancel_event is None:
            return factory

        def cancellable_factory(*args, **kwargs):
            provider = factory(*args, **kwargs)
            provider.cancel_event = self._cancel_event
            return provider

        return cancellable_factory

    def _cascade_budget_seconds(self) -> float:
        """The field's wall clock, read through the composed class.

        Same seam rule as ``_provider_factory``: two mixins bind this constant
        at import time, so lowering it on this module -- which is how the
        budget is exercised without a 75 second test -- reached neither of
        them, and a cascade that was supposed to stop kept dialling.
        """
        return float(_FORM_AGENT_CASCADE_BUDGET_SECONDS)

    def start_job(self, job_id: str) -> None:
        if not self.enabled:
            return
        self.budget.start_job(job_id)
        job_key = job_id or "__default_job__"
        self._relaxed_field_routes = {
            key for key in self._relaxed_field_routes if key[0] != job_key
        }
        self._field_calls_by_job[job_key] = 0
        for cache_key in list(self._field_answer_cache):
            if cache_key[0] == job_key:
                self._field_answer_cache.pop(cache_key, None)
                self._field_answer_meta_cache.pop(cache_key, None)
        for cache_key in list(self._form_agent_plan_cache):
            if cache_key[0] == job_key:
                self._form_agent_plan_cache.pop(cache_key, None)
        for cache_key in list(self._form_agent_failure_cache):
            if cache_key[0] == job_key:
                self._form_agent_failure_cache.pop(cache_key, None)
        for cache_key in list(self._form_context_cache):
            if cache_key[0] == job_key:
                self._form_context_cache.pop(cache_key, None)
        self._supervisor_calls_by_job[job_key] = 0
        self._autopilot_audit_calls_by_job[job_key] = 0
        self._autopilot_click_calls_by_job[job_key] = 0
        for key in list(self._autopilot_last_audit_fp):
            if key[0] == job_key:
                self._autopilot_last_audit_fp.pop(key, None)
                self._autopilot_last_audit.pop(key, None)
        for key in list(self._autopilot_audit_by_fp):
            if key[0] == job_key:
                self._autopilot_audit_by_fp.pop(key, None)
        self._supervisor_last_fp.pop(job_key, None)
        self._supervisor_last_decision.pop(job_key, None)
        self.stall.reset()

    def run_maintenance(self) -> list[Any]:
        """Process queued source-repair candidates at a SAFE boundary.

        Called between jobs, never inside a recovery step: gating runs pytest
        and must not stall a live application. Every failure is swallowed so a
        maintenance problem cannot affect the next job.
        """
        source = getattr(self.config, "source_repair", None)
        if not self.enabled or self.memory is None:
            return []
        if not (source and source.enabled and source.maintenance_enabled):
            return []
        try:
            from .patch_maintenance import PatchMaintenance

            maintenance = PatchMaintenance(
                self.config, self.memory, self._project_root,
                transport=self._transport, logger=self.log,
            )
            results = maintenance.process_pending()
            for result in results:
                self.log(f"[PATCH] {result.describe()}")
            return results
        except Exception as exc:  # noqa: BLE001
            self.log(f"[PATCH] maintenance skipped: {type(exc).__name__}: {exc}")
            return []

    def close(self) -> None:
        if self.memory is not None:
            self.memory.close()
