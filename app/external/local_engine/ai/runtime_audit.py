"""FormAudit responsibilities of RecoveryCoordinator."""
from __future__ import annotations
from .session_health import by_health, rate_limited_for_run

import json
import re
import time
from dataclasses import field
from typing import Any
from .cascade import DIFFICULT_ROLES, TEXT_CASCADE_ROLES
from .escalation import CallBudget, accept, read_confidence
from .executor import ActionExecutor, ExecutorPolicy
from .observer import ObserverLimits, PageObserver, sanitize_known_facts
from .provider import ProviderError
from .prompts import coerce_confidence
from .types import ActionType, AIAction
from .runtime_payload import completion_budget
from .form_context import compact_applicant_context, compact_job_context
from .... import obs

_PAGE_TYPES = (
    "landing", "application_form", "multistep_form", "account_login", "google_oauth",
    "validation_error", "submitted", "security_manual", "unknown",
)
_NEXT_ACTIONS = (
    "run_form", "click_apply", "click_continue", "handle_account", "fix_validation",
    "submitted", "wait", "recover", "manual_security",
)


def one_page_state(page_type: Any, next_action: Any) -> tuple[str, str]:
    """The one page type and the one action a model meant.

    Models without a strict schema copied the prompt's pairs whole:
    page_type "application_form/multistep_form/validation_error". No rule knew
    that name, the page was not treated as a form, no field was filled and
    Next was pressed three times over empty required questions (NVIDIA,
    Aristocrat, Kinwell; 118 readings over 80 jobs in two days, 2026-12-25).
    """
    said_type = re.findall(r"[a-z_]+", str(page_type or "").casefold())
    said_action = re.findall(r"[a-z_]+", str(next_action or "").casefold())
    kind = next((word for word in said_type if word in _PAGE_TYPES), "unknown")
    action = next((word for word in said_action if word in _NEXT_ACTIONS), "")
    if not action or (action == "recover" and len(said_type) > 1):
        # "landing/click_apply" put both answers into the first box.
        action = next((word for word in said_type if word in _NEXT_ACTIONS), "") or action or "recover"
    return kind, action




class FormAuditMixin:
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
        factory = self._provider_factory()
        decision: dict[str, Any] = {}
        min_conf = float(getattr(autopilot, "min_audit_confidence", 0.68) or 0.68)
        audit_payload_json = json.dumps(
            payload, ensure_ascii=False, default=str
        )
        self.log(
            f"[AI-AUDIT-CONTEXT] fields={len(packed)} chars={len(audit_payload_json)}"
        )
        role_order = by_health(TEXT_CASCADE_ROLES, self.config.model_for)
        for role in role_order:
            if (
                limit > 0
                and int(self._autopilot_audit_calls_by_job.get(job_key, 0)) >= limit
            ):
                break
            model = self.config.model_for(role)
            if self._transport is None and rate_limited_for_run(model):
                continue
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
                confidence = coerce_confidence(data.get("confidence"))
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
        factory = self._provider_factory()
        min_conf = float(getattr(autopilot, "min_click_confidence", 0.78) or 0.78)
        decision: dict[str, Any] = {}
        click_budget = CallBudget()
        for role in by_health(TEXT_CASCADE_ROLES, self.config.model_for):
            if (
                limit > 0
                and int(self._autopilot_click_calls_by_job.get(job_key, 0)) >= limit
            ):
                break
            model = self.config.model_for(role)
            if self._transport is None and rate_limited_for_run(model):
                continue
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
                    "page_type": {"type": "string", "enum": list(_PAGE_TYPES)},
                    "next_action": {"type": "string", "enum": list(_NEXT_ACTIONS)},
                    "target_text": {"type": "string"},
                    "confidence": {"type": "number"},
                    "short_reason": {"type": "string"},
                },
            },
        }
        system = (
            "You supervise a browser-based job application. Classify the CURRENT page state from the compact DOM observation. "
            "If visible application fields already exist, page_type must be one of application_form, multistep_form or validation_error, and next_action one of run_form or fix_validation; do NOT tell the engine to search for Apply again. "
            "Use page_type landing with next_action click_apply only when the application form has not been revealed yet. "
            "When dialogs starts with [modal], that open dialog IS the current page: everything behind it is inert, so classify the dialog and never target an action behind it. "
            "If Google OAuth/account chooser is visible choose page_type google_oauth with next_action handle_account. "
            "If a success/thank-you/submitted confirmation is visible choose page_type submitted with next_action submitted. "
            "If CAPTCHA, 2FA, verification or security challenge is visible choose page_type security_manual with next_action manual_security. "
            "Each of the two is exactly ONE of these names, never several joined together. "
            f"page_type: {', '.join(_PAGE_TYPES)}. next_action: {', '.join(_NEXT_ACTIONS)}. "
            "target_text is optional and, when present, must copy a visible button/link text from actions. "
            "Do not answer application questions here and do not output selectors. Return only JSON."
        )
        factory = self._provider_factory()
        decision: dict[str, Any] = {}
        # A primary and at most one escalation, which is the policy router.py
        # already documents. Provider failures do not count against it: the
        # budget bounds ANSWERS consulted, not attempts, so a rate-limited
        # provider still lets the next one be tried.
        budget = CallBudget()
        # ADVICE HAS A PRICE LIMIT. With Groq out of tokens this walked eleven
        # routes, 100 s, on BMW's sign-in page -- after the first route had
        # already said "account_login, 0.90" (2026-12-20).
        started = time.monotonic()
        for role in by_health(TEXT_CASCADE_ROLES, self.config.model_for):
            model = self.config.model_for(role)
            if self._transport is None and rate_limited_for_run(model):
                continue
            if model is None:
                continue
            left = (6.0 if decision else 20.0) - (time.monotonic() - started)
            if left < 2.0:
                self.log("[AI-SUPERVISOR] time budget spent; using best answer so far")
                break
            try:
                provider = factory(self.config.routing.get(role, role), model)
                response = provider.complete(
                    [
                        {"role": "system", "content": system},
                        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                    ],
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=schema if model.response_mode == "strict_json_schema" else None,
                    max_tokens=completion_budget(model, 260),
                    time_budget_seconds=min(left, 10.0),
                )
                self._supervisor_calls_by_job[job_key] = int(self._supervisor_calls_by_job.get(job_key, 0)) + 1
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("supervisor response is not object")
                budget.spend()
                stated = read_confidence(data)
                page_type, next_action = one_page_state(data.get("page_type"), data.get("next_action"))
                # "recover" on a sign-in page names no action; the page does.
                if page_type in {"account_login", "google_oauth"} and next_action == "recover":
                    next_action = "handle_account"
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
