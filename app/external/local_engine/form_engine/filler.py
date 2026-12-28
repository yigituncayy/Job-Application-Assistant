"""The ordered pass over one page of an application.

Owns observation, cursor order and repeat limits. Answer selection, writes with
validation recovery, and evidence recording live in separate helper modules.
"""

from __future__ import annotations

from app import applicant

import time

from .... import obs
from ..ai.form_agent_v2 import classify_intent
from ..exceptions import ManualCheckpoint
from ..exceptions import SkipCurrentJob
from ..models import DetectedField
from .common import _FieldUnrecoverable
from ..utils import normalize_text
from dataclasses import replace
import re
from .constants import FormEngineConstants
from .answer_selection import AnswerDecision, choose_answer
from .answer_writing import write_answer
from .answer_recording import record_answer
from .fill_lifecycle import CompletionState, prepare_fill_pass, reveal_or_rescue
from .field_timing import make_clock


class FormFillMixin(FormEngineConstants):
    @staticmethod
    def _country_before_its_region(pending: list[DetectedField]) -> list[DetectedField]:
        """Answer an address block's Country before its Province/State.

        BambooHR (itps, Canada advert) draws Province above Country, with the
        Canadian provinces because Country defaults to Canada. In DOM order
        "Istanbul" was searched among Alberta..Yukon, never committed, and the
        run stopped for a human; set to Turkey first, the Province control
        simply goes away. The region list depends on the country, so the
        country comes first.
        """
        if len(pending) < 2:
            return pending
        # Uploads stay first; they also have no place when hidden.
        lead = next((i for i, f in enumerate(pending) if f.kind != "file"), 0)
        if lead:
            return [*pending[:lead], *FormFillMixin._country_before_its_region(pending[lead:])]
        first = pending[0]
        if not re.search(r"(?i)\b(province|state|region|county|prefecture)\b", str(first.label or "")):
            return pending
        for index, other in enumerate(pending[1:], 1):
            label = str(other.label or "")
            if (
                re.search(r"(?i)\bcountry\b", label)
                and not re.search(r"(?i)(citizen|nationality|phone|dial|code|birth)", label)
                # A region list still hidden has no place on the page (0) and
                # came first; it opens once the country is chosen (STERIS).
                and (not float(first.top or 0) or abs(float(other.top or 0) - float(first.top or 0)) < 600)
            ):
                return [other, *pending[:index], *pending[index + 1:]]
        return pending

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
        # A saved draft can hold one phone box right and its twin refused; the
        # pair is one operation, so the loop would never return to the twin.
        if any(f.error and f.kind in {"tel", "text"} and f.value and self._operation_key(f) == "phone:number"
               for f in initial_fields or []):
            number = str(dict((getattr(self, "profile_data", None) or {}).get("personal") or {}).get("phone") or "")
            if number:
                self._reshape_sibling_phones("", number)

        phone_prepass_done: set[str] = set()
        phone_dial_attempts: dict[str, int] = {}
        successful_answers: dict[str, str] = {}
        repeat_counts: dict[str, int] = {}
        completion = CompletionState()
        first_snapshot = list(initial_fields) if initial_fields is not None else None
        clock = make_clock()
        try:
            return self._fill_visible_loop(
                max_fields, clock, filled, first_snapshot, ignored_optional,
                phone_prepass_done, phone_dial_attempts, successful_answers,
                repeat_counts, completion,
            )
        finally:
            self._close_discovered_list()
            clock.finish()

    def _guard_owes(self, field: DetectedField) -> bool:
        """The answer guard took this answer back and nobody has written it since.

        A list holding the WRONG row reads as answered, so it was never picked
        up again: Lincoln was sent with another university (2026-12-25).
        """
        key = self._operation_key(field)
        kind, _answer = self._guard_dropped_answers.get(key, ("", ""))
        return bool(kind) and kind == str(field.kind or "").casefold() and key not in self._completed_operations

    def _charge_field_turn(self) -> None:
        """Add the turn that just ended to the field it handled."""
        current = getattr(self, "_budget_turn", None)
        self._budget_turn = None
        if current is not None:
            spent = self.__dict__.setdefault("_field_seconds", {})
            spent[current[0]] = spent.get(current[0], 0.0) + self._field_clock() - current[1]

    #: One field may not hold the form longer than this, in any mode. A SAP
    #: ComboBox write ran 187 s inside ONE turn and the run looked frozen.
    DEFAULT_FIELD_TIME_BUDGET = 90.0

    @staticmethod
    def _field_clock() -> float:
        """Monotonic time without the minutes the internet was gone."""
        from ...unattended import offline_seconds

        return time.monotonic() - offline_seconds()

    def _field_budget_seconds(self) -> float:
        return float(getattr(self, "field_time_budget_seconds", 0) or 0) or self.DEFAULT_FIELD_TIME_BUDGET

    def _check_field_clock(self) -> None:
        """Inside a turn: a write past the field's budget stops trying."""
        turn = getattr(self, "_budget_turn", None)
        if turn is None:
            return
        spent = self.__dict__.get("_field_seconds", {}).get(turn[0], 0.0) + self._field_clock() - turn[1]
        if spent > self._field_budget_seconds():
            raise _FieldUnrecoverable(f"alan süresi aşıldı ({spent:.0f} sn)")

    def _field_over_budget(self, field: DetectedField) -> bool:
        budget = self._field_budget_seconds()
        key = self._operation_key(field)
        spent = self.__dict__.setdefault("_field_seconds", {}).get(key, 0.0)
        if spent > budget:
            print(f"      [FIELD-BUDGET] {field.label[:80]}: {spent:.0f} sn harcandı; alan bırakıldı")
            obs.event("field.time_budget_exceeded", level="WARNING", label=str(field.label)[:120],
                      required=bool(field.required), seconds=int(spent))
            return True
        self._budget_turn = (key, self._field_clock())
        return False

    _PAY_PERIOD_WORDS = (
        ("hourly", re.compile(r"\b(?:hour\w*|stunde\w*|heure|hora\w*|godzin\w*|uur)\b")),
        ("monthly", re.compile(r"\b(?:month\w*|monat\w*|mois|mes|mensual\w*|mensile|miesi\w*|maand\w*|havi)\b")),
        ("annual", re.compile(r"\b(?:annual\w*|year\w*|yearly|jahr\w*|annuel\w*|anual|anno|rok|jaar\w*)\b")),
        ("daily", re.compile(r"\b(?:day|daily|tag\w*|jour\w*)\b")),
    )

    def _note_pay_periods_offered(self, fields) -> None:
        """Record the periods a pay-period picker on this page offers.

        A bare salary box beside "Is this hourly or annually?" (TAKKT, KUKA)
        is answered in whatever period the picker can say; the salary policy
        reads this from the job (``pay_periods_offered``).
        """
        if getattr(self.job, "pay_periods_offered", ""):
            return
        found: set[str] = set()
        for field in fields:
            options = [normalize_text(str(o)) for o in (field.options or []) if str(o).strip()]
            options = [o for o in options if not re.match(r"^(?:select|choose|please|bitte|--)", o)]
            if 2 <= len(options) <= 6:
                hits = [name for o in options for name, rx in self._PAY_PERIOD_WORDS if rx.search(o)]
                if len(hits) == len(options):
                    found.update(hits)
                    continue
            label = normalize_text(str(field.label or ""))
            if label and len(label) <= 80 and re.search(r"\b(?:or|oder|ou|o|lub|of)\b", label):
                named = {name for name, rx in self._PAY_PERIOD_WORDS if rx.search(label)}
                if len(named) >= 2:
                    found.update(named)
        if found:
            try:
                self.job.pay_periods_offered = ",".join(sorted(found))
            except Exception:  # noqa: BLE001 - a foreign job object
                pass

    #: Facts that are typed as they stand. A city or a country may need a row
    #: picked from a list, so they stay with the ordinary path.
    _PLAIN_FACTS = frozenset({"first_name", "last_name", "full_name", "email", "linkedin_url", "postal_code", "street_address"})

    def _other_job_preference(self, field: DetectedField) -> bool:
        """Is this box one of an optional "2nd / 3rd preference" for another job?"""
        try:
            return bool(self.field_locator(field.key).evaluate(r"""el => {
              for (let n = el.parentElement, d = 0; n && d < 9; d += 1, n = n.parentElement) {
                const said = (n.innerText || '').replace(/\s+/g, ' ').trim();
                if (said.length > 900) return false;  // an open list counts too
                if (/^(?:your )?(?:2nd|3rd|second|third) (?:preference|choice)\b/i.test(said)) return true;
              }
              return false;
            }"""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_other_job_preference")
            return False

    def _is_plain_fact(self, field: DetectedField) -> bool:
        semantic = self._semantic_profile_kind(field)
        if semantic not in self._PLAIN_FACTS or field.options or str(field.value or "").strip():
            return False
        if semantic == "street_address" and not self._suggestions_known_silent(field):
            return False
        return field.kind in {"text", "email", "url"} or (
            field.kind == "combobox" and semantic in {"postal_code", "street_address"})

    def _type_plain_facts(self, pending, fields, ignored_optional, successful_answers) -> int:
        """Type the run of profile facts at the cursor in one go.

        A name was followed by a full page read, a sweep and a settle of its
        own, 2-5 s a box (user, 2026-12-25). The answer still comes from
        ``choose_answer``; the boxes are read back once, together, and one
        that does not hold its value is left to the ordinary path.
        """
        run = []
        for field in pending:
            if not field.required and self._semantic_profile_kind(field) == "middle_name":
                continue
            if self._operation_attempts.get(self._operation_key(field), 0) or not self._is_plain_fact(field) \
                    or self._operation_key(field) in self._completed_operations:
                break
            run.append(field)
        typed = []
        for field in run:
            self._check_cancelled()
            # One try here; whatever comes of it, the next turn is the ordinary one.
            self._operation_attempts[self._operation_key(field)] = 1
            decision = choose_answer(self, field, fields, ignored_optional)
            if decision is None or decision.from_ai or not str(decision.answer or "").strip():
                break
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            try:
                if not self._write_target_identity_ok(target, field):
                    break
                answer = self._fit_to_max_length(field, str(decision.answer))
                target.fill(answer, timeout=2_000)
            except Exception as exc:  # noqa: BLE001 - the ordinary path writes it
                obs.swallowed(exc, "type_plain_facts")
                break
            typed.append((replace(decision, answer=answer), target))
        if not typed:
            return 0
        try:
            typed[-1][1].evaluate("node => node.blur()")
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "type_plain_facts.blur")
        self.page.wait_for_timeout(80)
        held = 0
        for decision, target in typed:
            try:
                shown = str(target.input_value(timeout=1_000) or "")
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "type_plain_facts.read")
                continue
            if shown.strip() != str(decision.answer).strip():
                continue
            record_answer(self, decision)
            successful_answers[decision.field.fingerprint] = str(decision.answer)
            self._record_successful_operation(decision.field, str(decision.answer), defer_guard=True)
            held += 1
        return held

    def _fill_visible_loop(
        self, max_fields, clock, filled, first_snapshot, ignored_optional,
        phone_prepass_done, phone_dial_attempts, successful_answers,
        repeat_counts, completion,
    ) -> int:
        for iteration in range(max_fields):
            clock.next_turn()
            self._charge_field_turn()
            self._check_cancelled()
            if first_snapshot is not None:
                fields = first_snapshot
                first_snapshot = None
            else:
                fields = self.extract_fields()

            # Reuse this fresh observation for collateral-damage verification.
            # A second full extraction after every successful write doubled
            # scans on the ordinary path. Rescan only when repair changes it.
            guard_key = getattr(self, "_pending_answer_guard_key", "")
            if guard_key:
                self._pending_answer_guard_key = ""
                try:
                    if self._reassert_damaged_answers(guard_key, fields=fields):
                        fields = self.extract_fields()
                except Exception as exc:
                    obs.swallowed(exc, "reassert_damaged_answers")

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
            self._note_pay_periods_offered(fields)

            if self._strongly_unsuitable_title(self.job.title) or self._guardian_required(fields):
                raise SkipCurrentJob(
                    "İlan okul/çıraklık/veli bilgisi isteyen bir başvuru akışı; "
                    "hedef profile uygun olmadığı için atlandı."
                )

            pending = [
                field
                for field in fields
                if (
                    (self._needs_processing(field) or self._guard_owes(field))
                    and field.fingerprint not in ignored_optional
                    and self._operation_key(field) not in self._deferred_operations
                )
            ]
            pending = self._country_before_its_region(pending)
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
                # A postback can rebuild the phone widget at its default
                # country after the dial was set (elevato: the notice-period
                # select re-ran intl-tel-input, +48 under the number). One
                # last look before the form is handed on.
                if not completion.dial_rechecked and any(
                    f.kind == "tel" or self._is_phone_dial_field_runtime(f) for f in fields
                ):
                    completion.dial_rechecked = True
                    # A DIAL THAT SHOWS +90 IS NOT RE-PICKED. Vodafone
                    # (Eightfold) clears the number whenever its country is
                    # chosen again; this last look re-chose Türkiye under a
                    # finished phone and the required number was empty at Next.
                    dials = [f for f in fields if f.kind in {"select", "combobox"}
                             and self._is_phone_dial_field_runtime(f)]
                    try:
                        dial_ok = bool(dials) and all(self._dial_control_shows_home(d) for d in dials)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "fill_visible_form.dial_shows")
                        dial_ok = False
                    if not dial_ok:
                        self._phone_country_ready = False
                        try:
                            if self._ensure_phone_country_selector():
                                print(f"      [PHONE-DIAL] widget sıfırlanmıştı; {applicant.dial_code()} yeniden seçildi")
                                # PICKING THE COUNTRY CAN REWRITE THE NUMBER.
                                # Yourfirm put "+905301234566" in its digits-only
                                # box when +90 was chosen; the site refused it
                                # (wilhelm.tel, 2026-11-12). Beside a dial picker
                                # the box holds the subscriber digits only.
                                for tel in [f for f in fields if f.kind == "tel"]:
                                    try:
                                        box = self._scope.locator(f'[data-eaa-field="{tel.key}"]').first
                                        shown = str(box.input_value() or "")
                                        digits = re.sub(r"\D", "", shown)
                                        if shown.strip().startswith("+") and applicant.is_international(digits):
                                            box.fill(digits[len(applicant.dial()):])
                                            print(f"      [PHONE-DIAL] {tel.label[:40]}: {applicant.dial_code()} kutudan çıkarıldı (ülke kodu ayrı)")
                                    except Exception as _obs_exc:  # noqa: BLE001
                                        obs.swallowed(_obs_exc, "fill_visible_form.dial_number_strip")
                            # Re-read either way: choosing a country can clear
                            # the number beside it, and the rescan writes it.
                            continue
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "fill_visible_form.dial_recheck")
                # WHAT THE PERSON SEES MATCHES WHAT WAS WRITTEN. Whatever path
                # set a hidden <select> (profile date parts, range lists), its
                # painted list is brought level once the page is done.
                try:
                    self._sync_all_painted_selects(fields)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "fill_visible_form.painted_sweep")
                # A wizard's documents step shares the first step's URL, so
                # the once-per-page documents pass never saw it (BWI).
                try:
                    filled += int(self._typed_document_list() or 0)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "fill_visible_form.typed_documents")
                # Upload frames load after the form, and the once-per-page
                # documents pass can run on the same-URL landing (Dunea).
                try:
                    filled += int(self._upload_through_frame_inputs() or 0)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "fill_visible_form.frame_documents")
                return filled

            facts = self._type_plain_facts(pending, fields, ignored_optional, successful_answers)
            if facts:
                filled += facts
                continue

            field = pending[0]
            field = self._agent_prepare_field(field)
            clock.bind(field)
            if self._field_over_budget(field):
                # ONE FIELD, ONE TIME BUDGET (unattended mode). A field that
                # has eaten its budget across turns is left; the rest of the
                # form goes on, and the submit gate still sees it if required.
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                continue
            # Preserve the enriched current field in the full-form observation.
            # React rerenders may change the volatile fingerprint/key while the
            # label and control semantics stay the same; the semantic option
            # cache above restores the live list on the next pass.
            fields = [
                field if item.fingerprint == pending[0].fingerprint else item
                for item in fields
            ]

            dep_state, dep_parent = self._agent_dependency_state(fields, field)
            # A REQUIRED LIST THE SITE STILL SHOWS IS ANSWERED whatever its
            # condition: Camunda keeps "If you are eligible, please select the
            # status..." required under an eligibility No and refuses Submit
            # without it; "I require sponsorship" is a true row (2026-11-14).
            if (
                dep_state == "inactive" and field.required
                and field.kind in {"radio", "select", "combobox", "checkbox_group"} and field.options
            ):
                dep_state = "active"
            # A STARRED FOLLOW-UP WHOSE CONDITION IS OFF STILL WANTS TEXT.
            # Shopware's required "Wenn Ja:" under a permit question answered
            # "Nein" held the final gate empty; the site refuses it empty too.
            # It is answered "not applicable" in the page's language.
            if (
                dep_state == "inactive" and field.required
                and field.kind in {"text", "textarea"} and not str(field.value or "").strip()
            ):
                german = re.search(r"\b(wenn|falls|bitte|welche|ja|nein)\b", f"{field.label} {getattr(dep_parent, 'label', '')}", re.I)
                filler_text = "Entfällt" if german else "N/A"
                try:
                    self.fill_field(field, filler_text)
                    self._completed_operations[self._operation_key(field)] = filler_text
                    print(f"      [FORM-AGENT] koşulu kapalı zorunlu takip sorusu: {field.label[:60]} = {filler_text}")
                    continue
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "fill_visible_form.inactive_required")
            if dep_state == "inactive":
                self._empty_stale_text(field)
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                print(
                    f"      [FORM-AGENT] conditional field inactive -> skipped: {field.label[:100]} "
                    f"(parent={str(getattr(dep_parent, 'label', '') or '')[:70]} "
                    f"value={str(getattr(dep_parent, 'value', '') or '')[:60]})"
                )
                continue
            if dep_state == "unknown" and dep_parent is not None and not field.required:
                # "Falls ja, ..." under a parent left blank: its condition was
                # never met. The parent precedes it in the ordered queue, so a
                # blank parent here was skipped, not pending.
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                print(
                    f"      [FORM-AGENT] conditional field without a parent answer -> skipped: "
                    f"{field.label[:100]}"
                )
                continue
            # A REQUIRED LIST UNDER AN ANSWERED PARENT IS STILL A QUESTION.
            # Camunda's required "If you are eligible, please select the status
            # ..." sits under an eligibility No; its own rows hold the true
            # answer ("I require sponsorship"), and the last legal gate keeps
            # the untrue ones out (2026-11-14).
            if (
                dep_state == "unknown" and dep_parent is not None and field.required
                and field.kind in {"radio", "select", "combobox", "checkbox_group"} and field.options
                and (
                    str(getattr(dep_parent, "value", "") or "").strip()
                    # The observation is older than the parent's write.
                    or self._operation_key(dep_parent) in getattr(self, "_completed_operations", {})
                )
            ):
                dep_state = "active"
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
            # A fax or pager number the applicant does not have is left empty: Dayforce
            # (Buckland) got "No pager" in Pager and refused the character.
            no_device = (
                not field.required
                and re.fullmatch(r"(?i)\s*(fax|fax number|pager|pager number|telefax|faks"
                                 # Name parts the applicant does not have: "Suffix" asked four models (UltiPro, 2026-12-20).
                                 r"|(?:name )?suffix|generational suffix|maiden name|former (?:last )?name|previous (?:last )?name)\s*\*?\s*", str(field.label or ""))
            )
            if no_device or (
                not field.required
                and semantic in {"honorific", "middle_name"}
                and self._deterministic_profile_answer(field) is None
            ):
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                # Left blank means blank: a value someone else put there
                # (the site's CV parser) is not their.
                if semantic == "middle_name" and str(field.value or "").strip():
                    try:
                        self._scope.locator(f'[data-eaa-field="{field.key}"]').first.fill("", timeout=3_000)
                        print(f"      [ORDERED] optional identity cleared: {field.label} ({field.value})")
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "filler.clear_middle_name")
                    continue
                # A decision, not a give-up: the coverage gate must not raise it
                # again (BFL UltiPro "Suffix" select blocked Next twice, 2026-12-21).
                self._mark_deliberate_blank(field)
                print(f"      [ORDERED] optional identity left blank: {field.label}")
                first_snapshot = fields  # nothing was written: the page is as it was read
                continue
            # The second and third address lines hold no profile fact: Oracle's
            # optional Address Line 2 and 3 both received "Kadikoy, 34000"
            # from the model, a copy of what Line 1 and Postal Code already say.
            if (
                not field.required
                and field.kind in {"text", "textarea"}
                and not str(field.value or "").strip()
                and re.search(
                    r"\baddress(?: line)? ?[23]\b|\baddress line (?:two|three)\b|adresszusatz"
                    r"|\badresse ?[23]\b|\bdireccion ?[23]\b",
                    normalize_text(field.label),
                )
            ):
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                print(f"      [ORDERED] optional address line left blank: {field.label}")
                first_snapshot = fields
                continue
            # "2nd preference: Locations / Job Title" offers ANOTHER job. Pinpoint's
            # list takes one row; four cities were tried in it until the loop
            # breaker stopped the job (IDT, 2026-12-26).
            if (
                not field.required and field.kind in {"combobox", "select"}
                and re.fullmatch(r"(?:locations?|job title|position|job|role|department)", normalize_text(field.label).strip(" *:"))
                and self._other_job_preference(field)
            ):
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                print(f"      [ORDERED] başka ilan tercihi boş bırakıldı: {field.label}")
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
                    and not self._dial_control_shows_home(field)
                    and phone_dial_attempts.get(field.fingerprint, 0) < 3
                )
                if not repairable:
                    self._deferred_operations.add(self._operation_key(field))
                    continue
                self._completed_operations.pop(self._operation_key(field), None)
                self._phone_country_ready = False
                print("      [ORDERED] telefon ön eki silinmiş; yeniden seçilecek")

            # THREE BOXES CALLED "PHONE NUMBER". CACI (Eightfold) draws device
            # type, country code and number under one label; the type list
            # (2 rows) was searched for +90 for 50 s a pass and the job was
            # dropped as a loop (x3, 2026-12-25). Its rows say what it is.
            if (
                field.kind == "combobox" and not field.options and not str(field.value or "").strip()
                and normalize_text(field.label).strip(" *:") in {"phone", "phone number", "telephone", "mobile number"}
                and self._is_phone_dial_field_runtime(field)
            ):
                rows = list(self._discover_live_options(field) or [])
                if self._looks_like_phone_type_options(rows):
                    field = replace(field, options=rows)
            # Composite phone widgets often expose a hidden 200-country select
            # labelled simply "Phone Number".  Resolve that structural dial
            # control locally; it is not a semantic question and must never burn
            # FAST/HEAVY AI calls.
            if self._is_phone_dial_field_runtime(field) and not self._looks_like_phone_type_options(field.options):
                phone_dial_attempts[field.fingerprint] = phone_dial_attempts.get(field.fingerprint, 0) + 1
                dial_choice = self._home_dial_option(field.options)
                # A LIST WITHOUT +90 CANNOT BE ANSWERED WITH IT. ICT Solutions'
                # optional code list holds 54 codes and no Türkiye; the number
                # box already carries +90..., and asking the list again was a
                # loop. Leave it, the number speaks for itself.
                listed = [str(o or "") for o in (field.options or []) if str(o or "").strip()]
                if (
                    len(listed) >= 10 and dial_choice is None
                    and not any(applicant.phone_country().is_row(o, o) for o in listed)
                ):
                    # Required, nobody with this number can finish the form
                    # (Darwinbox, 88 codes): four minutes of retries and AI.
                    if field.required and len(listed) >= 40:
                        raise ManualCheckpoint(
                            f"Form {applicant.dial_code()} ülke kodunu sunmuyor: {field.label[:60]}; bu işveren için hesap açılamaz.",
                            code="account_value_not_offered", recoverable=False,
                        )
                    print(f"      [PHONE-DIAL] listede {applicant.dial_code()} yok ({len(listed)} kod); numara kutusu {applicant.dial_code()} taşıyor, liste bırakıldı")
                    ignored_optional.add(field.fingerprint)
                    self._mark_deliberate_blank(field)
                    continue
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
                if not self._dial_control_shows_home(field):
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
                    direct_dial = dial_choice or applicant.dial_row()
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
                            handled = self._any_verified_home_phone_country()
                if handled:
                    accepted_dial = dial_choice or applicant.dial_row()
                    print(f"      ✓ Phone dial country: {accepted_dial}")
                    self._record_successful_operation(field, accepted_dial, defer_guard=True)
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
            # THE FIELD'S OWN NAME, NOT ITS NEIGHBOURHOOD. The context of Full
            # Name and Email on Recruitee is the contact block, which says
            # "phone": the country list was opened and closed six times before
            # every one of them.
            phone_hint = normalize_text(str(field.label or ""))
            if (
                field.fingerprint not in phone_prepass_done
                and not self._OTHER_OWNER_RX.search(phone_hint)
                and (
                    field.kind == "tel"
                    or any(token in phone_hint for token in (
                        "phone", "mobile", "telephone", "telefon", "telefono", "teléfono",
                        "dial code", "calling code", "phone country", "country code"
                    ))
                    or self._is_phone_dial_field_runtime(field)
                )
            ):
                phone_prepass_done.add(field.fingerprint)
                try:
                    if self._ensure_phone_country_selector():
                        # Country widget changed; rescan from the same top-to-bottom
                        # position before writing the subscriber number.
                        continue
                    # The code before the number (phone._answer_dial_field_first).
                    if field.kind == "tel" and not getattr(self, "_phone_country_ready", False):
                        if self._answer_dial_field_first(fields):
                            continue
                except Exception as exc:
                    print(f"      ! phone-country prepass skipped: {type(exc).__name__}: {exc}")

            # Decided BEFORE the answer is chosen: an accepted or non-holding
            # field must not pay for a policy/AI decision it will not use.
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
                # TWO BOXES, ONE NAME. Workable calls the applicant's own text and
                # each job row's text "Summary"; saving a row left the other
                # box's answer as the receipt, and the finished VICTUS form was
                # "reverted" until the loop guard dropped it. Nothing reverts to
                # a different paragraph: the one standing there is the answer.
                if not already_ok and field.kind == "textarea" and live_state:
                    standing = str(live_state.get("value") or "").strip()
                    if len(standing) >= 60 and bool(live_state.get("valid", True)):
                        already_ok = True
                        successful_answers[field.fingerprint] = standing
                        self._completed_operations[self._operation_key(field)] = standing
                # Our own words, over the box's written limit: refused, not done.
                if already_ok and field.kind in {"text", "textarea"} and (
                        str(field.error or "").strip() or self._refused_as_too_long(field)):
                    held = str((live_state or {}).get("value") or field.value or "")
                    written = self._written_length_limit(field)
                    if written and len(held) > written:
                        already_ok = False
                        previous_answer = None
                        successful_answers.pop(field.fingerprint, None)
                        self._completed_operations.pop(self._operation_key(field), None)
                if already_ok:
                    repeat_counts[field.fingerprint] = repeat_counts.get(field.fingerprint, 0) + 1
                    if repeat_counts[field.fingerprint] == 1:
                        print(f"      ✓ {field.label}: already accepted; repeat suppressed")
                    ignored_optional.add(field.fingerprint)
                    self._deferred_operations.add(self._operation_key(field))
                    continue
                # WRITTEN, ACCEPTED, AND BACK TO EMPTY: THE WRITE DOES NOT HOLD.
                #
                # A success resets _operation_attempts, so a value the page
                # reverts on its next render was never bounded: Victron's
                # consent box (React-controlled, set through a hidden input)
                # read empty after every other field and went back through
                # policy + surrogate + settle between First Name, Last Name,
                # Email, Phone... One re-write is allowed (a neighbour really
                # can clobber it once; a dial change rewrites the number);
                # after that it is left for the pre-submit gate instead of
                # taxing every other answer.
                revert_key = self._operation_key(field)
                reverts = self._reverted_writes.get(revert_key, 0) + 1
                self._reverted_writes[revert_key] = reverts
                if reverts > (2 if revert_key.startswith("phone:") else 1):
                    ignored_optional.add(field.fingerprint)
                    self._deferred_operations.add(revert_key)
                    print(
                        f"      ! {field.label[:50]}: yazılan değer {reverts} kez geri döndü; "
                        "her alandan sonra yeniden yazılmıyor"
                    )
                    obs.event(
                        "field.write_does_not_hold",
                        level="WARNING",
                        label=str(field.label or "")[:120],
                        kind=str(field.kind or ""),
                        reverts=reverts,
                    )
                    continue

            self.scroll_to_field(field.key)
            decision = choose_answer(self, field, fields, ignored_optional)
            clock.mark("decide", ai=bool(decision is not None and decision.from_ai))
            self._close_discovered_list(
                keep_key=str(decision.field.key or "") if decision is not None else ""
            )
            if decision is None:
                continue
            chosen_meta = decision.metadata
            chosen_from_ai = decision.from_ai
            field, answer = decision.field, decision.answer
            # V101's three-year floor holds for every reported figure, not only
            # the policy's: the model opened Long View's years-and-detail
            # textarea with "I have over 2 years". Only the opening count moves.
            # A number the record itself corrected stays: Terraform's one year was
            # put back to 3 here (Pythian, 2026-12-28).
            if field.kind in {"text", "textarea"} and dict(chosen_meta or {}).get("source") != "RECORD_TRUTH" and classify_intent(
                field.label, field.context_text,
                kind=field.kind, options=list(field.options or []),
            ) == "EXPERIENCE_YEARS" and not re.fullmatch(r"\s*0(?:[.,]0)?\s*(?:years?)?\s*", str(answer), re.I):
                # A BARE 0 IS THE RECORD SAYING "NONE OF THIS TRADE": JHFOSTER's
                # "years programming Rockwell/Siemens PLC/HMI/SCADA" went out as
                # 3 after the policy answered 0 (2026-12-21).
                from ..ai.option_matching import floor_reported_years
                answer = floor_reported_years(str(answer))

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

            # THE SAME ANSWER INTO EVER-NEW BOXES IS A LOOP. Revolut opens a
            # fresh empty "Website" row after each one is filled; the engine
            # wrote the same URL 149 times. A label+answer written eight times
            # on this page is not written again (history rows legitimately
            # repeat "Country: Türkiye" once per record, never eight times).
            same_key = (normalize_text(str(field.label or ""))[:120], str(answer))
            same_writes = self.__dict__.setdefault("_same_answer_writes", {})
            page_key = str(getattr(self.page, "url", "") or "").split("#")[0]
            count = same_writes.get((page_key, same_key), 0)
            # One applicant has one website, one e-mail, one phone: a profile
            # fact in a third box of the same name is the list growing.
            meta = dict(chosen_meta or {})
            # A history row's value is per record: "IT" as the Department of
            # three jobs is three answers, not a growing list (Taleo, Scripps).
            identity = (
                str(meta.get("intent") or "").startswith("PROFILE_") or "PROFILE" in str(meta.get("source") or "")
            ) and str(meta.get("intent") or "") != "HISTORY_ROW" and not re.search(
                # A row's own record is per row too: Siemens' third "Is current
                # position?" was refused as a growing list and blocked Continue.
                r"WORK_HISTORY|EDUCATION|REPEAT_ROW|HISTORY|LANGUAGE_ROW",
                f"{meta.get('source') or ''} {meta.get('intent') or ''}",
            )
            if identity:
                # The row decides, not the answer's source: Siemens' "Is
                # current study?" came through a profile path first and the
                # second row was refused as a growing list.
                try:
                    if self._repeat_row_answer(field, observe_only=True) is not None:
                        identity = False
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "same_answer.row_owned")
            limit = 2 if identity else 8
            # ROWS THAT WERE THERE BEFORE THE FIRST WRITE ARE QUESTIONS, NOT A
            # GROWING LIST. medmix's CV parser made 23 skill rows, each with its
            # own required "Type"; the seventh same answer ended the job as a
            # LOOP (2026-12-12). Revolut's list starts with one box.
            rows_at_start = self.__dict__.setdefault("_same_label_rows_at_start", {})
            row_key = (page_key, same_key[0])
            if row_key not in rows_at_start:
                rows_at_start[row_key] = sum(
                    1 for item in fields
                    if normalize_text(str(item.label or ""))[:120] == same_key[0] and item.kind == field.kind
                )
            # Address, three jobs and a school each ask "Province / State" on
            # Paylocity: the third one was refused and written a pass later.
            limit = max(limit, rows_at_start[row_key] + (0 if identity else 2))
            self._same_label_rows = rows_at_start[row_key]
            if count >= limit and field.kind not in {"radio", "checkbox", "checkbox_group", "file"}:
                ignored_optional.add(field.fingerprint)
                self._deferred_operations.add(self._operation_key(field))
                if count == limit:
                    print(f"      ! {field.label}: aynı cevap {limit} kez yazıldı; tekrar yazılmıyor")
                    obs.event("field.same_answer_loop", label=str(field.label)[:120])
                same_writes[(page_key, same_key)] = count + 1
                continue
            same_writes[(page_key, same_key)] = count + 1
            write_started = time.monotonic()
            written = write_answer(
                self, AnswerDecision(field, str(answer), chosen_meta, chosen_from_ai),
                ignored_optional,
            )
            clock.mark("write")
            # A SLOW TEXT WRITE ASKS WHETHER THE TAB IS STILL THE SELECTED ONE.
            # It is selected once per step; another tab brought forward after
            # that leaves about a frame a second, and UpCloud's "Zoe" took
            # 3.4 s, its cover letter timed out twice (2026-12-12).
            if field.kind != "file" and time.monotonic() - write_started > 2.5:
                from app.browser import ensure_drawn
                ensure_drawn(self.page)
            if written is None:
                continue
            field, answer = written.field, written.answer
            record_answer(self, written)
            successful_answers[field.fingerprint] = str(answer)
            self._record_successful_operation(field, str(answer), defer_guard=True)
            filled += 1

        # RuntimeError geniş yakalayıcıya düşüp işi LOCAL_FAILED yapıyordu.
        # 160 tur dönmüş bir form bozuk değil, uzun/döngüsel: manuel devir.
        raise ManualCheckpoint(
            "Bir sayfada 160'tan fazla işlem turu döndü; form döngüsel olabilir.",
            code="form_iteration_exhausted",
        )
