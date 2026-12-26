"""Construction, cancellation, DOM generation and the operation ledger.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations
import re
from ..probe.vendor_frames import app_frames

from .... import obs
from . import job_memory
from ..ai.form_agent_v2 import classify_intent
from ..answer_engine import AnswerEngine
from ..database import Database
from ..models import DetectedField
from ..models import FileBundle
from ..models import JobContext
from ..probe import deep_script, eval_deep, live_scopes
from ..utils import normalize_text
from ..utils import stable_hash
import time
from pathlib import Path
from playwright.sync_api import Page
from typing import Any
from typing import Callable
from .common import (
    Scope,
)
from .constants import FormEngineConstants


def _same_answer(shown: str, expected: str) -> bool:
    """Equal, or one long text read back cut short.

    MSD's consent list draws a 330-character row; one reader keeps 300 of it
    and the chosen row counted as unanswered twice (2026-12-22).
    """
    one, two = normalize_text(shown), normalize_text(expected)
    if one == two:
        return True
    # ADP's phone types are Cell / Home / Work: "Cell" is the answer "Mobile".
    if {one, two} <= {"mobile", "cell", "cellular", "cell phone", "mobile phone"}:
        return True
    return min(len(one), len(two)) >= 120 and (one.startswith(two) or two.startswith(one))


class FormEngineCore(FormEngineConstants):
    """Construction, cancellation, DOM generation and the operation ledger."""

    def __init__(
        self,
        page: Page,
        answer_engine: AnswerEngine,
        database: Database,
        job: JobContext,
        files: FileBundle,
        site_name: str,
    ) -> None:
        self.page = page
        self.answer_engine = answer_engine
        self.db = database
        self.job = job
        self.files = files
        self.site_name = site_name
        self._scope: Scope = page
        # Set by the External runtime when AI recovery is enabled.  Known
        # deterministic/profile answers are still filled normally; only a
        # genuinely unknown required field is deferred to the central AI
        # recovery boundary instead of immediately blocking on console input.
        self.defer_unknown_required_to_ai = False
        # Field-specific semantic AI resolver. The runtime injects this when
        # AI is enabled. It receives ONE unresolved field and returns a bounded
        # answer resolved from known applicant facts, or None when the fact is
        # genuinely unknown. This is intentionally earlier than page-level AI
        # recovery so the model reasons about the actual question instead of
        # an unrelated missing Continue button.
        self.ai_field_resolver: Callable[[DetectedField], str | None] | None = None
        self.ai_answer_meta_provider: Callable[[], dict[str, Any]] | None = None
        # V66 Form Agent v2: structured next-action resolver.  Unlike the old
        # string-only field resolver it receives a compact FULL-FORM observation
        # while still being allowed to execute exactly one current-field action.
        self.ai_field_action_resolver: Callable[[DetectedField, dict[str, Any]], dict[str, Any] | None] | None = None
        # Tüm formu tek çağrıda cevaplayan toplu çözücü. Kept for backward
        # compatibility only; V66 no longer executes batch answers because a
        # stale whole-form answer map can cross-wire fields after React rerenders.
        self.ai_form_resolver: Callable[[list[DetectedField]], dict[str, str]] | None = None
        # Reddedilen cevabı AI katmanına bildiren geri çağrı (negatif kanıt).
        self.ai_reject_reporter: Callable[[DetectedField, str, str], None] | None = None
        # Positive feedback is staged here after exact live verification, but
        # becomes reusable only after the outer runtime confirms ATS success.
        self.ai_accept_reporter: Callable[[DetectedField, str, dict[str, Any]], None] | None = None
        self._batch_answers: dict[str, str] = {}
        self._batch_done = False
        self.cancel_check: Callable[[], int | None] | None = None
        self._manual_pause_generation = 0
        #: operation key -> the value the OPERATOR left in that control during
        #: a manual pause.  These fields are finished: the engine neither
        #: re-answers nor re-verifies them, it continues from the empty ones.
        self._manual_locked_operations: dict[str, str] = {}
        self._manual_cleared_operations: set[str] = set()
        self._manual_lock_logged: set[str] = set()
        self._in_manual_resume = False
        #: operation key -> value as the engine saw the page when it paused;
        #: None when it paused somewhere else (a new tab, about:blank).
        self._manual_pause_snapshot: dict[str, str] | None = None

        # Application-session idempotency ledger.  Unlike the old local
        # successful_answers dict, this survives every fill_visible_form() call
        # for the current job and is keyed by semantic operations rather than
        # volatile React DOM fingerprints.
        self._completed_operations: dict[str, str] = {}
        # Durable learning is two-phase.  A successful local DOM write is kept
        # only in this application-session ledger; it is promoted to the DB
        # after the outer runtime independently verifies the ATS success page.
        self._learning_candidates: dict[str, dict[str, Any]] = {}
        self._operation_attempts: dict[str, int] = {}
        self._deferred_operations: set[str] = set()
        # Fields whose own list answered every spelling without the row.
        self._search_verdict_keys: set[str] = set()
        self._list_said_empty = False
        #: Optional questions the planner DECIDED to leave blank, as opposed
        #: to ones it merely failed to reach. `_deferred_operations` collects
        #: both -- a bounded-retry give-up lands there too -- so the coverage
        #: gate cannot use it to tell "answered by leaving it empty" from
        #: "never answered". These are the deliberate ones.
        self._resolved_blank_operations: set[str] = set()
        self._logged_suppressed_operations: set[str] = set()
        self._file_upload_receipts: dict[str, str] = {}
        #: Control identity (name/id) -> file the engine handed it and the
        #: page took out of the input at once (a CV parser). See uploads.py.
        self._consumed_upload_controls: dict[str, str] = {}
        self._upload_watch: dict | None = None
        # Which document the current application STEP is asking for, and the
        # (url, dom signature) it was read at. See _page_document_slot.
        self._page_document_slot_cache: tuple[tuple[str, Any], str] | None = None
        self._last_dom_signature: tuple | None = None
        #: DOM signature + cursor at which the profile barrier last swept
        #: and repaired nothing. Re-sweeping that same state is two JS
        #: document scans that cannot find anything new.
        self._profile_barrier_clean_at: tuple | None = None
        # ANSWER-GUARD may re-answer a field whose value we can no longer
        # read back. Without a cap that is an infinite loop: drop receipt
        # -> re-answer -> still unreadable -> drop receipt. Observed live
        # on an Ashby Yes/No that never reports a committed value and on
        # every CV upload. One repair per field is enough to undo real
        # collateral damage; a second identical failure means the value
        # simply cannot be read, not that the field is broken.
        self._answer_guard_repairs: dict[str, int] = {}
        #: Answers ANSWER-GUARD dropped; the ordered pass writes them again
        #: instead of asking the model a second time.
        self._guard_dropped_answers: dict[str, tuple[str, str]] = {}
        #: Receipts whose value holds and only the page's aria-invalid is stale.
        self._guard_stale_invalid_ok: dict[str, str] = {}
        self._guard_snapshot_ok: dict[str, tuple[str, str]] = {}
        #: Accepted writes the page later reverted, per operation. Never reset
        #: by a success: that reset is what let a non-holding value loop.
        self._reverted_writes: dict[str, int] = {}
        self._phone_country_ready = False
        self._phone_fill_attempts: dict[str, int] = {}
        # alan+değer -> "profil ile çelişiyor mu" kararı. O(n²) answer-engine
        # trafiğini O(n)'e indirir.
        self._prefill_decisions: dict[str, bool] = {}
        # V58: bounded DOM-level rescue for core contact fields. Some ATSs
        # visually mark Email/Phone/Last Name as required but expose broken or
        # placeholder-only label relations, so the semantic extractor may treat
        # them as optional and skip them. The final gate then sees the blanks.
        self._core_contact_rescue_attempts: dict[str, int] = {}
        # V61: direct DOM rescue for application-specific long-form questions.
        # Some ATSs render the visible prompt and the textarea/rich editor as
        # separate React nodes.  In that layout the generic extractor can see a
        # blank control but classify it as optional/unrelated, so batch AI may
        # omit it and the ordered filler never invokes field-scoped AI.  Keep a
        # bounded per-question ledger and repair these controls before the
        # normal form pass.
        self._free_text_rescue_attempts: dict[str, int] = {}
        self._free_text_rescue_completed: set[str] = set()
        # V62: one deterministic profile/file preflight owns the boring fields
        # that should never need AI.  This closes an architectural gap where
        # extractor semantics, hard-gate semantics and custom upload widgets
        # could disagree about the same visible control.
        self._profile_identity_rescue_attempts: dict[str, int] = {}
        self._resume_widget_rescue_attempts = 0
        self._documents_first_done = False
        # V66: live option discovery + semantic plans are cached only for the
        # current application session.  Options are refreshed after a rerender
        # because conditional ATS controls can change their visible choices.
        self._agent_live_option_cache: dict[str, list[str]] = {}
        # Controls that opened on an empty list waiting for typing, and the
        # one list the option read left open for its own write.
        self._agent_search_box_keys: set[str] = set()
        self._agent_multi_fingerprints: set[str] = set()
        self._discovery_open_key = ""
        self._last_popup_state = ""
        self._agent_plan_attempts: dict[str, int] = {}
        # V70 repeatable collection state.  ATSs such as RecruitCRM expose
        # Language/Proficiency rows with a small "+" button and only mount the
        # next row after the previous one is valid.  Keep the canonical profile
        # beside the form engine so these deterministic collections do not depend
        # on an LLM/provider being available.
        self.profile_data: dict[str, Any] = {}
        self._repeatable_expand_attempts: dict[str, int] = {}
        #: (page, kind) -> history records an editor box on that page took.
        self._editor_records_used: dict[tuple[str, str], set[int]] = {}
        self._repeatable_completed: set[str] = set()
        # V92 keeps one live field map for the current DOM generation. Open
        # ShadowRoot discovery is expensive on SmartRecruiters; rebuilding the
        # identical 14-control inventory after every successful fill made a
        # simple form feel frozen. The cache is reused only while URL, total
        # pierced-control count and every tagged node remain stable.
        self._shadow_field_cache: list[DetectedField] = []
        self._shadow_field_cache_url = ""
        self._shadow_field_cache_control_count = -1
        self._shadow_field_cache_hits = 0
        # Optional application questions are never silently converted into a
        # submit permission. If every provider is unavailable, this ledger
        # keeps the exact question open for the central recovery/manual gate.
        self._unresolved_question_operations: set[str] = set()

    def _check_cancelled(self) -> None:
        callback = getattr(self, "cancel_check", None)
        if callable(callback):
            generation = callback()
            if (
                isinstance(generation, int)
                and generation > self._manual_pause_generation
            ):
                self._manual_pause_generation = generation
                self._invalidate_after_manual_resume()

    def _invalidate_after_manual_resume(self) -> None:
        """Start over on everything this engine had given up on.

        Two different kinds of state get dropped here and the distinction is
        the whole point:

        * OBSERVATIONS (caches, signatures, plans) -- stale because a human
          just edited the live DOM under us.
        * GIVE-UP LEDGERS (attempt counters, exhausted repairs, rescue budgets,
          deferred/unresolved sets) -- stale because they record that the
          engine could not do something in a page state that no longer exists.
          Keeping them was the reason a manual fix changed nothing: the
          operator repaired the exact field the engine had already written off,
          and the engine never looked at it again.

        What deliberately SURVIVES is the receipts of work that succeeded --
        ``_completed_operations``, ``_file_upload_receipts``,
        ``_documents_first_done``.  Re-running those would overwrite the
        operator's own edits and re-upload a CV the ATS has already parsed.
        """
        self._shadow_field_cache = []
        self._shadow_field_cache_url = ""
        self._shadow_field_cache_control_count = -1
        self._shadow_field_cache_hits = 0
        self._agent_live_option_cache.clear()
        self._agent_plan_attempts.clear()
        self._deferred_operations.clear()
        self._unresolved_question_operations.clear()
        self._resolved_blank_operations.clear()
        self._logged_suppressed_operations.clear()
        self._prefill_decisions.clear()
        self._profile_identity_rescue_attempts.clear()
        self._core_contact_rescue_attempts.clear()
        self._repeatable_expand_attempts.clear()
        self._repeatable_completed.clear()
        self._operation_attempts.clear()
        self._answer_guard_repairs.clear()
        self._reverted_writes.clear()
        self._adopt_live_receipts = True
        self._phone_fill_attempts.clear()
        self._free_text_rescue_attempts.clear()
        self._free_text_rescue_completed.clear()
        self._resume_widget_rescue_attempts = 0
        self._page_document_slot_cache = None
        self._last_dom_signature = None
        self._profile_barrier_clean_at = None
        self._batch_answers = {}
        self._batch_done = False
        self._phone_country_ready = False
        print(
            "      [MANUAL-RESUME] caches, deneme sayaçları ve pes edilmiş "
            "alanlar sıfırlandı; DOM yeniden taranacak"
        )
        self._lock_operator_answers()

    def _lock_operator_answers(self) -> None:
        """Whatever is FILLED when the operator resumes is finished work.

        The reset above reopens every give-up ledger, which is right for the
        fields nobody has answered and exactly wrong for the ones the human
        just fixed by hand: the engine walked back over them, re-verified
        them, disagreed with the operator's own value and rewrote it.  From
        the operator's chair the form never moved.

        So the first thing after a resume is a census of the live page: every
        control that holds a value becomes an operator receipt, and the
        ordered pass starts at the first EMPTY control instead of at the top.
        A locked field is released only if its value disappears later -- a
        rerender or a failed step that genuinely emptied it.
        """
        if self._in_manual_resume:
            return
        self._in_manual_resume = True
        try:
            fields = self.extract_fields()
        except Exception as _obs_exc:  # noqa: BLE001 - never block a resume
            obs.swallowed(_obs_exc, "_lock_operator_answers")
            fields = []
        finally:
            self._in_manual_resume = False
        locked = 0
        blanks: list[str] = []
        for field in fields:
            value = str(getattr(field, "value", "") or "").strip()
            key = self._operation_key(field)
            # "--" IS NOT AN ANSWER. A select sitting on its placeholder row
            # reads back non-empty; locking it would have retired a required
            # question nobody had answered ("Have you worked with us before?"
            # on a live Paylocity form) and left it that way until submit.
            if value and self._looks_like_placeholder(value):
                value = ""
            if not value:
                self._manual_locked_operations.pop(key, None)
                self._manual_lock_logged.discard(key)
                # EMPTIED BY HAND IS AN ANSWER TOO. Flexjet: the operator paused,
                # deleted an invented referee and resumed; the box was blank, so
                # it went back to the engine and was written again.
                before = str((self._manual_pause_snapshot or {}).get(key, "") or "").strip()
                if before and not self._looks_like_placeholder(before):
                    self._manual_cleared_operations.add(key)
                    self._mark_deliberate_blank(field)
                    locked += 1
                    continue
                if getattr(field, "required", False):
                    blanks.append(str(field.label or field.kind or "")[:40])
                continue
            # A RECORD THE SITE FILLED IS NOT THE OPERATOR'S ANSWER.
            # Workable prefills Address from the visitor's location
            # ("Balıkesir, Türkiye") and parsers write "Zoë" from the CV.
            # Locked as operator work on resume, the wrong address stayed and
            # the name was never written from the profile. A profile field is
            # locked only if the engine wrote it or the operator changed it
            # on the page the engine paused on.
            if self._semantic_profile_kind(field) and key not in self._completed_operations:
                snapshot = self._manual_pause_snapshot
                if snapshot is None or snapshot.get(key, "") == value:
                    self._manual_locked_operations.pop(key, None)
                    continue
            self._manual_locked_operations[key] = value
            self._completed_operations[key] = value
            locked += 1
        if locked or blanks:
            print(
                f"      [MANUAL-LOCK] dolu {locked} alan kullanıcıya ait "
                f"sayıldı, dokunulmayacak; boş zorunlu: "
                + (", ".join(blanks[:6]) if blanks else "yok")
                + (f" (+{len(blanks) - 6})" if len(blanks) > 6 else "")
            )
        obs.event(
            "manual.lock",
            level="INFO",
            locked=locked,
            blank_required=len(blanks),
        )

    def _manual_lock_active(self, field: DetectedField) -> bool:
        """Is this control one the operator finished during a pause?

        Reformatting is not emptying: an ATS that rewrites 01/01/2020 as
        "1 Jan 2020" still holds the operator's answer, so any non-empty value
        keeps the lock (and refreshes it).  Only a control that has gone blank
        goes back to the engine.
        """
        key = self._operation_key(field)
        cleared = getattr(self, "_manual_cleared_operations", None)
        if cleared and key in cleared:
            value = str(getattr(field, "value", "") or "").strip()
            if not value or self._looks_like_placeholder(value):
                return True
            # The operator typed something after all: an ordinary lock now.
            cleared.discard(key)
            self._manual_locked_operations[key] = value
        locked = getattr(self, "_manual_locked_operations", None)
        if not locked:
            return False
        if key not in locked:
            return False
        value = str(getattr(field, "value", "") or "").strip()
        if not value or self._looks_like_placeholder(value):
            locked.pop(key, None)
            self._manual_lock_logged.discard(key)
            return False
        locked[key] = value
        if key not in self._manual_lock_logged:
            self._manual_lock_logged.add(key)
            print(
                f"      ✓ {str(field.label or field.kind)[:46]}: elle "
                "dolduruldu; motor bu alana dokunmayacak"
            )
        return True

    def _invalidate_dom_generation(self, reason: str = "rerender") -> None:
        """Forget locator-derived observations after a framework rerender.

        Oracle Recruiting and several React ATS widgets replace the control
        node after a country/option click.  Losing that old node is not answer
        rejection; all verification must continue against the new generation.
        Session receipts and answer attempts deliberately remain intact.
        """
        # A NEW HISTORY ROW IS A NEW QUESTION WITH AN OLD NAME. Oracle opens
        # one editor per "Add"; row 2's "Language" had row 1's label, found
        # its receipt ("duplicate operation suppressed") and stayed empty.
        if "opened" in str(reason) and ("row" in str(reason) or "section" in str(reason)):
            for key in list(getattr(self, "_history_operation_keys", set()) or set()):
                self._completed_operations.pop(key, None)
                self._answer_guard_repairs.pop(key, None)
                self._deferred_operations.discard(key)
                self._guard_dropped_answers.pop(key, None)
            self._history_operation_keys = set()
        # A rerender means the cached extraction describes nodes that no
        # longer exist; drop it so the next call re-reads the DOM.
        self._extract_cache = None
        self._profile_barrier_clean_at = None
        self._shadow_field_cache = []
        self._shadow_field_cache_url = ""
        self._shadow_field_cache_control_count = -1
        self._shadow_field_cache_hits = 0
        self._agent_live_option_cache.clear()
        self._scope_choice = None
        self._dial_runtime_verdicts = {}
        try:
            self._scope = self._select_scope()
        except Exception:
            self._scope = self.page
        print(f"      [DOM-GENERATION] {reason}; live controls will be re-observed")

    def _operation_key(self, field: DetectedField) -> str:
        """Stable identity for one logical form operation across DOM rerenders."""
        if field.kind == "file":
            return f"file:{self._file_slot(field)}:{normalize_text(field.label)[:80]}"
        if self._is_phone_dial_field_runtime(field):
            return "phone:dial_country"
        intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        # Numeric question widgets frequently inherit a stale Phone label/name
        # from a previous SPA step.  Their own question intent is stronger than
        # the broad contact hint, and the receipt must stay bound to THIS prompt.
        numeric_intents = {
            "START_DELAY_DAYS", "WEEKLY_AVAILABILITY_HOURS",
            "SALARY_EXPECTATION", "EXPERIENCE_YEARS", "NOTICE_PERIOD",
        }
        if intent in numeric_intents and (
            field.kind == "number"
            or any(self._is_stepper_pseudo_option(x) for x in list(field.options or []))
        ):
            return f"numeric:{intent}:{stable_hash(normalize_text(field.label)[:180])}"
        own_hint = normalize_text(field.label)
        # A SENTENCE THAT MENTIONS A PHONE IS NOT THE PHONE. eRecruiter's
        # consent box lists "numer telefonu" among the data it covers; it
        # took the phone's receipt key and was offered the phone number. A
        # tick box, a choice or a paragraph is never the number itself.
        named_phone = (
            str(field.kind or "") not in {"checkbox", "radio", "checkbox_group", "textarea", "file", "email"}
            and len(own_hint) <= 80
            and any(token in own_hint for token in (
                "phone", "mobile", "telephone", "telefon", "telefono", "teléfono"
            ))
        )
        # A former employer's or a supervisor's phone is not the applicant's:
        # sharing this receipt, their empty boxes were re-verified on every
        # turn and got the applicant's own number (Paylocity, 2026-12-25).
        if ((field.kind == "tel" and not self._NUMERIC_NOT_PHONE_RX.search(own_hint)) or named_phone) \
                and not self._OTHER_OWNER_RX.search(own_hint):
            return f"phone:{self._phone_part_role(field)}"
        # fingerprint is now deliberately rerender-stable.  The old
        # operation key mixed in context_text/options, both of which mutate
        # after validation and virtual-list hydration. That made the same
        # Country/Source field look like a brand-new operation forever.
        if str(field.fingerprint or "").strip():
            return f"field:{field.fingerprint}"
        return stable_hash(normalize_text(field.label)[:160], str(field.kind or ""))

    @staticmethod
    def _describe_field(field: DetectedField) -> dict[str, Any]:
        """Log-shaped view of one control.

        This is the answer to "what did the form actually look like": the
        widget kind, whether it was required, what options it offered and what
        was already in it. Without the option list a later
        ``option not found`` line is unreadable, and without ``value`` there is
        no way to tell a field the engine filled from one the site prefilled.
        """
        options = [str(option) for option in (field.options or [])][:30]
        return {
            "key": str(field.key or ""),
            "kind": str(field.kind or ""),
            "label": str(field.label or "")[:160],
            "required": bool(field.required),
            "option_count": len(field.options or []),
            "options": options,
            "value": str(field.value or "")[:120],
            "answered": bool(field.answered),
            "valid": bool(field.valid),
            "error": str(field.error or "")[:200],
            "frame": str(field.frame_url or "")[:120],
        }

    def _log_form_snapshot(self, fields: list[DetectedField]) -> None:
        """Emit the whole visible form once per distinct shape.

        ``extract_fields`` is called from 37 places, several inside the
        per-field loop, so logging on every extraction would bury the file.
        Keying on the fingerprint set means one record per real change of the
        form -- which is exactly when the shape is worth reading.
        """
        try:
            self._questions_worked_on = {(str(f.kind or ""), normalize_text(f.label)) for f in fields}
            shape = tuple(sorted(str(item.fingerprint or item.key) for item in fields))
            if shape == getattr(self, "_logged_form_shape", None):
                return
            self._logged_form_shape = shape
            described = [self._describe_field(item) for item in fields]
            obs.event(
                "form.detected",
                url=str(getattr(self.page, "url", ""))[:200],
                field_count=len(described),
                required_count=sum(1 for d in described if d["required"]),
                unanswered_count=sum(1 for d in described if not d["answered"]),
                kinds=sorted({d["kind"] for d in described}),
                fields=described,
            )
        except Exception as _obs_exc:  # noqa: BLE001 - never break the fill loop
            obs.swallowed(_obs_exc, "_log_form_snapshot")

    def _record_successful_operation(self, field: DetectedField, answer: str, *, defer_guard: bool = False) -> None:
        # A PASSWORD NEVER REACHES A LOG. The structured event bypassed the text
        # scrubber and kept the ATS password in plain text (ZF SuccessFactors).
        secret = str(field.kind or "") == "password" or bool(re.search(
            r"(?i)pass\s*word|passwort|parola|şifre|sifre|contrase|mot de passe|wachtwoord|haslo|hasło", str(field.label or "")))
        obs.event(
            "field.filled",
            field=str(field.key or ""),
            kind=str(field.kind or ""),
            label=str(field.label or "")[:160],
            required=bool(field.required),
            answer="[REDACTED]" if secret else str(answer)[:200],
            option_count=len(field.options or []),
            rows=int(getattr(self, "_same_label_rows", 0) or 0),
        )
        if not secret:
            job_memory.remember(str(getattr(getattr(self, "job", None), "job_id", "") or ""), field, str(answer))
        key = self._operation_key(field)
        self._completed_operations[key] = str(answer)
        self._operation_attempts[key] = 0
        unresolved = getattr(self, "_unresolved_question_operations", None)
        if isinstance(unresolved, set):
            unresolved.discard(key)
        if key == "phone:number":
            self._phone_fill_attempts.pop(key, None)
        else:
            # react-phone-input style widgets REWRITE the subscriber input when
            # their country half changes: a correct 5301234566 becomes "90".
            # Any country/dial write therefore invalidates an earlier accepted
            # phone number so the main loop writes it again.
            self._revalidate_phone_number_after(field)
            # Same idea, every field: a write must not leave another answer
            # that was already accepted in a worse state than it found it.
            try:
                if defer_guard:
                    self._pending_answer_guard_key = key
                else:
                    self._reassert_damaged_answers(key)
            except Exception as _obs_exc:  # noqa: BLE001 - never break a fill
                obs.swallowed(_obs_exc, "reassert_damaged_answers")
        if field.kind == "file":
            self._file_upload_receipts[self._file_slot(field)] = Path(str(answer)).name

    def _queue_learning_candidate(
        self,
        field: DetectedField,
        answer: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Stage one exact field answer until final submission proof exists."""
        if field.kind in {"password", "file"} or not str(answer or "").strip():
            return
        # A collection row answers from the profile record and borrows its
        # label from the nearest text -- PeopleForce's level column read
        # "Allowed formats: .doc, .docx". Learned, that text would be taught
        # an answer; the record is already the source.
        if str((meta or {}).get("source") or "") == "COLLECTION_POLICY":
            return
        self._learning_candidates[self._operation_key(field)] = {
            "field": field,
            "answer": str(answer),
            "meta": dict(meta or {}),
        }
        # V104. Persist the weaker DOM-verified tier right away so a run that
        # never reaches a success screen still teaches the engine something.
        # remember_verified_answer() accepts this tier for choice controls only,
        # and the store ranks it below any submission-proven row.
        try:
            self.answer_engine.remember_verified_answer(
                label=field.label,
                field_type=field.kind,
                options=list(field.options or []),
                answer=str(answer),
                context_text=field.context_text,
                job=self.job,
                canonical_intent=str((meta or {}).get("intent") or ""),
                source=str((meta or {}).get("source") or "DOM_VERIFIED"),
                confidence=float((meta or {}).get("confidence") or 0.0),
                evidence_level="DOM_VERIFIED",
                widget_signature="",
                grounding_keys=list((meta or {}).get("grounding_keys") or []),
            )
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_queue_learning_candidate")

    def confirm_application_accepted(self) -> int:
        """Promote staged answers after a confirmed ATS success screen.

        This is intentionally called by the outer runtime, not by the filler:
        local DOM state cannot prove that the server accepted the application.
        """
        promoted = 0
        for candidate in list(self._learning_candidates.values()):
            field = candidate.get("field")
            if not isinstance(field, DetectedField):
                continue
            answer = str(candidate.get("answer") or "")
            meta = dict(candidate.get("meta") or {})
            signature = stable_hash(
                str(field.kind or ""),
                normalize_text(field.label)[:180],
                "||".join(normalize_text(x) for x in list(field.options or [])),
            )
            try:
                remembered = self.answer_engine.remember_verified_answer(
                    label=field.label,
                    field_type=field.kind,
                    options=list(field.options or []),
                    answer=answer,
                    context_text=field.context_text,
                    job=self.job,
                    canonical_intent=str(meta.get("intent") or ""),
                    source=str(meta.get("source") or "FORM_ACCEPTED"),
                    confidence=float(meta.get("confidence") or 1.0),
                    evidence_level="SUBMISSION",
                    widget_signature=signature,
                    grounding_keys=list(meta.get("grounding_keys") or []),
                )
                if remembered:
                    promoted += 1
            except Exception as exc:
                print(f"      [FEEDBACK] submission learn skipped: {type(exc).__name__}: {exc}")
            if self.ai_accept_reporter is not None:
                try:
                    meta["evidence_level"] = "SUBMISSION"
                    self.ai_accept_reporter(field, answer, meta)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "confirm_application_accepted")
        if promoted or self._learning_candidates:
            print(
                f"      [FEEDBACK] submission-confirmed candidates="
                f"{len(self._learning_candidates)} promoted={promoted}"
            )
        self._learning_candidates.clear()
        return promoted

    def _page_lists_length_error(self) -> bool:
        """The page's own error list says some named box is too long (read at most every 2 s)."""
        cached = getattr(self, "_length_error_seen", None)
        if cached and time.monotonic() - cached[0] < 2.0:
            return bool(cached[1])
        try:
            found = bool(self.page.evaluate(
                "() => /exceeds? the max\\w* length|has a max\\w* length of/i.test("
                "(document.body && document.body.innerText) || '')"))
        except Exception:  # noqa: BLE001
            found = False
        self._length_error_seen = (time.monotonic(), found)
        return found

    def _refused_as_too_long(self, field: DetectedField) -> bool:
        """The page's error list names this box and what it holds is over that limit."""
        if field.kind not in {"text", "textarea"} or not str(field.value or "").strip():
            return False
        if not self._page_lists_length_error():
            return False
        limit = self._written_length_limit(field)
        return bool(limit and len(str(field.value)) > limit)

    def _operation_already_accepted(
        self,
        field: DetectedField,
        expected: str | None = None,
    ) -> bool:
        key = self._operation_key(field)
        previous = getattr(self, "_completed_operations", {}).get(key)
        if previous is None:
            return False
        expected_answer = str(expected if expected is not None else previous)
        if field.kind == "file":
            return (
                self._file_evidence_present(field, expected_answer)
                or self._file_receipt_accepted(field, expected_answer)
            )
        # A DIAL PICKER SHOWS ITS ANSWER; IT DOES NOT HOLD IT. SmartRecruiters'
        # country code is a <button role=combobox> whose value is always ''
        # while the "+90" it displays is slotted beside it. The exact-value
        # test below never matched, so a correct selection was made again on
        # every pass -- 50+ times in one live run. The writer verifies with
        # _dial_control_shows_home; acceptance asks the same question.
        if key == "phone:dial_country" and self._dial_control_shows_home(field):
            return True
        # One language written into a language list matches its own receipt.
        if self._multi_select_short_of_record(field):
            return False
        # A BOX THE PAGE CALLS TOO LONG IS NOT ACCEPTED, even holding our words.
        # CSC (Oracle) says "Enter a maximum of 30 characters. (1 issue)" only
        # after Next; the 53-character salary stood and the job went round its
        # four pages until the loop breaker (2026-12-22).
        if (
            field.kind in {"text", "textarea"}
            and str(field.value or "").strip()
            # Taleo marks nothing on the box: only the list at the top says
            # 'field "Job Title" exceeds the maximum length allowed (25)'.
            and (not field.valid or str(field.error or "").strip() or self._page_lists_length_error())
        ):
            limit = self._written_length_limit(field)
            if limit and len(str(field.value)) > limit:
                return False
        # THE READING JUST TAKEN ALREADY SHOWS THE ANSWER. Every answered field
        # was read live again after every single answer (124 reads for 20
        # questions, 2026-12-20); the page is asked only when the fresh
        # extraction disagrees with the receipt.
        if (
            expected is None
            and normalize_text(expected_answer)
            and _same_answer(str(field.value or ""), expected_answer)
            and field.valid
            and not str(field.error or "").strip()
        ):
            return True
        # Freshly tagged live DOM is the strongest source after rerender. This
        # prevents an already-selected Workday/React combobox from re-entering
        # the operation loop merely because the extractor wrapper is stale.
        try:
            if self._live_field_matches(field, expected_answer, settle=False):
                return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_operation_already_accepted")
        if field.kind in {
            "select", "combobox", "radio", "checkbox", "checkbox_group", "number"
        }:
            # Structured controls require exact live state.  Extracted wrapper
            # text can contain every option, duplicate chips, or a stale value.
            # A FRESH EXTRACTION EQUAL TO THE ANSWER IS THAT STATE. The jQuery
            # UI multiselect (Thinkproject "Preferred pronouns") holds the applicant/them in
            # its hidden <select>, the extractor read exactly "the applicant/them", the live
            # reader did not know the widget, and Submit was blocked on it.
            # Equality only: a wrapper listing every option never equals one.
            if (
                _same_answer(str(field.value or ""), expected_answer)
                and normalize_text(expected_answer)
                and field.valid
                and not str(field.error or "").strip()
            ):
                return True
            return False
        return self._field_effectively_answered(
            field,
            expected_answer=expected_answer,
        )

    def _suppress_completed_operation(
        self,
        field: DetectedField,
        expected: str | None = None,
    ) -> bool:
        if not self._operation_already_accepted(field, expected):
            return False
        key = self._operation_key(field)
        if key not in self._logged_suppressed_operations:
            print(
                f"      ✓ {field.label or field.kind}: "
                "session receipt found; duplicate operation suppressed"
            )
            self._logged_suppressed_operations.add(key)
        return True

    def _select_scope(self) -> Scope:
        """Choose the frame that most resembles an application form.

        Raw input-count alone is unreliable: cookie/login/analytics iframes can
        contain more controls than the real five-field application.  Weight
        required/contact/file semantics so the actual candidate form wins.
        """
        best: Scope = self.page
        best_score = -1
        # ONE CANDIDATE NEEDS NO VOTE, AND AN UNCHANGED FIELD NEEDS NO RECOUNT.
        #
        # This ran at the top of every extraction (cache hits included), in
        # every rescue sweep and phone probe: one scoring script per frame,
        # 176 round trips on a single Greenhouse fill whose answer never
        # changed. A page without child frames has exactly one candidate. With
        # frames, a confident choice is kept until the frame list, the URL or
        # the modal state changes (or a rerender invalidates it).
        try:
            frames = [f for f in app_frames(self.page) if f is not self.page.main_frame]
        except Exception:  # noqa: BLE001
            frames = []
        if not frames:
            self._scope_choice = None
            return self.page
        # Asked twice within half a second, the page has not changed frames:
        # four round trips per frame were spent before every single read.
        recent = getattr(self, "_scope_recent", None)
        if recent and recent[0] > time.monotonic() - 0.5 and recent[1] == (self.page.url, len(frames)) \
                and getattr(self, "_scope_choice", None) and self._scope_choice[1] is recent[2]:
            try:
                if recent[2] is self.page or not recent[2].is_detached():
                    return recent[2]
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_select_scope.recent")
        try:
            surface = bool(eval_deep(self.page, "() => Boolean(window.__EAA.surface())", default=False))
            # A FRAME THAT TURNS VISIBLE IS A NEW CANDIDATE. Deel's form is an
            # iframe hidden until the "Application" tab is clicked: same URL,
            # same frame list, so the choice made while it was hidden (the top
            # page, 0 fields) was kept and the tab was pressed three times.
            def _shown(f) -> bool:
                try:
                    return bool(f.frame_element().is_visible())
                except Exception:  # noqa: BLE001
                    return False
            choice_key = (self.page.url, surface, tuple((id(f), f.url, _shown(f)) for f in frames))
        except Exception:  # noqa: BLE001
            choice_key = None
        cached = getattr(self, "_scope_choice", None)
        if choice_key is not None and cached and cached[0] == choice_key:
            chosen = cached[1]
            try:
                detached = chosen is not self.page and chosen.is_detached()
            except Exception:  # noqa: BLE001
                detached = True
            if not detached:
                self._scope_recent = (time.monotonic(), (self.page.url, len(frames)), chosen)
                return chosen
        # A frame behind an open modal cannot be the form this step fills,
        # and neither can the controls behind it in the top document.
        scopes = live_scopes(self.page)
        for scope in scopes:
            try:
                score = int(
                    scope.evaluate(deep_script(
                        """
                        () => {
                          const E = window.__EAA;
                          const S = E.surface();
                          const visible = el => {
                            const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                            return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0
                              && !E.inert(el, S);
                          };
                          // COMPOSED TREE: SmartRecruiters' form lives in shadow
                          // roots, scored 0 here, and CBRE's chat-bubble iframe
                          // won with two buttons -- 0 fields (2026-12-12).
                          const controls=E.deepQueryAll(
                            'input:not([type=hidden]), textarea, select, [role=combobox]'
                          ).filter(visible);
                          let score=controls.length;
                          for (const el of controls) {
                            const t=(el.type||'').toLowerCase();
                            const hint=[el.name,el.id,el.getAttribute('autocomplete'),el.getAttribute('aria-label'),el.placeholder]
                              .filter(Boolean).join(' ').toLowerCase();
                            if (el.required || el.getAttribute('aria-required')==='true') score += 4;
                            if (t==='file') score += 10;
                            if (t==='email' || /email/.test(hint)) score += 7;
                            if (t==='tel' || /phone|telephone|mobile/.test(hint)) score += 5;
                            if (/first.?name|given.?name|fore.?name|last.?name|surname|family.?name/.test(hint)) score += 5;
                            if (/country|nationality|citizenship/.test(hint)) score += 4;
                          }
                          // Questions answered by two clickable divs hold no
                          // control at all (Paycor's first step, 2026-12-25).
                          const picks=E.deepQueryAll('div[onclick],span[onclick]')
                            .filter(el=>!el.children.length && /^\\s*(yes|no)\\s*$/i.test(el.textContent||'') && visible(el)).length;
                          if (picks>=2) score += 12*Math.floor(picks/2);
                          // A DOCUMENT SLOT MARKS THE APPLICATION. Recruitment
                          // Partners: the page's "Questions? Comments?" Gravity
                          // form (six required boxes) out-scored the JobAdder
                          // application frame (CV + cover note), was then set
                          // aside as a contact form, and 0 fields were read
                          // four times over (2026-12-20).
                          if (controls.some(el=>(el.type||'').toLowerCase()==='file')) score += 25;
                          const buttons=E.deepQueryAll('button,input[type=submit],[role=button]').filter(visible);
                          if (buttons.length) score += 2;
                          // A mailing-list signup is not an application (Dalux:
                          // HubSpot's Email/First/Last/Country/consent + "Sign up"
                          // out-scored the HR-ON form beside it). Its only way
                          // out is a subscribe button and it takes no password,
                          // no file and no free text.
                          const label=el=>String(el.innerText||el.value||el.getAttribute('aria-label')||'').trim().toLowerCase();
                          // Ben Machine (Refer.io): "Send Me Jobs" job-alert box was filled
                          // with name/email/terms instead of the PrevueAPS email step.
                          const subscribe=/^(?:sign ?up|subscribe|join(?: our)? (?:newsletter|mailing list)|send me (?:jobs|job alerts|alerts|similar jobs)|(?:get|create|set up) (?:a )?(?:job )?alerts?|notify me|email me (?:similar )?jobs|abonn\\w*|tilmeld\\w*|inscri\\w*|abonnieren|registrer dig)\\b/;
                          const kinds=new Set(controls.map(el=>(el.type||'').toLowerCase()));
                          if (buttons.length && buttons.every(el=>subscribe.test(label(el)))
                              && !kinds.has('password') && !kinds.has('file')
                              && !controls.some(el=>el.tagName==='TEXTAREA')) score=Math.floor(score/4);
                          return score;
                        }
                        """
                    ))
                )
            except Exception:
                continue
            if scope is self.page:
                score += 1
            else:
                score += 10 * self._child_upload_frames(scope, frames)
            if score > best_score:
                best = scope
                best_score = score
        # Remember only a confident choice: a frame still loading its form
        # scores low now and must be allowed to win on the next look.
        self._scope_choice = (choice_key, best) if choice_key is not None and best_score >= 8 else None
        return best

    @staticmethod
    def _child_upload_frames(scope: Any, frames: list[Any]) -> int:
        """Upload widgets framed INSIDE this frame are its file fields.

        HR-ON renders every CV/letter slot as its own attachment.upload.php
        child frame, so the application frame itself holds no file input
        and scored like any five-field form.
        """
        count = 0
        try:
            children = [c for c in scope.child_frames if c in frames]
        except Exception:  # noqa: BLE001
            return 0
        for child in children[:6]:
            try:
                if child.evaluate("() => !!document.querySelector('input[type=file]')"):
                    count += 1
            except Exception:  # noqa: BLE001
                continue
        return min(count, 2)

    @property
    def scope(self) -> Scope:
        """The Page or Frame most recently chosen by ``extract_fields``.

        Read-only accessor added so callers can resolve a detected field in the
        SAME scope the engine read it from. Previously ``_scope`` was private
        and external callers had to guess the top document, which silently
        broke for forms inside an iframe. Behaviour of the engine itself is
        unchanged; this only exposes state that already existed.
        """
        return self._scope

    def field_locator(self, key: str):
        """Locator for a detected field, resolved in the engine's own scope.

        Uses exactly the same expression as ``fill_field``/``scroll_to_field``
        so there is one field-addressing contract in the engine rather than a
        duplicated one elsewhere.
        """
        return self._scope.locator(f'[data-eaa-field="{key}"]').first

    def scroll_to_field(self, key: str) -> None:
        target = self._scope.locator(f'[data-eaa-field="{key}"]').first
        if not target.count():
            return
        try:
            needs_scroll = bool(target.evaluate("""el => {
              const r=el.getBoundingClientRect();
              return r.top < 72 || r.bottom > innerHeight - 72;
            }"""))
        except Exception:
            needs_scroll = True
        if not needs_scroll:
            return
        try:
            target.scroll_into_view_if_needed(timeout=2_000)
            self.page.wait_for_timeout(55)
        except Exception:
            try:
                target.evaluate("el => el.scrollIntoView({block:'center', inline:'nearest'})")
                self.page.wait_for_timeout(55)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "scroll_to_field")
