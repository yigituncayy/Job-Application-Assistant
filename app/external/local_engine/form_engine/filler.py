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
        filled = 0
        ignored_optional: set[str] = set()

        # V63 STRICT SEQUENTIAL MODE.  Do not bulk-fill contacts/profile/free-text
        # before the ordered cursor starts: those prepasses were the reason a
        # lower field could visibly change while a question above it was still
        # unresolved.  Only clear impossible cross-field corruption up front.
        try:
            cleared = self._clear_obvious_semantic_corruption()
            if cleared:
                print(f"      [SEMANTIC-GUARD] cleared={cleared} cross-wired value(s)")
                initial_fields = None
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form")
        try:
            employment_cleared = self._clear_stale_current_employment_values()
            if employment_cleared:
                print(f"      [EMPLOYMENT-GUARD] cleared stale current-employment value(s)={employment_cleared}")
                # Existing operation receipts came from the stale values we just
                # invalidated. Recompute ordered operations from the live DOM.
                self._completed_operations.clear()
                self._deferred_operations.clear()
                initial_fields = None
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form")

        # DOCUMENTS FIRST. A form's first job is its CV and cover letter: the
        # ATS parses the CV into the fields below, and an upload deferred to
        # the end is the one failure that wastes a completed application.
        try:
            documents = int(self.documents_first_pass(initial_fields) or 0)
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "fill_visible_form.documents_first")
            documents = 0
        if documents:
            filled += documents
            # The CV may have prefilled half the page; read it again.
            initial_fields = None

        # Bulk AI answers are intentionally disabled in strict sequential mode.
        # The model used opaque ids and could cross-wire a salary into a honeypot
        # or a surname into Email.  Every unresolved semantic question is now
        # resolved field-by-field at the cursor position and verified before the
        # engine moves lower.
        if not self._batch_done:
            self._batch_done = True
            self._batch_answers = {}
            print("      [ORDERED] strict field-by-field mode; AI batch disabled")
            print("      [FORM-AGENT] global observation + sequential execution; batch answers disabled")

        phone_prepass_done: set[str] = set()
        phone_dial_attempts: dict[str, int] = {}
        successful_answers: dict[str, str] = {}
        repeat_counts: dict[str, int] = {}
        fallback_rescue_passes = 0
        progressive_scroll_passes = 0
        section_expand_passes = 0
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
                # Repeatable profile collections are part of the same form, not
                # a page transition.  Mount the next configured language row
                # only after every currently visible row is valid, then rescan
                # from DOM order 0.  This covers RecruitCRM-style "+" editors
                # without a site-specific adapter or an AI call.
                try:
                    if self._expand_repeatable_language_row(fields):
                        continue
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "fill_visible_form")

                # Some ATSs only mount lower application questions after the
                # user scrolls the same page (lazy/virtualized forms). Preserve
                # strict order: reveal at most one lower viewport, rescan, and
                # only then run fallback rescues/return.
                # Scrolling reveals nothing when the remaining fields sit inside
                # a collapsed accordion, so open those first. Bounded by its own
                # pass counter: each expansion mounts new controls, and the loop
                # must go back through the ordered cursor rather than expanding
                # everything up front.
                if section_expand_passes < 4:
                    expanded = self._expand_collapsed_sections()
                    if int(expanded.get("clicked") or 0):
                        section_expand_passes += 1
                        self.page.wait_for_timeout(320)
                        self._invalidate_dom_generation("collapsed section expanded")
                        continue

                # A route chooser/job description with no controls is not a
                # lazy form. Let the adapter find Apply/Continue first.
                if fields and progressive_scroll_passes < 8:
                    try:
                        reveal = self._progressive_reveal_more_fields()
                    except Exception:
                        reveal = {"moved": False}
                    if bool(reveal.get("moved")):
                        progressive_scroll_passes += 1
                        print(
                            f"      [ORDERED-SCROLL] reveal pass={progressive_scroll_passes} "
                            f"container={reveal.get('container','page')} "
                            f"pos={reveal.get('position','')}"
                        )
                        self.page.wait_for_timeout(120)
                        continue

                # Only after the strict ordered queue is exhausted may the old
                # DOM rescue bridges look for controls the extractor genuinely
                # could not represent.  This preserves V59/V61 compatibility
                # without letting bulk prepasses jump over visible questions.
                if fallback_rescue_passes < 2:
                    fallback_rescue_passes += 1
                    rescued = 0
                    try:
                        rescued += int(self._rescue_core_contact_fields() or 0)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                    try:
                        rescued += int(self._rescue_profile_identity_fields() or 0)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                    try:
                        rescued += int(self._rescue_resume_upload_widgets() or 0)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                    try:
                        rescued += int(self._rescue_application_free_text_fields() or 0)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                    if rescued:
                        print(f"      [ORDERED-FALLBACK] rescued={rescued}; DOM yeniden taranıyor")
                        self.page.wait_for_timeout(80)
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
            chosen: tuple[DetectedField, str] | None = None
            chosen_from_ai = False
            chosen_meta: dict[str, Any] = {"source": "UNKNOWN", "intent": ""}

            # V67 PROFILE-FIRST FIREWALL.  Authoritative identity/contact fields
            # are resolved from the local profile BEFORE any legal policy or LLM
            # sees them.  This preserves strict DOM order while making it
            # structurally impossible for Visa Sponsorship=Yes to leak into
            # First Name / Last Name / Email / Phone / Address / LinkedIn.
            protected_semantic = self._semantic_profile_kind(field)
            if protected_semantic:
                # V68 PROFILE OPTION LOCK. Before writing an authoritative
                # profile fact into a structured widget, observe its REAL
                # options. If Istanbul/Turkey/etc. is not offered, do not let
                # an LLM invent an alternative such as "Global".
                if field.kind in STRUCTURED_KINDS:
                    try:
                        prepared_profile_field = self._agent_prepare_field(field)
                        if prepared_profile_field.options:
                            field = prepared_profile_field
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "fill_visible_form")
                profile_answer = self._deterministic_profile_answer(field)
                if (
                    profile_answer
                    and field.kind in STRUCTURED_KINDS
                    and not field.options
                    and not field.required
                    and protected_semantic in {"city", "state"}
                ):
                    ignored_optional.add(field.fingerprint)
                    self._deferred_operations.add(self._operation_key(field))
                    print(f"      [PROFILE-FIRST] optional opaque location control skipped: {field.label[:100]}")
                    continue
                if profile_answer and self._answer_shape_safe(field, profile_answer):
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
                            self._deferred_operations.add(self._operation_key(field))
                            print(f"      [PROFILE-FIRST] optional option unavailable -> skipped: {field.label[:100]}")
                            continue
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
                    self._deferred_operations.add(self._operation_key(field))
                    print(f"      [PROFILE-FIRST] optional missing -> skipped: {field.label[:100]}")
                    continue

            # V70 repeatable collection policy.  Generic labels such as
            # ``Language`` / ``Proficiency Level`` carry too little information
            # for a field-only model, but their DOM occurrence unambiguously maps
            # to the ordered local language preferences.  Resolve them before
            # policy/LLM so provider rate limits cannot block the form.
            if chosen is None:
                history_answer = self._repeatable_work_history_answer(fields, field)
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
                education_answer = self._repeatable_education_answer(fields, field)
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
                collection_answer = self._repeatable_language_answer(fields, field)
                if collection_answer:
                    chosen = (field, str(collection_answer))
                    chosen_meta = {"source": "COLLECTION_POLICY", "intent": "LANGUAGE_COLLECTION"}
                    print(f"      [COLLECTION] {field.label}: {str(collection_answer)[:100]}")

            # A generic dependent such as "Please Specify" is interpreted only
            # through its nearest live parent. This keeps LinkedIn source detail
            # deterministic even when AI providers are rate-limited.
            if chosen is None:
                source_detail = self._dependent_source_detail_answer(fields, field)
                if source_detail:
                    chosen = (field, str(source_detail))
                    chosen_meta = {"source": "DEPENDENCY_POLICY", "intent": "REFERRAL_SOURCE"}
                    print(f"      [DEPENDENCY] referral source detail: {str(source_detail)[:100]}")

            # Policy planner now owns only true application-policy fields.
            # Country/work-auth/sponsorship remain policy-driven, while profile
            # identity is already locked above.
            policy_plan = self._agent_policy_plan(field) if chosen is None else None
            if policy_plan:
                policy_action_name = str(policy_plan.get("action") or "").casefold()
                if policy_action_name == "manual_required":
                    raise ManualCheckpoint(
                        f"Hassas/kimliksel alan güvenli biçimde otomatik cevaplanamaz: {field.label}",
                        code="sensitive_fact_manual", recoverable=True,
                    )
                if policy_action_name == "skip_optional" and not field.required:
                    ignored_optional.add(field.fingerprint)
                    self._mark_deliberate_blank(field)
                    print(f"      [FORM-AGENT] policy skip optional: {field.label[:100]}")
                    continue
                planned = self._agent_plan_answer(policy_plan, field)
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
                    answer = self._answer_for_field(field, allow_prompt=False)
                except Exception:
                    answer = None
                if answer is not None and str(answer).strip():
                    intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
                    structured_options = list(field.options or []) if field.kind in STRUCTURED_KINDS and field.options else []
                    semantic_ok = semantic_compatible(intent, str(answer), structured_options)
                    shape_ok = self._answer_shape_safe(field, str(answer))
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
            if chosen is None and self.ai_field_action_resolver is not None:
                op = self._operation_key(field)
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
                attempts = self._agent_plan_attempts.get(attempt_key, 0)
                if attempts < 1:
                    self._agent_plan_attempts[attempt_key] = attempts + 1
                    observation = self._agent_form_observation(fields, field)
                    try:
                        plan = self.ai_field_action_resolver(field, observation)
                    except Exception as exc:  # noqa: BLE001
                        print(f"      [FORM-AGENT] planner error: {type(exc).__name__}: {exc}")
                        plan = None
                    answer = self._agent_plan_answer(plan, field)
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
                        self._mark_deliberate_blank(field)
                        continue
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
                            if not self._stance_or_open_question(field):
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
                            self._deferred_operations.add(self._operation_key(field))
                            continue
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
                and self.ai_field_resolver is not None
                and not field_planner_exhausted
                and self._optional_field_worth_ai(field)
            ):
                try:
                    # Re-open/re-read the current dropdown immediately before
                    # the last-resort field model. This closes the V78 gap where
                    # a full-form planner observed 100 options but a later field
                    # resolver received a freshly reconstructed options=[] row.
                    ai_field_in = self._agent_prepare_field(field)
                    if len(str(field.label or "").strip()) < 3:
                        recovered = self._context_question_label(field)
                        if recovered:
                            ai_field_in = replace(ai_field_in, label=recovered)
                            print(f"      [AI-FIELD] label recovered: {recovered}")
                    print(
                        f"      [AI-FIELD] resolving in order: {ai_field_in.label} "
                        f"type={ai_field_in.kind} options={len(ai_field_in.options)}"
                    )
                    ai_answer = self.ai_field_resolver(ai_field_in)
                except Exception as exc:  # noqa: BLE001
                    print(f"      [AI-FIELD] resolver error: {type(exc).__name__}: {exc}")
                    ai_answer = None
                if ai_answer is not None and str(ai_answer).strip():
                    intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
                    opts = list(field.options or []) if field.kind in STRUCTURED_KINDS and field.options else []
                    semantic_ok = semantic_compatible(intent, str(ai_answer), opts)
                    shape_ok = self._answer_shape_safe(field, str(ai_answer))
                    if semantic_ok and shape_ok:
                        chosen = (field, str(ai_answer))
                        chosen_from_ai = True
                        chosen_meta = {"source": "AI_FIELD", "intent": intent}
                        if self.ai_answer_meta_provider is not None:
                            try:
                                learned_meta = dict(self.ai_answer_meta_provider() or {})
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
                        if self.ai_reject_reporter is not None:
                            try:
                                self.ai_reject_reporter(field, str(ai_answer), "semantic/shape mismatch")
                            except Exception as _obs_exc:
                                obs.swallowed(_obs_exc, "fill_visible_form")


            if chosen is None:
                protected_semantic = self._semantic_profile_kind(field)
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
                    if self._optional_field_worth_ai(field):
                        unresolved = getattr(
                            self, "_unresolved_question_operations", None
                        )
                        if not isinstance(unresolved, set):
                            unresolved = set()
                            self._unresolved_question_operations = unresolved
                        unresolved.add(self._operation_key(field))
                    ignored_optional.add(field.fingerprint)
                    self._deferred_operations.add(self._operation_key(field))
                    continue
                if self.defer_unknown_required_to_ai:
                    raise ManualCheckpoint(
                        f"AI analizi gereken zorunlu alan: {field.label}",
                        code="semantic_field_unknown",
                        recoverable=True,
                    )
                answer = self._answer_for_field(field, allow_prompt=True)
                if answer is None or not str(answer).strip():
                    raise ManualCheckpoint(
                        f"Zorunlu alan cevaplanamadı: {field.label}",
                        code="required_field_unanswered",
                        recoverable=False,
                    )
                chosen = (field, str(answer))

            field, answer = chosen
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
