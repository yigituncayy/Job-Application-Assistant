"""Write one selected answer and recover from observed validation failures.

Cursor movement belongs to filler. This module retains the existing identity
firewall, required-field checkpoint and optional-field deferral semantics.
"""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING
from .... import obs
from ..ai.form_agent_v2 import STRUCTURED_KINDS, classify_intent, semantic_compatible
from ..exceptions import ManualCheckpoint
from ..utils import normalize_text
from .common import _FieldUnrecoverable
from .answer_selection import AnswerDecision

if TYPE_CHECKING:
    from .engine import FormEngine


def write_answer(engine: FormEngine, decision: AnswerDecision,
                 ignored_optional: set[str]) -> AnswerDecision | None:
    """Return the accepted answer/provenance, or None for a deferred optional field."""
    field, answer = decision.field, decision.answer
    chosen_meta, chosen_from_ai = decision.metadata, decision.from_ai
    engine.scroll_to_field(field.key)
    try:
        engine._fill_field_with_recovery(field, answer)
    except _FieldUnrecoverable as exc:
        if "kimligi degisti" in normalize_text(str(exc.__cause__ or exc)):
            observed = engine.extract_fields()
            same_question = any(
                item.kind == field.kind
                and normalize_text(item.label) == normalize_text(field.label)
                for item in observed
            )
            if observed and not same_question:
                obs.event("field.reobserve_after_transition", field=field.key, kind=field.kind)
                return None  # no success receipt or learned answer is fabricated
            raise ManualCheckpoint(
                f"Alan kimliği değişti; eski cevaba AI onarımı uygulanmadı: {field.label}",
                code="field_identity_changed",
            ) from exc
        # A visible server/client-side validation message is actionable
        # evidence, not an immediate manual checkpoint.  Ask the field AI
        # once more with the exact validation text and retry the corrected
        # answer before giving up.
        validation_retry = False
        if field.kind != "password":
            try:
                fields_now = engine.extract_fields()
                refreshed = engine._match_field(fields_now, field)
                error_text = str((refreshed.error if refreshed else "") or exc.__cause__ or exc).strip()
                if error_text:
                    repair_field = engine._agent_prepare_field(refreshed or field)
                    repair_field = replace(
                        repair_field, valid=False, error=error_text,
                        context_text=(
                            f"{repair_field.context_text} | PREVIOUS FAILED ANSWER: {answer} "
                            f"| VALIDATION ERROR: {error_text}"
                        ),
                    )
                    print(f"      [FORM-AGENT-REPAIR] {field.label}: {error_text[:180]}")

                    # Structured repair sees the full live form and the
                    # CURRENT validation error/options before the older
                    # string-only resolver gets a chance. Authoritative
                    # PROFILE_* fields are excluded: if a supplied profile
                    # value is not accepted, AI may not substitute a
                    # different identity/location fact.
                    # Preserve the original profile firewall and extend
                    # it to all authoritative deterministic domains.
                    # Legacy invariant: allow_ai_repair = not bool(engine._semantic_profile_kind(repair_field))
                    repair_intent = classify_intent(
                        repair_field.label, repair_field.context_text,
                        kind=repair_field.kind, options=list(repair_field.options or []),
                    )
                    authoritative_intents = {
                        "START_AVAILABILITY", "START_DELAY_DAYS",
                        "LANGUAGE_PROFICIENCY", "LANGUAGE_FLUENCY",
                        "RESIDENCE_COUNTRY", "RESIDENCE_COUNTRY_DETAIL",
                        "CITIZENSHIP_COUNTRY", "CITIZENSHIP_COUNTRY_DETAIL",
                        "NATIONALITY", "NOTICE_PERIOD", "SALARY_EXPECTATION",
                    }
                    allow_ai_repair = (
                        not bool(engine._semantic_profile_kind(repair_field))
                        and repair_intent not in authoritative_intents
                        and not repair_intent.startswith("WORK_HISTORY_")
                    )
                    if allow_ai_repair and engine.ai_field_action_resolver is not None:
                        try:
                            observation = engine._agent_form_observation(fields_now, repair_field)
                            plan = engine.ai_field_action_resolver(repair_field, observation)
                        except Exception as planner_exc:  # noqa: BLE001
                            print(f"      [FORM-AGENT-REPAIR] planner failed: {type(planner_exc).__name__}: {planner_exc}")
                            plan = None
                        corrected = engine._agent_plan_answer(plan, repair_field)
                        if corrected and normalize_text(str(corrected)) != normalize_text(answer):
                            answer = str(corrected)
                            engine._fill_field_with_recovery(repair_field, answer)
                            chosen_from_ai = str((plan or {}).get("source") or "").casefold() != "policy"
                            chosen_meta = dict(plan or {})
                            chosen_meta.setdefault("source", "AI_REPAIR" if chosen_from_ai else "POLICY_REPAIR")
                            validation_retry = True
                            print(
                                f"      [FORM-AGENT-REPAIR] applied intent={(plan or {}).get('intent','')} "
                                f"value={answer[:100]}"
                            )

                    if not validation_retry and allow_ai_repair and engine.ai_field_resolver is not None:
                        print(f"      [AI-VALIDATION] fallback: {field.label}: {error_text[:180]}")
                        corrected = engine.ai_field_resolver(repair_field)
                        if corrected is not None and str(corrected).strip() and normalize_text(str(corrected)) != normalize_text(answer):
                            intent = classify_intent(
                                repair_field.label, repair_field.context_text,
                                kind=repair_field.kind, options=list(repair_field.options or [])
                            )
                            opts = list(repair_field.options or []) if repair_field.kind in STRUCTURED_KINDS else []
                            if semantic_compatible(intent, str(corrected), opts) and engine._answer_shape_safe(repair_field, str(corrected)):
                                answer = str(corrected)
                                engine._fill_field_with_recovery(repair_field, answer)
                                chosen_from_ai = True
                                chosen_meta = {"source": "AI_VALIDATION_REPAIR", "intent": intent}
                                if engine.ai_answer_meta_provider is not None:
                                    try:
                                        learned_meta = dict(engine.ai_answer_meta_provider() or {})
                                        chosen_meta.update(learned_meta)
                                        if learned_meta.get("canonical_intent"):
                                            chosen_meta["intent"] = learned_meta["canonical_intent"]
                                        chosen_meta["source"] = "AI_VALIDATION_REPAIR"
                                    except Exception as _obs_exc:
                                        obs.swallowed(_obs_exc, "fill_visible_form")
                                validation_retry = True
            except Exception as retry_exc:  # noqa: BLE001
                print(f"      [FORM-AGENT-REPAIR] retry failed: {type(retry_exc).__name__}: {retry_exc}")
        if not validation_retry:
            # Negatif kanıt: bu cevap bu form tarafından reddedildi.
            # Toplu cevap da yanlış çıkabilir; kovadan düşür.
            engine._batch_answers.pop(field.fingerprint, None)
            if engine.ai_reject_reporter is not None:
                try:
                    engine.ai_reject_reporter(
                        field, str(answer), str(exc.__cause__ or exc)
                    )
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "fill_visible_form")
            try:
                engine.answer_engine.reject_verified_answer(
                    label=field.label,
                    field_type=field.kind,
                    answer=str(answer),
                    context_text=field.context_text,
                    error=str(exc.__cause__ or exc),
                )
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "fill_visible_form")
            engine.db.record_field(
                engine.job.job_id,
                engine.site_name,
                engine.page.url,
                field.label,
                field.kind,
                "***" if field.kind == "password" else answer,
                "ERROR",
                str(exc.__cause__ or exc),
            )
            if field.required:
                # No optimistic acceptance.  The expected value must be
                # proven on the exact live control before the cursor can
                # move; a later gate cannot repair a false session
                # receipt or undo polluted durable learning.
                raise ManualCheckpoint(
                    f"Alan dolduruldu ancak doğrulanamadı/başarısız: {field.label} "
                    f"({exc.__cause__ or exc})",
                    code="field_unrecoverable",
                ) from exc

            ignored_optional.add(field.fingerprint)
            engine._deferred_operations.add(engine._operation_key(field))
            print(f"      ! {field.label}: alan atlandı ({exc.__cause__ or exc})")
            return None

    return AnswerDecision(field, str(answer), chosen_meta, chosen_from_ai)
