"""Typed contracts for the External AI recovery / self-healing subsystem.

Nothing in this module imports Playwright, sqlite3 or any provider SDK, so it
stays importable in every test context including the patch-staging sandbox.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# --------------------------------------------------------------------------
# Enumerations
# --------------------------------------------------------------------------


class RootCause(str, Enum):
    """Why the deterministic local engine failed. Spec section 13."""

    LANGUAGE_UNKNOWN = "LANGUAGE_UNKNOWN"
    QUESTION_INTENT_UNKNOWN = "QUESTION_INTENT_UNKNOWN"
    OPTION_SYNONYM_UNKNOWN = "OPTION_SYNONYM_UNKNOWN"
    VALIDATION_PATTERN_UNKNOWN = "VALIDATION_PATTERN_UNKNOWN"
    AUTOCOMPLETE_PROTOCOL = "AUTOCOMPLETE_PROTOCOL"
    CUSTOM_COMPONENT = "CUSTOM_COMPONENT"
    SELECTOR_DRIFT = "SELECTOR_DRIFT"
    ATS_STAGE_UNKNOWN = "ATS_STAGE_UNKNOWN"
    TIMING_RACE = "TIMING_RACE"
    OVERLAY_MODAL = "OVERLAY_MODAL"
    FORM_ASSOCIATION = "FORM_ASSOCIATION"
    PROFILE_MAPPING = "PROFILE_MAPPING"
    DB_BAD_ANSWER = "DB_BAD_ANSWER"
    SUBMISSION_STATE_UNKNOWN = "SUBMISSION_STATE_UNKNOWN"
    NETWORK_TRANSIENT = "NETWORK_TRANSIENT"
    SECURITY_MANUAL = "SECURITY_MANUAL"
    UNKNOWN_STRUCTURAL = "UNKNOWN_STRUCTURAL"


#: Root causes that must never produce a persistent learned rule or a source
#: patch. Transient network noise is not a bug, and security checkpoints are
#: manual by policy (spec sections 4, 19-E, 22).
NON_LEARNABLE_ROOT_CAUSES: frozenset[RootCause] = frozenset(
    {RootCause.NETWORK_TRANSIENT, RootCause.SECURITY_MANUAL}
)


class PreventionKind(str, Enum):
    """How recurrence is prevented. Spec section 14, ordered by preference."""

    REPAIR_MEMORY = "REPAIR_MEMORY"
    KNOWLEDGE_RULE = "KNOWLEDGE_RULE"
    ANSWER_OVERRIDE = "ANSWER_OVERRIDE"
    ATS_RULE = "ATS_RULE"
    CODE_PATCH_CANDIDATE = "CODE_PATCH_CANDIDATE"
    NO_CHANGE = "NO_CHANGE"


class ActionType(str, Enum):
    """The complete allowlist of runtime actions. Spec section 10.

    Anything not in this enum is rejected before it reaches the executor. The
    model cannot widen this set.
    """

    CLICK = "click"
    FILL = "fill"
    SELECT_OPTION = "select_option"
    PRESS_KEY = "press_key"
    SCROLL = "scroll"
    WAIT = "wait"
    VISUAL_CLICK = "visual_click"
    PROPOSE_ANSWER_OVERRIDE = "propose_answer_override"
    MANUAL_REQUIRED = "manual_required"
    ESCALATE = "escalate"
    GIVE_UP = "give_up"


#: Keys the model may send to press_key. Deliberately tiny.
ALLOWED_KEYS: frozenset[str] = frozenset(
    {"Enter", "ArrowDown", "ArrowUp", "Escape", "Tab"}
)

#: Actions that mutate the page. Used to decide whether re-observation is
#: required and whether the action counts against the action budget.
MUTATING_ACTIONS: frozenset[ActionType] = frozenset(
    {
        ActionType.CLICK,
        ActionType.FILL,
        ActionType.SELECT_OPTION,
        ActionType.PRESS_KEY,
        ActionType.VISUAL_CLICK,
    }
)

#: Actions that terminate the AI loop without further page interaction.
TERMINAL_ACTIONS: frozenset[ActionType] = frozenset(
    {ActionType.MANUAL_REQUIRED, ActionType.ESCALATE, ActionType.GIVE_UP}
)


class RiskTier(str, Enum):
    """Patch risk tiers. Spec section 18.1."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class GateStatus(str, Enum):
    """Result of a single promotion gate.

    UNAVAILABLE is a distinct state from FAIL so the audit trail records *why*
    a promotion was blocked, but both block promotion identically. See
    ``GateResult.blocks_promotion``.
    """

    PASS = "PASS"
    FAIL = "FAIL"
    UNAVAILABLE = "UNAVAILABLE"


class PatchStatus(str, Enum):
    CANDIDATE = "CANDIDATE"
    PROPOSAL_ONLY = "PROPOSAL_ONLY"
    STAGED = "STAGED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    PROMOTED = "PROMOTED"
    ROLLED_BACK = "ROLLED_BACK"


class RuleStatus(str, Enum):
    PENDING = "PENDING"
    VERIFIED = "VERIFIED"
    DISABLED = "DISABLED"
    ROLLED_BACK = "ROLLED_BACK"


class TaskKind(str, Enum):
    """Deterministic router inputs. Spec section 20."""

    DOM_RECOVERY = "DOM_RECOVERY"
    VALIDATION_RECOVERY = "VALIDATION_RECOVERY"
    LANGUAGE_INTENT = "LANGUAGE_INTENT"
    PROFILE_SEMANTIC = "PROFILE_SEMANTIC"
    VISION = "VISION"
    STRUCTURAL_POSTMORTEM = "STRUCTURAL_POSTMORTEM"
    SOURCE_PATCH_PLANNING = "SOURCE_PATCH_PLANNING"


# --------------------------------------------------------------------------
# Gate results
# --------------------------------------------------------------------------


@dataclass(slots=True)
class GateResult:
    """Outcome of one promotion gate.

    The fail-closed rule lives here and nowhere else: a gate that could not be
    executed blocks promotion exactly like a gate that failed. There is no
    "skip" or "not applicable" state, by design.
    """

    name: str
    status: GateStatus
    detail: str = ""
    duration_ms: int = 0

    @property
    def blocks_promotion(self) -> bool:
        return self.status is not GateStatus.PASS

    @classmethod
    def unavailable(cls, name: str, detail: str) -> "GateResult":
        return cls(name=name, status=GateStatus.UNAVAILABLE, detail=detail)


@dataclass(slots=True)
class GateReport:
    """Aggregate of every gate run for one patch candidate."""

    results: list[GateResult] = field(default_factory=list)

    def add(self, result: GateResult) -> GateResult:
        self.results.append(result)
        return result

    @property
    def passed(self) -> bool:
        """True only when at least one gate ran and every gate passed.

        An empty report is *not* a pass. A patch that somehow reached the
        promotion step without any gate being executed must be blocked.
        """
        return bool(self.results) and all(
            not result.blocks_promotion for result in self.results
        )

    @property
    def blockers(self) -> list[GateResult]:
        return [result for result in self.results if result.blocks_promotion]

    def summary(self) -> str:
        return "; ".join(
            f"{result.name}={result.status.value}" for result in self.results
        )


# --------------------------------------------------------------------------
# Observation
# --------------------------------------------------------------------------


@dataclass(slots=True)
class ObservedOption:
    """A selectable option addressed by its own ephemeral id.

    ``text`` is the redacted/truncated label shown to a model. The exact
    original value lives only in the registry, so a truncated or scrubbed
    label can never cause the wrong option to be selected.
    """

    option_id: str
    text: str

    def to_payload(self) -> dict[str, Any]:
        return {"id": self.option_id, "text": self.text}


@dataclass(slots=True)
class ObservedField:
    """One unresolved/relevant form field, addressed by ephemeral id."""

    element_id: str
    label: str
    normalized_label: str
    kind: str
    required: bool = False
    visible: bool = True
    value_summary: str = ""
    options: list[ObservedOption] = field(default_factory=list)
    options_truncated: bool = False
    validation_error: str = ""
    field_key: str = ""
    accepted: bool = False
    valid: bool = True
    frame: int = 0

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.element_id,
            "label": self.label,
            "kind": self.kind,
            "required": self.required,
        }
        if self.value_summary:
            payload["value"] = self.value_summary
        if self.options:
            payload["options"] = [item.to_payload() for item in self.options]
            if self.options_truncated:
                payload["options_truncated"] = True
        if self.validation_error:
            payload["error"] = self.validation_error
        if not self.visible:
            payload["visible"] = False
        # Cheap booleans, no personal data. Without these a filled-but-rejected
        # field looks identical to a satisfied one when the site shows no
        # inline error, and the model cannot tell why it is being shown.
        payload["answered"] = self.accepted
        if not self.valid:
            payload["valid"] = False
        return payload


@dataclass(slots=True)
class ObservedAction:
    """One relevant clickable control, addressed by ephemeral id."""

    element_id: str
    role: str
    text: str
    enabled: bool = True
    frame: int = 0
    #: "final_submit" | "security" | "account" | "" - advisory only. The
    #: executor remains authoritative; this just lets a router avoid
    #: proposing something that is already guaranteed to be refused.
    restricted: str = ""

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.element_id,
            "role": self.role,
            "text": self.text,
            "enabled": self.enabled,
        }
        if self.restricted:
            payload["restricted"] = self.restricted
        return payload


@dataclass(slots=True)
class ProgressFingerprint:
    """Cheap structural fingerprint used for before/after progress checks.

    Deliberately excludes the volatile job id so incidents dedupe by structure
    (spec section 12).
    """

    url_path: str = ""
    title: str = ""
    body_hash: str = ""
    field_count: int = 0
    unanswered_required: int = 0
    error_signature: str = ""
    state_signature: str = ""

    def as_tuple(self) -> tuple[Any, ...]:
        return (
            self.url_path,
            self.title,
            self.body_hash,
            self.field_count,
            self.unanswered_required,
            self.error_signature,
            self.state_signature,
        )

    def changed_from(self, other: "ProgressFingerprint") -> bool:
        return self.as_tuple() != other.as_tuple()


@dataclass(slots=True)
class ViewportGeometry:
    """Real viewport size captured with an observation.

    Bound to ``observation_id`` so screenshot coordinates can never be
    validated against geometry from a different page state.
    """

    width: int = 0
    height: int = 0
    observation_id: int = -1

    @property
    def known(self) -> bool:
        return self.width > 0 and self.height > 0

    def contains(self, x: float, y: float) -> bool:
        # Valid pixel space for a width-W viewport is [0, W), not [0, W].
        return 0 <= x < self.width and 0 <= y < self.height


@dataclass(slots=True)
class AnnotationTarget:
    """Internal descriptor for the future Vision layer.

    Never sent to a model and never built from model input. Carries the exact
    observed scope so a bounding box can be computed inside the right frame,
    plus the observation id so stale geometry is detectable.
    """

    short_label: str
    element_id: str
    observation_id: int
    selector: str
    frame: int = 0
    scope: Any = None

    @property
    def resolvable(self) -> bool:
        return bool(self.selector) and self.scope is not None


@dataclass(slots=True)
class RecoveryObservation:
    """Compact page representation sent to a model. Spec sections 7-8."""

    observation_id: int = -1
    host: str = ""
    ats: str = ""
    stage: str = ""
    url_path: str = ""
    page_title: str = ""
    result_code: str = ""
    failure_message: str = ""
    validation_messages: list[str] = field(default_factory=list)
    fields: list[ObservedField] = field(default_factory=list)
    actions: list[ObservedAction] = field(default_factory=list)
    dialogs: list[str] = field(default_factory=list)
    recent_events: list[str] = field(default_factory=list)
    profile_facts: dict[str, Any] = field(default_factory=dict)
    fingerprint: ProgressFingerprint = field(default_factory=ProgressFingerprint)
    viewport: ViewportGeometry = field(default_factory=ViewportGeometry)
    frame_errors: list[str] = field(default_factory=list)
    truncated: bool = False

    def field_by_id(self, element_id: str) -> ObservedField | None:
        for item in self.fields:
            if item.element_id == element_id:
                return item
        return None

    def action_by_id(self, element_id: str) -> ObservedAction | None:
        for item in self.actions:
            if item.element_id == element_id:
                return item
        return None

    def to_payload(self) -> dict[str, Any]:
        """Compact dict for the model prompt. Dynamic data goes last."""
        payload: dict[str, Any] = {
            "observation_id": self.observation_id,
            "host": self.host,
            "ats": self.ats,
            "stage": self.stage,
            "url_path": self.url_path,
        }
        if self.page_title:
            payload["title"] = self.page_title
        if self.result_code:
            payload["result"] = self.result_code
        if self.failure_message:
            payload["failure"] = self.failure_message
        if self.validation_messages:
            payload["validation"] = list(self.validation_messages)
        if self.dialogs:
            payload["dialogs"] = list(self.dialogs)
        if self.profile_facts:
            payload["known_facts"] = dict(self.profile_facts)
        if self.recent_events:
            payload["recent"] = list(self.recent_events)
        payload["fields"] = [item.to_payload() for item in self.fields]
        payload["actions"] = [item.to_payload() for item in self.actions]
        if self.truncated:
            payload["truncated"] = True
        return payload


# --------------------------------------------------------------------------
# Decisions and actions
# --------------------------------------------------------------------------


@dataclass(slots=True)
class AIAction:
    """A single validated action. Constructed only by the schema validator."""

    action: ActionType
    #: Which observation this decision was made against. The executor refuses
    #: any action whose id does not match the current registry generation, so
    #: a decision cannot land on a re-observed page where ``field_1`` now
    #: means a different element.
    observation_id: int = -1
    element_id: str = ""
    value: str = ""
    option_id: str = ""
    option_text: str = ""
    key: str = ""
    direction: str = ""
    milliseconds: int = 0
    x: float = 0.0
    y: float = 0.0
    canonical_question_key: str = ""
    reason: str = ""

    @property
    def is_mutating(self) -> bool:
        return self.action in MUTATING_ACTIONS

    @property
    def is_terminal(self) -> bool:
        return self.action in TERMINAL_ACTIONS

    def describe(self) -> str:
        parts = [self.action.value]
        if self.element_id:
            parts.append(self.element_id)
        if self.option_text:
            parts.append(f"option={self.option_text!r}")
        if self.key:
            parts.append(f"key={self.key}")
        if self.action is ActionType.VISUAL_CLICK:
            parts.append(f"@({self.x:.0f},{self.y:.0f})")
        return " ".join(parts)


@dataclass(slots=True)
class RecoveryDecision:
    """Model output after validation. Never contains chain-of-thought."""

    actions: list[AIAction] = field(default_factory=list)
    confidence: float = 0.0
    short_reason: str = ""
    expected_progress: str = ""
    root_cause_hint: str = ""
    prevention_hint: str = ""
    model: str = ""
    route: str = ""
    used_vision: bool = False

    @property
    def primary(self) -> AIAction | None:
        return self.actions[0] if self.actions else None


@dataclass(slots=True)
class ActionOutcome:
    """Result of executing one action, including verified progress."""

    action: AIAction
    executed: bool
    progressed: bool = False
    error: str = ""
    before: ProgressFingerprint = field(default_factory=ProgressFingerprint)
    after: ProgressFingerprint = field(default_factory=ProgressFingerprint)
    signals: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# Incidents / learning
# --------------------------------------------------------------------------


@dataclass(slots=True)
class ModelUsage:
    model: str = ""
    route: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    latency_ms: int = 0
    retries: int = 0
    outcome: str = ""


@dataclass(slots=True)
class IncidentRecord:
    """Compact evidence for one AI-triggered incident. Spec section 12."""

    incident_id: str = ""
    created_at: float = field(default_factory=time.time)
    host: str = ""
    ats: str = ""
    stage: str = ""
    url_shape: str = ""
    trigger_reason: str = ""
    original_error: str = ""
    structural_fingerprint: str = ""
    before_fingerprint: ProgressFingerprint = field(
        default_factory=ProgressFingerprint
    )
    after_fingerprint: ProgressFingerprint = field(
        default_factory=ProgressFingerprint
    )
    observation_digest: str = ""
    actions_attempted: list[str] = field(default_factory=list)
    models_used: list[str] = field(default_factory=list)
    confidence: float = 0.0
    screenshot_path: str = ""
    screenshot_hash: str = ""
    deterministic_retry_outcome: str = ""
    recovered: bool = False
    progress_outcome: str = ""
    root_cause: RootCause | None = None
    prevention_kind: PreventionKind | None = None
    linked_repair_id: str = ""
    linked_knowledge_id: str = ""
    linked_patch_id: str = ""
    code_version: str = ""


@dataclass(slots=True)
class PatchCandidate:
    """A proposed source change. Spec sections 17-18."""

    patch_id: str = ""
    created_at: float = field(default_factory=time.time)
    root_cause: RootCause | None = None
    risk_tier: RiskTier = RiskTier.HIGH
    incident_ids: list[str] = field(default_factory=list)
    structural_fingerprints: list[str] = field(default_factory=list)
    target_paths: list[str] = field(default_factory=list)
    unified_diff: str = ""
    reproduction_test_path: str = ""
    reproduction_test_source: str = ""
    expected_invariant: str = ""
    model: str = ""
    confidence: float = 0.0
    status: PatchStatus = PatchStatus.CANDIDATE
    gate_summary: str = ""
    blocked_by: str = ""
    backup_dir: str = ""
    original_hashes: dict[str, str] = field(default_factory=dict)
    patched_hashes: dict[str, str] = field(default_factory=dict)
    promoted_at: float = 0.0
    rolled_back_at: float = 0.0
    host_scope: str = ""
    ats_scope: str = ""
    stage_scope: str = ""
    code_version: str = ""
    evidence_json: str = "[]"
    actual_behavior: str = ""
    occurrence_count: int = 1
    health_status: str = "UNPROVEN"
    post_patch_success: int = 0
    post_patch_failure: int = 0
