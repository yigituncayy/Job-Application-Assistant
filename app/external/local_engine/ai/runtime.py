"""Runtime coordinator: the ONE place External calls into AI recovery.

``local_fallback._run_one`` calls ``RecoveryCoordinator.attempt()`` at exactly
two sites, both after the deterministic retry budget is exhausted. Nothing else
in the codebase calls the agent, so the trigger policy, the budgets and the
learning flow all live here rather than scattered across adapters.

Order of operations, and the reason for each:

1. **Trigger gate.** Security checkpoints, missing personal facts and manual
   policy never reach a model.
2. **Verified repair replay.** A structural fingerprint match replays a stored
   plan re-bound to CURRENT ephemeral ids. On success this is a zero-token
   recovery.
3. **RecoveryAgent.** Only if no repair existed or the replay failed.
4. **Verified learning.** Only after ProgressVerifier confirms real progress.

Every failure path is swallowed. An exception in recovery or learning must
never take down an application run that was otherwise fine.
"""

from __future__ import annotations

import json
import time
import uuid
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from .agent import IncidentContext, RecoveryAgent, RecoveryOutcome, RecoveryResult
from .budget import BudgetManager
from .cascade import (
    DIFFICULT_ROLES,
    RELAXED_GATE_ROLES,
    TEXT_CASCADE_ROLES,
    text_cascade,
)
from .config import AIConfig
from .escalation import CallBudget, accept, read_confidence
from .executor import ActionExecutor, ExecutorPolicy, parse_action
from .knowledge import KnowledgeStore
from .learning import LearningEngine
from .memory import AIRepairMemory
from .observer import ObserverLimits, PageObserver, sanitize_known_facts
from .progress import ProgressEvidence, ProgressVerifier
from .provider import ProviderBadRequest, ProviderError, ProviderInvalidResponse, build_provider_factory
from .router import TaskRouter
from .replay import ReplayPlan, UnusableRepair, bind_plan, load_plan
from .source_version import external_code_version
from .types import ActionType, AIAction, IncidentRecord, ModelUsage, ProgressFingerprint
from .vision import VisionCapture, VisionPolicy
from .form_agent_v2 import action_compatible, classify_intent, policy_action, semantic_compatible
from .form_context import (
    compact_applicant_context, compact_job_context, field_evidence,
    normalize_manifest, prepare_payload,
)
from .... import obs


#: Trigger reasons that must NEVER reach a model (spec section 6).
MANUAL_ONLY_TRIGGERS: frozenset[str] = frozenset(
    {
        "captcha",
        "mfa",
        "two_factor",
        "email_verification",
        "linkedin_challenge",
        "security_checkpoint",
        "access_restricted",
        "final_submit_policy",
        "missing_personal_fact",
    }
)

#: Substrings in a failure message that indicate a manual-only situation even
#: when the caller did not classify it.
_MANUAL_MARKERS: tuple[str, ...] = (
    "captcha", "recaptcha", "hcaptcha", "verify you are human",
    "two-factor", "two factor", "2fa", "mfa", "authenticator",
    "verification code", "verify your email", "security check",
    "sicherheitsabfrage", "doğrulama kodu",
)


def looks_manual_only(text: str) -> bool:
    lowered = str(text or "").casefold()
    return any(marker in lowered for marker in _MANUAL_MARKERS)


def unwrap_json_object(value: Any) -> dict[str, Any] | None:
    """Accept the small JSON wrappers used by OpenAI-compatible gateways.

    Gemini-compatible endpoints occasionally return a single object inside a
    one-item list or a conventional ``result/output/data/response`` envelope.
    Treating those valid payloads as a total provider failure caused an
    unnecessary second model cascade for the same form field.
    """
    current = value
    for _ in range(5):
        # Some OpenAI-compatible gateways double-encode otherwise valid JSON
        # (the parsed response is a JSON string containing the real object).
        # Unwrap it with a small, bounded loop instead of spending another
        # provider call for the same field.
        if isinstance(current, str):
            raw = current.strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
                raw = re.sub(r"\s*```$", "", raw)
            if not raw or raw[0] not in "[{\"":
                return None
            try:
                decoded = json.loads(raw)
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
            if decoded == current:
                return None
            current = decoded
            continue
        if isinstance(current, dict):
            action_keys = {"status", "action", "intent", "form_manifest"}
            if action_keys.intersection(current):
                return current
            nested = next(
                (
                    current.get(key) for key in ("result", "output", "data", "response")
                    if isinstance(current.get(key), (dict, list))
                ),
                None,
            )
            if nested is None:
                return current
            current = nested
            continue
        if isinstance(current, list) and len(current) == 1:
            current = current[0]
            continue
        return None
    return current if isinstance(current, dict) else None


_COMPACT_FORM_PROVIDER_ROLES: frozenset[str] = frozenset(
    {"compound", "cloudflare", "local_backup"}
)

#: Above this payload size EVERY role switches to the compact packet.
#
# Measured against the live account: a full-form packet reached 15,391 chars
# (~6,100 tokens) while the Groq organisation limit is 8,000 tokens per MINUTE
# shared across models. One question therefore consumed most of the minute and
# every provider answered 429:
#   fast   rate_limited retry_after=14.0s (Limit 8000, Used 3659, Requested 6097)
#   heavy  rate_limited retry_after=17.0s (Limit 8000, Used 3998, Requested 6201)
#   gemini rate_limited retry_after=30.0s
# ...after which the field was reported as needing manual intervention.
#
# Small forms still get the full context; only oversized ones are trimmed, so
# quality is preserved exactly where it is affordable.
_FORM_PAYLOAD_COMPACT_THRESHOLD_CHARS = 6000

#: What "compacted" has to mean. Bounding each branch was not enough: a
# textarea sends the whole CV plus the whole job description as professional
# evidence (see form_context._evidence_context), so a 9,191-char packet came
# back 8,559 chars and the log still claimed "oversized -> compacted". The
# compactor now sheds until it is under this, or reports how far it got.
_FORM_PAYLOAD_COMPACT_TARGET_CHARS = 4200

#: Schema actions that describe a filled control rather than an escalation.
_FORM_AGENT_ACTIONS: frozenset[str] = frozenset({
    "select_option", "fill_text", "fill_number", "fill_date",
    "check", "uncheck", "skip_optional",
})

#: What providers call those actions when nothing forces the enum. A live run
#: watched `fast` answer {"action": "skip", "reason": ...} and be discarded as
#: unusable, then spent four more routes and thirteen seconds on the same
#: field. The word is not the contract; the intent behind it is.
_FORM_AGENT_ACTION_SYNONYMS: dict[str, str] = {
    "skip": "skip_optional", "skip_field": "skip_optional",
    "skip_optional_field": "skip_optional", "leave_blank": "skip_optional",
    "leave_empty": "skip_optional", "no_action": "skip_optional",
    "none": "skip_optional", "ignore": "skip_optional", "omit": "skip_optional",
    "select": "select_option", "choose": "select_option",
    "choose_option": "select_option", "pick": "select_option",
    "pick_option": "select_option", "click_option": "select_option",
    # Measured on a live Teamtailor form: two independent routes answered
    # "select_radio" for a Yes/No group and BOTH usable plans were discarded
    # as unreadable, so the field paid for four more providers to be told the
    # same thing. The control's shape is the engine's business, not the
    # model's: naming the widget is still naming the choice.
    "select_radio": "select_option", "click_radio": "select_option",
    "radio": "select_option", "select_radio_option": "select_option",
    "choose_radio": "select_option", "select_dropdown": "select_option",
    "select_from_dropdown": "select_option", "set_select": "select_option",
    "select_value": "select_option", "option": "select_option",
    "fill": "fill_text", "type": "fill_text", "input": "fill_text",
    "enter": "fill_text", "write": "fill_text", "set_text": "fill_text",
    "fill_input": "fill_text", "fill_textarea": "fill_text",
    "fill_num": "fill_number", "enter_number": "fill_number",
    "set_number": "fill_number", "fill_amount": "fill_number",
    "set_date": "fill_date", "enter_date": "fill_date",
    "tick": "check", "check_box": "check", "select_checkbox": "check",
    "untick": "uncheck", "clear_checkbox": "uncheck",
    "manual": "manual_required", "ask_user": "manual_required",
    "escalate": "manual_required", "human": "manual_required",
    "manual_input": "manual_required",
}

#: How many independent routes have to agree that an optional question should
#: be left alone before the cascade stops asking. V92 refuses ONE provider's
#: skip because a visible question is part of the application contract; four
#: providers refusing in a row is not one provider's opinion.
_OPTIONAL_SKIP_CONSENSUS = 2

#: Wall clock for ONE field's provider cascade, across all eight routes.
#
# urllib's timeout is per socket read, not a deadline for the call, so a route
# that answers slowly (or not at all) is unbounded. Eight of those in sequence
# is a run that looks dead with the form on screen: a live run sat on the
# gemini route for more than five minutes after fast and heavy had already
# returned in one second each, and was killed by hand. Past this budget the
# remaining routes are skipped and the field falls back like any other
# exhausted cascade.
_FORM_AGENT_CASCADE_BUDGET_SECONDS = 75.0


def completion_budget(model: Any, baseline: int) -> int:
    """Never ask a route for LESS than its own configured ceiling.

    The 400/700/1000 constants at the call sites were written when the only
    routes were Groq and Gemini, and they are floors rather than caps for one
    measured reason each:

    * Groq's free tier counts ``max_tokens`` as REQUESTED against a
      tokens-per-minute limit -- "Limit 8000, Used 6983, Requested 3075" on a
      live run -- so a generous ceiling costs throughput even when unused.
      Groq routes are configured small and keep the small baseline.
    * A reasoning route spends part of the budget THINKING, and that half is
      invisible until the answer is cut off. nvidia/nemotron-3-super writes
      ~600 tokens of reasoning_content; at the hardcoded 700 a
      production-sized free-text probe came back ``out=700`` with a truncated
      object, which the parser can only report as invalid. Its config says
      1100 and 1100 is what it now gets.

    So the ceiling is the route's own number whenever that number is larger.
    A route's budget belongs in its config, next to its endpoint and its
    timeouts, not in a constant at the call site that predates it.
    """
    configured = int(getattr(model, "max_completion_tokens", 0) or 0)
    return max(int(baseline), configured)


def _bounded_form_tree(
    value: Any, *, depth: int = 0, string_limit: int = 520,
    list_limit: int = 7, dict_limit: int = 28,
) -> Any:
    """Bound fallback evidence without changing the authoritative field.

    Strong primary providers still receive the normal FULL/DELTA context. The
    bounded representation is used only by the last-resort providers that
    either have smaller request envelopes or run locally on modest hardware.
    """
    if depth >= 5:
        return re.sub(r"\s+", " ", str(value or "")).strip()[:240]
    if isinstance(value, dict):
        return {
            str(key)[:80]: _bounded_form_tree(
                item, depth=depth + 1, string_limit=string_limit,
                list_limit=list_limit, dict_limit=dict_limit,
            )
            for key, item in list(value.items())[:dict_limit]
            if item not in (None, "", [], {})
        }
    if isinstance(value, (list, tuple)):
        return [
            _bounded_form_tree(
                item, depth=depth + 1, string_limit=string_limit,
                list_limit=list_limit, dict_limit=dict_limit,
            )
            for item in list(value)[:list_limit]
            if item not in (None, "", [], {})
        ]
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip()[:string_limit]
    return value


def _clean_text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _payload_chars(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str))
    except Exception:
        return 0


def _compact_current_field(raw: Any) -> dict[str, Any]:
    """Bound everything about the current control except its option strings.

    A select/radio/combobox answer must equal one visible option exactly, so
    the option list is copied verbatim however long it is. The prose around
    it - label, surrounding context, validation error - is what gets trimmed.
    """
    current = dict(raw or {}) if isinstance(raw, dict) else {}
    bounded: dict[str, Any] = {
        "label": _clean_text(current.get("label"), 300),
        "kind": _clean_text(current.get("kind"), 32),
        "required": bool(current.get("required")),
    }
    intent_hint = _clean_text(current.get("intent_hint"), 80)
    if intent_hint:
        bounded["intent_hint"] = intent_hint
    for key, limit in (("value", 160), ("error", 260), ("context", 600)):
        text = _clean_text(current.get(key), limit)
        if text:
            bounded[key] = text
    options = [str(option) for option in list(current.get("options") or [])]
    if options:
        bounded["options"] = options
    rejected = [
        _bounded_form_tree(item, string_limit=180)
        for item in list(current.get("previously_rejected") or [])[:6]
    ]
    if rejected:
        bounded["previously_rejected"] = rejected
    return bounded


def compact_form_payload_for_provider(
    payload: dict[str, Any], role: str, *, force: bool = False,
    budget: int = _FORM_PAYLOAD_COMPACT_TARGET_CHARS,
) -> dict[str, Any]:
    """Return a current-field packet for constrained fallback providers.

    This is payload shaping, not a second/parallel reasoning engine. It keeps
    exact current options and applicant/job grounding, while dropping the
    repeated whole-form overview that caused Groq Compound HTTP 413 responses.

    When the first pass is still over ``budget`` the evidence blocks are shed
    in order of how much their absence can change THIS field's answer: the job
    description first, the applicant's own history next, and the exact facts
    that ground identity/legal answers last. The current control itself is
    never shed.
    """
    if not force and str(role or "").casefold() not in _COMPACT_FORM_PROVIDER_ROLES:
        return payload

    current_index = payload.get("current_index", 0)
    nearby: list[dict[str, Any]] = []
    for raw in list(payload.get("fields_in_dom_order") or []):
        if not isinstance(raw, dict):
            continue
        try:
            distance = abs(int(raw.get("index", -999)) - int(current_index or 0))
        except (TypeError, ValueError):
            distance = 999
        dependency = dict(raw.get("dependency") or {})
        if distance <= 1 or dependency:
            nearby.append({
                "index": raw.get("index"),
                "label": str(raw.get("label") or "")[:240],
                "kind": str(raw.get("kind") or "")[:32],
                "required": bool(raw.get("required")),
                "answered": bool(raw.get("answered")),
                "value": str(raw.get("value") or "")[:120],
                "intent_hint": str(raw.get("intent_hint") or "")[:80],
                "dependency": _bounded_form_tree(dependency),
            })
        if len(nearby) >= 5:
            break

    manifest = payload.get("form_manifest")
    relevant_manifest: dict[str, Any] = {}
    if isinstance(manifest, dict):
        relevant_manifest = {
            "form_summary": str(manifest.get("form_summary") or "")[:360],
            "relevant_fields": _bounded_form_tree(
                list(manifest.get("relevant_fields") or [])[:5]
            ),
        }

    compact: dict[str, Any] = {
        "execution_contract": payload.get("execution_contract"),
        "structure_id": payload.get("structure_id"),
        "host": payload.get("host"),
        "ats": payload.get("ats"),
        "context_mode": "CURRENT_FIELD_COMPACT_FALLBACK",
        "known_facts": _bounded_form_tree(payload.get("known_facts") or {}),
        "applicant_evidence": _bounded_form_tree(
            payload.get("applicant_evidence") or {}
        ),
        "job_evidence": _bounded_form_tree(payload.get("job_evidence") or {}),
        "current_index": current_index,
        # Exact visible options and rejection history remain authoritative.
        "current_field": _compact_current_field(payload.get("current_field")),
    }
    if nearby:
        compact["nearby_fields"] = nearby
    if relevant_manifest:
        compact["form_manifest"] = relevant_manifest
    if isinstance(payload.get("live_delta"), dict):
        compact["live_delta"] = _bounded_form_tree(payload["live_delta"])
    if _payload_chars(compact) <= budget:
        return compact

    for string_limit, list_limit, dict_limit in ((320, 6, 20), (200, 4, 14), (120, 3, 10)):
        for key in ("job_evidence", "applicant_evidence", "known_facts"):
            source = payload.get(key)
            if isinstance(source, (dict, list)):
                compact[key] = _bounded_form_tree(
                    source, string_limit=string_limit,
                    list_limit=list_limit, dict_limit=dict_limit,
                )
            if _payload_chars(compact) <= budget:
                return compact

    # Structural context is the last thing worth paying for once the evidence
    # is already at its floor; the current control keeps its own label, kind,
    # options, value and validation error in every case.
    for key in ("job_evidence", "nearby_fields", "form_manifest", "live_delta"):
        if compact.pop(key, None) is not None and _payload_chars(compact) <= budget:
            return compact
    return compact


def compact_form_system_prompt() -> str:
    """Short equivalent contract for Compound/Cloudflare/local fallback."""
    return (
        "You plan exactly ONE action for CURRENT_FIELD in a job application. "
        "Use its own label/kind as authoritative and use nearby fields only for dependencies. "
        "Return JSON with status,intent,action,value,confidence,grounding_keys,short_reason. "
        "Allowed actions: select_option,fill_text,fill_number,fill_date,check,uncheck,"
        "skip_optional,manual_required. For select/radio/combobox, value must exactly equal "
        "one visible CURRENT_FIELD option; never invent an option. Keep work authorization "
        "separate from visa sponsorship. Use supplied facts/evidence only; never invent identity, "
        "legal or sensitive facts. Required missing/sensitive fact => manual_required; optional "
        "voluntary demographic => skip_optional. Do not answer disabled/inapplicable conditional "
        "children. Output one concise JSON object only."
    )


@dataclass(slots=True)
class RecoveryRequest:
    """What the runtime knows at the moment it gives up deterministically."""

    job_id: str = ""
    host: str = ""
    ats: str = ""
    stage: str = ""
    url: str = ""
    trigger: str = ""
    failure_message: str = ""
    adapter_status: str = ""
    exception_name: str = ""
    deterministic_attempts: int = 0
    suspect_stored_answer: bool = False
    visual_ambiguity: bool = False
    known_facts: dict[str, Any] = field(default_factory=dict)
    allowed_fact_keys: list[str] | None = None
    recent_events: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RecoveryReport:
    """Result handed back to the runtime. ``resumed`` is the only field the
    deterministic loop needs in order to decide whether to continue."""

    resumed: bool = False
    outcome: str = "SKIPPED"
    incident_id: str = ""
    used_model: bool = False
    zero_token: bool = False
    evidence: ProgressEvidence | None = None
    learning: str = ""
    notes: list[str] = field(default_factory=list)
    totals: dict[str, int] = field(default_factory=dict)


class StallTracker:
    """Same-structural-state detection across recovery attempts.

    Keyed on the observation fingerprint, so two different jobs showing the
    same broken form count as the same stall shape while a genuinely changed
    page resets the counter.
    """

    def __init__(self, same_state_limit: int = 2, stall_seconds: int = 20) -> None:
        self.same_state_limit = int(same_state_limit)
        self.stall_seconds = int(stall_seconds)
        self._last_key: str = ""
        self._count = 0
        self._first_seen = 0.0

    def observe(self, fingerprint: ProgressFingerprint) -> None:
        key = str(fingerprint.as_tuple())
        now = time.time()
        if key == self._last_key:
            self._count += 1
        else:
            self._last_key = key
            self._count = 1
            self._first_seen = now

    @property
    def repeats(self) -> int:
        return self._count

    @property
    def stalled(self) -> bool:
        if self._count >= self.same_state_limit:
            return True
        if self._first_seen and self.stall_seconds:
            return (time.time() - self._first_seen) >= self.stall_seconds
        return False

    def reset(self) -> None:
        self._last_key = ""
        self._count = 0
        self._first_seen = 0.0


class RecoveryCoordinator:
    """Owns AI recovery for one External process."""

    def __init__(
        self,
        config: AIConfig,
        *,
        project_root: Any = None,
        memory: AIRepairMemory | None = None,
        transport: Any = None,
        logger: Callable[[str], None] = print,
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

    # -- lifecycle ---------------------------------------------------------

    def start_job(self, job_id: str) -> None:
        if not self.enabled:
            return
        self.budget.start_job(job_id)
        job_key = job_id or "__default_job__"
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


    @staticmethod
    def _autopilot_safe_value(field: Any) -> str:
        kind = str(getattr(field, "kind", "") or "").casefold()
        if kind in {"password", "file", "hidden"}:
            return ""
        value = str(getattr(field, "value", "") or "")
        if kind == "email" and "@" in value:
            left, _, domain = value.partition("@")
            return (left[:2] + "***@" + domain)[:120]
        if kind == "tel":
            digits = re.sub(r"\D", "", value)
            return ("***" + digits[-4:]) if digits else ""
        return value[:180]

    def audit_form(
        self,
        page: Any,
        form: Any,
        *,
        job_id: str = "",
        ats: str = "",
        stage: str = "",
        purpose: str = "preflight",
        known_facts: dict[str, Any] | None = None,
        applicant_context: dict[str, Any] | None = None,
        job_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Proactively review and repair the current form before transition.

        AI sees a compact ordered field map, never raw HTML/selectors. Repair
        targets are temporary f1/f2 ids mapped back to the CURRENT DetectedField
        objects in Python. Password/security/file controls are never model-filled.
        """
        autopilot = getattr(self.config, "autopilot", None)
        if not (self.enabled and autopilot and autopilot.enabled and autopilot.proactive_form_audit):
            return {"ready": True, "skipped": True, "repairs": 0}
        if form is None:
            return {"ready": False, "skipped": True, "reason": "form unavailable"}

        import json
        try:
            fields = list(form.extract_fields())
        except Exception as exc:  # noqa: BLE001
            self.log(f"[AI-AUDIT] field map failed: {type(exc).__name__}: {exc}")
            return {"ready": False, "reason": "field map failed"}

        safe_facts = sanitize_known_facts(dict(known_facts or {}))
        field_map: dict[str, Any] = {}
        packed: list[dict[str, Any]] = []
        fp_parts: list[tuple[Any, ...]] = []
        packed_idx = 0
        for field in fields[:80]:
            # Composite phone dial selectors are structural implementation
            # details handled by FormEngine. Do not spend audit tokens treating
            # a 200-country +code list as a semantic application question.
            try:
                if hasattr(form, "_is_phone_dial_field_runtime"):
                    if form._is_phone_dial_field_runtime(field):
                        continue
                elif hasattr(form, "_is_phone_dial_field") and form._is_phone_dial_field(field):
                    continue
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "audit_form")
            packed_idx += 1
            field_id = f"f{packed_idx}"
            field_map[field_id] = field
            options = [str(x)[:140] for x in list(getattr(field, "options", []) or [])[:40]]
            value = self._autopilot_safe_value(field)
            required = bool(getattr(field, "required", False))
            answered = bool(getattr(field, "answered", False))
            valid = bool(getattr(field, "valid", True))
            blocker = (required and not answered) or not valid
            visible_options = options[:24 if blocker else 8]
            entry = {
                "id": field_id,
                "label": str(getattr(field, "label", "") or "")[:300],
                "kind": str(getattr(field, "kind", "") or "")[:40],
                "required": required,
                "answered": answered,
                "valid": valid,
                "error": str(getattr(field, "error", "") or "")[:500],
                "value": value,
                "options": visible_options,
                "options_count": len(options),
                "context": str(getattr(field, "context_text", "") or "")[:600 if blocker else 160],
            }
            packed.append(entry)
            fp_parts.append((entry["label"], entry["kind"], entry["required"], entry["answered"], entry["valid"], entry["error"], entry["value"], tuple(options)))

        job_key = str(job_id or "__default_job__")
        cache_key = (job_key, str(purpose or "preflight"))
        fingerprint = str(tuple(fp_parts))
        shared_cached = dict(
            self._autopilot_audit_by_fp.get((job_key, fingerprint)) or {}
        )
        if shared_cached:
            shared_cached["cached"] = True
            self.log(f"[AI-AUDIT] identical live form reused across purpose={purpose}")
            return shared_cached
        if self._autopilot_last_audit_fp.get(cache_key) == fingerprint:
            cached = dict(self._autopilot_last_audit.get(cache_key) or {})
            if cached:
                cached["cached"] = True
                return cached

        used = int(self._autopilot_audit_calls_by_job.get(job_key, 0))
        limit = int(getattr(autopilot, "max_audit_calls_per_job", 0) or 0)
        if limit > 0 and used >= limit:
            self.log(f"[AI-AUDIT] budget exhausted job={job_key} ({used}/{limit})")
            blockers = list(form.required_unanswered())
            return {"ready": not blockers, "budget_exhausted": True, "repairs": 0}

        payload = {
            "ats": str(ats or "")[:80],
            "known_facts": safe_facts,
            "applicant": compact_applicant_context(applicant_context),
            "job": compact_job_context(job_context),
            "purpose": str(purpose or "preflight"),
            "stage": str(stage or "")[:80],
            "fields_in_dom_order": packed,
        }
        schema = {
            "name": "form_preflight_audit",
            "strict": True,
            "schema": {
                "type": "object", "additionalProperties": False,
                "required": ["status", "confidence", "repairs", "short_reason"],
                "properties": {
                    "status": {"type": "string", "enum": ["ready", "fix", "manual_security", "uncertain"]},
                    "confidence": {"type": "number"},
                    "short_reason": {"type": "string"},
                    "repairs": {
                        "type": "array",
                        "items": {
                            "type": "object", "additionalProperties": False,
                            "required": ["field_id", "answer", "confidence", "reason"],
                            "properties": {
                                "field_id": {"type": "string"},
                                "answer": {"type": "string"},
                                "confidence": {"type": "number"},
                                "reason": {"type": "string"},
                            },
                        },
                    },
                },
            },
        }
        system = (
            "You are the proactive pre-flight auditor for a real job application. "
            "Review ALL fields in DOM order after the normal engine filled them. Find mistakes BEFORE Next/Submit. "
            "Fix required blanks, visible validation errors, placeholder selections, contradictory country/phone combinations, obviously mis-mapped identity fields, repeated-email mismatches, and suspicious answers that conflict with supplied facts. "
            "Optional blank free-text fields with no truthful supplied answer are NOT blockers and need no repair. "
            "For select/radio repairs answer must be exactly one visible option. "
            "Never fabricate identity/legal facts. Never request or alter passwords. Never solve CAPTCHA/MFA/security checks; return manual_security for those. "
            "Use only field_id values from the supplied field map. Return concise JSON only."
        )
        factory = build_provider_factory(self.config, self._transport)
        decision: dict[str, Any] = {}
        min_conf = float(getattr(autopilot, "min_audit_confidence", 0.68) or 0.68)
        audit_payload_json = json.dumps(
            payload, ensure_ascii=False, default=str
        )
        self.log(
            f"[AI-AUDIT-CONTEXT] fields={len(packed)} chars={len(audit_payload_json)}"
        )
        role_order = (
            *TEXT_CASCADE_ROLES,
        )
        for role in role_order:
            if (
                limit > 0
                and int(self._autopilot_audit_calls_by_job.get(job_key, 0)) >= limit
            ):
                break
            model = self.config.model_for(role)
            if model is None:
                continue
            try:
                provider = factory(self.config.routing.get(role, role), model)
                response = provider.complete(
                    [
                        {"role": "system", "content": system},
                        {"role": "user", "content": audit_payload_json},
                    ],
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=schema if model.response_mode == "strict_json_schema" else None,
                    max_tokens=900,
                )
                self._autopilot_audit_calls_by_job[job_key] = int(self._autopilot_audit_calls_by_job.get(job_key, 0)) + 1
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("audit response is not an object")
                confidence = float(data.get("confidence") or 0.0)
                status = str(data.get("status") or "uncertain").casefold()
                self.log(
                    f"[AI-AUDIT] purpose={purpose} role={role} status={status} conf={confidence:.2f} "
                    f"calls={self._autopilot_audit_calls_by_job[job_key]}/{limit} "
                    f"latency={response.latency_ms}ms"
                )
                decision = data
                if status in {"ready", "fix", "manual_security"} and confidence >= min_conf:
                    break
            except ProviderError as exc:
                self.log(f"[AI-AUDIT] {role} unavailable: {getattr(exc, 'category', type(exc).__name__)}")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-AUDIT] {role} failed: {type(exc).__name__}: {exc}")

        if not decision:
            blockers = list(form.required_unanswered())
            return {"ready": not blockers, "provider_unavailable": True, "repairs": 0}
        if str(decision.get("status") or "").casefold() == "manual_security":
            return {"ready": False, "manual_security": True, "repairs": 0, "reason": str(decision.get("short_reason") or "")}

        applied = 0
        failed: list[str] = []
        from ..utils import find_option
        for item in list(decision.get("repairs") or [])[:16]:
            if not isinstance(item, dict):
                continue
            field_id = str(item.get("field_id") or "")
            field = field_map.get(field_id)
            answer = str(item.get("answer") or "").strip()
            confidence = float(item.get("confidence") or 0.0)
            if field is None or not answer or confidence < min_conf:
                continue
            kind = str(getattr(field, "kind", "") or "").casefold()
            if kind in {"password", "file", "hidden"}:
                continue

            # V63 semantic firewall applies to autopilot repairs too.  The audit
            # model may point at a field, but it is never allowed to invent or
            # cross-wire boring identity/contact facts, nor to fill honeypots.
            try:
                if hasattr(form, "_is_explicit_blank_field") and form._is_explicit_blank_field(field):
                    continue
                if hasattr(form, "_semantic_profile_kind"):
                    semantic = str(form._semantic_profile_kind(field) or "")
                else:
                    semantic = ""
                if semantic and hasattr(form, "_deterministic_profile_answer"):
                    deterministic = form._deterministic_profile_answer(field)
                    if deterministic:
                        answer = str(deterministic)
                    else:
                        continue
                if hasattr(form, "_answer_shape_safe") and not form._answer_shape_safe(field, answer):
                    self.log(f"[AI-AUDIT] {field_id} semantic guard rejected repair")
                    continue
            except Exception:
                continue
            try:
                if (
                    hasattr(form, "_operation_already_accepted")
                    and form._operation_already_accepted(field)
                ):
                    self.log(
                        f"[AI-AUDIT] {field_id} already accepted; repair suppressed"
                    )
                    continue
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "audit_form")
            options = list(getattr(field, "options", []) or [])
            if options:
                matched = find_option(answer, options)
                if matched is None:
                    failed.append(f"{field_id}: option mismatch")
                    continue
                answer = matched
            try:
                form.scroll_to_field(field.key)
                form.fill_field(field, answer)
                page.wait_for_timeout(90)
                verified = form._verify_field(field) if hasattr(form, "_verify_field") else None
                if verified is not None:
                    if hasattr(form, "_field_effectively_answered"):
                        accepted = bool(form._field_effectively_answered(
                            verified, expected_answer=answer
                        ))
                    else:
                        accepted = bool(verified.answered and verified.valid)
                    if not accepted:
                        failed.append(f"{field_id}: validation remained")
                        continue
                applied += 1
                try:
                    if hasattr(form, "_record_successful_operation"):
                        form._record_successful_operation(field, answer)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "audit_form")
                try:
                    if hasattr(form, "_queue_learning_candidate") and kind != "password":
                        form._queue_learning_candidate(
                            field,
                            answer,
                            {
                                "source": "AI_AUDIT",
                                "intent": str(item.get("intent") or ""),
                                "confidence": float(item.get("confidence") or 0.0),
                            },
                        )
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "audit_form")
                self.log(f"[AI-AUDIT] repaired {field_id} {field.label}: {answer[:100]}")
            except Exception as exc:  # noqa: BLE001
                failed.append(f"{field_id}: {type(exc).__name__}")

        try:
            blockers = list(form.required_unanswered())
        except Exception:
            blockers = []
        status = str(decision.get("status") or "uncertain").casefold()
        ready = not blockers and status in {"ready", "fix"}
        result = {
            "ready": ready,
            "status": status,
            "repairs": applied,
            "failed_repairs": failed,
            "blockers": [str(getattr(x, "label", "") or "") for x in blockers[:8]],
            "confidence": float(decision.get("confidence") or 0.0),
            "reason": str(decision.get("short_reason") or "")[:300],
        }
        # Cache only after repairs against the NEW state; otherwise a repaired
        # pre-state would be incorrectly reused after DOM values changed.
        if applied == 0:
            self._autopilot_last_audit_fp[cache_key] = fingerprint
            self._autopilot_last_audit[cache_key] = dict(result)
            self._autopilot_audit_by_fp[(job_key, fingerprint)] = dict(result)
        return result

    def autopilot_click(
        self,
        page: Any,
        form: Any,
        *,
        job_id: str = "",
        ats: str = "",
        stage: str = "",
        purpose: str = "transition",
        allow_final_submit: bool = False,
        known_facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Let AI choose and click one CURRENT observed DOM action safely.

        The model gets only ephemeral action ids. ActionExecutor rejects stale
        ids, selectors, security controls and account-sensitive targets. Final
        submit is permitted only when the caller explicitly supplies the
        pre-flight gate for this exact step.
        """
        autopilot = getattr(self.config, "autopilot", None)
        if not (self.enabled and autopilot and autopilot.enabled and autopilot.allow_observed_clicks):
            return {"executed": False, "reason": "autopilot clicks disabled"}
        import json
        job_key = str(job_id or "__default_job__")
        limit = int(getattr(autopilot, "max_click_calls_per_job", 0) or 0)
        used = int(self._autopilot_click_calls_by_job.get(job_key, 0))
        if limit > 0 and used >= limit:
            return {"executed": False, "reason": "click budget exhausted"}
        try:
            observer = PageObserver(
                page, form=form,
                limits=ObserverLimits(
                    max_input_chars=min(self.config.budget.max_input_chars, 12000),
                    max_fields=min(self.config.budget.max_observed_fields, 32),
                    max_actions=min(self.config.budget.max_visible_actions, 40),
                    max_events=6,
                    max_options=min(self.config.budget.max_options_per_field, 12),
                ),
            )
            before = observer.observe(
                ats=ats, stage=stage, result_code=f"autopilot_{purpose}",
                profile_facts=sanitize_known_facts(dict(known_facts or {})),
                unresolved_only=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {"executed": False, "reason": f"observation failed: {type(exc).__name__}"}

        candidates = []
        for action in before.actions:
            restricted = str(action.restricted or "")
            if restricted in {"security", "account"}:
                continue
            if restricted == "final_submit" and not allow_final_submit:
                continue
            candidates.append(action)
        if not candidates:
            return {"executed": False, "reason": "no safe observed actions"}

        payload = {
            "purpose": purpose,
            "allow_final_submit": bool(allow_final_submit),
            "fields": [f.to_payload() for f in before.fields[:32]],
            "actions": [a.to_payload() for a in candidates[:40]],
            "validation": list(before.validation_messages[:10]),
        }
        schema = {
            "name": "autopilot_click_choice", "strict": True,
            "schema": {
                "type": "object", "additionalProperties": False,
                "required": ["status", "action_id", "confidence", "short_reason"],
                "properties": {
                    "status": {"type": "string", "enum": ["click", "wait", "no_safe_action"]},
                    "action_id": {"type": "string"},
                    "confidence": {"type": "number"},
                    "short_reason": {"type": "string"},
                },
            },
        }
        system = (
            "You control ONE bounded click in a job-application browser. Choose only from supplied action ids. "
            "Never invent selectors/coordinates. Prefer the action that advances the active application: Apply/Start on landing, Next/Continue on multi-step forms, or Submit only when allow_final_submit=true and fields show no unresolved validation. "
            "Never choose Back/Cancel/Delete/Remove/Sign out, security/CAPTCHA, account/password, marketing/newsletter controls. "
            "If no safe advancing action exists return no_safe_action. Return JSON only."
        )
        factory = build_provider_factory(self.config, self._transport)
        min_conf = float(getattr(autopilot, "min_click_confidence", 0.78) or 0.78)
        decision: dict[str, Any] = {}
        click_budget = CallBudget()
        for role in (
            *TEXT_CASCADE_ROLES,
        ):
            if (
                limit > 0
                and int(self._autopilot_click_calls_by_job.get(job_key, 0)) >= limit
            ):
                break
            model = self.config.model_for(role)
            if model is None:
                continue
            try:
                provider = factory(self.config.routing.get(role, role), model)
                response = provider.complete(
                    [
                        {"role": "system", "content": system},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=schema if model.response_mode == "strict_json_schema" else None,
                    max_tokens=300,
                )
                self._autopilot_click_calls_by_job[job_key] = int(self._autopilot_click_calls_by_job.get(job_key, 0)) + 1
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("click response is not object")
                decision = data
                click_budget.spend()
                stated = read_confidence(data)
                status = str(data.get("status") or "")
                self.log(
                    f"[AI-CLICK] purpose={purpose} role={role} status={status} "
                    f"conf={'n/a' if stated is None else format(stated, '.2f')}"
                )
                obs.event(
                    "ai.click_decision",
                    role=role,
                    purpose=purpose,
                    status=status,
                    confidence=stated,
                    confidence_stated=stated is not None,
                    action_id=str(data.get("action_id") or "") or None,
                    calls_used=click_budget.used,
                )
                # A model that named an action but omitted `confidence` has
                # decided; it has not expressed doubt. Treating that as 0.0 both
                # escalated needlessly and, below, discarded the click outright.
                if status == "click" and accept(
                    stated, min_conf, answer_is_complete=bool(data.get("action_id"))
                ):
                    break
                if status == "no_safe_action" and accept(stated, min_conf):
                    return {"executed": False, "reason": str(data.get("short_reason") or "")}
                if click_budget.exhausted:
                    obs.event(
                        "ai.escalation_capped",
                        level="WARNING",
                        where="autopilot_click",
                        calls_used=click_budget.used,
                        purpose=purpose,
                    )
                    break
            except ProviderError as exc:
                self.log(f"[AI-CLICK] {role} unavailable: {getattr(exc, 'category', type(exc).__name__)}")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-CLICK] {role} failed: {type(exc).__name__}: {exc}")
        if not decision or str(decision.get("status") or "") != "click":
            return {"executed": False, "reason": "no confident click decision"}
        stated = read_confidence(decision)
        if not accept(stated, min_conf, answer_is_complete=bool(decision.get("action_id"))):
            obs.event(
                "ai.click_rejected",
                level="WARNING",
                purpose=purpose,
                confidence=stated,
                min_conf=min_conf,
                reason="below threshold",
            )
            return {"executed": False, "reason": "click confidence below threshold"}
        # Downstream policy compares against its own thresholds, so an unstated
        # confidence is passed as exactly the bar it had to clear rather than as
        # a fabricated certainty.
        confidence = stated if stated is not None else float(min_conf)
        action_id = str(decision.get("action_id") or "")
        observed = before.action_by_id(action_id)
        if observed is None:
            return {"executed": False, "reason": "unknown action id"}
        if observed.restricted in {"security", "account"}:
            return {"executed": False, "reason": f"restricted action: {observed.restricted}"}
        is_final = observed.restricted == "final_submit"
        if is_final and not allow_final_submit:
            return {"executed": False, "reason": "final submit preflight gate absent"}

        executor = ActionExecutor(
            page, observer.registry, form=form,
            policy=ExecutorPolicy(
                allow_visual_click=False,
                allow_final_submit_click=bool(allow_final_submit),
                allow_account_sensitive_actions=False,
                settle_ms=250,
            ),
            viewport=before.viewport,
        )
        action = AIAction(
            action=ActionType.CLICK,
            observation_id=before.observation_id,
            element_id=action_id,
            reason=str(decision.get("short_reason") or "")[:300],
        )
        result = executor.execute(action, confidence=confidence)
        if not result.executed:
            return {"executed": False, "reason": result.error or result.detail}
        try:
            after = observer.observe(ats=ats, stage=stage, result_code=f"autopilot_{purpose}_after", unresolved_only=False)
            evidence = self.verifier.verify(before, after)
            progressed = bool(evidence.progressed)
        except Exception:
            progressed = False
        return {
            "executed": True,
            "progressed": progressed,
            "final_submit": is_final,
            "target": observed.text,
            "action_id": action_id,
            "confidence": confidence,
            "reason": str(decision.get("short_reason") or "")[:300],
        }

    def supervise_page(
        self,
        page: Any,
        form: Any,
        *,
        job_id: str = "",
        ats: str = "",
        stage: str = "",
        known_facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Classify the current live page whenever its structural state changes.

        This is deliberately advisory: the deterministic engine still owns all
        browser execution and final-submit policy.  The supervisor's job is to
        tell the adapter whether it is looking at a landing page, an active
        application form, OAuth/account UI, validation errors, or a submitted
        confirmation.  Identical fingerprints are cached so filling one input
        does not burn another model call.
        """
        if not self.enabled:
            return {}
        import json

        job_key = str(job_id or "__default_job__")
        limit = int(
            getattr(self.config.budget, "max_page_supervisor_calls_per_job", 0) or 0
        )
        used = int(self._supervisor_calls_by_job.get(job_key, 0))
        try:
            observer = PageObserver(
                page,
                form=form,
                limits=ObserverLimits(
                    max_input_chars=min(self.config.budget.max_input_chars, 12_000),
                    max_fields=min(self.config.budget.max_observed_fields, 28),
                    max_actions=min(self.config.budget.max_visible_actions, 28),
                    max_events=min(self.config.budget.max_recent_events, 6),
                    max_options=min(self.config.budget.max_options_per_field, 10),
                ),
            )
            observation = observer.observe(
                ats=ats,
                stage=stage,
                result_code="page_supervisor",
                profile_facts=sanitize_known_facts(dict(known_facts or {})),
                unresolved_only=False,
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[AI-SUPERVISOR] observation failed: {type(exc).__name__}: {exc}")
            return {}

        # Supervisor cadence follows structural page changes, not every typed
        # value.  This deliberately excludes state_signature/value digests and
        # unanswered counts so filling First Name does not trigger another LLM
        # call, while URL/field/action/error changes still do.
        fp = observation.fingerprint
        fingerprint = str((
            fp.url_path, fp.title, fp.body_hash, fp.field_count, fp.error_signature
        ))
        if self._supervisor_last_fp.get(job_key) == fingerprint:
            cached = dict(self._supervisor_last_decision.get(job_key) or {})
            if cached:
                cached["cached"] = True
            return cached
        self._supervisor_last_fp[job_key] = fingerprint

        # A changed page should normally be classified by AI, but never let a
        # supervisor budget exhaustion break the deterministic application.
        if limit > 0 and used >= limit:
            self.log(f"[AI-SUPERVISOR] budget exhausted job={job_key} ({used}/{limit})")
            return {}

        payload = observation.to_payload()
        # Keep the supervisor cheap: field values are already summarized/redacted
        # by PageObserver and this payload contains no raw HTML.
        schema = {
            "name": "page_supervisor_state",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["page_type", "next_action", "target_text", "confidence", "short_reason"],
                "properties": {
                    "page_type": {"type": "string", "enum": [
                        "landing", "application_form", "multistep_form",
                        "account_login", "google_oauth", "validation_error",
                        "submitted", "security_manual", "unknown"
                    ]},
                    "next_action": {"type": "string", "enum": [
                        "run_form", "click_apply", "click_continue",
                        "handle_account", "fix_validation", "submitted",
                        "wait", "recover", "manual_security"
                    ]},
                    "target_text": {"type": "string"},
                    "confidence": {"type": "number"},
                    "short_reason": {"type": "string"},
                },
            },
        }
        system = (
            "You supervise a browser-based job application. Classify the CURRENT page state from the compact DOM observation. "
            "If visible application fields already exist, page_type must be application_form/multistep_form/validation_error and next_action should be run_form/fix_validation; do NOT tell the engine to search for Apply again. "
            "Use landing/click_apply only when the application form has not been revealed yet. "
            "If Google OAuth/account chooser is visible choose google_oauth/handle_account. "
            "If a success/thank-you/submitted confirmation is visible choose submitted/submitted. "
            "If CAPTCHA, 2FA, verification or security challenge is visible choose security_manual/manual_security. "
            "target_text is optional and, when present, must copy a visible button/link text from actions. "
            "Do not answer application questions here and do not output selectors. Return only JSON."
        )
        factory = build_provider_factory(self.config, self._transport)
        decision: dict[str, Any] = {}
        # A primary and at most one escalation, which is the policy router.py
        # already documents. Provider failures do not count against it: the
        # budget bounds ANSWERS consulted, not attempts, so a rate-limited
        # provider still lets the next one be tried.
        budget = CallBudget()
        for role in (
            *TEXT_CASCADE_ROLES,
        ):
            model = self.config.model_for(role)
            if model is None:
                continue
            try:
                provider = factory(self.config.routing.get(role, role), model)
                response = provider.complete(
                    [
                        {"role": "system", "content": system},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=schema if model.response_mode == "strict_json_schema" else None,
                    max_tokens=260,
                )
                self._supervisor_calls_by_job[job_key] = int(self._supervisor_calls_by_job.get(job_key, 0)) + 1
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("supervisor response is not object")
                budget.spend()
                page_type = str(data.get("page_type") or "unknown")
                stated = read_confidence(data)
                next_action = str(data.get("next_action") or "recover")
                decision = {
                    "page_type": page_type,
                    "next_action": next_action,
                    "target_text": str(data.get("target_text") or "")[:160],
                    "confidence": stated if stated is not None else 0.0,
                    "confidence_stated": stated is not None,
                    "short_reason": str(data.get("short_reason") or "")[:220],
                    "cached": False,
                }
                self.log(
                    f"[AI-SUPERVISOR] state={page_type} action={next_action} "
                    f"target={decision['target_text'][:60]!r} "
                    f"conf={'n/a' if stated is None else format(stated, '.2f')}"
                )
                obs.event(
                    "ai.supervisor_decision",
                    role=role,
                    page_type=page_type,
                    next_action=next_action,
                    confidence=stated,
                    confidence_stated=stated is not None,
                    calls_used=budget.used,
                )
                # FAST is enough unless it explicitly says unknown/low confidence.
                # A model that simply omitted `confidence` has not claimed to be
                # unsure, and escalating on that alone was costing a duplicate
                # call per decision and the rate limits that followed.
                if accept(
                    stated,
                    0.62,
                    answer_is_complete=(page_type != "unknown" and next_action != "recover"),
                ):
                    break
                if budget.exhausted:
                    self.log(
                        f"[AI-SUPERVISOR] escalation budget spent ({budget.used} call(s)); "
                        "using best answer so far"
                    )
                    obs.event(
                        "ai.escalation_capped",
                        level="WARNING",
                        where="supervise_page",
                        calls_used=budget.used,
                        page_type=page_type,
                    )
                    break
            except ProviderError as exc:
                self.log(f"[AI-SUPERVISOR] {role} unavailable: {getattr(exc, 'category', type(exc).__name__)}")
                continue
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-SUPERVISOR] {role} failed: {type(exc).__name__}: {exc}")
                continue

        if decision:
            self._supervisor_last_decision[job_key] = dict(decision)
        return decision

    def resolve_field_action(
        self,
        field: Any,
        form_state: dict[str, Any] | None,
        *,
        job_id: str = "",
        ats: str = "",
        host: str = "",
        known_facts: dict[str, Any] | None = None,
        applicant_context: dict[str, Any] | None = None,
        job_context: dict[str, Any] | None = None,
        allowed_fact_keys: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Form Agent v2: reason over the full form, act on one field only."""
        if not self.enabled:
            return None

        # An upload control is never a semantic question. No action a model can
        # name is compatible with kind=file (see action_compatible), so asking
        # burned the whole provider cascade on one field and the ordered cursor
        # never advanced past it - the run looked frozen with the form on
        # screen and nothing typed. Hand it straight back to the deterministic
        # file path instead of paying for a guaranteed rejection.
        if str(getattr(field, "kind", "") or "").casefold() == "file":
            self.log(
                "[FORM-AGENT] dosya alani AI'a sorulmaz; "
                "deterministik yukleme yoluna birakildi"
            )
            self.last_answer_meta = {}
            # None means "AI has nothing to say here", which is exactly the
            # state the deterministic uploader already knows how to handle.
            return None

        # Metadata is consumed by FormEngine immediately after this call.  It
        # must describe this field only; provider failure/manual escalation may
        # otherwise leak a previous field's intent into the feedback ledger.
        self.last_answer_meta = {}
        import json

        facts = sanitize_known_facts(dict(known_facts or {}), allowed_keys=allowed_fact_keys)
        applicant = dict(applicant_context or {}) if isinstance(applicant_context, dict) else {}
        job = dict(job_context or {}) if isinstance(job_context, dict) else {}
        options = [str(x)[:180] for x in list(getattr(field, "options", []) or [])[:120]]
        intent = classify_intent(
            str(getattr(field, "label", "") or ""),
            str(getattr(field, "context_text", "") or ""),
            kind=str(getattr(field, "kind", "") or ""),
            options=options,
        )

        deterministic = policy_action(
            intent,
            options=options,
            facts=facts,
            applicant=applicant,
            job=job,
            required=bool(getattr(field, "required", False)),
            question=str(getattr(field, "label", "") or ""),
        )
        if deterministic:
            out = dict(deterministic)
            out["source"] = "policy"
            self.log(
                f"[FORM-AGENT] no-token policy intent={intent} "
                f"action={out.get('action')} value={str(out.get('value') or '')[:90]}"
            )
            return out

        # V68 PROFILE FACT FAIL-CLOSED.  PROFILE_* fields are factual identity/
        # contact data, not reasoning tasks.  If deterministic profile grounding
        # could not produce a valid option/value, an LLM is explicitly forbidden
        # from inventing a substitute (e.g. Province=Global when profile says
        # Istanbul). Hand control back to deterministic/manual recovery instead.
        if str(intent or '').startswith("PROFILE_"):
            return {
                "status": "manual_required",
                "intent": intent,
                "action": "manual_required",
                "value": "",
                "confidence": 1.0,
                "grounding_keys": [],
                "short_reason": "authoritative profile fact could not be mapped to the live control",
                "source": "profile_guard",
            }

        state = dict(form_state or {})
        rejected = self.rejected_for(
            field, str(getattr(field, "label", "") or ""), host=host, ats=ats
        )
        current_field = {
            "label": str(getattr(field, "label", "") or "")[:500],
            "kind": str(getattr(field, "kind", "") or "")[:40],
            "required": bool(getattr(field, "required", False)),
            "value": str(getattr(field, "value", "") or "")[:220],
            "error": str(getattr(field, "error", "") or "")[:360],
            "options": options,
            "context": str(getattr(field, "context_text", "") or "")[:1200],
            "intent_hint": intent,
            "previously_rejected": rejected,
        }
        job_key = str(job_id or "__default_job__")

        # First derive the form's semantic/option structure. On the first visit
        # it goes to AI as one compact FULL_SNAPSHOT. Later fields receive only
        # the cached semantics map plus their live delta. This reduces repeated
        # input without caching/executing future answers.
        first_pass, _ = prepare_payload(
            form_state=state,
            current_field=current_field,
            facts=facts,
            applicant=applicant,
            job=job,
            host=host,
            ats=ats,
            rejected=rejected,
            manifest=None,
        )
        manifest_key = (job_key, first_pass.structure_id)
        prepared, compact_rows = prepare_payload(
            form_state=state,
            current_field=current_field,
            facts=facts,
            applicant=applicant,
            job=job,
            host=host,
            ats=ats,
            rejected=rejected,
            manifest=self._form_context_cache.get(manifest_key),
        )
        payload = prepared.payload
        signature = json.dumps(
            {
                "structure_id": prepared.structure_id,
                "mode": prepared.mode,
                "current_index": state.get("current_index"),
                "current": current_field,
                "live_delta": payload.get("live_delta", {}),
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        cache_key = (job_key, signature)
        cached = self._form_agent_plan_cache.get(cache_key)
        if cached:
            out = dict(cached)
            out["cached"] = True
            return out
        failed_until = float(self._form_agent_failure_cache.get(cache_key, 0.0) or 0.0)
        if failed_until > time.monotonic():
            self.log(
                "[AI-CONTEXT] identical exhausted field suppressed; "
                f"retry_in={failed_until - time.monotonic():.1f}s"
            )
            return {
                "status": "provider_unavailable", "intent": intent,
                "action": "provider_unavailable", "value": "",
                "confidence": 0.0, "grounding_keys": [],
                "short_reason": "identical provider cascade is in short cooldown",
                "source": "provider_guard",
            }
        self._form_agent_failure_cache.pop(cache_key, None)

        schema = {
            "name": "form_agent_next_action",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "status", "intent", "action", "value", "confidence",
                    "grounding_keys", "short_reason"
                ],
                "properties": {
                    "status": {"type": "string", "enum": ["planned", "manual_required"]},
                    "intent": {"type": "string"},
                    "action": {
                        "type": "string",
                        "enum": [
                            "select_option", "fill_text", "fill_number", "fill_date",
                            "check", "uncheck", "skip_optional", "manual_required"
                        ],
                    },
                    "value": {"type": "string"},
                    "confidence": {"type": "number"},
                    "grounding_keys": {"type": "array", "items": {"type": "string"}},
                    "short_reason": {"type": "string"},
                },
            },
        }
        system = (
            "You are Form Agent v2 for a real job application. You can SEE the entire ordered form, "
            "but you may plan exactly ONE action for CURRENT_FIELD only. The browser executes it, verifies it, "
            "re-observes the DOM, and asks again for the next unresolved field. "
            "First understand the QUESTION INTENT, then choose the browser value. Never confuse a question subject with its answer domain. "
            "CURRENT_FIELD.label and CURRENT_FIELD.kind are authoritative for what the current control IS. Nearby/context text may explain a short ambiguous label, but must NEVER override an explicit own label such as First Name, Last Name, Email, Phone, Salary, Current Company, Country or LinkedIn Profile. "
            "PROFILE_* identity/contact intents must use supplied applicant facts only; never answer them with Yes/No, sponsorship, a country name, or text borrowed from a neighboring question. "
            "CRITICAL: 'Are you legally authorized to work in the country in which this role is located?' is WORK_AUTHORIZATION. "
            "Answer it with a compatible yes/no/authorization option; NEVER with Turkey, Germany, USA or any country name. "
            "WORK_AUTHORIZATION and VISA_SPONSORSHIP are different intents. Use supplied legal-policy facts only. "
            "For residence/citizenship selectors, inspect CURRENT_FIELD.options. If the applicant country is absent but a visible Other/Not listed option exists, "
            "select that exact option. The following conditional country text field must be filled on the NEXT turn, not now. "
            "For any select/radio/combobox action, value MUST exactly match one CURRENT_FIELD.options string whenever options are present. Never invent a hidden option. "
            "CURRENT_FIELD.previously_rejected contains answers the live form already rejected. Never repeat those answers unless the visible option set or validation state changed in a way that proves the old rejection is obsolete. "
            "Use dependency hints and nearby fields to understand If Yes / If No / If Other chains, but never skip ahead. "
            "Future-opportunity/talent-pool retention is separate from marketing/newsletters; respect the supplied policy facts. "
            "Privacy/data-processing consent for evaluating the application is separate from marketing. "
            "Treat conditional chains as state machines: If Other/If Yes/If No fields depend on their parent value; never answer a disabled/inapplicable child. "
            "Do not infer disability, health, criminal history, ethnicity, religion, sexual orientation, or other sensitive personal facts. Required sensitive facts -> manual_required; optional voluntary demographics -> skip_optional. "
            "For ordinary professional questions, use work history/career evidence truthfully and prefer the most role-relevant evidence. "
            "For a required identity/legal fact that is genuinely absent, return manual_required; never fabricate. "
            "For a genuinely inapplicable OPTIONAL field, return skip_optional. "
            "Before returning: verify (1) intent matches the question, (2) action matches control type, (3) select/radio value is a visible option, "
            "(4) answer is grounded in supplied facts/policies, and (5) it does not contradict earlier visible fields. "
            "grounding_keys are short citations to supplied facts/policies, not hidden reasoning. "
            "When context_mode is FULL_SNAPSHOT, analyze the whole supplied form as context but still return only the ONE current-field plan defined by the schema. "
            "The runtime builds and caches its own semantics-only manifest, so do not repeat the form or emit future-field answers/actions. "
            "When context_mode is DELTA_FROM_FORM_MANIFEST, use its semantic map and current live delta; do not ask for the full form again. "
            "Use only the supplied page/profile/job data. Do not browse the web, run code, or call external tools. Return concise JSON only."
        )

        factory = build_provider_factory(self.config, self._transport)
        saved_chars = max(0, prepared.full_payload_chars - prepared.payload_chars)
        self.log(
            f"[AI-CONTEXT] mode={prepared.mode} structure={prepared.structure_id} "
            f"chars={prepared.payload_chars} saved={saved_chars}"
        )

        def _call_form_provider(
            role: str, route: str, model: Any, *, relaxed_json: bool = False,
        ) -> Any:
            """One provider attempt with role-specific payload compatibility."""
            effective_model = (
                replace(model, response_mode="") if relaxed_json else model
            )
            provider = factory(route, effective_model)
            oversized = (
                int(prepared.payload_chars or 0)
                > _FORM_PAYLOAD_COMPACT_THRESHOLD_CHARS
            )
            use_compact = oversized or role in _COMPACT_FORM_PROVIDER_ROLES
            provider_payload = compact_form_payload_for_provider(
                payload, role, force=oversized
            )
            provider_system = (
                compact_form_system_prompt() if use_compact else system
            )
            user_payload = json.dumps(
                provider_payload, ensure_ascii=False, default=str,
                **({"separators": (",", ":")} if use_compact else {}),
            )
            # Logged for every attempt, compacted or not: this is the last
            # line written before the HTTP call, so a route that never returns
            # is named in the log instead of leaving a silent gap.
            self.log(
                f"[AI-PAYLOAD] role={role} "
                f"packet={'compact' if use_compact else 'full'} "
                f"sent_chars={len(user_payload)} "
                f"prepared_chars={prepared.payload_chars}"
                + (" (oversized -> compacted)" if oversized else "")
            )
            if role == "compound":
                self.log(
                    "[AI-COMPOUND] phase=request "
                    f"model={str(getattr(effective_model, 'model', '') or '')} "
                    f"chars={len(user_payload)} relaxed={bool(relaxed_json)}"
                )
            if str(getattr(effective_model, "model", "") or "").casefold() == "qwen/qwen3.6-27b":
                messages = [{
                    "role": "user",
                    "content": provider_system + "\n\nFORM STATE JSON:\n" + user_payload,
                }]
            else:
                messages = [
                    {"role": "system", "content": provider_system},
                    {"role": "user", "content": user_payload},
                ]
            return provider.complete(
                messages,
                difficult=(role != "fast"),
                json_schema=(
                    schema
                    if not relaxed_json
                    and effective_model.response_mode == "strict_json_schema"
                    else None
                ),
                # The response is one action, never a repeated form manifest.
                max_tokens=completion_budget(model, (
                    # A free-text box asks for a paragraph, not a value. At 400
                    # the model runs out mid-string: gpt-oss then answers HTTP
                    # 400 json_validate_failed (its own output no longer
                    # matches the schema) and a JSON-mode route returns a
                    # truncated object. Both were observed on one German
                    # "tell us about yourself" textarea.
                    1100 if str(getattr(field, "kind", "") or "").casefold()
                    in {"textarea", "contenteditable"}
                    else 800 if role in {"gemini", "gemini_lite"}
                    # This was 400, on the belief that Groq charges the
                    # REQUESTED max_tokens against its rate limit. Measured
                    # against the live account: it does not. Asking for 6000
                    # and using 202 cost 214 tokens of budget. What the 429
                    # actually names is a different limit entirely --
                    # "on tokens per day (TPD): Limit 200000, Used 199936,
                    # Requested 1064" -- a per-MODEL daily bucket, where
                    # ``Requested`` is admission control (input + max_tokens
                    # must still fit in what is left), not a charge.
                    #
                    # So a tight ceiling bought no throughput and did cost
                    # answers: a live probe measured gpt-oss emitting 391
                    # completion tokens on an ordinary select, nine short of
                    # being truncated. 700 matches the field path and still
                    # leaves admission headroom.
                    else 700
                )),
                has_image=False,
            )

        cascade_deadline = time.monotonic() + _FORM_AGENT_CASCADE_BUDGET_SECONDS
        # A plan that passed every firewall but not its route's confidence gate
        # is still a validated plan. Keeping the best one costs nothing and is
        # what the field falls back to instead of a manual stop.
        best_plan: dict[str, Any] | None = None
        optional_skip_votes = 0
        for role in (
            *TEXT_CASCADE_ROLES,
        ):
            route = str(self.config.routing.get(role, role) or "").strip()
            if not route:
                continue
            model = self.config.model_for(role)
            if model is None:
                continue
            if "replace_me" in str(getattr(model, "model", "") or "").casefold():
                continue
            if "replace_me" in str(getattr(model, "base_url", "") or "").casefold():
                continue
            if time.monotonic() >= cascade_deadline:
                self.log(
                    f"[FORM-AGENT] cascade budget of "
                    f"{_FORM_AGENT_CASCADE_BUDGET_SECONDS:.0f}s spent; "
                    f"{role} and any later route skipped"
                )
                break
            role_started = time.monotonic()
            try:
                try:
                    response = _call_form_provider(role, route, model)
                except ProviderBadRequest as first_error:
                    message = str(first_error).casefold()
                    json_contract_error = (
                        "json_validate_failed" in message
                        or "failed to validate json" in message
                        or "structured output" in message
                    )
                    if not json_contract_error:
                        raise
                    # GPT-OSS/Gemini structured-output validation can reject a
                    # semantically valid request before inference. Retry the
                    # same model once in plain JSON mode; downstream intent,
                    # action, visible-option and grounding firewalls still run.
                    self.log(
                        f"[FORM-AGENT-COMPAT] {role} structured JSON rejected; "
                        "retrying once with relaxed JSON"
                    )
                    response = _call_form_provider(
                        role, route, model, relaxed_json=True
                    )
                if role == "compound":
                    served_by = ",".join(
                        str(item) for item in response.underlying_models
                    ) or str(response.model or "unknown")
                    self.log(
                        "[AI-COMPOUND] phase=success "
                        f"requested={str(getattr(model, 'model', '') or '')} "
                        f"served_by={served_by[:320]} "
                        f"tools={int(response.executed_tool_count)} "
                        f"in={int(response.usage.input_tokens)} "
                        f"out={int(response.usage.output_tokens)} "
                        f"http_attempts={int(response.attempts)}"
                    )
                if self.memory is not None:
                    try:
                        self.memory.record_usage(ModelUsage(
                            model=response.model,
                            route=f"form_agent_{role}",
                            input_tokens=response.usage.input_tokens,
                            output_tokens=response.usage.output_tokens,
                            cached_tokens=response.usage.cached_tokens,
                            latency_ms=response.latency_ms,
                            retries=response.retries,
                            outcome="ok",
                        ))
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "resolve_field_action")
                data = unwrap_json_object(response.json())
                if data is None:
                    raise ValueError("form-agent response is not object")
                if prepared.mode == "full":
                    supplied_manifest = data.get("form_manifest")
                    self._form_context_cache[manifest_key] = normalize_manifest(
                        supplied_manifest if isinstance(supplied_manifest, dict) else {},
                        compact_rows,
                        applicant=applicant, job=job,
                    )
                    if isinstance(supplied_manifest, dict):
                        self.log(
                            f"[AI-CONTEXT] manifest stored structure={prepared.structure_id} "
                            f"fields={len(compact_rows)} role={role}"
                        )
                    else:
                        # The manifest contains semantics/dependencies only, no
                        # future answers.  A conservative local version is safe
                        # to cache while the provider's CURRENT_FIELD decision
                        # still passes every existing intent/action/option gate.
                        self.log(
                            f"[AI-CONTEXT] {role} omitted manifest; local semantic "
                            "manifest stored, current plan retained"
                        )
                status = str(data.get("status") or "").casefold()
                action = str(data.get("action") or "").casefold().strip()
                if action not in _FORM_AGENT_ACTIONS and action != "manual_required":
                    synonym = _FORM_AGENT_ACTION_SYNONYMS.get(
                        action.replace("-", "_").replace(" ", "_")
                    )
                    if synonym:
                        self.log(
                            f"[FORM-AGENT] {role} action={action!r} read as {synonym}"
                        )
                        action = synonym
                value = str(data.get("value") or "").strip()
                ai_intent = str(data.get("intent") or intent or "UNKNOWN").upper()[:80]
                try:
                    confidence = float(data.get("confidence") or 0.0)
                except (TypeError, ValueError):
                    # "high" is not a number, but it is also not a reason to
                    # throw the whole plan away; the gates below decide.
                    confidence = 0.0

                # V67 INTENT LOCK.  A high-confidence own-label classifier is a
                # semantic boundary, not a suggestion.  Providers may use full
                # form context for reasoning, but cannot relabel an explicit
                # First Name/Email/Work Authorization field as Visa Sponsorship.
                if intent != "UNKNOWN" and ai_intent != intent:
                    self.log(
                        f"[FORM-AGENT] {role} intent drift rejected: "
                        f"locked={intent} model={ai_intent}; escalating"
                    )
                    continue
                if intent != "UNKNOWN":
                    ai_intent = intent

                # STATUS IS NOT ALWAYS THERE.  Only gpt-oss and Gemini enforce
                # the strict schema; every other route answers in plain JSON
                # mode, and so does gpt-oss after a json_validate_failed
                # relaxed retry. Those responses routinely omit `status` or
                # name it something else, and the packet was then dropped
                # WITHOUT A LOG LINE: one live textarea burned fast, heavy and
                # gemini, printed nothing but their three payload lines, and
                # left the form untouched. `action` is what the executor
                # actually needs, so derive the status from it and say so.
                if status not in {"planned", "manual_required"}:
                    derived = (
                        "manual_required" if action == "manual_required"
                        else "planned" if action in _FORM_AGENT_ACTIONS
                        else ""
                    )
                    if not derived:
                        self.log(
                            f"[FORM-AGENT] {role} unusable response "
                            f"status={status or 'missing'!r} "
                            f"action={action or 'missing'!r} "
                            f"keys={sorted(str(key) for key in data)[:8]}; "
                            "escalating"
                        )
                        continue
                    self.log(
                        f"[FORM-AGENT] {role} status={status or 'missing'!r} "
                        f"read as {derived} from action={action}"
                    )
                    status = derived

                if status == "manual_required" or action == "manual_required":
                    if confidence >= 0.72:
                        plan = {
                            "status": "manual_required", "intent": ai_intent,
                            "action": "manual_required", "value": "",
                            "confidence": confidence,
                            "grounding_keys": [str(x)[:80] for x in list(data.get("grounding_keys") or [])[:12]],
                            "short_reason": str(data.get("short_reason") or "")[:240],
                            "source": f"ai:{role}",
                        }
                        self._form_agent_plan_cache[cache_key] = dict(plan)
                        self._form_agent_failure_cache.pop(cache_key, None)
                        return plan
                    self.log(f"[FORM-AGENT] {role} requested low-confidence manual intent={ai_intent}; escalating")
                    continue
                # `status` is now necessarily "planned": it was normalised
                # above and the manual branch always returns or escalates.
                if (
                    action == "skip_optional"
                    and not bool(getattr(field, "required", False))
                    and str(getattr(field, "kind", "") or "").casefold()
                    in {"radio", "select", "combobox", "checkbox_group", "textarea"}
                    and bool(str(getattr(field, "label", "") or "").strip())
                ):
                    # V92: a visible application question is part of the
                    # application contract even when the ATS forgot to mark it
                    # required.  Do not let one provider silently skip it and
                    # then advance toward Submit; ask the next independent
                    # provider in this same bounded cascade for a real answer.
                    # Sensitive voluntary demographics and inapplicable
                    # dependency children are handled locally before this path.
                    optional_skip_votes += 1
                    if optional_skip_votes >= _OPTIONAL_SKIP_CONSENSUS:
                        # Independent routes agreeing is evidence, not one
                        # model's laziness. Refusing all of them spent five
                        # providers and thirteen seconds on one optional
                        # question and still left it unanswered.
                        self.log(
                            f"[FORM-AGENT] {optional_skip_votes} routes agree this "
                            f"optional question should be left alone; accepted"
                        )
                        plan = {
                            "status": "planned", "intent": ai_intent,
                            "action": "skip_optional", "value": "",
                            "confidence": max(confidence, 0.75),
                            "grounding_keys": [],
                            "short_reason": "independent routes agreed to skip an optional question",
                            "source": f"ai:{role}:consensus",
                        }
                        self._form_agent_plan_cache[cache_key] = dict(plan)
                        self._form_agent_failure_cache.pop(cache_key, None)
                        return plan
                    self.log(
                        f"[FORM-AGENT] {role} optional-question skip rejected "
                        f"({optional_skip_votes}/{_OPTIONAL_SKIP_CONSENSUS}); "
                        f"intent={ai_intent}; escalating"
                    )
                    continue
                if not action_compatible(str(getattr(field, "kind", "") or ""), action, options):
                    self.log(f"[FORM-AGENT] {role} incompatible action={action} for kind={getattr(field,'kind','')}; escalating")
                    continue
                if action == "select_option":
                    from ..utils import find_option
                    matched = find_option(value, options) if options else None
                    if str(getattr(field, "kind", "") or "").casefold() in {"select", "radio"} and not options:
                        self.log(f"[FORM-AGENT] {role} select action has no observed options; escalating")
                        continue
                    if options and matched is None:
                        self.log(f"[FORM-AGENT] {role} invented/non-visible option {value!r}; escalating")
                        continue
                    if matched:
                        value = matched
                if action not in {"skip_optional", "manual_required"}:
                    if not semantic_compatible(ai_intent, value, options if action == "select_option" else []):
                        self.log(
                            f"[FORM-AGENT] semantic firewall rejected intent={ai_intent} value={value!r}; escalating"
                        )
                        continue
                plan = {
                    "status": "planned",
                    "intent": ai_intent,
                    "action": action,
                    "value": value,
                    "confidence": confidence,
                    "grounding_keys": [str(x)[:80] for x in list(data.get("grounding_keys") or [])[:12]],
                    "short_reason": str(data.get("short_reason") or "")[:240],
                    "source": f"ai:{role}",
                }
                self.log(
                    f"[FORM-AGENT] role={role} intent={ai_intent} action={action} "
                    f"value={value[:90]!r} conf={confidence:.2f}"
                )
                if confidence >= (
                    0.64 if role in RELAXED_GATE_ROLES else 0.70
                ) or action == "skip_optional":
                    self._form_agent_plan_cache[cache_key] = dict(plan)
                    self._form_agent_failure_cache.pop(cache_key, None)
                    return plan
                self.log(
                    f"[FORM-AGENT] {role} conf={confidence:.2f} below its route "
                    "gate; kept as fallback and escalating"
                )
                if confidence > float((best_plan or {}).get("confidence") or -1.0):
                    best_plan = dict(plan)
            except ProviderError as exc:
                retry_after = float(
                    getattr(exc, "retry_after_seconds", 0.0) or 0.0
                )
                retry_note = f" retry_after={retry_after:.1f}s" if retry_after else ""
                if role == "compound":
                    self.log(
                        "[AI-COMPOUND] phase=failure "
                        f"category={getattr(exc, 'category', type(exc).__name__)} "
                        f"http_attempts={int(getattr(exc, 'attempts', 0) or 0)} "
                        f"from_cooldown={bool(getattr(exc, 'from_cooldown', False))}"
                        f"{retry_note}"
                    )
                self.log(
                    f"[FORM-AGENT] {role} unavailable after "
                    f"{time.monotonic() - role_started:.1f}s: "
                    f"{getattr(exc, 'category', type(exc).__name__)}"
                    f"{retry_note} {str(exc)[:260]}"
                )
                if self.memory is not None:
                    try:
                        self.memory.record_usage(ModelUsage(
                            model=str(getattr(model, "model", "") or getattr(model, "name", "")),
                            route=f"form_agent_{role}",
                            retries=int(getattr(exc, "retries", 0) or 0),
                            outcome=(
                                "provider_cooldown"
                                if bool(getattr(exc, "from_cooldown", False))
                                else str(getattr(exc, "category", type(exc).__name__))
                            ),
                        ))
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "resolve_field_action")
                continue
            except Exception as exc:  # noqa: BLE001
                self.log(
                    f"[FORM-AGENT] {role} failed after "
                    f"{time.monotonic() - role_started:.1f}s: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue
        if best_plan is not None:
            # Every firewall already passed on this plan - intent lock, action
            # compatibility, exact visible option, semantic check - and the
            # live DOM still verifies it after execution. Only the route's own
            # confidence gate stopped it, and the alternative is a manual stop.
            fallback = dict(best_plan)
            fallback["source"] = f"{fallback.get('source') or 'ai'}:below_gate"
            self.log(
                "[FORM-AGENT] every route exhausted; using the best validated "
                f"plan action={fallback.get('action')} "
                f"value={str(fallback.get('value') or '')[:60]!r} "
                f"conf={float(fallback.get('confidence') or 0.0):.2f}"
            )
            self._form_agent_plan_cache[cache_key] = dict(fallback)
            self._form_agent_failure_cache.pop(cache_key, None)
            return fallback
        # The full-form planner already exhausted every configured route for
        # this exact current field. Tell FormEngine explicitly so it does not
        # immediately repeat the same provider cascade through the legacy
        # field-only resolver. A later live DOM change gets a new signature and
        # may try again normally.
        self._form_agent_failure_cache[cache_key] = time.monotonic() + 45.0
        return {
            "status": "provider_unavailable",
            "intent": intent,
            "action": "provider_unavailable",
            "value": "",
            "confidence": 0.0,
            "grounding_keys": [],
            "short_reason": "all configured form-agent routes were exhausted",
            "source": "provider_guard",
        }

    def resolve_field_answer(
        self,
        field: Any,
        *,
        job_id: str = "",
        ats: str = "",
        host: str = "",
        known_facts: dict[str, Any] | None = None,
        applicant_context: dict[str, Any] | None = None,
        job_context: dict[str, Any] | None = None,
        allowed_fact_keys: list[str] | None = None,
    ) -> str | None:
        """Generate the best answer for ONE application field.

        FAST/Qwen is the primary semantic answer engine.  It may synthesize
        professional answers from the applicant profile/work history and job
        context, choose among listed options, or infer bounded experience
        answers from grounded history.  PROFILE is no longer the primary path
        because it could only map an existing fact key and therefore returned
        ``manual_required`` for ordinary application questions.

        Identity/legal facts are still grounded in supplied applicant data:
        when such a fact is genuinely absent, the model must request manual
        input rather than fabricate it.
        """
        if not self.enabled:
            return None

        # ``last_answer_meta`` belongs to exactly one resolver result.  Clear
        # it before any cache/provider/manual path so a failed field can never
        # inherit another field's learning intent.
        self.last_answer_meta = {}

        import json

        facts = sanitize_known_facts(
            dict(known_facts or {}), allowed_keys=allowed_fact_keys
        )

        applicant = compact_applicant_context(applicant_context)
        job = compact_job_context(job_context)
        options = [str(x)[:180] for x in list(getattr(field, "options", []) or [])[:100]]
        intent = classify_intent(
            str(getattr(field, "label", "") or ""),
            str(getattr(field, "context_text", "") or ""),
            kind=str(getattr(field, "kind", "") or ""),
            options=options,
        )
        field_type = str(getattr(field, "kind", "") or "")[:40]
        applicant_evidence, job_evidence = field_evidence(
            intent, field_type, applicant, job
        )
        # Shared/stable evidence comes first so GPT-OSS automatic prompt caching
        # can reuse the prefix. Current question/options/error stay last.
        payload = {
            "host": str(host or "")[:160],
            "ats": str(ats or "")[:80],
            "job": job_evidence,
            "applicant": applicant_evidence,
            "known_facts": facts,
            "question": str(getattr(field, "label", "") or "")[:500],
            "field_type": field_type,
            "required": bool(getattr(field, "required", False)),
            "options": options,
            "context": str(getattr(field, "context_text", "") or "")[:1800],
        }
        rejected = self.rejected_for(
            field, payload["question"], host=host, ats=ats
        )
        if rejected:
            # Model aynı reddedilen cevabı tekrar önermemeli.
            payload["previously_rejected"] = rejected

        # Same field + same options + same validation context must not spend a
        # second model call during one job. A validation retry naturally gets a
        # different context because PREVIOUS FAILED ANSWER / VALIDATION ERROR is
        # appended, so corrected-answer reasoning is never suppressed.
        job_key = str(job_id or "__default_job__")
        cache_signature = json.dumps(
            {
                "q": payload["question"],
                "type": payload["field_type"],
                "required": payload["required"],
                "options": payload["options"],
                "context": payload["context"],
                "host": payload["host"],
                # Doğrulama hatası imzanın parçası olmalı: aynı soru + aynı
                # bağlam ama farklı hata metni, farklı bir cevap gerektirir.
                "error": str(getattr(field, "error", "") or "")[:300],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        cached_answer = self._field_answer_cache.get((job_key, cache_signature))
        if cached_answer is not None:
            self.last_answer_meta = dict(
                self._field_answer_meta_cache.get((job_key, cache_signature), {})
            )
            self.log(f"[AI-FIELD] cache hit: {payload['question']} -> {cached_answer[:100]}")
            return cached_answer

        schema: dict[str, Any] = {
            "name": "application_field_answer",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["status", "answer", "confidence", "answer_kind",
                             "grounding", "short_reason", "canonical_intent",
                             "reusable"],
                "properties": {
                    "status": {"type": "string", "enum": ["answered", "manual_required"]},
                    "answer": {"type": "string"},
                    "confidence": {"type": "number"},
                    "answer_kind": {
                        "type": "string",
                        "enum": ["option", "text", "number", "boolean", "date", "identity_fact", "professional_inference", "manual"],
                    },
                    "grounding": {"type": "string"},
                    "short_reason": {"type": "string"},
                    # Öğrenmenin anlamlı birikmesi için: soruyu ifadeye değil
                    # ANLAMA göre anahtarlamak. Ek model çağrısı gerektirmez.
                    "canonical_intent": {"type": "string"},
                    # true  = cevap sabit bir gerçek (work auth, ülke, yıl)
                    # false = cevap ilana özel (motivasyon) -> metin saklanmaz,
                    #         yalnızca niyet saklanır
                    "reusable": {"type": "boolean"},
                },
            },
        }

        system = (
            "You are the primary answer engine for a real job application form. "
            "Use the applicant profile, work history, skills, preferences, the current job, question text and options together. "
            "Your job is to ANSWER the question, not merely classify it. "
            "For professional, motivation, experience, availability, work-style and skill questions you may synthesize a concise truthful answer from the supplied history and make reasonable grounded inferences. "
            "For numeric years-of-experience questions, infer a defensible number from skills_years and dated work history; never exaggerate beyond the supplied evidence. "
            "For select/radio/combobox fields, when options are supplied, answer MUST be exactly one visible option string whenever one is compatible with the applicant. "
            "First classify the semantic intent. WORK_AUTHORIZATION and VISA_SPONSORSHIP are legal eligibility questions, not country fields: NEVER answer them with Turkey/Türkiye/Germany/USA or another country name. "
            "For residence/citizenship country selectors, if the applicant country is not a visible option but Other/Not listed is visible, answer exactly that Other option; the conditional country text field is a separate next field. "
            "Country aliases are equivalent (for example Türkiye/Turkey). Language/yes-no options may be localized; select the compatible visible option. "
            "LANGUAGE BOUNDARY: the job country, job location, applicant residence and citizenship are facts only and NEVER choose the response language. Determine language from the current question/label, surrounding form text and visible options. An English question must receive English even when the job is in Türkiye. "
            "For free-text questions, write a polished, concise application-ready answer in the language of the question unless the form clearly expects another language. "
            "For behavioral/scenario questions (for example troubleshooting, conflict, ownership, a difficult incident, a project or an achievement), use the most relevant REAL evidence in work_experience/career_knowledge. Prefer a compact Situation-Action-Outcome narrative. If the evidence describes a real responsibility/workflow rather than one named incident, phrase it truthfully as an example from that role; never invent metrics, employers, tools, dates or outcomes. "
            "career_knowledge is curated evidence and may contain projects, support cases and grounded workflows; use it before making a generic answer. "
            "For identity/legal facts such as citizenship, date of birth, legal work authorization or licenses, use only supplied facts; if the required fact is genuinely absent, return manual_required. "
            "manual_required is ONLY for a missing identity/legal FACT (passport number, national id, exact salary history, a licence you do not hold). It is NEVER correct for motivation, interest, strengths, availability, notice period, work style, why-this-company, experience summaries or any question you can answer from the profile. "
            "If you are tempted to answer manual_required on a free-text question, write the best grounded answer instead. "
            "An imperfect grounded answer is strictly better than blocking the application. "
            "If context contains PREVIOUS FAILED ANSWER plus a VALIDATION ERROR, you MUST change the answer format/choice; never return the same semantic answer that already failed. "
            "previously_rejected lists answers this form already refused for this question; never repeat any of them. "
            "canonical_intent: give a short SCREAMING_SNAKE_CASE name for what the question MEANS (WHY_THIS_ROLE, WORK_AUTHORIZATION, YEARS_EXPERIENCE, NOTICE_PERIOD, WILLING_TO_RELOCATE, SALARY_EXPECTATION, LANGUAGE_LEVEL, ...). The same meaning must get the same name in any language or wording. "
            "reusable: true only when the answer is a STABLE fact about the applicant that would be identical on another company's form. Motivation / why-this-company / role-specific text is reusable=false. "
            "Do not output browser actions or selectors. Return only the required JSON object."
        )

        incident_id = f"field_{uuid.uuid4().hex[:12]}"
        field_limit = int(
            getattr(self.config.budget, "max_field_answer_calls_per_job", 0) or 0
        )
        used_field_calls = int(self._field_calls_by_job.get(job_key, 0))
        if field_limit > 0 and used_field_calls >= field_limit:
            self.log(
                f"[AI-FIELD] budget exhausted job={job_key} "
                f"({used_field_calls}/{field_limit}); manual fallback"
            )
            return None
        factory = build_provider_factory(self.config, self._transport)

        # Nuanced free-text application questions deserve the stronger model
        # first. Simple option/boolean questions remain Qwen-first for speed.
        question_norm = re.sub(r"\s+", " ", str(payload["question"] or "").casefold()).strip()
        professional_free_text = str(payload["field_type"]) == "textarea" or (
            not options
            and any(token in question_norm for token in (
                "why ", "what makes", "tell us", "describe", "project",
                "motivation", "interested in", "proud of", "experience",
            ))
        )
        role_order = text_cascade(professional_free_text)

        def _field_messages(model_id: str) -> list[dict[str, str]]:
            user_payload = json.dumps(payload, ensure_ascii=False)
            # Groq recommends user-only instructions for Qwen reasoning models.
            # Keeping this model-specific avoids weakening GPT-OSS's system-role
            # instruction hierarchy.
            if str(model_id or "").casefold() == "qwen/qwen3.6-27b":
                return [{
                    "role": "user",
                    "content": system + "\n\nAPPLICATION FIELD INPUT JSON:\n" + user_payload,
                }]
            return [
                {"role": "system", "content": system},
                {"role": "user", "content": user_payload},
            ]

        def _call_field_provider(role: str, model: Any, *, relaxed: bool = False):
            effective = model
            if relaxed:
                # Compatibility retry after a 400: remove output-format coupling
                # but keep explicit JSON instructions in the prompt. The provider
                # capability firewall still strips unsupported reasoning params.
                effective = replace(model, response_mode="")
            provider = factory(self.config.routing.get(role, role), effective)
            return provider.complete(
                _field_messages(str(effective.model or "")),
                difficult=(role in DIFFICULT_ROLES),
                json_schema=(
                    schema
                    if (not relaxed and effective.response_mode == "strict_json_schema")
                    else None
                ),
                max_tokens=completion_budget(
                    effective, 1000 if role in {"gemini", "gemini_lite"} else 700
                ),
                has_image=False,
            )

        # Field questions use a separate bounded semantic budget. A technical
        # page-recovery call (for example an early missing Continue button) must
        # never consume the only budget available for Citizenship, work auth,
        # clearance, experience and the rest of a real multi-question form.
        for role in role_order:
            if (
                field_limit > 0
                and int(self._field_calls_by_job.get(job_key, 0)) >= field_limit
            ):
                break
            model = self.config.model_for(role)
            if model is None:
                continue
            try:
                try:
                    response = _call_field_provider(role, model, relaxed=False)
                except ProviderBadRequest as first_bad_request:
                    message = str(first_bad_request).casefold()
                    json_contract_error = (
                        "json_validate_failed" in message
                        or "failed to validate json" in message
                        or "structured output" in message
                    )
                    if not json_contract_error:
                        raise
                    # Retry only a proven provider-side structured-output
                    # contract failure. Billing, request-size and ordinary 4xx
                    # errors cannot be repaired by sending the request again.
                    self.log(
                        f"[AI-COMPAT] {payload['question']}: {role} structured "
                        "JSON rejected; relaxed retry"
                    )
                    response = _call_field_provider(role, model, relaxed=True)
                self._field_calls_by_job[job_key] = int(self._field_calls_by_job.get(job_key, 0)) + 1
                usage = ModelUsage(
                    model=response.model, route=f"field_{role}",
                    input_tokens=response.usage.input_tokens,
                    output_tokens=response.usage.output_tokens,
                    cached_tokens=response.usage.cached_tokens,
                    latency_ms=response.latency_ms, retries=response.retries, outcome="ok",
                )
                self.log(
                    f"[AI-FIELD-USAGE] job={job_key} role={role} "
                    f"calls={self._field_calls_by_job[job_key]}/{field_limit} "
                    f"in={usage.input_tokens} out={usage.output_tokens} latency={usage.latency_ms}"
                )
                # Structured twin of the line above. Token cost and latency
                # were the two things this project kept having to diagnose from
                # screenshots; as an event they are queryable per run, per job
                # and per model.
                try:
                    from .... import obs

                    obs.event(
                        "ai.call",
                        role=role,
                        model=str(usage.model or ""),
                        route=usage.route,
                        input_tokens=int(usage.input_tokens or 0),
                        output_tokens=int(usage.output_tokens or 0),
                        cached_tokens=int(usage.cached_tokens or 0),
                        latency_ms=int(usage.latency_ms or 0),
                        retries=int(usage.retries or 0),
                        calls_for_job=int(self._field_calls_by_job[job_key]),
                        call_limit=int(field_limit),
                        field=str(getattr(field, "label", "") or "")[:120],
                    )
                except Exception:  # noqa: BLE001 - logging never breaks a run
                    pass
                if self.memory is not None:
                    try:
                        self.memory.record_usage(usage)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "resolve_field_answer")
                try:
                    data = response.json()
                except ProviderInvalidResponse:
                    # Relaxed compatibility mode still receives a very explicit
                    # JSON-only instruction. If a provider nevertheless returns
                    # plain text, keep a bounded fallback for FREE-TEXT fields so
                    # a perfectly useful application answer is not discarded.
                    raw = str(response.content or "").strip()
                    if professional_free_text and raw and len(raw) <= 4000:
                        data = {
                            "status": "answered",
                            "answer": raw,
                            "confidence": 0.72,
                            "answer_kind": "text",
                            "grounding": "relaxed_provider_text",
                            "short_reason": "provider returned usable plain text",
                        }
                    else:
                        raise
                if not isinstance(data, dict):
                    raise ValueError("field answer response is not an object")
                status = str(data.get("status") or "").strip().casefold()
                answer = str(data.get("answer") or "").strip()
                confidence = float(data.get("confidence") or 0.0)
                if status == "answered" and answer:
                    # If options exist, prefer a visible option. Exact or
                    # normalized match is accepted; country aliases get a tiny
                    # deterministic bridge so Türkiye -> Turkey works even if a
                    # model returns the canonical profile spelling.
                    if options:
                        from ..utils import find_option
                        matched = find_option(answer, options)
                        if matched is None:
                            aliases = {
                                "türkiye": ("turkey",),
                                "turkiye": ("turkey",),
                                "yes": ("ja", "oui", "si", "sí", "evet"),
                                "no": ("nein", "non", "hayir", "hayır"),
                            }
                            norm = answer.casefold().strip()
                            for candidate in aliases.get(norm, ()):
                                matched = find_option(candidate, options)
                                if matched:
                                    break
                        # Öğrenilmiş option alias'ı (Stage 1 KnowledgeStore).
                        # Sabit 4 girdilik tablo yerine, daha önce doğrulanmış
                        # yerelleştirilmiş eşleşmeleri kullan.
                        if matched is None and self.knowledge is not None:
                            try:
                                matched = self.knowledge.map_option(
                                    answer, options, host=str(host or ""), ats=str(ats or "")
                                )
                            except Exception:
                                matched = None

                        if matched is None:
                            # Sanal/typeahead listelerde extract_fields yalnızca
                            # render edilmiş ilk birkaç seçeneği görür. Doğru
                            # cevabı "görünür seçenekte yok" diye atmak, tam da
                            # _select_virtualized_dropdown'ın çözmek için var
                            # olduğu durumu kaybetmek olur.
                            kind = str(getattr(field, "kind", "") or "")
                            virtualized = kind in {"combobox", "select"} and (
                                len(options) == 0 or len(options) >= 90
                            )
                            if virtualized:
                                self.log(
                                    f"[AI-FIELD] {payload['question']}: sanal liste, "
                                    f"ham cevap yazarak aranacak -> {answer[:80]}"
                                )
                                self.last_answer_meta = {
                                    "canonical_intent": str(
                                        data.get("canonical_intent") or intent or ""
                                    ).strip().upper()[:60],
                                    "reusable": bool(data.get("reusable", True)),
                                    "confidence": confidence,
                                    "question": payload["question"],
                                    "options": list(options),
                                }
                                self._field_answer_cache[(job_key, cache_signature)] = answer
                                self._field_answer_meta_cache[(job_key, cache_signature)] = dict(
                                    self.last_answer_meta
                                )
                                return answer
                            self.log(
                                f"[AI-FIELD] {payload['question']}: {role} answer not in visible options; escalating"
                            )
                            continue
                        answer = matched
                    effective_intent = str(
                        data.get("canonical_intent")
                        or intent
                        or classify_intent(payload["question"], payload["context"], kind=payload["field_type"], options=options)
                    ).strip().upper()
                    if not semantic_compatible(effective_intent, answer, options if options else []):
                        self.log(
                            f"[SEMANTIC-GUARD] rejected AI field answer intent={effective_intent} "
                            f"value={answer[:100]!r}; escalating"
                        )
                        continue
                    self.log(
                        f"[AI-FIELD] ANSWER {payload['question']} -> {answer[:120]} "
                        f"via {role} ({response.model}) conf={confidence:.2f}"
                    )
                    self._field_answer_cache[(job_key, cache_signature)] = answer
                    # Öğrenme metadata'sını çağırana taşı: form_engine bunu
                    # DB'ye yazarken kullanır.
                    self.last_answer_meta = {
                        "canonical_intent": str(data.get("canonical_intent") or "").strip().upper()[:60],
                        "reusable": bool(data.get("reusable", True)),
                        "confidence": confidence,
                        "question": payload["question"],
                        "options": list(options),
                    }
                    self._field_answer_meta_cache[(job_key, cache_signature)] = dict(
                        self.last_answer_meta
                    )
                    return answer

                self.log(
                    f"[AI-FIELD] {payload['question']}: {role} requested manual; escalating"
                )
            except ProviderError as exc:
                # The provider layer already redacts secrets. Keep the safe
                # diagnostic detail so a request-shape bug is distinguishable
                # from auth/rate-limit/model outages in real logs.
                self.log(
                    f"[AI-FIELD] {payload['question']}: {role} provider failure "
                    f"({getattr(exc, 'category', type(exc).__name__)}) "
                    f"{str(exc)[:260]}"
                )
                if self.memory is not None:
                    try:
                        self.memory.record_usage(ModelUsage(
                            model=str(getattr(model, "model", "") or getattr(model, "name", "")),
                            route=f"field_{role}",
                            retries=int(getattr(exc, "retries", 0) or 0),
                            outcome=(
                                "provider_cooldown"
                                if bool(getattr(exc, "from_cooldown", False))
                                else str(getattr(exc, "category", type(exc).__name__))
                            ),
                        ))
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "resolve_field_answer")
                continue
            except Exception as exc:  # noqa: BLE001
                self.log(
                    f"[AI-FIELD] {payload['question']}: {role} answer generation failed "
                    f"({type(exc).__name__}: {exc})"
                )
                continue

        # SON ÇARE: serbest metin sorusu asla manuel'e düşmemeli.
        #
        # Gözlenen vaka: "What makes you interested in this role?" için hem FAST
        # hem HEAVY manual_required döndü ve tüm başvuru durdu. Bu soru
        # cevaplanamaz değil; model sadece fazla temkinli. Kimlik/hukuki bir
        # gerçek gerekmeyen, seçeneksiz serbest metin sorularında modelin
        # "manuel" deme HAKKI olmamalı: şemadan o seçeneği kaldırıp tekrar sor.
        if self._is_free_text_question(field, options):
            forced = self._force_free_text_answer(
                payload, job_key, cache_signature, host=host, ats=ats
            )
            if forced:
                return forced
        return None

    # -- toplu form cevaplama ---------------------------------------------

    def resolve_form_answers(
        self,
        fields: list[Any],
        *,
        job_id: str = "",
        ats: str = "",
        host: str = "",
        known_facts: dict[str, Any] | None = None,
        applicant_context: dict[str, Any] | None = None,
        job_context: dict[str, Any] | None = None,
        allowed_fact_keys: list[str] | None = None,
    ) -> dict[str, str]:
        """TÜM görünür formu tek çağrıda cevapla.

        Eskiden alan başına bir çağrı yapılıyordu ve model her soruyu anahtar
        deliğinden görüyordu: 20 alanlı formda 20 çağrı, hiçbirinde diğer
        alanlardan haberi yok. İzole ve bağlamsız bir soruda temkinli olmak
        modelin doğru davranışı; bu yüzden ``manual_required`` çok sık
        geliyordu.

        Burada model formun tamamını görür: First/Last Name'in ayrı olduğunu,
        Country ile Phone-country'nin aynı formda olduğunu, deneyim sorusunun
        hangi ilan için sorulduğunu bilir. Hem daha doğru hem 20x daha ucuz.

        Dönüş: fingerprint -> cevap. Eksik kalanlar için çağıran taraf eski
        tekil yola düşer; bu yüzden başarısızlık güvenlidir.
        """
        if not self.enabled or not fields:
            return {}

        import json

        facts = sanitize_known_facts(
            dict(known_facts or {}), allowed_keys=allowed_fact_keys
        )
        askable = []
        for item in fields[:40]:
            kind = str(getattr(item, "kind", "") or "")
            if kind in {"file", "password"}:
                continue
            question = str(getattr(item, "label", "") or "")[:300]
            context = str(getattr(item, "context_text", "") or "")[:400]
            blank_instruction = re.sub(r"\s+", " ", f"{question} {context}".casefold()).strip()
            if any(phrase in blank_instruction for phrase in (
                "please leave this field blank", "leave this field blank",
                "do not fill this field", "do not complete this field", "honeypot"
            )):
                continue
            askable.append({
                # Do not truncate opaque field ids.  Prefix truncation can collide
                # on frameworks that derive fingerprints from a shared path and
                # was capable of cross-wiring answers between fields.
                "id": str(getattr(item, "fingerprint", "") or "")[:128],
                "question": question,
                "type": kind,
                "required": bool(getattr(item, "required", False)),
                "options": [str(o)[:120] for o in list(getattr(item, "options", []) or [])[:60]],
                "context": context,
                "current_value": str(getattr(item, "value", "") or "")[:120],
            })
        if not askable:
            return {}

        payload = {
            "host": str(host or "")[:160],
            "ats": str(ats or "")[:80],
            "job": self._bounded_ctx(job_context),
            "applicant": self._bounded_ctx(applicant_context),
            "known_facts": facts,
            "fields": askable,
        }

        schema = {
            "name": "form_answers",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["answers"],
                "properties": {
                    "answers": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["id", "answer", "canonical_intent",
                                         "reusable", "confidence"],
                            "properties": {
                                "id": {"type": "string"},
                                "answer": {"type": "string"},
                                "canonical_intent": {"type": "string"},
                                "reusable": {"type": "boolean"},
                                "confidence": {"type": "number"},
                            },
                        },
                    }
                },
            },
        }

        system = (
            "You are answering a COMPLETE job application form in one pass. "
            "You see every visible field at once: use that context. "
            "Answer every field you reasonably can from the applicant profile, work history and the job. "
            "For select/radio/combobox fields the answer MUST be exactly one of the supplied options. "
            "LANGUAGE BOUNDARY: job country/location and applicant country do not choose the answer language. Use only the live field label/question, form UI and visible options; English fields stay English even for jobs in Türkiye. "
            "For free-text fields write a concise, specific, first-person answer in the question's language. "
            "For behavioral/scenario free text, choose the closest REAL example from work_experience/career_knowledge and write a compact Situation-Action-Outcome answer. If there is no named incident, use a grounded example from the applicant's documented responsibilities without inventing metrics or achievements. "
            "career_knowledge is curated evidence; prefer it over generic filler. "
            "Leave answer empty ONLY for a missing identity/legal fact (passport number, national id, "
            "exact salary history, a licence not held). Never leave motivation, availability, relocation, "
            "language level, work style or experience questions empty. "
            "Never invent employers, dates, certifications or legal status absent from the profile. "
            "canonical_intent: SCREAMING_SNAKE_CASE meaning of the question, identical across wordings/languages. "
            "reusable: true only if the answer is a stable fact identical on another company's form. "
            "Return only the JSON object."
        )

        job_key = str(job_id or "__default_job__")
        factory = build_provider_factory(self.config, self._transport)
        for role in (
            *TEXT_CASCADE_ROLES,
        ):
            model = self.config.model_for(role)
            if model is None:
                continue
            try:
                provider = factory(self.config.routing.get(role, role), model)
                response = provider.complete(
                    [
                        {"role": "system", "content": system},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=schema if model.response_mode == "strict_json_schema" else None,
                    max_tokens=2200,
                    has_image=False,
                )
                self._field_calls_by_job[job_key] = int(
                    self._field_calls_by_job.get(job_key, 0)
                ) + 1
                data = response.json()

                # V62: several OpenAI-compatible models obey the requested
                # JSON content but not the exact container shape.  Previously a
                # perfectly usable FAST answer such as {answers:{id:value}} or
                # {result:{answers:[...]}} was discarded with
                # "answers is not a list", forcing every form onto HEAVY.
                # Normalize the small set of safe structural variants here;
                # semantic validation below still checks ids/options.
                rows = None
                if isinstance(data, list):
                    rows = data
                elif isinstance(data, dict):
                    rows = data.get("answers")
                    if rows is None:
                        for wrapper_key in ("result", "data", "output", "response"):
                            nested = data.get(wrapper_key)
                            if isinstance(nested, dict) and "answers" in nested:
                                rows = nested.get("answers")
                                break
                    if isinstance(rows, dict):
                        normalized_rows = []
                        for key, value in rows.items():
                            if isinstance(value, dict):
                                row = dict(value)
                                row.setdefault("id", str(key))
                                row.setdefault("answer", str(row.get("value") or ""))
                            else:
                                row = {"id": str(key), "answer": str(value or "")}
                            row.setdefault("canonical_intent", "")
                            row.setdefault("reusable", True)
                            row.setdefault("confidence", 0.72)
                            normalized_rows.append(row)
                        rows = normalized_rows
                if not isinstance(rows, list):
                    raise ValueError("answers container could not be normalized")

                by_id = {a["id"]: a for a in askable}
                result: dict[str, str] = {}
                self.batch_answer_meta = {}
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    key = str(row.get("id") or "")
                    answer = str(row.get("answer") or "").strip()
                    confidence = float(row.get("confidence") or 0.0)
                    if not key or not answer or key not in by_id or confidence < 0.55:
                        continue
                    spec = by_id[key]
                    qnorm = re.sub(r"\s+", " ", str(spec.get("question") or "").casefold()).strip()
                    # Batch is advisory only. Reject impossible cross-field shapes
                    # before they can ever reach the ordered executor.
                    if "email" in qnorm and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", answer):
                        continue
                    if any(x in qnorm for x in ("first name", "last name", "surname", "full name")):
                        if "@" in answer or "\n" in answer or len(answer) > 120:
                            continue
                    if qnorm == "address" or "street address" in qnorm or "address line 1" in qnorm:
                        low = answer.casefold()
                        if len(answer) > 240 or any(x in low for x in ("dear hiring manager", "sincerely", "kind regards")):
                            continue
                    # Seçenekli alanda cevap görünür seçeneklerden biri olmalı;
                    # sanal/kırpılmış listede ham cevap dropdown motoruna gider.
                    opts = spec["options"]
                    if opts:
                        from ..utils import find_option
                        matched = find_option(answer, opts)
                        if matched is None and self.knowledge is not None:
                            try:
                                matched = self.knowledge.map_option(
                                    answer, opts, host=str(host or ""), ats=str(ats or "")
                                )
                            except Exception:
                                matched = None
                        virtualized = spec["type"] in {"combobox", "select"} and len(opts) >= 55
                        if matched is not None:
                            answer = matched
                        elif not virtualized:
                            continue
                    result[key] = answer
                    self.batch_answer_meta[key] = {
                        "canonical_intent": str(row.get("canonical_intent") or "").strip().upper()[:60],
                        "reusable": bool(row.get("reusable", True)),
                        "confidence": float(row.get("confidence") or 0.0),
                        "question": spec["question"],
                        "options": opts,
                    }
                self.log(
                    f"[AI-BATCH] {len(result)}/{len(askable)} alan tek çağrıda "
                    f"cevaplandı via {role} ({response.model}) "
                    f"in={response.usage.input_tokens} out={response.usage.output_tokens}"
                )
                if result:
                    return result
            except ProviderError as exc:
                self.log(
                    f"[AI-BATCH] {role} kullanılamıyor "
                    f"({getattr(exc, 'category', type(exc).__name__)})"
                )
                continue
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-BATCH] {role} başarısız ({type(exc).__name__}: {exc})")
                continue
        return {}

    @staticmethod
    def _bounded_ctx(raw: dict[str, Any] | None) -> dict[str, Any]:
        import json

        if not isinstance(raw, dict):
            return {}
        try:
            encoded = json.dumps(raw, ensure_ascii=False, default=str)
            if len(encoded) > 18_000:
                compact: dict[str, Any] = {}
                for key in ("personal", "preferences", "skills_years",
                            "work_experience", "education", "career_knowledge"):
                    value = raw.get(key)
                    if value not in (None, "", [], {}):
                        compact[key] = value
                return compact
            return json.loads(encoded)
        except Exception:
            return {}

    # -- negatif kanıt ----------------------------------------------------

    @staticmethod
    def _intent_bucket(
        field: Any, question: str = "", *, host: str = "", ats: str = ""
    ) -> str:
        """Negatif kanıt için kaba ama kararlı bir kova anahtarı."""
        from ..utils import canonical_key

        label = str(question or getattr(field, "label", "") or "")
        return "|".join((str(host or "").casefold(), str(ats or "").casefold(), canonical_key(label)[:80]))

    def record_rejected_answer(
        self,
        field: Any,
        answer: str,
        error: str,
        *,
        question: str = "",
        job_id: str = "",
        host: str = "",
        ats: str = "",
    ) -> None:
        """Formun reddettiği bir cevabı hatırla.

        Bugüne kadar reddedilen cevap hiçbir yere yazılmıyordu; aynı yanlış
        cevap bir sonraki sitede yeniden üretiliyordu. Bu, hata oranını düşüren
        en ucuz mekanizma.
        """
        answer = str(answer or "").strip()
        if not answer:
            return
        bucket = self._intent_bucket(field, question, host=host, ats=ats)
        entries = self._rejected_answers.setdefault(bucket, [])
        if any(e["answer"].casefold() == answer.casefold() for e in entries):
            return
        entries.append({"answer": answer[:200], "error": str(error or "")[:200]})
        del entries[:-5]  # son 5 yeter; prompt şişmesin
        # A structured plan cached before validation is now stale by definition.
        # Clear the tiny plan cache so the next repair sees the negative evidence
        # instead of replaying the same browser action.
        self._form_agent_plan_cache.clear()
        if self.memory is not None:
            try:
                from ..utils import options_signature

                options = list(getattr(field, "options", []) or [])
                reusable = bool(options) and str(getattr(field, "kind", "") or "").casefold() not in {
                    "password", "file", "textarea"
                }
                self.memory.record_field_feedback(
                    job_id=job_id,
                    host=host,
                    ats=ats,
                    canonical_question_key=self._intent_bucket(field, question).split("|")[-1],
                    label=str(question or getattr(field, "label", "") or ""),
                    field_kind=str(getattr(field, "kind", "") or ""),
                    options_signature=options_signature(options),
                    source="FORM_VALIDATION",
                    answer=answer,
                    status="REJECTED",
                    error=error,
                    reusable=reusable,
                )
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-LEARN] rejected feedback write skipped: {type(exc).__name__}")
        self.log(f"[AI-LEARN] negatif kanıt: {answer[:60]} <- {str(error)[:80]}")

    def rejected_for(
        self, field: Any, question: str = "", *, host: str = "", ats: str = ""
    ) -> list[dict[str, str]]:
        bucket = self._intent_bucket(field, question, host=host, ats=ats)
        result = list(self._rejected_answers.get(bucket, []))
        if self.memory is not None:
            try:
                canonical = self._intent_bucket(field, question).split("|")[-1]
                for row in self.memory.rejected_field_answers(
                    canonical_question_key=canonical, host=host, ats=ats, limit=5
                ):
                    value = str(row["answer"] or "").strip()
                    if value and not any(
                        item["answer"].casefold() == value.casefold() for item in result
                    ):
                        result.append({
                            "answer": value,
                            "error": str(row["error"] or "")[:200],
                        })
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "rejected_for")
        return result[-5:]

    def record_accepted_answer(
        self,
        field: Any,
        answer: str,
        meta: dict[str, Any] | None = None,
        *,
        job_id: str = "",
        host: str = "",
        ats: str = "",
    ) -> None:
        """Persist positive evidence and learn a narrow phrase->intent rule.

        A plan becomes reusable only after submission proof or an exact manual
        correction snapshot confirms it.
        Job-specific prose and profile/credential fields keep only a hashed
        audit event; their raw values are never learned as answers.
        """
        if self.memory is None:
            return
        meta = dict(meta or {})
        label = str(getattr(field, "label", "") or "")
        kind = str(getattr(field, "kind", "") or "").casefold()
        options = list(getattr(field, "options", []) or [])
        intent = str(meta.get("intent") or "").strip().upper()
        source = str(meta.get("source") or "FORM_ACCEPTED").strip().upper()
        evidence_level = str(meta.get("evidence_level") or "UNVERIFIED").strip().upper()
        if evidence_level not in {"SUBMISSION", "MANUAL_CONFIRMED"}:
            return
        reusable = bool(options) and kind not in {"password", "file", "textarea"}
        if intent.startswith("PROFILE_") or intent in {
            "CURRENT_COMPANY", "CURRENT_JOB_TITLE", "SALARY_EXPECTATION",
            "FREE_TEXT_MOTIVATION", "SENSITIVE_MANUAL",
            "VOLUNTARY_DEMOGRAPHICS", "UNKNOWN",
        }:
            reusable = False
        try:
            from ..utils import options_signature

            canonical = self._intent_bucket(field, label).split("|")[-1]
            self.memory.record_field_feedback(
                job_id=job_id,
                host=host,
                ats=ats,
                canonical_question_key=canonical,
                canonical_intent=intent,
                label=label,
                field_kind=kind,
                options_signature=options_signature(options),
                source=source,
                answer=str(answer or ""),
                status="ACCEPTED",
                confidence=float(meta.get("confidence") or 1.0),
                reusable=reusable,
                evidence_level=evidence_level,
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"[AI-LEARN] accepted feedback write skipped: {type(exc).__name__}")
            return

        # The accepted answer proves the semantic plan worked.  Learn only the
        # phrase meaning; future values still come from the applicant profile.
        # Measured on the live ai_repair.db: of 57 recorded feedback rows, 16
        # carried SUBMISSION/MANUAL_CONFIRMED evidence and then ZERO survived
        # this gate, so knowledge_rules stayed empty from the first day. Two
        # separate reasons, both wrong for what is being learned here:
        #
        #  * `reusable` requires the field to have options. But the rule stored
        #    is RULE_QUESTION_INTENT - a phrase-to-meaning mapping. Whether the
        #    ANSWER can be reused is a different question from whether the
        #    PHRASE's meaning can be learned; "What is your notice period?"
        #    teaches NOTICE_PERIOD whether or not "30 days" is reusable.
        #  * `source.startswith("AI")` never matched: the recorded sources are
        #    FORM_VALIDATION, MANUAL_CORRECTION, PROFILE and
        #    LOCAL_MEMORY_OR_PROFILE. A MANUAL_CORRECTION is in fact the
        #    strongest evidence there is - a human said what the phrase means.
        #
        # PROFILE_* stays excluded: identity fields are already answered
        # deterministically, so a rule for them adds noise and no capability.
        if (
            self.knowledge is not None
            and intent
            and intent not in {"UNKNOWN", "FREE_TEXT_MOTIVATION"}
            and not intent.startswith("PROFILE_")
            and (source.startswith("AI") or source == "MANUAL_CORRECTION")
        ):
            try:
                rule_id = self.knowledge.propose_intent_rule(
                    label=label,
                    canonical_intent=intent,
                    host_scope=host,
                    ats_scope=ats,
                    confidence=float(meta.get("confidence") or 0.9),
                )
                if rule_id:
                    self.knowledge.verify(rule_id)
                    self.log(f"[AI-LEARN] verified intent rule: {intent} scope={host}")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[AI-LEARN] intent rule skipped: {type(exc).__name__}")

    @staticmethod
    def _is_free_text_question(field: Any, options: list[str]) -> bool:
        """Seçeneksiz, kimlik/hukuk dışı, yazılabilir bir soru mu?"""
        if options:
            return False
        kind = str(getattr(field, "kind", "") or "").casefold()
        if kind not in {"textarea", "text"}:
            return False
        label = str(getattr(field, "label", "") or "").casefold()
        context = str(getattr(field, "context_text", "") or "")[:400].casefold()
        blob = f"{label} {context}"
        # Bunlar gerçekten uydurulmaması gereken alanlar.
        identity_markers = (
            "passport", "national id", "social security", "ssn", "tax id",
            "iban", "bank", "salary", "date of birth", "birth", "licence number",
            "license number", "visa number", "permit number", "reference number",
            "emergency contact", "next of kin",
        )
        return not any(marker in blob for marker in identity_markers)

    def _force_free_text_answer(
        self,
        payload: dict[str, Any],
        job_key: str,
        cache_signature: str,
        *,
        host: str = "",
        ats: str = "",
    ) -> str | None:
        """Modelden zorunlu bir serbest metin cevabı al.

        Şemada ``manual_required`` YOK: model bir cevap yazmak zorunda. Bu
        güvenli, çünkü çağıran taraf bu yolu yalnızca kimlik/hukuki gerçek
        gerektirmeyen, seçeneksiz metin soruları için kullanır.
        """
        import json

        schema = {
            "name": "forced_free_text_answer",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["answer", "confidence"],
                "properties": {
                    "answer": {"type": "string"},
                    "confidence": {"type": "number"},
                },
            },
        }
        system = (
            "Write the applicant's answer to ONE job-application free-text question. "
            "You MUST produce an answer; refusing is not an option and there is no "
            "manual fallback. Ground everything in the supplied applicant profile, "
            "work history and the job description. Never invent employers, dates, "
            "certifications or legal status that are not in the profile. "
            "The job location/country is never a language instruction. Infer language only from this question and its live form context; an English question always gets an English answer, including jobs located in Türkiye. "
            "Write in the language of the question. Be concrete and specific to this "
            "role, first person, 2-5 sentences unless the question implies otherwise. "
            "No greeting, no signature, no placeholders like [Name]. "
            "Return only the JSON object."
        )
        factory = build_provider_factory(self.config, self._transport)
        for role in (
            *TEXT_CASCADE_ROLES,
        ):
            model = self.config.model_for(role)
            if model is None:
                continue
            try:
                provider = factory(self.config.routing.get(role, role), model)
                response = provider.complete(
                    [
                        {"role": "system", "content": system},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=schema if model.response_mode == "strict_json_schema" else None,
                    max_tokens=700,
                    has_image=False,
                )
                self._field_calls_by_job[job_key] = int(
                    self._field_calls_by_job.get(job_key, 0)
                ) + 1
                data = response.json()
                answer = str((data or {}).get("answer") or "").strip()
                if len(answer) >= 8:
                    self.log(
                        f"[AI-FIELD] FORCED free-text answer via {role}: {answer[:120]}"
                    )
                    self._field_answer_cache[(job_key, cache_signature)] = answer
                    # Serbest metin ilana özeldir: metni saklama, niyeti sakla.
                    self.last_answer_meta = {
                        "canonical_intent": "FREE_TEXT_MOTIVATION",
                        "reusable": False,
                        "confidence": float((data or {}).get("confidence") or 0.0),
                        "question": payload.get("question", ""),
                        "options": [],
                    }
                    self._field_answer_meta_cache[(job_key, cache_signature)] = dict(
                        self.last_answer_meta
                    )
                    return answer
                self.log(f"[AI-FIELD] forced free-text too short via {role}")
            except ProviderError as exc:
                self.log(
                    f"[AI-FIELD] forced free-text {role} unavailable "
                    f"({getattr(exc, 'category', type(exc).__name__)})"
                )
                continue
            except Exception as exc:  # noqa: BLE001
                self.log(
                    f"[AI-FIELD] forced free-text {role} failed "
                    f"({type(exc).__name__}: {exc})"
                )
                continue
        return None

    # -- trigger gate ------------------------------------------------------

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

    # -- main entry --------------------------------------------------------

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
                observer, executor, record, request, adapter_can_resume, report
            )
        except Exception as exc:  # noqa: BLE001
            report.outcome = "ERROR"
            report.notes.append(f"{type(exc).__name__}: {exc}")
            self.log(f"[AI] recovery failed safely: {type(exc).__name__}: {exc}")
            return report

    # -- repair replay -----------------------------------------------------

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

    # -- agent -------------------------------------------------------------

    def _run_agent(
        self,
        observer: PageObserver,
        executor: ActionExecutor,
        record: IncidentRecord,
        request: RecoveryRequest,
        adapter_can_resume: Callable[[], bool] | None,
        report: RecoveryReport,
    ) -> RecoveryReport:
        router = TaskRouter(self.config, self.budget)
        factory = build_provider_factory(self.config, self._transport)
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

    # -- helpers -----------------------------------------------------------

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
