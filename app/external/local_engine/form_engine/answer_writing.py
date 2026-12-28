"""Write one selected answer and recover from observed validation failures.

Cursor movement belongs to filler. This module retains the existing identity
firewall, required-field checkpoint and optional-field deferral semantics.
"""
from __future__ import annotations

from app import applicant

import re
from dataclasses import replace
from typing import TYPE_CHECKING
from .... import obs
from ..ai.form_agent_v2 import STRUCTURED_KINDS, classify_intent, semantic_compatible
from ..ai.intent_history import asks_current_pay
from ..exceptions import ManualCheckpoint
from ..utils import find_option, normalize_text
from .common import _FieldUnrecoverable
from .answer_selection import AnswerDecision

if TYPE_CHECKING:
    from .engine import FormEngine


_OTHER_ROW_RX = re.compile(r"(?i)^\s*(?:other|others|andere|anders|autre|autres|otro|otra|altro|outro|diğer|diger)\b")
_OWN_NAME_LIST_RX = re.compile(r"(?i)\b(school|university|universit\w*|institution|college|hochschule|employer|company|firma)\b")


def _same_row_in_list_words(field, answer: str, left_on: str, off_list: bool) -> bool:
    """The row the list kept says the answer in the list's own words.

    Bending Spoons kept "On-site (Madrid)" for "Madrid (Spain)", Malwarebytes
    "The applicant/them/their" for "The applicant/Him", Oracle "Other" for a school its 399 rows do not
    carry (2026-11-14): each stopped the job as a wrong row.
    """
    from ..ai.semantic_base import is_bare_boolean

    if is_bare_boolean(answer) or is_bare_boolean(left_on):
        return False
    have = set(normalize_text(left_on).replace("/", " ").split())
    head = normalize_text(re.sub(r"\([^)]*\)", " ", answer)).replace("/", " ").split()
    if head and all(word in have for word in head):
        return True
    # "Anadolu" is Anadolu University in the list's words (Lincoln Financial).
    if re.search(r"(?i)\b(?:school|university|college|institution)\b", str(field.label or "")):
        kind = {"university", "universitesi", "college", "of", "the", "school"}
        if have - kind and have - kind == set(head) - kind:
            return True
    if off_list and _OTHER_ROW_RX.match(left_on) and _OWN_NAME_LIST_RX.search(str(field.label or "")):
        return True
    return False


def write_answer(engine: FormEngine, decision: AnswerDecision,
                 ignored_optional: set[str]) -> AnswerDecision | None:
    """Return the accepted answer/provenance, or None for a deferred optional field."""
    field, answer = decision.field, decision.answer
    chosen_meta, chosen_from_ai = decision.metadata, decision.from_ai
    engine.scroll_to_field(field.key)
    # The receipt holds what the box can hold (maxlength), not the draft.
    answer = engine._fit_to_max_length(field, str(answer))
    # THE SITE ALREADY SAID WHICH DATE SHAPE IT TAKES. Every medmix date box
    # was written twice as "April 2024" before its own message was read again:
    # 10 s a box (2026-12-12). What the first box taught serves the rest.
    page_key = str(getattr(engine.page, "url", "") or "").split("#")[0]
    taught = engine.__dict__.setdefault("_site_date_shape", {}).get(page_key)
    if taught and field.kind == "text" and not field.error and re.match(r"(?i)^[a-z]+ \d{4}$", str(answer).strip()) \
            and re.search(r"(?i)\b(?:date|from|to|start|end|datum|von|bis)\b", str(field.label or "")):
        from .common import _format_history_date_for_field

        answer = _format_history_date_for_field(str(answer), replace(field, error=taught)) or answer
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
        # A WRITE THAT DID NOT COMMIT IS NOT A REJECTED ANSWER.
        #
        # With no message from the site, error_text used to fall back to the
        # engine's own exception ("exact structured state did not commit",
        # "Alan DOM'dan kayboldu"), and the model was asked for a "corrected"
        # answer to a question it had already answered right: HeyJobs asked
        # it five times about one Ja/Nein row, SuccessFactors twice about a
        # source list whose answer was on screen. Another answer can only help
        # when the site said no, or when the answer is not one of the options.
        answer_rejected = True
        if field.kind != "password":
            try:
                fields_now = engine.extract_fields()
                refreshed = engine._match_field(fields_now, field)
                site_error = str((refreshed.error if refreshed else "") or "").strip()
                error_text = str(site_error or exc.__cause__ or exc).strip()
                live_options = list(((refreshed or field).options) or [])
                off_list = bool(live_options) and find_option(str(answer), live_options) is None
                answer_rejected = bool(site_error) or off_list
                # THE SITE NAMED THE DATE SHAPE. medmix (Cornerstone): "April
                # 2025" -> "Please enter a valid date in the format of
                # mm/yyyy"; the same record is rewritten in that shape once,
                # before any model is asked (2026-11-22).
                if site_error and field.kind in {"text", "date"} and re.search(r"(?i)\b(?:mm|dd|yyyy)\b", site_error):
                    from .common import _format_history_date_for_field

                    reshaped = _format_history_date_for_field(
                        str(answer), replace(refreshed or field, error=site_error))
                    if reshaped and reshaped != str(answer):
                        print(f"      [DATE-SHAPE] {field.label[:60]}: '{answer}' -> '{reshaped}' (sitenin istediği biçim)")
                        try:
                            engine._fill_field_with_recovery(refreshed or field, reshaped)
                            engine._site_date_shape[page_key] = site_error
                            return AnswerDecision(field=refreshed or field, answer=reshaped,
                                                  metadata=chosen_meta, from_ai=chosen_from_ai)
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "write_answer.date_shape")
                # A FAILED PICK MUST NOT LEAVE ANOTHER ROW CHOSEN. Revolut's
                # "How did you hear about our job posting?" was empty, the
                # write of "Social media ... (LinkedIn ...)" failed, and the
                # list was left on its first row, "I have friends/family who
                # work at Revolut" -- a claim that would have been sent.
                left_on = str((refreshed.value if refreshed else "") or "").strip()
                if (
                    field.kind in {"select", "combobox", "radio"}
                    and not str(field.value or "").strip()
                    and left_on
                    and normalize_text(left_on) != normalize_text(str(answer))
                    # A tag box that took the first of "Linux, VMware, ..." holds
                    # a true part of the answer (Thesis SM skills, 2026-12-22).
                    and normalize_text(left_on) not in [
                        normalize_text(part) for part in re.split(r"\s*(?:\|\||[,;])\s*", str(answer))]
                    # "Turkish" for "Turkey" is the right row in the list's words (Deloitte).
                    and not engine._value_matches_expected(field, left_on, str(answer))
                    # "English" for "English (US)" is the same row without its
                    # region (CSC Oracle language list, 2026-11-12).
                    and normalize_text(re.sub(r"\s*\([^)]*\)\s*$", "", str(answer))) != normalize_text(left_on)
                    # SuccessFactors shows its EMPTY list as "No Selection" (RINA).
                    and not re.search(r"(?i)^\s*(?:select|choose|please|seçiniz|--|no selection|none selected|keine auswahl|nessuna selezione|aucune s[ée]lection)", left_on)
                    # ...and its EMPTY SEARCH as "There were no results" (Elements
                    # Solutions "Language Variant", 2026-11-28): a message, not a row.
                    and not re.search(r"(?i)^\s*(?:there (?:were|are) no (?:results|matches)|no (?:results|matches|options)( found)?|keine (?:ergebnisse|treffer)|sonuç (?:yok|bulunamadı))\b", left_on)
                    and not _same_row_in_list_words(field, str(answer), left_on, off_list)
                    # A SCHOOL THE LIST DOES NOT HOLD IS "OTHER". Oracle's 399
                    # schools have no Anadolu; the list itself fell back to
                    # "Other", which is the true row (2026-12-04).
                    and not (
                        re.search(r"(?i)\b(?:school|university|college|institution|hochschule|universit\w*)\b", str(field.label or ""))
                        and re.fullmatch(r"(?i)\s*(?:no school\s*/\s*other|other|others|not listed|andere|sonstige|autre)\b.{0,25}", left_on)
                    )
                ):
                    raise ManualCheckpoint(
                        f"Liste yazımı başarısız oldu ve başka bir satırda kaldı: {field.label[:80]} = {left_on[:80]} "
                        f"(istenen: {str(answer)[:80]})",
                        code="choice_left_on_wrong_row", recoverable=False,
                    )
                # Dayforce opens its SMS consent window seconds after the form:
                # every write behind it failed for a minute (Viant).
                try:
                    from ..ats.flow.action import _decline_sms_consent

                    _decline_sms_consent(engine.page)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "answer_writing.sms_consent")
                # A BOX THAT TAKES ONLY DIGITS REFUSED THE HONEST "PREFER NOT TO
                # DISCLOSE": no 0 is typed in its place (Workday, 2026-12-27).
                if error_text and str(answer) == "Prefer not to disclose" and asks_current_pay(str(field.label or "")):
                    raise ManualCheckpoint(
                        f"Son maaş rakam istiyor ve kayıtta yok: {str(field.label or '')[:80]}",
                        code="sensitive_fact_manual", recoverable=False,
                    )
                if error_text and not answer_rejected:
                    print(
                        f"      [FORM-AGENT-REPAIR] {field.label[:80]}: yazım tutmadı, "
                        "cevap reddedilmedi; model yeniden sorulmadı"
                    )
                if error_text and answer_rejected:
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
                        # Employer records: copied from the history or left to
                        # a human, never "repaired" by a model (it ticked
                        # Booking Holdings on OpenTable's sister-brand list).
                        "FORMER_EMPLOYEE", "FORMER_EMPLOYEE_DETAIL",
                        "CURRENT_TARGET_EMPLOYEE",
                    }
                    allow_ai_repair = (
                        not bool(engine._semantic_profile_kind(repair_field))
                        and repair_intent not in authoritative_intents
                        and not repair_intent.startswith("WORK_HISTORY_")
                    )
                    planner_skipped = False
                    if allow_ai_repair and engine.ai_field_action_resolver is not None:
                        try:
                            observation = engine._agent_form_observation(fields_now, repair_field)
                            plan = engine.ai_field_action_resolver(repair_field, observation)
                        except Exception as planner_exc:  # noqa: BLE001
                            print(f"      [FORM-AGENT-REPAIR] planner failed: {type(planner_exc).__name__}: {planner_exc}")
                            plan = None
                        planner_skipped = str((plan or {}).get("action") or "") == "skip_optional"
                        corrected = engine._agent_plan_answer(plan, repair_field)
                        # "I have not used Okta in production" fitted no row, and the second try
                        # chose "I've managed Okta day to day" (OpenSesame, 2026-12-28).
                        if corrected and re.match(r"(?i)\s*I (?:have not|haven['\u2019]t|have never) (?:used|worked|administered|managed)\b", str(answer)):
                            corrected = next((row for row in map(str, repair_field.options or []) if re.search(
                                r"(?i)\b(?:no|not any|never)\b.{0,20}\b(?:experience|used|worked)\b|\bhave not used\b", row)), corrected)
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

                    # A planner that decided to leave the question blank has
                    # answered it; asking the older resolver again is how a
                    # blank optional became a made-up employer.
                    if (
                        not validation_retry and not planner_skipped
                        and allow_ai_repair and engine.ai_field_resolver is not None
                    ):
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
            except ManualCheckpoint:
                raise
            except Exception as retry_exc:  # noqa: BLE001
                print(f"      [FORM-AGENT-REPAIR] retry failed: {type(retry_exc).__name__}: {retry_exc}")
        if not validation_retry:
            # Negatif kanıt: bu cevap bu form tarafından reddedildi.
            # Toplu cevap da yanlış çıkabilir; kovadan düşür.
            if answer_rejected:
                engine._batch_answers.pop(field.fingerprint, None)
            if answer_rejected and engine.ai_reject_reporter is not None:
                try:
                    engine.ai_reject_reporter(
                        field, str(answer), str(exc.__cause__ or exc)
                    )
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "fill_visible_form")
            try:
                if answer_rejected:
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
            _drop_foreign_number(engine, field)
            return None

    # A LATIN-ONLY BOX SAYS SO ONLY AFTER THE WRITE. Eurobank accepts "A.Ş."
    # into the box, then prints "Only Latin characters and spaces allowed"
    # beside it; the same words, folded, are written once (2026-12-11).
    if field.kind == "text" and re.search(r"[^\x00-\x7f]|&", str(answer)):
        said = _own_message(engine, field)
        if said and engine._LATIN_ONLY_RX.search(said):
            folded = engine._fit_to_latin(replace(field, error=said), str(answer))
            if folded and folded != str(answer):
                try:
                    engine._fill_field_with_recovery(field, folded)
                    answer = folded
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "write_answer.latin")

    return AnswerDecision(field, str(answer), chosen_meta, chosen_from_ai)


_OWN_MESSAGE_JS = r"""
n => {
  const ids = String(n.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
  const said = ids.map(id => document.getElementById(id)?.innerText || '').join(' ').trim();
  if (said) return said;
  let box = n.parentElement;
  for (let i = 0; box && i < 3; i++, box = box.parentElement) {
    if (box.querySelectorAll('input,select,textarea').length > 1) break;
    const err = box.querySelector('.error,.invalid-feedback,[class*="error"],[role="alert"]');
    if (err && err.innerText.trim()) return err.innerText.trim();
  }
  return '';
}
"""


def _drop_foreign_number(engine: FormEngine, field) -> None:
    """An optional phone box left holding their digits under another country is emptied.

    Salute (ADP): the second box is fixed on "+1"; the write was refused three
    times and "+1 530 123 4567" -- nobody's number -- stayed and was sent.
    """
    if field.kind != "tel":
        return
    try:
        shown = str(engine.field_locator(field.key).input_value(timeout=1_000) or "").strip()
        digits = re.sub(r"\D", "", shown)
        if shown.startswith("+") and len(digits) >= 9 and applicant.dial() and not applicant.starts_with_dial(digits):
            engine._clear_text_control(field)
            print(f"      [PHONE] {field.label}: yabancı ülke kodlu numara silindi ({shown[:4]}...)")
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "_drop_foreign_number")


def _own_message(engine: FormEngine, field) -> str:
    """The validation line the site printed for this control alone."""
    try:
        engine.page.wait_for_timeout(250)
        target = engine._scope.locator(f'[data-eaa-field="{field.key}"]').first
        return str(target.evaluate(_OWN_MESSAGE_JS) or "") if target.count() else ""
    except Exception as _obs_exc:  # noqa: BLE001
        obs.swallowed(_obs_exc, "write_answer.own_message")
        return ""
