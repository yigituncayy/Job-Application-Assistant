"""Choose one ordered answer; never write a control or advance the cursor."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, TYPE_CHECKING
from .... import obs
from ..ai.form_agent_v2 import STRUCTURED_KINDS, classify_intent, semantic_compatible, not_applicable_option
from ..exceptions import ManualCheckpoint
from ..models import DetectedField
from ..utils import find_option, normalize_text, stable_hash

if TYPE_CHECKING:
    from .engine import FormEngine


@dataclass(frozen=True)
class AnswerDecision:
    field: DetectedField
    answer: str
    metadata: dict[str, Any]
    from_ai: bool


def choose_answer(engine: FormEngine, field: DetectedField,
                  fields: list[DetectedField], ignored_optional: set[str]) -> AnswerDecision | None:
    """None means re-observe; deliberate skips update the pass's ignored set.

    Exceptions preserve the existing manual-checkpoint contract. The caller
    receives the enriched field, origin and answer together, so metadata cannot
    accidentally belong to the previous cursor position.
    """
    chosen: tuple[DetectedField, str] | None = None
    chosen_from_ai = False
    chosen_meta: dict[str, Any] = {"source": "UNKNOWN", "intent": ""}

    # V67 PROFILE-FIRST FIREWALL.  Authoritative identity/contact fields
    # are resolved from the local profile BEFORE any legal policy or LLM
    # sees them.  This preserves strict DOM order while making it
    # structurally impossible for Visa Sponsorship=Yes to leak into
    # First Name / Last Name / Email / Phone / Address / LinkedIn.
    protected_semantic = engine._semantic_profile_kind(field)
    if protected_semantic:
        # V68 PROFILE OPTION LOCK. Before writing an authoritative
        # profile fact into a structured widget, observe its REAL
        # options. If Istanbul/Turkey/etc. is not offered, do not let
        # an LLM invent an alternative such as "Global".
        if field.kind in STRUCTURED_KINDS:
            try:
                prepared_profile_field = engine._agent_prepare_field(field)
                if prepared_profile_field.options:
                    field = prepared_profile_field
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "fill_visible_form")
        profile_answer = engine._deterministic_profile_answer(field)
        if (
            profile_answer
            and field.kind in STRUCTURED_KINDS
            and not field.options
            and not field.required
            and protected_semantic in {"city", "state"}
        ):
            ignored_optional.add(field.fingerprint)
            engine._deferred_operations.add(engine._operation_key(field))
            print(f"      [PROFILE-FIRST] optional opaque location control skipped: {field.label[:100]}")
            return None
        if profile_answer and engine._answer_shape_safe(field, profile_answer):
            if field.kind in STRUCTURED_KINDS and field.options:
                visible_profile_choice = find_option(str(profile_answer), list(field.options or []))
                if visible_profile_choice is None and protected_semantic in {"city", "state"}:
                    # A JURISDICTION LIST THE APPLICANT IS NOT IN.
                    #
                    # Jobvite's "Province / State" on a Fremont, CA role
                    # lists the 50 US states and offers "Not Applicable"
                    # as its first row. The applicant lives in Istanbul,
                    # so no state matched and the run stopped dead on an
                    # unrecoverable checkpoint -- with the form's own
                    # answer for exactly this case sitting in the list.
                    #
                    # Only city/state, and only a row the list itself
                    # offers: this picks the truthful option, it never
                    # invents a residence. Country keeps the hard stop,
                    # because a country list that omits Türkiye is a
                    # list the applicant genuinely cannot answer.
                    escape_row = not_applicable_option(list(field.options or []))
                    if escape_row:
                        print(
                            f"      [PROFILE-FIRST] {field.label[:60]}: "
                            f"{profile_answer} listede yok; listenin kendi "
                            f"karşılığı seçildi: {escape_row}"
                        )
                        visible_profile_choice = escape_row
                if visible_profile_choice is None:
                    if field.required:
                        raise ManualCheckpoint(
                            f"Profil değeri bu alanın görünür seçeneklerinde yok: {field.label} = {profile_answer}; "
                            f"seçenekler={list(field.options or [])[:12]}",
                            code="profile_option_unavailable", recoverable=False,
                        )
                    ignored_optional.add(field.fingerprint)
                    engine._deferred_operations.add(engine._operation_key(field))
                    print(f"      [PROFILE-FIRST] optional option unavailable -> skipped: {field.label[:100]}")
                    return None
                profile_answer = visible_profile_choice
            chosen = (field, str(profile_answer))
            chosen_meta = {"source": "PROFILE", "intent": f"PROFILE_{protected_semantic.upper()}"}
            print(
                f"      [PROFILE-FIRST] {protected_semantic}: "
                f"{('***' if field.kind == 'password' else str(profile_answer))[:100]}"
            )
        elif field.required:
            raise ManualCheckpoint(
                f"Profilde zorunlu kimlik/iletişim bilgisi yok: {field.label}",
                code="profile_fact_missing", recoverable=False,
            )
        else:
            ignored_optional.add(field.fingerprint)
            engine._deferred_operations.add(engine._operation_key(field))
            print(f"      [PROFILE-FIRST] optional missing -> skipped: {field.label[:100]}")
            return None

    # V70 repeatable collection policy.  Generic labels such as
    # ``Language`` / ``Proficiency Level`` carry too little information
    # for a field-only model, but their DOM occurrence unambiguously maps
    # to the ordered local language preferences.  Resolve them before
    # policy/LLM so provider rate limits cannot block the form.
    if chosen is None:
        history_answer = engine._repeatable_work_history_answer(fields, field)
        if history_answer:
            chosen = (field, str(history_answer))
            chosen_meta = {
                "source": "WORK_HISTORY_PROFILE",
                "intent": classify_intent(
                    field.label, field.context_text,
                    kind=field.kind, options=list(field.options or []),
                ),
            }
            print(f"      [WORK-HISTORY] {field.label}: {str(history_answer)[:100]}")

    if chosen is None:
        education_answer = engine._repeatable_education_answer(fields, field)
        if education_answer:
            chosen = (field, str(education_answer))
            chosen_meta = {
                "source": "EDUCATION_PROFILE",
                "intent": classify_intent(
                    field.label, field.context_text,
                    kind=field.kind, options=list(field.options or []),
                ),
            }
            print(f"      [EDUCATION] {field.label}: {str(education_answer)[:100]}")

    if chosen is None:
        collection_answer = engine._repeatable_language_answer(fields, field)
        if collection_answer:
            chosen = (field, str(collection_answer))
            chosen_meta = {"source": "COLLECTION_POLICY", "intent": "LANGUAGE_COLLECTION"}
            print(f"      [COLLECTION] {field.label}: {str(collection_answer)[:100]}")

    # A generic dependent such as "Please Specify" is interpreted only
    # through its nearest live parent. This keeps LinkedIn source detail
    # deterministic even when AI providers are rate-limited.
    if chosen is None:
        source_detail = engine._dependent_source_detail_answer(fields, field)
        if source_detail:
            chosen = (field, str(source_detail))
            chosen_meta = {"source": "DEPENDENCY_POLICY", "intent": "REFERRAL_SOURCE"}
            print(f"      [DEPENDENCY] referral source detail: {str(source_detail)[:100]}")

    # Policy planner now owns only true application-policy fields.
    # Country/work-auth/sponsorship remain policy-driven, while profile
    # identity is already locked above.
    policy_plan = engine._agent_policy_plan(field) if chosen is None else None
    if policy_plan:
        policy_action_name = str(policy_plan.get("action") or "").casefold()
        if policy_action_name == "manual_required":
            raise ManualCheckpoint(
                f"Hassas/kimliksel alan güvenli biçimde otomatik cevaplanamaz: {field.label}",
                code="sensitive_fact_manual", recoverable=True,
            )
        if policy_action_name == "skip_optional" and not field.required:
            ignored_optional.add(field.fingerprint)
            engine._mark_deliberate_blank(field)
            print(f"      [FORM-AGENT] policy skip optional: {field.label[:100]}")
            return None
        planned = engine._agent_plan_answer(policy_plan, field)
        if planned:
            chosen = (field, planned)
            chosen_meta = dict(policy_plan)
            chosen_meta["source"] = "POLICY"
            print(
                f"      [FORM-AGENT] policy intent={policy_plan.get('intent')} "
                f"action={policy_plan.get('action')} value={planned[:100]} "
                f"conf={float(policy_plan.get('confidence') or 0):.2f}"
            )

    # Deterministic/profile/learned DB answer wins when semantically
    # compatible with the CURRENT live option set.  A profile country
    # must not be forced into a dropdown that visibly offers only Other.
    if chosen is None:
        try:
            answer = engine._answer_for_field(field, allow_prompt=False)
        except Exception:
            answer = None
        if answer is not None and str(answer).strip():
            intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
            structured_options = list(field.options or []) if field.kind in STRUCTURED_KINDS and field.options else []
            semantic_ok = semantic_compatible(intent, str(answer), structured_options)
            shape_ok = engine._answer_shape_safe(field, str(answer))
            if semantic_ok and shape_ok:
                chosen = (field, str(answer))
                chosen_meta = {"source": "LOCAL_MEMORY_OR_PROFILE", "intent": intent}
            else:
                print(
                    f"      [SEMANTIC-GUARD] rejected cross-field answer: "
                    f"intent={intent} value={str(answer)[:80]} options={len(structured_options)} "
                    f"semantic_ok={semantic_ok} shape_ok={shape_ok}"
                )

    # Form Agent v2 gets the whole ordered form but returns ONE action
    # for the current field only. Re-observation after the action reveals
    # any conditional follow-up before the next decision.
    field_planner_exhausted = False
    if chosen is None and engine.ai_field_action_resolver is not None:
        op = engine._operation_key(field)
        # One provider cascade per *live semantic state*. The old
        # two-attempt allowance resent the same full field/form input
        # after a 429. A real option/label change gets a fresh key and
        # remains eligible; an identical rerender does not spend quota.
        attempt_key = stable_hash(
            op,
            normalize_text(field.label),
            field.kind,
            "\x1f".join(str(x) for x in list(field.options or [])),
        )
        attempts = engine._agent_plan_attempts.get(attempt_key, 0)
        if attempts < 1:
            engine._agent_plan_attempts[attempt_key] = attempts + 1
            observation = engine._agent_form_observation(fields, field)
            try:
                plan = engine.ai_field_action_resolver(field, observation)
            except Exception as exc:  # noqa: BLE001
                print(f"      [FORM-AGENT] planner error: {type(exc).__name__}: {exc}")
                plan = None
            answer = engine._agent_plan_answer(plan, field)
            if answer:
                chosen = (field, answer)
                chosen_from_ai = str((plan or {}).get("source") or "").casefold() != "policy"
                chosen_meta = dict(plan or {})
                chosen_meta.setdefault("source", "AI" if chosen_from_ai else "POLICY")
                print(
                    f"      [FORM-AGENT] intent={(plan or {}).get('intent','')} "
                    f"action={(plan or {}).get('action','')} value={answer[:100]} "
                    f"conf={float((plan or {}).get('confidence') or 0):.2f}"
                )
            elif isinstance(plan, dict) and str(plan.get("action") or "").casefold() == "skip_optional" and not field.required:
                ignored_optional.add(field.fingerprint)
                engine._mark_deliberate_blank(field)
                return None
            elif isinstance(plan, dict) and str(plan.get("action") or "").casefold() == "manual_required":
                if field.required:
                    # "NO VERIFIABLE FACT" IS NOT THE SAME AS "NO ANSWER".
                    #
                    # A missing licence number must stop the run. A
                    # question about what the applicant is willing to do
                    # must not: he answered it once, in his profile, and
                    # the field-scoped model sees that stance together
                    # with his whole history. Stopping there threw away
                    # a finished form over its last question.
                    if not engine._stance_or_open_question(field):
                        raise ManualCheckpoint(
                            f"Form Agent bu zorunlu alan için doğrulanabilir gerçek bulamadı: {field.label}",
                            code="form_agent_manual_required", recoverable=True,
                        )
                    print(
                        "      [FORM-AGENT] manual_required bir duruş/açık uçlu "
                        f"soruda: alan modeline devrediliyor: {field.label[:70]}"
                    )
                else:
                    ignored_optional.add(field.fingerprint)
                    engine._deferred_operations.add(engine._operation_key(field))
                    return None
            elif isinstance(plan, dict) and str(plan.get("action") or "").casefold() == "provider_unavailable":
                field_planner_exhausted = True
                print(
                    "      [AI-FIELD] duplicate provider cascade skipped; "
                    "full-form planner already exhausted routes"
                )

    # Backward-compatible field answer path remains as a final semantic
    # fallback, primarily for rich free text. It now executes only after
    # the structured agent/policy layers had a chance to reason globally.
    if (
        chosen is None
        and engine.ai_field_resolver is not None
        and not field_planner_exhausted
        and engine._optional_field_worth_ai(field)
    ):
        try:
            # Re-open/re-read the current dropdown immediately before
            # the last-resort field model. This closes the V78 gap where
            # a full-form planner observed 100 options but a later field
            # resolver received a freshly reconstructed options=[] row.
            ai_field_in = engine._agent_prepare_field(field)
            if len(str(field.label or "").strip()) < 3:
                recovered = engine._context_question_label(field)
                if recovered:
                    ai_field_in = replace(ai_field_in, label=recovered)
                    print(f"      [AI-FIELD] label recovered: {recovered}")
            print(
                f"      [AI-FIELD] resolving in order: {ai_field_in.label} "
                f"type={ai_field_in.kind} options={len(ai_field_in.options)}"
            )
            ai_answer = engine.ai_field_resolver(ai_field_in)
        except Exception as exc:  # noqa: BLE001
            print(f"      [AI-FIELD] resolver error: {type(exc).__name__}: {exc}")
            ai_answer = None
        if ai_answer is not None and str(ai_answer).strip():
            intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
            opts = list(field.options or []) if field.kind in STRUCTURED_KINDS and field.options else []
            semantic_ok = semantic_compatible(intent, str(ai_answer), opts)
            shape_ok = engine._answer_shape_safe(field, str(ai_answer))
            if semantic_ok and shape_ok:
                chosen = (field, str(ai_answer))
                chosen_from_ai = True
                chosen_meta = {"source": "AI_FIELD", "intent": intent}
                if engine.ai_answer_meta_provider is not None:
                    try:
                        learned_meta = dict(engine.ai_answer_meta_provider() or {})
                        chosen_meta.update(learned_meta)
                        if learned_meta.get("canonical_intent"):
                            chosen_meta["intent"] = learned_meta["canonical_intent"]
                        chosen_meta["source"] = "AI_FIELD"
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
            else:
                print(
                    f"      [SEMANTIC-GUARD] rejected cross-field answer: intent={intent} "
                    f"value={str(ai_answer)[:80]} semantic_ok={semantic_ok} shape_ok={shape_ok}"
                )
                if engine.ai_reject_reporter is not None:
                    try:
                        engine.ai_reject_reporter(field, str(ai_answer), "semantic/shape mismatch")
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")


    if chosen is None:
        protected_semantic = engine._semantic_profile_kind(field)
        if protected_semantic and field.required:
            raise ManualCheckpoint(
                f"Profilde zorunlu kimlik/iletişim bilgisi yok: {field.label}",
                code="profile_fact_missing",
                recoverable=False,
            )
        if not field.required:
            # Optional identity/decorative inputs remain skippable, but
            # an actual application question (radio/select/combobox or
            # long text) is not optional to the automation contract.
            # Preserve it for the coverage gate so Next/Submit cannot
            # silently skip it merely because every provider is down.
            if engine._optional_field_worth_ai(field):
                unresolved = getattr(
                    engine, "_unresolved_question_operations", None
                )
                if not isinstance(unresolved, set):
                    unresolved = set()
                    engine._unresolved_question_operations = unresolved
                unresolved.add(engine._operation_key(field))
            ignored_optional.add(field.fingerprint)
            engine._deferred_operations.add(engine._operation_key(field))
            return None
        if engine.defer_unknown_required_to_ai:
            raise ManualCheckpoint(
                f"AI analizi gereken zorunlu alan: {field.label}",
                code="semantic_field_unknown",
                recoverable=True,
            )
        answer = engine._answer_for_field(field, allow_prompt=True)
        if answer is None or not str(answer).strip():
            raise ManualCheckpoint(
                f"Zorunlu alan cevaplanamadı: {field.label}",
                code="required_field_unanswered",
                recoverable=False,
            )
        chosen = (field, str(answer))

    selected_field, answer = chosen
    return AnswerDecision(selected_field, answer, chosen_meta, chosen_from_ai)
