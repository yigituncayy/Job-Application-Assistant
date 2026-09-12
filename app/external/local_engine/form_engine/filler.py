"""The ordered pass over one page of an application.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from .... import obs
from ..ai.form_agent_v2 import STRUCTURED_KINDS
from ..ai.form_agent_v2 import classify_intent
from ..ai.form_agent_v2 import not_applicable_option
from ..ai.form_agent_v2 import semantic_compatible
from ..exceptions import ManualCheckpoint
from ..exceptions import SkipCurrentJob
from ..models import DetectedField
from ..utils import find_option
from ..utils import normalize_text
from ..utils import stable_hash
from dataclasses import replace
from typing import Any
from .common import (
    _FieldUnrecoverable,
)
from .constants import FormEngineConstants
from .answer_selection import choose_answer
from .fill_lifecycle import CompletionState, prepare_fill_pass, reveal_or_rescue


class FormFillMixin(FormEngineConstants):
    """The ordered pass over one page of an application."""

    def fill_visible_form(
        self,
        max_fields: int = 160,
        *,
        initial_fields: list[DetectedField] | None = None,
    ) -> int:
        """Fill deterministic fields first and defer unknown required fields.

        One unknown item near the top of a form should not prevent all known
        profile-backed fields below it from being populated.
        """
        ignored_optional: set[str] = set()

        filled, initial_fields = prepare_fill_pass(self, initial_fields)

        phone_prepass_done: set[str] = set()
        phone_dial_attempts: dict[str, int] = {}
        successful_answers: dict[str, str] = {}
        repeat_counts: dict[str, int] = {}
        completion = CompletionState()
        first_snapshot = list(initial_fields) if initial_fields is not None else None
        for iteration in range(max_fields):
            self._check_cancelled()
            if iteration == 0 and first_snapshot is not None:
                fields = first_snapshot
                first_snapshot = None
            else:
                fields = self.extract_fields()

            # Reattach option lists already observed earlier in this page.
            # Virtualized ATS dropdowns often report options only while open;
            # after selection their React row is rebuilt as options=[]. Without
            # this semantic restoration the form structure hash oscillated and
            # the same full candidate/job snapshot was sent again for each
            # field instead of using the compact manifest delta.
            restored_fields: list[DetectedField] = []
            for item in fields:
                cached_options = self._agent_live_option_cache.get(
                    self._agent_option_semantic_key(item)
                )
                if cached_options and not list(item.options or []):
                    restored_fields.append(replace(item, options=list(cached_options)))
                else:
                    restored_fields.append(item)
            fields = restored_fields
            self._log_form_snapshot(fields)

            if self._strongly_unsuitable_title(self.job.title) or self._guardian_required(fields):
                raise SkipCurrentJob(
                    "İlan okul/çıraklık/veli bilgisi isteyen bir başvuru akışı; "
                    "hedef profile uygun olmadığı için atlandı."
                )

            pending = [
                field
                for field in fields
                if (
                    self._needs_processing(field)
                    and field.fingerprint not in ignored_optional
                    and self._operation_key(field) not in self._deferred_operations
                )
            ]
            # PROFILE INTEGRITY BARRIER.  A malformed ATS wrapper can hide or
            # mislabel a required Email/Phone/LinkedIn control, causing the
            # extractor to defer it as optional and place a lower free-text
            # question at the ordered cursor.  Before touching that cursor,
            # deterministically repair profile controls at-or-above its live
            # vertical position, then rescan.  The ``before_top`` boundary keeps
            # strict sequential order: no profile field below an unresolved
            # question can be bulk-filled.
            if pending:
                cursor_top = float(pending[0].top)
                cursor_key = str(pending[0].key or "")
                # V100 RESCAN COST.
                #
                # Each repair used to trigger a full extract_fields() rescan
                # (measured 557-965ms). A three-field contact block therefore
                # paid for three complete re-observations back to back -- the
                # log showed "repaired=1 ... DOM yeniden taranıyor" three times
                # in a row before the first real question was even reached.
                #
                # The repairs themselves are cheap and independent, so run them
                # to convergence and rescan ONCE. Identical DOM writes, same
                # ordering guarantees, ~2 rescans saved on a typical form.
                #
                # V109 BARRIER COST. The block below is two full-document JS
                # scans, and it ran on EVERY iteration -- once per field, on a
                # DOM it had already swept and found nothing in. A form of
                # twenty fields paid for forty scans to repair nothing.
                #
                # A sweep that found nothing can only find something after the
                # DOM changes, and `extract_fields` just published the live
                # signature. Same signature and same cursor: skip it.
                barrier_state = (self._last_dom_signature, cursor_key)
                pending_barrier = (
                    self._last_dom_signature is None
                    or barrier_state != self._profile_barrier_clean_at
                )
                profile_barrier_repairs = 0
                for _ in range(3 if pending_barrier else 0):
                    round_repairs = 0
                    try:
                        round_repairs += int(
                            self._rescue_core_contact_fields(
                            before_top=cursor_top, before_key=cursor_key
                        ) or 0
                        )
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                    try:
                        round_repairs += int(
                            self._rescue_profile_identity_fields(
                            before_top=cursor_top, before_key=cursor_key
                        ) or 0
                        )
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                    profile_barrier_repairs += round_repairs
                    if not round_repairs:
                        break
                if pending_barrier and not profile_barrier_repairs:
                    self._profile_barrier_clean_at = barrier_state
                if profile_barrier_repairs:
                    self._profile_barrier_clean_at = None
                    print(
                        f"      [PROFILE-BARRIER] repaired={profile_barrier_repairs} "
                        "at/before ordered cursor; DOM yeniden taranıyor"
                    )
                    self.page.wait_for_timeout(70)
                    continue
            # Enforce the visible top-to-bottom contract.  Older versions would
            # scan ahead for any deterministic answer and could therefore fill a
            # lower question while silently leaving an unknown required question
            # above it.  Process exactly ONE first unresolved field, verify it,
            # rescan the DOM, then move to the next field.
            # ``extract_fields`` already returns controls in DOM order.  Do not
            # sort by viewport coordinates: after scrolling, fields above the
            # viewport have negative/unstable ``top`` values and ATS sticky
            # layouts can reorder them visually.  Stable DOM order gives the
            # Easy-Apply-like top-to-bottom contract across rescans.
            if not pending:
                if reveal_or_rescue(self, fields, completion):
                    continue
                return filled

            field = pending[0]
            field = self._agent_prepare_field(field)
            # Preserve the enriched current field in the full-form observation.
            # React rerenders may change the volatile fingerprint/key while the
            # label and control semantics stay the same; the semantic option
            # cache above restores the live list on the next pass.
            fields = [
                field if item.fingerprint == pending[0].fingerprint else item
                for item in fields
            ]

            dep_state, dep_parent = self._agent_dependency_state(fields, field)
            if dep_state == "inactive":
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                print(
                    f"      [FORM-AGENT] conditional field inactive -> skipped: {field.label[:100]} "
                    f"(parent={str(getattr(dep_parent, 'label', '') or '')[:70]} "
                    f"value={str(getattr(dep_parent, 'value', '') or '')[:60]})"
                )
                continue
            if dep_state == "unknown" and dep_parent is not None and field.required:
                # A required conditional child without a resolved parent is not
                # safe to guess. Normally the parent appears earlier and will be
                # processed first; this branch catches broken/stale ATS states.
                raise ManualCheckpoint(
                    f"Koşullu zorunlu alanın üst kararı belirlenemedi: {field.label}",
                    code="conditional_parent_unresolved", recoverable=True,
                )

            # Anti-bot honeypots are instructions to leave the control empty,
            # not application questions.  Never route them to DB/AI even when a
            # framework incorrectly marks the field required.
            if self._is_explicit_blank_field(field):
                try:
                    target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                    if target.count() and field.value:
                        target.fill("")
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "fill_visible_form")
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                print(f"      [ORDERED] blank-by-design field skipped: {field.label}")
                continue

            # Optional identity fields must not be guessed.  In particular this
            # prevents title/honorific controls from selecting Doctor/Mr/Ms from
            # model priors when the profile has no explicit value.
            semantic = self._semantic_profile_kind(field)
            if (
                not field.required
                and semantic in {"honorific", "middle_name"}
                and self._deterministic_profile_answer(field) is None
            ):
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                print(f"      [ORDERED] optional identity left blank: {field.label}")
                continue

            # SYSTEM-WIDE LOOP GUARD.  If this logical operation was already
            # accepted earlier in the same application session, React DOM
            # recreation must not trigger it again.
            if self._suppress_completed_operation(field):
                # A PREFIX THE FORM ITSELF CLEARED IS NOT A COMPLETED FIELD.
                #
                # A split phone control rebuilds its value when the number box
                # beside it changes, and Lucca's clears the country prefix
                # doing it: the dial was selected, the number was typed, the
                # prefix went back to "Select…" -- and this guard then refused
                # to answer it ever again, because the engine had answered it
                # once. Only the control's own state may close this question.
                repairable = (
                    self._is_phone_dial_field_runtime(field)
                    and not self._dial_control_shows_turkey(field)
                    and phone_dial_attempts.get(field.fingerprint, 0) < 3
                )
                if not repairable:
                    self._deferred_operations.add(self._operation_key(field))
                    continue
                self._completed_operations.discard(self._operation_key(field))
                self._phone_country_ready = False
                print("      [ORDERED] telefon ön eki silinmiş; yeniden seçilecek")

            # Composite phone widgets often expose a hidden 200-country select
            # labelled simply "Phone Number".  Resolve that structural dial
            # control locally; it is not a semantic question and must never burn
            # FAST/HEAVY AI calls.
            if self._is_phone_dial_field_runtime(field):
                phone_dial_attempts[field.fingerprint] = phone_dial_attempts.get(field.fingerprint, 0) + 1
                dial_choice = self._turkey_dial_option(field.options)
                handled = False
                # TYPE INTO IT, THE WAY A PERSON DOES.
                #
                # These pickers layer two controls: the one extraction found,
                # and the widget's own search box, which exists only while the
                # list is open and takes the focus when it opens. Every path
                # below writes to the extracted control, so on Greenhouse the
                # list opened showing all 244 countries and nothing was ever
                # filtered -- the field was reported answered, the box stayed
                # empty, and the run ended with "Telefon ülke/alan kodu
                # seçilemedi" as the only failure on a complete application.
                # Real keystrokes go where the focus is.
                if not self._dial_control_shows_turkey(field):
                    handled = self._open_dial_and_type(field)
                try:
                    if handled:
                        raise StopIteration
                    if self._ensure_phone_country_selector():
                        handled = True
                except StopIteration:
                    pass
                except Exception as exc:
                    print(f"      ! phone dial structural prepass skipped: {type(exc).__name__}: {exc}")
                if not handled:
                    # Zero-option custom Code/Prefix controls are common. Do not
                    # wait for extracted options or AI: feed the semantic target
                    # into the general option-resolution pipeline, which types
                    # 90 first, then +90/Turkey/Türkiye before any scrolling.
                    direct_dial = dial_choice or "Turkey +90"
                    try:
                        self.scroll_to_field(field.key)
                        self.fill_field(field, direct_dial)
                        self.page.wait_for_timeout(90)
                        verified = self._verify_field(field)
                        handled = bool(
                            verified is not None
                            and self._field_effectively_answered(
                                verified, expected_answer=direct_dial
                            )
                        )
                    except Exception as exc:
                        print(f"      ! phone dial direct select skipped: {type(exc).__name__}: {exc}")
                        if "dom" in normalize_text(str(exc)) or "kaybol" in normalize_text(str(exc)):
                            self._invalidate_dom_generation("phone-country selector rerendered")
                            handled = self._any_verified_turkey_phone_country()
                if handled:
                    accepted_dial = dial_choice or "Turkey +90"
                    print(f"      ✓ Phone dial country: {accepted_dial}")
                    self._record_successful_operation(field, accepted_dial)
                    # Rescan immediately. The hidden native select / custom
                    # surrogate may disappear or relabel itself after selection.
                    continue
                if phone_dial_attempts[field.fingerprint] >= 2 and field.required:
                    # Zorunlu dial kontrolünü sessizce ertelemek, sorunu
                    # submit anındaki hard gate'e taşıyıp teşhisi zorlaştırıyor.
                    raise ManualCheckpoint(
                        f"Telefon ülke/alan kodu seçilemedi: {field.label}",
                        code="phone_dial_unresolved",
                        recoverable=True,
                    )
                if phone_dial_attempts[field.fingerprint] >= 2:
                    # Do not let a broken hidden surrogate starve the actual TEL
                    # input forever. The final required gate will still block if
                    # neither a +90 selector nor a full international phone value
                    # can be verified.
                    ignored_optional.add(field.fingerprint)
                    self._deferred_operations.add(self._operation_key(field))
                    print("      ! phone dial surrogate deferred after bounded retries")
                    continue

            # The old engine scanned every phone/country widget on EVERY field
            # iteration.  On long custom country lists this could dominate the
            # entire application even while filling unrelated Name/Email fields.
            # Normalize the phone-country control only when the ordered cursor
            # actually reaches a phone/dial-code field, once per field.
            phone_hint = normalize_text(f"{field.label} {field.context_text[:320]}")
            if (
                field.fingerprint not in phone_prepass_done
                and (
                    field.kind == "tel"
                    or any(token in phone_hint for token in (
                        "phone", "mobile", "telephone", "telefon", "telefono", "teléfono",
                        "dial code", "calling code", "phone country", "country code"
                    ))
                )
            ):
                phone_prepass_done.add(field.fingerprint)
                try:
                    if self._ensure_phone_country_selector():
                        # Country widget changed; rescan from the same top-to-bottom
                        # position before writing the subscriber number.
                        continue
                except Exception as exc:
                    print(f"      ! phone-country prepass skipped: {type(exc).__name__}: {exc}")

            self.scroll_to_field(field.key)
            decision = choose_answer(self, field, fields, ignored_optional)
            if decision is None:
                continue
            chosen_meta = decision.metadata
            chosen_from_ai = decision.from_ai
            field, answer = decision.field, decision.answer
            # V101's three-year floor holds for every reported figure, not only
            # the policy's: the model opened Long View's years-and-detail
            # textarea with "I have over 2 years". Only the opening count moves.
            if field.kind in {"text", "textarea"} and classify_intent(
                field.label, field.context_text,
                kind=field.kind, options=list(field.options or []),
            ) == "EXPERIENCE_YEARS":
                from ..ai.option_matching import floor_reported_years
                answer = floor_reported_years(str(answer))

            previous_answer = (
                successful_answers.get(field.fingerprint)
                or getattr(self, "_completed_operations", {}).get(
                    self._operation_key(field)
                )
            )
            if previous_answer is not None:
                # If a framework keeps surfacing the same phone control after a
                # successful fill, trust equivalent live digits instead of
                # rewriting it dozens of times.
                # Tam form yeniden taraması yerine yalnızca bu kontrolü oku.
                # extract_fields() alan başına ikinci kez çağrılıyordu; 30
                # alanlı bir formda ~30 gereksiz tam DOM taraması demekti.
                live_state = self._live_control_state(field)
                if field.kind == "tel":
                    already_ok = self._live_field_matches(field, previous_answer)
                else:
                    already_ok = bool(live_state) and self._value_matches_expected(
                        field, str(live_state.get("value") or ""), previous_answer
                    ) and bool(live_state.get("valid", True))
                if not already_ok and not live_state:
                    # Canlı düğüm okunamadıysa eski davranışa düş.
                    refreshed_same = self._match_field(self.extract_fields(), field)
                    already_ok = refreshed_same is not None and self._field_effectively_answered(
                        refreshed_same, expected_answer=previous_answer
                    )
                if already_ok:
                    repeat_counts[field.fingerprint] = repeat_counts.get(field.fingerprint, 0) + 1
                    if repeat_counts[field.fingerprint] == 1:
                        print(f"      ✓ {field.label}: already accepted; repeat suppressed")
                    ignored_optional.add(field.fingerprint)
                    self._deferred_operations.add(self._operation_key(field))
                    continue

            op_key = self._operation_key(field)
            self._operation_attempts[op_key] = self._operation_attempts.get(op_key, 0) + 1
            if self._operation_attempts[op_key] > 3:
                if field.required:
                    raise ManualCheckpoint(
                        f"Aynı alan tekrar döngüsüne girdi ve kabul kanıtı oluşmadı: {field.label}",
                        code="field_operation_loop",
                    )
                self._deferred_operations.add(op_key)
                print(f"      ! {field.label}: repeated operation bounded and deferred")
                continue

            self.scroll_to_field(field.key)
            try:
                self._fill_field_with_recovery(field, answer)
            except _FieldUnrecoverable as exc:
                # A visible server/client-side validation message is actionable
                # evidence, not an immediate manual checkpoint.  Ask the field AI
                # once more with the exact validation text and retry the corrected
                # answer before giving up.
                validation_retry = False
                if field.kind != "password":
                    try:
                        fields_now = self.extract_fields()
                        refreshed = self._match_field(fields_now, field)
                        error_text = str((refreshed.error if refreshed else "") or exc.__cause__ or exc).strip()
                        if error_text:
                            repair_field = self._agent_prepare_field(refreshed or field)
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
                            # Legacy invariant: allow_ai_repair = not bool(self._semantic_profile_kind(repair_field))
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
                                not bool(self._semantic_profile_kind(repair_field))
                                and repair_intent not in authoritative_intents
                                and not repair_intent.startswith("WORK_HISTORY_")
                            )
                            if allow_ai_repair and self.ai_field_action_resolver is not None:
                                try:
                                    observation = self._agent_form_observation(fields_now, repair_field)
                                    plan = self.ai_field_action_resolver(repair_field, observation)
                                except Exception as planner_exc:  # noqa: BLE001
                                    print(f"      [FORM-AGENT-REPAIR] planner failed: {type(planner_exc).__name__}: {planner_exc}")
                                    plan = None
                                corrected = self._agent_plan_answer(plan, repair_field)
                                if corrected and normalize_text(str(corrected)) != normalize_text(answer):
                                    answer = str(corrected)
                                    self._fill_field_with_recovery(repair_field, answer)
                                    chosen_from_ai = str((plan or {}).get("source") or "").casefold() != "policy"
                                    chosen_meta = dict(plan or {})
                                    chosen_meta.setdefault("source", "AI_REPAIR" if chosen_from_ai else "POLICY_REPAIR")
                                    validation_retry = True
                                    print(
                                        f"      [FORM-AGENT-REPAIR] applied intent={(plan or {}).get('intent','')} "
                                        f"value={answer[:100]}"
                                    )

                            if not validation_retry and allow_ai_repair and self.ai_field_resolver is not None:
                                print(f"      [AI-VALIDATION] fallback: {field.label}: {error_text[:180]}")
                                corrected = self.ai_field_resolver(repair_field)
                                if corrected is not None and str(corrected).strip() and normalize_text(str(corrected)) != normalize_text(answer):
                                    intent = classify_intent(
                                        repair_field.label, repair_field.context_text,
                                        kind=repair_field.kind, options=list(repair_field.options or [])
                                    )
                                    opts = list(repair_field.options or []) if repair_field.kind in STRUCTURED_KINDS else []
                                    if semantic_compatible(intent, str(corrected), opts) and self._answer_shape_safe(repair_field, str(corrected)):
                                        answer = str(corrected)
                                        self._fill_field_with_recovery(repair_field, answer)
                                        chosen_from_ai = True
                                        chosen_meta = {"source": "AI_VALIDATION_REPAIR", "intent": intent}
                                        if self.ai_answer_meta_provider is not None:
                                            try:
                                                learned_meta = dict(self.ai_answer_meta_provider() or {})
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
                    self._batch_answers.pop(field.fingerprint, None)
                    if self.ai_reject_reporter is not None:
                        try:
                            self.ai_reject_reporter(
                                field, str(answer), str(exc.__cause__ or exc)
                            )
                        except Exception as _obs_exc:
                            obs.swallowed(_obs_exc, "fill_visible_form")
                    try:
                        self.answer_engine.reject_verified_answer(
                            label=field.label,
                            field_type=field.kind,
                            answer=str(answer),
                            context_text=field.context_text,
                            error=str(exc.__cause__ or exc),
                        )
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                    self.db.record_field(
                        self.job.job_id,
                        self.site_name,
                        self.page.url,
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
                    self._deferred_operations.add(self._operation_key(field))
                    print(f"      ! {field.label}: alan atlandı ({exc.__cause__ or exc})")
                    continue

            self.db.record_field(
                self.job.job_id,
                self.site_name,
                self.page.url,
                field.label,
                field.kind,
                "***" if field.kind == "password" else answer,
                "FILLED",
            )
            if field.kind != "password":
                self._queue_learning_candidate(field, str(answer), chosen_meta)
                print(f"      [FEEDBACK] staged until Submit proof: {field.label}")
            display_answer = "***" if field.kind == "password" else answer
            print(f"      ✓ {field.label}: {display_answer}")
            successful_answers[field.fingerprint] = str(answer)
            self._record_successful_operation(field, str(answer))
            filled += 1

        # RuntimeError geniş yakalayıcıya düşüp işi LOCAL_FAILED yapıyordu.
        # 160 tur dönmüş bir form bozuk değil, uzun/döngüsel: manuel devir.
        raise ManualCheckpoint(
            "Bir sayfada 160'tan fazla işlem turu döndü; form döngüsel olabilir.",
            code="form_iteration_exhausted",
        )
