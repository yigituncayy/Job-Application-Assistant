"""FieldAnswer responsibilities of RecoveryCoordinator."""
from __future__ import annotations
from .session_health import by_health, rate_limited_for_run

import json
import hashlib
import time
import uuid
import re
from dataclasses import field, replace
from typing import Any
from .cascade import DIFFICULT_ROLES, TEXT_CASCADE_ROLES, text_cascade
from .observer import sanitize_known_facts
from .provider import ProviderBadRequest, ProviderError, ProviderInvalidResponse
from .form_contract import (
    ANSWERING_DOCTRINE,
    FIELD_SYSTEM_PROMPT,
    compact_json,
    leaked_evidence_key,
    prose_box_brief,
    PROSE_TEMPERATURE,
    provider_identity,
    scalar_answer,
    strip_stock_lines,
)
from .prompts import coerce_confidence
from .types import ModelUsage
from .form_agent_v2 import classify_intent, semantic_compatible
from .intent_classification import asks_for_detail
from .prose_truth import untrue_prose
from .form_context import compact_applicant_context, compact_job_context, field_evidence
from .career_evidence import select_career_evidence, question_scope
from .... import obs
from .runtime_payload import (
    completion_budget,
)

class FieldAnswerMixin:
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

        # The action planner already excludes uploads. The fallback answer
        # route must enforce the same boundary: a model cannot verify a file
        # receipt and must never replace a local path with generated prose.
        if str(getattr(field, "kind", "") or "").casefold() in {"file", "password", "hidden"}:
            return None

        import json

        facts = sanitize_known_facts(
            dict(known_facts or {}), allowed_keys=allowed_fact_keys
        )

        applicant = dict(applicant_context or {})
        job = compact_job_context(job_context)
        options = [str(x) for x in list(getattr(field, "options", []) or [])]
        intent = classify_intent(
            str(getattr(field, "label", "") or ""),
            str(getattr(field, "context_text", "") or ""),
            kind=str(getattr(field, "kind", "") or ""),
            options=options,
        )
        # Same rule as resolve_field_action: a lock that vetoes the model has
        # to come from the control's OWN label, never from a neighbour that
        # happened to land in this field's context.
        own_intent = classify_intent(
            str(getattr(field, "label", "") or ""),
            "",
            kind=str(getattr(field, "kind", "") or ""),
            options=options,
        )
        locked_intent = intent if intent == own_intent else "UNKNOWN"
        field_type = str(getattr(field, "kind", "") or "")[:40]
        applicant_evidence, job_evidence = field_evidence(
            intent, field_type, applicant, job,
            question=str(getattr(field, "label", "") or ""),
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
            "intent_hint": intent,
            "required": bool(getattr(field, "required", False)),
            "options": options,
            "context": str(getattr(field, "context_text", "") or "")[:1800],
        }
        if bool(getattr(field, "multiple", False)):
            payload["multiple"] = True
        if int(getattr(field, "max_chars", 0) or 0) > 0:
            payload["max_characters"] = int(field.max_chars)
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
                "multiple": bool(payload.get("multiple")),
                "required": payload["required"],
                "options": payload["options"],
                "context": payload["context"],
                "host": payload["host"],
                # Doğrulama hatası imzanın parçası olmalı: aynı soru + aynı
                # bağlam ama farklı hata metni, farklı bir cevap gerektirir.
                "error": str(getattr(field, "error", "") or "")[:300],
                "evidence": [facts, applicant, job],
                "rejected": rejected,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        cache_signature = hashlib.sha256(cache_signature.encode("utf-8")).hexdigest()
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

        system = FIELD_SYSTEM_PROMPT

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
        factory = self._provider_factory()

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
        # A ONE-LINE BOX CAN STILL ASK WHY.
        #
        # "... authorized to work there? (If you require visa sponsorship now
        # or in the future, please provide a brief explanation.)" is a single
        # text input, so it missed the paragraph rule below and got a token.
        # It does not want 4-8 sentences; it wants the answer and the reason.
        explanation_box = (
            not options
            and not professional_free_text
            and str(payload["field_type"]) in {"text", "textarea", ""}
            and asks_for_detail(str(payload["question"] or ""))
        )
        role_order = by_health(text_cascade(professional_free_text or explanation_box), self.config.model_for)

        # A PROSE BOX WANTS PROSE.
        #
        # Ashby's "Why Nascent?*" came back as one generic sentence -- "Nascent
        # is a company that focuses on innovation and growth" -- which says
        # nothing about the applicant and could have been written about any
        # employer. The Easy Apply engine already tells its model that such a
        # box wants 4-8 sentences; the external engine never did, and its
        # prompt is separate on purpose.
        # The move (Istanbul -> the job's city, visa) is said in the same
        # breath: see prose_box_brief.
        if professional_free_text or explanation_box:
            system = system + prose_box_brief(
                known_facts, applicant_context, job_context,
                paragraph=professional_free_text,
                question=str(payload["question"] or ""),
            ) + (
                " If the question also asks a yes/no, open with it in a full "
                "sentence and spend the rest on the detail."
            )

        def _field_messages(model_id: str) -> list[dict[str, str]]:
            user_payload = compact_json(payload)
            # Groq recommends user-only instructions for Qwen reasoning models.
            # Keeping this model-specific avoids weakening GPT-OSS's system-role
            # instruction hierarchy.
            if str(model_id or "").casefold().startswith("qwen/qwen3."):
                return [{
                    "role": "user",
                    "content": system + "\n\nAPPLICATION FIELD INPUT JSON:\n" + user_payload,
                }]
            return [
                {"role": "system", "content": system},
                {"role": "user", "content": user_payload},
            ]

        def _call_field_provider(role: str, model: Any, *, relaxed: bool = False):
            remaining = cascade_deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderInvalidResponse("field answer deadline exhausted")
            remaining = min(remaining, 25.0 if professional_free_text or explanation_box else 12.0)
            relaxed = relaxed or (
                job_key, "answer", *provider_identity(model)
            ) in self._relaxed_field_routes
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
                # A 6-9 sentence paragraph plus a reasoning route's thinking
                # does not fit in 700; Groq refuses more than ~1000 outright.
                max_tokens=completion_budget(
                    effective,
                    1000 if professional_free_text
                    else 1000 if role in {"gemini", "gemini_lite"} else 700,
                ),
                has_image=False,
                time_budget_seconds=remaining,
                temperature=(
                    PROSE_TEMPERATURE if (professional_free_text or explanation_box) else None
                ),
            )

        # Field questions use a separate bounded semantic budget. A technical
        # page-recovery call (for example an early missing Continue button) must
        # never consume the only budget available for Citizenship, work auth,
        # clearance, experience and the rest of a real multi-question form.
        cascade_budget = self._cascade_budget_seconds()
        cascade_deadline = time.monotonic() + cascade_budget
        attempted_providers: set[tuple[str, ...]] = set()
        manual_roles: list[str] = []
        for role in role_order:
            if time.monotonic() >= cascade_deadline:
                self.log("[AI-FIELD] cascade time budget exhausted")
                break
            if (
                field_limit > 0
                and int(self._field_calls_by_job.get(job_key, 0)) >= field_limit
            ):
                break
            model = self.config.model_for(role)
            if self._transport is None and rate_limited_for_run(model):
                continue
            if model is None:
                continue
            identity = provider_identity(model)
            if identity in attempted_providers:
                continue
            attempted_providers.add(identity)
            used_relaxed_retry = False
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
                    used_relaxed_retry = True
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
                    if (professional_free_text and raw and len(raw) <= 4000
                        and getattr(response, "finish_reason", "") != "length"
                        and not raw.startswith(("{", "[", "```"))):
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
                if used_relaxed_retry and data.get("status") in {"answered", "manual_required"}:
                    self._relaxed_field_routes.add((job_key, "answer", *identity))
                status = str(data.get("status") or "").strip().casefold()
                answer = scalar_answer(data.get("answer"))
                confidence = coerce_confidence(data.get("confidence"))
                if status == "answered" and answer:
                    effective_intent = str(
                        data.get("canonical_intent")
                        or intent
                        or classify_intent(payload["question"], payload["context"], kind=payload["field_type"], options=options)
                    ).strip().upper()
                    if locked_intent != "UNKNOWN" and effective_intent != locked_intent:
                        self.log(
                            f"[AI-FIELD] intent drift rejected: locked={locked_intent} "
                            f"model={effective_intent}"
                        )
                        continue
                    # If options exist, prefer a visible option. Exact or
                    # normalized match is accepted; country aliases get a tiny
                    # deterministic bridge so Türkiye -> Turkey works even if a
                    # model returns the canonical profile spelling.
                    if options:
                        from ..utils import find_option, find_options
                        matched = (
                            find_options(answer, options)
                            if payload.get("multiple") else find_option(answer, options)
                        )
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
                                    "canonical_intent": effective_intent[:60],
                                    "reusable": data.get("reusable") is True,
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
                    if re.fullmatch(
                        r"(?:manual[_ ]?required|skip[_ ]?optional|unknown|null|undefined)",
                        answer.strip(), re.I,
                    ) and not options:
                        self.log(
                            f"[AI-FIELD] {payload['question']}: {role} answered with a status word "
                            f"{answer!r}; escalating"
                        )
                        continue
                    # A REPLY IS NOT A HEADING. "Most relevant project you worked
                    # on: At my job at NORTHWIND..." -- the box already says it.
                    question_text = str(payload.get("question") or "").strip().rstrip("?:*").strip()
                    if question_text and not options and answer.casefold().startswith(question_text.casefold()):
                        rest = answer[len(question_text):].lstrip(" ?:*-–—").lstrip()
                        if len(rest) >= 2:
                            answer = rest
                    leaked = leaked_evidence_key(answer)
                    if leaked and not options:
                        self.log(
                            f"[AI-FIELD] {payload['question']}: answer exposes evidence key "
                            f"{leaked!r}; escalating"
                        )
                        continue
                    # THE RECORD, NOT THE MODEL'S IMAGINATION (ai/prose_truth):
                    # "configured PIM", "managed Okta", "I am cautious about AI".
                    untrue = "" if options else untrue_prose(answer, str(payload.get("question") or ""), job)
                    if untrue:
                        self.log(f"[AI-FIELD] {payload['question'][:80]}: kayda aykırı ({untrue[:140]}); escalating")
                        continue
                    if professional_free_text or explanation_box:
                        answer = strip_stock_lines(answer)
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
                        "canonical_intent": effective_intent[:60],
                        "reusable": data.get("reusable") is True,
                        "confidence": confidence,
                        "question": payload["question"],
                        "options": list(options),
                    }
                    self._field_answer_meta_cache[(job_key, cache_signature)] = dict(
                        self.last_answer_meta
                    )
                    return answer

                if status == "manual_required":
                    manual_roles.append(role)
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
        if manual_roles and self._is_free_text_question(field, options):
            forced = self._force_free_text_answer(
                payload, job_key, cache_signature, host=host, ats=ats,
                roles=manual_roles[:1], deadline=cascade_deadline,
                brief=prose_box_brief(
                    known_facts, applicant_context, job_context,
                    paragraph=str(getattr(field, "kind", "") or "").casefold() == "textarea",
                    question=str(payload["question"] or ""),
                ),
            )
            if forced:
                return forced
        return None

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
            if question_scope(question)["contexts"]:
                # Shared batch history exposes other fields' employment stories.
                # Let the normal per-field fallback answer with isolated evidence.
                continue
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
                "career_evidence": select_career_evidence(
                    dict(applicant_context or {}).get("career_knowledge"),
                    question, job_context, max_chars=1900, max_items=2,
                ) if kind in {"text", "textarea", "contenteditable"} and not getattr(item, "options", None) else [],
            })
        if not askable:
            return {}

        payload = {
            "host": str(host or "")[:160],
            "ats": str(ats or "")[:80],
            "job": self._bounded_ctx(job_context),
            "applicant": self._bounded_ctx({
                key: value for key, value in dict(applicant_context or {}).items()
                if key != "career_knowledge"
            }),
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
            "For behavioral/scenario free text, use that field's career_evidence first. Never borrow another field's project. If no matching example exists, state the gap briefly; never relabel employment as a personal project. "
            "Match each answer to its own question. Motivation/why-this-company questions "
            "need reasons grounded in the role and known company facts, linked to career "
            "interests; no commands, technical repair story or STAR example unless also "
            "explicitly requested. Do not invent company culture or personal admiration. "
            "Lead motivation with interest in the work, not an employer-history summary; "
            "omit location/language/logistics unless asked and never infer culture from "
            "the question language. "
            "Availability and work preferences need direct answers, not project stories. "
            "For technical experience or explicitly requested examples, use that field's "
            "career_evidence; never borrow another field's project to answer motivation. "
            "Keep its company attribution and claim_limits: never invent a result, commands or metrics. "
            "Work performed during internships is professional work; describe the actual actions directly. "
            "Leave answer empty ONLY for a missing identity/legal fact (passport number, national id, "
            "exact salary history, a licence not held). Never leave motivation, availability, relocation, "
            "language level, work style or experience questions empty. "
            "Never invent employers, dates, certifications or legal status absent from the profile. "
            "canonical_intent: SCREAMING_SNAKE_CASE meaning of the question, identical across wordings/languages. "
            "reusable: true only if the answer is a stable fact identical on another company's form. "
            "Return only the JSON object."
        )

        job_key = str(job_id or "__default_job__")
        factory = self._provider_factory()
        for role in by_health(TEXT_CASCADE_ROLES, self.config.model_for):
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
    def _is_free_text_question(field: Any, options: list[str]) -> bool:
        """Seçeneksiz, kimlik/hukuk dışı, yazılabilir bir soru mu?"""
        if options:
            return False
        kind = str(getattr(field, "kind", "") or "").casefold()
        if kind not in {"textarea", "text"}:
            return False
        intent = classify_intent(
            str(getattr(field, "label", "") or ""),
            str(getattr(field, "context_text", "") or ""), kind=kind, options=options,
        )
        if intent.startswith("PROFILE_") or intent in {
            "WORK_AUTHORIZATION", "VISA_SPONSORSHIP", "CITIZENSHIP_REQUIREMENT",
            "SENSITIVE_MANUAL",
            "VOLUNTARY_DEMOGRAPHICS", "SALARY_EXPECTATION", "FORMER_EMPLOYEE",
            "FORMER_EMPLOYEE_DETAIL", "CURRENT_TARGET_EMPLOYEE",
        }:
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
        roles: list[str],
        deadline: float,
        host: str = "",
        ats: str = "",
        brief: str = "",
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
        # The doctrine is shared with every other route on purpose: this path
        # exists because a model refused, and a refusal is a posture problem,
        # not a schema problem. Removing manual_required from the schema only
        # forces SOME answer; the doctrine is what makes it a good one instead
        # of an apologetic "I have not worked with that".
        system = (
            "Write the applicant's answer to ONE job-application free-text question. "
            "You MUST produce an answer; refusing is not an option and there is no "
            "manual fallback. "
            + ANSWERING_DOCTRINE +
            "The job location/country is never a language instruction. Infer language only from this question and its live form context; an English question always gets an English answer, including jobs located in Türkiye. "
            "Write in the language of the question when it is English, Turkish or German; any other language gets English. Be concrete and specific to this "
            "role, first person. "
            "No greeting, no signature, no placeholders like [Name]. "
            "Return only the JSON object."
            + brief
        )
        factory = self._provider_factory()
        # A changed prompt may repair an over-cautious manual decision. It
        # cannot repair an outage or a malformed response: never start another
        # provider cascade, and never renew the field's budget here.
        for role in roles[:1]:
            remaining = deadline - time.monotonic()
            limit = int(getattr(self.config.budget, "max_field_answer_calls_per_job", 0) or 0)
            if remaining <= 0 or (limit > 0 and self._field_calls_by_job.get(job_key, 0) >= limit):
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
                        {"role": "user", "content": compact_json(payload)},
                    ],
                    difficult=(role in DIFFICULT_ROLES),
                    json_schema=schema if model.response_mode == "strict_json_schema" else None,
                    max_tokens=completion_budget(model, 1000 if "PARAGRAPH" in brief else 700),
                    has_image=False,
                    temperature=PROSE_TEMPERATURE,
                    time_budget_seconds=remaining,
                )
                self._field_calls_by_job[job_key] = int(
                    self._field_calls_by_job.get(job_key, 0)
                ) + 1
                data = response.json()
                if not isinstance(data, dict) or getattr(response, "finish_reason", "") == "length":
                    continue
                answer = scalar_answer(data.get("answer"))
                leaked = leaked_evidence_key(answer)
                if leaked:
                    self.log(
                        f"[AI-FIELD] forced free-text exposes evidence key {leaked!r} via {role}"
                    )
                    continue
                untrue = untrue_prose(answer, str(payload.get("question") or ""), payload.get("job"))
                if untrue:
                    self.log(f"[AI-FIELD] forced free-text kayda aykırı via {role}: {untrue[:140]}")
                    continue
                answer = strip_stock_lines(answer)
                if len(answer) >= 8:
                    self.log(
                        f"[AI-FIELD] FORCED free-text answer via {role}: {answer[:120]}"
                    )
                    self._field_answer_cache[(job_key, cache_signature)] = answer
                    # Serbest metin ilana özeldir: metni saklama, niyeti sakla.
                    self.last_answer_meta = {
                        "canonical_intent": "FREE_TEXT_MOTIVATION",
                        "reusable": False,
                        "confidence": coerce_confidence(data.get("confidence")),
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
