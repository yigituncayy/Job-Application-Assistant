"""FieldAction responsibilities of RecoveryCoordinator."""
from __future__ import annotations
from .session_health import by_health, rate_limited_for_run

import contextvars
import json
import re
import hashlib
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import field, replace
from typing import Any
from .cascade import RELAXED_GATE_ROLES, TEXT_CASCADE_ROLES
from .observer import sanitize_known_facts
from .provider import ProviderBadRequest, ProviderError, ProviderInvalidResponse
from .prose_truth import untrue_prose, without_untrue_sentences
from .form_contract import PROSE_TEMPERATURE, FORM_SYSTEM_PROMPT, compact_json, grounding_references, leaked_evidence_key, prose_box_brief, provider_identity, scalar_answer, strip_stock_lines
from .intent_classification import asks_for_detail, open_question

#: A healthy route answers a short question in 2-5 s. One that has not is left
#: running and the next is asked beside it; the first answer wins. One after
#: the other, 230 timeouts of 12 s cost 45 minutes in a day (2026-12-25).
_ROUTE_PATIENCE_SECONDS = 4.5
_ROUTE_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ai-route")


class _StillRunning(Exception):
    """The route has not answered yet; its answer is still welcome later."""


#: Questions whose box wants a number or a short fact, however they are worded.
_NUMERIC_ANSWER_INTENTS = frozenset({
    "SALARY_EXPECTATION", "NOTICE_PERIOD", "START_DELAY_DAYS", "WEEKLY_AVAILABILITY_HOURS",
    "START_AVAILABILITY", "EXPERIENCE_YEARS", "AGE", "DATE_OF_BIRTH",
})
from .prompts import coerce_confidence
from .types import ModelUsage
from .form_agent_v2 import action_compatible, classify_intent, policy_action, semantic_compatible
from .form_context import normalize_manifest, prepare_payload
from .... import obs
from .tenure_check import overstates_tenure
from .runtime_payload import (
    _COMPACT_FORM_PROVIDER_ROLES,
    _FORM_PAYLOAD_COMPACT_THRESHOLD_CHARS,
    compact_form_payload_for_provider,
    compact_form_system_prompt,
    completion_budget,
)
from .runtime_contract import (
    _FORM_AGENT_ACTIONS,
    _FORM_AGENT_ACTION_SYNONYMS,
    _OPTIONAL_SKIP_CONSENSUS,
    unwrap_json_object,
)


class FieldActionMixin:
    def _route_waits_its_turn(self, role: str, attempted: set) -> bool:
        """Would the cascade still ask this route?"""
        model = self.config.model_for(role)
        if model is None or not str(self.config.routing.get(role, role) or "").strip():
            return False
        if "replace_me" in f"{getattr(model, 'model', '')} {getattr(model, 'base_url', '')}".casefold():
            return False
        return provider_identity(model) not in attempted and not rate_limited_for_run(model)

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
        live_options = [str(x) for x in list(getattr(field, "options", []) or [])]
        options = [x[:180] for x in live_options[:120]]
        # A LONG COUNTRY LIST KEEPS THE APPLICANT'S ROW. Greenhouse's reside
        # list has TURKEY at row 225: cut at 120, every model was told the
        # country was not offered, and its correct "TURKEY" was refused as
        # an invented option -- a 20 s cascade ending in a manual stop.
        if len(live_options) > 120:
            from ..utils import canonical_country_option
            options += [
                x[:180] for x in live_options[120:]
                if canonical_country_option(x)
            ]
        intent = classify_intent(
            str(getattr(field, "label", "") or ""),
            str(getattr(field, "context_text", "") or ""),
            kind=str(getattr(field, "kind", "") or ""),
            options=live_options,
        )

        # The label alone, with the same options and control shape. What
        # survives without the neighbours is what may silence a model below.
        own_intent = classify_intent(
            str(getattr(field, "label", "") or ""),
            "",
            kind=str(getattr(field, "kind", "") or ""),
            options=live_options,
        )
        locked_intent = intent if intent == own_intent else "UNKNOWN"

        deterministic = policy_action(
            intent,
            options=live_options,
            facts=facts,
            applicant=applicant,
            job=job,
            required=bool(getattr(field, "required", False)),
            question=str(getattr(field, "label", "") or ""),
            kind="multiselect" if getattr(field, "multiple", False) else str(getattr(field, "kind", "") or ""),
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
        if bool(getattr(field, "multiple", False)):
            current_field["multiple"] = True
        job_key = str(job_id or "__default_job__")

        # First derive the form's semantic/option structure. On the first visit
        # it goes to AI as one compact FULL_SNAPSHOT. Later fields receive only
        # the cached semantics map plus their live delta. This reduces repeated
        # input without caching/executing future answers.
        first_pass, first_rows = prepare_payload(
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
        prepared, compact_rows = first_pass, first_rows
        cached_manifest = self._form_context_cache.get(manifest_key)
        if cached_manifest is not None:
            prepared, compact_rows = prepare_payload(
                form_state=state, current_field=current_field, facts=facts,
                applicant=applicant, job=job, host=host, ats=ats,
                rejected=rejected, manifest=cached_manifest,
            )
        payload = prepared.payload
        signature = json.dumps(
            {
                "structure_id": prepared.structure_id,
                "current_index": state.get("current_index"),
                "current": current_field,
                # Full->delta is a local compression change, not a reason to
                # ask/pay again for the same live field. Hash the actual state.
                "live_state": state.get("fields_in_dom_order", []),
                # Local only: a corrected profile/policy invalidates a plan
                # without adding a single token to the provider request.
                "evidence": [facts, applicant, job],
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        cache_key = (job_key, hashlib.sha256(signature.encode("utf-8")).hexdigest())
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
        system = FORM_SYSTEM_PROMPT
        # A prose box on the form agent got no length rule at all: "Genauere
        # Informationen" came back as two generic sentences with no word about
        # Istanbul, the move or the visa. The brief goes last, after the
        # stable prefix, and into the compact prompt too.
        field_kind = str(getattr(field, "kind", "") or "").casefold()
        prose_brief = ""
        if not live_options and (
            field_kind in {"textarea", "contenteditable"}
            or (
                field_kind in {"text", ""}
                and (
                    asks_for_detail(str(getattr(field, "label", "") or ""))
                    # An open what/which/how question in a free box is prose
                    # too -- but a number the question wants stays a number.
                    or (
                        open_question(str(getattr(field, "label", "") or ""))
                        and intent not in _NUMERIC_ANSWER_INTENTS
                    )
                )
            )
        ):
            prose_brief = prose_box_brief(
                facts, applicant, job,
                paragraph=field_kind in {"textarea", "contenteditable"},
                question=str(getattr(field, "label", "") or ""),
            )
            system = system + prose_brief

        factory = self._provider_factory()
        saved_chars = max(0, prepared.full_payload_chars - prepared.payload_chars)
        self.log(
            f"[AI-CONTEXT] mode={prepared.mode} structure={prepared.structure_id} "
            f"chars={prepared.payload_chars} saved={saved_chars}"
        )

        def _call_form_provider(
            role: str, route: str, model: Any, *, relaxed_json: bool = False,
        ) -> Any:
            """One provider attempt with role-specific payload compatibility."""
            remaining = cascade_deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderInvalidResponse("form field deadline exhausted")
            # A choice or a short value is answered in 2-5 s or not at all.
            remaining = min(remaining, 25.0 if prose_brief else 12.0)
            relaxed_json = relaxed_json or (
                job_key, "action", *provider_identity(model)
            ) in self._relaxed_field_routes
            effective_model = (
                replace(model, response_mode="") if relaxed_json else model
            )
            provider = factory(route, effective_model)
            # A PROSE BOX NEEDS THE WHOLE APPLICANT. Compacted to ~4 KB, the
            # work history, career evidence and advert text were shed and
            # ALPLA's "Do you want to tell us something?" got one generic
            # sentence. Only a payload far beyond a strong route's envelope
            # is cut for prose.
            oversized = (
                int(prepared.payload_chars or 0)
                > (_FORM_PAYLOAD_COMPACT_THRESHOLD_CHARS * 4 if prose_brief
                   else _FORM_PAYLOAD_COMPACT_THRESHOLD_CHARS)
            )
            use_compact = oversized or role in _COMPACT_FORM_PROVIDER_ROLES
            provider_payload = compact_form_payload_for_provider(
                payload, role, force=oversized
            )
            provider_system = (
                compact_form_system_prompt() + prose_brief if use_compact else system
            )
            user_payload = compact_json(provider_payload)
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
            if str(getattr(effective_model, "model", "") or "").casefold().startswith("qwen/qwen3."):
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
                temperature=PROSE_TEMPERATURE if prose_brief else None,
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
                    # Not higher: Groq's qwen answers anything above 1000 with 429
                    # "Request too large ... output tokens per minute: Limit
                    # 1000" and the route is benched for 60s. A 200-word
                    # paragraph is ~300 tokens.
                    1000 if str(getattr(field, "kind", "") or "").casefold()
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
                time_budget_seconds=remaining,
            )

        racing: list[tuple[Any, str, Any, Any]] = []
        patience = _ROUTE_PATIENCE_SECONDS * (1.8 if prose_brief else 1.0)

        def _first_answer(role: str, route: str, model: Any, identity: Any, more: bool) -> tuple[str, Any, Any, Any]:
            """(role, model, identity, response) of whichever asked route answers first."""
            if self._transport is not None:
                return role, model, identity, _call_form_provider(role, route, model)
            mine = _ROUTE_POOL.submit(contextvars.copy_context().run, _call_form_provider, role, route, model)
            racing.append((mine, role, model, identity))
            # A paragraph takes 5 s as a rule; one route that hung held a
            # motivation box for 44 s (2026-12-26).
            patience_until = time.monotonic() + (patience if more else 25.0 if prose_brief else 14.0)
            own_error: BaseException | None = None
            while True:
                for entry in [item for item in racing if item[0].done()]:
                    racing.remove(entry)
                    error = entry[0].exception()
                    if error is None:
                        return entry[1], entry[2], entry[3], entry[0].result()
                    if entry[0] is mine:
                        own_error = error
                left = patience_until - time.monotonic()
                if own_error is not None and (more or not racing or left <= 0):
                    raise own_error
                if left <= 0:
                    raise _StillRunning(role)
                wait([item[0] for item in racing], timeout=left, return_when=FIRST_COMPLETED)

        cascade_budget = self._cascade_budget_seconds()
        if not prose_brief:
            cascade_budget = min(cascade_budget, 40.0)
        cascade_deadline = time.monotonic() + cascade_budget
        # A plan that passed every firewall but not its route's confidence gate
        # is still a validated plan. Keeping the best one costs nothing and is
        # what the field falls back to instead of a manual stop.
        best_plan: dict[str, Any] | None = None
        optional_skip_votes = 0
        attempted_providers: set[tuple[str, ...]] = set()
        # The strongest text route writes prose first: the small fast route
        # answered every free-text box in one plain sentence.
        from .cascade import PROFESSIONAL_TEXT_CASCADE_ROLES

        cascade_roles = by_health(
            PROFESSIONAL_TEXT_CASCADE_ROLES if prose_brief else TEXT_CASCADE_ROLES, self.config.model_for)
        unseen_rows = 0
        # A PER-MINUTE LIMIT IS A PAUSE, NOT AN OUTAGE. Groq's free tier is
        # 8000 tokens a minute and a field packet is ~5000: the second field
        # in a minute got "retry_after=16s" and the cascade walked to NVIDIA
        # (10 s) and Gemini (20 s timeouts). A fast route with a short wait is
        # put at the end of the line and tried once more after its wait.
        short_waits: dict[str, float] = {}
        requeued: set[str] = set()
        retry_now: set[str] = set()
        for role in cascade_roles:
            if role in short_waits:
                retry_now.add(role)
                pause = short_waits.pop(role) - time.monotonic()
                if pause > 0:
                    if time.monotonic() + pause > cascade_deadline:
                        continue
                    self.log(f"[FORM-AGENT] {role} dakikalık limit; {pause:.0f} sn beklenip yeniden deneniyor")
                    time.sleep(pause)
            route = str(self.config.routing.get(role, role) or "").strip()
            if not route:
                continue
            model = self.config.model_for(role)
            if self._transport is None and rate_limited_for_run(model):
                continue
            if model is None:
                continue
            if "replace_me" in str(getattr(model, "model", "") or "").casefold():
                continue
            if "replace_me" in str(getattr(model, "base_url", "") or "").casefold():
                continue
            identity = provider_identity(model)
            if identity in attempted_providers and role not in retry_now:
                continue
            retry_now.discard(role)
            attempted_providers.add(identity)
            if time.monotonic() >= cascade_deadline:
                self.log(
                    f"[FORM-AGENT] cascade budget of "
                    f"{cascade_budget:.0f}s spent; "
                    f"{role} and any later route skipped"
                )
                break
            role_started = time.monotonic()
            used_relaxed_retry = False
            try:
                try:
                    more = any(
                        self._route_waits_its_turn(later, attempted_providers)
                        for later in cascade_roles[cascade_roles.index(role) + 1:]
                    )
                    role, model, identity, response = _first_answer(role, route, model, identity, more)
                except _StillRunning:
                    self.log(f"[FORM-AGENT] {role} {patience:.0f} sn'de cevap vermedi; sıradaki rota yanında soruluyor")
                    continue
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
                    used_relaxed_retry = True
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
                if used_relaxed_retry and data.get("action"):
                    self._relaxed_field_routes.add((job_key, "action", *identity))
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
                # {"answer": "..."} IS THE SAME ANSWER UNDER ANOTHER NAME. Z.ai's
                # reply was "unusable" for it and EOS' vendor question walked
                # eight routes, 60 s (2026-12-25).
                if data.get("value") in (None, ""):
                    for name in ("answer", "text", "response"):
                        if isinstance(data.get(name), (str, int, float)) and str(data[name]).strip():
                            data["value"] = data[name]
                            break
                value = scalar_answer(data.get("value"))
                # A BARE VALUE IS AN ANSWER. Plain-JSON routes often return only
                # {"value": "..."}; read as "unusable", a motivation box walked
                # six routes and 54 s (moovijob). The control's kind says which
                # action a value means.
                if action not in _FORM_AGENT_ACTIONS and action != "manual_required" and str(value or "").strip():
                    field_kind = str(getattr(field, "kind", "") or "").casefold()
                    implied = (
                        "fill_text" if field_kind in {"text", "textarea", "email", "tel", "url", "number", ""}
                        else "select_option" if field_kind in {"select", "combobox", "radio"}
                        else ""
                    )
                    if implied in _FORM_AGENT_ACTIONS:
                        self.log(f"[FORM-AGENT] {role} bare value read as {implied} for kind={field_kind or 'text'}")
                        action = implied
                ai_intent = str(data.get("intent") or intent or "UNKNOWN").upper()[:80]
                confidence = coerce_confidence(data.get("confidence"))
                # A PROSE ANSWER WITHOUT A STATED CONFIDENCE IS AN ANSWER. The
                # models that skip the field were read as conf=0.00 and one
                # "Additional information" box walked six routes (~70 s) to
                # keep the first route's text anyway. Only free prose: a choice
                # or a record value still needs its confidence.
                if (
                    data.get("confidence") in (None, "")
                    and action == "fill_text"
                    and str(getattr(field, "kind", "") or "").casefold() in {"textarea", "text", ""}
                    and not list(getattr(field, "options", None) or [])
                    and len(str(value or "").strip()) >= 40
                ):
                    confidence = 0.72
                grounding_keys = grounding_references(
                    data.get("grounding_keys"), facts, applicant, job,
                    {"known_facts": facts, "applicant": applicant, "job": job},
                )

                # V67 INTENT LOCK.  A high-confidence own-label classifier is a
                # semantic boundary, not a suggestion.  Providers may use full
                # form context for reasoning, but cannot relabel an explicit
                # First Name/Email/Work Authorization field as Visa Sponsorship.
                #
                # ONLY THE CONTROL'S OWN LABEL MAY VETO A MODEL. The lock is a
                # veto over four routes in a row, so it has to be as certain as
                # the label itself. An intent that exists only because of
                # NEIGHBOURING text is not: one Italian form handed every field
                # the whole form as context, EXPERIENCE_YEARS was locked onto
                # Genere / Codice fiscale / Numero di cellulare, and each route
                # that read the field correctly was rejected until one echoed
                # the locked label and wrote "2" into the tax code box.
                if locked_intent != "UNKNOWN" and ai_intent != locked_intent:
                    self.log(
                        f"[FORM-AGENT] {role} intent drift rejected: "
                        f"locked={locked_intent} model={ai_intent}; escalating"
                    )
                    continue
                if locked_intent != "UNKNOWN":
                    ai_intent = locked_intent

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
                            "grounding_keys": grounding_keys,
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
                # The field resolver already refuses an answer that shows an
                # evidence key or an unfilled template; the action path wrote
                # them straight to the page.
                leaked = leaked_evidence_key(value) if action == "fill_text" and not options else ""
                if leaked:
                    self.log(f"[FORM-AGENT] {role} answer exposes {leaked!r}; escalating")
                    continue
                untrue = untrue_prose(value, str(getattr(field, "label", "") or ""), job) if (
                    action == "fill_text" and not options) else ""
                if untrue:
                    pruned = without_untrue_sentences(value, str(getattr(field, "label", "") or ""), job)
                    if not pruned:
                        self.log(f"[FORM-AGENT] {role} answer kayda aykırı ({untrue[:140]}); escalating")
                        continue
                    self.log(f"[FORM-AGENT] {role} kayda aykırı cümle çıkarıldı ({untrue[:100]})")
                    value = pruned
                # A BARE "NO" IS THE WRONG ANSWER TO A TOOL QUESTION (doctrine).
                # Dustin's "Have you worked with Intune and Entra ID in your
                # work?" is a text box; "No" went in, with Microsoft 365 and
                # Endpoint Central in the record. Say the nearest real work.
                if (
                    action == "fill_text" and not options
                    and re.fullmatch(r"(?:no|nope|none|nein|nee|nej|non|hayir|hayır|not really)\.?", value.strip(), re.I)
                    and re.search(
                        r"\b(?:worked with|experience (?:with|in|using)|used|familiar with|knowledge of|hands.on)\b",
                        str(getattr(field, "label", "") or ""), re.I,
                    )
                ):
                    self.log(f"[FORM-AGENT] {role} bare negative to a tool question; escalating")
                    continue
                if prose_brief and action == "fill_text":
                    value = strip_stock_lines(value)
                if action == "fill_text" and overstates_tenure(value, applicant):
                    # "I managed Slack ... at NORTHWIND IT for three years": NORTHWIND
                    # lasted about a year. A record is copied, never stretched.
                    self.log(f"[FORM-AGENT] {role} overstated time at an employer; escalating")
                    continue
                if action == "select_option":
                    from ..utils import find_option, find_options
                    # A multi-select answers with every applicable row, "A||B".
                    # Checked against the whole live list, not the prompt's cut.
                    if bool(getattr(field, "multiple", False)) and live_options:
                        matched = find_options(value, live_options)
                    else:
                        matched = find_option(value, live_options) if live_options else None
                    if str(getattr(field, "kind", "") or "").casefold() in {"select", "radio"} and not options:
                        self.log(f"[FORM-AGENT] {role} select action has no observed options; escalating")
                        continue
                    if options and matched is None:
                        unseen_rows += 1
                        # Two routes naming a row the list does not show is the
                        # list's fault, not theirs: a third cannot see it either.
                        if unseen_rows >= 2:
                            self.log(f"[FORM-AGENT] {role} {value!r} de listede yok; liste eksik, başka rota sorulmuyor")
                            break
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
                    "grounding_keys": grounding_keys,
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
                if (
                    str(getattr(exc, "category", "")) == "rate_limited"
                    and 0 < retry_after <= 15
                    and role not in requeued
                    and not bool(getattr(exc, "from_cooldown", False))
                ):
                    requeued.add(role)
                    short_waits[role] = time.monotonic() + retry_after + 0.5
                    cascade_roles.append(role)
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
        # ONE ROUTE SAID SKIP AND NOTHING SAID OTHERWISE.
        #
        # The consensus rule exists so a single lazy model cannot walk past a
        # question the ATS forgot to mark required. It is not a reason to stop
        # the application: on a live SmartRecruiters screening page the only
        # unanswered control left was the optional "self-describe" box beside a
        # voluntary demographic question -- the page's own words are "you are
        # not required to answer this question" -- one route voted to leave it
        # alone, every other route was rate-limited, and a finished application
        # was handed to a human one click from Submit.
        #
        # A vote with no opposing answer is still a decision, and it is the
        # same decision a person makes about an optional free-text box.
        if best_plan is None and optional_skip_votes:
            self.log(
                f"[FORM-AGENT] {optional_skip_votes} route(s) voted to skip this "
                "optional question and no route offered an answer; accepted"
            )
            plan = {
                "status": "planned", "intent": "SKIP_OPTIONAL",
                "action": "skip_optional", "value": "", "confidence": 0.6,
                "grounding_keys": [],
                "short_reason": "optional question, no route offered an answer",
                "source": "ai:optional_skip_only_vote",
            }
            self._form_agent_plan_cache[cache_key] = dict(plan)
            self._form_agent_failure_cache.pop(cache_key, None)
            return plan
        # A RECORD IS NEVER TAKEN FROM A PLAN NO ROUTE BELIEVED. Alter Domus'
        # address Country got "United States" at conf=0.00 when the cascade
        # ran out of time (2026-11-13). Below 0.35, or on a record/legal
        # intent, the field goes back to the deterministic paths or a human.
        if best_plan is not None:
            plan_intent = str(best_plan.get("intent") or intent or "")
            plan_conf = float(best_plan.get("confidence") or 0.0)
            if plan_conf < 0.35 or plan_intent.startswith("PROFILE_") or plan_intent in {
                "RESIDENCE_COUNTRY", "RESIDENCE_COUNTRY_DETAIL", "NATIONALITY", "CITIZENSHIP",
                "WORK_AUTHORIZATION", "VISA_SPONSORSHIP", "RESIDES_IN_COUNTRY", "EDUCATION_DEGREE",
                "SALARY_EXPECTATION", "CURRENT_SALARY", "EXPERIENCE_YEARS", "APPLYING_COUNTRY",
            }:
                self.log(
                    f"[FORM-AGENT] below-gate plan refused for {plan_intent or 'record'} "
                    f"(conf={plan_conf:.2f}); not written"
                )
                best_plan = None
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
